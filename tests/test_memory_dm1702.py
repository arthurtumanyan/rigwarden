import ctypes
import errno
import os
import tty
from dataclasses import replace

import pytest

from rigwarden.memory import protocols, usb
from rigwarden.memory.channel import Channel, ChannelError
from rigwarden.memory.definition import roundtrip
from rigwarden.memory.protocols import PrinterPort, ProtocolError, open_radio, protocol_for
from tests.radio_fakes import FakeDm1702
from tests.test_memory_definitions import DEFS

DM1702 = DEFS["baofeng-dm1702"]
BLOCKS = [b for b in DM1702.protocol["blocks"] if b is not None]
RECORDS, RECORDS_2, NAMES = 0x16, 0x17, 0x24


def protocol():
    return protocol_for(DM1702.protocol, DM1702.image_size, lambda seconds: None)


def channel(rx: str, tx: str, flags: int, rx_tone: str = "ffff", tx_tone: str = "ffff") -> bytes:
    """A channel record; frequencies and tones as the hex bytes in memory order."""
    data = bytearray(48)
    data[0:4], data[4:8], data[8] = bytes.fromhex(rx), bytes.fromhex(tx), flags
    data[0x13:0x15], data[0x15:0x17] = bytes.fromhex(rx_tone), bytes.fromhex(tx_tone)
    data[0x20:0x23] = b"\x0a\x0a\x51"
    return bytes(data)


def codeplug(count: int = 86) -> dict[int, bytes]:
    """The radio's blocks by ID, holding ``count`` channels."""
    blocks = {b: bytearray(0xFFF) + bytes([b]) for b in BLOCKS}
    blocks[RECORDS][0:2] = count.to_bytes(2, "little")
    records = {
        0: channel("00002416", "00002416", 0x21),                      # 162.400 receive only, wide, low
        1: channel("00258643", "00251043", 0x42),                      # DMR 438.625 / 431.025, high
        2: channel("00005014", "00005914", 0x03, "8508", "2380"),      # wide, high, 88.5 Hz / D023N
    }
    for index in range(3, 84):
        records[index] = channel("00005014", "00005014", 0x00)
    for index, data in records.items():
        blocks[RECORDS][0x10 + index * 48:0x40 + index * 48] = data
    blocks[RECORDS_2][0:48] = channel("01020304", "ffffffff", 0xFF)
    blocks[RECORDS_2][48:96] = channel("00000943", "00000943", 0x02)   # channel 86: 430.900
    for index, name in ((0, b"WX"), (1, b"DMR RPT"), (2, b"CLUB RPT"), (85, b"SSTV")):
        blocks[NAMES][index * 11:index * 11 + 11] = name.ljust(11, b"\0")
    return {b: bytes(data) for b, data in blocks.items()}


def radio(blocks=None, spread: int = 7, **kwargs) -> tuple[FakeDm1702, dict[int, int]]:
    """A radio with its blocks scattered over the codeplug area, and where each one is."""
    blocks = codeplug() if blocks is None else blocks
    places = {b: 0x003000 + (i * spread % 197) * 0x1000 for i, b in enumerate(blocks)}
    return FakeDm1702({places[b]: data for b, data in blocks.items()}, **kwargs), places


def test_blocks_are_found_by_their_id():
    port, places = radio()
    got = protocol().download(port)
    assert got.info == {"model": "DMR1702", "firmware": "V02.02.023", "absent_blocks": []}
    DM1702.check_image(got.image)
    for number, block in enumerate(DM1702.protocol["blocks"]):
        held = got.image[number * 0x1000:(number + 1) * 0x1000]
        assert held == (bytes(0x1000) if block is None else codeplug()[block])
    assert not port.session and port.writes == []
    other, elsewhere = radio(spread=11)
    assert elsewhere != places and protocol().download(other).image == got.image


def test_channels_decode():
    image = protocol().download(radio()[0]).image
    channels, problems = DM1702.channels(image)
    assert [p["number"] for p in problems] == [85]                     # its place is not certain
    assert len(channels) == 85
    by_number = {c.number: c for c in channels}
    assert by_number[1] == Channel(1, 162_400_000, "WX", "off", 0, "FM", power="Low")
    assert by_number[2] == Channel(2, 438_625_000, "DMR RPT", "-", 7_600_000, "DMR", power="High")
    assert by_number[3] == Channel(3, 145_000_000, "CLUB RPT", "+", 900_000, "FM", "D023N", "88.5", "High")
    assert by_number[86] == Channel(86, 430_900_000, "SSTV", mode="NFM", power="High")
    assert roundtrip(DM1702, image)["changed_offsets"] == []


def test_channel_places():
    start = DM1702.tables["record"].start
    assert [start(i) for i in (0, 83, 84, 85, 168, 169, 371)] == \
        [0x3010, 0x3FA0, 0xF000, 0xF030, 0xFFC0, 0x10000, 0x12600]
    last = DM1702.tables["name"].start(371) + 11
    assert last < 0x4FFF                                                # clear of the block ID


