"""Lists in a radio definition, on made-up ones in unused blocks of a DM-1702 image."""
import copy
import json
from types import SimpleNamespace

import pytest

from rigwarden.config import MemoryLink
from rigwarden.licence import file_sha256, load_profile
from rigwarden.memory.definition import BUILTIN_DIR, DefinitionError, parse_definition, roundtrip
from rigwarden.memory.programmer import Programmer
from rigwarden.memory.store import ImageStore
from tests.conftest import US_PROFILE
from tests.test_memory_dm1702 import codeplug

RAW = json.loads((BUILTIN_DIR / "baofeng-dm1702.json").read_text(encoding="utf-8"))
ZONES, CONTACTS, BANKS, IDS = 0x2C000, 0x2D000, 0x2E000, 0x2F000
LISTS = {
    "zones": {
        "label": "Zone", "first": 1, "max": 20,
        "tables": {"record": {"offset": ZONES, "stride": 32, "runs": [{"from": 10, "offset": ZONES + 0x800}]}},
        "used": {"count": {"at": ZONES, "size": 1}},
        "fields": {
            "name": {"kind": "text", "label": "Name", "at": 1, "size": 8, "pad": 0, "charset": "ABCXYZ", "needed": True},
            "channels": {"kind": "members", "label": "Channels", "of": "channels", "at": 10, "size": 2, "max": 8,
                         "add": 1, "count_at": 9},
        }},
    "contacts": {
        "label": "Contact", "max": 16,
        "tables": {"record": {"offset": CONTACTS, "stride": 16}, "note": {"offset": CONTACTS + 0x200, "stride": 8}},
        "used": {"bitmap": {"at": CONTACTS + 0x400, "inverted": True}},
        "blank": {"record": {"fill": 255, "set": {"14": "0102"}}},
        "fields": {
            "id": {"kind": "number", "label": "ID", "at": 0, "size": 3, "min": 1, "max": 16777214},
            "text": {"kind": "text", "label": "Text", "table": "note", "at": 1, "size": 7, "pad": 0, "charset": "ABC ",
                     "length_at": 0},
            "group": {"kind": "members", "label": "Group", "of": "contacts", "at": 4, "size": 1, "stride": 2, "max": 4,
                      "end": 255},
            "zone": {"kind": "number", "label": "Zone", "at": 12, "min": 0, "max": 20, "special": {"none": 255},
                     "refers_to": "zones"},
        }},
    "banks": {
        "label": "Bank", "max": 4, "tables": {"record": {"offset": BANKS, "stride": 16}}, "used": {"always": True},
        "fields": {"members": {"kind": "members", "label": "Members", "of": "channels", "at": 0, "size": 2, "max": 8,
                               "endian": "big", "free": 0xFFFF, "keep_mask": 0x7800,
                               "shown": [{"at": BANKS + 0x100, "stride": 2},
                                         {"at": BANKS + 0x110, "stride": 2, "if_set": True}]}},
        "current": [{"field": "members", "entry": BANKS + 0x120, "member": BANKS + 0x122}],
    },
    "talk_groups": {
        "label": "Talk group", "max": 6, "tables": {"record": {"offset": BANKS + 0x200, "stride": 8}},
        "used": {"bitmap": {"at": BANKS + 0x300}},
        "order": [{"at": BANKS + 0x310, "size": 2, "by": "id", "add": 1, "free": 0xF000,
                   "tag": {"field": "type", "shift": 12}},
                  {"at": BANKS + 0x320, "size": 2, "by": "name", "add": 1, "free": 0xF000}],
        "counts": [{"at": BANKS + 0x308, "size": 2},
                   {"at": BANKS + 0x30A, "size": 1, "field": "type", "value": "group"}],
        "fields": {
            "name": {"kind": "text", "label": "Name", "at": 0, "size": 3, "pad": 0, "charset": "ABC", "needed": True},
            "id": {"kind": "number", "label": "ID", "at": 4, "size": 3, "min": 1, "max": 999, "needed": True},
            "type": {"kind": "choice", "label": "Type", "at": 7, "values": {"private": 3, "group": 4}, "needed": True},
        }},
    "groups": {
        "label": "Group", "max": 2, "tables": {"record": {"offset": BANKS + 0x400, "stride": 16}},
        "used": {"always": True},
        "fields": {"ids": {"kind": "members", "label": "IDs", "numbers": [1, 999], "at": 1, "size": 3, "max": 4,
                           "free": 0},
                   "fixed": {"kind": "members", "label": "Fixed", "of": "groups", "at": 14, "size": 1, "max": 1,
                             "end": 0, "add": 1, "read_only": "set by the maker"}}},
    "ids": {
        "label": "ID", "max": 8, "tables": {"record": {"offset": IDS, "stride": 16}},
        "used": {"flags": {"at": IDS + 0x100, "used": 0, "free": 255}},
        "order": [{"form": "kept", "at": IDS + 0x110, "size": 1, "free": 255},
                  {"form": "keys", "at": IDS + 0x120, "size": 4, "by": "id",
                   "flag": {"field": "type", "value": "group"}}],
        "fields": {
            "id": {"kind": "number", "label": "ID", "at": 0, "size": 4, "stored": "bcd", "endian": "big", "min": 1,
                   "max": 16777215, "needed": True},
            "type": {"kind": "choice", "label": "Type", "at": 4, "values": ["private", "group"], "needed": True},
            "channels": {"kind": "members", "label": "Channels", "of": "channels", "at": 6, "size": 1, "max": 4,
                         "end": 255},
            "selected": {"kind": "number", "label": "Selected, place in the channels", "at": 5, "min": 1, "max": 4,
                         "add": 1, "within": "channels"},
            "hidden": {"kind": "flag", "label": "Hidden", "at": IDS + 0x108},
            "code": {"kind": "digits", "label": "Code", "at": 11, "size": 3, "pad": 0, "digits": "0123456789ABCDEF",
                     "packed": True, "length_at": 10},
        }},
    "texts": {
        "label": "Text", "max": 5, "tables": {"record": {"offset": IDS + 0x200, "stride": 8}},
        "used": {"flags": {"at": IDS + 0x240, "used": 0, "free": 255}},
        "order": [{"form": "chain", "at": IDS + 0x250, "stride": 4, "next": 1, "number": 2}],
        "fields": {"text": {"kind": "text", "label": "Text", "at": 0, "size": 8, "pad": 0, "charset": "ABC",
                            "needed": True}}},
    "offsets": {
        "label": "Offset", "max": 4, "tables": {"record": {"offset": IDS + 0x280, "stride": 4}},
        "used": {"unless": {"table": "record", "hex": "00000000"}}, "transmits": {"freq": "offset", "mode": "FM"},
        "fields": {"offset": {"kind": "number", "label": "Offset", "at": 0, "size": 4, "min": 1, "max": 600000000,
                              "needed": True}}},
}


