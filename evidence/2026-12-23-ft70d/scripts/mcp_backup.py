"""One memory_backup through the MCP server, compared with an expected image id; waits for CTL/go-backup."""
import asyncio, json, os, sys, time
from mcp import Client, StdioServerParameters
CTL, EXPECT = sys.argv[1], sys.argv[2]
def say(*a): print(time.strftime("%T"), *a, flush=True)
async def main():
    params = StdioServerParameters(command="~/rigwarden/.venv/bin/python",
                                   args=["-m", "rigwarden", "serve", "~/rigwarden-ft70d-test/station.json"])
    async with Client(params) as client:
        say("WAITING for go-backup")
        while not os.path.exists(os.path.join(CTL, "go-backup")):
            await asyncio.sleep(0.5)
        os.remove(os.path.join(CTL, "go-backup")); say("BACKUP started: press BAND now")
        r = await client.call_tool("memory_backup", {"rig_id": "ht"})
        text = r.content[0].text
        say(("ERROR: " if r.is_error else "ok: ") + text)
        if not r.is_error:
            say("DONE radio_unchanged=%s" % (json.loads(text)["image"] == EXPECT))
asyncio.run(main())
