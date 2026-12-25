"""Serial ports with a simulated radio behind them, one per clone protocol.

Each fake answers the way the protocol documentation describes the radio, keeps its
memory in a bytearray, and records what was written to it.
"""

import struct

from rigwarden.memory.protocols import QuanshengK5


class FakePort:
    def __init__(self):
        self.timeout = 0.0
        self.output = bytearray()
        self.closed = False

    def read(self, count: int) -> bytes:
        data = bytes(self.output[:count])
        del self.output[:count]
        return data

    def close(self):
        self.closed = True


class FakeK5(FakePort):
    """A UV-K5 on stock firmware."""

    def __init__(self, eeprom: bytes, firmware: str = "k5_2.01.26"):
        super().__init__()
        self.eeprom = bytearray(eeprom)
        self.firmware = firmware
        self.writes: list[int] = []
        self.reset = False
        self.bad_crc = 0

    def _reply(self, data: bytes):
        body = QuanshengK5.obfuscate(data + b"\xff\xff")
        self.output += struct.pack(">HBB", 0xABCD, len(data), 0) + body + b"\xdc\xba"

    def write(self, data: bytes):
        assert data[:2] == b"\xab\xcd" and data[-2:] == b"\xdc\xba"
        length = data[2]
        plain = QuanshengK5.obfuscate(data[4:4 + length + 2])
        cmd, crc = plain[:length], struct.unpack("<H", plain[length:])[0]
        if QuanshengK5.crc16(cmd) != crc:
            self.bad_crc += 1
            return
        kind = cmd[:2]
        if kind == b"\x14\x05":
            self._reply(b"\x15\x05\x24\x00" + self.firmware.encode().ljust(16, b"\x00") + bytes(20))
        elif kind == b"\x1b\x05":
            addr, size = struct.unpack("<HB", cmd[4:7])
            self._reply(b"\x1c\x05" + struct.pack("<H", size + 4) + struct.pack("<HBB", addr, size, 0)
                        + bytes(self.eeprom[addr:addr + size]))
        elif kind == b"\x1d\x05":
            addr, size = struct.unpack("<HB", cmd[4:7])
            payload = cmd[12:12 + size]
            self.eeprom[addr:addr + size] = payload
            self.writes.append(addr)
            self._reply(b"\x1e\x05\x02\x00" + struct.pack("<H", addr))
        elif kind == b"\xdd\x05":
            self.reset = True


class FakeUv5r(FakePort):
    """A UV-5R answering to one identification magic.

    Timing as logged on a UV-82: the ack that ends a block read is answered only when the
    next command arrives, and a write gets one ack of its own. A write at an address in
    ``refuse`` gets no answer."""

    def __init__(self, memory: bytes, magic: bytes, ident: bytes, refuse=()):
        super().__init__()
        assert len(memory) == 0x2000
        self.memory = bytearray(memory)
        self.magic = magic
        self.ident_reply = ident
        self.refuse = refuse
        self.state = "magic"
        self.buffer = bytearray()
        self.after_block = False
        self.writes: list[int] = []
        self.reads: list[int] = []

    def power_cycle(self):
        """Back to waiting for the identification, as after turning the radio off and on."""
        self.state, self.after_block = "magic", False
        self.buffer.clear()
        self.output.clear()

    def write(self, data: bytes):
        self.buffer += data
        while self._step():
            pass

    def _step(self) -> bool:
        buf = self.buffer
        if self.state == "magic":
            if len(buf) >= len(self.magic) and bytes(buf[-len(self.magic):]) == self.magic:
                buf.clear()
                self.output += b"\x06"
                self.state = "ident"
                return True
            del buf[:max(0, len(buf) - len(self.magic))]
            return False
        if not buf:
            return False
        if self.state == "ident":
            assert buf.pop(0) == 0x02
            self.output += self.ident_reply
            self.state = "confirm"
            return True
        if self.state == "confirm":
            assert buf.pop(0) == 0x06
            self.output += b"\x06"
            self.state = "commands"
            return True
        if buf[0] == 0x06:
            buf.pop(0)
            self.after_block = True
            return True
        if buf[0] == ord("S") and len(buf) >= 4:
            addr, size = struct.unpack(">HB", bytes(buf[1:4]))
            del buf[:4]
            if self.after_block:
                self.output += b"\x06"
                self.after_block = False
            self.reads.append(addr)
            self.output += struct.pack(">BHB", ord("X"), addr, size) + self.memory[addr:addr + size]
            return True
        if buf[0] == ord("X") and len(buf) >= 4:
            addr, size = struct.unpack(">HB", bytes(buf[1:4]))
            if len(buf) < 4 + size:
                return False
            data = buf[4:4 + size]
            del buf[:4 + size]
            self.after_block = False
            if addr in self.refuse:
                return True
            self.memory[addr:addr + size] = data
            self.writes.append(addr)
            self.output += b"\x06"
            return True
        return False


