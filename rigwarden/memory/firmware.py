"""Firmware files of the Quansheng UV-K5 family, and sending one to the radio's bootloader.

Switched on with PTT held, the radio stays in its bootloader and announces itself several
times a second. The bootloader (2.00.06, 3.00.02 or 4.00.01) lies in the first 4 KB of the flash and writes only
the 60 KB after it, so a transfer that breaks off leaves a radio without firmware that still
starts in the bootloader and takes another one.

Its rules, read from its code: a version that begins with its own major number or with ``*``
opens the write; block 0 erases all 60 KB and may come at any time; each later block has to be
the next one, and a repeated or skipped block ends the transfer until block 0 comes again. It
does not check that a block lies inside the flash, so that is done here. The flash cannot be
read back: each block is acknowledged, and the version the radio reports afterwards is the
only other check.

The packed file format and the frames were written from the behaviour documented by k5prog and
by uv-k5-firmware-custom; no code of theirs is included.
"""

from __future__ import annotations

import binascii
import hashlib
import struct
import time
from dataclasses import dataclass

from .protocols import ProtocolError, QuanshengK5

BAUD = 38400
FLASH_SIZE = 0xF000
BLOCK = 256
VERSION_AT, VERSION_SIZE = 0x2000, 16
RAM = range(0x20000000, 0x20004001)
BOOTLOADERS = ("2.00.06", "3.00.02", "4.00.01")   # their write commands are the same, byte for byte
UNNAMED = "without a version"   # an older bootloader that announces only the chip
_KEY = bytes.fromhex(
    "4722c0525d574894b16060db6fe34c7cd84ad68b30ec25e04cd9007fbfe35405"
    "e93a976bb06e0cfbb11ae2c9c15647e9baf142b6675f0f96f7c93c841b26e14e"
    "3b6f66e6a06ab0bfc6a5703aba189e271a535b71b1941e18f2d6810222fd5a28"
    "91dbba5d64c6fe86839c501c730311d6af30f42c77b27dbb3f29285722d6928b")


class FirmwareError(ValueError):
    """A file that is not a firmware this radio can take."""


@dataclass(frozen=True)
class Firmware:
    version: str
    data: bytes
    sha256: str

    @property
    def code(self) -> str:
        """What the operator types to send exactly this file."""
        return self.sha256[:8].upper()


def _scramble(data: bytes) -> bytes:
    return bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(data))


def pack(data: bytes, version: str) -> bytes:
    """A packed firmware file, as the maker's updater takes it."""
    label = version.encode("ascii").ljust(VERSION_SIZE, b"\x00")
    packed = _scramble(data[:VERSION_AT] + label + data[VERSION_AT:])
    return packed + struct.pack("<H", binascii.crc_hqx(packed, 0))


def parse_firmware(file: bytes) -> Firmware:
    """Unpack a firmware file and check that it can run on this radio."""
    if len(file) < VERSION_AT + VERSION_SIZE + 2 or binascii.crc_hqx(file[:-2], 0) != struct.unpack("<H", file[-2:])[0]:
        raise FirmwareError("not a packed firmware file, or a damaged one: its checksum does not match "
                            "(raw images are not taken, as nothing in them can be checked)")
    plain = _scramble(file[:-2])
    label = plain[VERSION_AT:VERSION_AT + VERSION_SIZE].rstrip(b"\x00")
    if not label or not all(32 <= b <= 126 for b in label):
        raise FirmwareError("the file names no version")
    data = plain[:VERSION_AT] + plain[VERSION_AT + VERSION_SIZE:]
    if len(data) > FLASH_SIZE:
        raise FirmwareError(f"the firmware has {len(data)} bytes; the radio has room for {FLASH_SIZE}")
    stack, reset = struct.unpack("<II", data[:8])
    if stack not in RAM or stack % 4 or not reset & 1 or reset >= len(data):
        raise FirmwareError("the file does not begin like a program for this radio's processor")
    return Firmware(label.decode("ascii"), data, hashlib.sha256(file).hexdigest())


