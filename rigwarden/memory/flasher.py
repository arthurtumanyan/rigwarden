"""Firmware updates by the server: files from one folder on the host, a plan, and a confirmed write.

A write goes through these gates, all on the station host:

1. the rig's ``memory.flash`` is true in the station config, apart from ``memory.write``;
2. the definition names a firmware loader for the radio (``firmware_update``);
3. the file lies in ``firmware_dir`` and passes the checks of ``firmware.parse_firmware``;
4. a backup of the rig exists, and the maker's firmware for the way back lies in the same folder;
5. the operator types the code shown with both versions;
6. the bootloader that answers is one whose write command is known.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from .firmware import FLASH_SIZE, Bootloader, Firmware, FirmwareError, parse_firmware
from .programmer import PLAN_TTL_S, Programmer, ProgrammingError
from .protocols import ProtocolError

LOADER = "quansheng-k5"
LISTEN_S = 60
MAX_FILE = 1 << 20


@dataclass
class FirmwarePlan:
    id: str
    rig: str
    file: str
    firmware: Firmware
    way_back_file: str
    way_back: Firmware
    backup: str
    code: str
    warnings: list[str]
    created: float

    def summary(self) -> dict:
        return {"id": self.id, "rig": self.rig, "firmware": describe(self.file, self.firmware),
                "way_back": describe(self.way_back_file, self.way_back), "backup": self.backup,
                "warnings": self.warnings}


def describe(name: str, firmware: Firmware) -> dict:
    return {"file": name, "version": firmware.version, "size": len(firmware.data), "room": FLASH_SIZE,
            "sha256": firmware.sha256, "alternative": not firmware.version[:1].isdigit()}


class Flasher:
    def __init__(self, programmer: Programmer, folder: Path | None):
        self.programmer, self.folder = programmer, folder
        self.plans: dict[str, FirmwarePlan] = {}
        for rig, link in programmer.links.items():
            if link.flash and self._update(rig).get("loader") != LOADER:
                raise ProgrammingError(f"rig {rig}: memory.flash has no use with {link.radio}: "
                                       f"{self._update(rig).get('why_not', 'no firmware loader is known for it')}")

    def _update(self, rig: str) -> dict:
        return self.programmer.definitions[self.programmer._link(rig).radio].firmware_update

    def _loader(self, rig: str) -> dict:
        update = self._update(rig)
        if update.get("loader") != LOADER:
            raise ProgrammingError("the firmware of this radio cannot be replaced here: "
                                   + update.get("why_not", "no firmware loader is known for it"))
        return update

    def _load(self, name: str) -> Firmware:
        if self.folder is None:
            raise ProgrammingError("no firmware_dir in the station config; firmware files are read from there only")
        if not name or Path(name).name != name or name.startswith("."):
            raise ProgrammingError("name a file of firmware_dir, without a path")
        path = self.folder / name
        if path.is_symlink() or not path.is_file():
            raise ProgrammingError(f"no file {name} in firmware_dir")
        if path.stat().st_size > MAX_FILE:
            raise ProgrammingError(f"{name} is too large for a firmware")
        try:
            return parse_firmware(path.read_bytes())
        except FirmwareError as exc:
            raise ProgrammingError(f"{name}: {exc}") from exc

    def files(self) -> dict:
        good, bad = [], []
        for path in sorted(self.folder.iterdir()) if self.folder else ():
            if path.name.startswith(".") or not path.is_file():
                continue
            try:
                good.append(describe(path.name, self._load(path.name)))
            except ProgrammingError as exc:
                bad.append({"file": path.name, "problem": str(exc)})
        return {"files": good, "not_usable": bad,
                "radios": {d.id: d.firmware_update or {"why_not": "not looked into"}
                           for d in self.programmer.definitions.values()},
                "rigs": {rig: {"radio": link.radio, "flash_enabled": link.flash}
                         for rig, link in self.programmer.links.items()}}

    def listen(self, rig: str) -> dict:
        update = self._loader(rig)
        with self._port(rig) as port:
            radio = Bootloader(port)
            version = radio.connect(LISTEN_S)
            speed = port.baudrate
        return {"rig": rig, "bootloader": version, "known": version in update["bootloaders"], "speed": speed}

    def _port(self, rig: str):
        link = self.programmer._link(rig)
        return self.programmer._transfer(
            link, self.programmer._protocol(link, self.programmer.definitions[link.radio]))

    def plan(self, rig: str, file: str, way_back: str) -> dict:
        self._loader(rig)
        firmware, stock = self._load(file), self._load(way_back)
        if not stock.version[:1].isdigit():
            raise ProgrammingError(f"{way_back} is not the maker's firmware; the way back must be")
        backup = self.programmer.store.latest_backup(rig)
        if backup is None:
            raise ProgrammingError(f"take a backup of {rig} first (memory_backup): another firmware can change "
                                   "the settings memory")
        image, meta = self.programmer.store.load(backup)
        if len(set(image)) < 3:
            raise ProgrammingError(f"the latest backup of {rig} is blank; take it again")
        warnings = []
        running = str(meta.get("info", {}).get("firmware", ""))
        if not running.endswith(stock.version):
            warnings.append(f"the latest backup was read from firmware {running or 'unknown'}, "
                            f"and the way back is {stock.version}")
        if firmware.version != stock.version:
            warnings.append("the firmware now in the radio cannot be read out; only the file for the way back "
                            "brings the maker's firmware back")
        self._expire()
        plan = FirmwarePlan(secrets.token_hex(4), rig, file, firmware, way_back, stock, backup,
                            secrets.token_hex(2).upper(), warnings, time.time())
        self.plans[plan.id] = plan
        return plan.summary()

    def _expire(self) -> None:
        now = time.time()
        for plan_id in [p.id for p in self.plans.values() if now - p.created > PLAN_TTL_S]:
            del self.plans[plan_id]

    def write_request(self, plan_id: str) -> tuple[FirmwarePlan, str]:
        """Check every gate but the operator's code and the bootloader; return the text for the operator."""
        self._expire()
        plan = self.plans.get(plan_id)
        if plan is None:
            raise ProgrammingError(f"no firmware plan {plan_id} (plans last {PLAN_TTL_S // 60} minutes); make it again")
        link = self.programmer._link(plan.rig)
        if not link.flash:
            raise ProgrammingError(f"replacing the firmware of {plan.rig} is off; set memory.flash to true for it "
                                   "in the station config on the host")
        update = self._loader(plan.rig)
        lines = [f"REPLACE THE FIRMWARE of {plan.rig} ({link.port}).",
                 f"  new: {plan.firmware.version} ({plan.file}, {len(plan.firmware.data)} bytes, "
                 f"SHA-256 {plan.firmware.sha256[:16]}...)",
                 f"  way back: {plan.way_back.version} ({plan.way_back_file}); memory backup {plan.backup}",
                 *(f"  note: {text}" for text in plan.warnings),
                 "The firmware in the radio is erased first. The battery has to be charged, and the plug must not "
                 "be moved until it is done (about a minute).",
                 update["how"],
                 f"Type {plan.code} to write, or decline."]
        return plan, "\n".join(lines)

    def confirmed(self, plan: FirmwarePlan, typed: str) -> bool:
        return secrets.compare_digest(typed.strip().upper().encode(), plan.code.encode())

    def discard(self, plan: FirmwarePlan) -> None:
        self.plans.pop(plan.id, None)

    def write(self, plan: FirmwarePlan) -> dict:
        update, store = self._loader(plan.rig), self.programmer.store
        if self._load(plan.file) != plan.firmware:
            raise ProgrammingError(f"{plan.file} changed since the plan; make it again")
        self.discard(plan)
        details = {"version": plan.firmware.version, "sha256": plan.firmware.sha256}
        with self._port(plan.rig) as port:
            radio = Bootloader(port)
            version = radio.connect(LISTEN_S)
            if version not in update["bootloaders"]:
                raise ProgrammingError(f"bootloader {version} is not known here; nothing was written")
            try:
                blocks = radio.flash(plan.firmware)
            except (ProtocolError, OSError) as exc:
                store.record("firmware_failed", plan.rig, plan.backup, error=str(exc), **details)
                if "nothing was written" in str(exc):
                    raise ProgrammingError(str(exc)) from exc
                raise ProgrammingError(
                    f"{exc}. The radio may be without firmware now. Its bootloader is not touched: put the radio in "
                    "update mode again, then make the plan and write it again") from exc
        store.record("firmware_write", plan.rig, plan.backup, bootloader=version, **details)
        return {"rig": plan.rig, "bootloader": version, "speed": port.baudrate, "blocks_written": blocks,
                "acknowledged": True, **details,
                "next": "The radio starts by itself; if it stays dark, pull the plug and turn it off and on. The flash "
                        "cannot be read back: memory_backup shows the version that runs, and memory_diff with the "
                        "earlier backup what changed in the settings memory."}
