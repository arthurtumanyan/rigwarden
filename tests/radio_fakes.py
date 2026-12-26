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


class FakeDock(FakeK5):
    """A UV-K6 with the Quansheng Dock firmware, whose clock is a little fast."""

    def __init__(self, eeprom: bytes, firmware: str = "EGZUMER0_32_21q", speeds=range(38700, 39400)):
        super().__init__(eeprom, firmware)
        self.speeds, self.baudrate = speeds, 38400
        self.frequency, self.pressed, self.held = 14_550_000, [], None
        self.remote, self.sweeping = False, None
        self.lose_sweep = self.half = False
        self.vox = self.f_pending = self.transmitting = self.receiving = False
        self.busy_on: set[int] = set()      # frequencies in 10 Hz on which a signal is heard
        self.morse: list[tuple] = []
        self.morse_result, self.morse_goes_on, self.morse_lost = 0, False, False

    def _draw(self, kind, start, line, text):
        if self.remote:
            self.output += bytes([0xB5, kind, start, line, 7, len(text)]) + text

    def _status(self):
        """The firmware gives the battery as the size and lets as many bytes of its memory follow."""
        self.output += bytes([0xB5, 6, int(self.transmitting) | (self.receiving or self.frequency in self.busy_on) << 1, self.vox << 2 | self.f_pending << 4, 0, 195]) + bytes(195)

    def read(self, count: int) -> bytes:
        if self.remote and not self.output:
            self._status()
        if self.sweeping and len(self.output) < 400 and not self.lose_sweep:
            middle, step, steps = self.sweeping
            for first in range(0, steps, 100):
                size = min(100, steps - first)
                freqs = [middle + (n - (steps >> 1)) * step for n in range(first, first + size)]
                levels = bytes(200 if f == 43_350_000 else 60 for f in freqs)
                self._reply(b"\x08\x09\x66\x00" + bytes([size, first // 100]) + levels.ljust(100, b"\0"))
        return super().read(count)

    def write(self, data: bytes):
        if self.baudrate not in self.speeds:
            self.half = True   # a garbled message waits for more and swallows the next one
            return
        if self.half:
            self.half = False
            return
        cmd = QuanshengK5.obfuscate(data[4:4 + data[2]])
        kind, body = struct.unpack("<H", cmd[:2])[0], cmd[4:]
        assert kind in (0x0514, 0x051B, 0x0527, 0x0801, 0x0803, 0x0808, 0x0809, 0x0890), hex(kind)
        if self.transmitting and self.morse_goes_on:   # any command ends it
            self.transmitting = self.morse_goes_on = False
            self._reply(b"\x90\x09\x04\x00" + struct.pack("<BBH", 3, 0, 1500))
            return
        if self.sweeping and kind != 0x0809:
            self.sweeping = None
            return
        if kind == 0x0514:
            self.remote = body[:4] == b"\x78\x56\x34\x12"
        if kind == 0x0527:
            self._reply(b"\x28\x05\x04\x00" + struct.pack("<HBB", 120, 50, 3))
        elif kind == 0x0801:
            key = body[0] & 31
            assert key not in (16, 17, 18)   # PTT and the side keys
            if key == 19:
                self.held = None
            else:
                self.pressed.append(key)
                self.vox |= self.f_pending and key == 7
                self.f_pending = key == 15
                self.held = None if body[0] & 32 else key
                self._draw(5, 0, 0, b"")
                self._draw(0, 57, 2, b"25.00kHz")
                self._draw(1, 0, 1, b"Sql")
                self._draw(0, 0, 2, b"Step")
        elif kind == 0x0803:
            self.output += b"\xef" + bytes([0xFF]) + bytes(1023)
        elif kind == 0x0890:
            freq, seconds, wpm, power, _, text = struct.unpack("<IBBBB48s", body)
            assert self.firmware.endswith("m") and 1 <= seconds <= 60 and 8 <= wpm <= 25 and power <= 2 and not text[47]
            if freq != self.frequency:
                self._reply(b"\x90\x09\x04\x00" + struct.pack("<BBH", 1, 0, 0))
                return
            self.morse.append((text.rstrip(b"\0").decode(), freq * 10, seconds, wpm, power))
            if self.morse_goes_on:
                self.transmitting = True
            elif not self.morse_lost:
                self._reply(b"\x90\x09\x04\x00" + struct.pack("<BBH", self.morse_result, 0, 9000))
        elif kind in (0x0808, 0x0809):
            middle, step, steps = struct.unpack("<IIH", body[:10])
            if steps:
                assert steps < 0x300
                self.sweeping = (middle, step, steps | 1)
            else:
                self.frequency, self.sweeping = middle, None
        else:
            super().write(data)


class FakeK5Bootloader(FakePort):
    """A UV-K5 in its firmware update mode, with the rules read from bootloader 2.00.06.
    ``lose_answers`` and ``lose_blocks`` name transfers, counted from 0, that get lost."""

    def __init__(self, version: str = "2.00.06", lose_answers=(), lose_blocks=(), garbled=(), speeds=range(37000, 40001),
                 hears=range(37800, 39001), lose_openings=0):
        super().__init__()
        self.speeds, self.hears, self.baudrate = speeds, hears, 38400
        self.probes, self.lose_openings = 0, lose_openings
        self.version, self.garbled = version, list(garbled)
        self.lose_answers, self.lose_blocks = set(lose_answers), set(lose_blocks)
        self.flash = bytearray(b"\x55" * 0xF000)
        self.open = False
        self.state, self.last, self.count, self.session = "idle", 0, 0, b""
        self.transfers = 0
        self.erased = 0

    def _reply(self, data: bytes):
        self.output += (b"\xab\xcd" + struct.pack("<H", len(data)) + QuanshengK5.obfuscate(data + b"\xff\xff")
                        + b"\xdc\xba")

    def read(self, count: int) -> bytes:
        if not self.output and self.garbled:
            self._reply(b"\x18\x05\x20\x00" + bytes(16) + self.garbled.pop(0).encode().ljust(16, b"\x00"))
        elif not self.output and self.state == "idle":
            self._reply(b"\x18\x05\x20\x00" + bytes(16) + self.version.encode().ljust(16, b"\x00") if self.version
                        else b"\x18\x05\x00\x00" + bytes(16))
        data = super().read(count)
        return data if self.baudrate in self.speeds else bytes(b | 0x80 if i % 9 == 4 else b for i, b in enumerate(data))

    def write(self, data: bytes):
        if self.baudrate not in self.hears:
            return
        length = struct.unpack("<H", data[2:4])[0]
        plain = QuanshengK5.obfuscate(data[4:4 + length + 2])
        cmd = plain[:length]
        assert data[:2] == b"\xab\xcd" and data[-2:] == b"\xdc\xba" and len(data) == length + 8
        assert struct.unpack("<H", plain[length:])[0] == QuanshengK5.crc16(cmd)
        if cmd[:2] == b"\x30\x05" and self.lose_openings:
            self.lose_openings -= 1
        elif cmd[:2] == b"\x30\x05":
            self.open |= cmd[4:5] in (b"*", self.version[:1].encode())
        elif cmd[:2] == b"\x19\x05":
            if cmd[8:10] != b"\x00\x00" and (not self.open or self.state == "idle"):
                self.probes += 1
                if not self.open:
                    self._reply(b"\x1a\x05\x08\x00" + bytes(6) + b"\x01\x00")
                return
            transfer, self.transfers = self.transfers, self.transfers + 1
            if transfer not in self.lose_blocks:
                self._block(cmd, transfer not in self.lose_answers)
        else:
            raise AssertionError(f"unexpected command {cmd[:2].hex()}")

    def _block(self, cmd: bytes, answered: bool):
        number, count = struct.unpack("<HH", cmd[8:12])
        refusal = b"\x1a\x05\x08\x00" + bytes(6) + b"\x01\x00"
        if not self.open:
            self._reply(refusal)
            return
        if number == 0:
            self.session, self.count, self.state = cmd[4:8], count, "writing"
            self.flash[:] = b"\xff" * len(self.flash)
            self.erased += 1
        elif self.state != "writing":
            return
        elif number != self.last + 1 or cmd[4:8] != self.session:
            self.state = "failed"
            self._reply(refusal)
            return
        assert number < 240   # the bootloader itself does not check this
        self.flash[number * 256:number * 256 + 256] = cmd[16:272]
        self.last = number
        if answered:
            self._reply(b"\x1a\x05\x08\x00" + self.session + struct.pack("<HBB", number, 0, 0))
        if number + 1 == self.count:
            self.state = "done"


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
    in a sparse memory that reads as 0xFF where nothing was written. As a real D878UVII, it
    stores what it was sent when END restarts it, replaces whole banks, and drops it all when
    a block is read after a write."""

    BANK = 0x20000

    def __init__(self, model: str = "D878UV2", version: str = "V100"):
        super().__init__()
        self.model, self.version = model, version
        self.memory: dict[int, bytes] = {}
        self.received: dict[int, bytes] = {}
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
                banks = {addr // self.BANK for addr in self.received}
                self.memory = {addr: data for addr, data in self.memory.items() if addr // self.BANK not in banks}
                self.memory.update(self.received)
                self.received.clear()
                self.output += b"\x06"
            elif buf[0] == ord("R") and len(buf) >= 6:
                addr = int.from_bytes(buf[1:5], "big")
                del buf[:6]
                self.received.clear()
                body = addr.to_bytes(4, "big") + b"\x10" + self.peek(addr, 16)
                self.output += b"W" + body + bytes([sum(body) & 0xFF, 0x06])
            elif buf[0] == ord("W") and len(buf) >= 24:
                frame = bytes(buf[:24])
                del buf[:24]
                addr = int.from_bytes(frame[1:5], "big")
                assert sum(frame[1:22]) & 0xFF == frame[22] and frame[23] == 0x06
                assert addr % self.BANK != self.BANK - 16   # the radio's own mark
                self.received[addr] = frame[6:22]
                self.writes.append(addr)
                self.output += b"\x06"
            else:
                return


class FakeDm1702(FakePort):
    """A Baofeng DM-1702 on its USB port: identification, information items, then reads and
    writes of its flash. The codeplug blocks lie wherever ``blocks`` puts them."""

    AREA = (0x001000, 0x0C8FFF)

    def __init__(self, blocks: dict[int, bytes], model: str = "DMR1702", firmware: str = "V02.02.023"):
        super().__init__()
        self.model, self.firmware = model, firmware
        self.password = False
        self.flash = bytearray(b"\xff" * 0x100000)
        for addr, data in blocks.items():
            self.flash[addr:addr + len(data)] = data
        self.session = self.memory = False
        self.awaiting_ack = False
        self.refuse_write_at = -1
        self.writes: list[int] = []

    def _answer(self, data: bytes):
        self.output += data
        self.awaiting_ack = True

    def write(self, data: bytes):
        data = bytes(data)
        if self.awaiting_ack:
            assert data == b"\x06"
            self.awaiting_ack = False
            self.output += b"\x06"
        elif data == b"PSEARCH":
            self.session = True
            self.output += b"\x06" + self.model.encode()
        elif not self.session:
            return
        elif data == b"PASSSTA":
            self.output += b"\x50\x00\x01" if self.password else b"\x50\x00\x00"
        elif data == b"SYSINFO":
            self.output += b"\x06"
        elif data[:1] == b"V":
            item = data[4]
            reply = {1: self.firmware.encode() + b"\x00", 10: struct.pack("<II", *self.AREA),
                     13: b"\x00" + b"\xff" * 9}[item]
            self._answer(bytes([0x56, item, len(reply)]) + reply)
        elif data == b"\xff\xff\xff\xff\x0c" + self.model.encode():
            self.memory = True
            self.output += b"\x06"
        elif data == b"\x02" and self.memory:
            self._answer(b"\xff" * 8)
        elif data == b"\x06":
            self.session = self.memory = False
        elif self.memory and data[:1] in (b"R", b"W"):
            head = 5 if self.model == "DMR1702" else 6
            addr, size = int.from_bytes(data[1:4], "little"), int.from_bytes(data[4:head], "little")
            assert size <= (64 if self.model == "DMR1702" else 256)
            if data[:1] == b"R":
                assert len(data) == head
                self._answer(b"W" + data[1:head] + self.flash[addr:addr + size])
            else:
                assert len(data) == head + size
                if addr == self.refuse_write_at:
                    self.output += b"\x02"
                    return
                self.flash[addr:addr + size] = data[head:]
                self.writes.append(addr)
                self.output += b"\x06"
        else:
            raise AssertionError(f"unexpected request {data.hex()}")
