# Quansheng UV-K6 firmware, 2026-12-26

Cable: CH340 (USB id 1a86:7523). Radio: UV-K6, maker's firmware 2.01.36, bootloader 2.00.06. Every step went through the MCP tools, called by `scripts/station_test.py`; the confirmation code was entered by the script with the operator present.

| Log | Step | Result |
| --- | --- | --- |
| `1-backup.log` | `memory_backup` twice | same image, 33e14c2f64ad |
| `2-flash-f4hwn.log` | `firmware_write`, F4HWN 4.3 basic | 240 blocks acknowledged in 26 s |
| `3-after-f4hwn.log` | `memory_backup` | the radio had started by itself and answered as F4HWN v4.3; 2 bytes changed, 0x1FF0 and 0x1FF1 |
| `4-flash-stock.log` | `firmware_write`, 2.01.36 | 231 blocks acknowledged in 25 s |
| `5-after-stock.log` | `memory_backup` | 2.01.36 answered; 6 more bytes differed, among them the frequency of VFO F4B |
| `6-restore.log` | `memory_plan` with `restore`, `memory_write` | 3 blocks written and read back |
| `7-final.log` | `memory_backup` | equal to the first backup except 0x1FF0 and 0x1FF1 |

With F4HWN the operator reported that the backlight stayed on and that the screen looked wrong; the firmware was taken for damaged. The radio answered and its memory could be read, so the program was running. The cause was not found. One candidate: F4HWN keeps display options at 0x1FF0 to 0x1FF7, which were empty (`ff`) in this radio, and its source reads an empty contrast as 15 where the default is 10. Keys and reception were not reported on, and nothing was transmitted.

No transfer was interrupted, so the recovery after a broken transfer rests on the bootloader's code and the simulated radio.

`uvk5-listen.log`: a UV-K5 with firmware 2.01.17 announced itself without a bootloader version. It was not written to.

The firmware files are named in `SHA256SUMS` and not included, nor are the memory images.

## Later the same day: egzumer and Quansheng Dock

- `8-flash-egzumer.log`, `9-after-egzumer.log`: egzumer 0.22, 236 blocks acknowledged in 25 s. The radio answered as EGZUMER v0.22; 8 bytes at 0x1FF0 and the frequency of VFO F6B differed from the first backup.
- `10-garbled-announcement.log`, `10-not-heard.log`, `10-opening-lost.log`: three attempts with Quansheng Dock 0.32.21q that stopped before anything was erased. The bootloader's version arrived as `2n00.06`: the clock of the radio had become several percent fast, and 38400 baud garbled every announcement. The radio was heard from 38800 to 41200 baud and heard the computer from 38600 to 39300.
- `10-flash-dock.log`: with the speed found first and the opening of the write confirmed, 232 blocks were acknowledged at 38800 baud.
- `15-backup-dock.log`: the memory read with Quansheng Dock running; 19 bytes differed from the first backup, 8 of them at 0x1FF0.
