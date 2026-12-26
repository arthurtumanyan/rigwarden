"""Transmitting Morse with a radio that keeps the time limit itself.

Transmitting is off until the operator writes limits of their own for a rig: frequency ranges, power,
seconds and a pause. A plan is checked against them, and against the licence profile unless the
operator has turned that off, for example for a dummy load. The operator confirms a plan by typing a
code. A plan is either one transmission or a rule, which may then transmit again and again, by itself
or when asked to, until it expires or is stopped. The radio ends every transmission on its own.
"""

from __future__ import annotations

import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from .licence import Profile
from .licence import check_transmission as licence_check

POWERS = ("low", "mid", "high")
HARD_MAX_SECONDS = 60       # of the firmware
TEXT_MAX = 47
WPM = (8, 25)
HALF_CHANNEL_HZ = 8_000     # of an FM signal
MIN_REPEAT_S, MAX_RULE_S = 30, 7 * 86_400
PLAN_TTL_S = 900
MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.", "H": "....", "I": "..",
    "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
    "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...",
    "8": "---..", "9": "----.", "/": "-..-.", "?": "..--..", ".": ".-.-.-", "=": "-...-"}


class TransmitError(ValueError):
    """A transmission that is not made; the message says why."""


@dataclass(frozen=True)
class Limits:
    """What the operator allows a rig to transmit."""
    ranges_hz: tuple[tuple[int, int], ...]
    max_power: str = "low"
    max_seconds: int = 20
    min_pause_s: int = 30
    licence_check: bool = True

    def as_dict(self) -> dict:
        return {"ranges_hz": [list(r) for r in self.ranges_hz], "max_power": self.max_power,
                "max_seconds": self.max_seconds, "min_pause_s": self.min_pause_s, "licence_check": self.licence_check}


def parse_limits(raw, where: str) -> Limits | None:
    """The transmit block of a rig; nothing in it has a default that allows more."""
    if raw is None or raw is False:
        return None
    if not isinstance(raw, dict) or set(raw) - {"ranges_hz", "max_power", "max_seconds", "min_pause_s", "licence_check"}:
        raise TransmitError(f"{where} takes ranges_hz, max_power, max_seconds, min_pause_s and licence_check")
    ranges = raw.get("ranges_hz")
    whole = lambda v: isinstance(v, int) and not isinstance(v, bool)   # noqa: E731
    if (not isinstance(ranges, list) or not ranges
            or not all(isinstance(r, list) and len(r) == 2 and all(map(whole, r)) and 0 < r[0] < r[1] for r in ranges)):
        raise TransmitError(f"{where}.ranges_hz must list ranges such as [[433000000, 434000000]]")
    limits = Limits(tuple((low, high) for low, high in ranges), raw.get("max_power", "low"),
                    raw.get("max_seconds", 20), raw.get("min_pause_s", 30), raw.get("licence_check", True))
    if limits.max_power not in POWERS:
        raise TransmitError(f"{where}.max_power must be one of {', '.join(POWERS)}")
    if not whole(limits.max_seconds) or not 1 <= limits.max_seconds <= HARD_MAX_SECONDS:
        raise TransmitError(f"{where}.max_seconds must be 1 to {HARD_MAX_SECONDS}")
    if not whole(limits.min_pause_s) or limits.min_pause_s < 0:
        raise TransmitError(f"{where}.min_pause_s must be a number of seconds")
    if not isinstance(limits.licence_check, bool):
        raise TransmitError(f"{where}.licence_check must be true or false")
    return limits


