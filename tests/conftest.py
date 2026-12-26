import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from rigwarden.licence import file_sha256

PROFILES = Path(__file__).resolve().parent.parent / "rigwarden" / "profiles"
US_PROFILE = PROFILES / "us-fcc-part97-extra-r2.json"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port: int, timeout_s: float = 5.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"port {port} never opened")


@pytest.fixture
def rigctld():
    """A real Hamlib rigctld running the dummy rig (model 1) with PTT readable."""
    if shutil.which("rigctld") is None:
        pytest.skip("rigctld not installed")
    port = free_port()
    proc = subprocess.Popen(["rigctld", "-m", "1", "-P", "RIG", "-T", "127.0.0.1", "-t", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_port(port)
        yield {"port": port, "proc": proc}
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture
def station_config(tmp_path, rigctld):
    profile = tmp_path / "profile.json"
    profile.write_bytes(US_PROFILE.read_bytes())
    config = {
        "callsign": "W1AW",
        "grid": "FN31pr",
        "licence": {"profile": "profile.json", "sha256": file_sha256(profile)},
        "station_max_power_w": 100,
        "rigs": [
            {"id": "hf", "rigctld": {"host": "127.0.0.1", "port": rigctld["port"]}},
            {"id": "ht", "known_radio": "yaesu-ft70d"},
        ],
        "wsjtx": {"host": "127.0.0.1", "port": 0},
    }
    path = tmp_path / "station.json"
    path.write_text(json.dumps(config))
    return path


@pytest.fixture(autouse=True)
def short_listening(monkeypatch):
    """The simulated bootloader answers at once, so that a hundredth of the time is enough."""
    from rigwarden.memory.firmware import Bootloader
    monkeypatch.setattr(Bootloader, "TUNE_S", 0.02)
    monkeypatch.setattr(Bootloader, "PROBE_S", 0.02)
    from rigwarden.dock import Dock
    monkeypatch.setattr(Dock, "LISTEN_S", 0.02)
