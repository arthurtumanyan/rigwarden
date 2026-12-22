"""Station configuration, read once at start-up from a JSON file on the station host."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .licence import Profile, load_profile
from .rigctl import RigEndpoint
from .rigs import KnownRadio, known_radio

_GRID = re.compile(r"^[A-R]{2}[0-9]{2}([a-x]{2})?$")


class ConfigError(ValueError):
    """The station config is missing a field or holds an unsafe value."""


@dataclass(frozen=True)
class Rig:
    id: str
    name: str
    rig_class: str
    endpoint: RigEndpoint | None
    known: KnownRadio | None


@dataclass(frozen=True)
class StationConfig:
    callsign: str
    grid: str
    licence: Profile
    station_max_power_w: float
    rigs: tuple[Rig, ...]
    wsjtx_host: str
    wsjtx_port: int
    log_path: Path
    audit_path: Path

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
        rigs.append(Rig(rig_id, name, rig_class, endpoint, known))

    wsjtx = raw.get("wsjtx", {})
    wsjtx_host = str(wsjtx.get("host", "127.0.0.1"))
    if wsjtx_host not in ("127.0.0.1", "::1"):
        raise ConfigError("the WSJT-X listener binds to loopback only")
    data_dir = Path(raw.get("data_dir", base))
    return StationConfig(
        callsign=callsign,
        grid=grid,
        licence=licence,
        station_max_power_w=float(power),
        rigs=tuple(rigs),
        wsjtx_host=wsjtx_host,
        wsjtx_port=int(wsjtx.get("port", 2237)),
        log_path=data_dir / "qso-log.sqlite",
        audit_path=data_dir / "audit.jsonl",
    )
