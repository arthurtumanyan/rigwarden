import socket
import threading

import pytest

from rigwarden.rigctl import (ALLOWED_COMMANDS, ForbiddenCommand, RigctlClient, RigEndpoint,
                               RigError)

KEYING_COMMANDS = ["set_ptt", "T", "send_morse", "b", "send_voice_mem", "vfo_op", "set_level",
                   "set_func", "set_split_vfo", "set_powerstat", "w", "send_cmd", "set_trn"]


def client(port, timeout=1.0):
    return RigctlClient(RigEndpoint("127.0.0.1", port, timeout))


def test_no_keying_command_on_allowlist():
    for name in KEYING_COMMANDS:
        assert name not in ALLOWED_COMMANDS


@pytest.mark.parametrize("name", KEYING_COMMANDS)
def test_keying_commands_refused_before_any_io(name):
    c = RigctlClient(RigEndpoint("127.0.0.1", 9))  # nothing listens on port 9
    with pytest.raises(ForbiddenCommand):
        c._call(name, "1")


@pytest.mark.parametrize("arg", ["14074000\nT 1", "14074000 ; T 1", "USB\\set_ptt", "", "a" * 40])
def test_argument_injection_refused(arg):
    c = RigctlClient(RigEndpoint("127.0.0.1", 9))
    with pytest.raises(ForbiddenCommand):
        c._call("set_freq", arg)


def test_remote_host_refused():
    with pytest.raises(ValueError):
        RigEndpoint("192.168.1.10", 4532)
    with pytest.raises(ValueError):
        RigEndpoint("rig.local", 4532)


def test_read_and_tune_dummy_rig(rigctld):
    c = client(rigctld["port"])
    c.set_freq(14_074_000)
    c.set_mode("PKTUSB", 3000)
    assert c.get_freq() == 14_074_000
    assert c.get_mode() == ("PKTUSB", 3000)
    assert c.get_vfo()
    assert c.get_ptt() == 0
    assert c.get_powerstat() == 1
    assert isinstance(c.get_level("STRENGTH"), float)


def test_dump_caps_reports_backend(rigctld):
    caps = client(rigctld["port"]).dump_caps()
    assert caps["model_name"] == "Dummy" and caps["mfg_name"] == "Hamlib"
    assert caps["can_set_frequency"] is True and "SWR" in caps["get_levels"]


def test_frequency_sweep_readback(rigctld):
    c = client(rigctld["port"])
    for f in (1_840_000, 3_573_000, 7_074_000, 10_136_000, 14_074_000, 18_100_000,
              21_074_000, 24_915_000, 28_074_000, 50_313_000, 144_174_000, 432_174_000):
        c.set_freq(f)
        assert c.get_freq() == f


def test_level_outside_read_list_refused(rigctld):
    with pytest.raises(ForbiddenCommand):
        client(rigctld["port"]).get_level("RFPOWER_SET")


def test_unknown_mode_refused():
    with pytest.raises(ForbiddenCommand):
        RigctlClient(RigEndpoint("127.0.0.1", 9)).set_mode("TUNE", 0)


def test_ptt_never_set_after_session(rigctld):
    c = client(rigctld["port"])
    for name in KEYING_COMMANDS:
        with pytest.raises(ForbiddenCommand):
            c._call(name, "1")
    assert c.get_ptt() == 0


def test_daemon_down_is_reported(rigctld):
    port = rigctld["port"]
    rigctld["proc"].terminate()
    rigctld["proc"].wait(timeout=5)
    with pytest.raises(RigError):
        client(port).get_freq()


class FakeRigctld:
    """Scripted rigctld stand-in for fault injection."""

    def __init__(self, handler):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.handler = handler
        self.lines = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                line = conn.makefile("rb").readline().decode().strip()
                self.lines.append(line)
                reply = self.handler(line)
                if reply is not None:
                    conn.sendall(reply.encode())

    def close(self):
        self.sock.close()


def test_silent_daemon_times_out():
    fake = FakeRigctld(lambda line: None)
    try:
        with pytest.raises(RigError):
            client(fake.port, timeout=0.3).get_freq()
    finally:
        fake.close()


def test_error_reply_raises():
    fake = FakeRigctld(lambda line: "get_freq:\nRPRT -5\n")
    try:
        with pytest.raises(RigError):
            client(fake.port).get_freq()
    finally:
        fake.close()


def test_closed_mid_reply_raises():
    fake = FakeRigctld(lambda line: "get_freq:\nFrequency: 1")
    try:
        with pytest.raises(RigError):
            client(fake.port).get_freq()
    finally:
        fake.close()


def test_only_extended_protocol_lines_sent():
    fake = FakeRigctld(lambda line: "get_freq:\nFrequency: 7074000\nRPRT 0\n")
    try:
        assert client(fake.port).get_freq() == 7_074_000
        assert fake.lines == ["+\\get_freq"]
    finally:
        fake.close()


def test_reconnects_after_daemon_drops_connection():
    # This stand-in closes the connection after every reply, as a restarted rigctld would.
    fake = FakeRigctld(lambda line: "get_freq:\nFrequency: 7074000\nRPRT 0\n")
    try:
        c = client(fake.port)
        assert [c.get_freq() for _ in range(5)] == [7_074_000] * 5
        assert fake.lines == ["+\\get_freq"] * 5
    finally:
        fake.close()


def test_many_rapid_calls_on_real_daemon(rigctld):
    c = client(rigctld["port"])
    for f in range(14_000_000, 14_000_000 + 300 * 100, 100):
        c.set_freq(f)
        assert c.get_freq() == f
