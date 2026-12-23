"""Turns QSOs logged by WSJT-X and by N1MM-style contest loggers into log entries.

The operator has already logged these QSOs in the other program, so a QSO
with an unreadable contest exchange is still kept, with the problem noted,
rather than lost. Each problem is also counted and the latest one kept for
station_status.
"""

from __future__ import annotations

import datetime
import threading

from .contest import Logbook
from .qsolog import LogError, Qso

_JULIAN_DAY_OF_ORDINAL_ZERO = 1721425


def _qdatetime(value: dict) -> tuple[str, str]:
    """UTC date YYYYMMDD and time HHMMSS from a decoded QDateTime."""
    if value["timespec"] not in (1, 2):
        raise LogError("WSJT-X sent a local time without a zone; set it to UTC")
    day = datetime.date.fromordinal(value["julian_day"] - _JULIAN_DAY_OF_ORDINAL_ZERO)
    stamp = datetime.datetime.combine(day, datetime.time()) + datetime.timedelta(
        milliseconds=value["ms_of_day"], seconds=-(value["offset_s"] or 0))
    return stamp.strftime("%Y%m%d"), stamp.strftime("%H%M%S")


def _plain(text: str | None) -> str:
    """Free text reduced to what an ADIF string field may hold."""
    return "".join(c for c in (text or "") if c.isascii() and c.isprintable() and c not in "<>").strip()


def _power(text: str | None) -> str:
    digits = (text or "").strip().upper().removesuffix("W").strip()
    return digits if digits.replace(".", "", 1).isdigit() else ""


def from_wsjtx(msg: dict) -> tuple[Qso, str | None, str | None]:
    """A QSO Logged message as a QSO plus its sent and received exchange text."""
    qso_date, time_on = _qdatetime(msg["time_on"])
    qso = Qso(
        call=msg["dx_call"] or "", qso_date=qso_date, time_on=time_on,
        freq_mhz=msg["tx_hz"] / 1e6, mode=msg["mode"] or "", rst_sent=_plain(msg["report_sent"]),
        rst_rcvd=_plain(msg["report_received"]), gridsquare=_plain(msg["dx_grid"]),
        my_gridsquare=_plain(msg["my_grid"]), station_callsign=_plain(msg["my_call"]),
        tx_pwr=_power(msg["tx_power"]), comment=_plain(msg["comments"]),
        operator=_plain(msg["operator_call"]),
    )
    return qso, _plain(msg["exchange_sent"]) or None, _plain(msg["exchange_received"]) or None


def from_n1mm(fields: dict) -> tuple[Qso, dict]:
    """A contactinfo or contactreplace document as a QSO plus exchange hints by field kind."""
    stamp = fields.get("timestamp", "")
    try:
        when = datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise LogError(f"timestamp {stamp!r} is not YYYY-MM-DD HH:MM:SS") from exc
    freq = next((f for f in (fields.get("txfreq"), fields.get("rxfreq")) if f and f.isdigit() and int(f)), None)
    try:
        # Frequencies come in units of 10 Hz; without a radio only the band (MHz) is known.
        freq_mhz = int(freq) / 1e5 if freq else float(fields.get("band", ""))
    except ValueError as exc:
        raise LogError("contact has neither a frequency nor a band") from exc
    serial_sent, serial_rcvd = fields.get("sntnr", ""), fields.get("rcvnr", "")
    qso = Qso(
        call=fields.get("call", ""), qso_date=when.strftime("%Y%m%d"), time_on=when.strftime("%H%M%S"),
        freq_mhz=freq_mhz, mode=fields.get("mode", ""), rst_sent=fields.get("snt", ""),
        rst_rcvd=fields.get("rcv", ""), gridsquare=fields.get("gridsquare", ""),
        station_callsign=fields.get("mycall", ""), operator=fields.get("operator", ""),
        tx_pwr=_power(fields.get("power")), comment=_plain(fields.get("comment")),
        stx=serial_sent if serial_sent.isdigit() and int(serial_sent) else "",
        srx=serial_rcvd if serial_rcvd.isdigit() and int(serial_rcvd) else "",
    )
    zone = fields.get("zone", "")
    zone = zone if zone.isdigit() and int(zone) else ""
    exchange = fields.get("exchange1", "")
    hints = {"cq_zone": zone, "itu_zone_or_hq": exchange or zone, "text": exchange,
             "grid4": fields.get("gridsquare", "")[:4] or exchange}
    return qso, hints


class LogIntake:
    """Sink for both listeners; keeps counts for station_status."""

    def __init__(self, logbook: Logbook):
        self.logbook = logbook
        self._lock = threading.Lock()
        self.counts = {"wsjtx_logged": 0, "n1mm_logged": 0, "n1mm_replaced": 0, "n1mm_deleted": 0,
                       "n1mm_already_logged": 0, "n1mm_unmatched": 0, "refused": 0}
        self.last_problem: str | None = None

    def _note(self, key: str, problem: str | None = None) -> None:
        with self._lock:
            self.counts[key] += 1
            if problem:
                self.last_problem = problem

    def wsjtx(self, msg: dict) -> None:
        try:
            qso, sent, rcvd = from_wsjtx(msg)
            result = self.logbook.record(qso, rcvd=rcvd, sent=sent, source="wsjtx", strict=False)
        except (LogError, ValueError) as exc:
            self._note("refused", f"WSJT-X QSO not logged: {exc}")
            return
        self._note("wsjtx_logged", result.get("unresolved"))

    def n1mm(self, kind: str, fields: dict) -> None:
        source_id = fields.get("id") or None
        existing = self.logbook.log.find_source("n1mm", source_id) if source_id else None
        if kind == "contactdelete":
            if existing is None:
                self._note("n1mm_unmatched")
                return
            self.logbook.log.delete(existing)
            self._note("n1mm_deleted")
            return
        if kind == "contactinfo" and existing is not None:
            # Another networked station repeated a contact that is already in the log.
            self._note("n1mm_already_logged")
            return
        if kind == "contactreplace" and existing is None:
            self._note("n1mm_unmatched")
            return
        try:
            qso, hints = from_n1mm(fields)
            result = self.logbook.record(qso, rcvd_hints=hints, source="n1mm", source_id=source_id,
                                         strict=False, replaces=existing)
        except (LogError, ValueError) as exc:
            self._note("refused", f"N1MM contact not logged: {exc}")
            return
        if kind == "contactreplace":
            self._note("n1mm_replaced", result.get("unresolved"))
        else:
            self._note("n1mm_logged", result.get("unresolved"))

    def snapshot(self) -> dict:
        with self._lock:
            return {**self.counts, "last_problem": self.last_problem}