def test_edit_and_write():
    port, places = radio()
    proto = protocol()
    got = proto.download(port)
    edited = bytearray(got.image)
    old = DM1702.decode(edited, 3)
    DM1702.apply(edited, 3, replace(old, freq_hz=433_500_000, name="SIMPLEX", duplex="off", offset_hz=0,
                                    mode="NFM", tx_tone="107.2", rx_tone="D754R", power="Low"))
    DM1702.apply(edited, 2, replace(DM1702.decode(edited, 2), name="CLUB DMR"))
    result = proto.upload(port, got.image, bytes(edited), got.info)
    assert result == {"blocks_written": 2, "verified": True}
    record = port.flash[places[RECORDS] + 0x10 + 2 * 48:][:48]
    assert record == channel("00003543", "00003543", 0x20, "54c7", "7210")
    assert port.flash[places[NAMES] + 11:places[NAMES] + 33] == b"CLUB DMR\0\0\0SIMPLEX\0\0\0\0"
    written = {places[RECORDS] + a for a in range(0, 0x1000, 64)} | {places[NAMES] + a for a in range(0, 0x1000, 64)}
    assert set(port.writes) == written and len(port.writes) == 128
    assert not port.session
    again = proto.download(port)
    assert again.image == bytes(edited)


def test_dm1702s_uses_longer_frames():
    port, _ = radio(model="DM1702S", firmware="L02.02.001")
    proto = protocol()
    got = proto.download(port)
    edited = bytearray(got.image)
    DM1702.apply(edited, 86, replace(DM1702.decode(edited, 86), name="ISS"))
    assert proto.upload(port, got.image, bytes(edited), got.info)["verified"] is True
    assert len(port.writes) == 16


def test_channels_are_not_added_cleared_or_guessed():
    image = bytearray(protocol().download(radio()[0]).image)
    before = bytes(image)
    with pytest.raises(ChannelError, match="not added or cleared"):
        DM1702.apply(image, 1, None)
    with pytest.raises(ChannelError, match="not added or cleared"):
        DM1702.apply(image, 87, Channel(87, 145_500_000, "NEW", power="Low"))
    with pytest.raises(ChannelError, match="not certain"):
        DM1702.apply(image, 85, Channel(85, 145_500_000, "NEW", power="Low"))
    with pytest.raises(ChannelError, match="DMR channels need settings"):
        DM1702.apply(image, 1, Channel(1, 162_400_000, "WX", mode="DMR", power="Low"))
    assert image == before


def test_missing_and_repeated_blocks():
    blocks = codeplug()
    del blocks[0x40]                                                    # as on newer firmware
    got = protocol().download(radio(blocks, firmware="L05.00.05")[0])
    assert got.info["absent_blocks"] == [0x40]
    del blocks[NAMES]
    with pytest.raises(ProtocolError, match="no block 0x24"):
        protocol().download(radio(blocks)[0])
    port, places = radio()
    free = next(a for a in range(0x003000, 0x0C8000, 0x1000) if a not in places.values())
    port.flash[free + 0xFFF] = RECORDS
    with pytest.raises(ProtocolError, match="block 0x16 twice"):
        protocol().download(port)


def test_writes_are_refused():
    proto = protocol()

    def edited(image, name="NEW"):
        work = bytearray(image)
        DM1702.apply(work, 3, replace(DM1702.decode(work, 3), name=name))
        return bytes(work)

    port, places = radio(firmware="L05.00.05")
    got = proto.download(port)
    with pytest.raises(ProtocolError, match="not known to be safe"):
        proto.upload(port, got.image, edited(got.image), got.info)
    port, places = radio()
    got = proto.download(port)
    with pytest.raises(ProtocolError, match="backup came from"):
        proto.upload(port, got.image, edited(got.image), {**got.info, "firmware": "V02.02.014"})
    for offset in (0x2000, 0x5000, 0x3FFF):                             # calibration, settings, a block ID
        work = bytearray(got.image)
        work[offset] ^= 1
        with pytest.raises(ProtocolError, match="not allowed"):
            proto.upload(port, got.image, bytes(work), got.info)
    port.flash[places[NAMES] + 0x800] ^= 1                              # changed on the radio since the backup
    with pytest.raises(ProtocolError, match="no longer matches"):
        proto.upload(port, got.image, edited(got.image), got.info)
    assert port.writes == [] and not port.session
    port.flash[places[NAMES] + 0x800] ^= 1
    port.refuse_write_at = places[NAMES] + 0x40
    with pytest.raises(ProtocolError, match="may be partly written"):
        proto.upload(port, got.image, edited(got.image), got.info)


