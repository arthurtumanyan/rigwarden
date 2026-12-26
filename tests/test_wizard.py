import json

import pytest

from rigwarden.config import load_config
from rigwarden.wizard import Wizard


@pytest.fixture
def no_ports(monkeypatch):
    monkeypatch.setattr("rigwarden.wizard.glob.glob", lambda pattern: [])


def answers(path, *given):
    """Run the wizard; an answer is a pair of a part of the question and what is typed, others are skipped."""
    left, said = list(given), []

    def ask(question):
        if left and left[0][0] in question:
            return left.pop(0)[1]
        return ""
    code = Wizard(path, ask, said.append).run()
    assert not left, f"never asked: {left}"
    return code, "\n".join(said)


def test_everything_can_be_skipped(tmp_path, no_ports):
    path = tmp_path / "station.json"
    code, said = answers(path)
    config = load_config(path)
    assert code == 0 and config.callsign == "N0CALL" and config.rigs == () and config.emergency == {}
    assert config.licence.segments == () and "still N0CALL" in said
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_radio_with_limits_and_notes(tmp_path, no_ports):
    path = tmp_path / "new" / "station.json"
    code, _ = answers(
        path, ("Callsign", "not a call!"), ("Callsign", "w1aw"), ("Locator", "ln20AB"), ("power", "5"), ("Add a radio", "y"),
        ("Radio", "quansheng-uv-k5"), ("short name", "k6"), ("Port", "/dev/ttyUSB0"), ("writing channels", "y"),
        ("replacing the firmware", "y"), ("operating it", "y"), ("TRANSMITTING", "y"), ("Frequencies in MHz", "all"),
        ("Frequencies in MHz", "144-146, 433.0-434.5"), ("Highest power", "mid"), ("Longest", "61"), ("Longest", "15"),
        ("licence profile as well", "n"), ("notes for an emergency", "y"), ("Message", "test"), ("Frequency 1", "145.500 calling"))
    config = load_config(path)
    memory = config.rigs[0].memory
    assert code == 0 and (config.callsign, config.grid) == ("W1AW", "LN20ab") and memory.write and memory.flash
    assert memory.transmit.ranges_hz == ((144_000_000, 146_000_000), (433_000_000, 434_500_000))
    assert (memory.transmit.max_power, memory.transmit.max_seconds, memory.transmit.licence_check) == ("mid", 15, False)
    assert config.firmware_dir.is_dir() and config.emergency["frequencies"] == [{"freq_hz": 145_500_000, "label": "calling"}]


def test_a_present_config_is_kept_and_saved_beside(tmp_path, no_ports):
    path = tmp_path / "station.json"
    answers(path, ("Callsign", "W1AW"), ("Add a radio", "y"), ("Radio", "baofeng-uv-5r"), ("Port", "/dev/ttyUSB1"))
    raw = json.loads(path.read_text())
    raw["n1mm"] = {"host": "127.0.0.1", "port": 12060}
    path.write_text(json.dumps(raw))
    assert answers(path, ("Locator", "LN20"))[0] == 0
    after = json.loads(path.read_text())
    assert after["n1mm"] == raw["n1mm"] and after["callsign"] == "W1AW" and after["grid"] == "LN20"
    assert after["rigs"] == raw["rigs"] and after["rigs"][0]["memory"]["write"] is False
    assert json.loads((tmp_path / "station.json.bak").read_text()) == raw


def test_nothing_changes_without_a_yes_or_with_a_config_that_fails(tmp_path, no_ports):
    path = tmp_path / "station.json"
    assert answers(path, ("Save this", "n"))[0] == 1 and not path.exists()
    path.write_text(json.dumps({"n1mm": 5}))
    code, said = answers(path)
    assert code == 1 and "would not work" in said and json.loads(path.read_text()) == {"n1mm": 5}
    assert [p.name for p in tmp_path.iterdir()] == ["station.json"]

    def leave(question):
        raise EOFError
    assert Wizard(path, leave, lambda text: None).run() == 1
    assert [p.name for p in tmp_path.iterdir()] == ["station.json"]


def test_a_connected_port_is_chosen_or_another_typed(tmp_path, monkeypatch):
    monkeypatch.setattr("rigwarden.wizard.glob.glob", lambda pattern: ["/dev/serial/by-path/a"] if "serial" in pattern else [])
    for number, (given, port) in enumerate((("1", "/dev/serial/by-path/a"), ("/dev/ttyUSB9", "/dev/ttyUSB9"), ("COM3", "COM3"))):
        path = tmp_path / f"{number}.json"
        answers(path, ("Add a radio", "y"), ("Radio", "4"), ("Port of the cable", "nonsense"), ("Port of the cable", given))
        assert load_config(path).rigs[0].memory.port == port
