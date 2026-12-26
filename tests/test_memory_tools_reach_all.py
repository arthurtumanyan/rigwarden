"""Whatever a definition describes can be read and changed through the MCP tools."""

import pytest

from rigwarden.config import load_config
from rigwarden.memory.channel import Channel
from rigwarden.memory.lists import FlagField, MembersField
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.test_memory_definitions import DEFS, blank
from tests.test_memory_dm1702 import DM1702, codeplug
from tests.test_memory_server import ok, write_config
from tests.test_memory_settings import sample_values

RADIOS = pytest.mark.parametrize("definition", list(DEFS.values()), ids=lambda d: d.id)
CHANNEL_FIELDS = {"freq_hz": 145_525_000, "name": "RW", "duplex": "+", "mode": "NFM", "tx_tone": "100.0",
                  "power": None, "skip": True}


def radio_image(definition):
    """An image with two used channels, and the numbers of these."""
    if definition is DM1702:
        blocks = codeplug()
        return b"".join(bytes(0x1000) if b is None else blocks[b] for b in definition.protocol["blocks"]), (1, 4)
    image = blank(definition)
    numbers = tuple(definition.numbers[:2])
    for number in numbers:
        definition.apply(image, number, Channel(number, 145_500_000, power=definition.default_power()))
    definition.apply_checksums(image)
    return bytes(image), numbers


@pytest.fixture
def tools(tmp_path, definition):
    """The server's tools for a rig whose latest backup is that image, and the used channels."""
    rigs = [{"id": "ht", "memory": {"radio": definition.id, "port": "/dev/ht", "write": True}}]
    station = Station(load_config(write_config(tmp_path, rigs=rigs)), WsjtxListener("127.0.0.1", 0))
    image, numbers = radio_image(definition)
    store = station.programmer.store
    image_id = store.save(image, {"radio": definition.id, "rig": "ht", "source": "radio"})["id"]
    store.record("backup", "ht", image_id)
    server = build_server(station)
    return (lambda tool, /, **args: ok(server, tool, args)), image_id, numbers


def another(item, held, numbers):
    """A value the field takes that differs from what it holds."""
    if isinstance(item, MembersField):
        values = [[numbers[0]], []]
    elif isinstance(item, FlagField):
        values = [True, False]
    elif item.kind == "channel":
        values = numbers
    elif item.kind == "mode_variant":
        values = item.allowed()["values"]
    else:
        values = sample_values(item, None)
    return next(value for value in values if value != held)


@RADIOS
def test_every_setting_is_listed_and_every_editable_one_can_be_planned(tools, definition):
    call, image_id, numbers = tools
    listed = call("memory_settings", image_id=image_id)
    held = {item["name"]: item for item in listed["settings"]}
    known = definition.settings_of(radio_image(definition)[0])
    assert set(held) == set(known)
    assert all("takes" in item or item["read_only"] for item in held.values())
    assert len(listed["not_editable"]) == len(definition.areas)
    wanted = {name: another(item, held[name]["value"], numbers)
              for name, item in known.items() if not item.read_only}
    planned = {item["name"]: item["after"] for item in call("memory_plan", rig_id="ht", settings=wanted)["settings"]}
    assert {name: planned.get(name) for name in wanted} == wanted


@RADIOS
def test_every_channel_field_can_be_planned(tools, definition):
    call, image_id, numbers = tools
    number = numbers[1]
    radio = next(r for r in call("memory_radios")["radios"] if r["id"] == definition.id)
    assert set(radio["channel_extra"]) == set(definition.extras)
    held = next(c for c in call("memory_channels", image_id=image_id)["channels"] if c["number"] == number)
    for name, value in CHANNEL_FIELDS.items():
        if name == "power":
            value = next(level["name"] for level in radio["power_levels"] if level["name"] != held["power"])
        elif name == "mode":
            value = next(mode for mode in ("NFM", "FM") if mode != held["mode"])
        change = {"number": number, name: value, **({"offset_hz": 600_000} if name == "duplex" else {})}
        if name == "tx_tone":
            change["rx_tone"] = value
        plan = call("memory_plan", rig_id="ht", changes=[change])
        if name == "skip" and name not in definition.spec:
            assert any("skip is left out" in text for text in plan["warnings"])
        else:
            assert name in [f for c in plan["changes"] for f in c["fields"]], (name, value, plan["problems"])
    for name, item in definition.extras.items():
        if not item.read_only:
            change = {"number": number, "extra": {name: another(item, held["extra"].get(name), numbers)}}
            plan = call("memory_plan", rig_id="ht", changes=[change])
            assert name in plan["changes"][0]["fields"], (name, plan["problems"])


@RADIOS
def test_every_special_channel_and_list_can_be_planned(tools, definition):
    call, image_id, numbers = tools
    radio = next(r for r in call("memory_radios")["radios"] if r["id"] == definition.id)
    assert [s["count"] for s in radio["special_channels"]] == [part.count for part in definition.sets]
    for part in definition.sets:
        for index in (0, part.count - 1):
            ranges = part.special.ranges_hz
            freq = (ranges[index][0] + 1_000_000) if ranges else 145_525_000
            change = {"number": part.numbers[index], "freq_hz": freq}
            plan = call("memory_plan", rig_id="ht", changes=[change])
            assert [c["number"] for c in plan["changes"]] == [part.numbers[index]], plan["problems"]
    assert set(call("memory_lists", image_id=image_id)["lists"]) == set(definition.lists)
    for name, item in definition.lists.items():
        entries = {e["number"]: e for e in call("memory_lists", image_id=image_id, name=name)["entries"]}
        number, held = next(iter(entries.items()), (item.first, {}))
        editable = {key: f for key, f in item.fields.items() if not f.read_only}
        wanted = {key: another(f, held.get(key), numbers) for key, f in editable.items()}
        plan = call("memory_plan", rig_id="ht", lists={name: {str(number): wanted}})
        assert plan["lists"], (name, wanted, plan["problems"])
        shown = {key: after for key, (_, after) in plan["lists"][0]["fields"].items()}
        assert {key: shown.get(key) for key in wanted} == wanted, plan["problems"]