class FakeFt70(FakePort):
    """A radio in Yaesu clone mode, either sending its image or waiting to receive one.
    With echo, every byte the computer sends comes back first, as on a two-wire cable."""

    def __init__(self, image: bytes, sending: bool, blocks=(10, 65217), echo: bool = False):
        super().__init__()
        self.image = bytes(image)
        self.blocks = list(blocks)
        self.sending = sending
        self.echo = echo
        self.received = bytearray()
        if sending:
            self.output += self.image[:self.blocks[0]]

    def write(self, data: bytes):
        if self.echo:
            self.output += data
        if self.sending:
            if data == b"\x06":
                self.output += self.image[self.blocks[0]:]
            return
        before = len(self.received)
        self.received += data
        if before < self.blocks[0] <= len(self.received):
            self.output += b"\x06"


class FakeAnytone(FakePort):
    """An AnyTone DMR radio: program mode, identification, then 16-byte reads and writes
    in a sparse memory that reads as 0xFF where nothing was written."""

    def __init__(self, model: str = "D878UV2", version: str = "V100"):
        super().__init__()
        self.model, self.version = model, version
        self.memory: dict[int, bytes] = {}
        self.buffer = bytearray()
        self.program = False
        self.writes: list[int] = []

    def peek(self, addr: int, size: int) -> bytes:
        return b"".join(self.memory.get(a, b"\xff" * 16) for a in range(addr, addr + size, 16))

    def poke(self, addr: int, data: bytes) -> None:
        for i in range(0, len(data), 16):
            self.memory[addr + i] = bytes(data[i:i + 16])

    def write(self, data: bytes):
        self.buffer += data
        buf = self.buffer
        while buf:
            if not self.program:
                if bytes(buf[:7]) != b"PROGRAM":
                    return
                del buf[:7]
                self.program = True
                self.output += b"QX\x06"
            elif buf[0] == 0x02:
                del buf[:1]
                self.output += (b"I" + self.model.encode().ljust(7, b"\x00") + b"\x07"
                                + self.version.encode().ljust(6, b"\x00") + b"\x06")
            elif bytes(buf[:3]) == b"END":
                del buf[:3]
                self.program = False
                self.output += b"\x06"
            elif buf[0] == ord("R") and len(buf) >= 6:
                addr = int.from_bytes(buf[1:5], "big")
                del buf[:6]
                body = addr.to_bytes(4, "big") + b"\x10" + self.peek(addr, 16)
                self.output += b"W" + body + bytes([sum(body) & 0xFF, 0x06])
            elif buf[0] == ord("W") and len(buf) >= 24:
                frame = bytes(buf[:24])
                del buf[:24]
                addr = int.from_bytes(frame[1:5], "big")
                assert sum(frame[1:22]) & 0xFF == frame[22] and frame[23] == 0x06
                self.poke(addr, frame[6:22])
                self.writes.append(addr)
                self.output += b"\x06"
            else:
                return