def definition(**changes):
    raw = copy.deepcopy(RAW)
    raw["lists"] = copy.deepcopy(LISTS)
    del raw["channels"]["extra"], raw["tried_on_radio"]         # these name the radio's own lists
    for path, value in changes.items():
        *way, last = path.split("__")
        place = raw["lists"]
        for key in way:
            place = place[key]
        place[last] = value
    return parse_definition(raw)


@pytest.fixture
def image():
    data = bytearray(RAW["image"]["size"])
    for number, block in enumerate(RAW["protocol"]["blocks"]):
        if block is not None:
            data[number * 0x1000:(number + 1) * 0x1000] = codeplug()[block]
    data[CONTACTS:CONTACTS + 0x100] = b"\xff" * 0x100
    data[CONTACTS + 0x400:CONTACTS + 0x402] = b"\xff\xff"
    data[BANKS:BANKS + 0x200] = b"\xff" * 0x200
    data[IDS + 0x100:IDS + 0x200] = b"\xff" * 0x100
    data[IDS + 0x108] = 0
    data[IDS + 0x240:IDS + 0x270] = b"\xff" * 0x30
    data[BANKS + 0x310:BANKS + 0x31C] = data[BANKS + 0x320:BANKS + 0x32C] = b"\0\xf0" * 6
    return data


