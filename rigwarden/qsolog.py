"""Local QSO log with ADIF 3.1.7 export and import (ADI format)."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, fields
from pathlib import Path

ADIF_VERSION = "3.1.7"

# Band edges used only to fill the BAND field from a frequency (ADIF band enumeration).
_BANDS = (
    ("160m", 1.8, 2.0), ("80m", 3.5, 4.0), ("60m", 5.06, 5.45), ("40m", 7.0, 7.3),
    ("30m", 10.1, 10.15), ("20m", 14.0, 14.35), ("17m", 18.068, 18.168),
    ("15m", 21.0, 21.45), ("12m", 24.89, 24.99), ("10m", 28.0, 29.7),
    ("6m", 50.0, 54.0), ("4m", 70.0, 71.0), ("2m", 144.0, 148.0),
    ("1.25m", 222.0, 225.0), ("70cm", 420.0, 450.0), ("23cm", 1240.0, 1300.0),
)

_CALL = re.compile(r"^[A-Z0-9]{1,8}(/[A-Z0-9]{1,8}){0,2}$")
_DATE = re.compile(r"^\d{8}$")
_TIME = re.compile(r"^\d{4}(\d{2})?$")


# Names that loggers use as a mode but ADIF files as a submode of another mode.
_SUBMODE_PARENT = {
    "USB": "SSB", "LSB": "SSB", "FT4": "MFSK", "FT2": "MFSK", "FST4": "MFSK", "FST4W": "MFSK",
    "Q65": "MFSK", "JS8": "MFSK", "PSK31": "PSK", "PSK63": "PSK", "PSK125": "PSK",
}


class LogError(ValueError):
    """A QSO that cannot be stored or exported as valid ADIF."""


@dataclass(frozen=True)
class Qso:
    call: str
    qso_date: str
    time_on: str
    freq_mhz: float
    mode: str
    submode: str = ""
    rst_sent: str = ""
    rst_rcvd: str = ""
    gridsquare: str = ""
    my_gridsquare: str = ""
    station_callsign: str = ""
    tx_pwr: str = ""
    comment: str = ""
    operator: str = ""
    contest_id: str = ""
    stx: str = ""
    srx: str = ""
    stx_string: str = ""
    srx_string: str = ""


ADIF_FIELDS = {
    "call": "CALL", "qso_date": "QSO_DATE", "time_on": "TIME_ON", "freq_mhz": "FREQ",
    "mode": "MODE", "submode": "SUBMODE", "rst_sent": "RST_SENT", "rst_rcvd": "RST_RCVD",
    "gridsquare": "GRIDSQUARE", "my_gridsquare": "MY_GRIDSQUARE",
    "station_callsign": "STATION_CALLSIGN", "tx_pwr": "TX_PWR", "comment": "COMMENT",
    "operator": "OPERATOR", "contest_id": "CONTEST_ID", "stx": "STX", "srx": "SRX",
    "stx_string": "STX_STRING", "srx_string": "SRX_STRING",
}

# Columns that are not ADIF fields: which contest session a QSO belongs to,
# where it came from (manual, wsjtx, n1mm, adif), the sender's own ID for it,
# and why its contest exchange could not be read, if it could not.
_EXTRA_COLUMNS = {"band": "TEXT", "session_id": "INTEGER", "source": "TEXT",
                  "source_id": "TEXT", "exchange_error": "TEXT"}


def band_for(freq_mhz: float) -> str:
    for name, low, high in _BANDS:
        if low <= freq_mhz <= high:
            return name
    raise LogError(f"{freq_mhz} MHz is not inside a known amateur band")


def adif_mode(mode: str, submode: str = "") -> tuple[str, str]:
    """ADIF MODE and SUBMODE for a mode name as loggers use it (USB, FT4 and so on)."""
    mode, submode = mode.upper(), submode.upper()
    if not submode and mode in _SUBMODE_PARENT:
        return _SUBMODE_PARENT[mode], mode
    return mode, submode


def validate(qso: Qso) -> Qso:
    call = qso.call.upper()
    if not _CALL.fullmatch(call):
        raise LogError(f"call sign {qso.call!r} is not valid")
    if not _DATE.fullmatch(qso.qso_date) or not _TIME.fullmatch(qso.time_on):
        raise LogError("qso_date must be YYYYMMDD and time_on HHMM or HHMMSS (UTC)")
    band_for(qso.freq_mhz)
    for f in fields(qso):
        value = getattr(qso, f.name)
        if isinstance(value, str) and (not value.isascii() or any(c in value for c in "<>\r\n")):
            raise LogError(f"{f.name} must be plain ASCII without angle brackets or line breaks")
    for name in ("stx", "srx"):
        if getattr(qso, name) and not getattr(qso, name).isdigit():
            raise LogError(f"{name} must be a serial number of digits")
    mode, submode = adif_mode(qso.mode, qso.submode)
    return Qso(**{**qso.__dict__, "call": call, "mode": mode, "submode": submode,
                  "operator": qso.operator.upper(), "contest_id": qso.contest_id.upper()})


class QsoLog:
    """The station log. Listener threads and tool calls share it, so every
    statement runs under one lock."""

    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        wanted = {name: "REAL" if name == "freq_mhz" else "TEXT" for name in ADIF_FIELDS}
        wanted.update(_EXTRA_COLUMNS)
        with self._lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS qso (id INTEGER PRIMARY KEY)")
            present = {row[1] for row in self.db.execute("PRAGMA table_info(qso)")}
            for name, kind in wanted.items():
                if name not in present:
                    self.db.execute(f"ALTER TABLE qso ADD COLUMN {name} {kind}")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS contest_session (id INTEGER PRIMARY KEY, rule_id TEXT,"
                " rule_sha256 TEXT, settings TEXT, started REAL, ended REAL)")
            self.db.commit()

    def add(self, qso: Qso, *, session_id: int | None = None, source: str = "manual",
            source_id: str | None = None, exchange_error: str | None = None,
            replaces: int | None = None) -> int:
        """Store a QSO. With ``replaces`` it takes the place, and the row id, of
        an earlier QSO, so its order in the log stays the same."""
        qso = validate(qso)
        values = {name: getattr(qso, name) for name in ADIF_FIELDS}
        values.update(band=band_for(qso.freq_mhz), session_id=session_id, source=source,
                      source_id=source_id, exchange_error=exchange_error)
        if replaces is not None:
            values["id"] = replaces
        with self._lock:
            if replaces is not None:
                self.db.execute("DELETE FROM qso WHERE id = ?", (replaces,))
            cur = self.db.execute(
                f"INSERT INTO qso ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                list(values.values()),
            )
            self.db.commit()
            return cur.lastrowid

    def find_source(self, source: str, source_id: str) -> int | None:
        """Row id of the QSO that a logger sent under its own ID."""
        with self._lock:
            row = self.db.execute("SELECT id FROM qso WHERE source = ? AND source_id = ?",
                                  (source, source_id)).fetchone()
        return row[0] if row else None

    def delete(self, row_id: int) -> None:
        with self._lock:
            self.db.execute("DELETE FROM qso WHERE id = ?", (row_id,))
            self.db.commit()

    def _rows(self, sql: str, args: list) -> list[dict]:
        with self._lock:
            cur = self.db.execute(sql, args)
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]

    def query(self, call: str | None = None, band: str | None = None, limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM qso WHERE 1=1"
        args: list = []
        if call:
            sql += " AND call = ?"
            args.append(call.upper())
        if band:
            sql += " AND band = ?"
            args.append(band)
        sql += " ORDER BY qso_date DESC, time_on DESC LIMIT ?"
        args.append(max(1, min(int(limit), 1000)))
        return self._rows(sql, args)

    def session_qsos(self, session_id: int) -> list[dict]:
        """Every QSO of a contest session in the order it was logged."""
        return self._rows("SELECT * FROM qso WHERE session_id = ? ORDER BY id", [session_id])

    def is_dupe(self, call: str, band: str, mode: str) -> bool:
        mode, submode = adif_mode(mode)
        with self._lock:
            row = self.db.execute(
                "SELECT 1 FROM qso WHERE call = ? AND band = ? AND mode = ? AND IFNULL(submode, '') = ?"
                " LIMIT 1", (call.upper(), band, mode, submode)).fetchone()
        return row is not None

    def start_session(self, rule_id: str, rule_sha256: str, settings: dict) -> int:
        with self._lock:
            if self.db.execute("SELECT 1 FROM contest_session WHERE ended IS NULL").fetchone():
                raise LogError("a contest session is already running; stop it first")
            cur = self.db.execute(
                "INSERT INTO contest_session (rule_id, rule_sha256, settings, started) VALUES (?, ?, ?, ?)",
                (rule_id, rule_sha256, json.dumps(settings, sort_keys=True), time.time()))
            self.db.commit()
            return cur.lastrowid

    def end_session(self, session_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE contest_session SET ended = ? WHERE id = ? AND ended IS NULL",
                            (time.time(), session_id))
            self.db.commit()

    def session(self, session_id: int | None = None) -> dict | None:
        """A contest session by id, or the running one when no id is given."""
        if session_id is None:
            rows = self._rows("SELECT * FROM contest_session WHERE ended IS NULL", [])
        else:
            rows = self._rows("SELECT * FROM contest_session WHERE id = ?", [session_id])
        if not rows:
            return None
        rows[0]["settings"] = json.loads(rows[0]["settings"])
        return rows[0]

    def export_adi(self, session_id: int | None = None) -> str:
        out = [f"Exported by rigwarden\n<ADIF_VER:{len(ADIF_VERSION)}>{ADIF_VERSION}"
               f"<PROGRAMID:9>rigwarden<EOH>\n"]
        rows = self.query(limit=1000000) if session_id is None else self.session_qsos(session_id)
        for row in rows:
            parts = [_field("BAND", row["band"])]
            for name, tag in ADIF_FIELDS.items():
                value = row[name]
                if name == "freq_mhz":
                    value = f"{value:.6f}"
                parts.append(_field(tag, value))
            out.append("".join(p for p in parts if p) + "<EOR>\n")
        return "".join(out)


def _field(tag: str, value) -> str:
    if value is None or value == "":
        return ""
    text = str(value)
    return f"<{tag}:{len(text)}>{text}"


_TAG = re.compile(r"<([A-Za-z0-9_]+)(?::(\d+)(?::[A-Za-z])?)?>")


def parse_adi(text: str) -> list[dict]:
    """Parse ADI text into records of upper-case field name to value."""
    body_start = 0
    if not text.startswith("<"):
        eoh = re.search(r"<EOH>", text, re.IGNORECASE)
        body_start = eoh.end() if eoh else 0
    records, current, pos = [], {}, body_start
    while True:
        match = _TAG.search(text, pos)
        if not match:
            break
        name = match.group(1).upper()
        if name == "EOR":
            records.append(current)
            current, pos = {}, match.end()
            continue
        if name == "EOH":
            current, pos = {}, match.end()
            continue
        length = int(match.group(2) or 0)
        current[name] = text[match.end():match.end() + length]
        pos = match.end() + length
    return records
