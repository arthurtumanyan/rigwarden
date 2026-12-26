"""Settings beside the channels, extra channel fields, and what keeps them safe."""

import json
from dataclasses import replace

import pytest

from rigwarden.__main__ import main
from rigwarden.config import load_config
from rigwarden.memory.channel import Channel, ChannelError
from rigwarden.memory.definition import BUILTIN_DIR, DefinitionError, parse_definition, roundtrip
from rigwarden.memory.programmer import tx_verdict
from rigwarden.memory.protocols import protocol_for
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeFt70, FakeUv5r
from tests.test_memory_definitions import DEFS, FT70, K5, UV10R, UV5R, UV82, blank
from tests.test_memory_protocols import IDENT, MAGIC_UV82, uv5r_memory
from tests.test_memory_server import ok, run, type_code, write_config

D878 = DEFS["anytone-d878uv2"]


def changed(before, after):
    pages = [p for p in range(0, len(before), 4096) if before[p:p + 4096] != after[p:p + 4096]]
    return {i: after[i] for p in pages for i in range(p, min(p + 4096, len(before))) if before[i] != after[i]}


def written(definition, values, image=None):
    """The bytes that writing the settings changes in an image."""
    image = blank(definition) if image is None else image
    before = bytes(image)
    assert definition.write_settings(image, values) == []
    return changed(before, image)


def sample_values(item, definition):
    """Two values the field takes, so that at least one differs from what it holds."""
    takes = item.allowed()
    if item.kind == "number":
        low, high = takes["ranges"][0]
        return [low, high]
    if item.kind in ("choice", "bool"):
        return [takes["values"][0], takes["values"][-1]]
    if item.kind == "channel":
        return [definition.first, definition.first + 1]
    if item.kind == "members":
        return [[definition.first], [definition.first, definition.first + 1]]
    if item.kind == "tone":
        return ["88.5", "D754R"]
    known = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    letters = [c for c in known if c in takes["characters"]]
    return [letters[0] * item.size, letters[-1] * item.size]


def test_uv5r_settings_bytes():
    assert written(UV5R, {"squelch": 3, "transmit_timeout": 60, "backlight": "off", "beep": True}) == {
        0xE28: 3, 0xE31: 3, 0xE2E: 0, 0xE30: 1}
    assert written(UV5R, {"fm_radio": False, "active_display": "A"}) == {0xE52: 0b01101111}
    assert written(UV5R, {"ptt_id_code_2": "1*#", "power_on_line_2": "W1AW"}) == {
        0xB18: 1, 0xB19: 11, 0xB1A: 12,
        **dict(zip(range(0x182F, 0x1836), b"W1AW   "))}


def test_uv5r_vfo_frequency_sets_its_band():
    image = blank(UV5R)
    image[0xF10:0xF28] = bytes(0x18)
    written(UV5R, {"vfo_a_freq": 446_006_250, "vfo_a_offset": 7_600_000}, image)
    assert image[0xF10:0xF18] == bytes([4, 4, 6, 0, 0, 6, 2, 5]) and image[0xF22] == 1
    assert image[0xF18:0xF1E] == bytes([0, 0, 7, 6, 0, 0])
    written(UV5R, {"vfo_a_freq": 145_500_000}, image)
    assert image[0xF22] == 0 and UV5R.setting_values(image)["vfo_a_freq"] == {"value": 145_500_000}
    problems = UV5R.write_settings(image, {"vfo_a_freq": 200_000_000, "vfo_b_freq": 145_500_005})
    assert len(problems) == 2 and "130000000 to 176000000 or 400000000 to 520000000 Hz" in problems[0]


@pytest.mark.parametrize("version, known", [
    (b"HN5RV01BFB297", True), (b"  VerBFB291   ", True), (b"???????", True),
    (b"  VerBFB290   ", False), (b"  VerBFB231   ", False)])
def test_older_uv5r_firmware_leaves_out_what_it_stores_elsewhere(version, known):
    image = blank(UV5R)
    image[0x1838:0x1846] = version.ljust(14)
    held = UV5R.setting_values(image)
    assert "squelch" in held
    for name in ("voice", "vfo_a_step", "limit_vhf_low", "squelch_uhf_0"):
        assert (name in held) is known
    assert ("not documented" in " ".join(UV5R.write_settings(image, {"voice": "off"}))) is not known


