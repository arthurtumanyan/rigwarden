import socket
import time
from pathlib import Path

import pytest

from rigwarden.n1mm import MessageError, N1mmListener, parse

CONTACTINFO = (Path(__file__).resolve().parent / "data" / "n1mm-contactinfo.xml").read_bytes()

DELETE = (b'<?xml version="1.0" encoding="utf-8"?>\r\n<contactdelete>\r\n\t<app>N1MM</app>\r\n'
          b'\t<timestamp>2026-05-30 14:05:31</timestamp>\r\n\t<mycall>EK6AA</mycall>\r\n'
          b'\t<band>14</band>\r\n\t<call>K1ABC</call>\r\n\t<contestnr>7</contestnr>\r\n'
          b'\t<StationName>SHACK-PC</StationName>\r\n'
          b'\t<ID>4f2a0c6e9b8d4e1fa7c3d5b6e8f90123</ID>\r\n</contactdelete>')

RADIO = b'<?xml version="1.0" encoding="utf-8"?><RadioInfo><Freq>1402547</Freq></RadioInfo>'


def test_parse_contactinfo():
    kind, fields = parse(CONTACTINFO)
    assert kind == "contactinfo"
    assert fields["call"] == "K1ABC" and fields["txfreq"] == "1402547" and fields["sntnr"] == "12"
    assert fields["isoriginal"] == "True" and fields["id"] == "4f2a0c6e9b8d4e1fa7c3d5b6e8f90123"


def test_parse_delete_and_other_documents():
    kind, fields = parse(DELETE)
    assert kind == "contactdelete" and fields["call"] == "K1ABC"
    assert parse(RADIO) is None


@pytest.mark.parametrize("data", [
    b"not xml", b"<contactinfo><call>K1ABC</contactinfo>",
    b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><contactinfo><call>&a;</call></contactinfo>',
    b"<contactinfo><call><b>K1ABC</b></call></contactinfo>",
    b"<contactinfo>" + b"x" * 70000 + b"</contactinfo>",
])
def test_malformed_refused(data):
    with pytest.raises(MessageError):
        parse(data)


def test_listener_receives_and_counts():
    got = []
    listener = N1mmListener("127.0.0.1", 0, on_contact=lambda kind, fields: got.append((kind, fields)))
    listener.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for data in (CONTACTINFO, RADIO, b"junk", DELETE):
                s.sendto(data, ("127.0.0.1", listener.port))
        deadline = time.time() + 3
        while time.time() < deadline and len(got) < 2:
            time.sleep(0.05)
    finally:
        listener.stop()
    assert [kind for kind, _ in got] == ["contactinfo", "contactdelete"]
    snap = listener.snapshot()
    assert (snap["contacts"], snap["other_documents"], snap["bad_datagrams"]) == (2, 1, 1)


def test_off_loopback_needs_and_enforces_sender_list():
    with pytest.raises(ValueError):
        N1mmListener("0.0.0.0", 0)
    got = []
    listener = N1mmListener("0.0.0.0", 0, senders=("192.168.1.20",),
                            on_contact=lambda kind, fields: got.append(kind))
    listener.ingest(CONTACTINFO, "192.168.1.99", time.time())
    listener.ingest(CONTACTINFO, "192.168.1.20", time.time())
    assert got == ["contactinfo"] and listener.snapshot()["refused_senders"] == 1


def test_listener_has_no_send_path():
    names = [n for n in dir(N1mmListener) if not n.startswith("__")]
    assert not any(word in n.lower() for n in names for word in ("send", "reply", "transmit", "freq"))
