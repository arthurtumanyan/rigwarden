import socket
import time

import pytest

from rigwarden.wsjtx import MessageError, WsjtxListener, parse
from tests import wsjtx_packets as pk


def test_parse_heartbeat_status_decode_logged():
    assert parse(pk.heartbeat())["version"] == "2.7.0"
    st = parse(pk.status(transmitting=True))
    assert st["dial_hz"] == 14_074_000 and st["transmitting"] is True and st["tr_period"] == 15
    assert st["sub_mode"] is None and st["configuration"] == "Default"
    d = parse(pk.decode("CQ K1ABC FN42", snr=-7, df=900))
    assert d["message"] == "CQ K1ABC FN42" and d["snr"] == -7 and d["df_hz"] == 900
    assert abs(d["dt_s"] - 0.2) < 1e-9
    q = parse(pk.qso_logged())
    assert q["dx_call"] == "K1ABC" and q["tx_hz"] == 14_074_000 and q["my_grid"] == "FN31"


def test_trailing_fields_from_newer_versions_ignored():
    assert parse(pk.decode("CQ DX") + b"\x00\x00\x00\x07extra")["message"] == "CQ DX"


@pytest.mark.parametrize("data", [b"", b"\x00" * 12, pk.decode("CQ")[:-3], b"\xad\xbc\xcb\xda"])
def test_malformed_rejected(data):
    with pytest.raises(MessageError):
        parse(data)


def test_absurd_string_length_rejected():
    bad = pk.header(2) + b"\x01" + b"\x00" * 16 + b"\x00\x00\x04\xd2" + b"\x7f\xff\xff\xff"
    with pytest.raises(MessageError):
        parse(bad)


def test_listener_receives_and_counts_bad_datagrams():
    listener = WsjtxListener("127.0.0.1", 0)
    listener.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(pk.decode("CQ K1ABC FN42"), ("127.0.0.1", listener.port))
            s.sendto(b"junk", ("127.0.0.1", listener.port))
            s.sendto(pk.status(), ("127.0.0.1", listener.port))
        deadline = time.time() + 3
        while time.time() < deadline and listener.snapshot()["status"] is None:
            time.sleep(0.05)
        decodes = listener.recent_decodes(60)
        assert decodes and decodes[0]["untrusted"] is True
        snap = listener.snapshot()
        assert snap["bad_datagrams"] == 1 and snap["status"]["dial_hz"] == 14_074_000
    finally:
        listener.stop()


def test_listener_has_no_send_path():
    names = [n for n in dir(WsjtxListener) if not n.startswith("__")]
    assert not any(word in n.lower() for n in names for word in ("send", "reply", "transmit", "halt"))


def test_old_decodes_age_out():
    listener = WsjtxListener("127.0.0.1", 0)
    listener.ingest(pk.decode("CQ OLD"), received_at=1000.0)
    listener.ingest(pk.decode("CQ NEW"), received_at=1100.0)
    assert [d["message"] for d in listener.recent_decodes(60, now=1120.0)] == ["CQ NEW"]
