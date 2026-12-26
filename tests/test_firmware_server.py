import json

import mcp.types as types
import pytest
from mcp.shared.exceptions import MCPError

from rigwarden.__main__ import main
from rigwarden.audit import verify
from rigwarden.config import ConfigError, load_config
from rigwarden.memory.channel import Channel
from rigwarden.memory.definition import DefinitionError, parse_definition
from rigwarden.memory.firmware import Bootloader, pack
from rigwarden.memory.programmer import ProgrammingError
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeK5, FakeK5Bootloader
from tests.test_memory_definitions import K5, blank
from tests.test_memory_firmware import program, written
from tests.test_memory_server import leaves, ok, run, type_code, write_config


def k5_rig(flash=True):
    return [{"id": "k5", "memory": {"radio": "quansheng-uv-k5", "port": "/dev/k5", "write": True, "flash": flash}}]


class Bench:
    """A server with one UV-K5, which is normal or in update mode as the test puts it."""

    def __init__(self, tmp_path, **changes):
        self.folder = tmp_path / "firmware"
        self.folder.mkdir()
        for name, version in (("new.bin", "*TEST v1"), ("stock.bin", "2.01.26"), ("other.bin", "3.00.22")):
            (self.folder / name).write_bytes(pack(program(), version))
        (self.folder / "notes.txt").write_text("no firmware")
        image = blank(K5)
        K5.apply(image, 1, Channel(1, 146_520_000, "CALL", power="High"))
        self.normal, self.radio = FakeK5(image), None
        config = {"rigs": k5_rig(), "firmware_dir": "firmware", **changes}
        self.station = Station(load_config(write_config(tmp_path, **config)), WsjtxListener("127.0.0.1", 0),
                               open_port=lambda *a: self.radio or self.normal)
        self.server = build_server(self.station)

    def ok(self, name, **args):
        return ok(self.server, name, args)

    def refused(self, name, answer=None, **args):
        error, reason, asked = run(self.server, name, args, answer)
        assert error, reason
        return reason, asked

    def plan(self, file="new.bin", way_back="stock.bin"):
        return self.ok("firmware_plan", rig_id="k5", file=file, way_back=way_back)


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path)


def test_the_files_and_what_holds_for_each_radio(bench):
    found = bench.ok("firmware_files")
    assert {f["file"]: (f["version"], f["alternative"]) for f in found["files"]} == {
        "new.bin": ("*TEST v1", True), "stock.bin": ("2.01.26", False), "other.bin": ("3.00.22", False)}
    assert found["not_usable"][0]["file"] == "notes.txt"
    assert found["radios"]["quansheng-uv-k5"]["loader"] == "quansheng-k5"
    assert "read-only memory" in found["radios"]["baofeng-uv-5r"]["why_not"]
    assert found["rigs"] == {"k5": {"radio": "quansheng-uv-k5", "flash_enabled": True}}


def test_backup_plan_confirm_flash_and_the_way_back(bench):
    first = bench.ok("memory_backup", rig_id="k5")
    plan = bench.plan()
    assert plan["backup"] == first["image"] and plan["way_back"]["version"] == "2.01.26" and "code" not in plan
    bench.radio = FakeK5Bootloader()
    assert bench.ok("firmware_listen", rig_id="k5") == {"rig": "k5", "bootloader": "2.00.06", "known": True, "speed": 38400}
    assert not bench.radio.open
    error, result, asked = run(bench.server, "firmware_write", {"plan_id": plan["id"]}, type_code)
    assert not error, result
    assert written(bench.radio, program()) and result["blocks_written"] == 146 and result["version"] == "*TEST v1"
    assert "*TEST v1" in asked[0] and "way back: 2.01.26" in asked[0] and "hold PTT" in asked[0]
    assert "no firmware plan" in bench.refused("firmware_write", type_code, plan_id=plan["id"])[0]

    back = bench.plan("stock.bin")
    bench.radio = FakeK5Bootloader()
    error, result, _ = run(bench.server, "firmware_write", {"plan_id": back["id"]}, type_code)
    assert not error and result["version"] == "2.01.26"
    entries = [json.loads(line) for line in bench.station.config.audit_path.read_text().splitlines()]
    assert sum(e["event"] == "firmware_write" and e["data"].get("ok", False) for e in entries) == 2
    assert verify(bench.station.config.audit_path)[0]
    assert bench.station.programmer.store.latest_backup("k5") == first["image"]


