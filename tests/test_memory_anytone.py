import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from rigwarden.config import MemoryLink, load_config
from rigwarden.licence import file_sha256, load_profile
from rigwarden.memory.channel import Channel, ChannelError
from rigwarden.memory.programmer import Programmer
from rigwarden.memory.protocols import ProtocolError, protocol_for
from rigwarden.memory.store import ImageStore
from rigwarden.server import Station, build_server
from rigwarden.wsjtx import WsjtxListener
from tests.conftest import US_PROFILE
from tests.radio_fakes import FakeAnytone
from tests.test_memory_definitions import DEFS
from tests.test_memory_server import ok, run, type_code, write_config

D878 = DEFS["anytone-d878uv2"]
CHANNEL_BANKS, BITMAP = 0x00800000, 0x024C1500
UNKNOWN = 0x024C4000      # in the bitmaps' bank, but in no segment
ZONES, ZONE_BITMAP = 0x01000000, 0x024C1300
INFO = {"model": "D878UV2", "bands": 7, "version": "V100"}


def no_sleep(seconds):
    return None


def protocol():
    return protocol_for({**D878.protocol, "checked_firmware": "V100"}, D878.image_size, no_sleep)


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
    for flags, size in ((0x024C1320, 0x40), (0x024C1360, 0x20), (0x025C0B00, 0x30), (0x01042000, 0x20),
                        (0x01042080, 0x10), (0x024C0C80, 0x10), (0x024C1280, 0x10), (0x024C2600, 0x10),
                        (0x02500000, 0xF0), (0x02501400, 0x200), (0x00FC0800, 0x80), (0x02500100, 0x400),
                        (0x024C2000, 0x3F0), (0x02480000, 0x230)):
        radio.poke(flags, bytes(size))
    return radio


def test_definition_matches_the_documented_layout():
    radio = radio_with_channels()
    got = protocol().download(radio)
    assert got.info == {"model": "D878UV2", "bands": 7, "version": "V100"}
    assert not radio.program                           # left program mode
    channels, problems = D878.channels(got.image)
    assert problems == []
    one, dmr = channels
    assert (one.number, one.freq_hz, one.mode, one.tx_tone, one.rx_tone, one.power, one.name) == \
        (1, 145_500_000, "FM", "88.5", "88.5", "High", "LOCAL")
    assert (dmr.number, dmr.mode, dmr.duplex, dmr.tx_hz(), dmr.name) == (130, "DMR", "-", 431_025_000, "DMR RPT")


