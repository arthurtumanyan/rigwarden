import json
import sqlite3

import pytest

from rigwarden.audit import AuditLog, verify
from rigwarden.qsolog import LogError, Qso, QsoLog, band_for, parse_adi


def qso(**kw):
    base = dict(call="k1abc", qso_date="20261222", time_on="1405", freq_mhz=14.0755, mode="ft8",
                rst_sent="-10", rst_rcvd="-12", gridsquare="FN42", station_callsign="W1AW")
    base.update(kw)
    return Qso(**base)


def test_add_query_dupe(tmp_path):
    log = QsoLog(tmp_path / "l.sqlite")
    log.add(qso())
    assert log.is_dupe("K1ABC", "20m", "FT8")
    assert not log.is_dupe("K1ABC", "40m", "FT8")
    rows = log.query(call="k1abc")
    assert rows[0]["call"] == "K1ABC" and rows[0]["band"] == "20m"


@pytest.mark.parametrize("bad", [dict(call="K1 ABC"), dict(qso_date="2026-12-22"),
                                 dict(time_on="25"), dict(freq_mhz=13.0),
                                 dict(comment="caf\u00e9"), dict(comment="<EOR>")])
def test_invalid_rejected(tmp_path, bad):
    with pytest.raises(LogError):
        QsoLog(tmp_path / "l.sqlite").add(qso(**bad))


def test_adi_round_trip(tmp_path):
    log = QsoLog(tmp_path / "l.sqlite")
    log.add(qso())
    log.add(qso(call="EK6AA", freq_mhz=7.074, comment="first QSO: tnx"))
    adi = log.export_adi()
    assert "<ADIF_VER:5>3.1.7<PROGRAMID:9>rigwarden<EOH>" in adi
    records = parse_adi(adi)
    assert len(records) == 2
    by_call = {r["CALL"]: r for r in records}
    assert by_call["EK6AA"]["COMMENT"] == "first QSO: tnx"
    assert float(by_call["K1ABC"]["FREQ"]) == pytest.approx(14.0755)
    assert by_call["K1ABC"]["BAND"] == "20m"


def test_band_for_edges():
    assert band_for(1.8) == "160m" and band_for(29.7) == "10m"
    with pytest.raises(LogError):
        band_for(11.0)


def test_audit_chain_and_tamper(tmp_path):
    path = tmp_path / "a.jsonl"
    log = AuditLog(path)
    for i in range(5):
        log.record("event", {"i": i})
    assert verify(path)[0]
    reopened = AuditLog(path)
    reopened.record("after-restart", {})
    assert verify(path) == (True, "6 entries intact")
    lines = path.read_text().splitlines()
    entry = json.loads(lines[2])
    entry["data"]["i"] = 99
    lines[2] = json.dumps(entry, sort_keys=True)
    path.write_text("\n".join(lines) + "\n")
    ok, detail = verify(path)
    assert not ok and "line 3" in detail
    with pytest.raises(ValueError):
        AuditLog(path)


def test_audit_detects_deleted_line(tmp_path):
    path = tmp_path / "a.jsonl"
    log = AuditLog(path)
    for i in range(3):
        log.record("event", {"i": i})
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert not verify(path)[0]


def test_log_from_phase_one_schema_gains_new_columns(tmp_path):
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE qso (id INTEGER PRIMARY KEY, band TEXT, call TEXT, qso_date TEXT,"
               " time_on TEXT, freq_mhz REAL, mode TEXT, submode TEXT, rst_sent TEXT, rst_rcvd TEXT,"
               " gridsquare TEXT, my_gridsquare TEXT, station_callsign TEXT, tx_pwr TEXT, comment TEXT)")
    db.execute("INSERT INTO qso (band, call, qso_date, time_on, freq_mhz, mode) VALUES"
               " ('20m', 'K1ABC', '20261222', '1405', 14.0755, 'FT8')")
    db.commit()
    db.close()
    log = QsoLog(path)
    log.add(qso(call="EK6AA", stx="12"))
    rows = log.query()
    assert {r["call"] for r in rows} == {"K1ABC", "EK6AA"}
    assert next(r for r in rows if r["call"] == "EK6AA")["stx"] == "12"


def test_logger_mode_names_become_adif_mode_and_submode(tmp_path):
    log = QsoLog(tmp_path / "l.sqlite")
    log.add(qso(mode="ft4"))
    log.add(qso(call="EK6AA", mode="USB", freq_mhz=14.2))
    rows = {r["call"]: r for r in log.query()}
    assert (rows["K1ABC"]["mode"], rows["K1ABC"]["submode"]) == ("MFSK", "FT4")
    assert (rows["EK6AA"]["mode"], rows["EK6AA"]["submode"]) == ("SSB", "USB")
    assert log.is_dupe("K1ABC", "20m", "FT4") and not log.is_dupe("K1ABC", "20m", "Q65")
