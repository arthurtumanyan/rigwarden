# Phase 1 checks that need the real station (Stage 2, receive only)

Do these with the FTdx-3000 transmit path made impossible first: PTT line disconnected and no antenna tuner cycle.

1. **CAT link:** rigctld -m 1037 on the USB COM port at the radio's CAT rate (menu CAT RATE), then `station_status` shows reachable.
2. **Readback sweep:** `tune_rx` on every band from 160 m to 6 m in USB, LSB, CW, PKTUSB and FM; every call returns without a mismatch.
3. **Meters:** `station_status` meters while receiving: STRENGTH moves with signals; SWR, ALC and RFPOWER_METER_WATTS read zero on receive. Record the values.
4. **PTT reporting:** with the radio keyed by hand into a dummy load at minimum power, `station_status` shows ptt 1 and `tune_rx` is refused. Unkey.
5. **WSJT-X link:** WSJT-X UDP server set to 127.0.0.1:2237; `station_status` shows a heartbeat age and `recent_decodes` matches the Band Activity window.
6. **Handhelds:** confirm each radio's model and firmware, and record the jack pinout for audio into the sound card.
7. **Live SWPC:** `space_weather` returns Kp and flux with a small age (the parser has only been tested on saved payloads).
8. **WSJT-X logging:** with `log_qsos` on, log a QSO in WSJT-X (Log QSO, OK); it appears once in `log_query` with the same call, time, frequency and report. Repeat in a WW Digi session with WSJT-X in WW Digi mode and check the exchange in `contest_score`.
9. **N1MM logging:** N1MM Logger+ (or DXLog.net) broadcasting contacts to the rigwarden host on 12060: log, edit and delete a contact in a CQ WPX session; `log_query` follows each step and the serials match N1MM's.
10. **Cabrillo:** export the same session from rigwarden and from N1MM and compare the QSO lines field by field.

11. **Backups:** for each handheld on its cable, first `python -m rigwarden radio-read <radio> <port> <file>.img`, then `memory_backup` twice; both give the same image id. `memory_channels` matches the channels on the radio's display, and `memory_export` as img opens in CHIRP with the same channels.
12. **UV-K5 write:** with `memory.write` true, plan one change on an unused channel and confirm the code; the answer says verified and the radio restarts. The channel shows on the radio, and a new backup compared with `memory_diff` differs only there. Then plan one setting (`squelch`) and one text (`power_on_line_1`): both show on the radio. Write the old values back. Record the firmware version.
13. **UV-5R and UV-82 write:** the same on each, then turn the radio off and on, back up and compare; menu settings unchanged. Compare `memory_settings` with the radio's menus. Then plan `squelch` and `power_on_line_1` (with `power_on_display` on message), turn the radio off and on and check both, and write the old values back; the memory is the first backup again. Record the identification bytes and firmware version from `memory_backup`; for the UV-82 `firmware_supported` is true.
14. **FT-70D write:** ADMS mode with the radio plugged directly into the computer, press MODE until -WAIT-, then confirm the write; `memory_verify` with the written image (press BAND) reports matches true. Banks and the priority channel unchanged; a plan that clears a bank member is refused. Then plan `volume` (kept twice in the image) and `microphone_gain`, check both on the radio, and write the old values back.
15. **D878UVII:** `radio-read anytone-d878uv2 <port> d878.img` (expect a minute or two); the channel list matches the radio and the CPS, including the CTCSS and DCS codes. Add one FM channel in a free slot, write, check it on the radio, then clear it; a channel in a zone is refused. Record the firmware version from the read.
16. **Refusals:** a plan with a channel transmitting outside the licence profile is blocked; declining the confirmation or typing a wrong code writes nothing.
17. **DM-1702:** `lsusb` shows 0483:5780 and the kernel log a usblp printer. `radio-read baofeng-dm1702 /dev/usb/lp0 dm1702.img` (port `usb:0483:5780` where a udev rule keeps usblp off the radio) twice, without touching the radio in between: compare the files, and note any difference outside the channels (settings, calls, messages). Record the model, firmware and absent blocks. The channel list matches the display: which channels are DMR, receive only, wide or narrow, high or low power, the CTCSS and DCS codes (one reversed DCS code among them), and channels 84 to 86 and 169 to 171 if they are in use. Only then, on V02 or L02 firmware: rename one channel, write, check it on the radio, and write the old name back; zones, contacts and settings unchanged.

Save the output of each step under `evidence/` with the date.
