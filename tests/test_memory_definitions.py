import json
from dataclasses import replace
from pathlib import Path

import pytest

from rigwarden.__main__ import main
from rigwarden.memory.channel import (
    Channel, ChannelError, channel_from_dict, from_chirp_csv, parse_tone, to_chirp_csv,
)
from rigwarden.memory.definition import (
    BUILTIN_DIR, DefinitionError, load_definitions, parse_definition, roundtrip,
)
from rigwarden.memory.protocols import protocol_for

DEFS = load_definitions((BUILTIN_DIR,))
K5, UV5R, FT70 = DEFS["quansheng-uv-k5"], DEFS["baofeng-uv-5r"], DEFS["yaesu-ft70d"]
UV82 = DEFS["baofeng-uv-82"]
UV10R = DEFS["baofeng-uv-10r"]


def blank(definition):
    """An image whose channel slots are all unused."""
    if definition is FT70:
        image = bytearray(definition.image_size)
        image[0:5] = b"AH51G"
        image[1484:1486] = b"\xff\xff"           # no priority channel
        image[5450:5450 + 4800] = b"\xff" * 4800  # empty bank slots
        definition.apply_checksums(image)
        return image
    image = bytearray(b"\xff" * definition.image_size)
    bitmap = definition.tables.get("bitmap")
    if bitmap is not None:                         # a channel bitmap: no channel in use
        image[bitmap.offset:bitmap.end(definition.count)] = bytes(bitmap.end(definition.count) - bitmap.offset)
    return image


def record(definition, image, number, size=16):
    t = definition.tables["record"]
    start = t.offset + (number - definition.first) * t.stride
    return bytes(image[start:start + size])


def test_builtin_definitions_load_with_their_protocols():
    assert set(DEFS) >= {"quansheng-uv-k5", "baofeng-uv-5r", "baofeng-uv-82", "baofeng-uv-10r",
                         "yaesu-ft70d"}
    for definition in DEFS.values():
        protocol_for(definition.protocol, definition.image_size)
        summary = definition.summary()
        assert summary["power_levels"] and summary["modes"]


def test_uv5r_record_bytes():
    image = blank(UV5R)
    UV5R.apply(image, 5, Channel(5, 146_520_000, "rpt1", "-", 600_000, "FM", "100.0", "", "Low"))
    assert record(UV5R, image, 5) == bytes.fromhex("00206514 00205914 0000 e803 00 00 01 44")
    name = UV5R.tables["name"].offset + 5 * 16
    assert image[name:name + 7] == b"RPT1\xff\xff\xff"
    assert image[name + 7:name + 16] == b"\xff" * 9       # bytes after the name are left alone
    ch = UV5R.decode(image, 5)
    assert (ch.name, ch.duplex, ch.offset_hz, ch.tx_hz(), ch.tx_tone) == ("RPT1", "-", 600_000, 145_920_000, "100.0")


def test_uv82_record_matches_the_uv5r_but_names_keep_their_case():
    images = {}
    for definition in (UV5R, UV82):
        image = images[definition.id] = blank(definition)
        definition.apply(image, 127, Channel(127, 446_006_250, "Pmr1", "", 0, "NFM", "D023N", "88.5", "Low", True))
    assert record(UV82, images["baofeng-uv-82"], 127) == record(UV5R, images["baofeng-uv-5r"], 127)
    assert UV82.decode(images["baofeng-uv-82"], 127).name == "Pmr1"
    assert UV5R.decode(images["baofeng-uv-5r"], 127).name == "PMR1"


@pytest.mark.parametrize("power, stored, read_as_uv5r", [("High", 0, "High"), ("Mid", 1, "Low"), ("Low", 2, "stored 2")])
def test_uv10r_stores_three_power_levels(power, stored, read_as_uv5r):
    image = blank(UV10R)
    UV10R.apply(image, 5, Channel(5, 145_500_000, "CALL", power=power))
    assert record(UV10R, image, 5)[14] & 3 == stored
    assert UV10R.decode(image, 5).power == power
    assert UV5R.decode(image, 5).power == read_as_uv5r       # why the two versions need two definitions


def test_uv5r_dcs_codes_and_tx_off():
    image = blank(UV5R)
    UV5R.apply(image, 0, Channel(0, 446_006_250, "", "", 0, "NFM", "D023N", "D754R", "High"))
    raw = record(UV5R, image, 0)
    assert raw[10:12] == b"\x01\x00" and raw[8:10] == bytes([105 + 105, 0])
    UV5R.apply(image, 0, Channel(0, 162_550_000, "WX7", "off", 0, "FM", "", "", "High"))
    assert record(UV5R, image, 0)[4:8] == b"\xff" * 4
    assert UV5R.decode(image, 0).tx_hz() is None


def test_k5_record_bytes():
    image = blank(K5)
    K5.apply(image, 1, Channel(1, 145_500_000, "LOCAL", "+", 600_000, "NFM", "88.5", "88.5", "High"))
    assert record(K5, image, 1) == bytes.fromhex("f003de00 60ea0000 08 08 11 01 0a 000000")
    assert image[K5.tables["attr"].offset] == 0x82
    assert image[K5.tables["name"].offset:K5.tables["name"].offset + 16] == b"LOCAL     " + bytes(6)
    K5.apply(image, 1, None)
    assert K5.decode(image, 1) is None and image[K5.tables["attr"].offset] == 0x0F


