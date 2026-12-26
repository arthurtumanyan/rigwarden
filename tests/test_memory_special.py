"""Special channels (home, scan limits, VFOs), bank members and the forms of a mode."""

import gzip
import json
from dataclasses import replace
from pathlib import Path

import pytest

from rigwarden.config import load_config
from rigwarden.memory.channel import Channel, ChannelError
from rigwarden.memory.definition import BUILTIN_DIR, DefinitionError, parse_definition, roundtrip
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeFt70, FakeK5
from tests.test_memory_definitions import DEFS, FT70, K5, UV5R, UV82, blank
from tests.test_memory_server import ok, run, type_code, write_config

EVIDENCE = Path(__file__).resolve().parent.parent / "evidence/2026-12-24-ft70d/ft70d-a.img.gz"
HOME, SKIP, PMS = 0x10CA, 0x9DCA, 0xAA4A


def real_ft70():
    return bytearray(gzip.decompress(EVIDENCE.read_bytes())[:FT70.image_size])


def changed(before, after):
    return {i for i in range(len(before)) if before[i] != after[i]}


def u16(image, at):
    return int.from_bytes(image[at:at + 2], "big")


# Special channels -------------------------------------------------------------

def test_home_channels_of_a_real_ft70():
    image = real_ft70()
    found, problems = FT70.special_channels(image)
    assert problems == [] and [ch.number for ch in found] == [f"Home{i}" for i in range(1, 13)]
    assert [ch.freq_hz // 1000 for ch in found] == [
        540, 1800, 50000, 88000, 95750, 108000, 145000, 174000, 222000, 433000, 470000, 860000]
    assert {ch.number for ch in found if ch.extra.get("mode_select") == "AMS"} == {"Home7", "Home10"}
    assert roundtrip(FT70, bytes(image))["problems"] == []


def test_ft70_home_channel_is_changed_in_place_and_never_cleared():
    image = real_ft70()
    before = bytes(image)
    home = FT70.decode(image, "Home7")
    FT70.apply(image, "Home7", replace(home, freq_hz=145_500_000, name="CALL"))
    record = HOME + 6 * 32
    assert changed(before, image) == {record + 3, *range(record + 8, record + 12)}
    assert image[record + 2:record + 5] == b"\x14\x55\x00" and FT70.decode(image, "Home7").name == "CALL"
    with pytest.raises(ChannelError, match="always holds a frequency"):
        FT70.apply(image, "Home7", None)
    for freq, reason in ((108_000_000, "above Home6"), (174_000_000, "below Home8")):
        with pytest.raises(ChannelError, match=reason):
            FT70.apply(bytearray(image), "Home7", replace(home, freq_hz=freq))
    with pytest.raises(ChannelError, match="no skip"):
        FT70.apply(image, "Home7", replace(home, skip=True))


@pytest.mark.parametrize("name, flag, record", [
    ("Skip901", 0x2B8E, SKIP), ("Skip999", 0x2B8E + 98, SKIP + 98 * 32),
    ("L1", 0x2BF2, PMS), ("U1", 0x2BF3, PMS + 32), ("U49", 0x2BF2 + 97, PMS + 97 * 32)])
def test_ft70_skip_search_and_scan_limits(name, flag, record):
    image = real_ft70()
    before = bytes(image)
    assert FT70.decode(image, name) is None
    FT70.apply(image, name, Channel(name, 145_500_000, power="High"))
    assert image[flag] == 3 and image[record:record + 6] == b"\x05\x00\x14\x55\x00\xc0"
    assert changed(before, image) <= {flag, *range(record, record + 32)}
    assert FT70.decode(image, name).freq_hz == 145_500_000
    with pytest.raises(ChannelError, match="no name"):
        FT70.apply(image, name, Channel(name, 145_500_000, "X", power="High"))
    FT70.apply(image, name, None)
    assert image == before