def test_uv10r_vfo_power_levels():
    image = blank(UV10R)
    image[0xF10:0xF28] = bytes(0x18)
    assert written(UV10R, {"vfo_a_power": "Low"}, image) == {0xF27: 2}
    assert UV10R.setting_values(image)["vfo_a_power"] == {"value": "Low"}


def test_ft70_settings_keep_both_copies_and_their_sums():
    image = blank(FT70)
    FT70.apply(image, 7, Channel(7, 145_500_000, power="Low"))
    written(FT70, {"volume": 9, "priority_channel": 7, "vfo_scan_width": "all"}, image)
    assert image[0x6B6] == image[0x736] == 9 and image[0x69A] == image[0x71A] == 4
    assert image[0x5CC:0x5CE] == image[0x60C:0x60E] == b"\x00\x06"
    for start, at in ((0x5CA, 0x609), (0x60A, 0x649), (0x64A, 0x6C9), (0x6CA, 0x749)):
        assert image[at] == sum(image[start:at]) & 0xFF
    assert FT70.write_settings(image, {"priority_channel": 8}) == ["priority_channel: channel 8 is not in use"]
    assert FT70.write_settings(image, {"priority_channel": 901})
    written(FT70, {"priority_channel": None}, image)
    assert image[0x5CC:0x5CE] == b"\xff\xff"


def test_ft70_untouched_blocks_keep_their_sums():
    image = blank(FT70)
    image[0x609] = 0x55                            # a wrong sum, in a block this change leaves alone
    assert written(FT70, {"microphone_gain": 9}, image) == {0x4D7: 8}


def test_code_characters_follow_the_firmware():
    for definition in (UV5R, UV82, UV10R):
        image = blank(definition)
        image[6200:6207] = b"HN5RV01"
        assert written(definition, {"ptt_id_code_1": "9AD*#", "alarm_code": "1B#"}, image) == {
            2824: 9, 2825: 10, 2826: 13, 2827: 14, 2828: 15, 3218: 1, 3219: 11, 3220: 15}
        listed = {item["name"]: item for item in definition.list_settings(image)}
        assert listed["ptt_id_code_1"]["takes"]["characters"] == "0123456789ABCD*#"
        assert roundtrip(definition, bytes(image))["problems"] == []
        for other in (b"HN5RV02", b"BFB297\xff", b"???????"):
            image[6200:6207] = other
            held = definition.setting_values(image)
            assert held["ptt_id_code_1"] == {"value": None, "stored": "090a0d0e0f"}   # 10 is no character there
            assert held["alarm_code"] == {"value": "1*C"}


def test_ft70_texts_codes_and_cross_checks():
    image = blank(FT70)
    image[0x480:0x492] = bytes(range(1, 19))
    written(FT70, {"power_on_message": "W1AW"}, image)
    assert image[0x480:0x492] == b"\x00\x00W1AW\xff\xff" + b"\xff" * 10
    problems = FT70.write_settings(image, {"callsign": "/W1AW", "password_digits": "123", "power_on_message": "w1"})
    text = " ".join(problems)
    assert "first character" in text and "needs 4 characters" in text and "cannot hold 'w'" in text
    assert FT70.write_settings(image, {"pager_receive_1": 5, "pager_receive_2": 5}) == [
        "pager_receive_1 and pager_receive_2 must differ"]


def test_k5_settings_bytes():
    image = blank(K5)
    K5.apply(image, 20, Channel(20, 145_500_000, power="Low"))
    written(K5, {"call_channel": 20, "vox_level": 10, "dtmf_preload_time": 300, "power_on_line_1": "W1AW",
                 "fm_preset_2": 100_500_000, "scan_list_2_channel_1": 20, "dtmf_contact_1_code": "1*"}, image)
    assert (image[0xE70], image[0xE76], image[0xED5], image[0xF1D]) == (19, 9, 30, 19)
    assert image[0xEB0:0xEC0] == b"W1AW" + bytes(9) + b"\xff\xff\xff"
    assert image[0xE42:0xE44] == (1005).to_bytes(2, "little") and image[0x1C08:0x1C0B] == b"1*\xff"


