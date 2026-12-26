# Radio memory programming

Handhelds without CAT usually have a programming cable that reads and writes their whole memory (clone mode). rigwarden uses it to back up a radio, plan edits of its channels and settings and write them back. Writing does not key the transmitter.

## Tools

| Tool | Purpose |
| --- | --- |
| memory_radios | Radio definitions, rigs with a programming cable, write switch and latest backup of each |
| memory_backup | Read a radio's memory into a stored image |
| memory_backups | Every backup of a radio, newest first |
| memory_channels | Used channels of an image |
| memory_settings | Settings of an image (menu settings, VFOs, DTMF codes, texts) with the values each takes |
| memory_lists | Lists of an image beside its channels (zones, scan lists, contacts, messages), on radios whose definition has them |
| memory_plan | Edits on the latest backup: channel changes, clears, CHIRP CSV rows, settings and list entries, or an earlier backup put back; nothing is sent |
| memory_write | Write a plan after the operator confirms it |
| memory_verify | Read the radio back after a write and compare it byte for byte with the written image |
| memory_diff | Channel, setting and list differences between two images |
| memory_export | An image as a CHIRP .img file on the host, or as CHIRP CSV text |

A normal session: `memory_backup`, `memory_channels`, `memory_plan`, `memory_write`, then `memory_verify` with the written image. Radios that do not confirm the data they receive (the FT-70D) or store it only when they restart (the D878UVII) report `verified: false` from `memory_write`; only `memory_verify` shows what they hold. A D878UVII restarts after each transfer and was back after 18 to 100 s; the next one waits 110 s.

To undo a write, or to put a radio back as it was, plan with `restore` and the image id of an earlier backup (`memory_backups`): `{"rig_id": "uv82", "restore": "c360b844e5c4"}`. Take a fresh `memory_backup` first, as for every plan. Everything rigwarden can write goes back, bytes nobody has documented included; calibration and band limits stay as the radio has them. A channel or VFO that transmits outside the licence profile does not stop a restore when the backup holds it like that: the plan warns about it instead. A backup read with another firmware version is refused.

A UV-82 did not answer a read that began right after another one, so on the UV-5R, UV-82 and UV-10R rigwarden leaves 5 seconds between two transfers. `memory_verify` straight after `memory_write` takes that much longer.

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

A UV-10R needs the same check. It is sold with two and with three power levels, and versions such as `HN5RV011` are found on radios of either kind. `baofeng-uv-10r` is for the kind whose menu 2 offers HIGH, MID and LOW: set `"firmware": "HN5RV011"` (or whatever `memory_backup` shows) once you have seen all three.

`firmware` vouches for that one radio. Another radio on the same cable needs its own check and its own rig entry.

## Settings

`memory_settings` lists what an image holds beside its channels: the name of each setting, its value, the values it takes, and its group (`menu`, `vfo`, `dtmf`, ...). Plan a change with those names, alone or together with channel edits:

```json
{"rig_id": "uv82", "settings": {"squelch": 4, "transmit_timeout": 60, "power_on_line_1": "W1AW"}}
```

Fields that belong to one channel (busy lock, PTT-ID, DMR colour code and time slot, tuning step) are in the channel's `extra`: `{"number": 5, "extra": {"busy_lock": true}}`. `memory_radios` lists them per radio as `channel_extra`.

Some radios keep channels outside the numbered ones. They have a name instead of a number, follow the numbered ones in `memory_channels`, and are planned the same way, licence check included: `{"number": "Home7", "freq_hz": 145500000}`. `memory_radios` lists them as `special_channels`:

- **FT-70D**: `Skip901` to `Skip999` (frequencies the scan passes over), `L1`, `U1` to `L50`, `U50` (limits of the programmable memory scan) and `Home1` to `Home12` (one per band, never empty). The licence check covers the whole signal, so a scan limit right on a band edge is refused; put it inside the band.
- **DM-1702**: `VFO1`, `VFO2`.
- **UV-K5, UV-K6**: `F1A`, `F1B` to `F7A`, `F7B`, the VFOs A and B on each band. Each stays inside its band.