def test_k5_vfos():
    image = blank(K5)
    assert K5.special_channels(image) == ([], [])
    before = bytes(image)
    vfo = Channel("F3B", 145_500_000, "", "+", 600_000, "NFM", "88.5", power="Low", extra={"step": "12.5"})
    K5.apply(image, "F3B", vfo)
    start = 0xC80 + 5 * 16
    assert image[start:start + 16] == bytes.fromhex("f003de00 60ea0000 00 08 10 01 02 00 04 00")
    assert changed(before, image) <= set(range(start, start + 16))
    assert K5.decode(image, "F3B").offset_hz == 600_000
    with pytest.raises(ChannelError, match="between 137000000 and 173999990 Hz"):
        K5.apply(image, "F3B", replace(vfo, freq_hz=433_500_000))
    with pytest.raises(ChannelError, match="extra field scan_lists is not one of"):
        K5.apply(image, "F3B", replace(vfo, extra={"scan_lists": "1"}))
    with pytest.raises(ChannelError, match="always holds"):
        K5.apply(image, "F3B", None)
    with pytest.raises(ChannelError, match="outside 1-200, F1A to F7B"):
        K5.apply(image, "F8A", replace(vfo, number="F8A"))


@pytest.mark.parametrize("definition", [d for d in DEFS.values() if d.sets], ids=lambda d: d.id)
def test_special_channels_overlap_nothing(definition):
    owners = {}
    for part in (definition, *definition.sets):
        for table, t in part.tables.items():
            for at in (t.start(i) + byte for i in range(part.count) for byte in range(t.stride)):
                assert at not in owners, (part.special, table, owners.get(at))
                owners[at] = (part.special and part.special.id, table)
    for item in definition.settings.values():
        assert not item.covers() & set(owners), item.name
    for area in definition.areas:
        assert not set(range(area["at"], area["at"] + area["size"])) & set(owners), area["holds"]


def test_special_set_declarations_are_checked():
    raw = json.loads((BUILTIN_DIR / "quansheng-uv-k5.json").read_text())
    vfo = raw["channels"]["special"][0]

    def parse(**changes):
        entry = {k: v for k, v in {**vfo, **changes}.items() if v is not None}
        return parse_definition({**raw, "channels": {**raw["channels"], "special": [entry]}})

    for bad, reason in (
            ({"colour": 1}, "unknown colour"), ({"id": None}, "missing: id"), ({"tables": {}}, "record table"),
            ({"names": ["F{n}"]}, None), ({"names": ["VFO"]}, "must differ"), ({"names": ["{n}"]}, "not be numbers"),
            ({"count": 6}, "one range per number"), ({"count": 7000, "ranges_hz": []}, "past the end")):
        if reason is None:
            assert parse(**bad).sets[0].numbers == tuple(f"F{n}" for n in range(1, 8))
            continue
        with pytest.raises(DefinitionError, match=reason):
            parse(**bad)
    raw["settings"]["call_channel"]["sets"] = ["home"]
    with pytest.raises(DefinitionError, match="call_channel: sets"):
        parse()


def test_clear_leaves_locked_channels_and_keeps_the_stored_count():
    raw = json.loads(UV5R.path.read_text(encoding="utf-8"))
    raw["channels"]["tables"]["header"] = {"offset": 0x0900, "stride": 0}
    raw["channels"]["stored_count"] = {"table": "header", "at": 0, "size": 2}
    d = parse_definition(raw)
    image = blank(d)
    image[0x0900:0x0902] = b"\0\0"
    for number in range(4):
        d.apply(image, number, Channel(number, 145_500_000, power="Low"))
    assert image[0x0900] == 4
    with pytest.raises(ChannelError, match="without gaps"):
        d.clear(image, 1)
    d.clear(image, 3)
    assert image[0x0900] == 3 and not d.in_use(image, 3)
    raw["channels"]["locked"] = {"2": "its place is not certain"}
    d = parse_definition(raw)
    before = bytes(image)
    with pytest.raises(ChannelError, match="channel 2: its place is not certain"):
        d.clear(image, 2)
    assert image == before


# Banks ------------------------------------------------------------------------

BANK_5 = 5450 + 4 * 200


def ft70_with(*numbers):
    image = real_ft70()
    for number in numbers:
        FT70.apply(image, number, Channel(number, 145_500_000, power="Low"))
    return image