def test_entries_behind_a_count(image):
    d = definition()
    assert d.write_lists(image, {"zones": {"2": {"name": "B"}, 1: {"name": "A", "channels": [3, 1]}}}) == []
    assert image[ZONES] == 2   # the count lies in the first entry and survives writing it
    assert image[ZONES + 9:ZONES + 16].hex() == "02030001000000"
    assert d.list_entries(image, "zones") == {1: {"name": "A", "channels": [3, 1]}, 2: {"name": "B", "channels": []}}
    assert d.dangling(image) == set()
    assert d.write_lists(image, {"zones": {"2": {"channels": [2]}}}) == []
    assert d.list_entries(image, "zones")[2] == {"name": "B", "channels": [2]}
    before = bytes(image)
    assert d.write_lists(image, {"zones": {"1": None}}) == [
        "Zone 1: the radio keeps them without gaps; only the last one, 2, can be removed"]
    assert d.write_lists(image, {"zones": {"4": {"name": "C"}}}) == [
        "Zone 4: the radio keeps them without gaps; only 3 can be added next"]
    assert image == before
    assert d.write_lists(image, {"zones": {"1": None, "2": None}}) == []
    assert image[ZONES:ZONES + 64] == bytes(64)


def test_a_split_table(image):
    d = definition()
    assert d.write_lists(image, {"zones": {str(n): {"name": "X"} for n in range(1, 13)}}) == []
    assert image[ZONES + 0x801:ZONES + 0x803] == b"X\0" and image[ZONES + 0x821] == ord("X")
    assert len(d.list_entries(image, "zones")) == 12


def test_entries_in_a_bitmap(image):
    d = definition()
    entry = {"id": 0x010203, "text": "AB C", "group": [9], "zone": "none"}
    assert d.write_lists(image, {"contacts": {"9": entry, "2": {"group": []}}}) == []
    assert image[CONTACTS + 0x400:CONTACTS + 0x402].hex() == "fdfe"
    assert image[CONTACTS + 128:CONTACTS + 144].hex() == "030201ff08ffffffffffffffffff0102"
    assert image[CONTACTS + 0x240:CONTACTS + 0x248] == b"\x04AB C\0\0\0"
    assert d.list_entries(image, "contacts")[9] == entry
    assert d.list_entries(image, "contacts")[2]["stored"] == {"id": "ffffff"}   # never set
    assert d.write_lists(image, {"contacts": {"9": None}}) == []
    assert image[CONTACTS + 0x401] == 0xFF and not d.lists["contacts"].is_used(image, 9)
    assert d.write_lists(image, {"contacts": {"9": None}}) == ["Contact 9 is not in use"]


def test_what_names_something_unused_is_found(image):
    d = definition()
    assert d.write_lists(image, {"zones": {"1": {"name": "A", "channels": [300]}},
                                 "contacts": {"1": {"id": 5, "zone": 2, "group": [7]}}}) == []
    assert d.dangling(image) == {"Zone 1 names channel 300, which is not in use",
                                 "Contact 1 names zone 2, which is not in use",
                                 "Contact 1 names contact 7, which is not in use"}