class Bootloader:
    """A radio in its firmware update mode, on an open port at 38400 baud."""

    SESSION = bytes.fromhex("8a8d9f1d")
    ANSWER_S = 5.0        # block 0 waits for the erasure of the whole flash
    SENDS = 3             # of one block that got no answer
    ATTEMPTS = 3          # from block 0

    def __init__(self, port, clock=time.monotonic):
        self.port, self.clock = port, clock
        self._buffer = b""

    @staticmethod
    def frame(data: bytes) -> bytes:
        body = QuanshengK5.obfuscate(data + struct.pack("<H", QuanshengK5.crc16(data)))
        return b"\xab\xcd" + struct.pack("<H", len(data)) + body + b"\xdc\xba"

    def _receive(self, seconds: float) -> bytes | None:
        """The next complete message of the radio; damaged ones are passed over."""
        deadline = self.clock() + seconds
        while True:
            start = self._buffer.find(b"\xab\xcd")
            self._buffer = self._buffer[start:] if start >= 0 else self._buffer[-1:]
            if start >= 0 and len(self._buffer) >= 4:
                end = 8 + struct.unpack("<H", self._buffer[2:4])[0]
                if end > 300 or len(self._buffer) >= end and self._buffer[end - 2:end] != b"\xdc\xba":
                    self._buffer = self._buffer[2:]
                    continue
                if len(self._buffer) >= end:
                    message = QuanshengK5.obfuscate(self._buffer[4:end - 4])
                    self._buffer = self._buffer[end:]
                    return message
            left = deadline - self.clock()
            if left <= 0:
                return None
            self.port.timeout = min(left, 0.1)
            self._buffer += self.port.read(64)

    def wait(self, seconds: float) -> str:
        """Listen until the bootloader announces itself; returns its version. Nothing is sent."""
        deadline = self.clock() + seconds
        while (left := deadline - self.clock()) > 0:
            message = self._receive(left)
            if message and message[:2] == b"\x18\x05" and len(message) == 0x14:
                return UNNAMED
            if message and message[:2] == b"\x18\x05" and len(message) >= 0x18:
                text = message[0x14:0x24].split(b"\x00")[0]
                if text and all(32 <= b <= 126 for b in text):
                    return text.decode("ascii")
        raise ProtocolError(f"no radio in firmware update mode was heard for {seconds:.0f} s: turn it off, hold PTT "
                            "and turn it on (the screen stays dark and the lamp is lit), and press the plug fully in")

    def _send_block(self, number: int, count: int, data: bytes) -> bool:
        """Send a block until it is acknowledged; False when the bootloader refuses it."""
        message = (b"\x19\x05\x0c\x01" + self.SESSION + struct.pack("<HHHH", number, count, len(data), 0)
                   + data.ljust(BLOCK, b"\x00"))
        for _ in range(self.SENDS):
            self.port.write(self.frame(message))
            deadline = self.clock() + self.ANSWER_S
            while (left := deadline - self.clock()) > 0:
                answer = self._receive(left)
                if not answer or answer[:2] != b"\x1a\x05" or len(answer) < 11:
                    continue
                if answer[10]:
                    return False
                if answer[4:8] == self.SESSION and struct.unpack("<H", answer[8:10])[0] == number:
                    return True
        raise ProtocolError(f"block {number} of {count} was not acknowledged")

    def flash(self, firmware: Firmware, progress=lambda done, count: None) -> int:
        """Write the firmware; returns the number of blocks. The radio starts it by itself."""
        blocks = [firmware.data[at:at + BLOCK] for at in range(0, len(firmware.data), BLOCK)]
        if not blocks or len(blocks) * BLOCK > FLASH_SIZE:
            raise ProtocolError("the firmware does not fit the flash; nothing was written")
        for _ in range(self.ATTEMPTS):
            self.port.write(self.frame(b"\x30\x05\x10\x00" + firmware.version.encode("ascii").ljust(16, b"\x00")[:16]))
            for number, data in enumerate(blocks):
                if not self._send_block(number, len(blocks), data):
                    if number == 0:
                        raise ProtocolError(f"the bootloader does not take version {firmware.version}; "
                                            "nothing was written")
                    break   # an acknowledgement was lost: only block 0 is taken now
                progress(number + 1, len(blocks))
            else:
                return len(blocks)
        raise ProtocolError(f"the transfer broke off {self.ATTEMPTS} times")
