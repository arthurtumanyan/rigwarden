import json
import re
import threading
import time

import mcp.types as types
import pytest

from rigwarden.audit import verify
from rigwarden.config import ConfigError, load_config
from rigwarden.licence import load_profile
from rigwarden.server import Station, build_server
from rigwarden.transmit import MORSE, Limits, TransmitError, Transmitter, morse_seconds
from rigwarden.wsjtx import WsjtxListener
from tests.radio_fakes import FakeDock
from tests.test_dock import memory
from tests.test_memory_server import ok, run, write_config

LIMITS = {"ranges_hz": [[433_000_000, 434_000_000]], "max_power": "mid", "max_seconds": 20, "min_pause_s": 0}
TEST = {"rig_id": "k6", "text": "test de w1aw", "freq_hz": 433_500_000}


def rigs(transmit=LIMITS, **changes):
    return [{"id": "k6", "memory": {"radio": "quansheng-uv-k5", "port": "/dev/k6", "remote": True,
                                    "transmit": transmit, **changes}}]


class Bench:
    def __init__(self, tmp_path, transmit=LIMITS, firmware="EGZUMER0_32_21m", **config):
        self.radio = FakeDock(memory(), firmware)
        self.station = Station(load_config(write_config(tmp_path, rigs=rigs(transmit), **config)),
                               WsjtxListener("127.0.0.1", 0), open_port=lambda *a: self.radio)
        self.server = build_server(self.station)

    def ok(self, name, **args):
        return ok(self.server, name, args)

    def start(self, answer=None, **plan):
        plan = self.ok("transmit_plan", **{**TEST, **plan})
        return (*run(self.server, "transmit_start", {"plan_id": plan["id"]}, answer or confirm), plan)


def confirm(message):
    return types.ElicitResult(action="accept", content={"code": re.search(r"Type (\w+) to transmit", message).group(1)})


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path)


def test_one_confirmed_transmission(bench):
    error, result, asked, plan = bench.start()
    assert not error, result
    assert bench.radio.morse == [("TEST DE W1AW", 433_500_000, plan["seconds"], 15, 0)]
    assert result["result"] == "done" and result["on_air_s"] == 9.0 and plan["notes"] == []
    assert "433.50000 MHz" in asked[0] and "TEST DE W1AW" in asked[0] and "dummy load" in asked[0]
    entries = [json.loads(line) for line in bench.station.config.audit_path.read_text().splitlines()]
    assert [e["data"]["text"] for e in entries if e["event"] == "transmission"] == ["TEST DE W1AW"]
    assert verify(bench.station.config.audit_path)[0]
    assert "make it again" in run(bench.server, "transmit_start", {"plan_id": plan["id"]}, confirm)[1]
    assert bench.ok("station_status")["transmit_enabled"] is True


def test_nothing_goes_out_without_the_code(bench):
    for answer in (types.ElicitResult(action="decline"), types.ElicitResult(action="accept", content={"code": "x"})):
        error, reason, _, _ = bench.start(answer=lambda m, a=answer: a)
        assert error and "did not confirm" in reason
    assert bench.radio.morse == []


def test_the_operators_limits(bench):
    for change, reason in (({"freq_hz": 145_500_000}, "inside a range"), ({"freq_hz": 433_004_000}, "inside a range"),
                           ({"freq_hz": 433_500_005}, "multiple"), ({"power": "high"}, "at most mid"),
                           ({"text": "A" * 48}, "characters"), ({"text": "HALLO!"}, "characters"), ({"text": " "}, "characters"),
                           ({"text": "0" * 40}, "shorten"), ({"seconds": 60}, "shorten"), ({"wpm": 40}, "speed"),
                           ({"repeat_every_s": 5, "valid_minutes": 5}, "earliest"), ({"repeat_every_s": 60}, "valid_minutes"),
                           ({"automatic": True}, "belong to a rule")):
        error, found, _ = run(bench.server, "transmit_plan", {**TEST, **change})
        assert error and reason in found, (change, found)
    assert "does not contain the callsign" in bench.ok("transmit_plan", **{**TEST, "text": "TEST"})["notes"][0]


def test_the_licence_profile_is_asked_unless_turned_off(tmp_path):
    wide = {**LIMITS, "ranges_hz": [[446_000_000, 471_000_000]]}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    error, reason, _ = run(Bench(tmp_path / "a", wide).server, "transmit_plan", {**TEST, "freq_hz": 470_000_000})
    assert error and "licence profile" in reason
    bench = Bench(tmp_path / "b", {**wide, "licence_check": False})
    error, _, asked, _ = bench.start(freq_hz=470_000_000)
    assert not error and "licence check is turned off" in asked[0]


