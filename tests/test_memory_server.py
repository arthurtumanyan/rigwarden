import asyncio
import json
import re

import mcp.types as types
import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError

from rigwarden.audit import verify
from rigwarden.config import ConfigError, load_config
from rigwarden.licence import file_sha256
from rigwarden.memory.channel import Channel
from rigwarden.memory.definition import DefinitionError
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.conftest import US_PROFILE
from tests.radio_fakes import FakeFt70, FakeK5, FakeUv5r
from tests.test_memory_definitions import FT70, K5, blank
from tests.test_memory_dm1702 import codeplug, radio
from tests.test_memory_protocols import IDENT, MAGIC_291, MAGIC_UV82, uv5r_memory


def write_config(tmp_path, **changes):
    profile = tmp_path / "profile.json"
    profile.write_bytes(US_PROFILE.read_bytes())
    config = {
        "callsign": "W1AW", "grid": "FN31pr",
        "licence": {"profile": "profile.json", "sha256": file_sha256(profile)},
        "station_max_power_w": 100,
        "rigs": [
            {"id": "k5", "known_radio": "quansheng-uv-k5",
             "memory": {"radio": "quansheng-uv-k5", "port": "/dev/k5", "write": True}},
            {"id": "ft70", "known_radio": "yaesu-ft70d",
             "memory": {"radio": "yaesu-ft70d", "port": "/dev/ft70"}},
        ],
        "wsjtx": {"host": "127.0.0.1", "port": 0},
        "data_dir": str(tmp_path),
        **changes,
    }
    path = tmp_path / "station.json"
    path.write_text(json.dumps(config))
    return path


@pytest.fixture
def setup(tmp_path):
    k5_image = blank(K5)
    K5.apply(k5_image, 1, Channel(1, 146_520_000, "CALL", power="High"))
    ft70_image = blank(FT70)
    FT70.apply(ft70_image, 1, Channel(1, 145_500_000, "RPT", "-", 600_000, power="High"))
    FT70.apply_checksums(ft70_image)
    ports = {"/dev/k5": FakeK5(k5_image), "/dev/ft70": FakeFt70(bytes(ft70_image), sending=True)}
    station = Station(load_config(write_config(tmp_path)), WsjtxListener("127.0.0.1", 0),
                      open_port=lambda path, baud, timeout: ports[path])
    return build_server(station), station, ports


def run(server, name, args=None, answer=None):
    """Call a tool through an MCP client; answer is what the operator does with a confirmation."""
    asked = []

    async def elicit(context, params):
        asked.append(params.message)
        return answer(params.message)

    async def go():
        callbacks = {} if answer is None else {"elicitation_callback": elicit}
        async with Client(server, **callbacks) as client:
            return await client.call_tool(name, args or {})

    result = asyncio.run(go())
    text = result.content[0].text if result.content else ""
    return result.is_error, (text if result.is_error else json.loads(text)), asked


def leaves(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in leaves(inner)]
    return [exc]


def type_code(message):
    code = re.search(r"Type (\w+) to write", message).group(1)
    return types.ElicitResult(action="accept", content={"code": code})


def ok(server, name, args=None):
    error, value, _ = run(server, name, args)
    assert not error, value
    return value


def test_memory_tools_listed(setup):
    server, _, _ = setup
    radios = ok(server, "memory_radios")
    assert {r["id"] for r in radios["radios"]} >= {"quansheng-uv-k5", "baofeng-uv-5r", "yaesu-ft70d"}
    assert radios["rigs"]["k5"]["write_enabled"] is True and radios["rigs"]["ft70"]["write_enabled"] is False


