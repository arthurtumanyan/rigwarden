"""Read-only listener for N1MM Logger+ style contact broadcasts.

N1MM Logger+, DXLog.net and other contest loggers broadcast each logged,
edited or deleted contact as one XML document per UDP datagram, by default to
port 12060: <contactinfo>, <contactreplace> and <contactdelete>. Frequencies
are in units of 10 Hz. The listener never sends a datagram, so it cannot ask
a logger to change frequency.

Other N1MM documents (radio, spot and lookup broadcasts) are counted and
dropped. A datagram that declares a DOCTYPE or an entity is refused before
parsing, so entity expansion cannot be used against the parser.
"""

from __future__ import annotations

import socket
import threading
import time
import xml.etree.ElementTree as ET

CONTACT_KINDS = ("contactinfo", "contactreplace", "contactdelete")
DEFAULT_PORT = 12060
LOOPBACK = ("127.0.0.1", "::1")


class MessageError(ValueError):
    """A datagram that is not a well-formed contact document."""


def parse(datagram: bytes) -> tuple[str, dict[str, str]] | None:
    """Return the document kind and its fields (tag names in lower case), or
    None for a well-formed document that is not about a contact."""
    if len(datagram) > 65507:
        raise MessageError("datagram too long")
    head = datagram.upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise MessageError("document type declarations are refused")
    try:
        root = ET.fromstring(datagram)
    except ET.ParseError as exc:
        raise MessageError(f"not well-formed XML: {exc}") from exc
    kind = root.tag.lower()
    if kind not in CONTACT_KINDS:
        return None
    fields = {}
    for child in root:
        if len(child):
            raise MessageError(f"{child.tag} has nested elements")
        fields[child.tag.lower()] = (child.text or "").strip()
    return kind, fields


class N1mmListener:
    """Receives contact broadcasts on a UDP port in a background thread.

    On loopback any local sender is accepted. On another address only the
    hosts listed in ``senders`` are, because anyone on the network can send a
    datagram that would otherwise land in the log.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 senders: tuple[str, ...] = (), on_contact=None):
        if host not in LOOPBACK and not senders:
            raise ValueError("listening off loopback needs a list of allowed sender addresses")
        self.host = host
        self.port = port
        self.senders = frozenset(senders)
        self.on_contact = on_contact
        self.counts = {"contacts": 0, "other_documents": 0, "bad_datagrams": 0, "refused_senders": 0}
        self.last_at: float | None = None
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.bind((self.host, self.port))
        sock.settimeout(0.5)
        self.port = sock.getsockname()[1]
        self._sock = sock
        self._thread = threading.Thread(target=self._run, name="n1mm-listener", daemon=True)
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
                data, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            self.ingest(data, addr[0], time.time())

    def ingest(self, data: bytes, sender: str, received_at: float) -> None:
        if self.host not in LOOPBACK and sender not in self.senders:
            self._count("refused_senders")
            return
        try:
            parsed = parse(data)
        except MessageError:
            self._count("bad_datagrams")
            return
        if parsed is None:
            self._count("other_documents")
            return
        self._count("contacts")
        with self._lock:
            self.last_at = received_at
        if self.on_contact is not None:
            self.on_contact(*parsed)

    def _count(self, key: str) -> None:
        with self._lock:
            self.counts[key] += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {"port": self.port, **self.counts, "last_contact_at": self.last_at}
