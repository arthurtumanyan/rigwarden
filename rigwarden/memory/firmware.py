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
SPEEDS = tuple(range(36800, 43201, 400))   # the clock of some radios is several percent off
PROBE_SPEEDS = tuple(range(37200, 41201, 200))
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
    TUNE_S = 1.0
    PROBE_S = 0.7
    OPENINGS = 5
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
        """Listen until the bootloader has announced the same version twice, as the announcement
        carries no usable checksum; returns the version. Nothing is sent."""
        deadline = self.clock() + seconds
        heard = set()
        while (left := deadline - self.clock()) > 0:
            version = self._announced(self._receive(left))
            if version in heard:
                return version
            if version:
                heard.add(version)
        raise ProtocolError(self._NOT_HEARD.format(seconds))

    def connect(self, seconds: float) -> str:
        """Wait for a radio in update mode at any of SPEEDS, find the speed that fits it and return the
        version of its bootloader. Nothing is sent."""
        deadline = self.clock() + seconds
        while self.clock() < deadline:
            for self.port.baudrate in (BAUD, 40400, 36800, 42400):
                message = self._receive(1.0)
                if message and message[:2] == b"\x18\x05":
                    self.tune()
                    return self.wait(5)
        raise ProtocolError(self._NOT_HEARD.format(seconds))

    _NOT_HEARD = ("no radio in firmware update mode was heard for {:.0f} s: turn it off, hold PTT and turn it on "
                  "(the screen stays dark and the lamp is lit), and press the plug fully in")

    def tune(self) -> int:
        """Find the speed that fits the radio's clock, by listening at each of SPEEDS for a second;
        the middle of those at which the announcements arrive whole and alike is set on the port.
        Nothing is sent. On a UV-K6 38400 garbled every announcement, and 38800 to 41200 none."""
        heard = {}
        for speed in SPEEDS:
            self.port.baudrate, self._buffer = speed, b""
            self.port.read(4096)   # what came in at the last speed
            deadline, heard[speed] = self.clock() + self.TUNE_S, []
            while (left := deadline - self.clock()) > 0:
                if (message := self._receive(left)) and message[:2] == b"\x18\x05":
                    heard[speed].append(message)
        every = [message for messages in heard.values() for message in messages]
        if not every:
            raise ProtocolError("the radio stopped announcing itself; nothing was written")
        true = max(set(every), key=every.count)
        good = [speed for speed in SPEEDS if heard[speed].count(true) >= 3 and set(heard[speed]) == {true}]
        runs = [[good[0]]] if good else []
        for speed in good[1:]:
            runs[-1].append(speed) if speed - runs[-1][-1] == 400 else runs.append([speed])
        if not runs:
            raise ProtocolError("the announcements of the radio arrive damaged at every speed; nothing was written: "
                                "press the plug fully in and charge the battery")
        best = max(runs, key=len)
        self.port.baudrate, self._buffer = best[(len(best) - 1) // 2], b""
        self.port.read(4096)
        return self.port.baudrate

    @staticmethod
    def _announced(message: bytes | None) -> str | None:
        if not message or message[:2] != b"\x18\x05":
            return None
        if len(message) == 0x14:
            return UNNAMED
        text = message[0x14:0x24].split(b"\x00")[0]
        return text.decode("ascii") if text and all(32 <= b <= 126 for b in text) else None

    def _set_speed(self, speed: int) -> None:
        self.port.baudrate = speed
        self._receive(0.05)   # what is sent right after a change of speed can be lost
        self._buffer = b""

    def _refused(self) -> bool:
        """Whether block 1 is refused: before a version has opened the write it is, and changes nothing;
        afterwards, with no block 0 sent, it gets no answer."""
        self._buffer = b""
        self.port.write(self.frame(self._block_message(1, 2, bytes(BLOCK))))
        deadline = self.clock() + self.PROBE_S
        while (left := deadline - self.clock()) > 0:
            answer = self._receive(left)
            if answer and answer[:2] == b"\x1a\x05" and len(answer) >= 11 and answer[10]:
                return True
        return False

    def _probe(self) -> None:
        """Find the speed at which the radio hears the computer, which is a narrower range than the one
        in which it is heard: 38600 to 39300 on a UV-K6 that was heard well from 38800 to 41200."""
        good = []
        for speed in PROBE_SPEEDS:
            self._set_speed(speed)
            if all(self._refused() for _ in range(3)):
                good.append(speed)
            elif good:
                break
        if not good:
            raise ProtocolError("the radio is heard but does not hear the computer; nothing was written: press the "
                                "plug fully in, and turn the radio off and into update mode again")
        self._set_speed(good[(len(good) - 1) // 2])

    def _open(self, version: str) -> None:
        """Name the version until the bootloader has taken it. Nothing is erased yet."""
        for _ in range(self.OPENINGS):
            self.port.write(self.frame(b"\x30\x05\x10\x00" + version.encode("ascii").ljust(16, b"\x00")[:16]))
            self._receive(0.05)
            if not self._refused() and not self._refused():
                return
        raise ProtocolError(f"the bootloader does not take version {version}; nothing was written")

    def _block_message(self, number: int, count: int, data: bytes) -> bytes:
        return (b"\x19\x05\x0c\x01" + self.SESSION + struct.pack("<HHHH", number, count, len(data), 0)
                + data.ljust(BLOCK, b"\x00"))

    def _send_block(self, number: int, count: int, data: bytes) -> bool:
        """Send a block until it is acknowledged; False when the bootloader refuses it."""
        message = self._block_message(number, count, data)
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
        self._probe()
        self._open(firmware.version)
        for _ in range(self.ATTEMPTS):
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