The banks of the FT-70D are the list `banks` (`memory_lists`): `{"lists": {"banks": {"1": {"name": "LOCAL", "members": [5, 12, 13]}}}}` in a plan names bank 1 and makes these its members, in no particular order. A memory in a bank can be cleared in the same plan that takes it out of the bank. The setting `priority_channel` takes a memory number, a scan limit such as `"L1"`, or null.

Some of the image is shown and never written:

- **Transmit limits** (`limits`): band limits and transmit unlocks. The licence check counts on them to know where a radio can transmit.
- **Calibration**: squelch thresholds, power and battery tables. A wrong value degrades the radio, and only its own backup restores it.
- **Voice scrambling**: it hides what is said, which amateur bands do not allow.
- **`not_editable`**: documented parts that no tool edits yet, with the reason.
- **`undocumented_bytes`**: how many bytes nobody has documented. They stay as the radio had them. `radio-check` lists where they are.

A stored value outside the documented ones is shown as `stored` with its bytes and kept until you set the field. A channel with such a power shows it as `"stored 2"`; that points at another model than the definition is for, so find out which one it is before writing.

What each image holds:

| Definition | Settings | In a channel's `extra` | Read only | Not edited yet |
| --- | --- | --- | --- | --- |
| baofeng-uv-5r, baofeng-uv-82, baofeng-uv-10r | menu, both VFOs, DTMF and PTT-ID codes, power-on text | busy lock, PTT-ID | band limits, squelch thresholds, firmware texts | FM preset, DTMF control codes |
| quansheng-uv-k5 | menu, side keys, scan lists, DTMF codes and contacts, FM presets, power-on text; the 14 VFOs as special channels | busy lock, reverse, PTT-ID, DTMF decoding, step, scan lists | transmit bands, scrambler | power-on password, calibration |
| baofeng-dm1702 | radio name and DMR ID, display, audio, side keys, DTMF PTT ID; lists: zones, contacts, group lists, messages, scan list names; the two VFOs as special channels | contact, color code, time slot, group list, scan list, tight squelch | channels of a scan list, encryption | emergency systems, encryption keys, lone worker, GPS systems, calibration |
| yaesu-ft70d | set mode, digital, scan, DTMF memories, priority channel, password; the 24 banks as a list; home, skip search and PMS channels as special channels | AMS or fixed mode, RF squelch, attenuator, bell, clock shift, name display, step, scan type, PR frequency | | VFO states, P1 and P2 keys, the reverse tone, pager and similar squelch types of a channel |
| anytone-d878uv2 | menu, keys, tones, both VFOs, APRS, alarms, DTMF, 2-tone and 5-tone codes, FM broadcast, power-on text and password; 21 lists: zones, scan lists, contacts, group lists, own IDs, roaming, messages, hot keys and more | DMR contact, colour code, time slot, ID, lists, APRS, signalling and flags | encryption, and the times whose unit is not certain | VFO tones; not in the image at all: encryption keys, call sign database, pictures, and the block with the frequency range, serial number and test mode |

On a UV-5R with firmware before BFB291, voice prompts, tuning steps, squelch thresholds and band limits are stored differently and are left out.

## What was tried on a real radio

| Radio | Written to a real radio | Only tried on a simulated radio |
| --- | --- | --- |
| UV-82 | receive-only channel 127 added and cleared; squelch and the first power-on line changed and restored; every read-back matched byte for byte. Whether the radio then behaved accordingly was not checked | shifts, tones and power of a channel; the other settings, among them VFO tones |
| UV-10R | firmware HN5RV011: channel 127 added, receive only at Mid power, and squelch changed; the old memory put back. Every read-back matched byte for byte. The radio's screen and its behaviour were not checked | channels at High or Low power or that transmit, tones, the other settings, among them VFO tones |
| FT-70D | channel 900 added (frequency and name) and cleared; the memory read back matched byte for byte | the other channel fields, settings, banks, skip search, PMS and home channels. They read sensibly from a real radio's memory |
| UV-5R | nothing | everything |
| UV-K5, UV-K6 | UV-K6 with firmware 2.01.36: receive-only channel 200 added at Low power and cleared; squelch and the first power-on line changed and restored; every read-back matched byte for byte. The restart after a write, the screen and the behaviour were not checked | on the UV-K6 the VFOs, tones, transmit offsets, other modes and powers and the other settings; on a UV-K5 everything |
| DM-1702 | firmware V02.02.022: channel 14 renamed; a receive-only DMR channel, a zone, a contact, a group list and a message added; FM squelch, the second start-up line, a scan list name and the power of VFO1 changed. Each was kept over the radio's restart, nothing else in the codeplug area changed, and the first content was put back byte for byte. What the radio shows for them was not checked | shifts, tones, power and the other DMR fields of a channel, the other settings and VFO fields, clearing entries. How a channel names its transmit contact is unconfirmed |
| D878UVII | version V100: channel 1 renamed, a contact added (name, private call, DMR ID, with the tables that find it) and cleared, squelch A changed; the old memory put back. Full reads of the 86 banks that can be written showed these changes and no other, and then the first copy again. The radio's screen and its behaviour were not checked | every other field of a channel, new channels, the other settings, VFOs and the other 20 lists. They read sensibly from that radio's memory |

