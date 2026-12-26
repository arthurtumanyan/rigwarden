"""Wait until the radio answers a hello, then run the after step. usage: when_normal.py FIRST_IMAGE"""
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, ".")
from rigwarden.memory.definition import BUILTIN_DIR, load_definitions
from rigwarden.memory.protocols import ProtocolError, open_serial, protocol_for
d = load_definitions((BUILTIN_DIR,))["quansheng-uv-k5"]
end = time.monotonic() + 2700
while time.monotonic() < end:
    try:
        port = open_serial("/dev/serial/by-path/pci-0000:00:14.0-usb-0:10.2:1.0-port0", 38400, 0.5)
        try:
            port.reset_input_buffer()
            port.timeout = 0.5
            name = protocol_for(d.protocol, d.image_size).hello(port)
        finally:
            port.close()
        print(time.strftime("[%H:%M:%S]"), "answered:", name, flush=True)
        time.sleep(5)
        run = subprocess.run([sys.executable, "-u", str(Path(__file__).with_name("station_test.py")), "after", sys.argv[1]])
        if run.returncode == 0:
            sys.exit(0)
    except (ProtocolError, OSError):
        pass
    time.sleep(3)
sys.exit("no answer in 45 minutes")
