# Radio memory programming

Handhelds without CAT usually have a programming cable that reads and writes their whole memory (clone mode). rigwarden uses it to back up a radio, plan channel edits and write them back. Writing channels does not key the transmitter.

## Tools

| Tool | Purpose |
| --- | --- |
| memory_radios | Radio definitions, rigs with a programming cable, write switch and latest backup of each |
| memory_backup | Read a radio's memory into a stored image |
| memory_channels | Used channels of an image |
| memory_plan | Edits on the latest backup: changes, clears or CHIRP CSV rows; nothing is sent |
| memory_write | Write a plan after the operator confirms it |
| memory_verify | Read the radio back after a write and compare it byte for byte with the written image |
| memory_diff | Channel differences between two images |
| memory_export | An image as a CHIRP .img file on the host, or as CHIRP CSV text |

A normal session: `memory_backup`, `memory_channels`, `memory_plan`, `memory_write`, then `memory_verify` with the written image. Radios that do not confirm the data they receive (the FT-70D) report `verified: false` from `memory_write`; only `memory_verify` shows what they hold.

Without the server, `python -m rigwarden radio-read yaesu-ft70d /dev/serial/by-id/usb-26aa_001b_000000000000-if00 ft70d.img` reads a radio into a CHIRP .img file and lists its channels. It only reads. A read that fails its checksum is taken once more (press BAND again on the FT-70D) before the command gives up.

On Linux the FT-70D in ADMS mode shows up as a USB serial port (USB id 26aa:001b, driver cdc_acm, a ttyACM device); out of ADMS mode it shows up as 26aa:0001 with no serial port. The user needs to be in the `dialout` group. Name the port by its `/dev/serial/by-id/` path rather than ttyACM0: other radios on the same computer (an AnyTone, for one) also get ttyACM numbers, and the numbers change with the order of plugging in.

The DM-1702 (USB id 0483:5780) shows up on Linux as a USB printer, `/dev/usb/lp0`, not as a serial port; use that path as `port`. It usually belongs to the `lp` group, so your user needs to be in it, and pyserial is not needed. Software such as MD1702-tools installs a udev rule that keeps the printer driver off the radio; there is no lp device then, and `usb:0483:5780` as `port` reaches the radio through its raw USB device (`/dev/bus/usb/...`, which that rule opens to the `dialout` group). rigwarden never detaches the driver itself, so with an lp device present use that one. Programming the DM-1702 has not been tried on other systems.

Plug the radio directly into the computer. Through a USB hub the FT-70D was seen to receive nothing or to drop off the bus when BAND was pressed; on a port of the computer itself the same radio and cable read and wrote correctly.

## Station config

```json
{"id": "ht", "name": "FT-70D", "known_radio": "yaesu-ft70d",
 "memory": {"radio": "yaesu-ft70d", "port": "/dev/serial/by-id/usb-26aa_001b_000000000000-if00", "write": false}}
```

`radio` names a definition, `port` the cable's serial port, and `write` stays false until you want writes to that radio. `radio_dir` at the top level adds a folder of your own definitions; one with the same id as a built-in replaces it. Install pyserial with `pip install 'rigwarden[radio]'`.

A UV-82 and a UV-82HP answer alike and differ in how they store power, so only a firmware version known to be a UV-82's is written. Some radios hide theirs and report `???????`. Check such a radio by hand: menu 2 (TXP) in frequency mode offers HIGH and LOW on a UV-82, and HIGH, MID and LOW on a UV-82HP. For a UV-82, add `"firmware"` to the rig's `memory` block with the version exactly as `memory_backup` shows it:

```json
{"id": "uv82", "name": "UV-82",
 "memory": {"radio": "baofeng-uv-82", "port": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "write": false, "firmware": "???????"}}
```

It vouches for that one radio. Another radio on the same cable needs its own check and its own rig entry.

## What stops a write

