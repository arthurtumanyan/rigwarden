"""Write test for a DM-1702 on the cable: HARDWARE-TESTS.md, item 17.

    python -m tests.hardware.dm1702_write_test read FOLDER     two copies of the whole codeplug area, compared
    python -m tests.hardware.dm1702_write_test write FOLDER    change one thing of each kind, compare, put it back

``read`` writes nothing. ``write`` starts from those copies: one block first, then the rest,
with a copy of the whole area compared after each step, and at the end every sector that
differs from the first copy is written back. The copies hold DMR IDs and contacts: they stay
in FOLDER, readable by their owner only, and nothing of their content is printed.
"""

import os
import pickle
import sys
import time
from dataclasses import replace
from pathlib import Path

from rigwarden.memory import usb
from rigwarden.memory.definition import BUILTIN_DIR, load_definitions, roundtrip
from rigwarden.memory.protocols import ProtocolError, open_radio, protocol_for

PORT, SECTOR, CALIBRATION, SETTLE_S = "usb:0483:5780", 0x1000, 2, 10
RADIO = load_definitions((BUILTIN_DIR,))["baofeng-dm1702"]
PROTOCOL = protocol_for(RADIO.protocol, RADIO.image_size)
BLOCKS = RADIO.protocol["blocks"]


class Stop(Exception):
    """A result that does not fit; the test ends and the radio gets its first content back."""


def say(*words):
    print(time.strftime("[%T]"), *words, flush=True)


def device():
    try:
        return usb._find("0483", "5780")[0]
    except (ProtocolError, OSError):
        return None


def session(action):
    """One session with the radio, which restarts after it; returns once it is back."""
    before = device()
    port = open_radio(PORT, PROTOCOL.baud, PROTOCOL.timeout)
    try:
        return action(port)
    finally:
        port.close()
        for _ in range(60):
            time.sleep(1)
            if device() not in (None, before):
                break
        else:
            say("the radio did not come back within a minute")
        time.sleep(SETTLE_S)


def patiently(action, what):
    """Run a step that may be repeated without harm up to three times."""
    for left in (2, 1, 0):
        try:
            return session(action)
        except (ProtocolError, OSError) as exc:
            say(f"{what} failed: {exc}")
            if not left:
                raise


def copy():
    """The information and every sector of the codeplug area, by address."""
    def action(port):
        port.timeout = PROTOCOL.timeout
        info, sectors = PROTOCOL._enter(port)
        try:
            return {**info, "absent_blocks": []}, {a: PROTOCOL.read_sector(port, info["model"], a) for a in sectors}
        finally:
            PROTOCOL._leave(port)
    return patiently(action, "copy")


def places(sectors):
    """Where each block of the image lies."""
    return {data[-1]: addr for addr, data in sectors.items() if data[-1] in BLOCKS}


def image_of(sectors):
    where = places(sectors)
    return b"".join(bytes(SECTOR) if block is None else sectors[where[block]] for block in BLOCKS)


def differing(a, b):
    return {addr for addr in a if a[addr] != b[addr]}


def names(sectors, addresses):
    return ", ".join(f"{addr:#08x} (block {sectors[addr][-1]:#04x})" for addr in sorted(addresses)) or "none"


def contacts_fit(image):
    """Whether the radio sorts its two contact tables as the definition does."""
    return not any(0x7100 <= at < 0x7D80 for at in roundtrip(RADIO, image)["changed_offsets"])


def show_contact_order(image):
    """How the radio sorts its two contact tables: entry numbers and which order they follow."""
    held = RADIO.list_entries(image, "contacts")
    for at, what, orders in (
            (0x7100, "name", {"name": lambda e: e["name"], "name, any case": lambda e: e["name"].lower(),
                              "type and name": lambda e: (e["type"], e["name"].lower())}),
            (0x7740, "ID", {"ID": lambda e: e["id"], "type and ID": lambda e: (e["type"] != "group", e["id"]),
                            "ID as text": lambda e: str(e["id"])})):
        stored = [int.from_bytes(image[at + 2 * i:at + 2 * i + 2], "little") for i in range(len(held))]
        order = [held.get(n & 0xFFF, {}) for n in stored]
        fits = [name for name, key in orders.items() if all({"name", "id", "type"} <= set(e) for e in order)
                and [key(e) for e in order] == sorted(map(key, order))]
        say(f"contacts by {what}: {[f'{n:04x}' for n in stored]}, sorted by {fits or 'something else'}")


