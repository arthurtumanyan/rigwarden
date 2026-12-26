"""Wait for update mode with a known bootloader and a steady signal, then run the flash step. Sends nothing itself.
usage, from the repository: when_ready.py NEW WAY_BACK"""
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, ".")
from rigwarden.memory.firmware import BOOTLOADERS, Bootloader
from rigwarden.memory.protocols import ProtocolError, open_serial
PORT = "/dev/serial/by-path/pci-0000:00:14.0-usb-0:10.2:1.0-port0"
end = time.monotonic() + 2700
steady = False
while not steady and time.monotonic() < end:
    try:
        port = open_serial(PORT, 38400, 0.1)
        try:
            radio = Bootloader(port)
            version = radio.connect(60)
            print(time.strftime("[%H:%M:%S]"), "update mode, bootloader", version, "speed", port.baudrate, flush=True)
            if version not in BOOTLOADERS:
                sys.exit("not a known bootloader; nothing is sent")
            began = last = time.monotonic()
            while time.monotonic() - began < 10 and time.monotonic() - last < 1:
                if radio._receive(1):
                    last = time.monotonic()
            steady = time.monotonic() - began >= 10
            print(time.strftime("[%H:%M:%S]"), "steady for 10 s" if steady else "signal lost; waiting again", flush=True)
        finally:
            port.close()
    except (ProtocolError, OSError):
        time.sleep(1)
if not steady:
    sys.exit("not heard in 45 minutes; nothing was sent")
sys.exit(subprocess.run([sys.executable, "-u", str(Path(__file__).with_name("station_test.py")), "flash",
                         *sys.argv[1:]]).returncode)
