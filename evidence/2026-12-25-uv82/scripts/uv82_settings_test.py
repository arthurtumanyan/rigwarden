"""UV-82 settings test: python uv82_settings_test.py read|change|restore PORT FOLDER

read    two reads that must match, and every setting with its value; writes nothing
change  squelch one step up or down, and power-on text line 1 set to TEST
restore the first read written back byte for byte, over the blocks that differ
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import rigwarden
from rigwarden.config import MemoryLink
from rigwarden.licence import file_sha256, load_profile
from rigwarden.memory.definition import BUILTIN_DIR, load_definitions
from rigwarden.memory.programmer import Programmer
from rigwarden.memory.store import ImageStore

NAMES = {"squelch", "power_on_line_1"}
PAUSE = 5   # seconds the radio needs between two transfers


def main(step, port, folder, **port_args):
    folder = Path(folder)
    base_file = folder / "settings-base-id.txt"
    profile = Path(rigwarden.__file__).parent / "profiles/us-fcc-part97-extra-r2.json"
    link = MemoryLink("baofeng-uv-82", port, True, "???????")
    prog = Programmer([NS(id="uv82", memory=link)], load_definitions((BUILTIN_DIR,)),
                      ImageStore(folder / "store"), load_profile(profile, file_sha256(profile)), 5, **port_args)

    def differing(a, b):
        a, b = prog.store.load(a)[0], prog.store.load(b)[0]
        return {hex(i): f"{a[i]:02x} to {b[i]:02x}" for i in range(len(a)) if a[i] != b[i]}

    if step == "read":
        assert not base_file.exists(), "base already recorded: go on with change or restore"
        first = prog.backup("uv82")
        prog.sleep(PAUSE)
        second = prog.backup("uv82")
        print("backup:", first, flush=True)
        assert first["image"] == second["image"], "the two reads differ"
        assert first["info"]["firmware_supported"]
        for item in prog.settings(first["image"])["settings"]:
            print(item["name"], "stored " + item["stored"] if "stored" in item else json.dumps(item["value"]))
        base_file.write_text(first["image"])
    elif step == "change":
        base = base_file.read_text()
        assert prog.backup("uv82")["image"] == base, "the radio changed since the read step"
        held = {s["name"]: s["value"] for s in prog.settings(base)["settings"]}
        level = held["squelch"] - 1 if held["squelch"] else 1
        plan = prog.plan("uv82", [], [], "", {"squelch": level, "power_on_line_1": "TEST"})
        assert not plan["problems"] and not plan["changes"], plan
        assert {s["name"] for s in plan["settings"]} == NAMES, plan
        checked, text = prog.write_request(plan["id"])
        prog.sleep(PAUSE)
        print(text, prog.write(checked), sep="\n", flush=True)
        prog.sleep(PAUSE)
        result = prog.verify("uv82", checked.image)
        print("verify:", result, "changed bytes:", differing(base, result["backup"]), flush=True)
        assert result["matches"]
    else:
        base = base_file.read_text()
        held = prog.backup("uv82")
        print("before restore:", differing(base, held["image"]), flush=True)
        diff = prog.diff(base, held["image"])
        assert not diff["changes"] and {s["name"] for s in diff["settings"]}.issubset(NAMES), diff
        definition = prog.definitions[link.radio]
        protocol = prog._protocol(link, definition)
        prog.sleep(PAUSE)
        line = prog.open_port(link.port, protocol.baud, protocol.timeout)
        try:
            print(protocol.upload(line, prog.store.load(held["image"])[0], prog.store.load(base)[0], held["info"]))
        finally:
            line.close()
        prog.sleep(PAUSE)
        final = prog.backup("uv82")["image"]
        print("base", base, "final", final, "differing", differing(base, final))
        assert final == base
    print("STEP", step, "OK")


if __name__ == "__main__":
    main(*sys.argv[1:4])
