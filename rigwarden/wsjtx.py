"""Read-only listener for the WSJT-X UDP message protocol.

The listener parses Heartbeat, Status, Decode, QSO Logged and Logged ADIF
messages and never sends a datagram, so it cannot ask WSJT-X to reply to a
station, send free text or change its configuration. Everything decoded from
the air is marked untrusted.

Wire format: Qt QDataStream, big-endian. Strings are a quint32 byte length
followed by UTF-8 bytes, with 0xFFFFFFFF meaning null. Newer WSJT-X versions
append fields; trailing bytes are ignored.
"""

from __future__ import annotations

import collections
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

MAGIC = 0xADBCCBDA

HEARTBEAT, STATUS, DECODE, QSO_LOGGED, LOGGED_ADIF = 0, 1, 2, 5, 12


class MessageError(ValueError):
    """A datagram that is not a well-formed WSJT-X message."""


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def _take(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise MessageError("message truncated")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def u8(self) -> int:
        return self._take(1)[0]

    def boolean(self) -> bool:
        return self.u8() != 0

    def u32(self) -> int:
        return struct.unpack(">I", self._take(4))[0]

    def i32(self) -> int:
        return struct.unpack(">i", self._take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self._take(8))[0]

    def i64(self) -> int:
        return struct.unpack(">q", self._take(8))[0]

    def double(self) -> float:
        return struct.unpack(">d", self._take(8))[0]

    def utf8(self) -> str | None:
        size = self.u32()
        if size == 0xFFFFFFFF:
            return None
        if size > 65536:
            raise MessageError("string length out of range")
        return self._take(size).decode("utf-8", errors="replace")

    def qdatetime(self) -> dict:
        julian_day = self.i64()
        ms = self.u32()
        spec = self.u8()
        offset = self.i32() if spec == 2 else None
        if spec == 3:
            raise MessageError("time zone datetimes are not supported")
        return {"julian_day": julian_day, "ms_of_day": ms, "timespec": spec, "offset_s": offset}


def parse(datagram: bytes) -> dict:
    """Parse one datagram into a dict with ``type`` and the message fields."""
    r = _Reader(datagram)
    if r.u32() != MAGIC:
        raise MessageError("not a WSJT-X message")
    schema = r.u32()
    kind = r.u32()
    msg = {"schema": schema, "type": kind, "id": r.utf8()}
    if kind == HEARTBEAT:
        msg.update(max_schema=r.u32(), version=r.utf8(), revision=r.utf8())
    elif kind == STATUS:
        msg.update(
            dial_hz=r.u64(), mode=r.utf8(), dx_call=r.utf8(), report=r.utf8(),
            tx_mode=r.utf8(), tx_enabled=r.boolean(), transmitting=r.boolean(),
            decoding=r.boolean(), rx_df=r.u32(), tx_df=r.u32(), de_call=r.utf8(),
            de_grid=r.utf8(), dx_grid=r.utf8(), tx_watchdog=r.boolean(),
            sub_mode=r.utf8(), fast_mode=r.boolean(), special_mode=r.u8(),
            frequency_tolerance=r.u32(), tr_period=r.u32(),
            configuration=r.utf8(), tx_message=r.utf8(),
        )
    elif kind == DECODE:
        msg.update(
            new=r.boolean(), ms_of_day=r.u32(), snr=r.i32(), dt_s=r.double(),
            df_hz=r.u32(), mode=r.utf8(), message=r.utf8(),
            low_confidence=r.boolean(), off_air=r.boolean(),
        )
    elif kind == QSO_LOGGED:
        msg.update(
            time_off=r.qdatetime(), dx_call=r.utf8(), dx_grid=r.utf8(),
            tx_hz=r.u64(), mode=r.utf8(), report_sent=r.utf8(),
            report_received=r.utf8(), tx_power=r.utf8(), comments=r.utf8(),
            name=r.utf8(), time_on=r.qdatetime(), operator_call=r.utf8(),
            my_call=r.utf8(), my_grid=r.utf8(), exchange_sent=r.utf8(),
            exchange_received=r.utf8(),
        )
    elif kind == LOGGED_ADIF:
        msg.update(adif=r.utf8())
    return msg


@dataclass
class ListenerState:
    decodes: collections.deque = field(default_factory=lambda: collections.deque(maxlen=2000))
    status: dict | None = None
    status_at: float | None = None
    heartbeat_at: float | None = None
    logged: collections.deque = field(default_factory=lambda: collections.deque(maxlen=200))
    errors: int = 0


class WsjtxListener:
    """Receives WSJT-X datagrams on a loopback UDP port in a background thread.

    ``on_logged`` is called with each QSO Logged message. WSJT-X sends a
    Logged ADIF message for the same QSO as well; that one is kept for
    display only, so a QSO reaches the log once.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 2237, on_logged=None):
        self.host = host
        self.port = port
        self.on_logged = on_logged
        self.state = ListenerState()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((self.host, self.port))
        sock.settimeout(0.5)
        self.port = sock.getsockname()[1]
        self._sock = sock
        self._thread = threading.Thread(target=self._run, name="wsjtx-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._sock:
            self._sock.close()

    def _run(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                data, _ = self._sock.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            self.ingest(data, time.time())

    def ingest(self, data: bytes, received_at: float) -> None:
        try:
            msg = parse(data)
        except MessageError:
            with self._lock:
                self.state.errors += 1
            return
        with self._lock:
            if msg["type"] == DECODE:
                msg["received_at"] = received_at
                msg["untrusted"] = True
                self.state.decodes.append(msg)
            elif msg["type"] == STATUS:
                self.state.status = msg
                self.state.status_at = received_at
            elif msg["type"] == HEARTBEAT:
                self.state.heartbeat_at = received_at
            elif msg["type"] in (QSO_LOGGED, LOGGED_ADIF):
                msg["received_at"] = received_at
                self.state.logged.append(msg)
        if msg["type"] == QSO_LOGGED and self.on_logged is not None:
            self.on_logged(msg)

    def recent_decodes(self, max_age_s: float, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock:
            return [dict(d) for d in self.state.decodes if now - d["received_at"] <= max_age_s]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "status": dict(self.state.status) if self.state.status else None,
                "status_at": self.state.status_at,
                "heartbeat_at": self.state.heartbeat_at,
                "bad_datagrams": self.state.errors,
                "logged_recent": [dict(m) for m in self.state.logged],
            }
