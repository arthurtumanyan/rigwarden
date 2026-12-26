"""Firmware test of a UV-K6 through the MCP tools.
usage, from the repository: station_test.py backup | listen | flash NEW WAY_BACK | after | restore IMAGE"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
import mcp.types as types
from mcp import Client

from rigwarden.config import load_config
from rigwarden.licence import file_sha256
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener

HERE = Path(__file__).resolve().parent
PORT = "/dev/serial/by-path/pci-0000:00:14.0-usb-0:10.2:1.0-port0"
config = HERE / "station.json"
config.write_text(json.dumps({
    "callsign": "N0CALL", "grid": "AA00aa", "station_max_power_w": 10,
    "licence": {"profile": "profile.json", "sha256": file_sha256(HERE / "profile.json")},
    "rigs": [{"id": "k6", "memory": {"radio": "quansheng-uv-k5", "port": PORT, "write": True, "flash": True, "remote": True}}],
    "wsjtx": {"host": "127.0.0.1", "port": 0}, "firmware_dir": "firmware", "data_dir": str(HERE / "data")}))
(HERE / "data").mkdir(exist_ok=True)
server = build_server(Station(load_config(config), WsjtxListener("127.0.0.1", 0)))


def say(text):
    print(time.strftime("[%H:%M:%S]"), text, flush=True)


async def answer(context, params):
    say("asked: " + params.message)
    code = re.search(r"Type (\w+) to write", params.message).group(1)
    return types.ElicitResult(action="accept", content={"code": code})


def call(tool, **args):
    async def go():
        async with Client(server, elicitation_callback=answer) as client:
            return await client.call_tool(tool, args)
    result = asyncio.run(go())
    text = result.content[0].text
    if result.is_error:
        say(f"{tool}: REFUSED OR FAILED: {text}")
        sys.exit(1)
    return json.loads(text)


def short(diff):
    return {"channels": [(c["number"], c["change"], c["fields"]) for c in diff["changes"]],
            "settings": [s["name"] for s in diff["settings"]]}


what = sys.argv[1]
if what == "backup":
    a, b = call("memory_backup", rig_id="k6"), call("memory_backup", rig_id="k6")
    say(f"backups {a['image']} and {b['image']}, same: {a['image'] == b['image']}; {a['info']}, {a['used_channels']} channels")
    for file in call("firmware_files")["files"]:
        say(f"file {file}")
elif what == "listen":
    say(call("firmware_listen", rig_id="k6"))
elif what == "flash":
    plan = call("firmware_plan", rig_id="k6", file=sys.argv[2], way_back=sys.argv[3])
    say(f"plan {plan}")
    say(call("firmware_write", plan_id=plan["id"]))
elif what == "after":
    first = call("memory_backups", rig_id="k6")
    now = call("memory_backup", rig_id="k6")
    say(f"now {now['image']}, {now['info']}, {now['used_channels']} channels")
    images = HERE / "data/memory/images"
    a, b = (images / f"{i}.img" for i in (sys.argv[2], now["image"]))
    x, y = a.read_bytes(), b.read_bytes()
    differ = [i for i in range(len(x)) if x[i] != y[i]]
    say(f"{len(differ)} bytes differ from {sys.argv[2]}: {[hex(i) for i in differ[:60]]}; in the calibration "
        f"(0x1e00-0x1fff): {sum(i >= 0x1E00 for i in differ)}")
    say(short(call("memory_diff", image_a=sys.argv[2], image_b=now["image"])))
elif what == "restore":
    plan = call("memory_plan", rig_id="k6", restore=sys.argv[2])
    say(f"restore plan: writable {plan['writable']}, {len(plan['changes'])} channels, {len(plan['settings'])} settings, "
        f"problems {plan['problems']}")
    say(call("memory_write", plan_id=plan["id"]))
elif what == "remote":
    def view(title, result, lines=32):
        say(title + ": " + json.dumps({k: v for k, v in result.items() if k not in ("picture", "rig")}))
        for line in result.get("picture", [])[:lines]:
            print("  |" + line)
    view("EXIT twice", call("remote_press", rig_id="k6", keys=["EXIT", "EXIT"]))
    view("status", call("remote_status", rig_id="k6"), 0)
    view("tune 145.500", call("remote_tune", rig_id="k6", freq_hz=145500000))
    view("sweep 144-146", call("remote_sweep", rig_id="k6", start_hz=144000000, stop_hz=146000000, strongest=4))
    view("sweep 430-440", call("remote_sweep", rig_id="k6", start_hz=430000000, stop_hz=440000000, step_hz=25000, strongest=4))
    view("scan on (STAR held)", call("remote_press", rig_id="k6", keys=["STAR"], hold_s=1))
    time.sleep(3)
    view("three seconds later", call("remote_status", rig_id="k6"))
    view("EXIT", call("remote_press", rig_id="k6", keys=["EXIT"]))
