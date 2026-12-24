# Yaesu FT-70D, 2026-12-23

Radio in ADMS mode on a USB port of the computer itself (through a USB hub nothing was received).
Port: `/dev/serial/by-id/usb-26aa_001b_000000000000-if00`.

- `ft70d-a.img.gz`: `radio-read` before an identical write-back. The reads b (before) and c (after) were byte-identical to a and are not kept.
- `run.log`: HARDWARE-TESTS 14 through the Programmer: channel 900 added (162.550 MHz), operator code, write, `memory_verify` matches.
- `mcp-attempt1.log`, `mcp.log`: the same radio through the MCP server over stdio: channel 900 cleared, `memory_verify` matches, `memory_diff` shows only the clear. The first backup failed its checksum and was refused.
- `refusals-part1.log`, `backup2.log`: HARDWARE-TESTS 15 through the MCP server: licence-blocked plan, wrong code and decline write nothing; backups before and after are the same image.
- `scripts/offline_item14.py`: bank and priority-channel refusals checked on copies of the real backup, without the radio.
- `images/`: the images of the test store (gzipped), named by the first 12 hex digits of their SHA-256.
- `scripts/`: the test config (writing enabled only there) and the client scripts used.

Images are stored gzipped; `gunzip -k *.img.gz images/*.img.gz` restores them, and `sha256sum -c SHA256SUMS` then checks them.