def test_new_fm_channel_write():
    radio = radio_with_channels()
    radio.poke(UNKNOWN, b"not in the image")
    proto = protocol()
    base = proto.download(radio).image
    edited = bytearray(base)
    D878.apply(edited, 2, Channel(2, 433_500_000, "SIMPLEX", "off", 0, "NFM", "D023N", "D754R", "Low"))
    result = proto.upload(radio, base, bytes(edited), INFO)
    assert result == {"blocks_written": len(radio.writes), "verified": False}   # stored when it restarts
    record = radio.peek(CHANNEL_BANKS + 0x40, 64)
    assert record[0:4] == bytes.fromhex("43350000") and record[8] == 0x00
    assert record[9] == 0x20 | 0x08 | 0x02             # receive only, DCS both ways
    assert record[12:14] == (0o23).to_bytes(2, "little")
    assert record[14:16] == (0o754 + 512).to_bytes(2, "little")
    assert record[0x19] == 0x10 and record[0x1B] == 0xFF and record[0x1C] == 0xFF
    assert record[0x23:0x2A] == b"SIMPLEX"
    assert radio.peek(CHANNEL_BANKS + 0x2000 + 0x40, 64) == bytes(64)
    assert radio.peek(BITMAP, 16)[0] == 0x03
    banks = {addr // radio.BANK * radio.BANK for addr in radio.writes}
    assert banks == {CHANNEL_BANKS, 0x024C0000}                     # no zone or scan list writes
    assert radio.peek(UNKNOWN, 16) == b"not in the image"          # the radio replaces a bank as a whole
    assert radio.writes == sorted(set(radio.writes))


def test_new_dmr_channel_names_what_exists():
    base = protocol().download(radio_with_channels()).image
    image = bytearray(base)
    new = Channel(3, 438_000_000, "NEW", mode="DMR", power="Low")
    with pytest.raises(ChannelError, match="DMR channel needs extra contact, radio_id, color_code, time_slot"):
        D878.apply(image, 3, new)
    with pytest.raises(ChannelError, match="DMR channel needs extra"):
        D878.apply(image, 1, Channel(1, 145_500_000, "LOCAL", mode="DMR", power="High"))
    extra = {"contact": 1, "radio_id": 1, "color_code": 1, "time_slot": 2, "group_list": 1}
    D878.apply(image, 3, replace(new, extra=extra))
    held = D878.dangling(base)
    assert D878.dangling(image) - held == {
        "channel 3 names dmr contact 1, which is not in use", "channel 3 names own dmr id 1, which is not in use",
        "channel 3 names dmr receive group list 1, which is not in use"}
    assert D878.write_lists(image, {
        "contacts": {"1": {"name": "TG 262", "call": "group", "dmr_id": 262}},
        "radio_ids": {"1": {"name": "OWN", "dmr_id": 1234567}},
        "group_lists": {"1": {"name": "LOCAL", "contacts": [1]}}}) == []
    now = D878.dangling(image)
    assert not now - held and "channel 130 names scan list 1, which is not in use" in now
    assert not any(name.startswith("channel 1 ") for name in held)    # an FM channel's contact field means nothing
    assert D878.write_lists(image, {"contacts": {"1": None}}) == []
    assert "DMR receive group list 1 names dmr contact 1, which is not in use" in D878.dangling(image)


def test_a_cleared_channel_must_leave_its_zone():
    image = bytearray(protocol().download(radio_with_channels()).image)
    held = D878.dangling(image)
    D878.apply(image, 1, None)
    assert D878.dangling(image) - held == {"Zone 1 names channel 1, which is not in use"}
    assert D878.write_lists(image, {"zones": {"1": {"channels": [130]}}}) == []
    assert not D878.dangling(image) - held
    assert D878.write_lists(image, {"zones": {"1": {"selected_a": 2}}}) == [
        "Zone 1: selected_a is 2, but channels holds 1"]


CONTACTS, CONTACT_ORDER, CONTACT_IDS, CONTACT_BITMAP = 0x02680000, 0x02600000, 0x04800000, 0x02640000
MESSAGES, MESSAGE_ORDER, MESSAGE_FLAGS = 0x02140000, 0x01640000, 0x01640800


def write(radio, lists):
    """Read the radio, change lists and write them back; the blocks written and the new image."""
    proto = protocol()
    base = proto.download(radio)
    image = bytearray(base.image)
    assert D878.write_lists(image, lists) == []
    radio.writes.clear()
    assert proto.upload(radio, base.image, bytes(image), base.info)["blocks_written"] == len(radio.writes)
    assert proto.download(radio).image == image
    return list(radio.writes)


def test_contacts_and_the_tables_the_radio_finds_them_by():
    radio = radio_with_channels()
    written = write(radio, {"contacts": {
        "1": {"name": "WW", "call": "group", "dmr_id": 91}, "2": {"name": "ONE", "call": "private", "dmr_id": 2621370},
        "1001": {"name": "FAR", "call": "group", "dmr_id": 9}}})
    assert radio.peek(CONTACTS, 48)[:40] == b"\x01WW".ljust(35, b"\0") + bytes.fromhex("0000009100")
    assert radio.peek(CONTACTS + 0x40000 + 0, 32)[1:4] == b"FAR"     # 250 items of 4 contacts to a bank
    assert radio.peek(CONTACT_BITMAP, 128)[0] == 0xFC and radio.peek(CONTACT_BITMAP, 128)[125] == 0xFE
    assert radio.peek(CONTACT_ORDER, 16).hex() == "0000000001000000e8030000ffffffff"
    ids = [(0x9 << 1 | 1, 1000), (0x91 << 1 | 1, 0), (0x2621370 << 1, 1)]
    assert radio.peek(CONTACT_IDS, 32) == b"".join(n.to_bytes(4, "little") for one in ids for n in one) + b"\xff" * 8
    assert written == sorted(set(written))                          # so no bank is started twice
    write(radio, {"contacts": {"1": None}})
    assert radio.peek(CONTACT_ORDER, 16).hex() == "01000000e8030000ffffffffffffffff"
    assert radio.peek(CONTACT_IDS, 32) == b"".join(
        n.to_bytes(4, "little") for one in (ids[0], ids[2]) for n in one) + b"\xff" * 16


def test_messages_are_chained():
    radio = radio_with_channels()
    write(radio, {"messages": {str(n): {"text": f"TEXT {n}"} for n in range(1, 10)}})
    assert radio.peek(MESSAGES + 0x100, 16)[:7] == b"TEXT 2\0"
    assert radio.peek(MESSAGES + 0x40000, 16)[:7] == b"TEXT 9\0"    # eight to a bank
    assert radio.peek(MESSAGE_FLAGS, 16) == bytes(9) + b"\xff" * 7
    assert [radio.peek(MESSAGE_ORDER + 16 * n, 16)[2:4].hex() for n in (0, 7, 8)] == ["0100", "0807", "ff08"]


def test_a_block_that_comes_into_use_is_written_even_when_it_looks_unchanged():
    radio = radio_with_channels()
    radio.poke(ZONES + 0x200, b"\x05\0" * 256)                       # what an unused zone 2 still holds
    write(radio, {"zones": {"2": {"name": "NEW", "channels": [1]}}})
    assert radio.peek(ZONES + 0x200, 0x200) == b"\0\0" + b"\xff" * 0x1FE
    assert radio.peek(ZONE_BITMAP, 16)[0] == 0x03


def test_the_menu_and_the_vfos():
    radio = radio_with_channels()
    proto = protocol()
    base = proto.download(radio)
    image = bytearray(base.image)
    wrong = D878.write_settings(bytearray(image), {"group_hang_time": 3, "squelch_a": 9})
    assert "group_hang_time is read only: its unit is not certain" in wrong[0] and "squelch_a takes 0 to 5" in wrong[1]
    assert D878.write_settings(image, {"squelch_a": 3, "key_pf1_long": "scan", "power_on_line_1": "HELLO",
                                       "vfo_b_freq": 145_600_000, "vfo_b_color_code": 7,
                                       "broadcast_frequency": 101_300_000}) == []
    proto.upload(radio, base.image, bytes(image), base.info)
    assert radio.peek(0x02500000, 16)[9] == 3 and radio.peek(0x02500040, 16)[1] == 10
    assert radio.peek(0x02500600, 16) == b"HELLO".ljust(16, b"\0")
    assert radio.peek(0x00FC0840, 48)[0:4].hex() == "14560000" and radio.peek(0x00FC0840, 48)[32] == 7
    assert radio.peek(0x02480200, 16)[:4].hex() == "01013000"


def test_roaming_channels_get_the_licence_check(tmp_path):
    def problems(hz):
        image = bytearray(protocol().download(radio_with_channels()).image)
        store = ImageStore(tmp_path)
        store.record("backup", "ht", store.save(bytes(image), {"radio": D878.id, "rig": "ht", "source": "radio"})["id"])
        programmer = Programmer([SimpleNamespace(id="ht", memory=MemoryLink(D878.id, "", False))], {D878.id: D878},
                                store, load_profile(US_PROFILE, file_sha256(US_PROFILE)), 10.0)
        entry = {"name": "R", "receive_hz": 439_000_000, "transmit_hz": hz, "colour_code": 1, "time_slot": 1}
        return programmer.plan("ht", [], [], "", {}, {"roaming_channels": {"1": entry}})["problems"]

    assert problems(434_000_000) == []
    assert problems(460_000_000)[0].startswith("Roaming channel 1: transmit not allowed")


def test_an_fm_channel_made_dmr_needs_its_dmr_fields():
    image = bytearray(protocol().download(radio_with_channels()).image)
    with pytest.raises(ChannelError, match="DMR channel needs extra contact, radio_id, color_code, time_slot"):
        D878.apply(image, 1, Programmer._merge(D878, image, {"number": 1, "mode": "DMR"}, False))


def test_the_tools_wait_for_the_radio_to_restart(tmp_path):
    radio, pauses = radio_with_channels(), []
    memory = {"radio": D878.id, "port": "/dev/d878", "write": True, "firmware": "V100"}
    station = Station(load_config(write_config(tmp_path, rigs=[{"id": "ht", "memory": memory}])),
                      WsjtxListener("127.0.0.1", 0), open_port=lambda path, baud, timeout: radio)
    station.programmer.sleep = pauses.append
    server = build_server(station)
    ok(server, "memory_backup", {"rig_id": "ht"})
    plan = ok(server, "memory_plan", {
        "rig_id": "ht", "changes": [{"number": 1, "name": "TEST"}], "settings": {"squelch_a": 2},
        "lists": {"contacts": {"1": {"name": "RW TEST", "call": "private", "dmr_id": 1234567}}}})
    assert plan["problems"] == []
    error, result, _ = run(server, "memory_write", {"plan_id": plan["id"]}, type_code)
    assert not error and "memory_verify" in result["next"], result
    assert ok(server, "memory_verify", {"rig_id": "ht", "image_id": plan["image"]})["matches"] is True
    assert len(pauses) == 2 and all(109 < seconds <= 110 for seconds in pauses)


def test_ten_thousand_contacts_can_be_added():
    image = bytearray(protocol().download(radio_with_channels()).image)
    contacts = {str(n): {"name": f"C{n}", "call": "private", "dmr_id": 1_000_000 - n} for n in range(1, 10001)}
    assert D878.write_lists(image, {"contacts": contacts}) == []
    segments = {seg["name"]: seg["image"] for seg in D878.protocol["segments"]}
    at = segments["contact_ids"]
    assert image[at:at + 8] == (0x0990000 << 1).to_bytes(4, "little") + (9999).to_bytes(4, "little")
    assert "outside 1-10000" in D878.write_lists(image, {"contacts": {"10001": contacts["1"]}})[0]


def test_refuses_other_radios_and_changed_memory():
    proto = protocol()
    radio = radio_with_channels()
    base = proto.download(radio).image
    edited = bytearray(base)
    D878.apply(edited, 1, Channel(1, 145_500_000, "HOME", power="High", tx_tone="88.5", rx_tone="88.5"))
    with pytest.raises(ProtocolError, match="not D878UV2"):
        proto.download(FakeAnytone(model="D868UVE"))
    with pytest.raises(ProtocolError, match="backup came from"):
        proto.upload(radio, base, bytes(edited), {**INFO, "version": "V099"})
    for allowed, sent in (("", "V100"), ("V100", "V200")):
        params = {**D878.protocol, "checked_firmware": allowed}
        with pytest.raises(ProtocolError, match=f"writing to version {sent} of this radio has not been proven"):
            protocol_for(params, D878.image_size, no_sleep).upload(
                FakeAnytone(version=sent), base, bytes(edited), {**INFO, "version": sent})
    radio.poke(CHANNEL_BANKS + 0x20, b"\x00" * 16)    # edited on the radio since the backup
    with pytest.raises(ProtocolError, match="no longer matches"):
        proto.upload(radio, base, bytes(edited), INFO)
    assert radio.writes == [] and not radio.program
    params = copy.deepcopy(D878.protocol)
    zones = next(seg for seg in params["segments"] if seg["name"] == "zones")
    zones["writable"] = False
    edited[zones["image"] + 2] ^= 1
    with pytest.raises(ProtocolError, match="outside the writable"):
        protocol_for({**params, "checked_firmware": "V100"}, D878.image_size, no_sleep).upload(
            radio, base, bytes(edited), INFO)
