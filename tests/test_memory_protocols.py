import binascii

import pytest

from rigwarden.__main__ import radio_read
from rigwarden.memory.channel import Channel
from rigwarden.memory.protocols import ProtocolError, QuanshengK5, protocol_for
from rigwarden.memory.store import strip_chirp_metadata
from tests.radio_fakes import FakeFt70, FakeK5, FakePort, FakeUv5r
from tests.test_memory_definitions import FT70, K5, UV5R, UV82, blank



def NO_SLEEP(seconds):
    return None


def k5_protocol():
    return protocol_for(K5.protocol, K5.image_size, NO_SLEEP)


def test_k5_frame_on_the_wire():
    # The hello command, framed: header with the command length, the command and its
    # CRC-16/XMODEM obfuscated with the 16-byte key, then the footer.
    for data in (b"123456789", b"\x14\x05\x04\x00\x6a\x39\x57\x64", bytes(range(256))):
        assert QuanshengK5.crc16(data) == binascii.crc_hqx(data, 0)
    assert QuanshengK5.frame(b"\x14\x05\x04\x00\x6a\x39\x57\x64").hex() == \
        "abcd0800" + "026910e644a85a24" + "b9a9" + "dcba"


def test_k5_download_and_partial_write():
    image = blank(K5)
    K5.apply(image, 1, Channel(1, 145_500_000, "ONE", power="High"))
    radio = FakeK5(image)
    got = k5_protocol().download(radio)
    assert got.image == bytes(image) and got.info == {"firmware": "k5_2.01.26", "firmware_supported": True}
    edited = bytearray(got.image)
    K5.apply(edited, 150, Channel(150, 433_500_000, "TWO", power="Low"))
    result = k5_protocol().upload(radio, got.image, bytes(edited), got.info)
    assert result == {"blocks_written": 3, "verified": True}
    assert radio.eeprom == edited and radio.reset and radio.bad_crc == 0
    assert all(addr < 0x1D00 for addr in radio.writes)


def test_k5_refuses_unknown_firmware_changed_radio_and_calibration():
    image = bytes(blank(K5))
    edited = bytearray(image)
    K5.apply(edited, 2, Channel(2, 145_000_000, power="Low"))
    with pytest.raises(ProtocolError, match="firmware"):
        k5_protocol().upload(FakeK5(image, "OEFW-x"), image, bytes(edited), {"firmware": "OEFW-x"})
    with pytest.raises(ProtocolError, match="backup came from"):
        k5_protocol().upload(FakeK5(image, "k5_2.01.27"), image, bytes(edited), {"firmware": "k5_2.01.26"})
    radio = FakeK5(image)
    radio.eeprom[0:4] = b"\x01\x02\x03\x04"          # someone programmed the radio since the backup
    with pytest.raises(ProtocolError, match="no longer matches"):
        k5_protocol().upload(radio, image, bytes(edited), {"firmware": "k5_2.01.26"})
    assert radio.writes == []
    calibration = bytearray(image)
    calibration[0x1F00] ^= 0xFF
    radio = FakeK5(image)
    with pytest.raises(ProtocolError, match="outside the writable area"):
        k5_protocol().upload(radio, image, bytes(calibration), {"firmware": "k5_2.01.26"})
    assert radio.writes == []


def test_k5_read_survives_flipped_bits_and_broken_answers():
    # As seen on a UV-K6: now and then the highest bit of a byte arrives wrong, in data or a header.
    image = bytes(blank(K5))
    radio = FakeK5(image)
    asked = []
    reply = radio._reply

    def loose(data):
        reply(data)
        asked.append(data)
        if len(asked) in (3, 40):
            radio.output[4 + 60] ^= 0x80
        elif len(asked) == 9:
            radio.output[3] ^= 0x80
    radio._reply = loose
    assert k5_protocol().download(radio).image == image
    assert len(asked) == 1 + 2 * 64 + 3          # the hello, two answers a block, three asked again


def test_k5_read_gives_up_when_answers_keep_changing():
    radio = FakeK5(bytes(blank(K5)))
    radio.eeprom[0] = 0
    reply = radio._reply

    def changing(data):
        reply(data)
        radio.eeprom[0] += 1
    radio._reply = changing
    with pytest.raises(ProtocolError, match="read of 0x0000 keep changing; check the cable"):
        k5_protocol().download(radio)


def test_k5_bootloader_mode_is_refused():
    radio = FakeK5(bytes(blank(K5)))
    radio.write = lambda data: radio._reply(b"\x18\x05\x00\x00")
    with pytest.raises(ProtocolError, match="firmware update mode"):
        k5_protocol().download(radio)


IDENT = bytes.fromhex("aa367404000520dd")
MAGIC_291 = bytes.fromhex("50bbff20120725")
MAGIC_UV82 = bytes.fromhex("50bbff20130105")


