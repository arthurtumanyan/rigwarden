# Timed Morse for the Quansheng Dock firmware

The change lies on the branch `timed-morse` of github.com/arthurtumanyan/quansheng-dock-fw, a fork of nicsure/quansheng-dock-fw (Apache-2.0). It adds one command to the firmware: a text of up to 47 characters is transmitted as Morse, as a tone on the FM carrier, on the transmit frequency of the VFO in use.

| | |
| --- | --- |
| Command 0x0890 | frequency in 10 Hz (4 bytes), time limit in seconds (1 to 60), words per minute (8 to 25), power (0 low, 1 mid, 2 high), one byte unused, text of 48 bytes that ends with a zero |
| Reply 0x0990 | result (0 done, 1 request refused, 2 not allowed by the radio, 3 stopped, 4 time limit), one byte unused, milliseconds on the air (2 bytes) |

The time limit is kept by the radio, so a transmission ends when the computer or the cable fails. A key, PTT or any command on the cable ends it at once. Frequency, battery and band lock are checked by the firmware as for the PTT key.

**State: not yet installed on a radio, and nothing has been transmitted with it.** `run.sh FIRMWARE_SOURCE` compiles the new file with a simulated radio, decodes what it sends, and checks that the transmitter is off again at the time limit, after a stop and after a refusal. The `transmit_` tools of rigwarden use the command (`TRANSMIT.md`).

## Building

```
docker build -t uvk6-fw-build - < Dockerfile
docker run --rm --network none -u $(id -u):$(id -g) -e HOME=/tmp -v FIRMWARE_SOURCE:/src uvk6-fw-build make AUTHOR_STRING=EGZUMER VERSION_STRING=0.32.21m
```

`firmware.packed.bin` is the file for `firmware_dir`. The name the firmware reports must stay below 16 characters.
