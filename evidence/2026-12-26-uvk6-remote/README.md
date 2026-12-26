# Remote control of a UV-K6, 2026-12-26

UV-K6 with Quansheng Dock 0.32.21q, CH340 cable, 50 ohm dummy load on the antenna socket. Receive only, through the MCP tools.

- `1-remote.log`: the menu was left with EXIT, the signal and the screen were read, 145.500 MHz was set and shown by the radio, 144 to 146 MHz (161 steps) and 430 to 440 MHz (401 steps) were swept in 4 to 5 s each, and a scan was started. The scan did not end with EXIT.
- `2-scan-not-ended.log`: the same with longer key presses. The firmware takes the first EXIT only to turn the light on, and the greeting of a session turns it off. With a second EXIT the scan ended and the frequency from before the scan came back; that run was not kept as a file.

Signal strengths are those of a dummy load and say nothing about reception.