@pytest.mark.parametrize("definition, name", [
    (UV5R, "limit_uhf_high"), (UV5R, "squelch_vhf_3"), (UV5R, "firmware_line_1"), (UV82, "limit_vhf_transmit"),
    (K5, "transmit_plan"), (K5, "transmit_350"), (K5, "scrambler_available"), (K5, "disabled")])
def test_transmit_limits_and_calibration_are_read_only(definition, name):
    image = blank(definition)
    before = bytes(image)
    value = sample_values(definition.settings[name], definition)[0]
    problems = definition.write_settings(image, {name: value})
    assert len(problems) == 1 and "read only" in problems[0] and image == before


def test_bad_values_are_refused_by_name():
    problems = UV5R.write_settings(blank(UV5R), {
        "squelch": 10, "beep": 1, "voice": "German", "transmit_timeout": 40, "nothing": 1, "ani_code": "12A",
        "vox": "loud", "led_standby": ["blue"], "channel_a": "5"})
    assert len(problems) == 9
    text = " ".join(problems)
    for part in ("squelch takes 0 to 9", "beep is true or false", "voice is one of off, English, Chinese",
                 "in steps of 15", "no setting nothing", "ani_code cannot hold 'A'", "vox takes 1 to 10 or 'off'",
                 "channel_a is a memory number, 0 to 127"):
        assert part in text


def test_unknown_stored_values_are_shown_and_kept():
    image = blank(UV5R)
    image[0xE48] = 0x77
    assert UV5R.setting_values(image)["alarm_mode"] == {"value": None, "stored": "77"}
    assert "alarm_mode: stored value 77" in roundtrip(UV5R, bytes(image))["unreadable_settings"]
    assert written(UV5R, {"squelch": 1}, image) == {0xE28: 1}


@pytest.mark.parametrize("definition", list(DEFS.values()), ids=lambda d: d.id)
def test_every_setting_stays_inside_its_own_bytes(definition):
    image = blank(definition)
    used = definition.numbers[:2] if any(f.kind == "channel" for f in definition.settings.values()) else ()
    for number in used:
        definition.apply(image, number, Channel(number, 145_500_000, power=definition.default_power()))
    sums = {at for _, _, at in definition.block_checksums}
    for name, item in definition.settings.items():
        if item.read_only:
            continue
        for value in sample_values(item, definition):
            work = bytearray(image)
            item.write(work, value, definition.references(item))
            assert item.read(work, definition.references(item)) == value, name
            assert set(changed(image, work)) <= item.covers(), name
            work = bytearray(image)
            definition.write_settings(work, {name: value})
            assert set(changed(image, work)) <= item.covers() | sums, name


@pytest.mark.parametrize("definition", list(DEFS.values()), ids=lambda d: d.id)
def test_settings_do_not_overlap_and_can_be_written_by_the_protocol(definition):
    owners = {}
    protocol = protocol_for(definition.protocol, definition.image_size)
    writable = {at for start, stop in protocol.write_areas() for at in range(start, stop)}
    for part in (definition, *definition.sets):
        for table in part.tables.values():
            for index in range(part.count if table.stride else 0):
                assert set(range(table.start(index), table.start(index) + table.stride)) <= writable
    for name, item in definition.settings.items():
        spec = item.spec
        mask = ((1 << spec.get("width", 8)) - 1) << spec.get("shift", 0)
        for at in range(item.at, item.at + item.size):
            for bit in range(8):
                if mask >> bit & 1:
                    assert (at, bit) not in owners, (name, owners.get((at, bit)))
                    owners[at, bit] = name
        if not item.read_only:
            assert item.covers() <= writable, name