def test_members_with_a_slot_of_their_own(image):
    d = definition()
    image[BANKS + 16:BANKS + 22] = bytes.fromhex("0002ffff0805")   # channel 3, a gap, one of the radio's own lists
    image[BANKS + 24:BANKS + 26] = b"\0\0"                         # channel 1 after it
    image[BANKS + 0x112:BANKS + 0x114] = b"\0\0"
    assert d.list_entries(image, "banks")[2] == {"members": [1, 3]}
    before = bytes(image)
    assert d.write_lists(image, {"banks": {"2": {"members": [3, 1]}}}) == [] and image == before
    assert d.write_lists(image, {"banks": {"2": {"members": [5, 1]}}}) == []
    assert image[BANKS + 16:BANKS + 26].hex() == "0004ffff0805ffff0000"
    assert image[BANKS + 0x102:BANKS + 0x104] == image[BANKS + 0x112:BANKS + 0x114] == b"\0\0"
    assert image[BANKS + 0x120:BANKS + 0x124].hex() == "00010000"   # was none; now the first with a member
    assert d.write_lists(image, {"banks": {"2": {"members": [1]}, "3": {"members": [2]}}}) == []
    assert image[BANKS + 0x102:BANKS + 0x104] == image[BANKS + 0x112:BANKS + 0x114] == b"\0\4"
    assert image[BANKS + 0x114:BANKS + 0x116] == b"\xff\xff"        # this pointer was not set and stays so
    assert d.write_lists(image, {"banks": {"2": {"members": []}, "3": {"members": []}}}) == []
    assert image[BANKS + 0x102:BANKS + 0x106].hex() == "0004ffff"   # the radio's own list counts as a used slot
    assert d.write_lists(image, {"banks": {"2": {"members": list(range(1, 9))}}}) == [
        "Bank 2: members has no free slot for another member"]
    assert d.write_lists(image, {"banks": {"2": None}}) == ["Bank 2 is always there and cannot be removed"]


def test_tables_and_counts_that_follow_the_entries(image):
    d = definition()
    assert d.write_lists(image, {"talk_groups": {
        "1": {"name": "B", "id": 9, "type": "group"}, "4": {"name": "A", "id": 20, "type": "private"},
        "2": {"name": "C", "id": 1, "type": "group"}}}) == []
    assert image[BANKS + 0x310:BANKS + 0x31C].hex() == "02400140043000f000f000f0"
    assert image[BANKS + 0x320:BANKS + 0x32C].hex() == "04000100020000f000f000f0"
    assert image[BANKS + 0x308:BANKS + 0x30B].hex() == "030002"
    assert d.write_lists(image, {"talk_groups": {"1": None}}) == []
    assert image[BANKS + 0x310:BANKS + 0x316].hex() == "0240043000f0"
    assert image[BANKS + 0x308:BANKS + 0x30B].hex() == "020001"
    image[BANKS + 0x200 + 15] = 9
    assert "Talk group 2 holds a value" in d.write_lists(image, {"talk_groups": {"4": {"id": 21}}})[0]


def test_plain_numbers_as_members(image):
    d = definition()
    image[BANKS + 0x401:BANKS + 0x40D] = bytes.fromhex("000000090000000000070000")
    assert d.list_entries(image, "groups")[1] == {"ids": [7, 9], "fixed": []}
    assert d.write_lists(image, {"groups": {"1": {"fixed": [2]}}}) == [
        "Group 1: fixed is read only: set by the maker"]
    assert d.write_lists(image, {"groups": {"1": {"ids": [9, 300]}}}) == []
    assert image[BANKS + 0x401:BANKS + 0x40D].hex() == "2c0100090000000000000000"
    assert d.write_lists(image, {"groups": {"1": {"ids": [1000]}}}) == [
        "Group 1: ids takes each number once, 1 to 999"]
    assert d.describe_lists()["groups"]["fields"]["ids"]["takes"] == {"numbers": [1, 999], "at_most": 4}


def test_a_byte_per_entry_and_the_tables_a_radio_finds_entries_by(image):
    d = definition()
    image[IDS + 0x110:IDS + 0x112] = b"\5\2"                 # the radio's own order: entry 6, then 3
    assert d.write_lists(image, {"ids": {str(n): {"id": number, "type": kind} for n, number, kind in (
        (1, 20, "group"), (3, 1234567, "private"), (6, 20, "private"))}}) == []
    assert image[IDS + 0x100:IDS + 0x108].hex() == "00ff00ffff00ffff"
    assert image[IDS + 0x110:IDS + 0x115].hex() == "050200ffff"
    keys = [(0x20 << 1, 5), (0x20 << 1 | 1, 0), (0x1234567 << 1, 2)]   # the digits as BCD, group calls odd
    assert image[IDS + 0x120:IDS + 0x13C] == b"".join(
        n.to_bytes(4, "little") for key in keys for n in key) + b"\xff" * 4
    assert d.write_lists(image, {"ids": {"6": None}}) == []
    assert image[IDS + 0x110:IDS + 0x113].hex() == "0200ff"
    assert image[IDS + 0x120:IDS + 0x124] == (0x41).to_bytes(4, "little")