`tried_on_radio` in each definition holds this record, field by field, and `memory_radios` shows it with `not_tried_on_radio`, the kinds nobody has tried at all. A plan that writes any other field or setting carries a warning that names it, and the operator sees it above the code that confirms the write. It is not refused: take a fresh backup, write one small change first, and check the radio before going on.

## Alternative firmware

The firmware of a Quansheng UV-K5, UV-K6 or UV-5R Plus can be replaced from a file, for example by egzumer or F4HWN, and by the maker's firmware again. `FIRMWARE.md` describes how the radio takes it, the steps, the checks and what was tried, and says why the Baofeng radios are left out.

| Tool | Purpose |
| --- | --- |
| firmware_files | Files in `firmware_dir` with version and SHA-256, and for each radio how its firmware is replaced or why not |
| firmware_listen | Name the bootloader of a radio in update mode; nothing is sent |
| firmware_plan | Choose the new firmware and the maker's firmware for the way back; nothing is sent |
| firmware_write | Replace the firmware after the operator confirms it |

## What stops a write

1. `memory.write` is false for the rig.
2. The plan has a problem: a value the radio cannot hold, a read-only setting, a list entry, channel or setting that would name an unused channel or entry, or a channel, changed VFO or changed list entry that transmits outside the licence profile. A channel with its frequencies swapped (reverse) or in talkaround must be allowed on its receive frequency as well. A channel set to duplex `off` cannot transmit, and a transmit frequency outside the radio's own transmit ranges is allowed because the radio refuses to key there.
3. The plan was not made from the rig's latest backup.
4. The operator does not type the code shown with the changes. The client asks through MCP elicitation; a client that cannot ask gets an error, and nothing is written. A wrong code or a decline discards the plan.

The protocols add their own checks. Where single blocks can be read (UV-K5, UV-K6, UV-5R, UV-82, UV-10R, D878UVII), only what the change needs is written, it is read first and must still match the backup, and bytes outside the writable area (calibration, transmit limits) are never sent. The UV-K5 and the UV-K6 are read back after writing; they send no usable checksum, so each block is read until two answers agree. The UV-K5, the UV-82 and the UV-10R are written only when their firmware version is one the definition knows, or for the UV-82 and UV-10R one the operator vouched for in `memory.firmware`. The FT-70D takes a whole image, so its marker and checksums must be right.

The D878UVII stores what it was sent only when it restarts, and drops it when a block is read after the first write. It replaces a bank of its memory (128 KB) as a whole: what was not sent again is erased. So rigwarden reads each bank that a change touches, sends it back complete, parts it does not know included, and leaves the check to `memory_verify`. This has been proven on version `V100`, which `memory_backup` shows. A radio that reports another version is written only when `memory.firmware` names that version; take a copy of it with AnyTone's own software before that.

The DM-1702 is checked, written and read back block by block as well, but in whole 4 KB blocks, and only with V02 or L02 firmware: a write to a radio with L05 firmware is reported to have damaged it.

## Radios

