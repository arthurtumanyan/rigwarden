import re

import mcp.types as types
import pytest

from rigwarden.config import ConfigError, load_config
from rigwarden.dock import Dock
from rigwarden.memory.protocols import ProtocolError
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeDock, FakeK5
from tests.test_memory_definitions import K5, blank
from tests.test_memory_server import ok, run, write_config


def rig(remote=True, write=False):
    return [{"id": "k6", "memory": {"radio": "quansheng-uv-k5", "port": "/dev/k6", "remote": remote, "write": write}}]


def bench(tmp_path, radio, remote=True, write=False):
    station = Station(load_config(write_config(tmp_path, rigs=rig(remote, write))), WsjtxListener("127.0.0.1", 0),
                      open_port=lambda *a: radio)
    return build_server(station)


def memory(**changes):
    """An image with the settings that matter here: answers to DTMF calls and the light."""
    image = blank(K5)
    for address, value in {0x0ED3: changes.get("answer", 0), 0x0E7D: changes.get("light", 5)}.items():
        image[address] = value
    return bytes(image)


@pytest.fixture
def radio():
    return FakeDock(memory())


@pytest.fixture
def server(tmp_path, radio):
    return bench(tmp_path, radio)


def test_status_finds_the_speed_and_shows_the_screen(server, radio):
    status = ok(server, "remote_status", {"rig_id": "k6"})
    assert status["firmware"] == "EGZUMER0_32_21q" and radio.baudrate in radio.speeds
    assert status["signal"] == {"rssi": 120, "dbm": -100.0, "noise": 50, "glitch": 3}
    assert status["state"] == {"transmitting": False, "receiving": False, "fm_radio": False, "vox": False,
                               "keys_locked": False, "f_pending": False, "scanning": False}
    assert len(status["picture"]) == 32 and status["picture"][0] == "\u2588"


def test_keys_are_pressed_released_and_their_effect_shown(server, radio):
    result = ok(server, "remote_press", {"rig_id": "k6", "keys": ["up", "5"]})
    assert radio.pressed == [11, 5] and result["drawn"] == ["Sql", "Step  25.00kHz"]
    ok(server, "remote_press", {"rig_id": "k6", "keys": ["STAR"], "hold_s": 0.1})
    assert radio.pressed[-1] == 14 and radio.held is None and radio.remote is False


def test_the_first_exit_only_turns_the_light_on(tmp_path):
    for light, pressed in ((5, [13, 13]), (0, [13])):
        radio = FakeDock(memory(light=light))
        ok(bench(tmp_path, radio), "remote_press", {"rig_id": "k6", "keys": ["EXIT"]})
        assert radio.pressed == pressed


def test_keys_that_can_transmit_are_not_offered(server, radio):
    for keys in (["PTT"], ["SIDE1"], ["1", "ptt"], ["16"], [], ["1"] * 21):
        assert run(server, "remote_press", {"rig_id": "k6", "keys": keys})[0]
    assert run(server, "remote_press", {"rig_id": "k6", "keys": ["STAR"], "hold_s": 9})[0]
    assert radio.pressed == []


def test_keys_that_store_settings_need_the_operator(tmp_path, radio):
    server = bench(tmp_path, radio, write=True)
    for keys, hold in ((["MENU"], 0), (["F", "7"], 0), (["7"], 1), (["UP", "menu"], 0)):
        error, reason, _ = run(server, "remote_press", {"rig_id": "k6", "keys": keys, "hold_s": hold})
        assert error and "remote_menu" in reason
    args = {"rig_id": "k6", "keys": ["MENU", "UP"]}
    for answer in (types.ElicitResult(action="decline"), types.ElicitResult(action="accept", content={"code": "x"})):
        assert "did not confirm" in run(server, "remote_menu", args, lambda m, a=answer: a)[1]
    assert radio.pressed == []

    def confirm(message):
        return types.ElicitResult(action="accept", content={"code": re.search(r"Type (\w+)", message).group(1)})

    error, result, asked = run(server, "remote_menu", args, confirm)
    assert not error and radio.pressed == [10, 11] and "MENU UP" in asked[0]
    error, reason, asked = run(bench(tmp_path, radio), "remote_menu", args, confirm)
    assert error and "memory.write" in reason and not asked and radio.pressed == [10, 11]


