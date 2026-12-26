# Baofeng UV-82, 2026-12-25

Cable: CH340 (USB id 1a86:7523), the only serial port on the computer.
Port: `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`.
Identification `aa307904000520dd`. The radio hides its firmware version (`???????`); its TXP menu offers HIGH and LOW only, so `memory.firmware` was set for it.

Channel 127 (145.500 MHz, receive only, "Test", low power), through the Programmer:

- `run1/` (7c114fb): added, `verify` matches, cleared, `verify` matches. The final memory differed from the backup in 15 bytes, all in slot 127: the slot was marked empty but still held an old record, and the clear fills the record with `ff`.
- `run2/` (a77db99, a trial fix that is not in main): stopped before the first write with "the radio did not finish the last read; nothing was written". That check expected an answer the radio does not send.
- `run3/` (7c114fb): `probe.log` (reads only) shows that nothing follows the `06` that ends a block read; the radio's own `06` comes with the next command. Channel 127 was then added and cleared with the serial traffic logged: one `06` for each block written, none left unread, both `verify` steps match, and the final memory equals the backup. The refusal of a block was not seen on the radio.

Settings (78f56a3, branch `add-radio-settings-programming`):

- `settings1/`: the second of two reads without a pause between them was not answered; nothing was written.
- `settings2/`: with 5 seconds between transfers, squelch was changed from 3 to 2 and power-on line 1 from WELCOME to TEST, `verify` matches, and the backup was restored byte for byte.

Only memory was compared. The effect of the settings on the radio was not checked, and the radio was not turned off and on between a write and its comparison.

- `images/`: the images of the test stores (gzipped), named by the first 12 hex digits of their SHA-256: `229195ad26f9` before run 1, `ce7de30ecd7f` with channel 127, `c360b844e5c4` after the clear, `1f9439307ba6` with the changed settings.
- `scripts/`: the scripts used. `write_test.py` belongs to run 1. The home folder is shortened to `~` in `settings1/read.log`.

Images and serial logs are stored gzipped; `gunzip -k images/*.img.gz run3/*.log.gz` restores them, and `sha256sum -c SHA256SUMS` then checks the images.