def read(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    copies = []
    for name in ("first", "second"):
        started = time.monotonic()
        copies.append(copy())
        path = folder / f"{name}.pickle"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            pickle.dump(copies[-1], handle)
        say(f"{name} copy: {len(copies[-1][1])} sectors in {time.monotonic() - started:.0f} s, {copies[-1][0]}")
    first = copies[0][1]
    say("sectors that differ between the copies:", names(first, differing(first, copies[1][1])))
    where = places(first)
    say("blocks of the image:", " ".join(f"{block:02x}@{addr:05x}" for block, addr in sorted(where.items())))
    say("not in the image:", " ".join(f"{data[-1]:02x}@{addr:05x}" for addr, data in first.items()
                                      if addr != where.get(data[-1]) and data[-1] not in (0, 0xFF)))
    image = image_of(first)
    result = roundtrip(RADIO, image)
    say(f"{result['channels']} channels, problems {len(result['problems'])}, unreadable",
        [text.split(":")[0] for text in result["unreadable_settings"]])
    say("bytes a rewrite would change:", [hex(at) for at in result["changed_offsets"][:40]])
    show_contact_order(image)


def one_block(image):
    """A second message: one block."""
    work = bytearray(image)
    problems = RADIO.write_lists(work, {"messages": {str(len(RADIO.list_entries(image, "messages")) + 1):
                                                     {"text": "TEST"}}})
    return work, problems


def one_of_each(image):
    """A setting, a start-up line, a contact, a group list, a DMR channel that names both and
    only receives, a zone with it, a scan list's name and a VFO's power. Without the contact
    where the radio sorts its contacts in a way the definition does not know."""
    work = bytearray(image)
    contact, group, zone = (max(RADIO.list_entries(image, name)) + 1 for name in ("contacts", "group_lists", "zones"))
    dmr = next(ch for ch in RADIO.channels(image)[0] if ch.mode == "DMR")
    number = int.from_bytes(image[0x3000:0x3002], "little") + 1
    squelch = RADIO.setting_values(image)["squelch_fm"]["value"]
    problems = RADIO.write_settings(work, {"squelch_fm": squelch - 1 if squelch else 1, "startup_line_2": "TEST"})
    if contacts_fit(image):
        problems += RADIO.write_lists(work, {"contacts": {str(contact): {"name": "TEST", "id": 99, "type": "group"}}})
    else:
        say("no contact is added: the radio sorts them in another way")
        contact = dmr.extra["contact"]
    problems += RADIO.write_lists(work, {
        "group_lists": {str(group): {"name": "TEST", "talk_groups": [99]}},
        "scan_lists": {"1": {"name": "TEST"}}})
    RADIO.apply(work, number, replace(dmr, number=number, name="TEST", duplex="off", offset_hz=0, extra={
        **{name: value for name, value in dmr.extra.items() if not RADIO.extras[name].read_only},
        "contact": contact, "group_list": group}))
    problems += RADIO.write_lists(work, {"zones": {str(zone): {
        "name": "TEST", "channels_a": [number], "channels_b": [number]}}})
    vfo = RADIO.decode(work, "VFO1")
    RADIO.apply(work, "VFO1", replace(vfo, power="Low" if vfo.power == "High" else "High"))
    return work, problems + sorted(RADIO.dangling(work) - RADIO.dangling(image))


def change(what, edit, sectors, drifting):
    """Write an edit and compare the whole area with what it should hold now."""
    image, where = image_of(sectors), places(sectors)
    work, problems = edit(image)
    if problems:
        raise Stop(f"{what}: {problems}")
    expected = dict(sectors)
    for number, block in enumerate(BLOCKS):
        part = work[number * SECTOR:(number + 1) * SECTOR]
        if block is not None and part != sectors[where[block]]:
            expected[where[block]] = bytes(part)
    say(f"{what}: writing", names(sectors, differing(sectors, expected)))
    info = dict(INFO)
    say("  ", session(lambda port: PROTOCOL.upload(port, image, bytes(work), info)))
    _, after = copy()
    wrong = differing(expected, after) - drifting
    say(f"  the rest of the area is as before, {len(after)} sectors compared" if not wrong else
        f"  NOT as expected: {names(expected, wrong)}")
    if wrong:
        raise Stop(f"{what}: the radio does not hold what it should")
    return after


def put_back(original, drifting):
    """Write every sector that differs from the first copy, and compare the whole area again."""
    _, now = copy()
    wrong = differing(original, now) - drifting
    say("putting back:", names(original, wrong))
    if any(original[addr][-1] == CALIBRATION for addr in wrong):
        say("  the calibration block differs and is left alone; its first content is in the first copy")
    todo = [addr for addr in sorted(wrong) if original[addr][-1] != CALIBRATION]

    def action(port):
        info, _ = PROTOCOL._enter(port)
        try:
            for addr in todo:
                PROTOCOL.write_sector(port, info["model"], addr, original[addr])
        finally:
            PROTOCOL._leave(port)
    if todo:
        patiently(action, "putting back")
        _, now = copy()
    left = differing(original, now) - drifting
    say("differs from the first copy now:", names(original, left))
    return not left


def write(folder):
    first, second = (pickle.loads((folder / f"{name}.pickle").read_bytes()) for name in ("first", "second"))
    original, drifting = first[1], differing(first[1], second[1])
    if any(original[addr][-1] in PROTOCOL.writable for addr in drifting):
        raise SystemExit("a block that would be written differed between the two copies; nothing was written")
    INFO.update(first[0])
    info, now = copy()
    if info != first[0] or differing(original, now) - drifting:
        raise SystemExit(f"the radio changed since the copies ({names(original, differing(original, now))}); "
                         "nothing was written")
    for edit in (one_block, one_of_each):
        if edit(image_of(now))[1]:
            raise SystemExit(f"cannot prepare the changes: {edit(image_of(now))[1]}; nothing was written")
    passed = False
    try:
        now = change("one block", one_block, now, drifting)
        now = change("one of each kind", one_of_each, now, drifting)
        passed = True
    except Exception as exc:  # whatever happened, the radio gets its first content back
        say("STOPPED:", type(exc).__name__, exc)
    finally:
        restored = put_back(original, drifting)
        say("PASS" if passed and restored else "NOT PASSED",
            "- first content restored" if restored else "- NOT RESTORED")


INFO: dict = {}

if __name__ == "__main__":
    {"read": read, "write": write}[sys.argv[1]](Path(sys.argv[2]))
