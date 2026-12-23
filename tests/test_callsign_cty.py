import os
from pathlib import Path

import pytest

from rigwarden.callsign import split, wpx_prefix
from rigwarden.cty import CountryFile, CtyError

SAMPLE = Path(__file__).resolve().parent / "data" / "cty-sample.dat"


@pytest.mark.parametrize("call, prefix", [
    # Examples from the CQ WPX rules.
    ("N8BJQ", "N8"), ("WD8ABC", "WD8"), ("HG19ABC", "HG19"), ("LY1000A", "LY1000"),
    ("OE25X", "OE25"), ("N8BJQ/KH9", "KH9"), ("PA/N8BJQ", "PA0"), ("XEFTJW", "XE0"),
    # Call area designator, operating suffixes, digits in the first characters.
    ("K1ABC/4", "K4"), ("W1AW/P", "W1"), ("DL1ABC/QRP", "DL1"), ("2E0ABC", "2E0"),
    ("9A1A", "9A1"), ("S50A", "S50"), ("3DA0RU", "3DA0"),
])
def test_wpx_prefix(call, prefix):
    assert wpx_prefix(call) == prefix


def test_maritime_mobile_has_no_prefix_or_country():
    assert wpx_prefix("W1AW/MM") is None
    assert split("W1AW/AM") == ("W1AW", None, True)


@pytest.mark.parametrize("bad", ["", "K1 ABC", "K1ABC//", "/P", "K1-ABC"])
def test_split_rejects_bad_calls(bad):
    with pytest.raises(ValueError):
        split(bad)


@pytest.fixture(scope="module")
def cty():
    return CountryFile(SAMPLE)


@pytest.mark.parametrize("call, country, cq, itu, continent", [
    ("EK6AA", "EK", 21, 29, "AS"),
    ("K1ABC", "K", 5, 8, "NA"),
    ("W0ABC", "K", 4, 7, "NA"),          # call area override (4)[7]
    ("K1ABC/0", "K", 4, 7, "NA"),        # area designator moves the station
    ("KH6XYZ", "KH6", 31, 61, "OC"),     # longest prefix wins over K
    ("N8BJQ/KH9", "KH9", 31, 65, "OC"),
    ("PA/N8BJQ", "PA", 14, 27, "EU"),
    ("IT9ABC", "IT9", 15, 28, "EU"),     # WAE-only entity counts as a country
    ("I2ABC", "I", 15, 28, "EU"),
    ("UA0AAA", "UA9", 19, 33, "AS"),
    ("RA3ABC", "UA", 16, 29, "EU"),
    ("N2NL/MM", "K", 7, 8, "NA"),        # whole-call entry beats the /MM rule
    ("DL1ABC/P", "DL", 14, 28, "EU"),
])
def test_lookup(cty, call, country, cq, itu, continent):
    loc = cty.lookup(call)
    assert (loc.prefix, loc.cq_zone, loc.itu_zone, loc.continent) == (country, cq, itu, continent)


def test_lookup_misses(cty):
    assert cty.lookup("W1AW/MM") is None
    assert cty.lookup("ZZ9ZZ") is None


@pytest.mark.parametrize("text", [
    "Nowhere: 1: 2:\n    XX;\n",
    "    EK;\n",
    "Armenia:  21:  29:  XX:  40.40:  -44.90:  -4.0:  EK:\n    EK;\n",
    "Armenia:  21:  29:  AS:  40.40:  -44.90:  -4.0:  EK:\n    E!K;\n",
    "",
])
def test_malformed_country_file_refused(tmp_path, text):
    path = tmp_path / "cty.dat"
    path.write_text(text, encoding="latin-1")
    with pytest.raises(CtyError):
        CountryFile(path)


@pytest.mark.skipif(not os.environ.get("RIGWARDEN_CTY_DAT"), reason="set RIGWARDEN_CTY_DAT to a full cty.dat")
def test_full_country_file():
    cty = CountryFile(os.environ["RIGWARDEN_CTY_DAT"])
    assert cty.lookup("EK6AA").country == "Armenia"
    assert cty.lookup("N8BJQ/KH9").country == "Wake Island"
    assert cty.lookup("KL7XYZ").country == "Alaska"
