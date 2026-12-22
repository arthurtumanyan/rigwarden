"""Builds WSJT-X datagrams for tests, following the QDataStream layout."""

import struct

MAGIC = 0xADBCCBDA


def utf8(text):
    if text is None:
        return struct.pack(">I", 0xFFFFFFFF)
    raw = text.encode("utf-8")
    return struct.pack(">I", len(raw)) + raw


def header(kind, schema=2, ident="WSJT-X"):
    return struct.pack(">III", MAGIC, schema, kind) + utf8(ident)


def b(value):
    return struct.pack(">B", 1 if value else 0)


def heartbeat():
    return header(0) + struct.pack(">I", 3) + utf8("2.7.0") + utf8("abc")


def status(dial=14_074_000, transmitting=False):
    return (header(1) + struct.pack(">Q", dial) + utf8("FT8") + utf8("") + utf8("") + utf8("FT8")
            + b(False) + b(transmitting) + b(False) + struct.pack(">II", 1500, 1500)
            + utf8("W1AW") + utf8("FN31") + utf8("") + b(False) + utf8(None) + b(False)
            + struct.pack(">B", 0) + struct.pack(">II", 20, 15) + utf8("Default") + utf8(""))


def decode(message, snr=-10, df=1234, ms=3_600_000):
    return (header(2) + b(True) + struct.pack(">I", ms) + struct.pack(">i", snr)
            + struct.pack(">d", 0.2) + struct.pack(">I", df) + utf8("~") + utf8(message)
            + b(False) + b(False))


def qdatetime(jd=2461032, ms=3_600_000):
    return struct.pack(">qIB", jd, ms, 1)


def qso_logged():
    return (header(5) + qdatetime() + utf8("K1ABC") + utf8("FN42") + struct.pack(">Q", 14_074_000)
            + utf8("FT8") + utf8("-10") + utf8("-12") + utf8("50") + utf8("") + utf8("")
            + qdatetime() + utf8("") + utf8("W1AW") + utf8("FN31") + utf8("") + utf8(""))