| Definition | Radio | Protocol | Channels | Notes |
| --- | --- | --- | --- | --- |
| quansheng-uv-k5 | Quansheng UV-K5, UV-K6 (stock firmware) | quansheng-k5 | 1-200 | Turn the radio on before plugging in the cable; a UV-K6 started with the plug in stayed dark. The restart that ends a write is untried. After a write, pull the plug and turn the radio off and on once; plug in again only while it is on. |
| baofeng-uv-5r | Baofeng UV-5R | baofeng-uv5r | 0-127 | Plug in the cable, then turn the radio on |
| baofeng-uv-82 | Baofeng UV-82, UV-82C | baofeng-uv5r | 0-127 | As the UV-5R; a UV-82HP can be read but not written |
| baofeng-uv-10r | Baofeng UV-10R with HIGH, MID and LOW | baofeng-uv5r | 0-127 | As the UV-5R; written only with `memory.firmware` set after checking menu 2 |
| baofeng-dm1702 | Baofeng DM-1702 | baofeng-dm1702 | 1-372 | Channels are kept without gaps and can be added up to 84; channel 85 is left alone; tried on V02.02.022 |
| yaesu-ft70d | Yaesu FT-70D | yaesu-clone | 1-900 | ADMS mode; the radio starts each transfer: BAND to send, MODE to receive |
| anytone-d878uv2 | AnyTone AT-D878UVII | anytone | 1-4000 | Channels, lists and settings; a new DMR channel must name its contact, ID, colour code and time slot. The radio restarts when a transfer ends. Reads and writes checked on version V100; another version is refused |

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

It lists every channel and setting, rewrites each one as new, and shows which bytes the definition does not describe. Compare the list with the radio's display and menus. Problems point at a wrong field. Bytes that differ after rewriting are a hint only, because radios pad names and keep spare bits differently. Fix the ranges, power levels and identification for the radio, put the file in your `radio_dir`, and set `write` only after a backup, a planned change and a check on the radio.

A radio with a new clone protocol needs a class in `rigwarden/memory/protocols.py` (a `CloneProtocol` with `download` and `upload`, added to `PROTOCOLS`), a simulated radio in `tests/radio_fakes.py`, and protocol tests. CHIRP's drivers (github.com/kk7ds/chirp) document most radios, but they are GPL-3: read them to learn the protocol and memory map, and write the definition and code yourself.

## Definition format

A definition is JSON with `"format": "rigwarden-radio/1"`. Offsets are bytes in the image; numbers in Hz.