def test_a_place_in_the_members_a_flag_and_a_packed_code(image):
    d = definition()
    entry = {"id": 7, "type": "group", "channels": [1, 2], "selected": 2, "hidden": True, "code": "1A0"}
    assert d.write_lists(image, {"ids": {"2": entry}}) == []
    assert image[IDS + 0x108] == 2 and image[IDS + 16 + 10:IDS + 16 + 14].hex() == "031a0000"
    assert d.list_entries(image, "ids") == {2: entry}
    assert d.write_lists(image, {"ids": {"2": {"selected": 3}}}) == ["ID 2: selected is 3, but channels holds 2"]
    d.write_lists(image, {"ids": {"2": {"selected": 2}}})
    assert d.write_lists(image, {"ids": {"2": {"channels": [1]}}}) == ["ID 2: selected is 2, but channels holds 1"]
    assert d.write_lists(image, {"ids": {"2": {"channels": [1], "selected": 1, "code": "123456"}}}) == []
    assert image[IDS + 16 + 10:IDS + 16 + 14].hex() == "06123456"
    assert "longer than 6" in d.write_lists(image, {"ids": {"2": {"code": "1234567"}}})[0]
    assert "true or false" in d.write_lists(image, {"ids": {"2": {"hidden": "yes"}}})[0]
    image[IDS + 16 + 10] = 7
    assert d.list_entries(image, "ids")[2]["stored"] == {"code": "123456"}
    assert d.write_lists(image, {"ids": {"2": None}}) == [] and image[IDS + 0x108] == 0


def test_chained_entries_have_no_gaps(image):
    d = definition()
    assert d.write_lists(image, {"texts": {"1": {"text": "A"}, "2": {"text": "B"}}}) == []
    assert image[IDS + 0x250:IDS + 0x25C].hex() == "0001000000ff0100ffffffff"
    assert "without gaps from 1 up" in d.write_lists(bytearray(image), {"texts": {"1": None}})[0]
    assert "without gaps from 1 up" in d.write_lists(bytearray(image), {"texts": {"4": {"text": "C"}}})[0]
    assert d.write_lists(image, {"texts": {"2": None}}) == []
    assert image[IDS + 0x250:IDS + 0x254].hex() == "00ff0000"


def test_entries_told_by_what_a_free_one_holds(image):
    d = definition()
    assert d.list_entries(image, "offsets") == {}
    assert d.write_lists(image, {"offsets": {"3": {"offset": 600000}}}) == []
    assert d.list_entries(image, "offsets") == {3: {"offset": 600000}}
    assert d.write_lists(image, {"offsets": {"3": None}}) == [] and d.list_entries(image, "offsets") == {}


def test_a_list_entry_that_transmits_gets_the_licence_check(image, tmp_path):
    d = definition()
    store = ImageStore(tmp_path)
    store.record("backup", "ht", store.save(bytes(image), {"radio": d.id, "rig": "ht", "source": "radio"})["id"])
    link = MemoryLink(d.id, "", False)
    programmer = Programmer([SimpleNamespace(id="ht", memory=link)], {d.id: d}, store,
                            load_profile(US_PROFILE, file_sha256(US_PROFILE)), 5.0)

    def problems(hz):
        return programmer.plan("ht", [], [], "", {}, {"offsets": {"1": {"offset": hz}}})["problems"]

    assert problems(146_520_000) == []
    assert len(found := problems(155_000_000)) == 1 and found[0].startswith("Offset 1: transmit not allowed")