def test_backup_plan_confirm_write(setup):
    server, station, ports = setup
    backup = ok(server, "memory_backup", {"rig_id": "k5"})
    assert backup["used_channels"] == 1 and backup["info"]["firmware"] == "k5_2.01.26"
    listed = ok(server, "memory_channels", {"image_id": backup["image"]})
    assert listed["channels"][0]["name"] == "CALL"
    plan = ok(server, "memory_plan", {"rig_id": "k5", "changes": [
        {"number": 1, "name": "CALL2M"},
        {"number": 2, "freq_hz": 145_600_000, "duplex": "-", "offset_hz": 600_000, "tx_tone": "88.5",
         "name": "RPT"},
        {"number": 3, "freq_hz": 162_550_000, "duplex": "off", "name": "WX"},
    ]})
    assert plan["writable"] and not plan["problems"]
    assert [c["change"] for c in plan["changes"]] == ["changed", "added", "added"]
    assert plan["changes"][0]["fields"] == ["name"]
    assert plan["changes"][2]["transmit"] == "receive only"
    assert "code" not in plan

    error, reason, asked = run(server, "memory_write", {"plan_id": plan["id"]},
                               lambda m: types.ElicitResult(action="accept", content={"code": "XXXX"}))
    assert error and "did not confirm" in reason and "CALL2M" in asked[0]
    assert ports["/dev/k5"].writes == []
    error, reason, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error and "no plan" in reason          # a plan is used up by an attempt

    plan = ok(server, "memory_plan", {"rig_id": "k5", "changes": [{"number": 1, "name": "CALL2M"}]})
    error, result, asked = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert "pull the plug" in plan["after_write"] and f"\n{plan['after_write']}\n" in asked[0]
    assert result["after_write"] == plan["after_write"]
    assert result["verified"] is True and result["blocks_written"] == 1
    assert ports["/dev/k5"].eeprom[0xF50:0xF56] == b"CALL2M"
    entries = [json.loads(line) for line in station.config.audit_path.read_text().splitlines()]
    assert any(e["event"] == "memory_write" and e["data"].get("ok") for e in entries)
    assert verify(station.config.audit_path)[0]


def test_write_refused_without_a_client_that_can_ask(setup):
    server, _, ports = setup
    ok(server, "memory_backup", {"rig_id": "k5"})
    plan = ok(server, "memory_plan", {"rig_id": "k5", "clear": [1]})
    with pytest.raises(BaseException) as info:
        run(server, "memory_write", {"plan_id": plan["id"]}, None)
    assert any(isinstance(e, MCPError) and "elicitation capability" in str(e) for e in leaves(info.value))
    assert ports["/dev/k5"].writes == []


def test_licence_and_radio_problems_block_the_write(setup):
    server, _, _ = setup
    ok(server, "memory_backup", {"rig_id": "k5"})
    plan = ok(server, "memory_plan", {"rig_id": "k5", "changes": [
        {"number": 5, "freq_hz": 462_562_500, "name": "GMRS1"},
        {"number": 6, "freq_hz": 121_500_000, "mode": "AM", "name": "AIR"},
        {"number": 7, "freq_hz": 145_500_000, "power": "Max"},
    ]})
    assert not plan["writable"]
    text = " ".join(plan["problems"])
    assert "channel 5: transmit not allowed" in text and "channel 6: transmit not allowed" in text
    assert "power must be one of" in text
    error, reason, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error and "has problems" in reason


@pytest.fixture
def dm1702(tmp_path):
    port, _ = radio(codeplug(22))
    config = write_config(tmp_path, rigs=[{"id": "dm", "name": "DM-1702", "memory": {
        "radio": "baofeng-dm1702", "port": "usb:0483:5780", "write": True}}])
    station = Station(load_config(config), WsjtxListener("127.0.0.1", 0), open_port=lambda path, baud, timeout: port)
    return build_server(station)


