# Remote control of a UV-K5 or UV-K6

With the Quansheng Dock firmware (github.com/nicsure/quansheng-dock-fw, version 0.32.21q) a UV-K5 or UV-K6 can be operated over its programming cable. rigwarden uses this for receiving. `FIRMWARE.md` describes how the firmware is installed and removed.

| Tool | Purpose |
| --- | --- |
| remote_status | Firmware, signal and the screen as block characters |
| remote_press | Press keys (0 to 9, MENU, UP, DOWN, EXIT, STAR, F) or hold one; shows what the radio then draws |
| remote_tune | Listen on another frequency with the VFO in use |
| remote_sweep | Measure a range once and name the strongest frequencies |

It is off until `"remote": true` is set in the rig's `memory` block.

## Notes

- A scan starts with STAR held for one second and ends with EXIT. `remote_sweep` is faster but only measures; it takes 3 to 700 steps, and the radio hears nothing else meanwhile.
- The menu changes the settings of the radio, so the screen is read before a value is confirmed.
- `remote_tune` changes the frequency of the VFO in use for the radio's own PTT as well. A VFO moved to another band can keep the settings of the old one, so the frequency, the offset and the power are checked before transmitting by hand.
- The plug mutes the loudspeaker and the microphone. Audio needs another cable, for example an AIOC.
- Signal strengths are not calibrated.
- The clock of a radio can be a few percent off, so each session first looks for a speed at which the radio answers.

## No transmission

PTT and the side keys are not offered, and no register of the radio chip is written. The firmware would allow it: in its direct control mode the chip can be set to transmit, but nothing in the radio then ends the transmission when the computer or the cable fails. Such a stop has to be added to the firmware before rigwarden transmits with it.

Tried on 2026-12-26 with a UV-K6 on a dummy load; the logs are in `evidence/2026-12-26-uvk6-remote/`.