def test_a_reference_that_only_some_modes_use(image):
    raw = copy.deepcopy(RAW)
    raw["lists"] = copy.deepcopy(LISTS)
    zone = {"label": "Zone", "kind": "number", "at": 0, "min": 0, "max": 255, "refers_to": "zones"}
    raw["channels"]["extra"] = {"zone": zone}
    del raw["tried_on_radio"]                                   # it names fields of the radio's own lists
    named = {where for where in parse_definition(raw).dangling(image) if where.startswith("channel")}
    zone["refers_in"] = ["DMR"]
    limited = parse_definition(raw).dangling(image)
    modes = {f"channel {ch.number} ": ch.mode for ch in parse_definition(raw).channels(image)[0]}
    assert limited == {where for where in named if any(where.startswith(c) and m == "DMR" for c, m in modes.items())}
    assert set() < limited < named


@pytest.mark.parametrize("change, reason", [
    ({"zones": {"1": {"channels": [1]}}}, "new and needs name"),
    ({"zones": {"1": {"name": "A", "colour": 1}}}, "has no field colour; its fields are name, channels"),
    ({"zones": {"1": {"name": "q"}}}, "cannot hold 'q'"),
    ({"zones": {"1": {"name": "A", "channels": [1, 1]}}}, "each number once"),
    ({"zones": {"1": {"name": "A", "channels": list(range(1, 10))}}}, "at most 8"),
    ({"zones": {"1": {"name": "A", "channels": "all"}}}, "is a list of numbers"),
    ({"zones": {"21": {"name": "A"}}}, "outside 1-20"),
    ({"zones": {"1": "A"}}, "needs an object"),
    ({"zones": {"one": {"name": "A"}}}, "named by their number"),
    ({"zones": []}, "needs an object"),
    ({"rooms": {}}, "has no list rooms; it has zones, contacts, banks"),
])
def test_refusals(image, change, reason):
    problems = definition().write_lists(image, change)
    assert len(problems) == 1 and reason in problems[0]


@pytest.mark.parametrize("path, value, reason", [
    ("zones__used", {}, "used is a count, a bitmap, flags, unless or always"),
    ("zones__max", 5000, "past the end of the image"),
    ("zones__fields__channels__of", "rooms", "of names no list"),
    ("zones__fields__channels__max", 40, "past the table entry"),
    ("zones__fields__channels__width", 1, "members needs"),
    ("zones__fields__channels__free", 0, "one of end, count_at and free"),
    ("zones__order", [{"at": 0, "size": 1, "by": "channels", "free": 0}], "order goes by a needed field"),
    ("zones__current", [{"field": "channels", "entry": 0, "member": 1}], "current needs a field"),
    ("ids__order", [{"form": "keys", "at": 0, "size": 4, "by": "id"}], "order needs"),
    ("ids__fields__selected__within", "code", "within names no members field"),
    ("ids__fields__hidden__at", 1 << 30, "a flag has a label and at"),
    ("offsets__transmits", {"freq": "hz", "mode": "FM"}, "transmits needs"),
    ("offsets__blank", {"record": {"fill": 255}}, "unless needs a table whose blank fill"),
    ("contacts__fields__zone__refers_to", "rooms", "refers_to names no list"),
    ("zones__fields__number", {"label": "No.", "kind": "number", "at": 0, "min": 0, "max": 9}, "cannot name a field"),
])
def test_bad_declarations(path, value, reason):
    with pytest.raises(DefinitionError, match=reason):
        definition(**{path: value})


def test_roundtrip_and_undocumented_bytes_cover_lists(image):
    d = definition()
    d.write_lists(image, {"zones": {"1": {"name": "A", "channels": [1, 2]}}, "contacts": {"1": {"id": 5}}})
    result = roundtrip(d, bytes(image))
    assert not [p for p in result["problems"] if "Zone" in p or "Contact" in p]
    assert not [o for o in result["changed_offsets"] if o >= ZONES]
    image[CONTACTS:CONTACTS + 3] = bytes(3)
    assert "Contact 1 id: stored value 000000" in roundtrip(d, bytes(image))["unreadable_settings"]
    open_ranges = d.undocumented(bytes(image))
    image[CONTACTS + 6] = 7                                 # the members end before this one
    assert d.list_entries(image, "contacts")[1]["stored"]["group"] == "ff07ffff"
    assert not any(start <= at < stop for start, stop in open_ranges for at in (ZONES + 1, CONTACTS, CONTACTS + 0x401))
