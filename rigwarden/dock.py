"""Remote control of a UV-K5 or UV-K6 that runs the Quansheng Dock firmware.

The firmware (github.com/nicsure/quansheng-dock-fw) takes key presses, reports what it draws on the
screen, measures the signal and sweeps a range over the programming cable. It can also write any
register of the radio chip, with which it could be made to transmit without an end; nothing here
sends such a command, and PTT and the side keys, which can be set to transmit, are not offered. Only a
firmware with the timed Morse command (firmware/timed-morse) transmits, as it keeps the time limit
itself.

The commands were read from the firmware's source; no code of it is included.
"""

from __future__ import annotations

import struct
import time

from .memory.protocols import ProtocolError, QuanshengK5

FIRMWARE = "EGZUMER0_"
MORSE_FIRMWARE = "EGZUMER0_32_21m"
MORSE_RESULTS = ("done", "refused", "not allowed", "stopped", "time limit")
KEYS = {**{str(n): n for n in range(10)}, "MENU": 10, "UP": 11, "DOWN": 12, "EXIT": 13, "STAR": 14, "F": 15}
STORING = {"MENU", "F"}    # they reach what changes settings; a digit held does the same as F and the digit
RELEASE = 19
DTMF_ANSWER_AT = 0x0ED3
PRESS_S = 0.15   # a shorter press was not noticed during a scan; from 0.4 s on it counts as held
RX_RANGE_HZ = (18_000_000, 1_300_000_000)
MAX_STEPS = 700            # the firmware takes fewer than 768
SCREEN_SESSION = 0x12345678   # this session number makes the firmware report its screen
PLAIN_SESSION = 0x6457396A


def dbm(rssi: int) -> float:
    """The chip counts the signal in half decibels from -160 dBm; it is not calibrated."""
    return rssi / 2 - 160


def stores_settings(keys: list[str], hold_s: float) -> bool:
    """Whether these presses can change a setting, and not only what is shown or received."""
    names = {key.upper() for key in keys}
    return bool(names & STORING) or hold_s > 0 and not names <= {"STAR", "UP", "DOWN", "EXIT"}