def bank_5(image):
    return FT70.list_entries(image, "banks")[5]


def write_bank_5(image, **fields):
    return FT70.write_lists(image, {"banks": {"5": fields}})


def test_ft70_bank_members_and_what_follows_them():
    image = ft70_with(10, 20, 30)
    before = bytes(image)
    assert write_bank_5(image, members=[30, 10]) == []
    assert image[BANK_5:BANK_5 + 6] == b"\x00\x1d\x00\x09\xff\xff"
    assert bank_5(image)["members"] == [10, 30]
    # The radio shows the first member, and with no current bank goes to this one, in both copies.
    assert u16(image, 1354 + 8) == 0 and u16(image, 1426 + 8) == 0xFFFF
    for state in (1620, 1748):
        assert (u16(image, state), u16(image, state + 2)) == (4, 0)
    assert all(image[at] == sum(image[start:at]) & 0xFF for start, at in ((0x64A, 0x6C9), (0x6CA, 0x749)))
    assert changed(before, image) <= {*range(BANK_5, BANK_5 + 4), 1362, 1363, 0x6C9, 0x749,
                                      *range(1620, 1624), *range(1748, 1752)}
    # The member it was on leaves: the pointers move on; the other one keeps its slot.
    assert write_bank_5(image, members=[10, 20]) == []
    assert image[BANK_5:BANK_5 + 6] == b"\x00\x13\x00\x09\xff\xff" and u16(image, 1362) == 0
    assert write_bank_5(image, members=[10]) == []
    assert u16(image, 1362) == 2 and (u16(image, 1620), u16(image, 1622)) == (4, 2)
    assert write_bank_5(image, members=[]) == []
    assert u16(image, 1362) == 0xFFFF and u16(image, 1620) == u16(image, 1622) == 0xFFFF
    assert image == before


def test_ft70_bank_members_after_free_slots_survive():
    image = ft70_with(1, 2, 3, 900)
    for slot, index in ((0, 0), (7, 1), (99, 899)):
        image[BANK_5 + 2 * slot:BANK_5 + 2 * slot + 2] = index.to_bytes(2, "big")
    assert bank_5(image)["members"] == [1, 2, 900]
    assert write_bank_5(image, members=[1, 2, 3, 900]) == []
    assert bank_5(image)["members"] == [1, 2, 3, 900]
    assert [u16(image, BANK_5 + 2 * slot) for slot in (0, 1, 7, 99)] == [0, 2, 1, 899]
    assert write_bank_5(image, members=[900]) == []
    held = bytearray(b"\xff" * 200)
    held[198:] = b"\x03\x83"
    assert image[BANK_5:BANK_5 + 200] == held and u16(image, 1362) == 198


def test_ft70_bank_name():
    image = ft70_with()
    before = bytes(image)
    assert write_bank_5(image, name="HF") == [] and bank_5(image) == {"name": "HF", "members": []}
    assert image[3838 + 4 * 18:3838 + 5 * 18] == b"\x00\x00HF" + b"\xff" * 14
    assert changed(before, image) <= set(range(3838 + 4 * 18, 3838 + 5 * 18))


def test_ft70_bank_keeps_what_is_not_a_memory():
    image = ft70_with(1, 2)
    image[BANK_5:BANK_5 + 2] = b"\x08\x05"                    # a member of one of the radio's own lists
    image[1426 + 8:1426 + 10] = b"\x00\x02"                 # VFO B is on the second slot
    image[BANK_5 + 2:BANK_5 + 4] = b"\x00\x00"
    assert bank_5(image)["members"] == [1]
    assert write_bank_5(image, members=[2]) == []
    assert image[BANK_5:BANK_5 + 6] == b"\x08\x05\x00\x01\xff\xff" and u16(image, 1426 + 8) == 2


