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


# Datagrams captured from WSJT-X, as published in the k0swe/wsjtx-go parser tests:
# a QSO Logged message and a Logged ADIF message.
CAPTURED_QSO_LOGGED = bytes.fromhex(
    "adbccbda00000002000000050000000657534a542d5800000000002586110277ac48010000000454335354000000"
    "044a4b373300000000006bf86e00000003465438000000022d33000000022d37000000013500000007436f6d6d65"
    "6e74000000034a6f6500000000002586110276c1e801000000055433535452000000054b3053574500000006444d"
    "37394c5600000002314200000002314400000003494f4e")
CAPTURED_LOGGED_ADIF = bytes.fromhex(
    "adbccbda000000020000000c0000000657534a542d580000015c0a3c616469665f7665723a353e332e312e300a3c"
    "70726f6772616d69643a363e57534a542d580a3c454f483e0a3c63616c6c3a343e54335354203c67726964737175"
    "6172653a343e4a4b3733203c6d6f64653a333e465438203c7273745f73656e743a323e2d38203c7273745f726376"
    "643a323e2d39203c71736f5f646174653a383e3230323031303330203c74696d655f6f6e3a363e31323038313620"
    "3c71736f5f646174655f6f66663a383e3230323031303330203c74696d655f6f66663a363e313230393136203c62"
    "616e643a333e34306d203c667265713a383e372e303735393530203c73746174696f6e5f63616c6c7369676e3a35"
    "3e4b30535745203c6d795f677269647371756172653a363e444d37394c56203c74785f7077723a313e35203c636f"
    "6d6d656e743a373e436f6d6d656e74203c6e616d653a343e4a657373203c6f70657261746f723a353e5433535452"
    "203c454f523e")


def qso_logged_contest(call, grid, exchange_sent, exchange_received, mode="FT8", hz=14_074_000):
    return (header(5) + qdatetime() + utf8(call) + utf8(grid) + struct.pack(">Q", hz)
            + utf8(mode) + utf8("-10") + utf8("-12") + utf8("50") + utf8("") + utf8("")
            + qdatetime() + utf8("") + utf8("EK6AA") + utf8("LN20") + utf8(exchange_sent)
            + utf8(exchange_received))
