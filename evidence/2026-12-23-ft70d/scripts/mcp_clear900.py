"""Clear channel 900 on the FT-70D through the rigwarden MCP server over stdio, as an MCP client would.
Operator steps wait for a file in CTL: go-backup, code.txt, go-write, go-verify (or abort)."""
import asyncio, json, os, sys, time
import mcp.types as types
from mcp import Client, StdioServerParameters

CTL = sys.argv[1]
def say(*a): print(time.strftime("%T"), *a, flush=True)

async def wait_for(name):
    say(f"WAITING for {name}")
    while True:
        if os.path.exists(os.path.join(CTL, "abort")):
            say("ABORTED"); raise SystemExit(3)
        p = os.path.join(CTL, name)
        if os.path.exists(p):
            text = open(p).read().strip(); os.remove(p); return text
        await asyncio.sleep(0.5)

async def elicit(context, params):
    say("ELICITATION from server:\n" + params.message)
    typed = await wait_for("code.txt")
    if typed.lower() == "decline":
        return types.ElicitResult(action="decline")
    await wait_for("go-write")
    say("WRITE starting")
    return types.ElicitResult(action="accept", content={"code": typed})

async def call(client, name, args):
    r = await client.call_tool(name, args)
    text = r.content[0].text if r.content else ""
    say(f"{name} {'ERROR' if r.is_error else 'ok'}: {text}")
    if r.is_error:
        raise SystemExit(5)
    return json.loads(text)

async def main():
    params = StdioServerParameters(command="~/rigwarden/.venv/bin/python",
                                   args=["-m", "rigwarden", "serve", "~/rigwarden-ft70d-test/station.json"])
    async with Client(params, elicitation_callback=elicit) as client:
        tools = sorted(t.name for t in (await client.list_tools()).tools if t.name.startswith("memory_"))
        say("server memory tools:", tools)
        await wait_for("go-backup"); say("BACKUP started: press BAND now")
        b = await call(client, "memory_backup", {"rig_id": "ht"})
        ch = await call(client, "memory_channels", {"image_id": b["image"]})
        plan = await call(client, "memory_plan", {"rig_id": "ht", "clear": [900]})
        if not plan["writable"]:
            say("STOP: plan not writable"); return
        w = await call(client, "memory_write", {"plan_id": plan["id"]})
        await wait_for("go-verify"); say("VERIFY started: press BAND now")
        v = await call(client, "memory_verify", {"rig_id": "ht", "image_id": w["image"]})
        d = await call(client, "memory_diff", {"image_a": b["image"], "image_b": v["backup"]})
        say("DONE matches=%s" % v["matches"])

asyncio.run(main())