def test_channel_extra_fields():
    image = blank(UV82)
    UV82.apply(image, 3, Channel(3, 145_500_000, "A", power="High", extra={"busy_lock": True, "signal_code": 4}))
    start = UV82.tables["record"].offset + 3 * 16
    assert image[start + 12] == 3 and image[start + 15] == 0b01001100
    ch = UV82.decode(image, 3)
    assert ch.extra == {"busy_lock": True, "ptt_id": "off", "signal_code": 4}
    with pytest.raises(ChannelError, match="extra field colour is not one of"):
        UV82.apply(image, 3, Channel(3, 145_500_000, power="High", extra={"colour": 1}))
    with pytest.raises(ChannelError, match="signal_code takes 1 to 15"):
        UV82.apply(image, 3, Channel(3, 145_500_000, power="High", extra={"signal_code": 16}))
    K5.apply(image := blank(K5), 1, Channel(1, 145_500_000, power="Low", extra={"scan_lists": "2", "step": "12.5"}))
    assert K5.decode(image, 1).extra["scan_lists"] == "2" and image[14] == 4
    with pytest.raises(ChannelError, match="scrambler is read only"):
        K5.apply(image, 1, Channel(1, 145_500_000, power="Low", extra={"scrambler": 3}))


def test_ft70_tuning_step_is_set_by_hand():
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, power="Low"))
    record = FT70.tables["record"].offset
    image[record + 31] |= 0x10                     # automatic step
    ch = FT70.decode(image, 1)
    FT70.apply(image, 1, Channel(1, 145_500_000, power="Low", extra={**ch.extra, "attenuator": True}))
    assert image[record + 31] == 0x30              # an unchanged step stays automatic
    FT70.apply(image, 1, Channel(1, 145_500_000, power="Low", extra={**ch.extra, "step": "12.5"}))
    assert image[record + 1] & 0x0F == 4 and image[record] & 0x40 and not image[record + 31] & 0x10


def test_d878_dmr_fields():
    image = blank(D878)
    D878.apply(image, 1, Channel(1, 433_500_000, "DMR", power="Low"))
    at = D878.tables["record"].start(0)
    image[at + 8] = image[at + 8] & 0xFC | 1       # a DMR channel made on the radio
    ch = D878.decode(image, 1)
    D878.apply(image, 1, Channel(1, 433_500_000, "DMR", mode="DMR", power="Low", extra={
        **ch.extra, "color_code": 7, "time_slot": 2, "contact": 300, "group_list": 5, "scan_list": "none"}))
    record = image[at:at + 64]
    assert (record[32], record[33], record[20:24], record[28], record[27]) == (7, 1, b"\x2b\x01\x00\x00", 4, 255)


def test_licence_check_follows_fields_that_move_the_transmitter(tmp_path):
    profile = load_config(write_config(tmp_path)).licence
    # A listening-only K5 channel transmits on its receive frequency once it is reversed.
    listen = {"number": 1, "freq_hz": 162_550_000, "duplex": "off", "power": "Low"}
    assert tx_verdict(Channel(**listen), K5, profile, 100) == (True, "receive only")
    assert not tx_verdict(Channel(**listen, extra={"reverse": True}), K5, profile, 100)[0]
    # Talkaround transmits on the output frequency; both must be allowed.
    repeater = {"number": 1, "freq_hz": 455_000_000, "duplex": "-", "offset_hz": 10_000_000, "power": "Low"}
    assert tx_verdict(Channel(**repeater), D878, profile, 100)[0]
    assert not tx_verdict(Channel(**repeater, extra={"talkaround": True}), D878, profile, 100)[0]
    listen["duplex"] = "off"
    assert tx_verdict(Channel(**listen, extra={"talkaround": True}), D878, profile, 100)[0]


@pytest.fixture
def uv82(tmp_path):
    memory = uv5r_memory(b"???????")
    memory[0xE20:0xE50] = bytes(0x30)
    memory[0xF08:0xF38] = bytes([1, 4, 5, 5, 0, 0, 0, 0] + [0] * 40)          # VFO A on 145.500 MHz
    radio = FakeUv5r(bytes(memory), MAGIC_UV82, IDENT)
    link = {"radio": "baofeng-uv-82", "port": "/dev/uv82", "write": True, "firmware": "???????"}
    station = Station(load_config(write_config(tmp_path, rigs=[{"id": "uv82", "memory": link}])),
                      WsjtxListener("127.0.0.1", 0), open_port=lambda path, baud, timeout: radio)
    station.programmer.sleep = lambda seconds: None
    return build_server(station), radio


