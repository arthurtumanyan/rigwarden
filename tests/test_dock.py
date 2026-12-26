import pytest

from rigwarden.config import ConfigError, load_config
from rigwarden.dock import Dock
from rigwarden.memory.protocols import ProtocolError
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeDock, FakeK5
from tests.test_memory_definitions import K5, blank
from tests.test_memory_server import ok, run, write_config


def rig(remote=True):
    return [{"id": "k6", "memory": {"radio": "quansheng-uv-k5", "port": "/dev/k6", "remote": remote}}]


def bench(tmp_path, radio, remote=True):
    station = Station(load_config(write_config(tmp_path, rigs=rig(remote))), WsjtxListener("127.0.0.1", 0),
                      open_port=lambda *a: radio)
    return build_server(station)


@pytest.fixture
def radio():
    return FakeDock(bytes(blank(K5)))


@pytest.fixture
def server(tmp_path, radio):
    return bench(tmp_path, radio)


def test_status_finds_the_speed_and_shows_the_screen(server, radio):
    status = ok(server, "remote_status", {"rig_id": "k6"})
    assert status["firmware"] == "EGZUMER0_32_21q" and radio.baudrate in radio.speeds
    assert status["signal"] == {"rssi": 120, "dbm": -100.0, "noise": 50, "glitch": 3}
    assert len(status["picture"]) == 32 and status["picture"][0] == "\u2588"


def test_keys_are_pressed_released_and_their_effect_shown(server, radio):
    result = ok(server, "remote_press", {"rig_id": "k6", "keys": ["F", "menu"]})
    assert radio.pressed == [15, 10] and result["drawn"] == ["Sql", "Step  25.00kHz"]
    ok(server, "remote_press", {"rig_id": "k6", "keys": ["STAR"], "hold_s": 0.1})
    assert radio.pressed[-1] == 14 and radio.held is None and radio.remote is False


def test_the_first_exit_only_turns_the_light_on(tmp_path):
    for light, pressed in ((5, [13, 13]), (0, [13])):
        memory = blank(K5)
        memory[0x0E7D] = light
        radio = FakeDock(bytes(memory))
        ok(bench(tmp_path, radio), "remote_press", {"rig_id": "k6", "keys": ["EXIT"]})
        assert radio.pressed == pressed


def test_keys_that_can_transmit_are_not_offered(server, radio):
    for keys in (["PTT"], ["SIDE1"], ["1", "ptt"], ["16"], [], ["1"] * 21):
        assert run(server, "remote_press", {"rig_id": "k6", "keys": keys})[0]
    assert run(server, "remote_press", {"rig_id": "k6", "keys": ["STAR"], "hold_s": 9})[0]
    assert radio.pressed == []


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
