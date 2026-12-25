"""Lists in a radio definition, on made-up ones in unused blocks of a DM-1702 image."""
import copy
import json

import pytest

from rigwarden.memory.definition import BUILTIN_DIR, DefinitionError, parse_definition, roundtrip
from tests.test_memory_dm1702 import codeplug

RAW = json.loads((BUILTIN_DIR / "baofeng-dm1702.json").read_text(encoding="utf-8"))
ZONES, CONTACTS, BANKS = 0x2C000, 0x2D000, 0x2E000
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
    ("zones__used", {}, "used is a count, a bitmap or always"),
    ("zones__max", 5000, "past the end of the image"),
    ("zones__fields__channels__of", "rooms", "of names no list"),
    ("zones__fields__channels__max", 40, "past the table entry"),
    ("zones__fields__channels__width", 1, "members needs"),
    ("zones__fields__channels__free", 0, "one of end, count_at and free"),
    ("zones__order", [{"at": 0, "size": 1, "by": "channels", "free": 0}], "order goes by a needed field"),
    ("zones__current", [{"field": "channels", "entry": 0, "member": 1}], "current needs a field"),
    ("contacts__fields__zone__refers_to", "rooms", "refers_to names no list"),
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
