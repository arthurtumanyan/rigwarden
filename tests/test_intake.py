import time
from pathlib import Path

import pytest

from rigwarden.contest import Logbook
from rigwarden.cty import CountryFile
from rigwarden.intake import LogIntake, from_n1mm, from_wsjtx
from rigwarden.n1mm import parse as parse_n1mm
from rigwarden.qsolog import LogError, QsoLog, parse_adi
from rigwarden.wsjtx import WsjtxListener, parse as parse_wsjtx
from tests import wsjtx_packets as pk

DATA = Path(__file__).resolve().parent / "data"
CTY = CountryFile(DATA / "cty-sample.dat")
CONTACTINFO = (DATA / "n1mm-contactinfo.xml").read_bytes()


@pytest.fixture
def intake(tmp_path):
    return LogIntake(Logbook(QsoLog(tmp_path / "log.sqlite"), "EK6AA", countries=CTY))


def test_captured_qso_logged_becomes_a_qso():
    qso, sent, rcvd = from_wsjtx(parse_wsjtx(pk.CAPTURED_QSO_LOGGED))
    assert (qso.call, qso.qso_date, qso.time_on, qso.freq_mhz, qso.mode) == \
        ("T3ST", "20201030", "112857", 7.07595, "FT8")
    assert (qso.rst_sent, qso.rst_rcvd, qso.gridsquare, qso.station_callsign, qso.operator) == \
        ("-3", "-7", "JK73", "K0SWE", "T3STR")
    assert (qso.tx_pwr, qso.comment, sent, rcvd) == ("5", "Comment", "1B", "1D")


def test_captured_logged_adif_reads_as_adif():
    record, = parse_adi(parse_wsjtx(pk.CAPTURED_LOGGED_ADIF)["adif"])
    assert (record["CALL"], record["FREQ"], record["BAND"], record["TIME_ON"], record["OPERATOR"]) == \
        ("T3ST", "7.075950", "40m", "120816", "T3STR")


def test_local_time_refused():
    msg = parse_wsjtx(pk.CAPTURED_QSO_LOGGED)
    msg["time_on"] = {**msg["time_on"], "timespec": 0}
    with pytest.raises(LogError):
        from_wsjtx(msg)


def test_wsjtx_qso_logged_outside_contest(intake):
    intake.wsjtx(parse_wsjtx(pk.CAPTURED_QSO_LOGGED))
    row, = intake.logbook.log.query()
    assert (row["call"], row["band"], row["source"], row["operator"]) == ("T3ST", "40m", "wsjtx", "T3STR")
    assert intake.snapshot()["wsjtx_logged"] == 1


def test_wsjtx_contest_exchange_and_unreadable_one_kept(intake):
    intake.logbook.start("ww-digi", "LN20")
    intake.wsjtx(parse_wsjtx(pk.qso_logged_contest("K1ABC", "FN42", "LN20", "FN42")))
    intake.wsjtx(parse_wsjtx(pk.qso_logged_contest("JA1AA", "", "LN20", "")))
    intake.wsjtx(parse_wsjtx(pk.CAPTURED_QSO_LOGGED))   # Field Day exchange in a WW Digi session
    score = intake.logbook.evaluate()
    assert score["qsos"] == 3 and score["points"] == 3
    assert [u["call"] for u in score["unresolved"]] == ["JA1AA", "T3ST"]
    snap = intake.snapshot()
    assert snap["wsjtx_logged"] == 3 and "not readable" in snap["last_problem"]


def test_listener_hands_only_qso_logged_to_the_log(intake):
    listener = WsjtxListener("127.0.0.1", 0, on_logged=intake.wsjtx)
    listener.ingest(pk.CAPTURED_QSO_LOGGED, time.time())
    listener.ingest(pk.CAPTURED_LOGGED_ADIF, time.time())
    listener.ingest(pk.decode("CQ K1ABC FN42"), time.time())
    assert len(intake.logbook.log.query()) == 1
    assert len(listener.snapshot()["logged_recent"]) == 2


def test_n1mm_fields_become_a_qso():
    qso, hints = from_n1mm(parse_n1mm(CONTACTINFO)[1])
    assert (qso.call, qso.qso_date, qso.time_on, qso.freq_mhz, qso.mode) == \
        ("K1ABC", "20260530", "140531", 14.02547, "CW")
    assert (qso.stx, qso.srx, qso.rst_sent, qso.operator) == ("12", "345", "599", "EK6AA")
    assert hints["cq_zone"] == "5"


def test_n1mm_band_only_without_radio():
    fields = parse_n1mm(CONTACTINFO)[1]
    fields.update(txfreq="", rxfreq="", band="3.5")
    assert from_n1mm(fields)[0].freq_mhz == 3.5
    fields.update(band="")
    with pytest.raises(LogError):
        from_n1mm(fields)


def test_n1mm_contest_flow(intake):
    intake.logbook.start("cq-wpx-cw", "")
    kind, fields = parse_n1mm(CONTACTINFO)
    intake.n1mm(kind, fields)
    intake.n1mm(kind, fields)                         # repeated by a networked station
    row, = intake.logbook.log.query()
    assert (row["stx_string"], row["srx_string"], row["source_id"]) == \
        ("599 12", "599 345", "4f2a0c6e9b8d4e1fa7c3d5b6e8f90123")

    intake.n1mm("contactreplace", {**fields, "call": "K1ABD", "rcvnr": "346"})
    replaced, = intake.logbook.log.query()
    assert replaced["id"] == row["id"] and replaced["call"] == "K1ABD" and replaced["srx"] == "346"

    intake.n1mm("contactdelete", {"id": fields["id"], "call": "K1ABD"})
    intake.n1mm("contactdelete", {"id": "unknown"})
    assert intake.logbook.log.query() == []
    snap = intake.snapshot()
    assert (snap["n1mm_logged"], snap["n1mm_already_logged"], snap["n1mm_replaced"],
            snap["n1mm_deleted"], snap["n1mm_unmatched"]) == (1, 1, 1, 1, 1)


def test_n1mm_refused_contact_counted(intake):
    intake.n1mm("contactinfo", {"call": "K1ABC", "timestamp": "yesterday"})
    snap = intake.snapshot()
    assert snap["refused"] == 1 and "timestamp" in snap["last_problem"]
