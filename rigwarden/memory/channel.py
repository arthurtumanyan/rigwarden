"""A channel memory in radio-neutral terms, and its CHIRP CSV form.

Tones are written as text: "" for none, "88.5" for a CTCSS tone in Hz, "D023N"
for a DCS code sent normal and "D023R" for one sent reversed (inverted).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import asdict, dataclass, field, replace

CTCSS_TONES = (
    67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4,
    100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3,
    146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9,
    183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7,
    229.1, 233.6, 241.8, 250.3, 254.1,
)

DCS_CODES = (
    23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114, 115, 116,
    122, 125, 131, 132, 134, 143, 145, 152, 155, 156, 162, 165, 172, 174, 205, 212,
    223, 225, 226, 243, 244, 245, 246, 251, 252, 255, 261, 263, 265, 266, 271, 274,
    306, 311, 315, 325, 331, 332, 343, 346, 351, 356, 364, 365, 371, 411, 412, 413,
    423, 431, 432, 445, 446, 452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523,
    526, 532, 546, 565, 606, 612, 624, 627, 631, 632, 654, 662, 664, 703, 712, 723,
    731, 732, 734, 743, 754,
)

DCS_LISTS = {"standard": DCS_CODES, "standard+645": tuple(sorted(DCS_CODES + (645,)))}
DUPLEXES = ("", "+", "-", "split", "off")
MODES = ("FM", "NFM", "AM", "NAM", "DN", "DMR")

_DCS = re.compile(r"^D(\d{3})([NR])$")


class ChannelError(ValueError):
    """A channel value the radio or the format cannot hold."""


@dataclass(frozen=True)
class Tone:
    kind: str           # "ctcss" or "dcs"
    value: float | int  # Hz for CTCSS, octal code as written for DCS
    reversed: bool = False

    def __str__(self) -> str:
        if self.kind == "ctcss":
            return f"{self.value:.1f}"
        return f"D{self.value:03d}{'R' if self.reversed else 'N'}"


def parse_tone(text: str) -> Tone | None:
    """Parse "", "88.5", "D023N" or "D023R"."""
    text = text.strip().upper()
    if not text:
        return None
    match = _DCS.match(text)
    if match:
        code = int(match.group(1))
        if code not in DCS_CODES and code != 645:
            raise ChannelError(f"unknown DCS code {match.group(1)}")
        return Tone("dcs", code, match.group(2) == "R")
    try:
        hz = round(float(text), 1)
    except ValueError as exc:
        raise ChannelError(f"tone {text!r} is neither a CTCSS frequency nor DnnnN/DnnnR") from exc
    if hz not in CTCSS_TONES:
        raise ChannelError(f"{hz} Hz is not a standard CTCSS tone")
    return Tone("ctcss", hz)


def tone_from_code(value: int, spec: dict) -> Tone | None:
    """The tone of a 16-bit code: tenths of a Hz from ``ctcss_min`` up, below that one
    more than the position in the DCS list, plus ``reversed_add`` when inverted."""
    if value in spec["none"]:
        return None
    if value >= spec["ctcss_min"]:
        hz = round(value / 10, 1)
        return Tone("ctcss", hz) if hz in CTCSS_TONES else None
    dcs, add = DCS_LISTS[spec.get("dcs", "standard")], spec["reversed_add"]
    inverted = value > add
    i = value - add - 1 if inverted else value - 1
    return Tone("dcs", dcs[i], inverted) if 0 <= i < len(dcs) else None


def tone_to_code(tone: Tone | None, spec: dict) -> int:
    if tone is None:
        return spec["none"][0]
    if tone.kind == "ctcss":
        return int(round(tone.value * 10))
    dcs = DCS_LISTS[spec.get("dcs", "standard")]
    if tone.value not in dcs:
        raise ChannelError(f"DCS {tone.value:03d} is not available on this radio")
    return dcs.index(tone.value) + 1 + (spec["reversed_add"] if tone.reversed else 0)


@dataclass(frozen=True)
class Channel:
    number: int | str      # a memory number, or the name of a special channel such as "Home1"
    freq_hz: int
    name: str = ""
    duplex: str = ""       # "", "+", "-", "split" (offset_hz is then the TX frequency), "off" (no TX)
    offset_hz: int = 0
    mode: str = "FM"
    tx_tone: str = ""
    rx_tone: str = ""
    power: str = ""        # a power level name of the radio
    skip: bool = False     # left out of the scan
    extra: dict = field(default_factory=dict)   # further fields of this radio's channels, by name

    def tx_hz(self) -> int | None:
        """The transmit frequency, or None when the channel cannot transmit."""
        if self.duplex == "off":
            return None
        if self.duplex == "split":
            return self.offset_hz
        if self.duplex == "+":
            return self.freq_hz + self.offset_hz
        if self.duplex == "-":
            return self.freq_hz - self.offset_hz
        return self.freq_hz

    def as_dict(self) -> dict:
        data = asdict(self)
        data["tx_hz"] = self.tx_hz()
        if not self.extra:
            del data["extra"]
        return data


def channel_number(value) -> int | str:
    """A memory number, or the name of a special channel as it is given."""
    text = str(value).strip()
    return int(text) if text.lstrip("-").isdecimal() else text


def channel_from_dict(data: dict) -> Channel:
    """Build a channel from tool input, checking only the radio-neutral rules."""
    known = {"number", "freq_hz", "name", "duplex", "offset_hz", "mode", "tx_tone", "rx_tone",
             "power", "skip", "extra"}
    unknown = set(data) - known - {"tx_hz"}
    if unknown:
        raise ChannelError(f"unknown channel fields: {', '.join(sorted(unknown))}")
    try:
        channel = Channel(
            number=channel_number(data["number"]), freq_hz=int(data["freq_hz"]),
            name=str(data.get("name", "")), duplex=str(data.get("duplex", "")),
            offset_hz=int(data.get("offset_hz", 0)), mode=str(data.get("mode", "FM")).upper(),
            tx_tone=str(data.get("tx_tone", "")), rx_tone=str(data.get("rx_tone", "")),
            power=str(data.get("power", "")), skip=bool(data.get("skip", False)),
            extra=dict(data.get("extra", {})),
        )
    except KeyError as exc:
        raise ChannelError(f"channel field missing: {exc.args[0]}") from exc
    except (TypeError, ValueError) as exc:
        raise ChannelError(f"bad channel value: {exc}") from exc
    return normalise(channel)


def normalise(channel: Channel) -> Channel:
    """Check the radio-neutral rules and write tones in their canonical form."""
    if channel.duplex not in DUPLEXES:
        raise ChannelError(f"duplex must be one of {', '.join(repr(d) for d in DUPLEXES)}")
    if channel.mode not in MODES:
        raise ChannelError(f"mode must be one of {', '.join(MODES)}")
    if channel.freq_hz <= 0:
        raise ChannelError("freq_hz must be positive")
    if channel.duplex in ("+", "-", "split") and channel.offset_hz <= 0:
        raise ChannelError(f"duplex {channel.duplex} needs a positive offset_hz")
    if channel.duplex in ("", "off") and channel.offset_hz:
        channel = replace(channel, offset_hz=0)
    tx, rx = parse_tone(channel.tx_tone), parse_tone(channel.rx_tone)
    return replace(channel, tx_tone=str(tx) if tx else "", rx_tone=str(rx) if rx else "")


# CHIRP CSV, the form CHIRP and many repeater directories exchange.
CSV_COLUMNS = ("Location", "Name", "Frequency", "Duplex", "Offset", "Tone", "rToneFreq",
               "cToneFreq", "DtcsCode", "DtcsPolarity", "RxDtcsCode", "CrossMode", "Mode",
               "TStep", "Skip", "Power", "Comment", "URCALL", "RPT1CALL", "RPT2CALL", "DVCODE")


def _chirp_tone_columns(channel: Channel) -> dict:
    tx, rx = parse_tone(channel.tx_tone), parse_tone(channel.rx_tone)
    cols = {"Tone": "", "rToneFreq": "88.5", "cToneFreq": "88.5", "DtcsCode": "023",
            "DtcsPolarity": "NN", "RxDtcsCode": "023", "CrossMode": "Tone->Tone"}
    polarity = ["N", "N"]
    if tx and tx.kind == "dcs":
        polarity[0] = "R" if tx.reversed else "N"
    if rx and rx.kind == "dcs":
        polarity[1] = "R" if rx.reversed else "N"
    cols["DtcsPolarity"] = "".join(polarity)
    if tx is None and rx is None:
        return cols
    if tx and rx is None and tx.kind == "ctcss":
        cols.update(Tone="Tone", rToneFreq=f"{tx.value:.1f}")
    elif tx and rx and tx.kind == rx.kind == "ctcss" and tx.value == rx.value:
        cols.update(Tone="TSQL", cToneFreq=f"{tx.value:.1f}", rToneFreq=f"{tx.value:.1f}")
    elif tx and rx and tx.kind == rx.kind == "dcs" and tx.value == rx.value:
        cols.update(Tone="DTCS", DtcsCode=f"{tx.value:03d}", RxDtcsCode=f"{rx.value:03d}")
    else:
        names = {None: "", "ctcss": "Tone", "dcs": "DTCS"}
        cols.update(Tone="Cross", CrossMode=f"{names[tx.kind if tx else None]}->{names[rx.kind if rx else None]}")
        if tx:
            cols["rToneFreq" if tx.kind == "ctcss" else "DtcsCode"] = (
                f"{tx.value:.1f}" if tx.kind == "ctcss" else f"{tx.value:03d}")
        if rx:
            cols["cToneFreq" if rx.kind == "ctcss" else "RxDtcsCode"] = (
                f"{rx.value:.1f}" if rx.kind == "ctcss" else f"{rx.value:03d}")
    return cols


def to_chirp_csv(channels: list[Channel], power_watts: dict[str, float]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for ch in channels:
        row = dict.fromkeys(CSV_COLUMNS, "")
        offset = ch.offset_hz if ch.duplex in ("+", "-", "split") else 0
        watts = power_watts.get(ch.power)
        row.update(Location=ch.number, Name=ch.name, Frequency=f"{ch.freq_hz / 1e6:.6f}",
                   Duplex=ch.duplex, Offset=f"{offset / 1e6:.6f}", Mode=ch.mode, TStep="5.00",
                   Skip="S" if ch.skip else "", Power=f"{watts:.1f}W" if watts is not None else "")
        row.update(_chirp_tone_columns(ch))
        writer.writerow(row)
    return out.getvalue()


def _mhz_to_hz(text: str) -> int:
    text = text.strip()
    if not text:
        return 0
    whole, _, frac = text.partition(".")
    return int(whole or "0") * 1_000_000 + int((frac + "000000")[:6])


def from_chirp_csv(text: str, power_names: dict[float, str]) -> list[Channel]:
    """Channels from CHIRP CSV text. power_names maps the radio's watts to its level names."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = {"Location", "Frequency"} - set(reader.fieldnames or ())
    if missing:
        raise ChannelError(f"CSV lacks the columns {', '.join(sorted(missing))}")
    channels = []
    for line, row in enumerate(reader, 2):
        try:
            channels.append(_row_to_channel(row, power_names))
        except (ChannelError, ValueError, KeyError) as exc:
            raise ChannelError(f"CSV line {line}: {exc}") from exc
    return channels


