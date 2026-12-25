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
CONFIG, ZONES, CONTACT_INDEX, GROUPS, MESSAGES, SCAN = 4, 69, 11, 17, 10, 19
CONTACT_OF_CHANNEL, CONTACTS, VFOS = 39, 40, 35


def protocol():
    return protocol_for(DM1702.protocol, DM1702.image_size, lambda seconds: None)


def channel(rx: str, tx: str, flags: int, rx_tone: str = "ffff", tx_tone: str = "ffff") -> bytes:
    """A channel record; frequencies and tones as the hex bytes in memory order."""
    data = bytearray(48)
    data[0:4], data[4:8], data[8] = bytes.fromhex(rx), bytes.fromhex(tx), flags
    data[0x13:0x15], data[0x15:0x17] = bytes.fromhex(rx_tone), bytes.fromhex(tx_tone)
    data[0x20:0x23] = b"\x0a\x0a\x51"
    return bytes(data)


def zone(name: str, channels: tuple[int, ...], count: int) -> bytes:
    """A zone with the 16 bytes before it, the first of which counts the zones."""
    members = bytes([len(channels)]) + b"".join(n.to_bytes(2, "little") for n in channels).ljust(128, b"\0")
    return bytes([count]) + bytes(15) + name.encode().ljust(16, b"\0") + 2 * members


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
    config = blocks[CONFIG]
    config[0:16] = bytes.fromhex("01320c64000000400000004702070500")
    config[0x30:0x34], config[0x70:0x76], config[0x200] = b"\1\0\0\0", bytes.fromhex("020a061e000a"), 1
    config[0x180:0x187], config[0x1C0:0x1C5] = b"BAOFENG", b"HELLO"
    blocks[ZONES][0:0x122] = zone("ZONE 1", (1, 2, 3), 2)
    blocks[ZONES][0x122:0x234] = zone("ZONE 2", (1,), 0)[16:]
    contacts = [(b"WORLD", 91, 4), (b"CQ", 9, 4), (b"FRIEND", 2830001, 3), (b"ALL", 16777215, 5)]
    meta = blocks[CONTACT_INDEX]
    meta[0:5] = bytes([4, 0, 2, 0, 1])
    meta[0x10:0x74] = b"\xf0" + b"\xff" * 99
    for at, order in ((0x100, (0x5004, 0x4002, 0x3003, 0x4001)), (0x740, (0x4002, 0x4001, 0x3003, 0x5004))):
        meta[at:at + 1600] = b"".join(n.to_bytes(2, "little") for n in order + (0xF000,) * 796)
    for index, (name, number, kind) in enumerate(contacts):
        blocks[CONTACTS][index * 24:index * 24 + 24] = (
            b"\0\1" + name.ljust(17, b"\0") + number.to_bytes(3, "little") + bytes([kind, 0]))
    blocks[CONTACT_OF_CHANNEL][2:4] = b"\0\1"                          # channel 2 calls contact 1
    blocks[RECORDS][0x10 + 48 + 9], blocks[RECORDS][0x10 + 48 + 14], blocks[RECORDS][0x10 + 48 + 17] = 0x81, 0x1B, 1
    blocks[GROUPS][0] = 1
    blocks[GROUPS][0x10:0x10 + 21] = b"\0" + b"LOCAL".ljust(11, b"\0") + bytes.fromhex("5b0000 000000 090000")
    blocks[SCAN][0:0x39] = b"\1" + b"SCAN1".ljust(11, b"\0") + bytes.fromhex(
        "03030602010005000100 0afeff 0100 0100 0200 0300") + b"\xff" * 24
    blocks[VFOS][0xF9F:0xFFF] = channel("00259943", "00259943", 2) + channel("00256643", "00256643", 0x42)
    blocks[MESSAGES][0], blocks[MESSAGES][16:22] = 1, b"\5CQ DX"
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
    plain = {"contact": "none", "color_code": 0, "time_slot": "1", "group_list": "none", "scan_list": "none",
             "auto_scan": False, "show_ptt_id": False, "tight_squelch": False, "encryption": False}
    assert by_number[1] == Channel(1, 162_400_000, "WX", "off", 0, "FM", power="Low", extra=plain)
    assert by_number[2] == Channel(2, 438_625_000, "DMR RPT", "-", 7_600_000, "DMR", power="High", extra={
        **plain, "contact": 1, "color_code": 11, "time_slot": "2", "group_list": 1, "scan_list": 1, "auto_scan": True})
    assert by_number[3] == Channel(3, 145_000_000, "CLUB RPT", "+", 900_000, "FM", "D023N", "88.5", "High",
                                   extra=plain)
    assert by_number[86] == Channel(86, 430_900_000, "SSTV", mode="NFM", power="High", extra=plain)
    result = roundtrip(DM1702, image)
    assert result["changed_offsets"] == result["unreadable_settings"] == [] and len(result["problems"]) == 1
    assert DM1702.dangling(image) == set()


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


def test_channels_are_added_and_cleared_at_the_end():
    before = protocol().download(radio(codeplug(22))[0]).image
    image = bytearray(before)
    new = Channel(23, 438_800_000, "NEW DMR", "-", 7_600_000, "DMR", power="High",
                  extra={"contact": 2, "color_code": 1, "time_slot": "2", "group_list": 1})
    with pytest.raises(ChannelError, match="only 23 can be added next"):
        DM1702.apply(image, 24, replace(new, number=24))
    with pytest.raises(ChannelError, match="only the last one, 22, can be cleared"):
        DM1702.apply(image, 1, None)
    assert image == before
    DM1702.apply(image, 23, new)
    assert image[0x3000] == 23
    assert image[0x3010 + 22 * 48:0x3010 + 23 * 48].hex() == (
        "0000884300001243" "420000000000" "1100000101" "ffffffff" + "00" * 9 + "0a0a51" + "00" * 13)
    assert image[0x1E000 + 44:0x1E000 + 46] == b"\0\2"
    held = DM1702.decode(image, 23)
    assert held.extra["contact"] == 2 and held.extra["encryption"] is False
    DM1702.apply(image, 23, None)
    assert image[0x3000] == 22 and DM1702.decode(image, 23) is None


