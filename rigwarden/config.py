"""Station configuration, read once at start-up from a JSON file on the station host."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .contest import BUILTIN_DIR
from .licence import Profile, load_profile
from .memory.definition import BUILTIN_DIR as RADIO_DIR
from .n1mm import DEFAULT_PORT as DEFAULT_N1MM_PORT
from .rigctl import RigEndpoint
from .rigs import KnownRadio, known_radio
from .transmit import Limits, TransmitError, parse_limits

_GRID = re.compile(r"^[A-R]{2}[0-9]{2}([a-x]{2})?$")


class ConfigError(ValueError):
    """The station config is missing a field or holds an unsafe value."""


@dataclass(frozen=True)
class MemoryLink:
    """A programming cable: the radio definition, the serial port, whether writes are allowed,
    the firmware version of a radio whose model the operator checked by hand, and whether the
    radio's firmware may be replaced or the radio controlled over the cable,
    and what it may transmit."""
    radio: str
    port: str
    write: bool
    firmware: str = ""
    flash: bool = False
    remote: bool = False
    transmit: Limits | None = None


@dataclass(frozen=True)
class Rig:
    id: str
    name: str
    rig_class: str
    endpoint: RigEndpoint | None
    known: KnownRadio | None
    memory: MemoryLink | None = None


@dataclass(frozen=True)
class StationConfig:
    callsign: str
    grid: str
    licence: Profile
    station_max_power_w: float
    rigs: tuple[Rig, ...]
    wsjtx_host: str
    wsjtx_port: int
    wsjtx_log_qsos: bool
    n1mm_host: str | None
    n1mm_port: int
    n1mm_senders: tuple[str, ...]
    cty_path: Path | None
    contest_dirs: tuple[Path, ...]
    radio_dirs: tuple[Path, ...]
    memory_path: Path
    log_path: Path
    audit_path: Path
    firmware_dir: Path | None = None
    emergency: dict = field(default_factory=dict)

    def rig(self, rig_id: str) -> Rig:
        for rig in self.rigs:
            if rig.id == rig_id:
                return rig
        raise ConfigError(f"no rig with id {rig_id!r}")


def load_config(path: Path | str) -> StationConfig:
    path = Path(path)
    base = path.parent
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc

    def need(key: str):
        if key not in raw:
            raise ConfigError(f"config field missing: {key}")
        return raw[key]

    callsign = str(need("callsign")).upper()
    if not re.fullmatch(r"[A-Z0-9/]{3,15}", callsign):
        raise ConfigError("callsign has unexpected characters")
    grid = str(need("grid"))
    if not _GRID.fullmatch(grid):
        raise ConfigError("grid must be a 4 or 6 character Maidenhead locator, e.g. LN20 or LN20ab")
    licence_cfg = need("licence")
    profile_path = Path(licence_cfg["profile"])
    if not profile_path.is_absolute():
        profile_path = base / profile_path
    licence = load_profile(profile_path, licence_cfg.get("sha256", ""))

    power = need("station_max_power_w")
    if isinstance(power, bool) or not isinstance(power, (int, float)) or power <= 0:
        raise ConfigError("station_max_power_w must be a positive number")

    rigs = []
    seen = set()
    for item in need("rigs"):
        rig_id = str(item["id"])
        if rig_id in seen:
            raise ConfigError(f"duplicate rig id {rig_id}")
        seen.add(rig_id)
        known = None
        if "known_radio" in item:
            try:
                known = known_radio(item["known_radio"])
            except KeyError as exc:
                raise ConfigError(str(exc)) from exc
        endpoint = None
        if "rigctld" in item:
            if known is not None and known.rig_class == "manual":
                raise ConfigError(f"{known.name} has no CAT link; remove its rigctld entry")
            try:
                endpoint = RigEndpoint(item["rigctld"]["host"], int(item["rigctld"]["port"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ConfigError(f"rig {rig_id}: bad rigctld entry: {exc}") from exc
        name = str(item.get("name") or (known.name if known else rig_id))
        rig_class = "cat" if endpoint else "manual"
        rigs.append(Rig(rig_id, name, rig_class, endpoint, known, _memory_link(rig_id, item.get("memory"))))

    wsjtx = raw.get("wsjtx", {})
    wsjtx_host = str(wsjtx.get("host", "127.0.0.1"))
    if wsjtx_host not in ("127.0.0.1", "::1"):
        raise ConfigError("the WSJT-X listener binds to loopback only")
    log_qsos = wsjtx.get("log_qsos", False)
    if not isinstance(log_qsos, bool):
        raise ConfigError("wsjtx.log_qsos must be true or false")

    n1mm = raw.get("n1mm")
    n1mm_host, n1mm_port, senders = None, DEFAULT_N1MM_PORT, ()
    if n1mm is not None:
        if not isinstance(n1mm, dict):
            raise ConfigError("n1mm must be an object")
        n1mm_host = str(n1mm.get("host", "127.0.0.1"))
        n1mm_port = int(n1mm.get("port", DEFAULT_N1MM_PORT))
        senders = n1mm.get("senders", [])
        if not isinstance(senders, list) or not all(isinstance(a, str) for a in senders):
            raise ConfigError("n1mm.senders must be a list of IP addresses")
        senders = tuple(senders)
        if n1mm_host not in ("127.0.0.1", "::1") and not senders:
            raise ConfigError("n1mm off loopback needs senders: the addresses of the logging computers")

    def local_path(key: str) -> Path | None:
        if key not in raw:
            return None
        value = Path(str(raw[key]))
        return value if value.is_absolute() else base / value

    cty_path = local_path("cty_dat")
    if cty_path is not None and not cty_path.is_file():
        raise ConfigError(f"cty_dat not found: {cty_path}")
    contest_dir = local_path("contest_dir")
    if contest_dir is not None and not contest_dir.is_dir():
        raise ConfigError(f"contest_dir not found: {contest_dir}")
    radio_dir = local_path("radio_dir")
    if radio_dir is not None and not radio_dir.is_dir():
        raise ConfigError(f"radio_dir not found: {radio_dir}")
    firmware_dir = local_path("firmware_dir")
    if firmware_dir is not None and not firmware_dir.is_dir():
        raise ConfigError(f"firmware_dir not found: {firmware_dir}")
    data_dir = Path(raw.get("data_dir", base))
    return StationConfig(
        callsign=callsign,
        grid=grid,
        licence=licence,
        station_max_power_w=float(power),
        rigs=tuple(rigs),
        wsjtx_host=wsjtx_host,
        wsjtx_port=int(wsjtx.get("port", 2237)),
        wsjtx_log_qsos=log_qsos,
        n1mm_host=n1mm_host,
        n1mm_port=n1mm_port,
        n1mm_senders=senders,
        cty_path=cty_path,
        contest_dirs=(BUILTIN_DIR,) + ((contest_dir,) if contest_dir else ()),
        radio_dirs=(RADIO_DIR,) + ((radio_dir,) if radio_dir else ()),
        memory_path=data_dir / "memory",
        log_path=data_dir / "qso-log.sqlite",
        audit_path=data_dir / "audit.jsonl",
        firmware_dir=firmware_dir,
        emergency=_emergency(raw.get("emergency")),
    )


def _memory_link(rig_id: str, raw) -> MemoryLink | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"rig {rig_id}: memory must be an object")
    radio, port, write = raw.get("radio"), raw.get("port"), raw.get("write", False)
    if not isinstance(radio, str) or not radio:
        raise ConfigError(f"rig {rig_id}: memory.radio must name a radio definition")
    if not isinstance(port, str) or not port:
        raise ConfigError(f"rig {rig_id}: memory.port must be the programming cable's serial port")
    if not isinstance(write, bool):
        raise ConfigError(f"rig {rig_id}: memory.write must be true or false")
    firmware = raw.get("firmware", "")
    if not isinstance(firmware, str) or firmware != firmware.strip():
        raise ConfigError(f"rig {rig_id}: memory.firmware must be the version text memory_backup shows")
    flash = raw.get("flash", False)
    if not isinstance(flash, bool):
        raise ConfigError(f"rig {rig_id}: memory.flash must be true or false")
    remote = raw.get("remote", False)
    if not isinstance(remote, bool):
        raise ConfigError(f"rig {rig_id}: memory.remote must be true or false")
    try:
        transmit = parse_limits(raw.get("transmit"), f"rig {rig_id}: memory.transmit")
    except TransmitError as exc:
        raise ConfigError(str(exc)) from exc
    if transmit and not remote:
        raise ConfigError(f"rig {rig_id}: memory.transmit needs memory.remote")
    return MemoryLink(radio, port, write, firmware, flash, remote, transmit)


def _emergency(raw) -> dict:
    """The operator's own notes for an emergency; every part may be left out."""
    if raw is None:
        return {}
    texts = {"message", "position", "contacts", "notes"}
    if not isinstance(raw, dict) or set(raw) - texts - {"frequencies"}:
        raise ConfigError("emergency takes message, position, contacts, notes and frequencies")
    if not all(isinstance(raw[key], str) for key in texts & set(raw)):
        raise ConfigError("emergency: message, position, contacts and notes are texts")
    found = raw.get("frequencies", [])
    if not isinstance(found, list) or not all(
            isinstance(f, dict) and set(f) == {"freq_hz", "label"} and isinstance(f["label"], str)
            and isinstance(f["freq_hz"], int) and f["freq_hz"] > 0 for f in found):
        raise ConfigError("emergency.frequencies lists objects with freq_hz and label")
    return dict(raw)
