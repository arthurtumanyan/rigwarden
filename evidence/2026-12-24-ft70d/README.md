# Yaesu FT-70D, 2026-12-24

Repeat of read, identical write-back, read. a, b and c are byte-identical; only a is kept, as `ft70d-a.img.gz`.

The radio was powered from external DC without a battery. Ten of thirteen transfers failed: in almost every
failure the radio dropped off USB when BAND started the transfer. Opening the port alone, or with DTR and RTS
held off, did not cause it. The same radio read reliably with ADMS-10 on another computer. The DC supply or the
grounding between it and the computer is suspected.

`gunzip -k ft70d-a.img.gz` restores the image, and `sha256sum -c SHA256SUMS` then checks it.
