"""A radio on its raw USB device, through Linux's usbfs.

For radios that are neither a serial port nor held by the kernel's printer driver, which
other radio software (MD1702-tools, for one) keeps off them. No driver is ever detached.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import time
from pathlib import Path

from .protocols import ProtocolError

DEVICES = Path("/sys/bus/usb/devices")
NODES = Path("/dev/bus/usb")


class _Bulk(ctypes.Structure):
    """struct usbdevfs_bulktransfer"""

    _fields_ = [("endpoint", ctypes.c_uint), ("length", ctypes.c_uint), ("timeout_ms", ctypes.c_uint),
                ("data", ctypes.c_void_p)]


CLAIM_INTERFACE = 0x8004550F
RELEASE_INTERFACE = 0x80045510
BULK = 0xC0005502 | ctypes.sizeof(_Bulk) << 16


def _text(path: Path) -> str:
    return path.read_text(encoding="ascii").strip()


def _find(vendor: str, product: str) -> tuple[Path, dict[str, tuple[int, int]]]:
    """The device's node, and address and packet size of its bulk endpoints by direction."""
    name = f"{vendor}:{product}"
    found = [ids.parent for ids in DEVICES.glob("*/idVendor")
             if (_text(ids), _text(ids.with_name("idProduct"))) == (vendor, product)]
    if len(found) != 1:
        raise ProtocolError(f"{len(found)} USB devices {name} are connected; there must be exactly one")
    device = found[0]
    endpoints = {_text(ep / "direction"): (int(_text(ep / "bEndpointAddress"), 16),
                                           int(_text(ep / "wMaxPacketSize"), 16))
                 for ep in device.glob("*:1.0/ep_*") if _text(ep / "type") == "Bulk"}
    if set(endpoints) != {"in", "out"}:
        raise ProtocolError(f"USB device {name} has no pair of bulk endpoints")
    return NODES / f"{int(_text(device / 'busnum')):03}" / f"{int(_text(device / 'devnum')):03}", endpoints


class UsbPort:
    """The first interface of a USB device, with the reads and writes of a serial port."""

    WRITE_TIMEOUT = 5.0

    def __init__(self, vendor: str, product: str, timeout: float):
        self.timeout = timeout
        self._rest = b""
        try:
            node, endpoints = _find(vendor, product)
            self._in, self._packet = endpoints["in"]
            self._out = endpoints["out"][0]
            self._fd = os.open(node, os.O_RDWR)
        except OSError as exc:
            raise ProtocolError(f"cannot open USB device {vendor}:{product}: {exc}") from exc
        try:
            fcntl.ioctl(self._fd, CLAIM_INTERFACE, ctypes.c_uint(0))
        except OSError as exc:
            os.close(self._fd)
            hint = "; a kernel driver or another program holds it" if exc.errno == errno.EBUSY else ""
            raise ProtocolError(f"cannot use USB device {vendor}:{product}: {exc}{hint}") from exc

    def _bulk(self, endpoint: int, buffer, length: int, seconds: float) -> int:
        request = _Bulk(endpoint, length, max(1, int(seconds * 1000)), ctypes.addressof(buffer))
        return fcntl.ioctl(self._fd, BULK, request)

    def read(self, count: int) -> bytes:
        buffer = ctypes.create_string_buffer(self._packet)
        deadline = time.monotonic() + self.timeout
        while len(self._rest) < count and (left := deadline - time.monotonic()) > 0:
            try:
                got = self._bulk(self._in, buffer, self._packet, left)   # one packet: a timeout loses nothing
            except OSError as exc:
                if exc.errno == errno.ETIMEDOUT:
                    break
                raise ProtocolError(f"the radio stopped answering: {exc}") from exc
            self._rest += buffer.raw[:got]
        data, self._rest = self._rest[:count], self._rest[count:]
        return data

    def write(self, data: bytes) -> None:
        try:
            sent = self._bulk(self._out, ctypes.create_string_buffer(data, len(data)), len(data), self.WRITE_TIMEOUT)
        except OSError as exc:
            raise ProtocolError(f"the radio does not take data: {exc}") from exc
        if sent != len(data):
            raise ProtocolError(f"sent {sent} of {len(data)} bytes to the radio")

    def close(self) -> None:
        try:
            fcntl.ioctl(self._fd, RELEASE_INTERFACE, ctypes.c_uint(0))
        except OSError:
            pass   # the radio restarts at the end of a session and is already gone
        os.close(self._fd)