def test_a_backup_is_put_back(dm1702):
    first = ok(dm1702, "memory_backup", {"rig_id": "dm"})["image"]
    plan = ok(dm1702, "memory_plan", {
        "rig_id": "dm", "changes": [{"number": 1, "name": "NOAA"},
                                    {"number": 23, "freq_hz": 162_550_000, "duplex": "off", "name": "WX2"}],
        "settings": {"squelch_fm": 3}, "lists": {"zones": {"2": {"channels_a": [1, 23]}}}})
    assert plan["writable"], plan["problems"]
    error, result, _ = run(dm1702, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    ok(dm1702, "memory_verify", {"rig_id": "dm", "image_id": plan["image"]})

    back = ok(dm1702, "memory_plan", {"rig_id": "dm", "restore": first})
    assert back["writable"] and back["image"] == first
    error, result, asked = run(dm1702, "memory_write", {"plan_id": back["id"]}, type_code)
    assert not error and f"Write backup {first} ({back['bytes_changed']} bytes differ)" in asked[0]
    assert ok(dm1702, "memory_backup", {"rig_id": "dm"})["image"] == first


def test_write_disabled_and_stale_plans(setup):
    server, station, ports = setup
    ports["/dev/ft70"] = FakeFt70(ports["/dev/ft70"].image, sending=True)
    ok(server, "memory_backup", {"rig_id": "ft70"})
    plan = ok(server, "memory_plan", {"rig_id": "ft70", "changes": [{"number": 1, "name": "HOME"}]})
    assert plan["writable"]
    error, reason, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error and "memory.write" in reason

    first = ok(server, "memory_backup", {"rig_id": "k5"})
    plan = ok(server, "memory_plan", {"rig_id": "k5", "changes": [{"number": 1, "name": "A"}]})
    assert ok(server, "memory_backup", {"rig_id": "k5"})["image"] == first["image"]
    assert plan["id"] in station.programmer.plans          # same memory: the plan still holds
    ports["/dev/k5"].eeprom[0xF50] = ord("X")                  # the radio was programmed by hand
    ok(server, "memory_backup", {"rig_id": "k5"})
    error, reason, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error and "newer backup" in reason


def test_plan_needs_a_backup_and_export_formats(setup, tmp_path):
    server, _, _ = setup
    error, reason, _ = run(server, "memory_plan", {"rig_id": "k5", "changes": []})
    assert error and "take a backup" in reason
    backup = ok(server, "memory_backup", {"rig_id": "k5"})
    csv_out = ok(server, "memory_export", {"image_id": backup["image"], "format": "csv"})
    assert "146.520000" in csv_out["csv"]
    img = ok(server, "memory_export", {"image_id": backup["image"]})
    data = open(img["path"], "rb").read()
    assert data.startswith(bytes(K5_IMAGE_START)) and b"chirp\xeeimg" in data
    plan = ok(server, "memory_plan", {"rig_id": "k5", "chirp_csv": csv_out["csv"].replace("CALL", "CQ")})
    assert plan["changes"][0]["fields"] == ["name"]
    diff = ok(server, "memory_diff", {"image_a": backup["image"], "image_b": plan["image"]})
    assert diff["changes"][0]["after"]["name"] == "CQ"
    error, reason, _ = run(server, "memory_channels", {"image_id": "../../etc"})
    assert error and "hex digits" in reason


K5_IMAGE_START = (146_520_000 // 10).to_bytes(4, "little")


def test_config_checks(tmp_path):
    with pytest.raises(ConfigError, match="memory.port"):
        load_config(write_config(tmp_path, rigs=[{"id": "x", "memory": {"radio": "yaesu-ft70d"}}]))
    with pytest.raises(ConfigError, match="radio_dir"):
        load_config(write_config(tmp_path, radio_dir="missing"))
    config = load_config(write_config(tmp_path, rigs=[{"id": "x", "memory": {"radio": "nope", "port": "/dev/x"}}]))
    with pytest.raises(DefinitionError, match="no radio definition"):
        Station(config, WsjtxListener("127.0.0.1", 0))


def test_ft70_write_then_verify(tmp_path):
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, "RPT", "-", 600_000, power="High"))
    FT70.apply_checksums(image)
    ports = {"/dev/ft70": FakeFt70(bytes(image), sending=True)}
    rigs = [{"id": "ft70", "known_radio": "yaesu-ft70d",
             "memory": {"radio": "yaesu-ft70d", "port": "/dev/ft70", "write": True}}]
    station = Station(load_config(write_config(tmp_path, rigs=rigs)), WsjtxListener("127.0.0.1", 0),
                      open_port=lambda path, baud, timeout: ports[path])
    server = build_server(station)
    ok(server, "memory_backup", {"rig_id": "ft70"})
    plan = ok(server, "memory_plan", {"rig_id": "ft70", "changes": [
        {"number": 900, "freq_hz": 162_550_000, "name": "TEST"}]})
    assert plan["writable"], plan["problems"]
    assert [c["number"] for c in plan["changes"]] == [900]
    receiver = FakeFt70(bytes(image), sending=False)
    ports["/dev/ft70"] = receiver
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert result["verified"] is False and "memory_verify" in result["next"]

    ports["/dev/ft70"] = FakeFt70(bytes(receiver.received), sending=True)
    checked = ok(server, "memory_verify", {"rig_id": "ft70", "image_id": result["image"]})
    assert checked["matches"] is True and checked["differing_bytes"] == 0 and checked["changes"] == []
    listed = ok(server, "memory_channels", {"image_id": checked["backup"]})
    assert listed["source"] == "radio"           # read from the radio, though first stored as the plan

    held = bytearray(receiver.received)
    FT70.apply(held, 900, None)                # the channel did not arrive
    FT70.apply_checksums(held)
    ports["/dev/ft70"] = FakeFt70(bytes(held), sending=True)
    checked = ok(server, "memory_verify", {"rig_id": "ft70", "image_id": result["image"]})
    assert checked["matches"] is False and [c["number"] for c in checked["changes"]] == [900]

    error, reason, _ = run(server, "memory_verify", {"rig_id": "k5", "image_id": result["image"]})
    assert error and "no programming cable" in reason


