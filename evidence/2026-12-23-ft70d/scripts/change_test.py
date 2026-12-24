"""FT-70D change test: backup, plan one change, operator code, write, read-back verify.
Steps that need the operator wait for a file in CTL (code.txt, go-write, go-verify, or abort)."""
import json, os, sys, time
from rigwarden.config import load_config
from rigwarden.memory.definition import load_definitions
from rigwarden.memory.programmer import Programmer
from rigwarden.memory.store import ImageStore

CTL = sys.argv[1]
CHANGE = {"number": 900, "freq_hz": 162_550_000, "name": "RWTEST"}

def say(*a): print(time.strftime("%T"), *a, flush=True)

def wait_for(name):
    say(f"WAITING for {name}")
    while True:
        if os.path.exists(os.path.join(CTL, "abort")):
            say("ABORTED, nothing more sent"); sys.exit(3)
        p = os.path.join(CTL, name)
        if os.path.exists(p):
            text = open(p).read().strip(); os.remove(p); return text
        time.sleep(0.5)

def one_port():
    e = [x for x in os.listdir("/dev/serial/by-id") if x.startswith("usb-26aa_001b")]
    if e != ["usb-26aa_001b_000000000000-if00"]:
        say("STOP: FT-70D by-id entries:", e); sys.exit(4)

cfg = load_config("~/rigwarden-ft70d-test/station.json")
prog = Programmer(cfg.rigs, load_definitions(cfg.radio_dirs), ImageStore(cfg.memory_path),
                  cfg.licence, cfg.station_max_power_w)
one_port(); say("BACKUP started: press BAND now")
b = prog.backup("ht"); say("backup", json.dumps(b))
plan = prog.plan("ht", [CHANGE], [], "")
say("plan", json.dumps(plan))
if not plan["writable"]:
    say("STOP: plan not writable"); sys.exit(5)
p, message = prog.write_request(plan["id"])
say("CONFIRM:\n" + message)
typed = wait_for("code.txt")
if not prog.confirmed(p, typed):
    prog.discard(p); say("STOP: wrong code, nothing written"); sys.exit(6)
wait_for("go-write")
one_port(); say("WRITE started")
r = prog.write(p); say("write", json.dumps(r))
wait_for("go-verify")
one_port(); say("VERIFY started: press BAND now")
v = prog.verify("ht", r["image"]); say("verify", json.dumps(v))
say("DONE matches=%s" % v["matches"])
