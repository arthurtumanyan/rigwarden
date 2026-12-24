"""HARDWARE-TESTS 14 refusals without the radio: today's real backup with channel 1 put in a bank
(and, separately, made the priority channel) is stored as the rig's latest backup, then memory_plan
is asked through the MCP server to clear channel 1. The rig has write false and no real port."""
import asyncio, json, time
from mcp import Client, StdioServerParameters
from rigwarden.memory.store import ImageStore
from rigwarden.memory.definition import load_definitions, BUILTIN_DIR

real = open("~/rigwarden-ft70d-test/data/memory/images/9f332a7efb14.img", "rb").read()
d = load_definitions((BUILTIN_DIR,))["yaesu-ft70d"]
store = ImageStore("~/rigwarden-ft70d-test/offline/memory")

def variant(name, edit):
    img = bytearray(real); edit(img); d.apply_checksums(img)
    meta = store.save(bytes(img), {"radio": d.id, "rig": "ht", "source": "radio", "note": name})
    return meta["id"]

def in_bank(img): img[5450:5452] = (0).to_bytes(2, "big")         # first bank slot -> channel index 0 (ch 1)
def priority(img): img[1484:1486] = (0).to_bytes(2, "big")         # priority channel -> index 0 (ch 1)

async def plan_clear(client, image_id, label):
    store.record("backup", "ht", image_id)
    r = await client.call_tool("memory_plan", {"rig_id": "ht", "clear": [1]})
    out = json.loads(r.content[0].text)
    print(label, "writable:", out["writable"], "problems:", out["problems"], flush=True)
    return out

async def main():
    params = StdioServerParameters(command="~/rigwarden/.venv/bin/python",
                                   args=["-m", "rigwarden", "serve", "~/rigwarden-ft70d-test/offline/station.json"])
    async with Client(params) as client:
        a = await plan_clear(client, variant("as read", lambda i: None), "unchanged backup:")
        b = await plan_clear(client, variant("in bank", in_bank), "channel 1 in a bank:")
        c = await plan_clear(client, variant("priority", priority), "channel 1 is priority:")
        ok = a["writable"] and not b["writable"] and not c["writable"]
        print("RESULT", "pass" if ok else "FAIL")
asyncio.run(main())