@pytest.mark.parametrize("model, magic, vouched, version, written", [
    ("uv-82", MAGIC_UV82, None, b"???????", False),
    ("uv-82", MAGIC_UV82, "???????", b"???????", True),
    ("uv-82", MAGIC_UV82, "???????", b"N82-3", False),     # an HP that does report its version
    ("uv-82", MAGIC_UV82, "N82-3X", b"N82-3", False),      # the whole version must match
    ("uv-10r", MAGIC_291, None, b"HN5RV011", False),       # found with two and with three power levels
    ("uv-10r", MAGIC_291, "HN5RV011", b"HN5RV011", True),
])
def test_a_version_shared_by_two_models_needs_the_operators_word(tmp_path, model, magic, vouched, version, written):
    memory = {"radio": f"baofeng-{model}", "port": "/dev/ht", "write": True}
    if vouched is not None:
        memory["firmware"] = vouched
    radio = FakeUv5r(bytes(uv5r_memory(version)), magic, IDENT)
    station = Station(load_config(write_config(tmp_path, rigs=[{"id": "ht", "memory": memory}])),
                      WsjtxListener("127.0.0.1", 0), open_port=lambda path, baud, timeout: radio)
    station.programmer.sleep = lambda seconds: None
    server = build_server(station)
    backup = ok(server, "memory_backup", {"rig_id": "ht"})
    assert backup["info"]["firmware_supported"] is written
    plan = ok(server, "memory_plan", {"rig_id": "ht", "changes": [
        {"number": 1, "freq_hz": 146_520_000, "name": "Call"}]})
    radio.power_cycle()
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error is not written, result
    assert bool(radio.writes) is written
    if not written:
        assert "not one this definition knows" in result and "RADIOS.md" in result


def test_memory_firmware_config_checks(tmp_path):
    def config(radio, firmware):
        return load_config(write_config(tmp_path, rigs=[
            {"id": "x", "memory": {"radio": radio, "port": "/dev/x", "firmware": firmware}}]))

    for bad in (7, "N822413 "):
        with pytest.raises(ConfigError, match="memory.firmware"):
            config("baofeng-uv-82", bad)
    with pytest.raises(DefinitionError, match="no firmware_markers"):
        Station(config("quansheng-uv-k5", "k5_2.01.26"), WsjtxListener("127.0.0.1", 0))