def test_k5_tx_off_keeps_offset_equal_to_frequency():
    image = blank(K5)
    K5.apply(image, 3, Channel(3, 121_500_000, "AIR", "off", 0, "AM", "", "", "Low"))
    raw = record(K5, image, 3)
    assert raw[0:4] == raw[4:8] and raw[11] & 0x03 == 2
    assert K5.decode(image, 3).duplex == "off"


def test_ft70_record_bytes():
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, "RPT", "-", 600_000, "FM", "88.5", "88.5", "Mid"))
    raw = record(FT70, image, 1, 32)
    assert raw == bytes.fromhex("85 10 145500 82 0000 525054ffffff" + "ff" * 10 + "000600 08 00 0d 00 00")
    assert image[FT70.tables["flag"].offset] == 0x03
    ch = FT70.decode(image, 1)
    assert (ch.mode, ch.tx_tone, ch.rx_tone, ch.power) == ("FM", "88.5", "88.5", "Mid")


def test_ft70_recovers_6k25_steps_and_refuses_unstorable_frequencies():
    image = blank(FT70)
    FT70.apply(image, 2, Channel(2, 446_006_250, "PMR1", "", 0, "NFM", "", "", "Low"))
    assert FT70.decode(image, 2).freq_hz == 446_006_250
    assert any("units of 1000 Hz" in r for r in FT70.check(Channel(2, 145_500_100, power="Low")))


def test_ft70_single_tone_rules():
    reasons = FT70.check(Channel(1, 145_500_000, tx_tone="88.5", rx_tone="100.0", power="Low"))
    assert any("same value" in r for r in reasons)
    reasons = FT70.check(Channel(1, 145_500_000, tx_tone="", rx_tone="88.5", power="Low"))
    assert any("no squelch type" in r for r in reasons)


def test_ft70_refuses_to_clear_the_priority_channel():
    image = blank(FT70)
    FT70.apply(image, 2, Channel(2, 145_500_000, power="Low"))
    image[1484:1486] = (1).to_bytes(2, "big")
    with pytest.raises(ChannelError, match="priority"):
        FT70.apply(image, 2, None)


def test_an_unknown_power_is_shown_and_kept():
    image = blank(UV5R)
    UV5R.apply(image, 9, Channel(9, 145_500_000, "A", power="Low"))
    at = UV5R.tables["record"].offset + 9 * 16 + 14
    image[at] = image[at] & ~3 | 2                 # Low on a radio with three levels
    ch = UV5R.decode(image, 9)
    assert ch.power == "stored 2"
    UV5R.apply(image, 9, replace(ch, name="B", freq_hz=145_600_000))
    assert UV5R.decode(image, 9) == replace(ch, name="B", freq_hz=145_600_000) and image[at] & 3 == 2
    with pytest.raises(ChannelError, match="power must be one of High, Low"):
        UV5R.apply(image, 10, replace(ch, number=10))
    assert roundtrip(UV5R, bytes(image))["problems"] == [
        "channel 9: power stored 2 is not a level the definition knows"]
    assert ",stored" not in to_chirp_csv([ch], UV5R.power_watts())
    UV5R.apply(image, 9, replace(ch, power="Low"))
    assert image[at] & 3 == 1


def test_tried_on_radio_names_what_the_definition_has():
    raw = json.loads(FT70.path.read_text(encoding="utf-8"))
    assert FT70.summary()["not_tried_on_radio"] == ["special_channels", "settings", "banks"]
    for tried, reason in (
            ({"zones": {"fields": ["name"], "result": "added"}}, "has no zones, only channels, special_channels, set"),
            ({"banks": {"fields": ["name"], "result": ""}}, "banks needs the fields"),
            ({"banks": {"fields": [], "result": "read"}}, "banks needs the fields"),
            ({"settings": {"fields": ["volume", "loudness"], "result": "set"}}, "settings has no field loudness"),
            ({"channels": {"fields": ["frequency"], "result": "set"}}, "channels has no field frequency")):
        with pytest.raises(DefinitionError, match=reason):
            parse_definition({**raw, "tried_on_radio": tried})


def test_editing_keeps_bits_the_definition_does_not_describe():
    image = blank(UV5R)
    UV5R.apply(image, 9, Channel(9, 145_500_000, "A", power="High"))
    start = UV5R.tables["record"].offset + 9 * 16
    image[start + 12] = 0x35          # PTT ID code and other bits set on the radio
    UV5R.apply(image, 9, Channel(9, 145_500_000, "B", power="High"))
    assert image[start + 12] == 0x35