def test_nothing_is_sent_without_the_code_or_a_client_that_can_ask(bench):
    bench.ok("memory_backup", rig_id="k5")
    bench.radio = FakeK5Bootloader()
    with pytest.raises(BaseException) as refusal:
        run(bench.server, "firmware_write", {"plan_id": bench.plan()["id"]})
    assert any(isinstance(leaf, MCPError) for leaf in leaves(refusal.value))
    for answer in (lambda m: types.ElicitResult(action="decline"),
                   lambda m: types.ElicitResult(action="accept", content={"code": "wrong"})):
        bench.refused("firmware_write", answer, plan_id=bench.plan()["id"])
    assert bench.radio.transfers == 0 and not bench.radio.open


def test_a_plan_needs_a_backup_the_maker_s_firmware_and_files_of_the_folder(bench, tmp_path):
    def reason(file="new.bin", way_back="stock.bin"):
        return bench.refused("firmware_plan", rig_id="k5", file=file, way_back=way_back)[0]

    assert "take a backup" in reason()
    bench.ok("memory_backup", rig_id="k5")
    assert "not the maker's" in reason(way_back="new.bin")
    assert "checksum" in reason("notes.txt")
    (tmp_path / "outside.bin").write_bytes(pack(program(), "*X"))
    (bench.folder / "link.bin").symlink_to(tmp_path / "outside.bin")
    for name in ("../outside.bin", str(tmp_path / "outside.bin"), "", ".hidden"):
        assert "without a path" in reason(name)
    assert "no file link.bin" in reason("link.bin")
    assert any("way back is 3.00.22" in text for text in bench.plan(way_back="other.bin")["warnings"])


def test_a_file_that_changed_and_an_unknown_bootloader_stop_the_write(bench):
    bench.ok("memory_backup", rig_id="k5")
    plan = bench.plan()
    (bench.folder / "new.bin").write_bytes(pack(program(0x7000), "*TEST v1"))
    bench.radio = FakeK5Bootloader()
    assert "changed since the plan" in bench.refused("firmware_write", type_code, plan_id=plan["id"])[0]
    for version, named in (("5.00.01", "5.00.01"), ("", "without a version")):
        bench.radio = FakeK5Bootloader(version)
        assert bench.ok("firmware_listen", rig_id="k5") == {"rig": "k5", "bootloader": named, "known": False, "speed": 38400}
        assert f"{named} is not known" in bench.refused("firmware_write", type_code, plan_id=bench.plan()["id"])[0]
    assert bench.radio.transfers == 0


def test_a_broken_transfer_says_how_to_go_on(bench, monkeypatch):
    monkeypatch.setattr(Bootloader, "ANSWER_S", 0.02)
    bench.ok("memory_backup", rig_id="k5")
    bench.radio = FakeK5Bootloader(lose_answers=range(1, 9999, 2))
    assert "update mode again" in bench.refused("firmware_write", type_code, plan_id=bench.plan()["id"])[0]
    bench.radio = FakeK5Bootloader()
    error, result, _ = run(bench.server, "firmware_write", {"plan_id": bench.plan()["id"]}, type_code)
    assert not error and written(bench.radio, program())


def test_the_switch_is_off_unless_set(tmp_path):
    bench = Bench(tmp_path, rigs=k5_rig(flash=False))
    bench.ok("memory_backup", rig_id="k5")
    bench.radio = FakeK5Bootloader()
    reason, asked = bench.refused("firmware_write", type_code, plan_id=bench.plan()["id"])
    assert "memory.flash" in reason and not asked and not bench.radio.open


def test_config_checks(tmp_path):
    with pytest.raises(ConfigError, match="memory.flash"):
        load_config(write_config(tmp_path, rigs=k5_rig(flash="yes")))
    with pytest.raises(ConfigError, match="firmware_dir not found"):
        load_config(write_config(tmp_path, firmware_dir="nowhere"))
    rigs = [{"id": "uv5r", "memory": {"radio": "baofeng-uv-5r", "port": "/dev/x", "flash": True}}]
    with pytest.raises(ProgrammingError, match="read-only memory"):
        Station(load_config(write_config(tmp_path, rigs=rigs)), WsjtxListener("127.0.0.1", 0))


def test_a_relabelled_radio_does_not_inherit_the_loader(tmp_path):
    new = tmp_path / "copy.json"
    assert main(["radio-new", "--like", "quansheng-uv-k5", "--id", "x", "--vendor", "X", "--model", "Y", str(new)]) == 0
    raw = json.loads(new.read_text())
    assert "firmware_update" not in raw and parse_definition(raw).firmware_update == {}
    with pytest.raises(DefinitionError, match="firmware_update"):
        parse_definition({**raw, "firmware_update": {"loader": "quansheng-k5"}})