def morse_seconds(text: str, wpm: int) -> float:
    """How long the firmware takes for a text."""
    dot, units = (1200 // wpm) / 1000, 0
    for char in text:
        units += 4 if char == " " else sum(4 if sign == "-" else 2 for sign in MORSE[char]) + 2
    return 0.3 + units * dot


@dataclass
class Plan:
    id: str
    rig: str
    text: str
    freq_hz: int
    wpm: int
    power: str
    seconds: int
    repeat_every_s: int
    automatic: bool
    valid_s: int
    code: str
    created: float
    confirmed: bool = False
    expires: float = 0.0
    generation: int = -1     # of the transmitter when the plan was confirmed
    sent: int = 0
    last: dict = field(default_factory=dict)

    @property
    def is_rule(self) -> bool:
        return self.repeat_every_s > 0

    def summary(self) -> dict:
        data = {"id": self.id, "rig": self.rig, "text": self.text, "freq_hz": self.freq_hz, "wpm": self.wpm,
                "power": self.power, "seconds": self.seconds, "confirmed": self.confirmed}
        if self.is_rule:
            data |= {"repeat_every_s": self.repeat_every_s, "automatic": self.automatic, "valid_s": self.valid_s,
                     "transmissions": self.sent, "last": self.last}
            if self.confirmed:
                data["expires_in_s"] = max(0, round(self.expires - time.time()))
        return data


class Transmitter:
    """Plans, rules and the one stop for all of them. ``open_dock`` opens a session with a rig."""

    def __init__(self, links: dict, open_dock, profile: Profile, watts, station_max_power_w: float, callsign: str,
                 record, clock=time.time):
        self.links, self.open_dock, self.profile, self.watts = links, open_dock, profile, watts
        self.max_power_w, self.callsign, self.record, self.clock = station_max_power_w, callsign, record, clock
        self.plans: dict[str, Plan] = {}
        self._last: dict[str, float] = {}    # by rig: when its last transmission ended
        self._generation = 0                 # every stop begins a new one; plans of an older one stay stopped
        self._state = threading.RLock()      # over plans and generation
        self._changed = threading.Condition(self._state)
        self._air = threading.Lock()         # one transmission at a time
        self._runner: threading.Thread | None = None

    def limits(self, rig: str) -> Limits:
        link = self.links.get(rig)
        if link is None:
            raise TransmitError(f"rig {rig} has no programming cable in the station config")
        if link.transmit is None:
            raise TransmitError(f"transmitting with {rig} is off; the operator turns it on with memory.transmit in the "
                                "station config (python -m rigwarden setup)")
        return link.transmit

    def plan(self, rig: str, text: str, freq_hz: int, wpm: int = 15, power: str = "low", seconds: int = 0,
             repeat_every_s: int = 0, automatic: bool = False, valid_minutes: int = 0) -> dict:
        limits = self.limits(rig)
        text = " ".join(text.upper().split())
        if not text or len(text) > TEXT_MAX or not all(c == " " or c in MORSE for c in text):
            raise TransmitError(f"the text has 1 to {TEXT_MAX} characters out of A to Z, 0 to 9, / ? . = and spaces")
        if not WPM[0] <= wpm <= WPM[1]:
            raise TransmitError(f"the speed is {WPM[0]} to {WPM[1]} words per minute")
        if power not in POWERS or POWERS.index(power) > POWERS.index(limits.max_power):
            raise TransmitError(f"the power for {rig} is at most {limits.max_power}")
        if not any(low <= freq_hz - HALF_CHANNEL_HZ and freq_hz + HALF_CHANNEL_HZ <= high
                   for low, high in limits.ranges_hz):
            raise TransmitError(f"{freq_hz} Hz does not lie {HALF_CHANNEL_HZ} Hz inside a range the operator allows "
                                f"for {rig}: {[list(r) for r in limits.ranges_hz]}")
        if freq_hz % 10:
            raise TransmitError("the frequency has to be a multiple of 10 Hz")
        needed = math.ceil(morse_seconds(text, wpm)) + 1
        seconds = seconds or needed
        if not needed <= seconds <= limits.max_seconds:
            raise TransmitError(f"the text takes {needed} s at {wpm} words per minute, and {rig} may transmit for "
                                f"{limits.max_seconds} s; shorten the text or raise the speed")
        if limits.licence_check:
            verdict = licence_check(self.profile, dial_hz=freq_hz, rig_mode="FM", emission="phone",
                                    bandwidth_hz=2 * HALF_CHANNEL_HZ, power_w=self.watts(rig, power),
                                    station_max_power_w=self.max_power_w)
            if not verdict.allowed:
                raise TransmitError("not allowed by the licence profile: " + "; ".join(verdict.reasons))
        if repeat_every_s:
            if repeat_every_s < max(MIN_REPEAT_S, seconds + limits.min_pause_s):
                raise TransmitError("a rule repeats at the earliest every "
                                    f"{max(MIN_REPEAT_S, seconds + limits.min_pause_s)} s")
            if not 60 <= valid_minutes * 60 <= MAX_RULE_S:
                raise TransmitError(f"a rule needs valid_minutes, 1 to {MAX_RULE_S // 60}")
        elif automatic or valid_minutes:
            raise TransmitError("automatic and valid_minutes belong to a rule, which needs repeat_every_s")
        now = self.clock()
        for old in [p.id for p in self.plans.values() if not p.confirmed and now - p.created > PLAN_TTL_S]:
            del self.plans[old]
        plan = Plan(secrets.token_hex(4), rig, text, freq_hz, wpm, power, seconds, repeat_every_s, automatic,
                    valid_minutes * 60, secrets.token_hex(2).upper(), now)
        self.plans[plan.id] = plan
        notes = [] if re.search(rf"(^| ){re.escape(self.callsign)}( |/|$)", text) else [
            f"the text does not contain the callsign {self.callsign}"]
        return plan.summary() | {"notes": notes}

    def request(self, plan_id: str) -> tuple[Plan, str]:
        """The plan and the question for the operator."""
        plan = self.plans.get(plan_id)
        if plan is None or plan.confirmed or self.clock() - plan.created > PLAN_TTL_S:
            raise TransmitError(f"no open transmission plan {plan_id}; make it again")
        limits = self.limits(plan.rig)
        lines = [f"TRANSMIT with {plan.rig} on {plan.freq_hz / 1e6:.5f} MHz, power {plan.power}, at most {plan.seconds} s:",
                 f"  {plan.text}   (Morse, {plan.wpm} words per minute)"]
        if plan.is_rule:
            lines.append(f"  again every {plan.repeat_every_s} s at the earliest, "
                         + ("BY ITSELF" if plan.automatic else "when asked to") + f", for {plan.valid_s // 60} minutes")
        if not limits.licence_check:
            lines.append("  The licence check is turned off for this rig.")
        lines += ["Is an antenna or a dummy load connected, and is the frequency free?",
                  f"Type {plan.code} to transmit, or decline."]
        return plan, "\n".join(lines)

    def confirm(self, plan: Plan, typed: str) -> None:
        with self._state:
            if self.plans.get(plan.id) is not plan or plan.confirmed:
                raise TransmitError("the plan was stopped or used meanwhile; nothing was transmitted")
            if not secrets.compare_digest(typed.strip().upper().encode(), plan.code.encode()):
                del self.plans[plan.id]
                raise TransmitError("the operator did not confirm; nothing was transmitted, and the plan is discarded")
            plan.confirmed, plan.expires, plan.generation = True, self.clock() + plan.valid_s, self._generation

    def _stopped(self, plan: Plan) -> bool:
        return plan.generation != self._generation

    def start(self, plan: Plan) -> dict:
        """Carry out a confirmed plan: transmit once, or put the rule into force."""
        if not plan.is_rule:
            self.plans.pop(plan.id, None)
            return self._transmit(plan)
        if plan.automatic:
            with self._changed:
                if self._runner is None:
                    self._runner = threading.Thread(target=self._run, name="transmit-rules", daemon=True)
                    self._runner.start()
                self._changed.notify_all()
        return plan.summary()

    def run(self, plan_id: str) -> dict:
        """One transmission of a rule in force, without another question."""
        plan = self.plans.get(plan_id)
        if plan is None or not plan.confirmed or not plan.is_rule:
            raise TransmitError(f"no rule {plan_id} in force")
        if self.clock() >= plan.expires:
            self.plans.pop(plan_id, None)
            raise TransmitError(f"rule {plan_id} has expired")
        wait = plan.last.get("at", 0) + plan.repeat_every_s - self.clock()
        if wait > 0:
            raise TransmitError(f"rule {plan_id} may transmit again in {math.ceil(wait)} s")
        return self._transmit(plan)

    def stop(self) -> dict:
        """End a transmission in progress and withdraw every plan and rule."""
        with self._changed:
            self._generation += 1
            ended = [p.id for p in self.plans.values() if p.confirmed]
            self.plans.clear()
            self._changed.notify_all()
        quiet = self._air.acquire(timeout=10)   # until the session with the radio is over
        if quiet:
            self._air.release()
        self.record("transmit_stop", {"rules_ended": ended, "quiet": quiet})
        return {"rules_ended": ended, "quiet": quiet}

    def status(self) -> dict:
        return {"rigs": {rig: link.transmit.as_dict() if link.transmit else None for rig, link in self.links.items()},
                "transmitting": self._air.locked(), "plans": [p.summary() for p in list(self.plans.values())]}

    def _transmit(self, plan: Plan) -> dict:
        limits = self.limits(plan.rig)
        if not self._air.acquire(blocking=False):
            raise TransmitError("another transmission is in progress")
        try:
            wait = self._last.get(plan.rig, 0) + limits.min_pause_s - self.clock()
            if wait > 0:
                raise TransmitError(f"{plan.rig} pauses for another {math.ceil(wait)} s")
            if self._stopped(plan):
                raise TransmitError("transmitting was stopped; nothing was transmitted")
            if plan.is_rule and self.clock() >= plan.expires:
                raise TransmitError(f"rule {plan.id} has expired")
            plan.last = {"at": self.clock()}
            details = {"rig": plan.rig, "plan": plan.id, "text": plan.text, "freq_hz": plan.freq_hz, "power": plan.power}
            try:
                with self.open_dock(plan.rig) as dock:
                    result = dock.send_morse(plan.text, plan.freq_hz, plan.seconds, plan.wpm,
                                             POWERS.index(plan.power), lambda: self._stopped(plan))
            except Exception as exc:
                plan.last["error"] = str(exc)
                self.record("transmission", {**details, "error": str(exc)})
                raise
            finally:
                self._last[plan.rig] = self.clock()
            plan.sent += 1
            plan.last |= result
            self.record("transmission", {**details, **result})
            return {**details, **result}
        finally:
            self._air.release()

    def _run(self) -> None:
        """Transmit the automatic rules when they are due, until none is left."""
        while True:
            with self._changed:
                now = self.clock()
                for plan in list(self.plans.values()):
                    if plan.confirmed and plan.is_rule and now >= plan.expires:
                        del self.plans[plan.id]
                rules = [p for p in self.plans.values() if p.confirmed and p.automatic]
                if not rules:
                    self._runner = None   # with the lock held, so that a new rule starts a new thread
                    return
            for plan in rules:
                if not self._stopped(plan) and self.clock() >= plan.last.get("at", 0) + plan.repeat_every_s:
                    try:
                        self._transmit(plan)
                    except Exception as exc:   # a rule goes on after a failure; the audit log has it
                        plan.last.setdefault("error", str(exc))
            with self._changed:
                self._changed.wait(timeout=1.0)
