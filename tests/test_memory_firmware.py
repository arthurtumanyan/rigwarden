import struct

import pytest

from rigwarden.__main__ import firmware_check, firmware_flash, firmware_listen
from rigwarden.memory.firmware import FLASH_SIZE, Bootloader, FirmwareError, pack, parse_firmware
from rigwarden.memory.protocols import ProtocolError
from tests.radio_fakes import FakeK5, FakeK5Bootloader


class Clock:
    """Time that passes only while the port has nothing to say."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 0.01
        return self.now


def program(size=0x9123, stack=0x20003FF0, reset=0x10B):
    return struct.pack("<II", stack, reset) + bytes(i * 7 % 251 for i in range(size - 8))


def firmware(version="*TEST v1", **kwargs):
    return parse_firmware(pack(program(**kwargs), version))


def written(radio, data):
    return bytes(radio.flash[:len(data)]) == data


def test_a_packed_file_is_unpacked_and_checked():
    data = program()
    file = pack(data, "2.01.17")
    found = parse_firmware(file)
    assert (found.version, found.data) == ("2.01.17", data)
    damaged = bytearray(file)
    damaged[500] ^= 1
    for bad, reason in ((bytes(damaged), "checksum"), (data, "checksum"), (b"", "checksum"),
                        (pack(program(size=FLASH_SIZE + 1), "2.01.17"), "room"),
                        (pack(program(stack=0x10000000), "2.01.17"), "processor"),
                        (pack(program(reset=0x10A), "2.01.17"), "processor"),
                        (pack(program(reset=0xFFFF1), "2.01.17"), "processor"),
                        (pack(data, ""), "version")):
        with pytest.raises(FirmwareError, match=reason):
            parse_firmware(bad)


def test_a_firmware_is_written_in_order():
    radio, wanted, seen = FakeK5Bootloader(), firmware(), []
    loader = Bootloader(radio, Clock())
    assert loader.wait(5) == "2.00.06"
    assert loader.flash(wanted, lambda done, count: seen.append((done, count))) == 146
    assert written(radio, wanted.data) and radio.state == "done" and radio.erased == 1
    assert seen[0] == (1, 146) and seen[-1] == (146, 146)


def test_the_largest_firmware_fits():
    radio, wanted = FakeK5Bootloader(), firmware(size=FLASH_SIZE)
    assert Bootloader(radio, Clock()).flash(wanted) == 240
    assert bytes(radio.flash) == wanted.data


def test_a_lost_block_is_sent_again():
    radio, wanted = FakeK5Bootloader(lose_blocks={0, 7}), firmware()
    Bootloader(radio, Clock()).flash(wanted)
    assert written(radio, wanted.data) and radio.erased == 1


def test_a_lost_acknowledgement_starts_the_transfer_again():
    radio, wanted = FakeK5Bootloader(lose_answers={20}), firmware()
    Bootloader(radio, Clock()).flash(wanted)
    assert written(radio, wanted.data) and radio.state == "done" and radio.erased == 2


def test_a_dead_radio_and_a_transfer_that_keeps_breaking_are_reported():
    with pytest.raises(ProtocolError, match="block 5 of 146 was not acknowledged"):
        Bootloader(FakeK5Bootloader(lose_blocks=range(5, 999)), Clock()).flash(firmware())
    with pytest.raises(ProtocolError, match="broke off 3 times"):
        Bootloader(FakeK5Bootloader(lose_answers=range(3, 999, 5)), Clock()).flash(firmware())


def test_another_model_s_firmware_is_refused_before_anything_is_erased():
    radio = FakeK5Bootloader()
    with pytest.raises(ProtocolError, match="does not take version 3.00.22; nothing was written"):
        Bootloader(radio, Clock()).flash(firmware("3.00.22"))
    assert radio.erased == 0
    Bootloader(radio, Clock()).flash(firmware("2.01.17"))
    assert radio.state == "done"


def test_a_radio_that_is_not_in_update_mode_is_not_heard():
    radio = FakeK5(bytes(8192))
    with pytest.raises(ProtocolError, match="hold PTT"):
        Bootloader(radio, Clock()).wait(5)


@pytest.fixture
def files(tmp_path):
    for name, content in (("new.bin", pack(program(), "*TEST v1")), ("stock.bin", pack(program(0x8000), "2.01.17")),
                          ("radio.img", bytes(range(256)) * 32), ("blank.img", b"\xff" * 8192)):
        (tmp_path / name).write_bytes(content)
    return tmp_path


def run(files, radio, answer, backup="radio.img"):
    return firmware_flash(files / "new.bin", "/dev/k5", files / backup, files / "stock.bin",
                          open_port=lambda *a: radio, ask=lambda text: answer or text.split()[1])


def test_the_command_writes_after_the_code(files, capsys):
    radio = FakeK5Bootloader()
    assert run(files, radio, None) == 0
    assert written(radio, program()) and radio.closed
    out = capsys.readouterr().out
    assert "way back is 2.01.17" in out and "146 blocks written" in out


def test_the_command_writes_nothing_without_code_backup_or_a_known_bootloader(files, capsys):
    for radio, answer, backup in ((FakeK5Bootloader(), "no", "radio.img"), (FakeK5Bootloader(), None, "blank.img"),
                                  (FakeK5Bootloader("5.00.01"), None, "radio.img")):
        assert run(files, radio, answer, backup) == 1
        assert radio.transfers == 0 and not radio.open
    assert "may be without firmware" not in capsys.readouterr().err


def test_a_refused_version_is_not_reported_as_a_lost_firmware(files, capsys):
    (files / "new.bin").write_bytes(pack(program(), "3.00.22"))
    radio = FakeK5Bootloader()
    assert run(files, radio, None) == 1
    err = capsys.readouterr().err
    assert radio.erased == 0 and "nothing was written" in err and "may be without firmware" not in err


def test_the_command_says_how_to_go_on_after_a_broken_transfer(files, capsys, monkeypatch):
    monkeypatch.setattr(Bootloader, "ANSWER_S", 0.02)
    assert run(files, FakeK5Bootloader(lose_answers=range(1, 9999, 2)), None) == 1
    assert "hold PTT" in capsys.readouterr().err


def test_check_and_listen(files, capsys):
    assert firmware_check(files / "new.bin") == 0
    assert firmware_check(files / "radio.img") == 1
    radio = FakeK5Bootloader()
    assert firmware_listen("/dev/k5", open_port=lambda *a: radio) == 0
    assert "bootloader 2.00.06" in capsys.readouterr().out
    assert radio.transfers == 0 and not radio.open
