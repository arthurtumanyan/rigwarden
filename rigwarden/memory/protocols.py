"""Clone protocols: how a memory image is read from and written to a radio.

Each protocol talks to a port with ``read(n)`` (returns at most n bytes, fewer when
the port's timeout passes), ``write(data)`` and a settable ``timeout`` in seconds.

Writing is cautious by design. Where the protocol can read single blocks
(``random_access``), only the blocks that differ from the backup are written,
the radio's current copy of each is read first and must still match the backup,
and nothing outside the protocol's write ranges is ever sent. Where the radio
can only take a whole image (Yaesu clone mode), the image must carry the
radio's marker and a correct checksum.

The protocols were written from the behaviour documented by CHIRP's drivers;
no CHIRP code is included.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field


class ProtocolError(RuntimeError):
    """The radio did not answer as expected, or a write was refused for safety."""


@dataclass
class Download:
    image: bytes
    info: dict = field(default_factory=dict)


def open_serial(path: str, baud: int, timeout: float):
    """Open a serial port with pyserial (installed with the ``radio`` extra)."""
    try:
        import serial
    except ImportError as exc:
        raise ProtocolError("pyserial is not installed: pip install 'rigwarden[radio]'") from exc
    try:
        return serial.Serial(path, baudrate=baud, timeout=timeout)
    except (OSError, ValueError, serial.SerialException) as exc:
        raise ProtocolError(f"cannot open {path}: {exc}") from exc


def _read_exact(port, count: int, what: str) -> bytes:
    data = port.read(count)
    if len(data) != count:
        raise ProtocolError(f"{what}: expected {count} bytes, got {len(data)}")
    return data


def changed_blocks(base: bytes, image: bytes, block: int, ranges: list[tuple[int, int]],
                   to_image) -> list[int]:
    """Radio addresses of the blocks that differ, refusing any change outside the ranges.

    to_image maps a radio address to its offset in the image."""
    allowed = set()
    found = []
    for low, high in ranges:
        for addr in range(low, high, block):
            off = to_image(addr)
            allowed.update(range(off, off + block))
            if base[off:off + block] != image[off:off + block]:
                found.append(addr)
    stray = [i for i in range(len(image)) if image[i] != base[i] and i not in allowed]
    if stray:
        raise ProtocolError(f"the edit changes bytes outside the writable area (first at image offset "
                            f"{stray[0]:#06x}); nothing was written")
    return found


class CloneProtocol:
    """What every protocol has: a name, its serial settings and the image size.

    A protocol provides ``download(port) -> Download`` and
    ``upload(port, base, image, info) -> dict``. ``random_access`` tells whether single
    blocks can be read and written; ``sleep`` is the pause function, replaced in tests;
    ``settle`` is how many seconds the radio is left alone between two transfers."""

    name = ""
    random_access = False
    default_baud = 9600
    timeout = 1.0
    settle = 0.0

    def __init__(self, params: dict, image_size: int, sleep=time.sleep):
        self.baud = int(params.get("baud", self.default_baud))
        self.image_size = image_size
        self.sleep = sleep


class QuanshengK5(CloneProtocol):
    """Quansheng UV-K5 family: framed, obfuscated commands with block reads and writes."""

    name = "quansheng-k5"
    random_access = True
    default_baud = 38400
    timeout = 0.5
    READ_TRIES = 6
    _XOR = bytes([22, 108, 20, 230, 46, 145, 13, 64, 33, 53, 213, 64, 19, 3, 233, 128])
    _SESSION = bytes.fromhex("6a395764")

    def __init__(self, params: dict, image_size: int, sleep=time.sleep):
        super().__init__(params, image_size, sleep)
        self.block = int(params.get("block", 128))
        self.write_limit = int(params["write_limit"])
        self.prefixes = tuple(params["firmware_prefixes"])

    @classmethod
    def obfuscate(cls, data: bytes) -> bytes:
        return bytes(b ^ cls._XOR[i % len(cls._XOR)] for i, b in enumerate(data))

    @staticmethod
    def crc16(data: bytes) -> int:
        crc = 0
        for byte in data:
            crc ^= byte << 8
            for _ in range(8):
                crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
                crc &= 0xFFFF
        return crc

    @classmethod
    def frame(cls, data: bytes) -> bytes:
        body = cls.obfuscate(data + struct.pack("<H", cls.crc16(data)))
        return struct.pack(">HBB", 0xABCD, len(data), 0) + body + b"\xdc\xba"

    def _command(self, port, data: bytes) -> bytes:
        port.write(self.frame(data))
        header = _read_exact(port, 4, "reply header")
        if header[:2] != b"\xab\xcd" or header[3] != 0:
            raise ProtocolError(f"bad reply header {header.hex()}")
        body = _read_exact(port, header[2], "reply body")
        footer = _read_exact(port, 4, "reply footer")
        if footer[2:] != b"\xdc\xba":
            raise ProtocolError(f"bad reply footer {footer.hex()}")
        return self.obfuscate(body)

    def hello(self, port) -> str:
        reply = self._command(port, b"\x14\x05\x04\x00" + self._SESSION)
        if reply[:2] == b"\x18\x05":
            raise ProtocolError("the radio is in its firmware update mode; restart it normally")
        if reply[:2] != b"\x15\x05":
            raise ProtocolError(f"unexpected answer to hello: {reply[:4].hex()}")
        text = bytearray()
        for byte in reply[4:25]:
            if not 32 <= byte <= 126:
                break
            text.append(byte)
        return text.decode("ascii")

    def supported(self, firmware: str) -> bool:
        return firmware.startswith(self.prefixes)

    def _ask_block(self, port, addr: int, size: int) -> bytes:
        reply = self._command(port, b"\x1b\x05\x08\x00" + struct.pack("<HBB", addr, size, 0) + self._SESSION)
        if reply[:2] != b"\x1c\x05" or struct.unpack("<H", reply[4:6])[0] != addr or len(reply) - 8 != size:
            raise ProtocolError(f"bad answer to the read of {addr:#06x}")
        return reply[8:]

    def read_block(self, port, addr: int, size: int) -> bytes:
        """Ask for a block until two answers agree: the radio sends ff ff in place of a checksum."""
        answers = set()
        problem = f"the answers to the read of {addr:#06x} keep changing"
        for _ in range(self.READ_TRIES):
            try:
                answer = self._ask_block(port, addr, size)
            except ProtocolError as exc:
                problem = str(exc)
                while port.read(256):   # the rest of a damaged answer
                    pass
                continue
            if answer in answers:
                return answer
            answers.add(answer)
        raise ProtocolError(f"{problem}; check the cable and its plug")

    def write_block(self, port, addr: int, data: bytes) -> None:
        cmd = b"\x1d\x05" + struct.pack("<BBHBB", len(data) + 8, 0, addr, len(data), 1) + self._SESSION + data
        reply = self._command(port, cmd)
        if reply[:1] != b"\x1e" or struct.unpack("<H", reply[4:6])[0] != addr:
            raise ProtocolError(f"the radio did not accept the block at {addr:#06x}")

    def download(self, port) -> Download:
        port.timeout = self.timeout
        firmware = self.hello(port)
        image = b"".join(self.read_block(port, addr, self.block)
                         for addr in range(0, self.image_size, self.block))
        return Download(image, {"firmware": firmware, "firmware_supported": self.supported(firmware)})

    def upload(self, port, base: bytes, image: bytes, info: dict) -> dict:
        port.timeout = self.timeout
        firmware = self.hello(port)
        if not self.supported(firmware):
            raise ProtocolError(f"firmware {firmware!r} is not one this protocol knows; nothing was written")
        if firmware != info.get("firmware"):
            raise ProtocolError(f"the radio runs firmware {firmware!r} but the backup came from "
                                f"{info.get('firmware')!r}; take a new backup")
        blocks = changed_blocks(base, image, self.block, [(0, self.write_limit)], lambda a: a)
        for addr in blocks:
            if self.read_block(port, addr, self.block) != base[addr:addr + self.block]:
                raise ProtocolError(f"the radio's memory at {addr:#06x} no longer matches the backup; "
                                    "take a new backup; nothing was written")
        for addr in blocks:
            self.write_block(port, addr, image[addr:addr + self.block])
        mismatched = [addr for addr in blocks
                      if self.read_block(port, addr, self.block) != image[addr:addr + self.block]]
        port.write(self.frame(b"\xdd\x05\x00\x00"))
        if mismatched:
            raise ProtocolError(f"read-back differs after writing at {', '.join(f'{a:#06x}' for a in mismatched)}")
        return {"blocks_written": len(blocks), "verified": True}


class BaofengUv5r(CloneProtocol):
    """Baofeng UV-5R family: identification magic, then 'S' reads and 'X' writes.

    Models that lay out their channels differently can answer to the same magic; with
    ``firmware_markers`` only a radio whose firmware version contains one is written, or
    whose version is exactly the ``checked_firmware`` of the station config."""

    name = "baofeng-uv5r"
    random_access = True
    settle = 5.0   # a UV-82 did not answer a read begun right after another; after 5 s it did
    MAIN_END = 0x1800
    AUX_START, AUX_END = 0x1EC0, 0x2000
    IDENT_LEN = 8

    def __init__(self, params: dict, image_size: int, sleep=time.sleep):
        super().__init__(params, image_size, sleep)
        self.idents = [bytes.fromhex(i) for i in params["idents"]]
        self.firmware_markers = tuple(params.get("firmware_markers", ()))
        self.checked_firmware = params.get("checked_firmware", "")
        self.write_ranges = [tuple(r) for r in params["write_ranges"]]

    def to_image(self, addr: int) -> int:
        if addr < self.MAIN_END:
            return addr + self.IDENT_LEN
        return self.IDENT_LEN + self.MAIN_END + (addr - self.AUX_START)

    def _ident_once(self, port, magic: bytes) -> bytes:
        for byte in magic:
            port.write(bytes([byte]))
            self.sleep(0.01)
        if port.read(1) != b"\x06":
            raise ProtocolError("no answer to the identification")
        port.write(b"\x02")
        reply = b""
        for _ in range(12):
            byte = port.read(1)
            reply += byte
            if byte in (b"\xdd", b""):
                break
        if len(reply) == 12:
            reply = bytes([reply[0], reply[3], reply[5]]) + reply[7:]
        elif len(reply) != 8:
            raise ProtocolError(f"unexpected identification {reply.hex()}")
        port.write(b"\x06")
        if port.read(1) != b"\x06":
            raise ProtocolError("the radio refused to clone")
        return reply

    def ident(self, port) -> bytes:
        error = None
        for magic in self.idents:
            try:
                return self._ident_once(port, magic)
            except ProtocolError as exc:
                error = exc
                self.sleep(2)
        raise ProtocolError(f"radio not identified ({error}); check the cable and that the radio is on")

    def read_block(self, port, addr: int, size: int, first: bool) -> bytes:
        port.write(struct.pack(">BHB", ord("S"), addr, size))
        if not first and port.read(1) != b"\x06":
            raise ProtocolError(f"the radio refused the read of {addr:#06x}")
        header = _read_exact(port, 4, f"header of block {addr:#06x}")
        if header != struct.pack(">BHB", ord("X"), addr, size):
            raise ProtocolError(f"unexpected block header {header.hex()}")
        data = _read_exact(port, size, f"block {addr:#06x}")
        port.write(b"\x06")
        self.sleep(0.05)
        return data

    def supported(self, version: str) -> bool:
        if self.checked_firmware and version == self.checked_firmware:
            return True
        return any(marker in version for marker in self.firmware_markers)

    def _version(self, port) -> tuple[str, bool]:
        self.read_block(port, 0x1E80, 0x40, True)
        block = self.read_block(port, 0x1EC0, 0x40, False)
        last = self.read_block(port, 0x1FC0, 0x40, False)
        return block[48:62].decode("latin-1").strip("\x00\xff "), last[15:16] == b"\xff"

    def download(self, port) -> Download:
        port.timeout = self.timeout
        ident = self.ident(port)
        version, dropped = self._version(port)
        data = [ident]
        for addr in range(0, self.MAIN_END, 0x40):
            data.append(self.read_block(port, addr, 0x40, False))
        aux_step_end = 0x1FC0 if dropped else self.AUX_END
        for addr in range(self.AUX_START, aux_step_end, 0x40):
            data.append(self.read_block(port, addr, 0x40, False))
        for addr in range(aux_step_end, self.AUX_END, 0x10):
            data.append(self.read_block(port, addr, 0x10, False))
        image = b"".join(data)
        if len(image) != self.image_size:
            raise ProtocolError(f"read {len(image)} bytes, expected {self.image_size}")
        info = {"ident": ident.hex(), "version": version}
        if self.firmware_markers:
            info["firmware_supported"] = self.supported(version)
        return Download(image, info)

    def upload(self, port, base: bytes, image: bytes, info: dict) -> dict:
        port.timeout = self.timeout
        ident = self.ident(port)
        if ident != base[:self.IDENT_LEN] or image[:self.IDENT_LEN] != base[:self.IDENT_LEN]:
            raise ProtocolError("the radio identifies differently from the backup; take a new backup")
        version, _ = self._version(port)
        if self.firmware_markers and not self.supported(version):
            raise ProtocolError(f"firmware {version!r} is not one this definition knows; nothing was written "
                                "(RADIOS.md, memory.firmware, says how to check the model by hand)")
        if version != info.get("version"):
            raise ProtocolError("the radio's firmware version differs from the backup's; take a new backup")
        blocks = changed_blocks(base, image, 0x10, self.write_ranges, self.to_image)
        for addr in sorted({a - a % 0x40 for a in blocks}):
            off = self.to_image(addr)
            if self.read_block(port, addr, 0x40, False) != base[off:off + 0x40]:
                raise ProtocolError(f"the radio's memory at {addr:#06x} no longer matches the backup; "
                                    "take a new backup; nothing was written")
        for addr in blocks:
            off = self.to_image(addr)
            port.write(struct.pack(">BHB", ord("X"), addr, 0x10) + image[off:off + 0x10])
            self.sleep(0.05)
            if port.read(1) != b"\x06":
                raise ProtocolError(f"the radio refused the block at {addr:#06x}; it may be partly written")
        return {"blocks_written": len(blocks), "verified": False}


class YaesuClone(CloneProtocol):
    """Yaesu clone mode: the radio starts the transfer and the image moves in fixed blocks."""

    name = "yaesu-clone"
    default_baud = 38400
    timeout = 0.25
    ACK = 0x06

    def __init__(self, params: dict, image_size: int, sleep=time.sleep):
        super().__init__(params, image_size, sleep)
        self.blocks = [int(b) for b in params["blocks"]]
        self.chunk = int(params.get("chunk", 32))
        self.chunk_delay = float(params.get("chunk_delay_s", 0.03))
        self.start_timeout = float(params.get("start_timeout_s", 60))
        if sum(self.blocks) != image_size:
            raise ProtocolError("protocol blocks do not add up to the image size")

    def _read_block(self, port, count: int, patience: int) -> bytes:
        data = b""
        idle = 0
        while len(data) < count and idle < patience:
            chunk = port.read(count - len(data))
            if chunk:
                if not data and chunk[0] == self.ACK:
                    chunk = chunk[1:]   # an ack echoed by a two-wire cable
                data += chunk
                idle = 0
            else:
                idle += 1
        return data

    def download(self, port) -> Download:
        port.timeout = self.timeout
        parts = []
        for number, size in enumerate(self.blocks):
            patience = int(self.start_timeout / self.timeout) if number == 0 else int(2 / self.timeout)
            data = self._read_block(port, size, patience)
            if len(data) != size:
                if number == 0 and not data:
                    raise ProtocolError("nothing received: put the radio in clone mode and start sending")
                raise ProtocolError(f"block {number + 1}: got {len(data)} of {size} bytes")
            parts.append(data)
            if number < len(self.blocks) - 1:
                port.write(bytes([self.ACK]))
        return Download(b"".join(parts), {})

    def upload(self, port, base: bytes, image: bytes, info: dict) -> dict:
        port.timeout = self.timeout
        pos = 0
        for number, size in enumerate(self.blocks):
            data = image[pos:pos + size]
            if number < len(self.blocks) - 1:
                port.write(data)
                reply = port.read(1)
                if reply and reply[0] != self.ACK:
                    reply = port.read(size)   # our block echoed by a two-wire cable, then the ack
                if not reply:
                    raise ProtocolError("no answer: put the radio in clone mode and set it to receive first")
                if reply[-1] != self.ACK:
                    raise ProtocolError(f"the radio did not acknowledge block {number + 1}")
            else:
                for i in range(0, size, self.chunk):
                    port.write(data[i:i + self.chunk])
                    self.sleep(self.chunk_delay)
            pos += size
        port.read(pos)   # whatever a two-wire cable echoed
        return {"blocks_written": len(self.blocks), "verified": False}


@dataclass(frozen=True)
class Segment:
    """A part of the radio's memory kept in the image.

    A plain segment is ``size`` bytes at ``radio``. An item segment holds ``count``
    items of ``item_size`` bytes, ``per_bank`` of them ``bank_stride`` apart; with
    ``enabled_by`` only the items whose bit is set in that plain segment (a bitmap,
    lowest bit first) are read."""
    name: str
    image: int
    radio: int
    size: int = 0
    item_size: int = 0
    count: int = 0
    per_bank: int = 0
    bank_stride: int = 0
    enabled_by: str = ""
    writable: bool = False

    @property
    def length(self) -> int:
        return self.item_size * self.count if self.item_size else self.size

    def radio_address(self, offset: int) -> int:
        """Radio address of an image offset inside this segment."""
        rel = offset - self.image
        if not self.item_size:
            return self.radio + rel
        item, within = divmod(rel, self.item_size)
        per_bank = self.per_bank or self.count
        return self.radio + (item // per_bank) * self.bank_stride + (item % per_bank) * self.item_size + within


class Anytone(CloneProtocol):
    """AnyTone DMR radios (AT-D878UV family): program mode, then 16-byte reads and writes
    anywhere in a large, sparse memory."""

    name = "anytone"
    random_access = True
    default_baud = 115200
    BLOCK = 16

    def __init__(self, params: dict, image_size: int, sleep=time.sleep):
        super().__init__(params, image_size, sleep)
        self.models = tuple(params["models"])
        self.segments = [Segment(**raw) for raw in params["segments"]]
        names = {seg.name: seg for seg in self.segments}
        for seg in self.segments:
            if seg.image + seg.length > image_size:
                raise ProtocolError(f"segment {seg.name} runs past the end of the image")
            if seg.enabled_by and (seg.enabled_by not in names or names[seg.enabled_by].item_size):
                raise ProtocolError(f"segment {seg.name}: enabled_by must name a plain segment")
            if seg.item_size % self.BLOCK or seg.image % self.BLOCK or seg.length % self.BLOCK:
                raise ProtocolError(f"segment {seg.name} is not aligned to {self.BLOCK} bytes")
        self._by_name = names

    def _exchange(self, port, data: bytes, count: int, what: str) -> bytes:
        port.write(data)
        return _read_exact(port, count, what)

    def _enter(self, port) -> dict:
        if self._exchange(port, b"PROGRAM", 3, "program mode") != b"QX\x06":
            raise ProtocolError("the radio did not enter program mode")
        reply = self._exchange(port, b"\x02", 16, "identification")
        if reply[:1] != b"I" or reply[15] != 0x06:
            raise ProtocolError("unexpected identification")
        info = {"model": reply[1:8].rstrip(b"\x00 ").decode("latin-1"),
                "version": reply[9:15].rstrip(b"\x00 ").decode("latin-1")}
        if info["model"] not in self.models:
            self._leave(port)
            raise ProtocolError(f"the radio says it is {info['model']}, not {' or '.join(self.models)}")
        return info

    def _leave(self, port) -> None:
        port.write(b"END")
        port.read(1)

    def read_block(self, port, addr: int) -> bytes:
        reply = self._exchange(port, b"R" + addr.to_bytes(4, "big") + bytes([self.BLOCK]), 24, f"read of {addr:#010x}")
        if (reply[:1] != b"W" or int.from_bytes(reply[1:5], "big") != addr or reply[5] != self.BLOCK
                or sum(reply[1:22]) & 0xFF != reply[22] or reply[23] != 0x06):
            raise ProtocolError(f"bad answer to the read of {addr:#010x}")
        return reply[6:22]

    def write_block(self, port, addr: int, data: bytes) -> None:
        frame = b"W" + addr.to_bytes(4, "big") + bytes([self.BLOCK]) + data
        if self._exchange(port, frame + bytes([sum(frame[1:]) & 0xFF, 0x06]), 1, f"write of {addr:#010x}") != b"\x06":
            raise ProtocolError(f"the radio did not accept the block at {addr:#010x}")

    def _blocks(self, image: bytes | bytearray, seg: Segment):
        """Image offsets of the blocks of a segment that are in use."""
        if not seg.item_size or not seg.enabled_by:
            return range(seg.image, seg.image + seg.length, self.BLOCK)
        bitmap = self._by_name[seg.enabled_by]
        offsets = []
        for item in range(seg.count):
            if image[bitmap.image + item // 8] >> (item % 8) & 1:
                start = seg.image + item * seg.item_size
                offsets.extend(range(start, start + seg.item_size, self.BLOCK))
        return offsets

    def _segment_of(self, offset: int) -> Segment | None:
        for seg in self.segments:
            if seg.image <= offset < seg.image + seg.length:
                return seg
        return None

    def download(self, port) -> Download:
        port.timeout = self.timeout
        info = self._enter(port)
        image = bytearray(b"\xff" * self.image_size)
        try:
            for seg in sorted(self.segments, key=lambda s: bool(s.enabled_by)):
                for off in self._blocks(image, seg):
                    image[off:off + self.BLOCK] = self.read_block(port, seg.radio_address(off))
        finally:
            self._leave(port)
        return Download(bytes(image), info)

    def upload(self, port, base: bytes, image: bytes, info: dict) -> dict:
        port.timeout = self.timeout
        changed = [off for off in range(0, self.image_size, self.BLOCK)
                   if base[off:off + self.BLOCK] != image[off:off + self.BLOCK]]
        for off in changed:
            seg = self._segment_of(off)
            if seg is None or not seg.writable:
                raise ProtocolError(f"the edit changes image offset {off:#08x}, outside the writable "
                                    "segments; nothing was written")
        read_in_base = {off for seg in self.segments for off in self._blocks(base, seg)}
        found = self._enter(port)
        try:
            backup = {key: info.get(key) for key in found}
            if found != backup:
                raise ProtocolError(f"the radio reports {found['model']} {found['version']} but the backup came "
                                    f"from {backup['model']} {backup['version']}; take a new backup")
            for off in changed:
                if off in read_in_base:
                    seg = self._segment_of(off)
                    if self.read_block(port, seg.radio_address(off)) != base[off:off + self.BLOCK]:
                        raise ProtocolError(f"the radio's memory at {seg.radio_address(off):#010x} no longer "
                                            "matches the backup; take a new backup; nothing was written")
            for off in changed:
                self.write_block(port, self._segment_of(off).radio_address(off), image[off:off + self.BLOCK])
            mismatched = [off for off in changed
                          if self.read_block(port, self._segment_of(off).radio_address(off))
                          != image[off:off + self.BLOCK]]
        finally:
            self._leave(port)
        if mismatched:
            raise ProtocolError("read-back differs after writing at "
                                + ", ".join(f"{self._segment_of(o).radio_address(o):#010x}" for o in mismatched))
        return {"blocks_written": len(changed), "verified": True}


PROTOCOLS = {cls.name: cls for cls in (QuanshengK5, BaofengUv5r, YaesuClone, Anytone)}


def protocol_for(params: dict, image_size: int, sleep=time.sleep):
    try:
        cls = PROTOCOLS[params["name"]]
    except KeyError:
        raise ProtocolError(f"unknown protocol {params.get('name')!r}; known: {', '.join(PROTOCOLS)}") from None
    return cls(params, image_size, sleep)