def test_off_unless_limits_are_written(tmp_path):
    bench = Bench(tmp_path, transmit=None)
    error, reason, _ = run(bench.server, "transmit_plan", TEST)
    assert error and "memory.transmit" in reason and bench.ok("transmit_status")["rigs"] == {"k6": None}
    assert bench.ok("station_status")["transmit_enabled"] is False
    for bad in ({}, {"ranges_hz": []}, {"ranges_hz": [[2, 1]]}, {**LIMITS, "max_seconds": 61}, {**LIMITS, "max_power": "full"},
                {**LIMITS, "min_pause_s": -1}, {**LIMITS, "licence_check": "no"}, {**LIMITS, "other": 1}, True):
        with pytest.raises(ConfigError, match="transmit"):
            load_config(write_config(tmp_path, rigs=rigs(bad)))
    with pytest.raises(ConfigError, match="needs memory.remote"):
        load_config(write_config(tmp_path, rigs=rigs(remote=False)))


def test_the_radio_has_to_be_ready(tmp_path):
    for number, (firmware, flag, reason) in enumerate((("EGZUMER0_32_21q", None, "own time limit"),
                                                       ("EGZUMER0_32_21m", "receiving", "a signal is heard"),
                                                       ("EGZUMER0_32_21m", "vox", "VOX is on"))):
        folder = tmp_path / str(number)
        folder.mkdir()
        bench = Bench(folder, firmware=firmware)
        if flag:
            setattr(bench.radio, flag, True)
        error, found, _, _ = bench.start()
        assert error and reason in found and bench.radio.morse == []
    bench.radio.vox, bench.radio.morse_result = False, 2
    assert "not allowed by the radio" in bench.start()[1]


def test_it_listens_on_the_frequency_it_will_use(tmp_path):
    bench = Bench(tmp_path)
    bench.radio.busy_on = {43_350_000}       # quiet where the radio is tuned, busy where it would transmit
    error, reason, _, _ = bench.start()
    assert error and "a signal is heard on the frequency" in reason and bench.radio.morse == []
    bench.radio.busy_on = {14_550_000}       # the other way round
    bench.radio.frequency = 14_550_000
    assert not bench.start()[0] and len(bench.radio.morse) == 1


def test_a_transmission_that_is_stopped_or_not_reported(tmp_path):
    bench = Bench(tmp_path)
    bench.radio.morse_goes_on = True
    result = {}
    thread = threading.Thread(target=lambda: result.update(answer=bench.start()))
    thread.start()
    deadline = time.time() + 20
    while not bench.radio.transmitting and time.time() < deadline:
        time.sleep(0.02)
    assert bench.radio.transmitting and bench.station.transmitter.status()["transmitting"]
    assert bench.station.transmitter.stop()["quiet"] is True
    thread.join(20)
    assert result["answer"][1]["result"] == "stopped" and not bench.radio.transmitting


class Air:
    """A radio that notes the time of each transmission."""

    def __init__(self, clock):
        self.clock, self.sent, self.fail = clock, [], None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_morse(self, *args):
        if self.fail:
            raise self.fail
        self.sent.append(self.clock())
        return {"result": "done", "on_air_s": 5.0}


@pytest.fixture
def rules(station_config):
    now = [1_000_000.0]
    clock = lambda: now[0]   # noqa: E731
    air = Air(clock)
    link = type("Link", (), {"transmit": Limits(((433_000_000, 434_000_000),), "low", 20, 10, False)})()
    raw = json.loads(station_config.read_text())
    profile = load_profile(station_config.parent / raw["licence"]["profile"], raw["licence"]["sha256"])
    events = []
    return Transmitter({"k6": link}, lambda rig: air, profile, lambda rig, power: 1.0, 5, "W1AW",
                       lambda event, data: events.append((event, data)), clock), air, now, events


def confirmed(transmitter, **changes):
    plan = transmitter.plan("k6", "TEST DE W1AW", 433_500_000, **changes)
    full, _ = transmitter.request(plan["id"])
    transmitter.confirm(full, full.code)
    transmitter.start(full)
    return full


def ended(transmitter):
    deadline = time.time() + 5
    while transmitter._runner is not None and time.time() < deadline:
        time.sleep(0.01)
    assert transmitter._runner is None