1. `memory.write` is false for the rig.
2. The plan has a problem: a channel the radio cannot hold, or one that transmits outside the licence profile. A channel set to duplex `off` cannot transmit, and a transmit frequency outside the radio's own transmit ranges is allowed because the radio refuses to key there.
3. The plan was not made from the rig's latest backup.
4. The operator does not type the code shown with the changes. The client asks through MCP elicitation; a client that cannot ask gets an error, and nothing is written. A wrong code or a decline discards the plan.

The protocols add their own checks. Where single blocks can be read (UV-K5, UV-5R, UV-82, D878UVII), only changed blocks are written, each is read first and must still match the backup, and bytes outside the writable area (settings, calibration) are never sent. The UV-K5 and the D878UVII are read back after writing. The UV-K5 and the UV-82 are written only when their firmware version is one the definition knows, or for the UV-82 one the operator vouched for in `memory.firmware`. The FT-70D takes a whole image, so its marker and checksum must be right.

The DM-1702 is checked, written and read back in the same way as the D878UVII, but in whole 4 KB blocks, and only with V02 or L02 firmware: a write to a radio with L05 firmware is reported to have damaged it.

## Radios

| Definition | Radio | Protocol | Channels | Notes |
| --- | --- | --- | --- | --- |
| quansheng-uv-k5 | Quansheng UV-K5 (stock firmware) | quansheng-k5 | 1-200 | Turn the radio on before plugging in the cable |
| baofeng-uv-5r | Baofeng UV-5R | baofeng-uv5r | 0-127 | Plug in the cable, then turn the radio on |
| baofeng-uv-82 | Baofeng UV-82, UV-82C | baofeng-uv5r | 0-127 | As the UV-5R; a UV-82HP can be read but not written |
| baofeng-dm1702 | Baofeng DM-1702 | baofeng-dm1702 | 1-372 | Existing channels only: FM in full, DMR renamed and retuned; channel 85 is left alone; not checked on a radio yet |
| yaesu-ft70d | Yaesu FT-70D | yaesu-clone | 1-900 | ADMS mode; the radio starts each transfer: BAND to send, MODE to receive |
| anytone-d878uv2 | AnyTone AT-D878UVII | anytone | 1-4000 | FM channels in full; DMR channels renamed and retuned only; zones and scan lists read, never written |

Each definition lists its notes and sources (`memory_radios`).

## Adding a radio

Many radios are relabelled versions of a built-in one. Start from it:

```
python -m rigwarden radio-new --like baofeng-uv-5r --id retevis-rt5r --vendor Retevis --model RT-5R my-radios/retevis-rt5r.json
```

Then check it against a backup of the real radio, from rigwarden or a CHIRP .img:

```
python -m rigwarden radio-check my-radios/retevis-rt5r.json backup.img
```

It lists every channel and rewrites each one as new. Compare the list with the radio's display. Problems point at a wrong field. Bytes that differ after rewriting are a hint only, because radios pad names and keep spare bits differently. Fix the ranges, power levels and identification for the radio, put the file in your `radio_dir`, and set `write` only after a backup, a planned change and a check on the radio.

A radio with a new clone protocol needs a class in `rigwarden/memory/protocols.py` (a `CloneProtocol` with `download` and `upload`, added to `PROTOCOLS`), a simulated radio in `tests/radio_fakes.py`, and protocol tests. CHIRP's drivers (github.com/kk7ds/chirp) document most radios, but they are GPL-3: read them to learn the protocol and memory map, and write the definition and code yourself.

## Definition format

A definition is JSON with `"format": "rigwarden-radio/1"`. Offsets are bytes in the image; numbers in Hz.

