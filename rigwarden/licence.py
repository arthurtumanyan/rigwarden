"""Licence profiles and the transmission check.

A profile lists the segments a licence class may use, which emission
classes each segment allows, and the power and bandwidth limits that apply.
Anything not listed is refused (default deny).

The station config pins each profile by its SHA-256 digest, so a profile
cannot be changed without also changing the station config on the host.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

EMISSIONS = ("cw", "data", "phone", "image")

# Rig modes grouped by where the emitted signal sits relative to the dial.
UPPER_SIDEBAND_MODES = {"USB", "PKTUSB", "RTTY", "DATA-U"}
LOWER_SIDEBAND_MODES = {"LSB", "PKTLSB", "RTTYR", "DATA-L"}
CENTRED_MODES = {"CW", "CWR", "AM", "AMN", "FM", "FMN", "FM-D", "PKTFM", "WFM"}


class ProfileError(ValueError):
    """The profile file is missing, malformed or does not match its pin."""


@dataclass(frozen=True)
class Segment:
    band: str
    low_hz: int
    high_hz: int
    emissions: frozenset[str]
    max_pep_w: float
    max_bandwidth_hz: dict[str, int] = field(default_factory=dict)
    note: str = ""

    def allows(self, emission: str) -> bool:
        return emission in self.emissions


@dataclass(frozen=True)
class Profile:
    id: str
    title: str
    jurisdiction: str
    licence_class: str
    itu_region: int
    id_interval_s: int
    id_at_end: bool
    segments: tuple[Segment, ...]
    sources: tuple[str, ...]
    notes: tuple[str, ...]
    sha256: str


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reasons: tuple[str, ...]
    occupied_low_hz: float | None = None
    occupied_high_hz: float | None = None
    bands: tuple[str, ...] = ()
    max_power_w: float | None = None

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reasons": list(self.reasons),
            "occupied_low_hz": self.occupied_low_hz,
            "occupied_high_hz": self.occupied_high_hz,
            "bands": list(self.bands),
            "max_power_w": self.max_power_w,
        }


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_profile(path: Path, expected_sha256: str) -> Profile:
    """Load a profile, refusing it unless its digest matches the pin."""
    path = Path(path)
    if not path.is_file():
        raise ProfileError(f"profile not found: {path}")
    digest = file_sha256(path)
    if not expected_sha256 or digest != expected_sha256.lower():
        raise ProfileError(
            f"profile {path.name} digest {digest} does not match the pinned digest"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"profile {path.name} is not valid JSON: {exc}") from exc
    return _parse_profile(raw, digest)


def _require(raw: dict, key: str, kind: type):
    if key not in raw:
        raise ProfileError(f"profile field missing: {key}")
    value = raw[key]
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ProfileError(f"profile field {key} must be a number")
        return float(value)
    if isinstance(value, bool) and kind is not bool:
        raise ProfileError(f"profile field {key} has the wrong type")
    if not isinstance(value, kind):
        raise ProfileError(f"profile field {key} must be {kind.__name__}")
    return value


def _parse_profile(raw: dict, digest: str) -> Profile:
    if not isinstance(raw, dict):
        raise ProfileError("profile must be a JSON object")
    ident = raw.get("identification", {})
    if not isinstance(ident, dict):
        raise ProfileError("identification must be an object")
    segments = []
    for i, seg in enumerate(_require(raw, "segments", list)):
        if not isinstance(seg, dict):
            raise ProfileError(f"segment {i} must be an object")
        low = _require(seg, "low_hz", int)
        high = _require(seg, "high_hz", int)
        if not 0 < low < high:
            raise ProfileError(f"segment {i}: low_hz must be positive and below high_hz")
        emissions = _require(seg, "emissions", list)
        unknown = set(emissions) - set(EMISSIONS)
        if not emissions or unknown:
            raise ProfileError(f"segment {i}: unknown or empty emissions {sorted(unknown)}")
        bandwidths = seg.get("max_bandwidth_hz", {})
        if not isinstance(bandwidths, dict) or set(bandwidths) - set(EMISSIONS):
            raise ProfileError(f"segment {i}: max_bandwidth_hz keys must be emissions")
        for key, value in bandwidths.items():
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ProfileError(f"segment {i}: bandwidth for {key} must be a positive integer")
        power = _require(seg, "max_pep_w", float)
        if not power > 0:
            raise ProfileError(f"segment {i}: max_pep_w must be positive")
        segments.append(
            Segment(
                band=_require(seg, "band", str),
                low_hz=low,
                high_hz=high,
                emissions=frozenset(emissions),
                max_pep_w=power,
                max_bandwidth_hz=dict(bandwidths),
                note=seg.get("note", ""),
            )
        )
    segments.sort(key=lambda s: (s.low_hz, s.high_hz))
    interval = ident.get("interval_s", 0)
    if isinstance(interval, bool) or not isinstance(interval, int) or interval <= 0:
        raise ProfileError("identification.interval_s must be a positive integer")
    return Profile(
        id=_require(raw, "id", str),
        title=_require(raw, "title", str),
        jurisdiction=_require(raw, "jurisdiction", str),
        licence_class=_require(raw, "licence_class", str),
        itu_region=_require(raw, "itu_region", int),
        id_interval_s=interval,
        id_at_end=bool(ident.get("at_end", True)),
        segments=tuple(segments),
        sources=tuple(raw.get("sources", [])),
        notes=tuple(raw.get("notes", [])),
        sha256=digest,
    )


def occupied_span(dial_hz: float, rig_mode: str, bandwidth_hz: float,
                  audio_offset_hz: float) -> tuple[float, float]:
    """Return the low and high edge of the emitted signal.

    For sideband modes ``audio_offset_hz`` is the lowest audio frequency of
    the signal (for FT8, the offset shown in WSJT-X). For centred modes the
    offset is ignored and the signal is centred on the dial.
    """
    mode = rig_mode.upper()
    if mode in UPPER_SIDEBAND_MODES:
        low = dial_hz + audio_offset_hz
        return low, low + bandwidth_hz
    if mode in LOWER_SIDEBAND_MODES:
        high = dial_hz - audio_offset_hz
        return high - bandwidth_hz, high
    if mode in CENTRED_MODES:
        half = bandwidth_hz / 2
        return dial_hz - half, dial_hz + half
    raise ValueError(f"unknown rig mode: {rig_mode}")


def check_transmission(profile: Profile, *, dial_hz: float, rig_mode: str,
                       emission: str, bandwidth_hz: float, power_w: float,
                       audio_offset_hz: float = 0.0,
                       station_max_power_w: float | None = None) -> Verdict:
    """Decide whether a proposed emission fits the licence profile.

    The whole occupied span must be covered by contiguous segments that all
    allow the emission; power and bandwidth must meet the strictest of them.
    """
    numbers = {"dial_hz": dial_hz, "bandwidth_hz": bandwidth_hz,
               "power_w": power_w, "audio_offset_hz": audio_offset_hz}
    for name, value in numbers.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return Verdict(False, (f"{name} must be a finite number",))
    if dial_hz <= 0 or bandwidth_hz <= 0 or power_w <= 0 or audio_offset_hz < 0:
        return Verdict(False, ("frequency, bandwidth and power must be positive; offset not negative",))
    if emission not in EMISSIONS:
        return Verdict(False, (f"unknown emission class {emission!r}; use one of {', '.join(EMISSIONS)}",))
    try:
        low, high = occupied_span(dial_hz, rig_mode, bandwidth_hz, audio_offset_hz)
    except ValueError as exc:
        return Verdict(False, (str(exc),))

    covering: list[Segment] = []
    position = low
    for seg in profile.segments:
        if seg.high_hz <= position or not seg.allows(emission):
            continue
        if seg.low_hz > position:
            break
        covering.append(seg)
        position = seg.high_hz
        if position >= high:
            break

    if not covering or position < high or covering[0].low_hz > low:
        return Verdict(
            False,
            (f"{emission} from {low:.0f} Hz to {high:.0f} Hz is not inside a segment "
             f"that {profile.title} allows for {emission}",),
            low, high,
        )

    reasons = []
    limit_w = min(seg.max_pep_w for seg in covering)
    if station_max_power_w is not None:
        limit_w = min(limit_w, station_max_power_w)
    if power_w > limit_w:
        reasons.append(f"power {power_w:g} W is above the limit of {limit_w:g} W PEP here")
    for seg in covering:
        cap = seg.max_bandwidth_hz.get(emission)
        if cap is not None and bandwidth_hz > cap:
            reasons.append(f"bandwidth {bandwidth_hz:g} Hz is above {cap} Hz allowed for {emission} on {seg.band}")
    bands = tuple(dict.fromkeys(seg.band for seg in covering))
    if reasons:
        return Verdict(False, tuple(reasons), low, high, bands, limit_w)
    return Verdict(True, (f"inside {', '.join(bands)} for {emission} under {profile.title}",),
                   low, high, bands, limit_w)
