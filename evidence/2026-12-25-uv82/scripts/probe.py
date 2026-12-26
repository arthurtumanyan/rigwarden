"""Read-only: when does the radio answer the 06 that ends a block read?"""
import os, struct, sys
from pathlib import Path
import logport
from rigwarden.memory.definition import BUILTIN_DIR, load_definitions
from rigwarden.memory.protocols import open_serial, protocol_for
PORT = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
ports = [p for p in os.listdir("/dev") if p.startswith(("ttyUSB", "ttyACM"))]
if len(ports) != 1 or os.path.realpath(PORT) != "/dev/" + ports[0]: sys.exit(f"STOP: ports {ports}")
logport.LOG = open(Path.home() / "uv82-test/run3/probe.log", "x"); logport.SLOW = True
d = load_definitions((BUILTIN_DIR,))["baofeng-uv-82"]
p = protocol_for(d.protocol, d.image_size)
port = logport.LoggedPort(open_serial(PORT, p.baud, p.timeout))
try:
    port.timeout = p.timeout
    print("ident", p.ident(port).hex())
    for addr in (0x1E80, 0x1EC0):
        port.write(struct.pack(">BHB", 0x53, addr, 0x40))
        first = port.read(1); lead = first == b"\x06"
        head = (b"" if lead else first) + port.read(4 if lead else 3)
        data = port.read(0x40)
        ok = head == struct.pack(">BHB", 0x58, addr, 0x40) and len(data) == 0x40
        print(f"{addr:#06x}: 06 before the header after this S: {lead}; header {head.hex()}; {len(data)} bytes")
        if not ok: raise RuntimeError(f"bad reply at {addr:#06x}")
        port.write(b"\x06")
        print(f"{addr:#06x}: unread bytes 1 s after the closing 06: {port.watch(1.0, 'after closing 06')}")
except Exception as exc:
    print(f"ERROR {type(exc).__name__}: {exc}"); sys.exitcode = 1; raise SystemExit(1)
finally:
    port.close()