def test_ft70_bank_refusals():
    image = ft70_with(*range(1, 102))
    before = bytes(image)
    for value, reason in (([1, 1], "once"), ("1", "is a list"), (["Home1"], "is a list of numbers"),
                          ([True], "is a list of numbers"), (list(range(1, 102)), "at most 100")):
        problems = write_bank_5(image, members=value)
        assert len(problems) == 1 and reason in problems[0], value
        assert image == before
    assert write_bank_5(image, members=list(range(1, 101))) == [] and FT70.dangling(image) == set()
    for number in (500, 901):
        work = bytearray(image)
        assert write_bank_5(work, members=[1, number]) == []
        assert FT70.dangling(work) == {f"Bank 5 names channel {number}, which is not in use"}


def test_ft70_priority_channel_can_be_a_scan_limit():
    image = ft70_with("L2")
    assert FT70.write_settings(image, {"priority_channel": "L2"}) == []
    assert u16(image, 0x5CC) == u16(image, 0x60C) == 1002
    assert FT70.setting_values(image)["priority_channel"] == {"value": "L2"}
    with pytest.raises(ChannelError, match="L2: it is the priority channel"):
        FT70.apply(image, "L2", None)
    assert "Skip901" not in FT70.references(FT70.settings["priority_channel"]).values()
    assert "not in use" in FT70.write_settings(image, {"priority_channel": "U9"})[0]


# Fields -----------------------------------------------------------------------

def test_ft70_mode_select():
    image = blank(FT70)
    record = FT70.tables["record"].offset
    ams = Channel(1, 145_500_000, mode="NFM", power="Low", extra={"mode_select": "AMS"})
    FT70.apply(image, 1, ams)
    assert image[record + 5] >> 4 & 3 == 1 and image[record + 30] >> 6 == 2
    ch = FT70.decode(image, 1)
    assert (ch.mode, ch.extra["mode_select"]) == ("NFM", "AMS")
    FT70.apply(image, 1, replace(ch, mode="DN"))               # AMS stays through a change of mode
    ch = FT70.decode(image, 1)
    assert (ch.mode, ch.extra["mode_select"]) == ("DN", "AMS")
    FT70.apply(image, 1, replace(ch, extra={**ch.extra, "mode_select": "VW"}))
    ch = FT70.decode(image, 1)
    assert ch.extra["mode_select"] == "VW" and image[record + 5] >> 4 & 3 == 3
    FT70.apply(image, 1, replace(ch, mode="FM"))               # VW was only kept, and FM has none
    assert FT70.decode(image, 1).extra["mode_select"] == "fixed"
    with pytest.raises(ChannelError, match="one of fixed, AMS in mode AM"):
        FT70.apply(image, 1, Channel(1, 145_500_000, mode="AM", power="Low", extra={"mode_select": "VW"}))


def test_ft70_scan_type_and_pr_frequency():
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, power="Low", extra={"scan_type": "preferential", "pr_frequency": 300}))
    ch = FT70.decode(image, 1)
    assert image[FT70.tables["flag"].offset] == 0x0B and not ch.skip and ch.extra["pr_frequency"] == 300
    FT70.apply(image, 1, replace(ch, skip=True))
    assert FT70.decode(image, 1).extra["scan_type"] == "skip"


def test_baofeng_vfo_tones():
    image = blank(UV5R)
    before = bytes(image)
    assert UV5R.setting_values(image)["vfo_a_tx_tone"] == {"value": ""}
    assert UV5R.write_settings(image, {"vfo_a_tx_tone": "88.5", "vfo_b_rx_tone": "D023R"}) == []
    assert image[3872:3874] == b"\x75\x03" and image[3902:3904] == b"\x6a\x00"
    assert changed(before, image) == {3872, 3873, 3902, 3903}
    assert UV82.setting_values(image)["vfo_b_rx_tone"] == {"value": "D023R"}
    assert len(UV5R.write_settings(image, {"vfo_a_tx_tone": "90", "vfo_a_rx_tone": 88.5})) == 2
    image[3872:3874] = b"\x00\x03"
    assert UV5R.setting_values(image)["vfo_a_tx_tone"] == {"value": None, "stored": "0003"}


# Through the server -----------------------------------------------------------

def station(tmp_path, radio, ports):
    rigs = [{"id": "ht", "memory": {"radio": radio, "port": "/dev/ht", "write": True}}]
    built = Station(load_config(write_config(tmp_path, rigs=rigs)), WsjtxListener("127.0.0.1", 0),
                    open_port=lambda path, baud, timeout: ports[path])
    built.programmer.sleep = lambda seconds: None
    return build_server(built)


