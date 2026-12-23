"""Contest logging: rule files, exchanges, dupes, serial numbers, scoring and Cabrillo.

A rule file describes one contest the way a licence profile describes one
licence: bands and modes, the exchange both stations send, when a station may
be worked again, the QSO point rules and the multipliers. New contests are
added by writing a rule file; the engine has no contest-specific code.

Scores are worked out from the stored QSOs each time they are asked for, so
an edited or deleted QSO changes the score at once.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import __version__
from .callsign import wpx_prefix
from .cty import CountryFile
from .qsolog import LogError, Qso, QsoLog, adif_mode, band_for, validate

RULE_FORMAT = "rigwarden-contest/1"
BUILTIN_DIR = Path(__file__).resolve().parent / "contests"

FIELD_KINDS = ("rst", "serial", "cq_zone", "itu_zone_or_hq", "grid4", "text")
CONDITIONS = ("same_country", "same_continent", "both_continent", "band_in",
              "same_exchange", "rcvd_text")
MULTIPLIER_SCOPES = ("band", "band_mode", "contest")

# Cabrillo 3.0 QSO line frequency: kHz below 30 MHz, a band designator above.
_CABRILLO_BAND = {"6m": "50", "4m": "70", "2m": "144", "1.25m": "222", "70cm": "432", "23cm": "1.2G"}

CABRILLO_CATEGORIES = {
    "CATEGORY-OPERATOR": {"SINGLE-OP", "MULTI-OP", "CHECKLOG"},
    "CATEGORY-ASSISTED": {"ASSISTED", "NON-ASSISTED"},
    "CATEGORY-BAND": {"ALL", "160M", "80M", "40M", "20M", "15M", "10M", "6M", "4M", "2M", "222",
                      "432", "902", "1.2G", "2.3G", "3.4G", "5.7G", "10G", "24G", "47G", "75G",
                      "122G", "134G", "241G", "LIGHT", "VHF-3-BAND", "VHF-FM-ONLY"},
    "CATEGORY-MODE": {"CW", "DIGI", "FM", "RTTY", "SSB", "MIXED"},
    "CATEGORY-POWER": {"HIGH", "LOW", "QRP"},
    "CATEGORY-STATION": {"FIXED", "MOBILE", "PORTABLE", "ROVER", "ROVER-LIMITED", "ROVER-UNLIMITED",
                         "EXPEDITION", "HQ", "SCHOOL", "DISTRIBUTED"},
    "CATEGORY-TIME": {"6-HOURS", "12-HOURS", "24-HOURS"},
    "CATEGORY-TRANSMITTER": {"ONE", "TWO", "LIMITED", "UNLIMITED", "SWL"},
    "CATEGORY-OVERLAY": {"CLASSIC", "ROOKIE", "TB-WIRES", "YOUTH", "NOVICE-TECH", "OVER-50"},
}
CABRILLO_TEXT_TAGS = ("CERTIFICATE", "CLUB", "EMAIL", "GRID-LOCATOR", "LOCATION", "NAME",
                      "ADDRESS-CITY", "ADDRESS-STATE-PROVINCE", "ADDRESS-POSTALCODE",
                      "ADDRESS-COUNTRY", "OPERATORS")
CABRILLO_REPEATED_TAGS = ("ADDRESS", "SOAPBOX")

_GRID4 = re.compile(r"^[A-R]{2}[0-9]{2}(?:[A-X]{2})?$")
_TEXT = re.compile(r"^[A-Z0-9/]{1,10}$")
_HQ = re.compile(r"^(?=.*[A-Z])[A-Z0-9]{1,6}$")


class ContestError(ValueError):
    """A rule file that cannot be used, or a contest request that cannot be met."""


@dataclass(frozen=True)
class Field:
    name: str
    kind: str
    width: int
    zero_pad: int = 0


@dataclass(frozen=True)
class Rules:
    id: str
    title: str
    adif_contest_id: str
    cabrillo_contest: str
    bands: tuple[str, ...]
    modes: frozenset[str]
    dupe_per_mode: bool
    sent: tuple[Field, ...]
    rcvd: tuple[Field, ...]
    points: tuple[dict, ...]
    multipliers: tuple[dict, ...]
    cabrillo_transmitter_id: bool
    sources: tuple[str, ...]
    notes: tuple[str, ...]
    sha256: str

    @property
    def needs_country(self) -> bool:
        keys = {k for rule in self.points for k in rule.get("if", {})}
        values = {m["value"] for m in self.multipliers}
        return bool(keys & {"same_country", "same_continent", "both_continent"}) or "country" in values

    def mode_allowed(self, mode: str, submode: str) -> bool:
        return mode in self.modes or bool(submode) and submode in self.modes


def mode_class(mode: str) -> str:
    """cw, phone or digital, the classes that "once per band and mode" rules mean."""
    if mode == "CW":
        return "cw"
    if mode in ("SSB", "AM", "FM"):
        return "phone"
    return "digital"


def cabrillo_mode(mode: str) -> str:
    return {"CW": "CW", "SSB": "PH", "AM": "PH", "FM": "FM", "RTTY": "RY"}.get(mode, "DG")


def cabrillo_freq(freq_mhz: float) -> str:
    band = band_for(freq_mhz)
    if band in _CABRILLO_BAND:
        return _CABRILLO_BAND[band]
    khz = (Decimal(repr(freq_mhz)) * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return str(khz)


def _fields(raw, where: str) -> tuple[Field, ...]:
    if not isinstance(raw, list) or not raw:
        raise ContestError(f"{where} must be a non-empty list of fields")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or item.get("kind") not in FIELD_KINDS:
            raise ContestError(f"{where}[{i}]: kind must be one of {', '.join(FIELD_KINDS)}")
        width, pad = item.get("width"), item.get("zero_pad", 0)
        if not isinstance(item.get("name"), str) or not isinstance(width, int) or width < 1 \
                or not isinstance(pad, int) or not 0 <= pad <= width:
            raise ContestError(f"{where}[{i}]: needs a name, a positive width and a zero_pad within it")
        out.append(Field(item["name"], item["kind"], width, pad))
    if len({f.name for f in out}) != len(out):
        raise ContestError(f"{where}: field names must be unique")
    return tuple(out)


def load_rules(path: Path) -> Rules:
    path = Path(path)
    data = path.read_bytes()
    try:
        raw = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ContestError(f"{path.name} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("format") != RULE_FORMAT:
        raise ContestError(f"{path.name}: format must be {RULE_FORMAT}")
    for key in ("id", "title", "adif_contest_id", "cabrillo_contest"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ContestError(f"{path.name}: {key} must be a non-empty string")
    bands, modes = raw.get("bands"), raw.get("modes")
    if not isinstance(bands, list) or not bands or not isinstance(modes, list) or not modes:
        raise ContestError(f"{path.name}: bands and modes must be non-empty lists")
    if raw.get("dupe") not in ("band", "band_mode"):
        raise ContestError(f"{path.name}: dupe must be band or band_mode")
    exchange = raw.get("exchange", {})
    sent = _fields(exchange.get("sent"), f"{path.name}: exchange.sent")
    rcvd = _fields(exchange.get("rcvd"), f"{path.name}: exchange.rcvd")
    rcvd_names = {f.name for f in rcvd}

    points = raw.get("points")
    if not isinstance(points, list) or not points:
        raise ContestError(f"{path.name}: points must be a non-empty list of rules")
    for i, rule in enumerate(points):
        where = f"{path.name}: points[{i}]"
        if not isinstance(rule, dict):
            raise ContestError(f"{where} must be an object")
        conditions = rule.get("if", {})
        if not isinstance(conditions, dict) or set(conditions) - set(CONDITIONS):
            raise ContestError(f"{where}: conditions must be among {', '.join(CONDITIONS)}")
        for key in ("same_exchange", "rcvd_text"):
            if key in conditions and conditions[key] not in rcvd_names:
                raise ContestError(f"{where}: {key} names no received field")
        if "distance" in rule:
            spec = rule["distance"]
            if not isinstance(spec, dict) or not all(
                    isinstance(spec.get(k), int) and spec[k] >= 0 for k in ("base", "step_km")) \
                    or spec["step_km"] == 0 or spec.get("field") not in rcvd_names:
                raise ContestError(f"{where}: distance needs base, a positive step_km and a grid field")
        elif not isinstance(rule.get("points"), int) or rule["points"] < 0:
            raise ContestError(f"{where}: points must be a whole number of at least 0")
    if points[-1].get("if"):
        raise ContestError(f"{path.name}: the last points rule must have no condition")

    multipliers = raw.get("multipliers")
    if not isinstance(multipliers, list) or not multipliers:
        raise ContestError(f"{path.name}: multipliers must be a non-empty list")
    for i, mult in enumerate(multipliers):
        where = f"{path.name}: multipliers[{i}]"
        value = mult.get("value", "") if isinstance(mult, dict) else ""
        source, _, field = value.partition(":")
        if source in ("rcvd", "grid_field"):
            if field not in rcvd_names:
                raise ContestError(f"{where}: {value} names no received field")
        elif value not in ("country", "wpx"):
            raise ContestError(f"{where}: value must be country, wpx, rcvd:<field> or grid_field:<field>")
        if not isinstance(mult.get("name"), str) or mult.get("per") not in MULTIPLIER_SCOPES \
                or mult.get("only", "any") not in ("any", "number", "text"):
            raise ContestError(f"{where}: needs a name, per in {', '.join(MULTIPLIER_SCOPES)}"
                               " and only of any, number or text")
    if raw.get("score") != "points_times_multipliers":
        raise ContestError(f"{path.name}: score must be points_times_multipliers")
    return Rules(
        id=raw["id"], title=raw["title"], adif_contest_id=raw["adif_contest_id"].upper(),
        cabrillo_contest=raw["cabrillo_contest"].upper(), bands=tuple(bands),
        modes=frozenset(m.upper() for m in modes), dupe_per_mode=raw["dupe"] == "band_mode",
        sent=sent, rcvd=rcvd, points=tuple(points), multipliers=tuple(multipliers),
        cabrillo_transmitter_id=bool(raw.get("cabrillo_transmitter_id", False)),
        sources=tuple(raw.get("sources", [])), notes=tuple(raw.get("notes", [])),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _default_rst(mode: str) -> str:
    return "59" if mode_class(mode) == "phone" else "599"


def _check_value(field: Field, value: str, mode: str) -> str:
    value = value.upper()
    if field.kind == "rst":
        value = value.replace("N", "9").replace("T", "0")
        size = 2 if mode_class(mode) == "phone" else 3
        if not re.fullmatch(r"[1-5][1-9]{%d}" % (size - 1), value):
            raise ValueError(f"{field.name} {value!r} is not a {size}-digit report")
        return value
    if field.kind == "serial":
        if not value.isdigit() or int(value) < 1:
            raise ValueError(f"{field.name} {value!r} is not a serial number")
        return str(int(value))
    if field.kind == "cq_zone":
        if not value.isdigit() or not 1 <= int(value) <= 40:
            raise ValueError(f"{field.name} {value!r} is not a CQ zone (1 to 40)")
        return str(int(value))
    if field.kind == "itu_zone_or_hq":
        if value.isdigit():
            if not 1 <= int(value) <= 90:
                raise ValueError(f"{field.name} {value!r} is not an ITU zone (1 to 90)")
            return str(int(value))
        if not _HQ.fullmatch(value):
            raise ValueError(f"{field.name} {value!r} is neither an ITU zone nor a society abbreviation")
        return value
    if field.kind == "grid4":
        if not _GRID4.fullmatch(value):
            raise ValueError(f"{field.name} {value!r} is not a grid square")
        return value[:4]
    if not _TEXT.fullmatch(value):
        raise ValueError(f"{field.name} {value!r} must be up to ten letters, digits or /")
    return value


def parse_exchange(fields: tuple[Field, ...], text: str, mode: str, rst: str = "") -> list[str]:
    """Read an exchange as typed or logged, one value per field in order.

    When only the report is missing, as loggers often store it, the report is
    taken from ``rst`` or the usual 59 or 599."""
    tokens = text.upper().split()
    rst_slots = [i for i, f in enumerate(fields) if f.kind == "rst"]
    if rst_slots and len(tokens) == len(fields) - len(rst_slots):
        for i in rst_slots:
            tokens.insert(i, rst or _default_rst(mode))
    if len(tokens) != len(fields):
        names = " ".join(f.name for f in fields)
        raise ValueError(f"exchange {text!r} needs {len(fields)} values: {names}")
    return [_check_value(f, t, mode) for f, t in zip(fields, tokens)]


def _grid_centre(grid: str) -> tuple[float, float]:
    lon = (ord(grid[0]) - ord("A")) * 20 - 180 + int(grid[2]) * 2 + 1
    lat = (ord(grid[1]) - ord("A")) * 10 - 90 + int(grid[3]) + 0.5
    return lat, lon


def grid_distance_km(a: str, b: str) -> float:
    """Short-path distance between the centres of two 4-character grid squares."""
    (lat1, lon1), (lat2, lon2) = _grid_centre(a), _grid_centre(b)
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


class Logbook:
    """The station log with an optional running contest session."""

    def __init__(self, log: QsoLog, station_call: str, rule_dirs: tuple[Path, ...] = (BUILTIN_DIR,),
                 countries: CountryFile | None = None):
        self.log = log
        self.station_call = station_call.upper()
        self.countries = countries
        self.rules: dict[str, Rules] = {}
        for directory in rule_dirs:
            for path in sorted(Path(directory).glob("*.json")):
                rules = load_rules(path)
                if rules.id in self.rules:
                    raise ContestError(f"contest id {rules.id} is defined twice ({path})")
                self.rules[rules.id] = rules

    # Sessions

    def start(self, contest: str, my_exchange: str, serial_per_band: bool = False) -> dict:
        rules = self.rules.get(contest)
        if rules is None:
            raise ContestError(f"no contest {contest!r}; known: {', '.join(sorted(self.rules))}")
        if rules.needs_country and self.countries is None:
            raise ContestError(f"{rules.title} scores by country: set cty_dat in the station config")
        if rules.needs_country and self.countries.lookup(self.station_call) is None:
            raise ContestError(f"the country file has no country for the station call {self.station_call}")
        own = [f for f in rules.sent if f.kind not in ("rst", "serial")]
        tokens = my_exchange.upper().split()
        if len(tokens) != len(own):
            raise ContestError(f"my_exchange needs {len(own)} values: {' '.join(f.name for f in own)}")
        try:
            values = [_check_value(f, t, "CW") for f, t in zip(own, tokens)]
        except ValueError as exc:
            raise ContestError(str(exc)) from exc
        settings = {"my_exchange": " ".join(values), "serial_per_band": bool(serial_per_band)}
        session_id = self.log.start_session(rules.id, rules.sha256, settings)
        return self.session_info(self.log.session(session_id))

    def stop(self) -> dict:
        session = self._session(None)
        self.log.end_session(session["id"])
        return self.session_info(self.log.session(session["id"]))

    def session_info(self, session: dict) -> dict:
        rules = self.rules[session["rule_id"]]
        return {"session": session["id"], "contest": rules.id, "title": rules.title,
                "running": session["ended"] is None, **session["settings"],
                "rules_changed_since_start": rules.sha256 != session["rule_sha256"]}

    def _session(self, session_id: int | None) -> dict:
        session = self.log.session(session_id)
        if session is None:
            raise ContestError("no contest session is running" if session_id is None
                               else f"no contest session {session_id}")
        if session["rule_id"] not in self.rules:
            raise ContestError(f"contest rules {session['rule_id']} are no longer installed")
        return session

    # Logging

    def record(self, qso: Qso, *, rcvd: str | None = None, sent: str | None = None,
               rcvd_hints: dict | None = None, source: str = "manual",
               source_id: str | None = None, strict: bool = True, replaces: int | None = None) -> dict:
        """Log a QSO. In a contest session its exchanges are read, a serial is
        assigned when the sender gave none, and the QSO is scored.

        With ``strict`` an unreadable exchange refuses the QSO; otherwise the
        QSO is kept and the problem recorded, because the operator already
        logged it elsewhere."""
        session = self.log.session()
        if session is None:
            dupe = self.log.is_dupe(qso.call, band_for(qso.freq_mhz), qso.mode)
            row_id = self.log.add(qso, source=source, source_id=source_id, replaces=replaces)
            return {"id": row_id, "dupe": dupe}
        rules = self.rules[session["rule_id"]]
        settings = session["settings"]
        qso = validate(qso)
        if band_for(qso.freq_mhz) not in rules.bands or not rules.mode_allowed(qso.mode, qso.submode):
            # Kept in the session so the score can show it, without contest fields.
            row_id = self.log.add(qso, session_id=session["id"], source=source,
                                  source_id=source_id, replaces=replaces)
            return {"id": row_id, "session": session["id"], **self.evaluate(session["id"])["by_id"][row_id]}
        error = None
        try:
            sent_values = self._sent_values(rules, settings, session["id"], qso, sent)
            rcvd_values = self._rcvd_values(rules, qso, rcvd, rcvd_hints or {})
        except ValueError as exc:
            if strict:
                raise LogError(str(exc)) from exc
            error = str(exc)
            sent_values = rcvd_values = None
        fields = {"contest_id": rules.adif_contest_id}
        if sent_values is not None:
            fields["stx_string"] = " ".join(sent_values)
            fields["stx"] = next((v for f, v in zip(rules.sent, sent_values) if f.kind == "serial"), "")
        if rcvd_values is not None:
            fields["srx_string"] = " ".join(rcvd_values)
            fields["srx"] = next((v for f, v in zip(rules.rcvd, rcvd_values) if f.kind == "serial"), "")
        if error is not None:
            fields["srx_string"] = rcvd or ""
            fields["stx_string"] = sent or ""
        stored = Qso(**{**qso.__dict__, **fields})
        row_id = self.log.add(stored, session_id=session["id"], source=source,
                              source_id=source_id, exchange_error=error, replaces=replaces)
        result = self.evaluate(session["id"])["by_id"][row_id]
        return {"id": row_id, "session": session["id"], **result}

    def _sent_values(self, rules: Rules, settings: dict, session_id: int, qso: Qso,
                     sent: str | None) -> list[str]:
        if sent:
            return parse_exchange(rules.sent, sent, qso.mode, qso.rst_sent)
        own = iter(settings["my_exchange"].split())
        values = []
        for field in rules.sent:
            if field.kind == "rst":
                values.append(_check_value(field, qso.rst_sent or _default_rst(qso.mode), qso.mode))
            elif field.kind == "serial":
                values.append(_check_value(field, qso.stx or self._next_serial(session_id, settings, qso),
                                           qso.mode))
            else:
                values.append(next(own))
        return values

    def _next_serial(self, session_id: int, settings: dict, qso: Qso) -> str:
        rows = self.log.session_qsos(session_id)
        if settings["serial_per_band"]:
            band = band_for(qso.freq_mhz)
            rows = [r for r in rows if r["band"] == band]
        return str(len(rows) + 1)

    def _rcvd_values(self, rules: Rules, qso: Qso, rcvd: str | None, hints: dict) -> list[str]:
        if rcvd:
            return parse_exchange(rules.rcvd, rcvd, qso.mode, qso.rst_rcvd)
        known = {"rst": qso.rst_rcvd or _default_rst(qso.mode), "serial": qso.srx,
                 "grid4": qso.gridsquare[:4], **{k: v for k, v in hints.items() if v}}
        missing = [f.name for f in rules.rcvd if not known.get(f.kind)]
        if missing:
            raise ValueError(f"received exchange is missing {' '.join(missing)}")
        return [_check_value(f, known[f.kind], qso.mode) for f in rules.rcvd]

    # Scoring

    def _facts(self, rules: Rules, row: dict) -> dict:
        """What the point and multiplier rules can test about one QSO."""
        return {
            "band": row["band"],
            "rcvd": dict(zip((f.name for f in rules.rcvd), row["srx_string"].split())),
            "sent": dict(zip((f.name for f in rules.sent), row["stx_string"].split())),
            "wpx": wpx_prefix(row["call"]),
            "theirs": self.countries.lookup(row["call"]) if rules.needs_country else None,
        }

    @staticmethod
    def _points(rules: Rules, facts: dict, mine) -> int | None:
        """QSO points, or None when a rule needs the other station's country and it has none."""
        theirs = facts["theirs"]
        for rule in rules.points:
            matched = True
            for key, want in rule.get("if", {}).items():
                if key in ("same_country", "same_continent", "both_continent") and theirs is None:
                    return None
                if key == "same_country":
                    have = theirs.prefix == mine.prefix
                elif key == "same_continent":
                    have = theirs.continent == mine.continent
                elif key == "both_continent":
                    have, want = theirs.continent == want and mine.continent == want, True
                elif key == "band_in":
                    have, want = facts["band"] in want, True
                elif key == "same_exchange":
                    have, want = facts["rcvd"].get(want) == facts["sent"].get(want), True
                else:  # rcvd_text
                    have, want = not facts["rcvd"][want].isdigit(), True
                if have != want:
                    matched = False
                    break
            if matched:
                if "distance" in rule:
                    spec = rule["distance"]
                    km = grid_distance_km(facts["sent"][spec["field"]], facts["rcvd"][spec["field"]])
                    return spec["base"] + int(km // spec["step_km"])
                return rule["points"]
        return None

    @staticmethod
    def _multipliers(rules: Rules, facts: dict, mode: str) -> list[tuple[str, str, str]]:
        """(multiplier name, scope, value) for every multiplier this QSO can count for."""
        out = []
        for mult in rules.multipliers:
            source, _, field = mult["value"].partition(":")
            if source == "country":
                value = facts["theirs"].prefix if facts["theirs"] else None
            elif source == "wpx":
                value = facts["wpx"]
            elif field not in facts["rcvd"]:
                continue
            elif source == "grid_field":
                value = facts["rcvd"][field][:2]
            else:
                value = facts["rcvd"][field]
            only = mult.get("only", "any")
            if value is None or only == "number" and not value.isdigit() \
                    or only == "text" and value.isdigit():
                continue
            scope = {"band": facts["band"], "contest": "",
                     "band_mode": f"{facts['band']} {mode_class(mode)}"}[mult["per"]]
            out.append((mult["name"], scope, value))
        return out

    def _run(self, session_id: int | None) -> tuple[Rules, dict, set, set]:
        session = self._session(session_id)
        rules = self.rules[session["rule_id"]]
        mine = self.countries.lookup(self.station_call) if rules.needs_country else None
        if rules.needs_country and mine is None:
            raise ContestError(f"the country file has no country for the station call {self.station_call}")
        seen: set[tuple] = set()
        worked: set[tuple] = set()
        by_id, by_band = {}, {}
        totals = {"qsos": 0, "dupes": 0, "points": 0, "out_of_contest": 0}
        unresolved = []
        for row in self.log.session_qsos(session["id"]):
            result = {"call": row["call"], "band": row["band"], "dupe": False, "points": 0,
                      "new_multipliers": []}
            by_id[row["id"]] = result
            if row["band"] not in rules.bands or not rules.mode_allowed(row["mode"], row["submode"] or ""):
                result["not_in_contest"] = (f"{row['band']} {row['submode'] or row['mode']}"
                                            " is not a band and mode of this contest")
                totals["out_of_contest"] += 1
                continue
            key = (row["call"], row["band"], mode_class(row["mode"]) if rules.dupe_per_mode else "")
            if key in seen:
                result["dupe"] = True
                totals["dupes"] += 1
                continue
            seen.add(key)
            totals["qsos"] += 1
            band_totals = by_band.setdefault(row["band"], {"qsos": 0, "points": 0})
            band_totals["qsos"] += 1
            if row["exchange_error"]:
                result["unresolved"] = f"exchange not readable: {row['exchange_error']}"
                unresolved.append({"id": row["id"], "call": row["call"], "reason": result["unresolved"]})
                continue
            facts = self._facts(rules, row)
            points = self._points(rules, facts, mine)
            if points is None:
                result["unresolved"] = f"the country file has no country for {row['call']}"
                unresolved.append({"id": row["id"], "call": row["call"], "reason": result["unresolved"]})
            else:
                result["points"] = points
                totals["points"] += points
                band_totals["points"] += points
            for name, scope, value in self._multipliers(rules, facts, row["mode"]):
                if (name, scope, value) not in worked:
                    worked.add((name, scope, value))
                    result["new_multipliers"].append(f"{name} {value}")
        counts = {m["name"]: sum(1 for w in worked if w[0] == m["name"]) for m in rules.multipliers}
        state = {
            "session": session["id"], "contest": rules.id, "title": rules.title, **totals,
            "multipliers": counts, "per_band": by_band, "unresolved": unresolved,
            "claimed_score": totals["points"] * sum(counts.values()), "by_id": by_id,
        }
        return rules, state, seen, worked

    def evaluate(self, session_id: int | None = None) -> dict:
        return self._run(session_id)[1]

    def check(self, call: str, freq_mhz: float, mode: str) -> dict:
        """Whether a station would be a dupe in the running contest, and which
        multipliers it would be new for as far as its call alone shows."""
        rules, _, seen, worked = self._run(None)
        band = band_for(freq_mhz)
        call = call.upper()
        mode = adif_mode(mode)[0]
        key = (call, band, mode_class(mode) if rules.dupe_per_mode else "")
        facts = {"band": band, "rcvd": {}, "sent": {}, "wpx": wpx_prefix(call),
                 "theirs": self.countries.lookup(call) if rules.needs_country else None}
        new = [f"{name} {value}" for name, scope, value in self._multipliers(rules, facts, mode)
               if (name, scope, value) not in worked]
        where = self.countries.lookup(call) if self.countries else None
        return {"call": call, "band": band, "dupe": key in seen, "new_multipliers": new,
                "exchange_multipliers": [m["name"] for m in rules.multipliers
                                         if m["value"] not in ("country", "wpx")],
                # What the country file expects the station to send; the exchange it sends decides.
                "expected": {"country": where.country, "continent": where.continent,
                             "cq_zone": where.cq_zone, "itu_zone": where.itu_zone} if where else None}

    # Cabrillo

    def cabrillo(self, headers: dict, session_id: int | None = None) -> tuple[str, list[dict]]:
        """The session as a Cabrillo 3.0 log, and the QSOs left out of it with why.

        Dupes stay in, as the contest sponsors ask; QSOs outside the contest's
        bands and modes and QSOs with an unreadable exchange are left out."""
        rules, state, _, _ = self._run(session_id)
        lines = ["START-OF-LOG: 3.0", f"CREATED-BY: rigwarden {__version__}", f"CALLSIGN: {self.station_call}",
                 f"CONTEST: {rules.cabrillo_contest}"]
        for tag, value in headers.items():
            tag = tag.upper()
            values = value if isinstance(value, list) else [value]
            for item in values:
                item = str(item)
                if not item.isascii() or any(c in item for c in "\r\n"):
                    raise ContestError(f"{tag} must be plain ASCII on one line")
            if tag in CABRILLO_CATEGORIES:
                if len(values) != 1 or str(values[0]).upper() not in CABRILLO_CATEGORIES[tag]:
                    raise ContestError(f"{tag} must be one of {', '.join(sorted(CABRILLO_CATEGORIES[tag]))}")
                lines.append(f"{tag}: {str(values[0]).upper()}")
            elif tag in CABRILLO_TEXT_TAGS and len(values) == 1:
                lines.append(f"{tag}: {values[0]}")
            elif tag in CABRILLO_REPEATED_TAGS:
                lines.extend(f"{tag}: {item}" for item in values)
            else:
                raise ContestError(f"{tag} is not a Cabrillo header this export writes")
        lines.append(f"CLAIMED-SCORE: {state['claimed_score']}")
        left_out = []
        for row in self.log.session_qsos(state["session"]):
            result = state["by_id"][row["id"]]
            if "not_in_contest" in result or row["exchange_error"]:
                left_out.append({"id": row["id"], "call": row["call"],
                                 "reason": result.get("not_in_contest") or result.get("unresolved")})
                continue
            sent = " ".join(_cabrillo_value(f, v) for f, v in zip(rules.sent, row["stx_string"].split()))
            rcvd = " ".join(_cabrillo_value(f, v) for f, v in zip(rules.rcvd, row["srx_string"].split()))
            date = f"{row['qso_date'][:4]}-{row['qso_date'][4:6]}-{row['qso_date'][6:8]}"
            mycall = (row["station_callsign"] or self.station_call).upper()
            line = (f"QSO: {cabrillo_freq(row['freq_mhz']):>5} {cabrillo_mode(row['mode'])} {date} "
                    f"{row['time_on'][:4]} {mycall:<13} {sent} {row['call']:<13} {rcvd}")
            lines.append(line + " 0" if rules.cabrillo_transmitter_id else line.rstrip())
        lines.append("END-OF-LOG:")
        return "\r\n".join(lines) + "\r\n", left_out


def _cabrillo_value(field: Field, value: str) -> str:
    if field.zero_pad and value.isdigit():
        value = value.zfill(field.zero_pad)
    return value.ljust(field.width)
