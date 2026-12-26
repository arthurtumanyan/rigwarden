# Remote control of a UV-K5 or UV-K6

With the Quansheng Dock firmware (github.com/nicsure/quansheng-dock-fw, version 0.32.21q) a UV-K5 or UV-K6 can be operated over its programming cable. rigwarden uses this for receiving; `TRANSMIT.md` describes what a changed version of it can transmit. `FIRMWARE.md` describes how the firmware is installed and removed.

| Tool | Purpose |
| --- | --- |
| remote_status | Firmware, state (transmitting, receiving, VOX, scan, key lock), signal and the screen as block characters |
| remote_press | Press 0 to 9, UP, DOWN, EXIT or STAR, or hold one that is not a digit; shows what the radio then draws |
| remote_menu | Press any of these and MENU and F, after the operator confirms exactly these keys by a code |
| remote_tune | Listen on another frequency with the VFO in use |
| remote_sweep | Measure a range once and name the strongest frequencies |

It is off until `"remote": true` is set in the rig's `memory` block.

## Notes

- A scan starts with STAR held for one second and ends with EXIT. `remote_sweep` is faster but only measures; it takes 3 to 700 steps, and the radio hears nothing else meanwhile.
- MENU, F and held digits reach settings of the radio. They need `memory.write` for the rig and the typed code, and the screen is read before.
- `remote_tune` changes the frequency of the VFO in use for the radio's own PTT as well. A VFO moved to another band can keep the settings of the old one, so the frequency, the offset and the power are checked before transmitting by hand.
- The plug mutes the loudspeaker and the microphone. Audio needs another cable, for example an AIOC.
- Signal strengths are not calibrated.
- The clock of a radio can be a few percent off, so each session first looks for a speed at which the radio answers.

## No transmission by these tools

PTT and the side keys are not offered, and no register of the radio chip is written. A radio can also be set to transmit without PTT, by VOX or as an answer to a DTMF call. The live state of the radio, which tells VOX and whether it transmits, and the setting for DTMF calls are read before keys are pressed or the frequency is changed, and again after keys. While one of them is on, only EXIT is pressed. F pressed before, by hand or in an earlier call, stops the next keys too, as it would change their meaning. All this is no lock in the radio itself.

The firmware would allow it: in its direct control mode the chip can be set to transmit, but nothing in the radio then ends the transmission when the computer or the cable fails. Such a stop has to be added to the firmware before rigwarden transmits with it. A changed firmware with a timed Morse command that keeps its own time limit is in `firmware/timed-morse/`, and the `transmit_` tools use only that one.

Tried on 2026-12-26 with a UV-K6 on a dummy load; the logs are in `evidence/2026-12-26-uvk6-remote/`.