def test_settings_are_listed_planned_confirmed_and_written(uv82):
    server, radio = uv82
    backup = ok(server, "memory_backup", {"rig_id": "uv82"})
    listed = ok(server, "memory_settings", {"image_id": backup["image"], "group": "menu"})
    squelch = next(s for s in listed["settings"] if s["name"] == "squelch")
    assert squelch["value"] == 0 and squelch["takes"] == {"ranges": [[0, 9]]}
    assert {s["group"] for s in listed["settings"]} == {"menu"} and "limits" in listed["groups"]
    assert listed["undocumented_bytes"] > 0 and any("FM broadcast preset" in a["holds"] for a in listed["not_editable"])
    everything = ok(server, "memory_settings", {"image_id": backup["image"]})
    assert "licence check" in next(s for s in everything["settings"] if s["name"] == "limit_uhf_high")["read_only"]

    plan = ok(server, "memory_plan", {"rig_id": "uv82", "settings": {
        "squelch": 4, "beep": False, "power_on_line_1": "W1AW", "vfo_a_freq": 146_520_000}})
    assert plan["writable"] and plan["changes"] == []
    assert plan["settings"][0] == {"name": "squelch", "label": "Squelch level", "before": 0, "after": 4}
    assert [s["name"] for s in plan["settings"]] == ["squelch", "vfo_a_freq", "power_on_line_1"]
    before = bytes(radio.memory)
    radio.power_cycle()
    error, result, asked = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert "Write 3 setting change(s) to Baofeng UV-82" in asked[0] and "Squelch level: 0 -> 4" in asked[0]
    assert result["settings"] == 3 and radio.writes == [0xE20, 0xF00, 0x1EE0]
    assert changed(before, radio.memory) == {
        0xE20: 4, 0xF08 + 2: 6, 0xF08 + 4: 2, **dict(zip(range(0x1EE0, 0x1EE7), b"W1AW   "))}
    radio.power_cycle()
    checked = ok(server, "memory_verify", {"rig_id": "uv82", "image_id": result["image"]})
    assert checked["matches"] is True and checked["settings"] == []
    diff = ok(server, "memory_diff", {"image_a": backup["image"], "image_b": result["image"]})
    assert diff["changes"] == [] and diff["settings"] == plan["settings"]


def test_settings_that_block_a_write(uv82):
    server, radio = uv82
    ok(server, "memory_backup", {"rig_id": "uv82"})
    for settings, reason in (
            ({"vfo_a_freq": 462_562_500}, "VFO A: transmit not allowed"),
            ({"vfo_a_shift": "-", "vfo_a_offset": 2_000_000}, "VFO A: transmit not allowed"),
            ({"vfo_b_power": "High"}, "VFO B: transmit not allowed"),       # its frequency is not set
            ({"limit_vhf_transmit": True}, "read only"),
            ({"channel_a": 9}, "channel 9 is not in use")):
        plan = ok(server, "memory_plan", {"rig_id": "uv82", "settings": settings})
        assert not plan["writable"] and reason in " ".join(plan["problems"])
        error, text, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
        assert error and "has problems" in text
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "settings": {"squelch": 0}})
    error, text, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error and "changes nothing" in text
    assert radio.writes == []


def test_channel_extras_through_the_server(uv82):
    server, _ = uv82
    ok(server, "memory_backup", {"rig_id": "uv82"})
    radios = ok(server, "memory_radios")["radios"]
    extra = next(r for r in radios if r["id"] == "baofeng-uv-82")["channel_extra"]
    assert extra["busy_lock"]["takes"] == {"values": [True, False]}
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "changes": [
        {"number": 1, "freq_hz": 146_520_000, "extra": {"busy_lock": True, "ptt_id": "end"}},
        {"number": 1, "name": "Call", "extra": {"ptt_id": "off"}}]})
    assert plan["changes"][0]["after"]["extra"] == {"busy_lock": True, "ptt_id": "off", "signal_code": 1}
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "changes": [
        {"number": 2, "freq_hz": 146_520_000, "extra": 5}]})
    assert plan["problems"] == ["extra must be an object of field names and values"]


def test_k5_skip_and_scan_lists_share_their_bits():
    image = blank(K5)
    K5.apply(image, 1, Channel(1, 145_500_000, power="Low", extra={"scan_lists": "1 and 2"}))
    ch = K5.decode(image, 1)
    assert not ch.skip
    K5.apply(image, 1, replace(ch, skip=True))         # an unchanged extra field does not undo the skip
    assert K5.decode(image, 1).skip and K5.decode(image, 1).extra["scan_lists"] == "none"
    K5.apply(image, 1, replace(K5.decode(image, 1), extra={"scan_lists": "2"}))
    assert not K5.decode(image, 1).skip


