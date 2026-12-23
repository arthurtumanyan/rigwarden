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

Save the output of each step under `evidence/` with the date.