def test_store_keeps_every_origin(tmp_path):
    from rigwarden.memory.store import ImageStore
    store = ImageStore(tmp_path)
    plan = store.save(b"abc", {"radio": "r", "rig": "x", "source": "plan", "parent": "000000000000"})
    assert plan["source"] == "plan" and plan["sources"] == ["plan"]
    again = store.save(b"abc", {"radio": "r", "rig": "x", "source": "plan"})
    assert again["sources"] == ["plan"]
    radio = store.save(b"abc", {"radio": "r", "rig": "x", "source": "radio", "info": {"fw": "1"}})
    assert radio["source"] == "radio" and radio["sources"] == ["plan", "radio"]
    assert radio["info"] == {"fw": "1"} and "read_from_radio" in radio and radio["id"] == plan["id"]
    assert store.load(plan["id"])[1]["source"] == "radio"
    assert store.save(b"abc", {"radio": "r", "source": "plan"})["source"] == "radio"


@pytest.mark.parametrize("refuse", [(), (0x7F0,)])
def test_uv82_is_left_alone_between_transfers(tmp_path, refuse):
    memory = {"radio": "baofeng-uv-82", "port": "/dev/uv82", "write": True, "firmware": "???????"}
    radio = FakeUv5r(bytes(uv5r_memory(b"???????")), MAGIC_UV82, IDENT, refuse)
    pauses = []

    def sleep(seconds):
        if seconds > 1:   # only a rested radio waits for the identification again
            pauses.append(seconds)
            radio.power_cycle()

    station = Station(load_config(write_config(tmp_path, rigs=[{"id": "uv82", "memory": memory}])),
                      WsjtxListener("127.0.0.1", 0), open_port=lambda path, baud, timeout: radio)
    station.programmer.sleep = sleep
    server = build_server(station)
    first = ok(server, "memory_backup", {"rig_id": "uv82"})
    assert pauses == []
    assert ok(server, "memory_backup", {"rig_id": "uv82"})["image"] == first["image"]
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "changes": [{"number": 127, "freq_hz": 146_520_000}]})
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert error == bool(refuse), result
    after = ok(server, "memory_backup", {"rig_id": "uv82"})
    assert (after["image"] == plan["image"]) == (not refuse)
    assert len(pauses) == 3 and all(4 < seconds <= 5 for seconds in pauses)


def uv82_server(tmp_path, memory):
    """A server with a UV-82 on its cable, turned off and on before each transfer."""
    radio = FakeUv5r(bytes(memory), MAGIC_UV82, IDENT)
    link = {"radio": "baofeng-uv-82", "port": "/dev/uv82", "write": True, "firmware": "???????"}

    def open_port(path, baud, timeout):
        radio.power_cycle()
        return radio

    station = Station(load_config(write_config(tmp_path, rigs=[{"id": "uv82", "memory": link}])),
                      WsjtxListener("127.0.0.1", 0), open_port=open_port)
    station.programmer.sleep = lambda seconds: None
    return build_server(station), radio


