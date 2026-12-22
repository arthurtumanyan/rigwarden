"""Local QSO log with ADIF 3.1.7 export and import (ADI format)."""

from __future__ import annotations

import re
import sqlite3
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


ADIF_FIELDS = {
    "call": "CALL", "qso_date": "QSO_DATE", "time_on": "TIME_ON", "freq_mhz": "FREQ",
    "mode": "MODE", "submode": "SUBMODE", "rst_sent": "RST_SENT", "rst_rcvd": "RST_RCVD",
    "gridsquare": "GRIDSQUARE", "my_gridsquare": "MY_GRIDSQUARE",
    "station_callsign": "STATION_CALLSIGN", "tx_pwr": "TX_PWR", "comment": "COMMENT",
}


def band_for(freq_mhz: float) -> str:
    for name, low, high in _BANDS:
        if low <= freq_mhz <= high:
            return name
    raise LogError(f"{freq_mhz} MHz is not inside a known amateur band")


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
    return Qso(**{**qso.__dict__, "call": call, "mode": qso.mode.upper()})


class QsoLog:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        columns = ", ".join(f"{name} TEXT" if name != "freq_mhz" else "freq_mhz REAL"
                            for name in ADIF_FIELDS)
        self.db.execute(f"CREATE TABLE IF NOT EXISTS qso (id INTEGER PRIMARY KEY, band TEXT, {columns})")
        self.db.commit()

    def add(self, qso: Qso) -> int:
        qso = validate(qso)
        names = list(ADIF_FIELDS)
        cur = self.db.execute(
            f"INSERT INTO qso (band, {', '.join(names)}) VALUES (?, {', '.join('?' for _ in names)})",
            [band_for(qso.freq_mhz), *(getattr(qso, n) for n in names)],
        )
        self.db.commit()
        return cur.lastrowid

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
        cur = self.db.execute(sql, args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def is_dupe(self, call: str, band: str, mode: str) -> bool:
        row = self.db.execute("SELECT 1 FROM qso WHERE call = ? AND band = ? AND mode = ? LIMIT 1",
                              (call.upper(), band, mode.upper())).fetchone()
        return row is not None

    def export_adi(self) -> str:
        out = [f"Exported by rigwarden\n<ADIF_VER:{len(ADIF_VERSION)}>{ADIF_VERSION}"
               f"<PROGRAMID:10>rigwarden<EOH>\n"]
        for row in self.query(limit=1000000):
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