def test_ft70_banks_and_special_channels_reach_the_radio(tmp_path):
    image = ft70_with(5, 6)
    assert FT70.write_lists(image, {"banks": {"1": {"members": [5]}}}) == []
    FT70.apply_checksums(image)
    ports = {"/dev/ht": FakeFt70(bytes(image), sending=True)}
    server = station(tmp_path, "yaesu-ft70d", ports)
    radios = ok(server, "memory_radios")["radios"]
    special = next(r for r in radios if r["id"] == "yaesu-ft70d")["special_channels"]
    assert [s["numbers"] for s in special] == ["Skip901 to Skip999", "L1 to U50", "Home1 to Home12"]
    backup = ok(server, "memory_backup", {"rig_id": "ht"})
    assert backup["special_channels"] == 12
    listed = ok(server, "memory_channels", {"image_id": backup["image"]})["channels"]
    assert listed[-1]["number"] == "Home12"
    assert all(isinstance(c["number"], int) for c in ok(server, "memory_channels", {
        "image_id": backup["image"], "first": 1, "last": 900})["channels"])

    refused = ok(server, "memory_plan", {"rig_id": "ht", "clear": [5]})
    assert refused["problems"] == ["Bank 1 names channel 5, which is not in use"]
    plan = ok(server, "memory_plan", {
        "rig_id": "ht", "clear": ["5"], "settings": {"priority_channel": "L1"},
        "lists": {"banks": {"1": {"name": "LOCAL", "members": [6, 7]}}},
        "changes": [{"number": 7, "freq_hz": 446_000_000}, {"number": "home10", "freq_hz": 433_500_000},
                    {"number": "l1", "freq_hz": 144_200_000}, {"number": "U1", "freq_hz": 146_000_000}]})
    assert plan["problems"] == []
    assert [(c["number"], c["change"]) for c in plan["changes"]] == [
        (5, "cleared"), (7, "added"), ("L1", "added"), ("U1", "added"), ("Home10", "changed")]
    warning = ("never written to a real FT-70D, only to a simulated one: special channels (freq_hz), settings "
               "(priority_channel), banks (members, name); check the radio after the write and keep its backup")
    assert plan["warnings"] == [warning]
    tried = ok(server, "memory_plan", {"rig_id": "ht", "changes": [{"number": 6, "name": "SIX"}]})
    assert tried["warnings"] == []
    receiver = ports["/dev/ht"] = FakeFt70(bytes(image), sending=False)
    error, result, asked = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert f"WARNING: {warning}\n" in asked[0] and "Home10: changed 433.5000 MHz" in asked[0] and "Bank 1: changed" in asked[0]
    assert "name: 'BANK 1' -> 'LOCAL'; members: [5] -> [6, 7]" in asked[0]
    held = receiver.received
    assert FT70.checksums_ok(held) and FT70.list_entries(held, "banks")[1] == {"name": "LOCAL", "members": [6, 7]}
    assert FT70.decode(held, "Home10").freq_hz == 433_500_000 and u16(held, 0x5CC) == 1000


def test_k5_vfo_gets_the_licence_check(tmp_path):
    image = blank(K5)
    K5.apply(image, "F6A", Channel("F6A", 433_500_000, power="Low"))
    radio = FakeK5(bytes(image))
    server = station(tmp_path, "quansheng-uv-k5", {"/dev/ht": radio})
    ok(server, "memory_backup", {"rig_id": "ht"})
    plan = ok(server, "memory_plan", {"rig_id": "ht", "changes": [{"number": "F6A", "freq_hz": 462_562_500}]})
    assert not plan["writable"] and "channel F6A: transmit not allowed" in plan["problems"][0]
    plan = ok(server, "memory_plan", {"rig_id": "ht", "changes": [{"number": "F6A", "freq_hz": 446_000_000}]})
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error and result["verified"], result
    assert K5.decode(radio.eeprom, "F6A").freq_hz == 446_000_000
