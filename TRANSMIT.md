# Transmitting

rigwarden can transmit Morse, as a tone on FM, with a Quansheng UV-K5 or UV-K6. It is off until the operator turns it on. The operator is responsible for every transmission.

**State: tried on a simulated radio only.** The firmware it needs has not been on a radio yet, and nothing has been transmitted.

## What is needed

- The Quansheng Dock firmware with the timed Morse command, version `EGZUMER0_32_21m`: source, build and check in `firmware/timed-morse/`, installation as in `FIRMWARE.md`. With any other firmware rigwarden refuses to transmit, because only this one ends a transmission by itself when the computer or the cable fails.
- The rig's `memory` block with `"remote": true` and limits of the operator's own:

```json
"transmit": {"ranges_hz": [[433400000, 433600000]], "max_power": "low", "max_seconds": 20, "min_pause_s": 30, "licence_check": true}
```

`python -m rigwarden setup station.json` asks for all of this. No country, licence class or frequency is built in, and `ranges_hz` has no default. `licence_check` compares each plan with the licence profile of the station config as well; it is turned off for example for tests with a dummy load. `max_seconds` is 60 at most.

## Tools

| Tool | Purpose |
| --- | --- |
| transmit_status | Limits of each rig, rules in force and their last transmission |
| transmit_plan | Check a text, frequency, power and times against the limits; nothing is transmitted |
| transmit_start | Transmit the plan, or put its rule into force, after the operator has typed the code shown |
| transmit_run | One more transmission under a rule in force, without a question |
| transmit_stop | End a transmission in progress and withdraw every plan and rule |

## Rules for automation

A plan with `repeat_every_s` and `valid_minutes` is a rule. The operator confirms text, frequency, power, interval and duration once. Until it expires, for 7 days at most, it transmits when `transmit_run` is called, or by itself with `automatic`. It cannot do anything else: another text or frequency needs another confirmation. Rules live in the running server and end with it.

## Before each transmission

1. The rig's pause since its last transmission is over.
2. The radio reports that it is not transmitting or scanning, that VOX is off, and that it does not answer DTMF calls.
3. The frequency is set in the radio, which then listens there for a second. A signal stops the transmission.
4. The firmware compares the frequency with the one in the command and checks battery and band lock.

Afterwards the radio is asked whether it transmits. Every transmission, refusal and stop is written to the audit log.

## What it does not do

- It listens for a second only. A frequency on which nothing is heard can be in use.
- It does not know who hears it. A handheld on the ground reaches a few kilometres.
- It sends no voice and no data. These need audio from the computer, for example by an AIOC cable.
- It is not a rescue device. In an emergency the local emergency number comes first, then a voice call on a frequency where people listen. A satellite messenger or a personal locator beacon is watched by rescue services, this is not.
- Distress signals are for real distress. A test says TEST and gives the callsign.

`emergency_plan` shows notes the operator entered beforehand: message, position, contacts and frequencies.
