import json
import shutil
from pathlib import Path

import pytest

from rigwarden.contest import (BUILTIN_DIR, ContestError, Logbook, cabrillo_freq, grid_distance_km,
                               load_rules, parse_exchange)
from rigwarden.cty import CountryFile
from rigwarden.qsolog import LogError, Qso, QsoLog, parse_adi

CTY = CountryFile(Path(__file__).resolve().parent / "data" / "cty-sample.dat")


def book(tmp_path, call="EK6AA", countries=CTY, rule_dirs=(BUILTIN_DIR,)):
    return Logbook(QsoLog(tmp_path / "log.sqlite"), call, rule_dirs, countries)


def qso(call, freq, mode="CW", time_on="1200", date="20261128", **kw):
    return Qso(call=call, qso_date=date, time_on=time_on, freq_mhz=freq, mode=mode, **kw)


def test_builtin_rules_load():
    ids = {load_rules(p).id for p in BUILTIN_DIR.glob("*.json")}
    assert ids == {"cq-ww-cw", "cq-ww-ssb", "cq-wpx-cw", "cq-wpx-ssb", "iaru-hf", "ww-digi"}


def test_example_template_is_a_valid_rule_file():
    template = BUILTIN_DIR.parent.parent / "examples" / "contest-template.json"
    assert load_rules(template).id == "example-contest"


def rule_file(tmp_path, **changes):
    raw = json.loads((BUILTIN_DIR / "cq-ww-cw.json").read_text())
    raw.update(changes)
    path = tmp_path / "rule.json"
    path.write_text(json.dumps(raw))
    return path


@pytest.mark.parametrize("changes", [
    {"format": "other/1"}, {"dupe": "never"}, {"bands": []}, {"score": "sum"},
    {"points": [{"if": {"same_country": True}, "points": 0}]},
    {"points": [{"if": {"moon_phase": "full"}, "points": 1}, {"points": 1}]},
    {"points": [{"points": -1}]},
    {"multipliers": [{"name": "zone", "value": "rcvd:nothing", "per": "band"}]},
    {"multipliers": [{"name": "zone", "value": "rcvd:zone", "per": "hour"}]},
    {"exchange": {"sent": [{"name": "x", "kind": "colour", "width": 3}],
                  "rcvd": [{"name": "x", "kind": "text", "width": 3}]}},
])
def test_bad_rule_files_refused(tmp_path, changes):
    with pytest.raises(ContestError):
        load_rules(rule_file(tmp_path, **changes))