def test_a_radio_that_transmits_by_itself_is_refused(tmp_path):
    for flag, answer, named in (("vox", 0, "VOX is on"), ("transmitting", 0, "IS TRANSMITTING"),
                                (None, 2, "DTMF calls"), (None, 3, "DTMF calls")):
        radio = FakeDock(memory(answer=answer))
        if flag:
            setattr(radio, flag, True)
        server = bench(tmp_path, radio)
        error, reason, _ = run(server, "remote_press", {"rig_id": "k6", "keys": ["UP"]})
        assert error and named in reason and "nothing was pressed" in reason and radio.pressed == []
        error, reason, _ = run(server, "remote_tune", {"rig_id": "k6", "freq_hz": 433_000_000})
        assert error and named in reason and "not changed" in reason and radio.frequency == 14_550_000
        ok(server, "remote_press", {"rig_id": "k6", "keys": ["EXIT"]})   # the way out


def test_vox_that_keys_turned_on_is_reported(radio):
    radio.baudrate = 39000
    with pytest.raises(ProtocolError, match="the keys were pressed: VOX is on"):
        Dock(radio).press(["F", "7"])
    assert radio.held is None


def test_a_pending_f_does_not_reach_the_next_call(server, radio):
    radio.baudrate = 39000
    with pytest.raises(ProtocolError, match="name both in one call"):
        Dock(radio).press(["MENU", "F"])
    radio.f_pending = True   # pressed by hand
    error, reason, _ = run(server, "remote_press", {"rig_id": "k6", "keys": ["7"]})
    assert error and "press EXIT first" in reason and not radio.vox
    ok(server, "remote_press", {"rig_id": "k6", "keys": ["EXIT"]})
    ok(server, "remote_press", {"rig_id": "k6", "keys": ["7"]})
    assert not radio.vox and radio.pressed == [13, 13, 7]


def test_tune_and_sweep(server, radio):
    ok(server, "remote_tune", {"rig_id": "k6", "freq_hz": 145_500_000})
    assert radio.frequency == 14_550_000 and radio.sweeping is None
    found = ok(server, "remote_sweep", {"rig_id": "k6", "start_hz": 432_000_000, "stop_hz": 435_000_000})
    assert found["strongest"][0] == {"freq_hz": 433_500_000, "dbm": -60.0} and found["steps"] == 241
    assert found["median_dbm"] == -130.0 and radio.sweeping is None and radio.frequency == 14_550_000
    for bad in ({"start_hz": 1, "stop_hz": 2}, {"start_hz": 144_000_000, "stop_hz": 440_000_000}):
        assert run(server, "remote_sweep", {"rig_id": "k6", **bad})[0]


def test_a_sweep_that_breaks_is_ended(radio):
    radio.baudrate, radio.lose_sweep = 39000, True
    ticks = iter(range(10 ** 9))
    dock = Dock(radio, clock=lambda: next(ticks) * 0.01)
    with pytest.raises(ProtocolError, match="did not finish"):
        dock.sweep(144_000_000, 145_000_000, 100_000)
    assert radio.sweeping is None


def test_only_when_allowed_and_only_with_the_dock_firmware(tmp_path, radio):
    error, reason, _ = run(bench(tmp_path, radio, remote=False), "remote_status", {"rig_id": "k6"})
    assert error and "memory.remote" in reason and radio.output == b""
    error, reason, _ = run(bench(tmp_path, FakeK5(blank(K5), "2.01.36")), "remote_status", {"rig_id": "k6"})
    assert error and "not the Quansheng Dock firmware" in reason
    with pytest.raises(ConfigError, match="memory.remote"):
        load_config(write_config(tmp_path, rigs=rig("yes")))


def test_the_memory_is_read_at_the_speed_of_the_radio(server, radio):
    assert ok(server, "memory_backup", {"rig_id": "k6"})["info"]["firmware"] == "EGZUMER0_32_21q"
    assert radio.baudrate in radio.speeds