def test_an_earlier_backup_goes_back_whole(tmp_path):
    memory = uv5r_memory(b"???????")
    memory[:0x20] = bytes.fromhex("00505614005056140000000000000040" "00005246000052460000000000000040")
    memory[0x1000:0x1020] = b"HOME".ljust(16, b"\xff") + b"GMRS".ljust(16, b"\xff")   # 1 is outside the licence
    server, radio = uv82_server(tmp_path, memory)
    first = ok(server, "memory_backup", {"rig_id": "uv82"})["image"]
    before = bytes(radio.memory)
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "clear": [1], "settings": {"squelch": 5}, "changes": [
        {"number": 0, "name": "NEW"}, {"number": 5, "freq_hz": 145_500_000}]})
    assert run(server, "memory_write", {"plan_id": plan["id"]}, type_code)[0] is False
    radio.memory[0x0E50] = 0x5A                              # nobody has documented this byte
    radio.memory[0x18A0] = 0x11                              # never read or written: outside the image
    ok(server, "memory_backup", {"rig_id": "uv82"})
    listed = ok(server, "memory_backups", {"rig_id": "uv82"})["backups"]
    assert len(listed) == 2 and listed[1]["image"] == first and listed[0]["read"].startswith("20")

    plan = ok(server, "memory_plan", {"rig_id": "uv82", "restore": first})
    assert plan["problems"] == [] and plan["restores"] == first and plan["bytes_changed"] > 40
    assert [(c["number"], c["change"]) for c in plan["changes"]] == [(0, "changed"), (1, "added"), (5, "cleared")]
    assert any("channel 1 transmits outside the licence, as in backup" in text for text in plan["warnings"])
    error, result, asked = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert f"Write backup {first} (" in asked[0] and "WARNING: channel 1 transmits outside" in asked[0]
    radio.memory[0x18A0] = before[0x18A0]
    assert bytes(radio.memory) == before
    assert ok(server, "memory_verify", {"rig_id": "uv82", "image_id": first})["matches"]

    refused = ok(server, "memory_plan", {"rig_id": "uv82", "restore": first, "changes": [{"number": 1, "name": "X"}]})
    assert len(refused["problems"]) == 1 and "channel 1: transmit not allowed" in refused["problems"][0]
    error, reason, _ = run(server, "memory_write", {"plan_id": ok(server, "memory_plan", {
        "rig_id": "uv82", "restore": first})["id"]}, type_code)
    assert error and "changes nothing" in reason


def test_a_restore_keeps_calibration_and_refuses_another_radio(tmp_path):
    server, radio = uv82_server(tmp_path, uv5r_memory(b"???????"))
    first = ok(server, "memory_backup", {"rig_id": "uv82"})["image"]
    radio.memory[0x1F60] = 0x22                              # a squelch threshold
    radio.memory[0x0E20] = 4
    ok(server, "memory_backup", {"rig_id": "uv82"})
    plan = ok(server, "memory_plan", {"rig_id": "uv82", "restore": first})
    assert plan["bytes_changed"] == 1 and [s["name"] for s in plan["settings"]] == ["squelch"]
    assert any(text.startswith("1 bytes differ from backup") for text in plan["warnings"])
    error, reason, _ = run(server, "memory_plan", {"rig_id": "uv82", "restore": plan["image"]})
    assert error and "is no backup of uv82" in reason
    radio.memory[0x1EC0 + 48:0x1EC0 + 62] = b"N822413".ljust(14, b"\x00")
    ok(server, "memory_backup", {"rig_id": "uv82"})
    error, reason, _ = run(server, "memory_plan", {"rig_id": "uv82", "restore": first})
    assert error and "read with version '???????' and the radio now has 'N822413'" in reason


def test_one_tried_setting_does_not_vouch_for_the_others(tmp_path):
    server, _ = uv82_server(tmp_path, uv5r_memory(b"???????"))
    ok(server, "memory_backup", {"rig_id": "uv82"})

    def untried(**what):
        warnings = ok(server, "memory_plan", {"rig_id": "uv82", **what})["warnings"]
        return [text.split(": ", 1)[1].split(";")[0] for text in warnings if text.startswith("never written to a real")]

    assert untried(settings={"squelch": 5}) == [] == untried(changes=[{"number": 0, "name": "OTHER"}])
    assert untried(settings={"squelch": 5, "backlight": 7, "vfo_a_tx_tone": "88.5"}) == [
        "settings (backlight, vfo_a_tx_tone)"]
    assert untried(changes=[{"number": 5, "freq_hz": 145_500_000, "name": "NEW"}]) == [] == untried(clear=[0])
    toned = {"number": 5, "freq_hz": 145_500_000, "tx_tone": "88.5", "extra": {"busy_lock": True}}
    assert untried(changes=[toned]) == ["channels (busy_lock, tx_tone)"]
    names = [name for name in ok(server, "memory_radios")["radios"] if name["id"] == "baofeng-uv-82"]
    assert names[0]["tried_on_radio"]["settings"]["fields"] == ["squelch", "power_on_line_1"]