def test_duplicate_contest_id_refused(tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    shutil.copy(BUILTIN_DIR / "cq-ww-cw.json", extra / "copy.json")
    with pytest.raises(ContestError):
        book(tmp_path, rule_dirs=(BUILTIN_DIR, extra))


def test_parse_exchange():
    rules = load_rules(BUILTIN_DIR / "cq-ww-cw.json")
    assert parse_exchange(rules.rcvd, "5nn 5", "CW") == ["599", "5"]
    assert parse_exchange(rules.rcvd, "14", "CW", rst="579") == ["579", "14"]
    ssb = load_rules(BUILTIN_DIR / "cq-ww-ssb.json")
    assert parse_exchange(ssb.rcvd, "05", "SSB") == ["59", "5"]
    for bad in ("599", "599 41", "599 5 X", "59 5", "abc"):
        with pytest.raises(ValueError):
            parse_exchange(rules.rcvd, bad, "CW")
    iaru = load_rules(BUILTIN_DIR / "iaru-hf.json")
    assert parse_exchange(iaru.rcvd, "599 dl0hq", "CW")[1] == "DL0HQ"
    assert parse_exchange(iaru.rcvd, "59 R1", "SSB")[1] == "R1"
    with pytest.raises(ValueError):
        parse_exchange(iaru.rcvd, "599 91", "CW")


def test_session_lifecycle(tmp_path):
    lb = book(tmp_path)
    with pytest.raises(ContestError):
        lb.start("no-such-contest", "21")
    with pytest.raises(ContestError):
        lb.start("cq-ww-cw", "41")
    with pytest.raises(ContestError):
        lb.start("cq-ww-cw", "")
    first = lb.start("cq-ww-cw", "21")
    with pytest.raises(LogError):
        lb.start("cq-wpx-cw", "")
    assert lb.stop()["running"] is False
    with pytest.raises(ContestError):
        lb.stop()
    second = lb.start("cq-wpx-cw", "")
    assert second["session"] != first["session"]


def test_country_file_required_where_rules_use_countries(tmp_path):
    lb = book(tmp_path, countries=None)
    with pytest.raises(ContestError):
        lb.start("cq-ww-cw", "21")
    assert lb.start("ww-digi", "LN20")["running"]


def test_cq_ww_points_multipliers_dupes(tmp_path):
    lb = book(tmp_path)
    lb.start("cq-ww-cw", "21")
    assert lb.record(qso("K1ABC", 14.025), rcvd="599 5")["points"] == 3          # other continent
    assert lb.record(qso("K1ABC", 14.026), rcvd="599 5")["dupe"] is True
    assert lb.record(qso("4X4AA", 14.030), rcvd="20")["points"] == 1              # same continent
    assert lb.record(qso("EK8BB", 14.032), rcvd="21")["points"] == 0              # same country
    second = lb.record(qso("K1ABC", 7.010), rcvd="5")
    assert second["dupe"] is False and second["new_multipliers"] == ["zone 5", "country K"]
    mm = lb.record(qso("W1AW/MM", 7.012), rcvd="8")
    assert mm["new_multipliers"] == ["zone 8"] and "unresolved" in mm
    warc = lb.record(qso("DL1ABC", 10.120), rcvd="14")
    assert "not_in_contest" in warc
    score = lb.evaluate()
    assert score["qsos"] == 5 and score["dupes"] == 1 and score["out_of_contest"] == 1
    assert score["points"] == 7
    assert score["multipliers"] == {"zone": 5, "country": 4}
    assert score["claimed_score"] == 7 * 9
    assert [u["call"] for u in score["unresolved"]] == ["W1AW/MM"]


def test_cq_ww_north_america_rule(tmp_path):
    lb = book(tmp_path, call="K1ABC")
    lb.start("cq-ww-ssb", "5")
    assert lb.record(qso("VE3XYZ", 14.200, mode="USB"), rcvd="59 4")["points"] == 2
    assert lb.record(qso("XE1AA", 14.210, mode="SSB"), rcvd="6")["points"] == 2
    assert lb.record(qso("W6AA", 14.220, mode="LSB"), rcvd="3")["points"] == 0
    assert lb.record(qso("EK6AA", 14.230, mode="USB"), rcvd="21")["points"] == 3


def test_manual_qso_with_bad_exchange_refused(tmp_path):
    lb = book(tmp_path)
    lb.start("cq-ww-cw", "21")
    with pytest.raises(LogError):
        lb.record(qso("K1ABC", 14.025), rcvd="599")
    with pytest.raises(LogError):
        lb.record(qso("K1ABC", 14.025))
    assert lb.log.query() == []


def test_wpx_serials_points_and_prefixes(tmp_path):
    lb = book(tmp_path)
    lb.start("cq-wpx-cw", "")
    r1 = lb.record(qso("K1ABC", 14.025), rcvd="599 101")
    r2 = lb.record(qso("K2ABC", 7.010), rcvd="102")
    r3 = lb.record(qso("K1XYZ", 7.012), rcvd="599 7")
    r4 = lb.record(qso("4X4AA", 3.510), rcvd="45")
    r5 = lb.record(qso("EK8BB", 3.512), rcvd="9")
    assert [r["points"] for r in (r1, r2, r3, r4, r5)] == [3, 6, 6, 2, 1]
    assert r3["new_multipliers"] == []           # K1 already worked on 20 m; prefixes count once
    rows = lb.log.session_qsos(r1["session"])
    assert [r["stx"] for r in rows] == ["1", "2", "3", "4", "5"]
    assert rows[0]["stx_string"] == "599 1" and rows[0]["srx_string"] == "599 101"
    assert rows[0]["srx"] == "101" and rows[0]["contest_id"] == "CQ-WPX-CW"
    assert lb.evaluate()["multipliers"] == {"prefix": 4}


def test_wpx_serial_per_band(tmp_path):
    lb = book(tmp_path)
    lb.start("cq-wpx-cw", "", serial_per_band=True)
    lb.record(qso("K1ABC", 14.025), rcvd="1")
    lb.record(qso("K2ABC", 7.010), rcvd="1")
    lb.record(qso("K3ABC", 14.026), rcvd="2")
    session = lb.log.session()["id"]
    assert [r["stx"] for r in lb.log.session_qsos(session)] == ["1", "1", "2"]


def test_iaru_hq_points_and_per_band_multipliers(tmp_path):
    lb = book(tmp_path, call="DL1ABC")
    lb.start("iaru-hf", "28")
    assert lb.record(qso("DL2XYZ", 14.020), rcvd="599 28")["points"] == 1     # same zone
    assert lb.record(qso("PA3AAA", 14.022), rcvd="599 27")["points"] == 3     # same continent
    assert lb.record(qso("K1ABC", 14.024), rcvd="599 8")["points"] == 5       # other continent
    hq = lb.record(qso("DA0HQ", 14.026), rcvd="599 DARC")
    assert hq["points"] == 1 and hq["new_multipliers"] == ["hq DARC"]
    # Phone is a separate QSO, but the zone is not a new multiplier on the same band.
    phone = lb.record(qso("K1ABC", 14.200, mode="USB"), rcvd="59 8")
    assert phone["dupe"] is False and phone["points"] == 5 and phone["new_multipliers"] == []
    assert lb.record(qso("K1ABC", 14.030), rcvd="599 8")["dupe"] is True
    assert lb.evaluate()["multipliers"] == {"zone": 3, "hq": 1}


def test_ww_digi_distance_points(tmp_path):
    # Grid square centres on the equator 20 degrees apart: 2223.9 km.
    assert grid_distance_km("JJ00", "KJ00") == pytest.approx(2223.9, abs=0.5)
    lb = book(tmp_path, countries=None)
    lb.start("ww-digi", "LN20")
    near = lb.record(qso("UA3AAA", 14.074, mode="FT8", gridsquare="KO85"))
    far = lb.record(qso("JA1AA", 14.080, mode="FT4", gridsquare="PM95"))
    again = lb.record(qso("JA1AA", 14.074, mode="FT8", gridsquare="PM95"))
    other = lb.record(qso("K1ABC", 7.074, mode="FT8"), rcvd="FN42")
    assert near["points"] == 1 + int(grid_distance_km("LN20", "KO85") // 3000) == 1
    assert far["points"] == 1 + int(grid_distance_km("LN20", "PM95") // 3000) == 3
    assert again["dupe"] is True
    assert other["new_multipliers"] == ["field FN"]
    assert "not_in_contest" in lb.record(qso("K2AA", 14.070, mode="RTTY"), rcvd="FN30")


def test_check_before_working(tmp_path):
    lb = book(tmp_path)
    with pytest.raises(ContestError):
        lb.check("K1ABC", 14.025, "CW")
    lb.start("cq-ww-cw", "21")
    lb.record(qso("K1ABC", 14.025), rcvd="5")
    assert lb.check("k1abc", 14.030, "CW")["dupe"] is True
    on_40 = lb.check("K1ABC", 7.010, "CW")
    assert on_40["dupe"] is False and on_40["new_multipliers"] == ["country K"]
    assert lb.check("W1XYZ", 14.010, "CW")["new_multipliers"] == []
    assert lb.check("W1XYZ", 14.010, "CW")["exchange_multipliers"] == ["zone"]
    assert lb.check("JA1AA", 14.010, "CW")["expected"] == {
        "country": "Japan", "continent": "AS", "cq_zone": 25, "itu_zone": 45}


# The CQ WW template line, copied from https://cqww.com/cabrillo.htm.
CQWW_TEMPLATE_LINE = "QSO:  3799 PH 2000-11-26 0711 N6TW          59  03     JT1Z          59  23     0"


def test_cabrillo_matches_contest_template(tmp_path):
    lb = book(tmp_path, call="N6TW")
    lb.start("cq-ww-ssb", "3")
    lb.record(qso("JT1Z", 3.799, mode="LSB", date="20001126", time_on="071155"), rcvd="59 23")
    text, left_out = lb.cabrillo({"CATEGORY-OPERATOR": "single-op", "LOCATION": "DX",
                                  "SOAPBOX": ["first line", "second line"]})
    lines = text.split("\r\n")
    assert lines[:5] == ["START-OF-LOG: 3.0", "CREATED-BY: rigwarden 0.1.0", "CALLSIGN: N6TW",
                         "CONTEST: CQ-WW-SSB", "CATEGORY-OPERATOR: SINGLE-OP"]
    assert "SOAPBOX: second line" in lines and "CLAIMED-SCORE: 6" in lines
    assert CQWW_TEMPLATE_LINE in lines
    assert lines[-2:] == ["END-OF-LOG:", ""] and left_out == []


def test_cabrillo_ww_digi_and_left_out(tmp_path):
    lb = book(tmp_path, call="HC8N", countries=None)
    lb.start("ww-digi", "EI00")
    lb.record(qso("W1AW", 3.595, mode="FT8", date="20190831", time_on="1711", gridsquare="FN32"))
    lb.record(qso("K1ABC", 10.136, mode="FT8"), rcvd="FN42")
    text, left_out = lb.cabrillo({})
    template = "QSO:  3595 DG 2019-08-31 1711 HC8N          EI00     W1AW          FN32        0"
    assert any(line.split() == template.split() for line in text.split("\r\n"))
    assert [x["call"] for x in left_out] == ["K1ABC"]


@pytest.mark.parametrize("headers", [
    {"CATEGORY-POWER": "LEGAL-LIMIT"}, {"X-ANYTHING": "1"}, {"NAME": "two\nlines"},
    {"NAME": "Ar\u00e9"}, {"CATEGORY-BAND": ["ALL", "20M"]},
])
def test_cabrillo_bad_headers_refused(tmp_path, headers):
    lb = book(tmp_path)
    lb.start("cq-ww-cw", "21")
    with pytest.raises(ContestError):
        lb.cabrillo(headers)


@pytest.mark.parametrize("freq, expected", [(1.8305, "1831"), (14.0255, "14026"), (50.313, "50"),
                                            (144.174, "144"), (432.2, "432"), (1296.2, "1.2G")])
def test_cabrillo_frequency(freq, expected):
    assert cabrillo_freq(freq) == expected


def test_contest_adif_export(tmp_path):
    lb = book(tmp_path)
    session = lb.start("cq-wpx-cw", "")["session"]
    lb.record(qso("K1ABC", 14.025, operator="ek6aa"), rcvd="599 7")
    lb.stop()
    lb.record(qso("K2ABC", 14.025))
    records = parse_adi(lb.log.export_adi(session))
    assert len(records) == 1
    rec = records[0]
    assert (rec["CONTEST_ID"], rec["STX"], rec["SRX"], rec["SRX_STRING"], rec["OPERATOR"]) == \
        ("CQ-WPX-CW", "1", "7", "599 7", "EK6AA")
    assert len(parse_adi(lb.log.export_adi())) == 2


def test_scores_follow_edits(tmp_path):
    lb = book(tmp_path)
    lb.start("cq-ww-cw", "21")
    first = lb.record(qso("K1ABC", 14.025), rcvd="5")
    assert lb.record(qso("K1ABC", 14.026), rcvd="5")["dupe"] is True
    lb.log.delete(first["id"])
    assert lb.evaluate()["dupes"] == 0