def test_a_simplex_channel_keeps_the_offset_the_radio_stored():
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, power="Low"))
    offset = FT70.tables["record"].offset + 24
    image[offset:offset + 3] = b"\x00\x06\x00"      # 600 kHz, unused while the duplex is simplex
    FT70.apply(image, 1, Channel(1, 145_550_000, power="Low"))
    assert FT70.decode(image, 1).freq_hz == 145_550_000 and image[offset:offset + 3] == b"\x00\x06\x00"
    FT70.apply(image, 1, Channel(1, 145_550_000, duplex="-", offset_hz=1_600_000, power="Low"))
    assert image[offset:offset + 3] == b"\x00\x16\x00"


def test_radio_limits_are_reported():
    reasons = UV5R.check(Channel(200, 50_000_000, "TOO LONG NAME", "", 0, "AM", "", "", "Max"))
    text = " ".join(reasons)
    for part in ("outside 0-127", "receive ranges", "mode AM", "power must", "longer than 7"):
        assert part in text


def test_roundtrip_of_programmed_images():
    for definition in (K5, UV5R, UV82, FT70, DEFS["anytone-d878uv2"]):
        image = blank(definition)
        first = definition.first
        definition.apply(image, first, Channel(first, 145_500_000, "ONE", "+", 600_000, "FM", "88.5", "",
                                               definition.power_levels[0].name))
        definition.apply(image, first + 1, Channel(first + 1, 433_500_000, "TWO", "", 0, "NFM", "D023N",
                                                   "D023N", definition.default_power()))
        definition.apply_checksums(image)
        result = roundtrip(definition, bytes(image))
        assert result["channels"] == 2 and result["problems"] == []


def test_tones_and_channels_from_tool_input():
    assert str(parse_tone("d023r")) == "D023R" and str(parse_tone("88.5")) == "88.5"
    with pytest.raises(ChannelError):
        parse_tone("88.6")
    with pytest.raises(ChannelError):
        channel_from_dict({"number": 1, "freq_hz": 145_000_000, "duplex": "+"})
    with pytest.raises(ChannelError, match="unknown"):
        channel_from_dict({"number": 1, "freq_hz": 145_000_000, "colour": "red"})


def test_chirp_csv_round_trip():
    channels = [
        Channel(0, 146_520_000, "CALL", "", 0, "FM", "", "", "High"),
        Channel(1, 145_150_000, "RPT", "-", 600_000, "FM", "88.5", "", "Low"),
        Channel(2, 433_000_000, "TSQ", "+", 1_600_000, "NFM", "100.0", "100.0", "High"),
        Channel(3, 438_000_000, "DCS", "split", 430_000_000, "NFM", "D023N", "D023R", "High"),
        Channel(4, 145_000_000, "X", "", 0, "FM", "D125N", "123.0", "Low", True),
    ]
    text = to_chirp_csv(channels, UV5R.power_watts())
    assert text.splitlines()[0].startswith("Location,Name,Frequency,Duplex,Offset,Tone")
    back = from_chirp_csv(text, {p.watts: p.name for p in UV5R.power_levels})
    assert back == channels


def test_definition_errors():
    raw = json.loads((BUILTIN_DIR / "baofeng-uv-5r.json").read_text())
    with pytest.raises(DefinitionError, match="format"):
        parse_definition({**raw, "format": "x"})
    broken = json.loads(json.dumps(raw))
    broken["channels"]["count"] = 1000
    with pytest.raises(DefinitionError, match="past the end"):
        parse_definition(broken)
    broken = json.loads(json.dumps(raw))
    broken["channels"]["mode"]["values"]["USB"] = {"wide": 1}
    with pytest.raises(DefinitionError, match="unknown modes"):
        parse_definition(broken)


def test_radio_new_and_radio_check(tmp_path, capsys):
    out = tmp_path / "retevis-rt5r.json"
    assert main(["radio-new", "--like", "baofeng-uv-5r", "--id", "retevis-rt5r", "--vendor", "Retevis",
                 "--model", "RT-5R", str(out)]) == 0
    made = json.loads(out.read_text())
    assert (made["id"], made["vendor"], made["chirp"]["model"]) == ("retevis-rt5r", "Retevis", "RT-5R")
    image = blank(UV5R)
    UV5R.apply(image, 0, Channel(0, 145_500_000, "TEST", power="High"))
    path = tmp_path / "backup.img"
    path.write_bytes(bytes(image) + b"\x00\xffchirp\xeeimg\x00\x01e30=")
    assert main(["radio-check", str(out), str(path)]) == 0
    printed = capsys.readouterr().out
    assert "Retevis RT-5R" in printed and "TEST" in printed and "0 problems" in printed
    assert main(["radio-new", "--like", "nothing", "--id", "a", "--vendor", "b", "--model", "c",
                 str(tmp_path / "x.json")]) == 2
    (tmp_path / "short.img").write_bytes(b"\x00" * 10)
    assert main(["radio-check", str(out), str(tmp_path / "short.img")]) == 1


def test_user_radio_dir_replaces_a_builtin(tmp_path):
    raw = json.loads((BUILTIN_DIR / "quansheng-uv-k5.json").read_text())
    raw["notes"] = ["local copy"]
    (tmp_path / "k5.json").write_text(json.dumps(raw))
    found = load_definitions((BUILTIN_DIR, Path(tmp_path)))
    assert found["quansheng-uv-k5"].notes == ("local copy",)