- `id`, `vendor`, `model`, `notes`, `sources`
- `chirp`: vendor, model and class name written into exported .img files, and `firmware_key` if CHIRP wants the firmware in its metadata
- `protocol`: `name` plus the protocol's settings (baud, identification bytes, write ranges, block sizes)
- `image`: `size`, optional `magic` (`at`, `hex`) the image must carry, optional `checksums` (`start`, `stop`, `at`: sum of bytes start to stop, low 8 bits, stored at `at`)
- `rx_ranges_hz`, `tx_ranges_hz`: where the radio receives and where it can transmit at all
- `channels`:
  - `first`, `count`: memory numbers as the radio shows them
  - `tables`: `record` and any other table, each `offset` and `stride`; stride 0 is one value for all channels; `runs` continues a split table elsewhere (`from`: channel index, `offset`); `bit_stride` makes a bitmap, one bit (or more) per channel
  - codecs: `num` = `at`, `size`, `type` (`uint` or `bcd`), `endian`, `unit_hz`, optional `steps_hz` to restore a step the unit cuts (6250 for frequencies kept in kHz); `bits` = `byte`, `shift`, `width`; both take `table` (default `record`)
  - `freq`: a num
  - `tx`: `absolute` (`freq` num for the transmit frequency, all-FF means no transmit, `split_above_hz`) or `offset` (`offset` num, `duplex` bits, `values` for "", "+", "-", "split", optional `off` value whose offset equals the frequency, `zero_offset_is_simplex`); either takes `inhibit` bits for a receive-only flag
  - `mode`, `skip`: `fields` (named bits) and `values` (each value one combination or a list; the first is written, any is recognised). Modes: FM, NFM, AM, NAM, DN, DMR; `mode.read_only` lists modes that are decoded and kept but never written to a new channel. Skip values: `skip` and `scan`
  - `tones`: `code16` (16-bit tx/rx nums: values in `none` mean no tone, CTCSS as tenths of Hz from `ctcss_min`, DCS as list index + 1 with `reversed_add` for reversed), `flag_index` (code and type bits per direction, `types` for none, ctcss, dcs, dcs_reversed), `type_index` (type bits, a CTCSS index with `ctcss_index_offset` and a DCS num holding the octal code as binary, plus `inverted_add`, per direction; optional `squelch` bits set to `tone` or `carrier`), `bcd16` (16-bit tx/rx nums whose hex digits are the tone: 0885 is 88.5 Hz, 8023 is DCS 023, C023 the same reversed; `none` as in `code16`) or `single_tone` (one tone index, one DCS index, a `mode` bits field with a `modes` list of [tx, rx] kinds, and `polarity`); `dcs` picks `standard` or `standard+645`
  - `name`: `table`, `at`, `length`, `pad`, optional `tail` and `tail_fill`, `charset`, `upper`, and `also` operations when the name changes
  - `power`: `bits` and `levels` (`name`, `watts`, `value`)
  - `derived`: bits that follow the frequency (`from_freq` [low, high, value] rows and a `default`)
  - `empty_when`: conditions (`bits` equals, `raw` bytes in a hex list, `num` in a list, equal to the channel index or, with `at_most_index`, a channel count); any one means the slot is unused
  - `create`, `clear`: operations (`fill` a table entry, set `bits`) for a new channel and for clearing one; or `edit_only`, the reason why channels can only be changed
  - `locked`: channel numbers that are reported but never changed, each with the reason
  - `refuse_clear_if`: conditions with a `reason`, including `references` (slots pointing at channels, as banks, zones and scan lists hold; `groups` and `group_stride` for many lists)

The `baofeng-uv5r` protocol takes `idents` (identification magics, tried in order), `write_ranges` and optional `firmware_markers`: when given, only a radio whose firmware version contains one of them is written. Use it where a model with another channel layout answers to the same magic.

The `anytone` protocol takes `models` (as the radio identifies itself) and `segments`: each part of the radio's memory kept in the image, a plain block (`size`) or `count` items of `item_size` bytes (`per_bank` of them `bank_stride` apart), with `enabled_by` naming the bitmap segment that says which items exist, and `writable` for the segments a write may change.

The `baofeng-dm1702` protocol takes `blocks`: the IDs of the radio's 4 KB codeplug blocks in image order, null where the image has none (the radio keeps a block at any address and its ID in the block's last byte); `writable`: the IDs a write may change; and `write_firmware`: the beginnings of the firmware versions it may write to.
