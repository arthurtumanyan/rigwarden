import pytest

from rigwarden.memory.channel import Channel, ChannelError
from rigwarden.memory.protocols import ProtocolError, protocol_for
from tests.radio_fakes import FakeAnytone
from tests.test_memory_definitions import DEFS

D878 = DEFS["anytone-d878uv2"]
CHANNEL_BANKS, BITMAP = 0x00800000, 0x024C1500
ZONES, ZONE_BITMAP = 0x01000000, 0x024C1300


def no_sleep(seconds):
    return None


def protocol():
    return protocol_for(D878.protocol, D878.image_size, no_sleep)


def radio_with_channels():
    """A D878UVII holding channel 1 (FM) and channel 130 (DMR, in the second bank), with
    channel 1 in zone 1."""
    radio = FakeAnytone()
    record = bytearray(64)
    record[0:4] = bytes.fromhex("14550000")           # 145.500 MHz
    record[8] = 0x10 | 0x08                             # wide, high power, analog
    record[9] = 0x05                                    # CTCSS on transmit and receive
    record[10] = record[11] = 8 + 1                     # 88.5 Hz: the ninth standard tone, after 62.5 Hz
    record[0x19] = 0x10                                 # squelch on the tone
    record[0x1B] = record[0x1C] = 0xFF
    record[0x23:0x23 + 16] = b"LOCAL".ljust(16, b"\x00")
    radio.poke(CHANNEL_BANKS, bytes(record))
    radio.poke(CHANNEL_BANKS + 0x2000, bytes(64))
    dmr = bytearray(64)
    dmr[0:4] = bytes.fromhex("43862500")               # 438.625 MHz
    dmr[4:8] = bytes.fromhex("00760000")               # 7.6 MHz offset
    dmr[8] = 0x80 | 0x08 | 0x01                         # minus, high power, digital
    dmr[0x23:0x23 + 16] = b"DMR RPT".ljust(16, b"\x00")
    radio.poke(CHANNEL_BANKS + 0x40000 + 1 * 0x40, bytes(dmr))   # channel 130 = bank 1, slot 1
    radio.poke(CHANNEL_BANKS + 0x40000 + 0x2000 + 0x40, bytes(64))
    bitmap = bytearray(0x200)
    bitmap[0] = 0x01
    bitmap[129 // 8] |= 1 << (129 % 8)
    radio.poke(BITMAP, bytes(bitmap))
    zone_bitmap = bytearray(0x20)
    zone_bitmap[0] = 0x01
    radio.poke(ZONE_BITMAP, bytes(zone_bitmap))
    radio.poke(ZONES, (0).to_bytes(2, "little") + b"\xff" * 0x1FE)
    radio.poke(0x024C1340, bytes(0x20))
    return radio


def test_definition_matches_the_documented_layout():
    radio = radio_with_channels()
    got = protocol().download(radio)
    assert got.info == {"model": "D878UV2", "version": "V100"}
    assert not radio.program                           # left program mode
    channels, problems = D878.channels(got.image)
    assert problems == []
    one, dmr = channels
    assert (one.number, one.freq_hz, one.mode, one.tx_tone, one.rx_tone, one.power, one.name) == \
        (1, 145_500_000, "FM", "88.5", "88.5", "High", "LOCAL")
    assert (dmr.number, dmr.mode, dmr.duplex, dmr.tx_hz(), dmr.name) == (130, "DMR", "-", 431_025_000, "DMR RPT")


def test_new_fm_channel_write():
    radio = radio_with_channels()
    proto = protocol()
    base = proto.download(radio).image
    edited = bytearray(base)
    D878.apply(edited, 2, Channel(2, 433_500_000, "SIMPLEX", "off", 0, "NFM", "D023N", "D754R", "Low"))
    result = proto.upload(radio, base, bytes(edited), {"model": "D878UV2", "version": "V100"})
    assert result["verified"] is True
    record = radio.peek(CHANNEL_BANKS + 0x40, 64)
    assert record[0:4] == bytes.fromhex("43350000") and record[8] == 0x00
    assert record[9] == 0x20 | 0x08 | 0x02             # receive only, DCS both ways
    assert record[12:14] == (0o23).to_bytes(2, "little")
    assert record[14:16] == (0o754 + 512).to_bytes(2, "little")
    assert record[0x19] == 0x10 and record[0x1B] == 0xFF and record[0x1C] == 0xFF
    assert record[0x23:0x2A] == b"SIMPLEX"
    assert radio.peek(CHANNEL_BANKS + 0x2000 + 0x40, 64) == bytes(64)
    assert radio.peek(BITMAP, 16)[0] == 0x03
    assert all(a < 0x01000000 or a >= 0x024C1500 for a in radio.writes)   # no zone or scan list writes


def test_dmr_channels_are_edited_but_not_created():
    radio = radio_with_channels()
    base = bytearray(protocol().download(radio).image)
    current = D878.decode(base, 130)
    D878.apply(base, 130, Channel(130, current.freq_hz, "CLUB", current.duplex, current.offset_hz, "DMR",
                                  power="High"))
    assert D878.decode(base, 130).name == "CLUB"
    with pytest.raises(ChannelError, match="DMR channels need settings"):
        D878.apply(base, 3, Channel(3, 438_000_000, "NEW", mode="DMR", power="Low"))
    with pytest.raises(ChannelError, match="DMR channels need settings"):
        D878.apply(base, 1, Channel(1, 145_500_000, "LOCAL", mode="DMR", power="High"))


def test_zone_members_are_not_cleared():
    base = bytearray(protocol().download(radio_with_channels()).image)
    with pytest.raises(ChannelError, match="zone"):
        D878.apply(base, 1, None)
    D878.apply(base, 130, None)
    assert D878.decode(base, 130) is None


def test_refuses_other_radios_and_changed_memory():
    proto = protocol()
    radio = radio_with_channels()
    base = proto.download(radio).image
    edited = bytearray(base)
    D878.apply(edited, 1, Channel(1, 145_500_000, "HOME", power="High", tx_tone="88.5", rx_tone="88.5"))
    with pytest.raises(ProtocolError, match="not D878UV2"):
        proto.download(FakeAnytone(model="D868UVE"))
    with pytest.raises(ProtocolError, match="backup came from"):
        proto.upload(radio, base, bytes(edited), {"model": "D878UV2", "version": "V099"})
    radio.poke(CHANNEL_BANKS + 0x20, b"\x00" * 16)    # edited on the radio since the backup
    with pytest.raises(ProtocolError, match="no longer matches"):
        proto.upload(radio, base, bytes(edited), {"model": "D878UV2", "version": "V100"})
    assert radio.writes == [] and not radio.program
    zone_edit = bytearray(base)
    zone_edit[D878.protocol["segments"][5]["image"]] ^= 1
    with pytest.raises(ProtocolError, match="outside the writable"):
        proto.upload(radio, base, bytes(zone_edit), {"model": "D878UV2", "version": "V100"})