- `id`, `vendor`, `model`, `notes`, `sources`
- `after_write`: what the operator has to do with the radio after a write, shown in the plan, above the code that confirms it and in the answer to the write
- `firmware_update`: how the firmware is replaced (`loader`, `bootloaders`, `how`, `tried`), or `why_not`. `radio-new` leaves it out: what holds for one radio may ruin a relabelled one
- `tried_on_radio`: what was written to a real radio of this kind and read back, for any of `channels`, `special_channels`, `settings` and the names of `lists`: `{"channels": {"fields": ["freq_hz", "name", "clear"], "result": "2026-12-23: channel 900 added and cleared; the memory read back matched byte for byte"}}`. `fields` names the channel fields, settings or list fields that were really written, `clear` that an entry was emptied. Leave out the rest, however similar; a plan that writes it then carries a warning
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
  - `mode`, `skip`: `fields` (named bits) and `values` (each value one combination or a list; the first is written, any is recognised). Modes: FM, NFM, AM, NAM, DN, DMR; `mode.read_only` lists modes that are decoded and kept but never written to a new channel, `mode.needs` the extra fields that a channel must give when it is made in a mode or changed to it. Skip values: `skip` and `scan`
  - `tones`: `code16` (16-bit tx/rx nums: values in `none` mean no tone, CTCSS as tenths of Hz from `ctcss_min`, DCS as list index + 1 with `reversed_add` for reversed), `flag_index` (code and type bits per direction, `types` for none, ctcss, dcs, dcs_reversed), `type_index` (type bits, a CTCSS index with `ctcss_index_offset` and a DCS num holding the octal code as binary, plus `inverted_add`, per direction; optional `squelch` bits set to `tone` or `carrier`), `bcd16` (16-bit tx/rx nums whose hex digits are the tone: 0885 is 88.5 Hz, 8023 is DCS 023, C023 the same reversed; `none` as in `code16`) or `single_tone` (one tone index, one DCS index, a `mode` bits field with a `modes` list of [tx, rx] kinds, and `polarity`); `dcs` picks `standard` or `standard+645`
  - `name`: `table`, `at`, `length`, `pad`, optional `tail` and `tail_fill`, `charset`, `upper`, and `also` operations when the name changes
  - `power`: `bits` and `levels` (`name`, `watts`, `value`)
  - `extra`: further fields of a channel, declared like `settings` with `at` counted in the entry of `table` (default `record`); the kind `mode_variant` gives `values` as combinations of the `mode` fields, by variant and mode, for a mode that comes in several forms; `transmits_on_receive` marks a switch that makes the radio transmit on the receive frequency
  - `derived`: bits that follow the frequency (`from_freq` [low, high, value] rows and a `default`)
  - `empty_when`: conditions (`bits` equals, `raw` bytes in a hex list, `num` in a list, equal to the channel index or, with `at_most_index`, a channel count); any one means the slot is unused
  - `create`, `clear`: operations (`fill` a table entry, set `bits`) for a new channel and for clearing one; or `edit_only`, the reason why channels can only be changed
  - `stored_count`: a num with the number of channels in use, on a radio that keeps them without gaps: only the next channel can be added and only the last cleared
  - `locked`: channel numbers that are reported but never changed, each with the reason
  - `refuse_clear_if`: conditions with a `reason`, including `references` (slots pointing at channels, as banks, zones and scan lists hold; `groups` and `group_stride` for many lists). A plan checks them after its settings, so it may clear a channel and drop the reference together
  - `special`: a list of channel sets with names, stored like the numbered ones. `id`, `label`, `names` (one or more, `{n}` replaced by `first` to `first` + `count` - 1), `tables` (its own `record` and others), `without` (groups and extra fields it does not have), its own `empty_when`, `create` and `clear` where they differ (without `clear` a channel is never emptied), `ranges_hz` (one range per number that its channels stay in), `ascending` (one channel per band, so their frequencies stay in order) and `index` (what references elsewhere call its first channel)

- `settings`: one entry per setting, `"name": {"label", "group", "kind", "at", ...}`. `at` is the image offset, `size` the length in bytes (default 1), `shift` and `width` pick bits of one byte. Kinds:
  - `number`: `min` and `max` or a list of `ranges`, in the unit shown; value = stored * `scale` + `add`; `stored` is `uint` (default, with `endian`), `bcd` or `digit_bytes` (one decimal digit per byte); `special` names stored values, such as `{"off": 0}`; `unit` is shown
  - `choice`: `values`, a list in stored order or an object of name and stored value
  - `bool`: stored 1 for true, or 0 with `inverted`
  - `text`: `charset` and `pad`; `digits`: `digits` gives the character for each stored value (a space marks an unused one), `pad` ends the code, and `packed` stores two of them per byte, the first in the upper half; `digits_when` (`at`, `size`, `match`, `digits`) gives other characters for radios with a matching text in the image. `length_at` is a byte that holds the length of a text or code, `full` asks for all characters or none, `pattern` is a regular expression a text must match
  - `channel`: a memory number, stored counting from 0; `none` is the stored value for no channel, `sets` the special channels it may name too
  - `tone`: a tone stored as in the `code16` scheme, with its keys
