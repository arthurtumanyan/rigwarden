"""Rig classes, and notes on radios already examined.

The server is not tied to particular radios. Any rig with a Hamlib backend
works through rigctld, and what it supports is read from rigctld at run time
(``RigctlClient.dump_caps``). A radio with no CAT link is a manual receiver:
the server cannot read or set its frequency, so it can never verify what
such a radio would transmit.

``KNOWN_RADIOS`` holds what was confirmed for the radios used as the first
hardware test set. A rig does not need an entry here to be used.
"""

from __future__ import annotations

from dataclasses import dataclass

RIG_CLASSES = {
    "cat": {
        "description": "Transceiver with a CAT link and a Hamlib backend, reached through rigctld on loopback.",
        "phase1_role": "Full receiver: read and set frequency and mode, read the meters its backend reports.",
        "tx_outlook": ("Candidate for TX phases once its own readback, meter and PTT-path tests pass. "
                       "Guards that need a meter the backend lacks use an external meter or stay off."),
    },
    "manual": {
        "description": "Radio with no CAT link (most handhelds); a programming cable only writes memories.",
        "phase1_role": "Manual receiver: audio into a decoder, channel set by hand.",
        "tx_outlook": "Not supported: the server cannot read its frequency, so it cannot prove where a transmission would land.",
    },
}


@dataclass(frozen=True)
class KnownRadio:
    key: str
    name: str
    rig_class: str
    hamlib_model: int | None
    computer_link: str
    ptt_paths: tuple[str, ...]
    notes: str
    to_verify: tuple[str, ...]
    sources: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "key": self.key, "name": self.name, "class": self.rig_class,
            "hamlib_model": self.hamlib_model, "computer_link": self.computer_link,
            "ptt_paths": list(self.ptt_paths), "notes": self.notes,
            "to_verify": list(self.to_verify), "sources": list(self.sources),
        }


KNOWN_RADIOS: dict[str, KnownRadio] = {
    r.key: r for r in (
        KnownRadio(
            key="yaesu-ftdx3000",
            name="Yaesu FTdx-3000",
            rig_class="cat",
            hamlib_model=1037,
            computer_link="Full CAT over the rear USB port (virtual COM) or RS-232, plus a built-in USB audio codec.",
            ptt_paths=("CAT TX command", "DTR or RTS on the USB COM port (menu PC KEYING)",
                       "rear data port PTT line"),
            notes=("Hamlib 4.5.5 reports SWR, ALC, RFPOWER_METER_WATTS, ID, VD and COMP meters and no "
                   "temperature meter; the CAT reference has no temperature read either."),
            to_verify=(
                "Readback accuracy of frequency and mode on every band",
                "Which PTT path is used, and that no second path can key around the guard",
                "SWR and PO meter scaling against an external wattmeter",
                "USB audio levels (the codec output is hot; menu DATA OUT LEVEL)",
            ),
            sources=("https://rigpix.com/yaesu/ftdx3000_cat_reference.pdf",
                     "https://support.hamradiodeluxe.com/support/solutions/articles/51000082822-ftdx-3000-usb-setup"),
        ),
        KnownRadio(
            key="yaesu-ft70d",
            name="Yaesu FT-70D",
            rig_class="manual",
            hamlib_model=None,
            computer_link="USB for programming memories and firmware (ADMS-70D, CHIRP); no live control.",
            ptt_paths=("PTT line on the external microphone jack",),
            notes="Speaker and microphone jack only for audio.",
            to_verify=("Jack pinout and audio levels into the sound card",),
            sources=("https://www.chirpmyradio.com/attachments/download/5283/FT-70-CHIRP-ProgrammingInstructions.pdf",),
        ),
        KnownRadio(
            key="anytone-dmr-handheld",
            name="AnyTone DMR handhelds (AT-D878UV family)",
            rig_class="manual",
            hamlib_model=None,
            computer_link="Programming cable writes the codeplug; no documented CAT.",
            ptt_paths=("PTT line on the speaker-microphone jack",),
            notes=("Hamlib 4.6 added a D578UVIII mobile backend marked 'should work'; maintainers said in "
                   "Dec 2025 that the 578 range has no documented CAT command set."),
            to_verify=("Exact model numbers", "Whether a mobile D578UVIII is among them"),
            sources=("https://hamlib.sourceforge.net/manuals/4.7/NEWS.html",
                     "https://sourceforge.net/p/hamlib/mailman/message/59268027"),
        ),
        KnownRadio(
            key="baofeng-uv-5r",
            name="Baofeng UV-5R family",
            rig_class="manual",
            hamlib_model=None,
            computer_link="Programming cable on the K-type speaker-microphone jack; memories only, no live control.",
            ptt_paths=("PTT line on the K-type speaker-microphone jack",),
            notes="Many clones share the clone protocol but differ in firmware and band limits.",
            to_verify=("Model, firmware version and identification bytes of each radio",),
            sources=("https://www.chirpmyradio.com/projects/chirp/wiki/Beginners_Guide",),
        ),
        KnownRadio(
            key="quansheng-uv-k5",
            name="Quansheng UV-K5 family",
            rig_class="manual",
            hamlib_model=None,
            computer_link=("Stock firmware: programming only. Community firmware (QuanshengDock) adds a "
                           "serial remote link that is not a documented stable protocol."),
            ptt_paths=("PTT line on the K-type speaker-microphone jack",),
            notes="Could move to the cat class later, after its own test cycle on a fixed firmware.",
            to_verify=("Firmware on each radio",),
            sources=("https://github-wiki-see.page/m/nicsure/QuanshengDock/wiki/20-%E2%80%90-The-radio-firmware",),
        ),
    )
}


def known_radio(key: str) -> KnownRadio:
    try:
        return KNOWN_RADIOS[key]
    except KeyError as exc:
        raise KeyError(f"no notes for radio {key!r}; known: {', '.join(sorted(KNOWN_RADIOS))}") from exc