def test_refuses_other_radios_and_passwords():
    with pytest.raises(ProtocolError, match="identifies as"):
        protocol().download(radio(model="DMR1801")[0])
    port, _ = radio()
    port.password = True
    with pytest.raises(ProtocolError, match="programming password"):
        protocol().download(port)
    with pytest.raises(ProtocolError, match="expected 8 bytes, got 0"):
        silent, _ = radio()
        silent.write = lambda data: None
        protocol().download(silent)


def test_printer_port():
    radio_end, port_end = os.openpty()
    tty.setraw(port_end)
    port = PrinterPort(os.ttyname(port_end), 2.0)
    os.write(radio_end, b"abc")
    assert port.read(2) == b"ab" and port.read(1) == b"c"
    port.timeout = 0.05
    assert port.read(5) == b""
    port.write(b"PSEARCH")
    assert os.read(radio_end, 7) == b"PSEARCH"
    port.close()
    os.close(port_end)
    os.close(radio_end)
    with pytest.raises(ProtocolError, match="cannot open"):
        PrinterPort("/nonexistent/lp0", 1.0)


def test_open_radio_picks_the_port_kind(monkeypatch):
    monkeypatch.setattr(protocols, "PrinterPort", lambda path, timeout: ("printer", path, timeout))
    monkeypatch.setattr(protocols, "open_serial", lambda path, baud, timeout: ("serial", path, baud))
    assert open_radio("/dev/usb/lp0", 9600, 3.0) == ("printer", "/dev/usb/lp0", 3.0)
    assert open_radio("/dev/ttyUSB0", 9600, 3.0) == ("serial", "/dev/ttyUSB0", 9600)


def usb_device(tmp_path, monkeypatch, fake):
    """A radio in a made-up sysfs, answering bulk transfers in packets of 64 bytes."""
    device = tmp_path / "1-10.2"
    values = {"idVendor": "0483", "idProduct": "5780", "busnum": "1", "devnum": "10"}
    for name, direction, address in (("ep_01", "out", "01"), ("ep_82", "in", "82")):
        values |= {f"1-10.2:1.0/{name}/{key}": value for key, value in
                   (("direction", direction), ("bEndpointAddress", address), ("wMaxPacketSize", "0040"),
                    ("type", "Bulk"))}
    for name, value in values.items():
        (device / name).parent.mkdir(parents=True, exist_ok=True)
        (device / name).write_text(value + "\n")
    (tmp_path / "001").mkdir()
    (tmp_path / "001" / "010").touch()
    requests = []

    def ioctl(fd, request, argument):
        requests.append(request)
        if request != usb.BULK:
            return 0
        if argument.endpoint == 0x01:
            fake.write(ctypes.string_at(argument.data, argument.length))
            return argument.length
        packet = fake.read(min(argument.length, 64))
        if not packet:
            raise OSError(errno.ETIMEDOUT, "timed out")
        ctypes.memmove(argument.data, packet, len(packet))
        return len(packet)

    monkeypatch.setattr(usb, "DEVICES", tmp_path)
    monkeypatch.setattr(usb, "NODES", tmp_path)
    monkeypatch.setattr(usb.fcntl, "ioctl", ioctl)
    return requests


@pytest.mark.parametrize("model", ["DMR1702", "DM1702S"])
def test_raw_usb_reads_like_the_printer_device(tmp_path, monkeypatch, model):
    requests = usb_device(tmp_path, monkeypatch, radio(model=model)[0])
    port = open_radio("usb:0483:5780", 9600, 0.05)
    image = protocol().download(port).image
    port.close()
    assert image == protocol().download(radio(model=model)[0]).image
    assert (requests[0], requests[-1]) == (usb.CLAIM_INTERFACE, usb.RELEASE_INTERFACE)


def test_raw_usb_refusals(tmp_path, monkeypatch):
    usb_device(tmp_path, monkeypatch, radio()[0])
    port = open_radio("usb:0483:5780", 9600, 0.05)
    assert port.read(1) == b""

    def fails(code):
        def ioctl(fd, request, argument):
            raise OSError(code, os.strerror(code))
        monkeypatch.setattr(usb.fcntl, "ioctl", ioctl)

    fails(errno.ENODEV)
    with pytest.raises(ProtocolError, match="stopped answering"):
        port.read(1)
    with pytest.raises(ProtocolError, match="does not take data"):
        port.write(b"PSEARCH")
    port.close()   # the radio is gone, which is how a session ends
    fails(errno.EBUSY)
    with pytest.raises(ProtocolError, match="driver or another program holds it"):
        open_radio("usb:0483:5780", 9600, 1.0)
    with pytest.raises(ProtocolError, match="0 USB devices 0483:df11"):
        open_radio("usb:0483:df11", 9600, 1.0)
    (tmp_path / "001" / "010").unlink()
    with pytest.raises(ProtocolError, match="cannot open"):
        open_radio("usb:0483:5780", 9600, 1.0)