def _row_to_channel(row: dict, power_names: dict[float, str]) -> Channel:
    def get(key: str, default: str = "") -> str:
        return (row.get(key) or default).strip()

    pol = (get("DtcsPolarity", "NN") + "NN")[:2]

    def ctcss(key: str) -> str:
        return f"{float(get(key, '88.5')):.1f}"

    def dcs(key: str, polarity: str) -> str:
        return f"D{int(get(key, '23')):03d}{polarity}"

    tmode, tx, rx = get("Tone"), "", ""
    if tmode == "Tone":
        tx = ctcss("rToneFreq")
    elif tmode == "TSQL":
        tx = rx = ctcss("cToneFreq")
    elif tmode == "DTCS":
        tx, rx = dcs("DtcsCode", pol[0]), dcs("DtcsCode", pol[1])
    elif tmode == "Cross":
        tx_kind, _, rx_kind = get("CrossMode", "Tone->Tone").partition("->")
        if tx_kind == "Tone":
            tx = ctcss("rToneFreq")
        elif tx_kind == "DTCS":
            tx = dcs("DtcsCode", pol[0])
        if rx_kind == "Tone":
            rx = ctcss("cToneFreq")
        elif rx_kind == "DTCS":
            rx = dcs("RxDtcsCode", pol[1])
    elif tmode:
        raise ChannelError(f"unknown Tone value {tmode!r}")
    power = get("Power")
    match = re.fullmatch(r"([0-9.]+)\s*[Ww]?", power)
    if match and power_names:
        watts = float(match.group(1))
        power = power_names[min(power_names, key=lambda w: abs(w - watts))]
    return normalise(Channel(
        number=int(get("Location")), freq_hz=_mhz_to_hz(get("Frequency")), name=get("Name"),
        duplex=get("Duplex"), offset_hz=_mhz_to_hz(get("Offset")), mode=get("Mode", "FM").upper(),
        tx_tone=tx, rx_tone=rx, power=power, skip=get("Skip") in ("S", "P"),
    ))