def uv5r_memory(version=b"HN5RV01BFB297"):
    memory = bytearray(b"\xff" * 0x2000)
    memory[0x1EC0 + 48:0x1EC0 + 62] = version.ljust(14, b"\x00")
    return memory


def test_uv5r_download_matches_chirp_image_layout():
    memory = uv5r_memory()
    memory[0x0000:0x0010] = bytes.fromhex("00206514002065140000000000000044")
    radio = FakeUv5r(bytes(memory), MAGIC_291, IDENT)
    got = protocol_for(UV5R.protocol, UV5R.image_size, NO_SLEEP).download(radio)
    assert len(got.image) == 0x1948 and got.image[:8] == IDENT
    assert got.image[8:24] == memory[0:16] and got.image[0x1808:] == memory[0x1EC0:0x2000]
    assert got.info == {"ident": IDENT.hex(), "version": "HN5RV01BFB297"}
    assert UV5R.decode(got.image, 0).freq_hz == 146_520_000


def test_uv5r_tries_each_magic():
    radio = FakeUv5r(bytes(uv5r_memory()), bytes.fromhex("50bbff0125984d"), IDENT)
    got = protocol_for(UV5R.protocol, UV5R.image_size, NO_SLEEP).download(radio)
    assert got.image[:8] == IDENT


def test_uv5r_writes_only_changed_blocks_after_checking_them():
    radio = FakeUv5r(bytes(uv5r_memory()), MAGIC_291, IDENT)
    proto = protocol_for(UV5R.protocol, UV5R.image_size, NO_SLEEP)
    got = proto.download(radio)
    edited = bytearray(got.image)
    UV5R.apply(edited, 3, Channel(3, 145_500_000, "NEW", power="Low"))
    radio.power_cycle()
    radio.reads.clear()
    result = proto.upload(radio, got.image, bytes(edited), got.info)
    assert result == {"blocks_written": 2, "verified": False}
    assert sorted(radio.writes) == [0x0030, 0x1030]
    assert {0x0000, 0x1000} <= set(radio.reads)
    assert radio.memory[0x0030:0x0040] == edited[0x0038:0x0048]


def test_uv5r_refuses_another_radio_or_a_changed_one():
    proto = protocol_for(UV5R.protocol, UV5R.image_size, NO_SLEEP)
    base = proto.download(FakeUv5r(bytes(uv5r_memory()), MAGIC_291, IDENT))
    edited = bytearray(base.image)
    UV5R.apply(edited, 1, Channel(1, 145_500_000, power="Low"))
    other = FakeUv5r(bytes(uv5r_memory()), MAGIC_291, bytes.fromhex("aa307604000520dd"))
    with pytest.raises(ProtocolError, match="identifies differently"):
        proto.upload(other, base.image, bytes(edited), base.info)
    changed = uv5r_memory()
    changed[0x0012] = 0x55
    radio = FakeUv5r(bytes(changed), MAGIC_291, IDENT)
    with pytest.raises(ProtocolError, match="no longer matches"):
        proto.upload(radio, base.image, bytes(edited), base.info)
    assert radio.writes == []


@pytest.mark.parametrize("definition, magic, version", [
    (UV5R, MAGIC_291, b"HN5RV01BFB297"), (UV82, MAGIC_UV82, b"N822413")])
@pytest.mark.parametrize("refused", [0x0010, 0x1010, 0x1020])
def test_baofeng_reports_the_block_the_radio_refused(definition, magic, version, refused):
    radio = FakeUv5r(bytes(uv5r_memory(version)), magic, IDENT, refuse={refused})
    proto = protocol_for(definition.protocol, definition.image_size, NO_SLEEP)
    got = proto.download(radio)
    edited = bytearray(got.image)
    for number in (1, 2):                       # blocks 0x0010, 0x0020, 0x1010, 0x1020, in that order
        definition.apply(edited, number, Channel(number, 145_500_000, "NEW", power="Low"))
    radio.power_cycle()
    with pytest.raises(ProtocolError, match=f"refused the block at {refused:#06x}"):
        proto.upload(radio, got.image, bytes(edited), got.info)
    assert radio.writes == [addr for addr in (0x0010, 0x0020, 0x1010, 0x1020) if addr < refused]


def test_uv82_download_and_write():
    radio = FakeUv5r(bytes(uv5r_memory(b"N822413")), MAGIC_UV82, IDENT)
    proto = protocol_for(UV82.protocol, UV82.image_size, NO_SLEEP)
    got = proto.download(radio)
    assert got.info == {"ident": IDENT.hex(), "version": "N822413", "firmware_supported": True}
    edited = bytearray(got.image)
    UV82.apply(edited, 0, Channel(0, 145_500_000, "Home", power="High"))
    radio.power_cycle()
    assert proto.upload(radio, got.image, bytes(edited), got.info) == {"blocks_written": 2, "verified": False}
    assert sorted(radio.writes) == [0x0000, 0x1000]
    assert radio.memory[0x1000:0x1007] == b"Home\xff\xff\xff"