class Dock:
    """A session on an open port. Several commands may follow each other."""

    LISTEN_S = 1.0

    def __init__(self, port, clock=time.monotonic, sleep=time.sleep):
        self.port, self.clock, self.sleep = port, clock, sleep
        self._buffer = b""

    # Messages ---------------------------------------------------------------

    def _send(self, command: int, data: bytes = b"") -> None:
        self.port.write(QuanshengK5.frame(struct.pack("<HH", command, len(data)) + data))

    def _next(self) -> tuple[str, object] | None:
        """The next whole item in the buffer: a reply or something drawn on the screen."""
        buf = self._buffer
        while buf:
            if buf[:1] == b"\xb5" and len(buf) >= 6 and buf[1] <= 10:
                end = 6 + buf[5]   # with the status (6) the size is the battery, and as many bytes follow
                if buf[5] > 32 and buf[1] != 6:
                    buf = buf[1:]
                    continue
                if len(buf) < end:
                    break
                self._buffer = buf[end:]
                return "drawn", (buf[1], buf[2], buf[3], buf[4], buf[6:end])
            if buf[:2] == b"\xab\xcd" and len(buf) >= 4:
                end = 8 + buf[2]
                if buf[3] or len(buf) >= end and buf[end - 2:end] != b"\xdc\xba":
                    buf = buf[1:]
                    continue
                if len(buf) < end:
                    break
                self._buffer = buf[end:]
                return "reply", QuanshengK5.obfuscate(buf[4:end - 4])
            if len(buf) < 6 and buf[:1] in (b"\xb5", b"\xab"):
                break
            buf = buf[1:]
        self._buffer = buf
        return None

    def _items(self, seconds: float):
        deadline = self.clock() + seconds
        while True:
            item = self._next()
            if item is not None:
                yield item
                continue
            left = deadline - self.clock()
            if left <= 0:
                return
            self.port.timeout = min(left, 0.05)
            self._buffer += self.port.read(256)

    def _ask(self, command: int, data: bytes, reply: int, seconds: float = 0.5, tries: int = 4) -> bytes:
        for _ in range(tries):
            self._send(command, data)
            for kind, value in self._items(seconds):
                if kind == "reply" and struct.unpack("<H", value[:2])[0] == reply:
                    return value[4:]
        raise ProtocolError("the radio does not answer; press the plug fully in and turn the radio on")

    # Commands ---------------------------------------------------------------

    def hello(self, session: int = PLAIN_SESSION) -> str:
        reply = self._ask(0x0514, struct.pack("<I", session), 0x0515)
        version = reply[:16].split(b"\x00")[0].decode("ascii", "replace")
        if not version.startswith(FIRMWARE):
            raise ProtocolError(f"the radio runs {version}, not the Quansheng Dock firmware ({FIRMWARE}...)")
        return version

    def signal(self) -> dict:
        rssi, noise, glitch = struct.unpack("<HBB", self._ask(0x0527, b"", 0x0528)[:4])
        return {"rssi": rssi & 0x1FF, "dbm": dbm(rssi & 0x1FF), "noise": noise & 0x7F, "glitch": glitch}

    def press(self, keys: list[str], hold_s: float = 0.0) -> list[str]:
        """Press keys one after the other; returns the texts drawn after the last one, from the top."""
        codes = [KEYS.get(key.upper()) for key in keys]
        if not codes or len(codes) > 20 or None in codes:
            raise ProtocolError(f"name 1 to 20 keys out of {', '.join(KEYS)}")
        if not 0 <= hold_s <= 3 or hold_s and len(codes) != 1:
            raise ProtocolError("one key at a time can be held, for at most 3 seconds")
        if keys[-1].upper() == "F":
            raise ProtocolError("F waits for the next key; name both in one call")
        self.hello(SCREEN_SESSION)
        try:
            only_exit = set(codes) == {KEYS["EXIT"]}   # the way out is always open
            if not only_exit:
                if self._stays_silent("nothing was pressed")["f_pending"]:
                    raise ProtocolError("nothing was pressed: F was pressed before, and the next key would act as its "
                                        "second function; press EXIT first")
            if codes[0] == KEYS["EXIT"] and self._light_time():
                codes.insert(0, codes[0])   # hello turns the light off, and EXIT then only turns it on
            for code in codes:
                self._skim(0.1)
                self._hold(code, hold_s or PRESS_S)
            drawn = self._drawn(1.0)
            if not only_exit:
                self._stays_silent("the keys were pressed")
            return drawn
        finally:
            self.hello()

    def _setting(self, address: int) -> int | None:
        """One byte of the settings memory, once it has arrived twice alike; None when it cannot be read."""
        heard = set()
        for _ in range(4):
            try:
                reply = self._ask(0x051B, struct.pack("<HBBI", address & ~7, 8, 0, SCREEN_SESSION), 0x051C, tries=2)
            except ProtocolError:
                return None
            if len(reply) >= 12 and struct.unpack("<H", reply[:2])[0] == address & ~7:
                if (value := reply[4 + address % 8]) in heard:
                    return value
                heard.add(value)
        return None

    def _light_time(self) -> int:
        """The backlight setting; 0 means that the light is never used."""
        value = self._setting(0x0E7D)
        return 1 if value is None else value

    def state(self, seconds: float = 3.0) -> dict:
        """What the radio is doing now, from the status it sends about twice a second in a screen
        session, once two have come alike."""
        last = None
        for kind, value in self._items(seconds):
            if kind != "drawn" or value[0] != 6:
                continue
            if last == value[1:4]:
                first, second, scan = last
                return {"transmitting": bool(first & 1), "receiving": bool(first & 2), "fm_radio": bool(first & 32),
                        "vox": bool(second & 4), "keys_locked": bool(second & 8), "f_pending": bool(second & 16),
                        "scanning": scan != 0}
            last = value[1:4]
        raise ProtocolError("the radio does not report its state")

    def _stays_silent(self, when: str) -> dict:
        """Refuse a radio that transmits or is set to do so without its PTT; returns its state."""
        state, answer = self.state(), self._setting(DTMF_ANSWER_AT)
        if answer is None:
            raise ProtocolError(f"{when}: the radio's answer to DTMF calls cannot be read; end a scan with EXIT and "
                                "try again")
        if state["transmitting"]:
            raise ProtocolError(f"{when}: THE RADIO IS TRANSMITTING; release its PTT or turn it off")
        if state["vox"]:
            raise ProtocolError(f"{when}: VOX is on, so that the radio can transmit by itself; turn it off on the radio")
        if answer in (2, 3):
            raise ProtocolError(f"{when}: the radio answers DTMF calls by itself; turn that off on the radio")
        return state

    def _hold(self, code: int, seconds: float) -> None:
        try:
            self._send(0x0801, struct.pack("<BBHI", code, 0, 0, PLAIN_SESSION))
            self.sleep(seconds)
        finally:
            for _ in range(3):   # a key that stays down would block the keypad
                self._send(0x0801, struct.pack("<BBHI", RELEASE, 0, 0, PLAIN_SESSION))
                self.sleep(0.05)

    def _drawn(self, seconds: float) -> list[str]:
        lines: dict[tuple[int, int], str] = {}
        for kind, value in self._items(seconds):
            if kind == "drawn" and value[0] <= 3:
                words = value[4].decode("latin-1").strip("\x00 ")
                if words and all(32 <= ord(c) < 127 for c in words):
                    lines[value[2], value[1]] = words
        rows: dict[int, list[str]] = {}
        for (line, _), words in sorted(lines.items()):
            rows.setdefault(line, []).append(words)
        return ["  ".join(words) for _, words in sorted(rows.items())]

    def look(self) -> dict:
        """The state of the radio, for a session that only looks."""
        self.hello(SCREEN_SESSION)
        try:
            return self.state()
        finally:
            self.hello()

    def picture(self) -> list[str]:
        """The screen, 128 by 64 dots, as 32 lines of block characters. It carries no checksum, so
        single dots can be wrong."""
        self._skim(0.2)
        self._buffer = b""
        for _ in range(3):
            self._send(0x0803)
            raw, deadline = b"", self.clock() + 1.0
            while self.clock() < deadline:
                self.port.timeout = 0.1
                raw += self.port.read(2048)
                start = raw.find(b"\xef")
                if start >= 0 and len(raw) > start + 1024:
                    dots = raw[start + 1:start + 1025]
                    dot = lambda x, y: dots[y // 8 * 128 + x] >> y % 8 & 1   # noqa: E731
                    return ["".join(" \u2580\u2584\u2588"[dot(x, y) + 2 * dot(x, y + 1)] for x in range(128)).rstrip()
                            for y in range(0, 64, 2)]
        raise ProtocolError("the radio did not send its screen")

    def tune(self, freq_hz: int) -> None:
        """Set the frequency of the VFO in use, which has to be in frequency mode."""
        self._check(freq_hz, freq_hz)
        self.hello(SCREEN_SESSION)
        try:
            self._stays_silent("the frequency was not changed")
        finally:
            self.hello()
        self._send(0x0808, self._sweep(freq_hz, 1000, 1))
        self._skim(0.3)
        for _ in range(2):
            self._send(0x0809, self._sweep(freq_hz, 1000, 0))
            self._skim(0.2)

    def send_morse(self, text: str, freq_hz: int, seconds: int, wpm: int, power: int, stop=lambda: False) -> dict:
        """Transmit a text once. The radio ends by itself after the seconds given, and at once when any
        command arrives, which is how ``stop`` works."""
        version = self.hello(SCREEN_SESSION)
        try:
            if version != MORSE_FIRMWARE:
                raise ProtocolError(f"the radio runs {version}; transmitting needs {MORSE_FIRMWARE} with its own time limit")
            if self._stays_silent("nothing was transmitted")["scanning"]:
                raise ProtocolError("nothing was transmitted: the radio is scanning; end it with EXIT")
        finally:
            self.hello()
        self.tune(freq_hz)
        self._skim(0.5)   # tuning presses EXIT in the firmware, which would end the transmission
        self._listen_before()
        if stop():
            raise ProtocolError("nothing was transmitted: stopped")
        self._buffer = b""
        self._send(0x0890, struct.pack("<IBBBB48s", freq_hz // 10, seconds, wpm, power, 0, text.encode("ascii")))
        report, stopped, deadline = None, False, self.clock() + seconds + 3
        while report is None and self.clock() < deadline:
            if stop() and not stopped:
                stopped = True
                self._send(0x0527)
            for kind, value in self._items(0.1):
                if kind == "reply" and value[:2] == b"\x90\x09" and len(value) >= 8:
                    report = value[4], struct.unpack("<H", value[6:8])[0] / 1000
                    break
        if self.look()["transmitting"]:   # asking is a command, so that it has ended the transmission too
            raise ProtocolError("THE RADIO IS STILL TRANSMITTING: turn it off")
        if report is None:
            raise ProtocolError("the radio did not report the end of the transmission; it does not transmit now")
        result = MORSE_RESULTS[report[0]] if report[0] < len(MORSE_RESULTS) else f"unknown {report[0]}"
        if result in ("refused", "not allowed"):
            raise ProtocolError(f"nothing was transmitted: {result} by the radio (battery, band lock or frequency)")
        return {"result": result, "on_air_s": report[1]}

    def _listen_before(self) -> None:
        """Listen for a second on the frequency that was just set; any signal there stops the transmission."""
        self.hello(SCREEN_SESSION)
        try:
            deadline = self.clock() + self.LISTEN_S
            while True:
                state = self._stays_silent("nothing was transmitted")
                if state["receiving"]:
                    raise ProtocolError("nothing was transmitted: a signal is heard on the frequency")
                if state["scanning"]:
                    raise ProtocolError("nothing was transmitted: the radio is scanning; end it with EXIT")
                if self.clock() >= deadline:
                    return
        finally:
            self.hello()

    def sweep(self, start_hz: int, stop_hz: int, step_hz: int) -> list[tuple[int, int]]:
        """Signal strength across a range, as pairs of frequency and rssi; the VFO stays as it is."""
        self._check(start_hz, stop_hz)
        if step_hz < 10 or step_hz % 10:
            raise ProtocolError("the step has to be a multiple of 10 Hz")
        count = (stop_hz - start_hz) // step_hz + 1
        if not 3 <= count <= MAX_STEPS:
            raise ProtocolError(f"a sweep has 3 to {MAX_STEPS} steps, not {count}; change the range or the step")
        count |= 1
        middle = start_hz + (count >> 1) * step_hz
        packets = (count + 99) // 100
        parts: dict[int, bytes] = {}
        try:
            self._send(0x0808, self._sweep(middle, step_hz, count))
            for kind, value in self._items(3 + count * 0.02):
                if kind == "reply" and value[:2] == b"\x08\x09" and len(value) >= 6:
                    size, number = value[4], value[5]
                    if number < packets and size == min(100, count - number * 100) and len(value) >= 6 + size:
                        parts[number] = value[6:6 + size]
                    if len(parts) == packets:
                        break
        finally:
            for _ in range(2):   # any other command ends the sweep, which would go on for ever
                self._send(0x0527)
                self._skim(0.3)
        if len(parts) != packets:
            raise ProtocolError("the radio did not finish the sweep")
        values = b"".join(parts[n] for n in range(packets))
        return [(start_hz + n * step_hz, rssi) for n, rssi in enumerate(values)]

    @staticmethod
    def _sweep(middle_hz: int, step_hz: int, count: int) -> bytes:
        return struct.pack("<IIHHI", middle_hz // 10, step_hz // 10, count, 0, PLAIN_SESSION)

    @staticmethod
    def _check(low: int, high: int) -> None:
        if not RX_RANGE_HZ[0] <= low <= high <= RX_RANGE_HZ[1]:
            raise ProtocolError(f"frequencies go from {RX_RANGE_HZ[0]} to {RX_RANGE_HZ[1]} Hz")

    def _skim(self, seconds: float) -> None:
        for _ in self._items(seconds):
            pass