def test_a_rule_transmits_when_asked_within_its_interval_and_time(rules):
    transmitter, air, now, events = rules
    rule = confirmed(transmitter, repeat_every_s=60, valid_minutes=5)
    assert air.sent == []
    transmitter.run(rule.id)
    now[0] += 30
    with pytest.raises(TransmitError, match="again in 30 s"):
        transmitter.run(rule.id)
    now[0] += 31
    transmitter.run(rule.id)
    assert len(air.sent) == 2 and rule.sent == 2 and [e for e, _ in events] == ["transmission"] * 2
    now[0] += 300
    with pytest.raises(TransmitError, match="expired"):
        transmitter.run(rule.id)
    with pytest.raises(TransmitError, match="no rule"):
        transmitter.run(rule.id)


def test_the_pause_holds_for_all_plans_of_a_rig(rules):
    transmitter, air, now, _ = rules
    confirmed(transmitter)
    with pytest.raises(TransmitError, match="pauses for another 10 s"):
        confirmed(transmitter)
    now[0] += 10
    confirmed(transmitter)
    assert len(air.sent) == 2


def test_an_automatic_rule_repeats_until_it_is_stopped_or_expires(rules):
    transmitter, air, now, _ = rules

    def until(count):
        deadline = time.time() + 10
        while len(air.sent) < count and time.time() < deadline:
            now[0] += 5
            with transmitter._changed:
                transmitter._changed.notify_all()
            time.sleep(0.01)

    confirmed(transmitter, repeat_every_s=60, valid_minutes=60, automatic=True)
    until(3)
    gaps = [b - a for a, b in zip(air.sent, air.sent[1:])]
    assert len(air.sent) == 3 and all(gap >= 60 for gap in gaps)
    assert len(transmitter.stop()["rules_ended"]) == 1
    ended(transmitter)
    now[0] += 600
    assert len(air.sent) == 3 and transmitter.status()["plans"] == []

    air.fail = TransmitError("busy")
    rule = confirmed(transmitter, repeat_every_s=60, valid_minutes=1, automatic=True)
    deadline = time.time() + 5
    while "error" not in rule.last and time.time() < deadline:
        time.sleep(0.01)
    now[0] += 61
    with transmitter._changed:
        transmitter._changed.notify_all()
    ended(transmitter)
    assert transmitter.plans == {} and len(air.sent) == 3


def test_a_stop_is_not_undone_by_another_plan(rules):
    transmitter, air, now, _ = rules
    during = []

    def meanwhile(text, freq, seconds, wpm, power, stop):
        """On the air: everything is stopped, and at once the operator confirms something else."""
        assert not stop()
        transmitter._generation += 1         # stop() itself would wait for this transmission
        transmitter.plans.clear()
        full, _ = transmitter.request(transmitter.plan("k6", "TEST", 433_500_000, repeat_every_s=60, valid_minutes=5)["id"])
        transmitter.confirm(full, full.code)
        during.append(stop())
        return {"result": "stopped", "on_air_s": 1.0}

    air.send_morse = meanwhile
    confirmed(transmitter)
    assert during == [True]

    plan = transmitter.plan("k6", "TEST", 433_500_000)
    full, _ = transmitter.request(plan["id"])
    transmitter.stop()                       # while the question is open
    with pytest.raises(TransmitError, match="stopped or used"):
        transmitter.confirm(full, full.code)
    rule = transmitter.plan("k6", "TEST", 433_500_000, repeat_every_s=60, valid_minutes=5)
    full, _ = transmitter.request(rule["id"])
    transmitter.confirm(full, full.code)
    transmitter.stop()
    now[0] += 100
    with pytest.raises(TransmitError, match="was stopped"):
        transmitter._transmit(full)          # a caller that still holds the plan


def test_a_new_automatic_rule_after_the_last_has_ended(rules):
    transmitter, air, now, _ = rules
    for count in (1, 2, 3):
        now[0] += 1000
        confirmed(transmitter, repeat_every_s=60, valid_minutes=5, automatic=True)
        deadline = time.time() + 5
        while len(air.sent) < count and time.time() < deadline:
            time.sleep(0.005)
        transmitter.stop()
        assert len(air.sent) == count


def test_the_time_is_that_of_the_firmware():
    assert round(morse_seconds("SOS DE N0CALL TEST", 15), 2) == 12.78   # as run.sh shows
    assert len(set(MORSE.values())) == 40


def test_emergency_notes(tmp_path):
    notes = {"message": "x", "frequencies": [{"freq_hz": 145_500_000, "label": "calling"}]}
    assert Bench(tmp_path, emergency=notes).ok("emergency_plan") == {"callsign": "W1AW", "grid": "FN31pr", **notes}
    for bad in ([], {"other": "x"}, {"message": 1}, {"frequencies": [{"freq_hz": 1}]}, {"frequencies": "145.5"}):
        with pytest.raises(ConfigError, match="emergency"):
            load_config(write_config(tmp_path, emergency=bad))