def test_ft70_setting_reaches_the_radio(tmp_path):
    image = blank(FT70)
    ports = {"/dev/ft70": FakeFt70(bytes(image), sending=True)}
    rigs = [{"id": "ft70", "memory": {"radio": "yaesu-ft70d", "port": "/dev/ft70", "write": True}}]
    station = Station(load_config(write_config(tmp_path, rigs=rigs)), WsjtxListener("127.0.0.1", 0),
                      open_port=lambda path, baud, timeout: ports[path])
    station.programmer.sleep = lambda seconds: None
    server = build_server(station)
    ok(server, "memory_backup", {"rig_id": "ft70"})
    plan = ok(server, "memory_plan", {"rig_id": "ft70", "settings": {"volume": 12}})
    receiver = ports["/dev/ft70"] = FakeFt70(bytes(image), sending=False)
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    held = FT70.setting_values(receiver.received)
    assert held["volume"] == {"value": 12} and FT70.checksums_ok(receiver.received)


def test_definition_settings_errors():
    raw = json.loads((BUILTIN_DIR / "baofeng-uv-5r.json").read_text())

    def parse(settings=None, **changes):
        return parse_definition({**raw, "vfos": [], "settings": settings or {}, **changes})

    number = {"label": "x", "kind": "number", "at": 100, "min": 0, "max": 9}
    for bad, reason in (
            ({"a": {**number, "kind": "slider"}}, "kind must be one of"),
            ({"a": {**number, "maximum": 9}}, "unknown maximum"),
            ({"a": {"label": "x", "kind": "choice", "at": 1}}, "missing values"),
            ({"a": {**number, "at": 6472}}, "lies outside the image"),
            ({"a": {**number, "max": 256}}, "does not fit"),
            ({"a": {**number, "shift": 6, "width": 3}}, "one byte"),
            ({"a": {**number, "count": 2}}, "declared twice"),
            ({"a": {**number, "special": {"off": 256}}}, "does not fit"),
            ({"a": {**number, "differs_from": "b"}}, "names no field")):
        with pytest.raises(DefinitionError, match=reason):
            parse(bad)
    with pytest.raises(DefinitionError, match="no setting"):
        parse(vfos=raw["vfos"])
    with pytest.raises(DefinitionError, match="needs the values"):
        parse_definition({**raw, "settings": {**raw["settings"], "vfo_{n}_power": {
            **raw["settings"]["vfo_{n}_power"], "values": ["Low", "Max"]}}})
    with pytest.raises(DefinitionError, match="area"):
        parse(areas=[{"at": 6000, "size": 1000, "holds": "x", "why": "y"}])
    with pytest.raises(DefinitionError, match="settings_like"):
        parse(settings_like="nothing")


def test_settings_like_shares_adds_and_leaves_out():
    raw = json.loads((BUILTIN_DIR / "baofeng-uv-82.json").read_text())
    raw["settings"]["squelch"] = None
    del raw["tried_on_radio"]   # it names squelch
    mine = parse_definition(raw)
    assert "squelch" not in mine.settings and "roger_receive" in mine.settings
    assert "roger_receive" not in UV5R.settings
    assert set(UV5R.settings) - set(mine.settings) == {"squelch"}
    assert mine.areas == UV5R.areas and mine.vfos == UV5R.vfos


def test_radio_check_lists_settings_and_undocumented_bytes(tmp_path, capsys):
    image = blank(UV5R)
    image[0xE28] = 5
    path = tmp_path / "backup.img"
    path.write_bytes(bytes(image))
    assert main(["radio-check", str(BUILTIN_DIR / "baofeng-uv-5r.json"), str(path)]) == 0
    printed = capsys.readouterr().out
    assert "squelch" in printed and "Squelch level" in printed and "(read only)" in printed
    assert "not a known value: vox: stored value ff" in printed
    assert "bytes are not described by the definition" in printed and "0x00e29-0x00e2a (blank)" in printed
