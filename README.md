# rigwarden

Station MCP server and operator skill for amateur radio.

It receives, plans and logs, and it can program handhelds. It transmits only with a radio for which the operator has written limits into the station config, and only what the operator has confirmed; see `TRANSMIT.md`. Nothing else in it can key a transmitter: the rigctld client sends only commands from a fixed read and tune list, and the WSJT-X listener never sends a datagram.

## Tools

| Tool | Purpose |
| --- | --- |
| station_status | Frequency, mode, VFO, PTT state and meters of every CAT rig; WSJT-X link state |
| rig_capabilities | What each radio can do through a computer and what still needs a hardware test |
| licence_profile | The licence profile in force |
| check_transmission | Licence verdict for a proposed emission (advisory) |
| tune_rx | Set frequency and mode for listening, with readback check; refused while keyed |
| recent_decodes | WSJT-X decodes, marked untrusted |
| space_weather | NOAA SWPC Kp and 10.7 cm flux with their age |
| log_add, log_query, log_export_adi, log_import_adi | Local log, ADIF 3.1.7 |
| contest_list, contest_start, contest_stop | Contest sessions from rule files |
| contest_check | Dupe and new-multiplier check before working a station |
| contest_score | QSOs, dupes, points, multipliers, claimed score, QSOs needing attention |
| log_export_cabrillo | A contest session as a Cabrillo 3.0 log |
| memory_radios, memory_backup, memory_backups, memory_channels, memory_settings, memory_lists, memory_diff, memory_verify | Channels, settings and lists of radios on a programming cable |
| memory_plan, memory_write | Plan edits of channels, settings and lists, or put an earlier backup back, and write after the operator confirms |
| memory_export | A memory image as a CHIRP .img file or CHIRP CSV |
| firmware_files, firmware_listen, firmware_plan, firmware_write | Replace the firmware of a Quansheng UV-K5 family radio from a file on the host, after the operator confirms |
| remote_status, remote_press, remote_menu, remote_tune, remote_sweep | Operate a UV-K5 or UV-K6 with the Quansheng Dock firmware, except PTT |
| transmit_status, transmit_plan, transmit_start, transmit_run, transmit_stop | Transmit Morse within limits the operator sets, once or by a rule |
| emergency_plan | Notes the operator entered for an emergency |
| audit_tail | Hash-chained audit log of every call |

## Licence profiles

A profile lists segments, emission classes, power and bandwidth limits and the ID rule for one licence class in one jurisdiction. Anything not listed is refused. The station config pins the profile by SHA-256, so an edited profile is refused until the pin is updated on the host.

- `us-fcc-part97-extra-r2.json`: US Amateur Extra, lower 48 states, from 47 CFR 97.301, 97.305, 97.307, 97.313 and 97.119 (checked 2026-12-22). Leaves out 2200 m, 630 m, 60 m, 219-220 MHz and 23 cm and up.
- `template-national.json`: fill in from a national band table.
- `template-cept-tr6101-visitor.json`: operating abroad under CEPT T/R 61-01.

Print a digest for the pin with `python -m rigwarden profile-digest <profile>`.

## Logging and contests

QSOs reach the log three ways: `log_add`, WSJT-X QSO Logged messages (with `"log_qsos": true` in the `wsjtx` block) and N1MM-style contactinfo, contactreplace and contactdelete broadcasts from N1MM Logger+, DXLog.net and similar loggers (with an `n1mm` block; the default port is 12060). Both listeners only receive. QSOs from WSJT-X and N1MM are kept even when their contest exchange cannot be read; `contest_score` lists them under `unresolved`.

During a contest session every QSO is checked for dupes, given the next serial number when the sender gave none, and scored. `log_export_cabrillo` writes the session as Cabrillo 3.0 and `log_export_adi` with `contest_session` writes its QSOs as ADIF with CONTEST_ID, STX, SRX, STX_STRING and SRX_STRING.

A contest is a rule file (`rigwarden/contests/`, plus any `contest_dir` in the station config): bands, modes, the exchange both stations send, whether a station may be worked once per band or per band and mode, point rules and multipliers. Shipped: CQ WW CW and SSB, CQ WPX CW and SSB, IARU HF Championship, WW Digi. `examples/contest-template.json` explains the format.

Contests that score by country (CQ WW, CQ WPX, IARU HF) need `cty_dat`: the path to AD1C's country file, cty.dat from country-files.com, which is not shipped.

## Radios

Any rig with a Hamlib backend works through rigctld; what it supports is read from rigctld at run time (`rig_capabilities`). A rig entry with a `rigctld` block is a CAT rig; one without is a manual receiver that the server cannot tune or read. `known_radio` optionally attaches notes from earlier hardware checks (`rigwarden/rigs.py`): yaesu-ftdx3000, yaesu-ft70d, anytone-dmr-handheld, baofeng-uv-5r, quansheng-uv-k5.

## Memory programming

Radios with a programming cable (UV-K5, UV-K6, UV-5R, UV-82, UV-10R, FT-70D, AT-D878UVII so far) can be backed up, edited and written through a `memory` block on their rig entry. Writes are off until `memory.write` is true, every channel, changed VFO and changed list entry that can transmit must fit the licence profile, band limits and calibration are read only, and the operator confirms each write by typing a code. Radios are JSON definitions; `python -m rigwarden radio-new` and `radio-check` help add one. See `RADIOS.md`.

The Baofeng DM-1702 is defined too, with its settings, zones, contacts, group lists and messages; the channels of a scan list are shown only. On a radio with firmware V02.02.022 a channel, a zone, a contact, a group list, a message, two settings, a scan list name and the power of a VFO were written, read back and restored; the other fields have been written to a simulated radio only.

## Alternative firmware

A Quansheng UV-K5, UV-K6 or UV-5R Plus can be given another firmware, and the maker's again, through the `firmware_` tools or `python -m rigwarden firmware-flash`. This is off until `memory.flash` is true for the rig and `firmware_dir` names a folder with the files; rigwarden downloads none. No alternative firmware is known for the supported Baofeng radios. See `FIRMWARE.md`.

## Remote control

A UV-K5 or UV-K6 with the Quansheng Dock firmware can be tuned, swept, watched and operated by its keys over the programming cable, for receiving only: PTT is not offered. It is off until `memory.remote` is true for the rig. See `REMOTE.md`.

## Running

1. Start rigctld on loopback, for example `rigctld -m 1037 -r /dev/ttyUSB0 -s 38400 -T 127.0.0.1 -t 4532`.
2. Answer the questions of `python -m rigwarden setup station.json`; every one can be skipped, and running it again changes the file. Or copy `examples/station.example.json`, fill it in and pin the profile.
3. Run `python -m rigwarden serve station.json` as an MCP stdio server.
4. Install `skill/` as the operator skill.

## Tests

`python -m pytest` runs the suite against a real `rigctld -m 1` dummy rig, a scripted fault-injecting rigctld, built and captured WSJT-X datagrams, N1MM contact documents, a cty.dat extract, fixed SWPC payloads, and simulated radios for each clone protocol. Requires Hamlib utilities, pytest and hypothesis. Set `RIGWARDEN_CTY_DAT` to a full cty.dat to check lookups against it as well.

## Still needs real hardware

See `HARDWARE-TESTS.md`.
