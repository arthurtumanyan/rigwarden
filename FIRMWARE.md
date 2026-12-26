# Alternative firmware

Quansheng's UV-K5 family keeps its firmware in flash memory and accepts a new one over the programming cable, so several projects publish their own. rigwarden can check such a file, send it to the radio and bring the maker's firmware back.

Every firmware project warns that a radio can be ruined by it. The steps below keep a way back open; they do not remove that risk.

## Which radios

| Radio | Replaceable | Basis |
| --- | --- | --- |
| Quansheng UV-K5, UV-K6, UV-5R Plus with bootloader 2.00.06, 3.00.02 or 4.00.01 | yes | The write command is the same, byte for byte, in the published dumps of the three bootloaders |
| Quansheng radios with another bootloader | refused | Their write command was not examined; newer models use another processor. An early UV-K5 (stock 2.01.17) announces itself without any version, and no dump of that bootloader is published |
| Baofeng UV-5R | no | Its firmware is in read-only memory [1] |
| Baofeng UV-82, UV-10R | no | No update path and no alternative firmware were found. They are related to the UV-5R; their processors were not examined |
| Baofeng DM-1702 | no | No alternative firmware was found. MD1702-tools can send the maker's images and warns that writing to radios with L05 firmware was reported to brick them [2] |
| Baofeng DM-1701, DM-1801 and DM-1801A (first hardware), RD-5R | not by rigwarden | OpenGD77 supports them with its own loader and a donor file [3]. None of them is defined here and none was at hand |

The UV-5R Plus is made by Quansheng and is not a relative of Baofeng's UV-5R.

## How a UV-K5 takes a firmware

Turned on with PTT held, the radio stays in its bootloader: the screen is dark, the lamp is lit, and it announces itself about four times a second with its version. The cable and the speed (38400 baud) are those used for programming.

1. The computer names the version of the new firmware. It is accepted if it begins with the bootloader's own major number (2 for a UV-K5, 3 for a UV-K6, 4 for a UV-5R Plus) or with `*`, which the alternative firmwares use.
2. The firmware follows in blocks of 256 bytes. Block 0 makes the bootloader erase all 60 KB that hold the firmware.
3. Each block is acknowledged and has to be the next one. A repeated or skipped block ends the transfer until block 0 is sent again.

Before the version is named, a block other than 0 is refused and changes nothing. rigwarden uses this to find a speed at which the radio hears the computer, as the clock of some radios is several percent off, and after naming the version to make sure that it arrived. Only then is block 0 sent.

The bootloader lies in the 4 KB before the firmware and never erases itself. After a transfer that broke off, the radio has no firmware but still starts in update mode and takes another one. The bootloader does not check that a block lies inside the flash; rigwarden refuses a file that is too long.

The firmware in the radio cannot be read out over the cable. The way back is therefore a published file of the maker's firmware, best in the version the radio reported before.

A packed file, as the maker and the projects publish it, is scrambled with a fixed key, carries its version at 0x2000 and ends with a checksum. Raw images are refused, as nothing in them can be checked.

## Before the first write

- Station config: `firmware_dir` at the top level names a folder with the files, and `"flash": true` in the rig's `memory` block allows the replacement. `memory.write` does not cover it.
- The new firmware comes from its project's release page and the maker's from the archive named under Sources. rigwarden downloads nothing. The SHA-256 shown can be compared with the one the source gives.
- The battery is charged, and the plug sits fully in the radio.

## Steps

1. `memory_backup` twice with the radio on normally; both give the same image id.
2. `firmware_files`: both files are listed with the expected versions.
3. `firmware_plan` with the new file and the maker's file as `way_back`.
4. The radio is turned off and turned on with PTT held. `firmware_listen` names the bootloader.
5. `firmware_write`: the operator types the code shown. The lamp flashes during the transfer, which takes about half a minute.
6. The radio starts by itself. If it stays dark, the plug is pulled and the radio turned off and on. `memory_backup` shows the version that runs, and `memory_diff` with the first backup what the new firmware changed in the settings memory.

The way back is the same with the maker's file named twice in `firmware_plan`. After it, `memory_plan` with `restore` and the first backup brings the settings back; calibration is never written, so it is compared with `memory_diff` or by the images.

rigwarden reads the memory of a radio with alternative firmware but writes to it only when the version is one it knows.

Without the server:

```
python -m rigwarden radio-read quansheng-uv-k5 PORT before.img
python -m rigwarden firmware-check new.bin
python -m rigwarden firmware-listen PORT
python -m rigwarden firmware-flash new.bin PORT --backup before.img --way-back stock.bin
```

Alternative firmware can allow transmission where the maker's does not. The licence applies all the same.

## What was tried

On 2026-12-26 a UV-K6 with bootloader 2.00.06 was changed from 2.01.36 to F4HWN 4.3 basic and back through the MCP tools. All blocks were acknowledged at the first attempt (240 in 26 s, 231 in 25 s), and the radio started by itself each time and reported the expected version. At the end its memory equalled the first backup except for two bytes at 0x1FF0, which F4HWN had written and the maker's firmware left alone. The logs are in `evidence/2026-12-26-uvk6-firmware/`.

- With F4HWN the backlight stayed on and the screen looked wrong to the operator, so the maker's firmware was put back. The cause was not found. F4HWN keeps display options at 0x1FF0 to 0x1FF7; on a radio that never had it they are empty, and its source then sets the highest contrast. Its contrast menu (SetCtr) is the first thing to check. rigwarden does not write to that area.
- egzumer 0.22 and Quansheng Dock 0.32.21q were then installed on the same radio. With Quansheng Dock the screen was read over the cable and was in order; with egzumer nobody has reported on it.
- The clock of the radio had become several percent fast by then. At 38400 baud its announcements arrived garbled, and it did not hear the computer; three attempts stopped before anything was erased. rigwarden now looks for the speed first.
- Not tried: an interrupted transfer on a real radio, bootloaders 3.00.02 and 4.00.01, other alternative firmware, reception and transmission with alternative firmware.
- A UV-K5 with firmware 2.01.17 announced itself without a bootloader version and was refused, as intended.

## Sources

- Write command, version check and erasure: disassembly of the bootloader dumps in github.com/amnemonic/Quansheng_UV-K5_Firmware, which also archives the maker's firmware
- Frames: k5prog (github.com/sq5bpf/k5prog); file format: github.com/egzumer/uv-k5-firmware-custom. Read for the format; no code copied
- Alternative firmware: github.com/egzumer/uv-k5-firmware-custom, github.com/armel/uv-k5-firmware-custom (F4HWN)
- [1] https://spectrum.ieee.org/quansheng-uv-k5-hacking
- [2] https://github.com/OK2MOP/MD1702-tools
- [3] https://github.com/LibreDMR/OpenGD77_UserGuide/blob/master/OpenGD77_User_Guide.md
