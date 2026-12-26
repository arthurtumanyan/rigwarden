"""UV-82 write test: channel 127 is added, read back, cleared and compared.
usage: write_test.py add|clear [--sim STATE.img]"""
import json, os, struct, sys, time
import logport
from pathlib import Path
from types import SimpleNamespace
from rigwarden import licence
from rigwarden.config import MemoryLink
from rigwarden.memory.definition import load_definitions
from rigwarden.memory.definition import BUILTIN_DIR as RADIO_DIR
from rigwarden.memory.programmer import Programmer
from rigwarden.memory.protocols import open_serial
from rigwarden.memory.store import ImageStore, strip_chirp_metadata

HERE = Path.home() / "uv82-test/run3"
PORT = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
RIG, CH, SIZE = "uv82", 127, 6472
stage = sys.argv[1]
sim = Path(sys.argv[3]) if len(sys.argv) > 3 else None
root = HERE / ("sim" if sim else "store")
state_file = root / "state.json"

def stop(text):
    print("STOP:", text); sys.exit(1)

def need(ok, text):
    if not ok: stop(text)
    print("ok:", text)

class Sim:
    """A simulated radio over a saved image."""
    def __init__(self, *_):
        self.mem = bytearray(sim.read_bytes()[:SIZE]); self.out = b""; self.n = 0; self.timeout = 1
    def off(self, a): return a + 8 if a < 0x1800 else 8 + 0x1800 + a - 0x1EC0
    def write(self, d):
        if self.n < 7:
            self.n += len(d); self.out += b"\x06" if self.n == 7 else b""; return
        if d == b"\x02": self.out += bytes(self.mem[:8]); return
        if d == b"\x06": self.out += b"\x06"; self.acks = getattr(self, "acks", 0) + 1; return
        op, a, n = struct.unpack(">BHB", d[:4])
        if op == 0x53:
            body = b"\xff" * n if a == 0x1E80 else bytes(self.mem[self.off(a):self.off(a) + n])
            self.out += struct.pack(">BHB", 0x58, a, n) + body
        else:
            self.mem[self.off(a):self.off(a) + n] = d[4:]; sim.write_bytes(self.mem); self.out += b"\x06"
    def read(self, n):
        r, self.out = self.out[:n], self.out[n:]; return r
    def close(self): pass
    in_waiting = property(lambda self: len(self.out))

if not sim:
    ports = [p for p in os.listdir("/dev") if p.startswith(("ttyUSB", "ttyACM"))]
    need(len(ports) == 1 and os.path.realpath(PORT) == "/dev/" + ports[0], f"only serial port is the CH340: {ports}")
prof = Path(licence.__file__).parent / "profiles/us-fcc-part97-extra-r2.json"
store = ImageStore(root)
prog = Programmer([SimpleNamespace(id=RIG, memory=MemoryLink("baofeng-uv-82", PORT, True, "???????"))],
                  load_definitions((RADIO_DIR,)), store, licence.load_profile(prof, licence.file_sha256(prof)), 5.0,
                  **({"open_port": lambda *a: logport.LoggedPort(Sim()), "sleep": lambda s: None} if sim else {"open_port": lambda *a: logport.LoggedPort(open_serial(*a))}))
SLOT = set(range(8 + CH * 16, 24 + CH * 16)) | set(range(4104 + CH * 16, 4120 + CH * 16))

root.mkdir(parents=True, exist_ok=True); logport.LOG = open(root / f"{stage}-serial.log", "x")
def pause(): time.sleep(0 if sim else 3)
def backup(tag):
    r = prog.backup(RIG); print(tag, json.dumps(r)); pause(); return r
def offsets(a, b): return [i for i in range(max(len(a), len(b))) if a[i:i+1] != b[i:i+1]]
def image(i): return store.load(i)[0]
def write_and_verify(plan):
    print("plan", json.dumps({**plan, "warnings": f"{len(plan['warnings'])} about unchanged channels"}))
    need([c["number"] for c in plan["changes"]] == [CH] and not plan["problems"], "127 is the only change, no problems")
    need(set(offsets(image(plan["base"]), image(plan["image"]))) <= SLOT, "changed bytes are all in slot 127")
    p, text = prog.write_request(plan["id"]); print(text)
    print("WRITING", time.strftime("%T"), flush=True)
    logport.SLOW = True; logport.note("### UPLOAD")
    try: result = prog.write(p)
    finally: logport.SLOW = False; logport.note("### UPLOAD END")
    print("write", json.dumps(result), flush=True); pause()
    v = prog.verify(RIG, plan["image"]); print("verify", json.dumps(v)); pause()
    need(v["matches"], "read-back matches the plan image")

try:
    if stage == "add":
        need(not state_file.exists(), "no earlier run recorded")
        a, b = backup("backup 1"), backup("backup 2")
        need(a["image"] == b["image"] and image(a["image"]) == image(b["image"]), "both backups identical")
        nums = [c["number"] for c in prog.channels(a["image"])["channels"]]
        need(len(nums) == 21 and CH not in nums and not a["undecodable"], "21 channels used, 127 empty")
        need(a["info"]["firmware_supported"] is True, "firmware_supported is true")
        state_file.write_text(json.dumps({"base": a["image"]})); print("base", a["image"])
        write_and_verify(prog.plan(RIG, [{"number": CH, "freq_hz": 145500000, "duplex": "off", "name": "Test",
                                          "power": "Low"}], [], ""))
    else:
        base = json.loads(state_file.read_text())["base"]
        cur = backup("backup 3")
        d = prog.diff(base, cur["image"]); print("diff from base", json.dumps(d))
        need([c["number"] for c in d["changes"]] == [CH], "127 is the only channel that differs from the base")
        need(set(offsets(image(base), image(cur["image"]))) <= SLOT, "no byte outside slot 127 differs from the base")
        write_and_verify(prog.plan(RIG, [], [CH], ""))
        final = image(store.latest_backup(RIG)); (root / "final.img").write_bytes(final)
        def show(t, x, y):
            o = offsets(x, y); print(t, f"{len(o)} bytes differ", [f"{i:#06x}: {x[i]:02x}->{y[i]:02x}" for i in o])
        print("final id", store.latest_backup(RIG), "base id", base, "byte-identical:", final == image(base))
        show("base -> final:", image(base), final)
        show("uv82-a.img -> final:", (Path.home() / "uv82-test/uv82-a.img").read_bytes()[:SIZE], final)
        print("channel 127:", prog.channels(store.latest_backup(RIG), CH, CH)["channels"] or "empty")
    print("STAGE DONE", stage)
except Exception as exc:
    print(f"ERROR {type(exc).__name__}: {exc}"); sys.exit(1)