def test_channel_85_is_left_alone():
    image = bytearray(protocol().download(radio(codeplug(84))[0]).image)
    with pytest.raises(ChannelError, match="not certain"):
        DM1702.apply(image, 85, Channel(85, 145_500_000, "NEW", power="Low"))
    image = bytearray(protocol().download(radio(codeplug(85))[0]).image)
    with pytest.raises(ChannelError, match="not certain"):
        DM1702.apply(image, 85, None)


def test_settings_and_lists_reach_the_radio():
    port, places = radio()
    got = protocol().download(port)
    work = bytearray(got.image)
    assert DM1702.write_settings(work, {
        "radio_name": "SHACK", "squelch_fm": 3, "vox": True, "key_lock": False, "show_clock": "on",
        "key_p1_long": "monitor", "backlight": "always"}) == []
    assert work[0x5003] == 0x45 and work[0x5157] == 5 and work[0x500B] == 0x48 and work[0x5000] == 5
    assert DM1702.write_lists(work, {
        "zones": {"3": {"name": "LOCAL", "channels_a": [2, 86], "channels_b": [2]}},
        "contacts": {"5": {"name": "ARMENIA", "id": 283, "type": "group"}, "2": None},
        "group_lists": {"1": {"talk_groups": [91, 283]}},
        "messages": {"1": {"text": "QRV"}, "2": {"text": "73"}}}) == []
    assert DM1702.dangling(work) == set()
    assert work[0x6000] == 3 and work[0x6234:0x6249].hex() == b"LOCAL".hex() + "00" * 11 + "0202005600"
    assert work[0x7000:0x7005].hex() == "0400020001" and work[0x7010] == 0xE2
    assert work[0x7100:0x710A].hex() == "0450" "0540" "0330" "0140" "00f0"
    assert work[0x7740:0x774A].hex() == "0140" "0540" "0330" "0450" "00f0"
    assert work[0x1F060:0x1F078].hex() == "0001" + b"ARMENIA".hex() + "00" * 10 + "1b0100" "04" "00"
    assert work[0x801C:0x8025].hex() == "5b00001b0100000000"
    assert work[0xA000] == 2 and work[0xA010:0xA016] == b"\3QRV\0\0" and work[0xA091:0xA094] == b"\x0273"
    assert protocol().upload(port, got.image, bytes(work), got.info) == {"blocks_written": 6, "verified": True}
    assert protocol().download(port).image == work


def test_what_is_still_named_and_what_is_only_shown():
    image = bytearray(protocol().download(radio()[0]).image)
    assert DM1702.write_lists(image, {"contacts": {"1": None}, "group_lists": {"1": None}}) == []
    assert DM1702.dangling(image) == {"channel 2 names contact 1, which is not in use",
                                      "channel 2 names group list 1, which is not in use"}
    assert "is not settled" in DM1702.write_lists(image, {"scan_lists": {"1": {"channels": [1]}}})[0]
    with pytest.raises(ChannelError, match="encryption is read only"):
        held = DM1702.decode(image, 3)
        DM1702.apply(image, 3, replace(held, extra={**held.extra, "encryption": True}))


def test_vfos():
    image = bytearray(protocol().download(radio()[0]).image)
    vfo, _ = DM1702.special_channels(image)
    assert [(c.number, c.freq_hz, c.mode) for c in vfo] == [("VFO1", 439_925_000, "NFM"), ("VFO2", 436_625_000, "DMR")]
    DM1702.apply(image, "VFO2", replace(vfo[1], freq_hz=145_500_000, duplex="", offset_hz=0, mode="FM",
                                        tx_tone="88.5"))
    assert image[0x1BFCF:0x1BFE6].hex() == "00005514" "00005514" "03" + "00" * 10 + "ffff" "8508"
    assert image[0x1BFFF] == VFOS


def test_zones_continue_on_their_own_pages():
    image = bytearray(protocol().download(radio()[0]).image)
    entry = {"channels_a": [1], "channels_b": [1]}
    assert DM1702.write_lists(image, {"zones": {str(n): {"name": f"Z{n}", **entry} for n in range(3, 30)}}) == []
    assert image[0x2B000:0x2B003] == b"Z15" and image[0x2C000:0x2C003] == b"Z29"
    assert image[0x2B010:0x2B013] == b"\1\1\0" and image[0x6000] == 29


def test_missing_and_repeated_blocks():
    blocks = codeplug()
    del blocks[0x40]                                                    # as on newer firmware
    got = protocol().download(radio(blocks, firmware="L05.00.05")[0])
    assert got.info["absent_blocks"] == [0x40]
    del blocks[ZONES]
    port, _ = radio(blocks)
    got = protocol().download(port)                                     # read, but no zone can be written
    work = bytearray(got.image)
    work[0x6010] ^= 1
    with pytest.raises(ProtocolError, match="not allowed"):
        protocol().upload(port, got.image, bytes(work), got.info)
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
    for offset in (0x2000, 0x9000, 0x3FFF):                             # calibration, unknown, a block ID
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