@pytest.mark.parametrize("version", [b"N82-3", b"N823", b"HN5RV01", b""])
def test_uv82_reads_but_never_writes_another_model_with_the_same_magic(version):
    radio = FakeUv5r(bytes(uv5r_memory(version)), MAGIC_UV82, IDENT)
    proto = protocol_for(UV82.protocol, UV82.image_size, NO_SLEEP)
    got = proto.download(radio)
    assert got.info["firmware_supported"] is False
    edited = bytearray(got.image)
    UV82.apply(edited, 0, Channel(0, 145_500_000, power="Low"))
    radio.power_cycle()
    with pytest.raises(ProtocolError, match="not one this definition knows"):
        proto.upload(radio, got.image, bytes(edited), got.info)
    assert radio.writes == []


def test_uv82_and_uv5r_do_not_answer_to_each_other():
    for definition, magic in ((UV82, MAGIC_291), (UV5R, MAGIC_UV82)):
        with pytest.raises(ProtocolError, match="not identified"):
            protocol_for(definition.protocol, definition.image_size, NO_SLEEP).download(
                FakeUv5r(bytes(uv5r_memory()), magic, IDENT))


def test_uv5r_no_radio():
    radio = FakeUv5r(bytes(uv5r_memory()), b"\x00" * 7, IDENT)
    with pytest.raises(ProtocolError, match="not identified"):
        protocol_for(UV5R.protocol, UV5R.image_size, NO_SLEEP).download(radio)


@pytest.mark.parametrize("echo", [False, True])
def test_ft70_clone_both_ways(echo):
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, "ONE", power="High"))
    FT70.apply_checksums(image)
    proto = protocol_for(FT70.protocol, FT70.image_size, NO_SLEEP)
    got = proto.download(FakeFt70(bytes(image), sending=True, echo=echo))
    assert got.image == bytes(image)
    receiver = FakeFt70(bytes(image), sending=False, echo=echo)
    assert proto.upload(receiver, got.image, got.image, {}) == {"blocks_written": 2, "verified": False}
    assert bytes(receiver.received) == got.image


class Silent(FakePort):
    def write(self, data):
        pass


def test_ft70_needs_the_radio_to_start():
    proto = protocol_for({**FT70.protocol, "start_timeout_s": 1}, FT70.image_size, NO_SLEEP)
    silent = Silent()
    with pytest.raises(ProtocolError, match="nothing received"):
        proto.download(silent)
    with pytest.raises(ProtocolError, match="no answer"):
        proto.upload(silent, bytes(FT70.image_size), bytes(FT70.image_size), {})


def test_unknown_protocol():
    with pytest.raises(ProtocolError, match="unknown protocol"):
        protocol_for({"name": "telepathy"}, 10)


def test_radio_read_command(tmp_path, capsys):
    image = blank(FT70)
    FT70.apply(image, 1, Channel(1, 145_500_000, "HOME", power="High"))
    FT70.apply_checksums(image)
    out = tmp_path / "ft70d.img"
    assert radio_read("yaesu-ft70d", "/dev/ttyACM0", out,
                      open_port=lambda path, baud, timeout: FakeFt70(bytes(image), sending=True)) == 0
    data = out.read_bytes()
    assert data.startswith(bytes(image)) and strip_chirp_metadata(data) == bytes(image)
    printed = capsys.readouterr().out
    assert "press BAND" in printed and "HOME" in printed
    assert radio_read("yaesu-ft70d", "/dev/ttyACM0", tmp_path / "none.img",
                      open_port=lambda path, baud, timeout: Silent()) == 1
    assert "nothing received" in capsys.readouterr().err
    assert radio_read("no-such-radio", "/dev/x", out) == 2


def test_radio_read_takes_a_bad_checksum_once_more(tmp_path, capsys):
    good = blank(FT70)
    FT70.apply(good, 1, Channel(1, 145_500_000, "HOME", power="High"))
    FT70.apply_checksums(good)
    bad = bytearray(good)
    bad[0x100] ^= 0xFF                      # a byte lost in transfer
    assert not FT70.checksums_ok(bytes(bad))
    out = tmp_path / "ft70d.img"
    ports = iter([FakeFt70(bytes(bad), sending=True), FakeFt70(bytes(good), sending=True)])
    assert radio_read("yaesu-ft70d", "/dev/ttyACM0", out, open_port=lambda *a: next(ports)) == 0
    assert strip_chirp_metadata(out.read_bytes()) == bytes(good)
    captured = capsys.readouterr()
    assert "reading it again" in captured.err and captured.out.count("press BAND") == 2

    out2 = tmp_path / "bad.img"
    ports = iter([FakeFt70(bytes(bad), sending=True), FakeFt70(bytes(bad), sending=True)])
    assert radio_read("yaesu-ft70d", "/dev/ttyACM0", out2, open_port=lambda *a: next(ports)) == 1
    assert "fails its checksum on 2 reads" in capsys.readouterr().err and not out2.exists()