- Any kind also takes `count` with `stride`, and `first` or a list of `items`, to declare several alike (`{n}` in the name and label is replaced); `copies` (offsets that hold the same value); `also` (bits or `hex` bytes written with it); `from_freq` (bits that follow a frequency); `differs_from` (a setting that must hold another value); `when` (`at`, `size`, `match`: only for radios with a matching text in the image, such as a firmware version); `note`; and `read_only` with the reason
- `lists`: zones, scan lists, contacts, messages and the like, `"name": {"label", "max", "tables", "used", "fields"}`:
  - `first` (default 1) and `max`: the entries' numbers; `tables`: as for channels, one entry per number
  - `used`: `count` (`at`, `size`, `endian`: how many entries are stored; they are kept without gaps, so only the next one can be added and only the last removed) or `bitmap` (`at`, one bit per entry, `inverted` when 0 means used) or `flags` (`at`, one byte per entry, with the values for `used` and `free`) or `unless` (`table` and `hex`: the bytes a free entry holds, which must also be its `blank` fill) or `always` (entries that are always there)
  - `blank`: what a new or removed entry holds, per table: `fill` (a byte value) and `set` (`hex` bytes by position)
  - `fields`: declared like `settings`, with `at` counted in the entry of `table` (default the first one); `needed` marks one a new entry must give. The kind `members` holds numbers of channels or of entries of another list (`of`), or plain numbers such as DMR IDs (`numbers`: lowest and highest): `at`, `size`, `max`, `stride`, `add` (what is stored for the first number) and one of `end` (the value that ends the list), `count_at` (the byte with their number) or `free` (an empty slot; members then keep their slots, in no order). With `free`: `keep_mask` (a slot with one of these bits names something else and is kept) and `shown` (`at`, `stride`: a pointer per entry to a used slot, as a byte offset; `if_set` leaves an unset one alone). The kind `flag` is one bit per entry in a bitmap at the image offset `at`, off for a new entry. A number with `within` is a place in the members field of that name and cannot lie beyond the last one
  - `transmits`: `freq` (a field) and `mode`: a frequency the radio may transmit on, so a changed entry gets the licence check
  - `order`: tables the radio finds entries by, rewritten when the list changes: `at`, `size`, `endian`, `by` (the field they are sorted by), `add` (what is stored for the first number), `tag` (`field` and `shift`: a choice stored in the upper bits) and `free` (what fills the rest). Three more forms, named by `form`, store entries counted from 0:
    - `kept`: `at`, `size`, `free`: the numbers in the order the radio had them, new ones at the end
    - `keys`: `at`, `size`, `by`, `flag` (`field` and `value`): the BCD digits of a field one bit up, the lowest bit set when a choice holds that value, then the entry's number; sorted, FF fills the rest
    - `chain`: `at`, `stride`, `next`, `number` (bytes in a record): records that name an entry and the next record, FF after the last; such a list is kept without gaps
  - `counts`: `at`, `size`, `endian`: how many entries there are, or only those whose `field` has a `value`
  - `current`: `field`, `entry`, `member`: where the image keeps the entry and slot the radio is on; both stay on one that exists
  - a number in `settings`, `extra` or `fields` may carry `refers_to` (`channels` or a list's name); for a channel's field, `refers_in` lists the modes in which the radio uses it
- `settings_like`: take the settings, `vfos` and `areas` of a built-in definition; own entries come on top, `null` leaves one out
- `vfos`: `name` and the settings that hold its `freq`, `shift` (off, +, -), `offset`, `power` and `bandwidth` (wide, narrow), so that a changed VFO gets the licence check
- `areas`: `at`, `size`, `holds`, `why`: documented parts of the image that no tool edits
- `image.block_checksums`: sums inside the image (as `checksums`), updated only when their block changes

Declare only what is documented or what you have checked on the radio: back the radio up, change one setting on it, back it up again and compare the two images byte by byte (`cmp -l`).

The `baofeng-uv5r` protocol takes `idents` (identification magics, tried in order), `write_ranges` and optional `firmware_markers`: when given, only a radio whose firmware version contains one of them is written. Use it where a model with another channel layout answers to the same magic.

The `anytone` protocol takes `models` (as the radio identifies itself) and `segments`: each part of the radio's memory kept in the image, a plain block (`size`) or `count` items of `item_size` bytes (`item_step` apart in the radio unless that is their size, `per_bank` of them to a bank, banks `bank_stride` apart), and `writable` for the segments a write may change. `enabled_by` names the segment that says which entries are in use: a bitmap, or with `flag_bits` 8 a byte for each, where `flag_value` (default 1) means in use; an item holds `entries` of them (default 1). With `packed` the items are a table without gaps, as long as the number of entries in use and one more. `write_versions` lists the versions, as the radio identifies itself, that writing has been proven on; any other is written only when `memory.firmware` names it.

The `baofeng-dm1702` protocol takes `blocks`: the IDs of the radio's 4 KB codeplug blocks in image order, null where the image has none (the radio keeps a block at any address and its ID in the block's last byte); `required`: the IDs without which a radio is refused; `writable`: the IDs a write may change; and `write_firmware`: the beginnings of the firmware versions it may write to.
