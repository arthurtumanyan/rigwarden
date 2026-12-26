"""Questions that write or change the station config. Every one can be skipped with Enter.

What exists is kept: the present value is offered as the answer, and parts of the file that the
wizard does not know stay as they are. Whatever lets a radio be changed or transmit is off until the
operator says yes to it.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
from pathlib import Path

from .config import ConfigError, load_config
from .licence import ProfileError, file_sha256
from .memory.definition import BUILTIN_DIR as RADIO_DIR
from .memory.definition import load_definitions
from .transmit import HARD_MAX_SECONDS, POWERS, TransmitError, parse_limits

PROFILES = Path(__file__).parent / "profiles"
NOBODY = "N0CALL"


class Wizard:
    def __init__(self, path: Path, ask=input, say=print):
        self.path, self.ask, self.say = path, ask, say
        self.raw: dict = {}
        self.profile: Path | None = None   # copied beside the config when that is saved

    # Questions --------------------------------------------------------------

    def text(self, question: str, present: str = "", check=lambda value: value) -> str:
        """An answer that passes ``check``; Enter keeps the present one."""
        while True:
            given = self.ask(f"{question} [{present or 'skip'}]: ").strip()
            if not given:
                return present
            try:
                return check(given)
            except ValueError as exc:
                self.say(f"  {exc}")

    def yes(self, question: str, present: bool = False) -> bool:
        while True:
            given = self.ask(f"{question} [{'Y/n' if present else 'y/N'}]: ").strip().lower()
            if given in ("", "y", "yes", "n", "no"):
                return present if not given else given[0] == "y"

    def choose(self, question: str, options: list[tuple[str, str]], present: str = "", other=None) -> str:
        """One of the options by number or value, or what the pattern ``other`` accepts."""
        for number, (value, label) in enumerate(options, 1):
            self.say(f"  {number}. {label}{'  (now)' if value == present else ''}")

        def check(given: str) -> str:
            if given.isdigit() and 1 <= int(given) <= len(options):
                return options[int(given) - 1][0]
            if given in (value for value, _ in options) or other and re.fullmatch(other, given):
                return given
            raise ValueError(f"a number from 1 to {len(options)}")
        return self.text(question, present, check)

    # The station ------------------------------------------------------------

    def run(self) -> int:
        if self.path.exists():
            try:
                self.raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self.say(f"{self.path} cannot be read: {exc}")
                return 1
            if not isinstance(self.raw, dict):
                self.say(f"{self.path} is no station config")
                return 1
            self.say(f"Changing {self.path}.")
        else:
            self.say(f"Writing {self.path}.")
        self.say("Enter skips a question or keeps the value in brackets. Nothing is saved before the last question.\n")
        try:
            self._station()
            self._radios()
            self._emergency()
            return self._save()
        except (EOFError, KeyboardInterrupt):
            self.say("\nLeft; nothing was changed.")
            return 1

    def _station(self) -> None:
        def call(value: str) -> str:
            if not re.fullmatch(r"[A-Z0-9/]{3,15}", value.upper()):
                raise ValueError("3 to 15 letters, digits and /")
            return value.upper()

        def grid(value: str) -> str:
            value = value[:4].upper() + value[4:].lower()
            if not re.fullmatch(r"[A-R]{2}[0-9]{2}([a-x]{2})?", value):
                raise ValueError("4 or 6 characters, such as LN20 or LN20ab")
            return value

        def number(value: str) -> str:
            if not float(value) > 0:
                raise ValueError("a number above 0")
            return value

        self.raw["callsign"] = self.text("Callsign", self.raw.get("callsign", NOBODY), call)
        self.raw["grid"] = self.text("Locator (Maidenhead)", self.raw.get("grid", "AA00"), grid)
        power = float(self.text("Highest transmit power of the station in watts",
                                str(self.raw.get("station_max_power_w", 5)), number))
        self.raw["station_max_power_w"] = int(power) if power.is_integer() else power
        licence = self.raw.get("licence", {})
        if not licence or self.yes("Choose another licence profile?"):
            self.say("Licence profile (it only decides what the licence checks allow):")
            profiles = [(str(p), json.loads(p.read_text(encoding="utf-8"))["title"]) for p in sorted(PROFILES.glob("*.json"))]
            chosen = Path(self.choose("Number, or skip for the empty national one", profiles)
                          or PROFILES / "template-national.json")
            own = self.path.parent / chosen.name
            if not own.exists():
                self.profile = chosen
            self.raw["licence"] = {"profile": own.name, "sha256": file_sha256(own if own.exists() else chosen)}
        self.raw.setdefault("rigs", [])
        self.raw.setdefault("wsjtx", {"host": "127.0.0.1", "port": 2237})

    # Radios -----------------------------------------------------------------

    def _radios(self) -> None:
        for rig in self.raw["rigs"]:
            memory = rig.get("memory")
            if memory and self.yes(f"\nChange what is allowed for the radio {rig['id']} ({memory.get('radio')})?"):
                self._permissions(rig, memory)
        while self.yes("\nAdd a radio on a programming cable?"):
            self._add()

    def _add(self) -> None:
        definitions = load_definitions((RADIO_DIR,))
        radio = self.choose("Radio", [(d.id, f"{d.vendor} {d.model}") for d in definitions.values()])
        if not radio:
            return
        taken = {rig["id"] for rig in self.raw["rigs"]}

        def name(value: str) -> str:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", value) or value in taken:
                raise ValueError("1 to 20 letters, digits, - and _, not used yet")
            return value

        default = radio.split("-", 1)[-1]
        while default in taken:
            default += "x"
        rig_id = self.text("A short name for it", default, name)
        ports = sorted(p for p in glob.glob("/dev/serial/by-path/*") if "-usbv" not in p) + sorted(glob.glob("/dev/usb/lp*"))
        if ports:
            port = self.choose("Port of the cable (plug it in now to see it), or type another",
                               [(p, f"{p} -> {os.path.realpath(p)}") for p in ports], other=r"/dev/\S+|COM\d+|usb:\S+")
        else:
            self.say("  No cable is connected now.")
            port = self.text("Port, for example /dev/ttyUSB0 or COM3")
        if not port:
            self.say("  Without a port the radio is left out; run this again with the cable connected.")
            return
        rig = {"id": rig_id, "memory": {"radio": radio, "port": port, "write": False}}
        self._permissions(rig, rig["memory"])
        self.raw["rigs"].append(rig)

    def _permissions(self, rig: dict, memory: dict) -> None:
        definition = load_definitions((RADIO_DIR,)).get(memory.get("radio"))
        memory["write"] = self.yes("  Allow writing channels and settings (each write is confirmed)?",
                                   memory.get("write", False))
        if definition is None or definition.protocol["name"] != "quansheng-k5":
            return
        memory["flash"] = self.yes("  Allow replacing the firmware (each time confirmed; it can ruin the radio)?",
                                   memory.get("flash", False))
        if memory["flash"] and not self.raw.get("firmware_dir"):
            folder = self.text("  Folder for firmware files", "firmware")
            self.raw["firmware_dir"] = folder
        memory["remote"] = self.yes("  Allow operating it over the cable (Quansheng Dock firmware)?",
                                    memory.get("remote", False))
        if memory["remote"] and self.yes("  Allow TRANSMITTING Morse with it (each plan is confirmed)?",
                                         bool(memory.get("transmit"))):
            memory["transmit"] = self._limits(memory.get("transmit") or {})
        else:
            memory.pop("transmit", None)
        if not memory.get("transmit"):
            memory.pop("transmit", None)

    def _limits(self, present: dict) -> dict | None:
        def ranges(value: str) -> str:
            self._ranges(value)
            return value

        shown = ", ".join(f"{low / 1e6:g}-{high / 1e6:g}" for low, high in present.get("ranges_hz", []))
        given = self.text("    Frequencies in MHz it may use, such as 144-146, 430-440", shown, ranges)
        if not given:
            self.say("    Without frequencies transmitting stays off.")
            return None
        limits = {"ranges_hz": self._ranges(given)}
        limits["max_power"] = self.choose("    Highest power", [(p, p) for p in POWERS], present.get("max_power", "low"))
        for key, question, default in (("max_seconds", f"    Longest transmission in seconds (up to {HARD_MAX_SECONDS})", 20),
                                       ("min_pause_s", "    Shortest pause between two in seconds", 30)):
            def whole(value: str, key=key) -> str:
                parse_limits({**limits, key: int(value)}, "this")
                return value
            limits[key] = int(self.text(question, str(present.get(key, default)), whole))
        limits["licence_check"] = self.yes("    Check each one against the licence profile as well?",
                                           present.get("licence_check", True))
        return limits

    @staticmethod
    def _ranges(value: str) -> list[list[int]]:
        found = []
        for part in value.split(","):
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", part)
            if not match or not float(match[1]) < float(match[2]):
                raise ValueError("ranges such as 144-146, 430-440")
            found.append([round(float(match[1]) * 1e6), round(float(match[2]) * 1e6)])
        return found

    # Emergency notes --------------------------------------------------------

    def _emergency(self) -> None:
        present = self.raw.get("emergency", {})
        if not self.yes("\nEnter notes for an emergency (message, position, frequencies)?"):
            return
        notes = dict(present)
        for key, question in (("message", "Message"), ("position", "Usual position or how to find it"),
                              ("contacts", "Whom to reach and how"), ("notes", "Anything else")):
            if given := self.text(question, present.get(key, "")):
                notes[key] = given
        frequencies = list(present.get("frequencies", []))
        self.say("Frequencies worth knowing, one after the other, such as: 145.500 calling")

        def entry(value: str) -> str:
            if not re.fullmatch(r"\d+(\.\d+)?\s+\S.*", value) or not float(value.split()[0]) > 0:
                raise ValueError("a frequency in MHz, a space and a name")
            return value

        while given := self.text(f"Frequency {len(frequencies) + 1}", "", entry):
            mhz, label = given.split(None, 1)
            frequencies.append({"freq_hz": round(float(mhz) * 1e6), "label": label})
        if frequencies:
            notes["frequencies"] = frequencies
        if notes:
            self.raw["emergency"] = notes

    # The file ---------------------------------------------------------------

    def _save(self) -> int:
        text = json.dumps(self.raw, indent=2, ensure_ascii=False) + "\n"
        self.say("\n" + text)
        if not self.yes(f"Save this to {self.path}?", True):
            self.say("Nothing was changed.")
            return 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_name(self.path.name + ".new")
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(text)
        made = []
        if self.profile:
            made.append(self.path.parent / self.profile.name)
            shutil.copyfile(self.profile, made[0])
        folder = self.path.parent / self.raw.get("firmware_dir", ".")
        if not folder.exists():
            folder.mkdir(parents=True)
            made.append(folder)
        try:
            load_config(draft)
        except (ConfigError, ProfileError, TransmitError, ValueError) as exc:
            draft.unlink()
            for item in made:
                item.rmdir() if item.is_dir() else item.unlink()
            self.say(f"This would not work, and nothing was changed: {exc}")
            return 1
        if self.path.exists():
            shutil.copy2(self.path, self.path.with_name(self.path.name + ".bak"))
        draft.replace(self.path)
        self.say(f"Saved. The server is started with: python -m rigwarden serve {self.path}")
        if self.raw["callsign"] == NOBODY:
            self.say(f"The callsign is still {NOBODY}.")
        return 0
