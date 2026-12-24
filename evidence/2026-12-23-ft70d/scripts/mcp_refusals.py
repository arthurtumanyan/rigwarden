"""HARDWARE-TESTS 15 through the MCP server: a licence-blocked plan, a wrong code and a declined
confirmation must write nothing; a backup before and after must be identical.
Radio steps wait for go-backup files in CTL."""
import asyncio, json, os, sys, time
import mcp.types as types
from mcp import Client, StdioServerParameters

CTL = sys.argv[1]
ANSWERS = []          # what the operator does at each confirmation, in order
def say(*a): print(time.strftime("%T"), *a, flush=True)

async def wait_for(name):
    say(f"WAITING for {name}")
    while not os.path.exists(os.path.join(CTL, name)):
        await asyncio.sleep(0.5)
    os.remove(os.path.join(CTL, name))

async def elicit(context, params):
    answer = ANSWERS.pop(0)
    say(f"ELICITATION (answering {answer}):\n" + params.message)
    if answer == "decline":
        return types.ElicitResult(action="decline")
    return types.ElicitResult(action="accept", content={"code": answer})

async def call(client, name, args):
    r = await client.call_tool(name, args)
    text = r.content[0].text if r.content else ""
    say(f"{name} {'ERROR' if r.is_error else 'ok'}: {text[:600]}")
    return r.is_error, (text if r.is_error else json.loads(text))

async def main():
    params = StdioServerParameters(command="~/rigwarden/.venv/bin/python",
                                   args=["-m", "rigwarden", "serve", "~/rigwarden-ft70d-test/station.json"])
    async with Client(params, elicitation_callback=elicit) as client:
        await wait_for("go-backup1"); say("BACKUP 1 started: press BAND now")
        err, b1 = await call(client, "memory_backup", {"rig_id": "ht"})
        if err: return
        results = {}
        # 1. transmit outside the licence profile: refused before the operator is asked
        err, plan = await call(client, "memory_plan", {"rig_id": "ht", "changes": [
            {"number": 900, "freq_hz": 145_500_000, "name": "TXTEST"}]})
        results["licence_plan_blocked"] = not plan["writable"]
        err, out = await call(client, "memory_write", {"plan_id": plan["id"]})
        results["licence_write_refused"] = err and "has problems" in out
        # 2. wrong code
        err, plan = await call(client, "memory_plan", {"rig_id": "ht", "changes": [
            {"number": 900, "freq_hz": 162_550_000, "name": "RWTEST"}]})
        ANSWERS.append("0000")
        err, out = await call(client, "memory_write", {"plan_id": plan["id"]})
        results["wrong_code_refused"] = err and "did not confirm" in out
        err, out = await call(client, "memory_write", {"plan_id": plan["id"]})
        results["plan_discarded_after_wrong_code"] = err and "no plan" in out
        # 3. declined
        err, plan = await call(client, "memory_plan", {"rig_id": "ht", "changes": [
            {"number": 900, "freq_hz": 162_550_000, "name": "RWTEST"}]})
        ANSWERS.append("decline")
        err, out = await call(client, "memory_write", {"plan_id": plan["id"]})
        results["decline_refused"] = err and "did not confirm" in out
        say("RESULTS " + json.dumps(results))
        await wait_for("go-backup2"); say("BACKUP 2 started: press BAND now")
        err, b2 = await call(client, "memory_backup", {"rig_id": "ht"})
        if err: return
        results["radio_unchanged"] = b1["image"] == b2["image"]
        say("DONE " + json.dumps(results))

asyncio.run(main())
