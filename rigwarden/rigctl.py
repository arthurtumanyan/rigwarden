"""Receive-side client for Hamlib rigctld.

Only the commands in ``ALLOWED_COMMANDS`` can be sent. None of them can key
the transmitter: PTT, Morse, voice memories, tuner cycles, VFO operations,
raw commands and level changes are absent on purpose, and every argument is
checked so that a value cannot smuggle a second command into the stream.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
from dataclasses import dataclass

ALLOWED_COMMANDS = frozenset({
    "get_freq", "get_mode", "get_vfo", "get_ptt", "get_level",
    "get_powerstat", "dump_caps", "set_freq", "set_mode",
})

# Levels that only read meters or receiver settings.
READABLE_LEVELS = frozenset({
    "STRENGTH", "RAWSTR", "SWR", "ALC", "RFPOWER", "RFPOWER_METER",
    "RFPOWER_METER_WATTS", "TEMP_METER", "VD_METER", "ID_METER",
    "COMP_METER", "AF", "RF", "SQL", "PREAMP", "ATT",
})

RIG_MODES = frozenset({
    "USB", "LSB", "CW", "CWR", "RTTY", "RTTYR", "AM", "AMN", "FM", "FMN",
    "WFM", "PKTUSB", "PKTLSB", "PKTFM", "FM-D",
})

_TOKEN = re.compile(r"^[A-Za-z0-9_.+-]{1,32}$")


class RigError(RuntimeError):
    """rigctld refused a command, timed out or could not be reached."""


class ForbiddenCommand(RigError):
    """A command or argument outside the receive-only allowlist."""


@dataclass(frozen=True)
class RigEndpoint:
    host: str
    port: int
    timeout_s: float = 2.0

    def __post_init__(self):
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError as exc:
            raise ValueError(f"rigctld host must be an IP address, got {self.host!r}") from exc
        if not address.is_loopback:
            raise ValueError("rigctld has no authentication; connect over loopback (use an SSH tunnel for a remote rig)")
        if not 0 < self.port < 65536:
            raise ValueError("rigctld port out of range")


def _check_token(value: str) -> str:
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise ForbiddenCommand(f"argument {value!r} is not a plain token")
    return value


class RigctlClient:
    """Keeps one TCP connection to rigctld and reconnects when it breaks.

    Every allowed command is idempotent (reads, or setting a value), so a
    command interrupted by a broken connection is sent once more on a fresh
    connection. A connection that failed mid-reply is never reused, so a
    late answer cannot be read as the reply to the next command.
    """

    def __init__(self, endpoint: RigEndpoint):
        self.endpoint = endpoint
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._reader = None

    def _drop(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock, self._reader = None, None

    def _exchange(self, line: str, command: str) -> list[str]:
        if self._sock is None:
            sock = socket.create_connection((self.endpoint.host, self.endpoint.port),
                                            timeout=self.endpoint.timeout_s)
            sock.settimeout(self.endpoint.timeout_s)
            self._sock, self._reader = sock, sock.makefile("rb")
        self._sock.sendall(line.encode("ascii"))
        body: list[str] = []
        while True:
            raw = self._reader.readline(4096)
            if not raw:
                raise ConnectionError(f"rigctld closed the connection during {command}")
            text = raw.decode("ascii", errors="replace").rstrip("\r\n")
            if text.startswith("RPRT "):
                code = int(text[5:].strip() or "-1")
                if code != 0:
                    raise RigError(f"rigctld returned error {code} for {command}")
                return body[1:] if body and body[0].startswith(command + ":") else body
            body.append(text)
            if len(body) > 2000:
                raise ConnectionError(f"unexpected long reply to {command}")

    def _call(self, command: str, *args: str) -> list[str]:
        if command not in ALLOWED_COMMANDS:
            raise ForbiddenCommand(f"{command} is not allowed in receive-only mode")
        tokens = [_check_token(a) for a in args]
        line = "+\\" + " ".join([command, *tokens]) + "\n"
        with self._lock:
            for attempt in (1, 2):
                try:
                    return self._exchange(line, command)
                except RigError:
                    raise
                except (OSError, ValueError) as exc:
                    self._drop()
                    if attempt == 2:
                        raise RigError(f"rigctld at {self.endpoint.host}:{self.endpoint.port} "
                                       f"unreachable: {exc}") from exc
        raise AssertionError("unreachable")

    @staticmethod
    def _value(lines: list[str], key: str) -> str:
        for item in lines:
            name, _, value = item.partition(":")
            if name.strip() == key:
                return value.strip()
        raise RigError(f"reply has no {key}: {lines}")

    def get_freq(self) -> int:
        return int(float(self._value(self._call("get_freq"), "Frequency")))

    def get_mode(self) -> tuple[str, int]:
        lines = self._call("get_mode")
        return self._value(lines, "Mode"), int(self._value(lines, "Passband"))

    def get_vfo(self) -> str:
        return self._value(self._call("get_vfo"), "VFO")

    def get_ptt(self) -> int:
        return int(self._value(self._call("get_ptt"), "PTT"))

    def get_powerstat(self) -> int:
        return int(self._value(self._call("get_powerstat"), "Power Status"))

    def get_level(self, level: str) -> float:
        if level not in READABLE_LEVELS:
            raise ForbiddenCommand(f"level {level} is not on the read list")
        lines = self._call("get_level", level)
        if not lines:
            raise RigError(f"no value for level {level}")
        return float(lines[-1].split(":")[-1].strip())

    def dump_caps(self) -> dict:
        """What the Hamlib backend says this rig supports, as reported by rigctld."""
        caps: dict = {"get_levels": []}
        for item in self._call("dump_caps"):
            name, _, value = item.partition(":")
            name, value = name.strip(), value.strip()
            if name in ("Model name", "Mfg name", "Backend status", "PTT type"):
                caps[name.lower().replace(" ", "_")] = value
            elif name.startswith(("Can get ", "Can set ")) and value in ("Y", "N", "E"):
                caps[name.lower().replace(" ", "_")] = value == "Y"
            elif name == "Get level":
                caps["get_levels"] = sorted(token.split("(")[0] for token in value.split())
        return caps

    def set_freq(self, freq_hz: int) -> None:
        if isinstance(freq_hz, bool) or not isinstance(freq_hz, int) or not 0 < freq_hz < 300_000_000_000:
            raise ForbiddenCommand("frequency must be a positive integer in Hz")
        self._call("set_freq", str(freq_hz))

    def set_mode(self, mode: str, passband_hz: int) -> None:
        if mode not in RIG_MODES:
            raise ForbiddenCommand(f"mode {mode!r} is not a known receive mode")
        if isinstance(passband_hz, bool) or not isinstance(passband_hz, int) or not 0 <= passband_hz <= 500_000:
            raise ForbiddenCommand("passband must be an integer from 0 to 500000 Hz")
        self._call("set_mode", mode, str(passband_hz))
