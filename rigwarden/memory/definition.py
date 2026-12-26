"""Radio definitions: where a radio keeps its channels and how it stores each field.

A definition is a JSON file (format ``rigwarden-radio/1``). It names the clone
protocol, the image size, the frequency ranges, and for the channels:

- ``tables``: blocks with one entry per channel (``offset``, ``stride``), such as
  the channel records, a name table or a flag table; a stride of 0 makes a single
  value shared by all channels, such as a priority channel; ``runs`` splits a table
  into pieces at different places.
- field codecs: ``num`` (an unsigned or BCD number with a unit in Hz) and ``bits``
  (``byte``, ``shift``, ``width`` within a table entry);
- groups, each decoded and written as a unit: ``freq``, ``tx``, ``mode``,
  ``tones``, ``name``, ``power``, ``skip``, plus ``derived`` fields that follow the
  frequency;
- ``empty_when``, ``create`` and ``clear``: how an unused slot is recognised, what
  a new channel starts from and what clearing one writes;
- ``extra``: further fields of a channel, such as a busy lock (see ``settings``);
- ``refuse_clear_if``: references that must go before a channel may be cleared;
- ``edit_only``: why channels may be changed but not added or cleared, and
  ``locked``: channels that are left alone, each with the reason;
- ``special``: further sets of channels with names instead of numbers, such as home
  channels, and how they differ from the numbered ones.

``settings`` declares what the radio keeps beside its channels, ``lists`` its zones,
contacts and the like (see ``lists.py``), ``vfos`` which settings make up a VFO, and
``areas`` the parts of the image that no tool edits. What
none of these covers is undocumented and stays as the radio had it.

An existing channel is edited group by group: a group is written only when its
value changes, so bits the definition does not describe keep the radio's values.
``RADIOS.md`` describes the format and how to add a radio.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from .channel import (
    CTCSS_TONES, DCS_LISTS, Channel, ChannelError, Tone, channel_number, parse_tone, tone_from_code, tone_to_code,
)
from .lists import CHANNELS, RecordList, parse_lists
from .settings import SettingError, SettingField, parse_fields

FORMAT = "rigwarden-radio/1"
BUILTIN_DIR = Path(__file__).resolve().parent.parent / "radios"
BANDWIDTH_HZ = {"FM": 16000, "NFM": 11000, "AM": 6000, "NAM": 6000, "DN": 12500, "DMR": 7600}


class DefinitionError(ValueError):
    """A radio definition is malformed."""


@dataclass(frozen=True)
class Table:
    offset: int
    stride: int
    bit_stride: int = 0   # for bitmaps: bits between channels; bits fields then count bits from the table start
    runs: tuple[tuple[int, int], ...] = ()   # (first channel index, offset) of each piece of a split table

    def start(self, index: int) -> int:
        """Offset of a channel's entry."""
        first, offset = next((run for run in reversed(self.runs) if run[0] <= index), (0, self.offset))
        return offset + (index - first) * self.stride

    def end(self, count: int) -> int:
        if self.bit_stride:
            return self.offset + (count * self.bit_stride + 7) // 8
        return self.start(count - 1) + 1


@dataclass(frozen=True)
class Bits:
    table: str
    byte: int
    shift: int
    width: int


@dataclass(frozen=True)
class Num:
    table: str
    at: int
    size: int
    kind: str            # "uint" or "bcd"
    endian: str          # "little" or "big"
    unit_hz: int
    steps_hz: tuple[int, ...] = ()


@dataclass(frozen=True)
class Choice:
    """A value stored as a combination of bit fields; the first combination of a
    value is written, any of them is recognised."""
    fields: dict[str, Bits]
    values: dict[str, tuple[dict[str, int], ...]]


@dataclass(frozen=True)
class PowerLevel:
    name: str
    watts: float
    value: int


@dataclass(frozen=True)
class SpecialSet:
    """What sets named channels apart from the numbered ones."""
    id: str
    label: str
    names: tuple[str, ...]
    index: int                                   # what references elsewhere in the image call its first channel
    ranges_hz: tuple[tuple[int, int], ...]       # where each channel has to stay; empty when it is not limited
    ascending: bool                              # one channel per band: their frequencies stay in order


@dataclass(frozen=True)
class RadioDefinition:
    id: str
    vendor: str
    model: str
    protocol: dict
    image_size: int
    magic: tuple[tuple[int, bytes], ...]
    checksums: tuple[tuple[int, int, int], ...]
    rx_ranges_hz: tuple[tuple[int, int], ...]
    tx_ranges_hz: tuple[tuple[int, int], ...]
    first: int
    count: int
    tables: dict[str, Table]
    spec: dict = field(repr=False)
    power_levels: tuple[PowerLevel, ...]
    name_length: int
    name_charset: str
    name_upper: bool
    chirp: dict
    notes: tuple[str, ...]
    sources: tuple[str, ...]
    settings: dict[str, SettingField] = field(repr=False)
    extras: dict[str, SettingField] = field(repr=False)
    vfos: tuple[dict, ...] = field(repr=False)
    areas: tuple[dict, ...] = field(repr=False)
    lists: dict[str, RecordList] = field(repr=False)
    block_checksums: tuple[tuple[int, int, int], ...] = ()
    path: Path | None = None
    firmware_update: dict = field(default_factory=dict, repr=False)     # how its firmware is replaced, or why not
    after_write: str = ""                                               # what the operator does with the radio then
    tried: dict[str, dict] = field(default_factory=dict, repr=False)    # what was written on a real radio
    sets: tuple[RadioDefinition, ...] = field(default=(), repr=False)   # one definition per special set
    special: SpecialSet | None = None                                   # in those: the set it describes

    @property
    def numbers(self) -> range | tuple[str, ...]:
        return self.special.names if self.special else range(self.first, self.first + self.count)

    @property
    def every_number(self) -> list[int | str]:
        """The memory numbers, then the names of the special channels."""
        return [*self.numbers, *(name for part in self.sets for name in part.numbers)]

    @property
    def kinds(self) -> list[str]:
        """What a plan can change: channels, special channels, settings and each list by name."""
        return ["channels", *(["special_channels"] if self.sets else []), *(["settings"] if self.settings else []),
                *self.lists]

    def part(self, number: int | str) -> RadioDefinition:
        """The definition that describes a channel: this one, or the one of its special set."""
        for part in (self, *self.sets):
            if number in part.numbers:
                return part
        raise ChannelError(f"channel {number} is outside {self._number_text()}")

    def _number_text(self) -> str:
        if self.special:
            return f"{self.numbers[0]} to {self.numbers[-1]}"
        return ", ".join([f"{self.first}-{self.first + self.count - 1}", *(s._number_text() for s in self.sets)])

    def number(self, value) -> int | str:
        """A channel number from tool input; the names of special channels in any case."""
        number = channel_number(value)
        if isinstance(number, str):
            return next((name for part in self.sets for name in part.numbers if name.lower() == number.lower()), number)
        return number

    @property
    def modes(self) -> tuple[str, ...]:
        return tuple(self._choice("mode").values)

    @property
    def duplexes(self) -> tuple[str, ...]:
        tx = self.spec["tx"]
        if tx["scheme"] == "absolute":
            return ("", "+", "-", "split", "off")
        return tuple(tx["values"]) + (("off",) if "off" in tx or "inhibit" in tx else ())

    def power_watts(self) -> dict[str, float]:
        return {p.name: p.watts for p in self.power_levels}

    def summary(self) -> dict:
        return {
            "id": self.id, "vendor": self.vendor, "model": self.model,
            "protocol": self.protocol["name"], "channels": [self.first, self.first + self.count - 1],
            "modes": list(self.modes), "duplexes": list(self.duplexes),
            "power_levels": [{"name": p.name, "watts": p.watts} for p in self.power_levels],
            "name_length": self.name_length, "rx_ranges_hz": [list(r) for r in self.rx_ranges_hz],
            "tx_ranges_hz": [list(r) for r in self.tx_ranges_hz],
            "channel_extra": {name: _describe_field(f) for name, f in self.extras.items()},
            "special_channels": [{"label": s.special.label, "numbers": s._number_text(), "count": s.count}
                                 for s in self.sets],
            "settings": len(self.settings),
            "lists": list(self.lists),
            "tried_on_radio": self.tried,
            "not_tried_on_radio": [kind for kind in self.kinds if kind not in self.tried],
            "firmware_update": self.firmware_update,
            "notes": list(self.notes), "sources": list(self.sources),
        }

    def fields_of(self, kind: str) -> set[str]:
        """The names a record of tried writes may use for one of the kinds; clear stands for emptying an entry."""
        if kind == "settings":
            return set(self.settings)
        if kind in self.lists:
            return {*self.lists[kind].fields, "clear"}
        return {*Channel.__dataclass_fields__, *self.extras, "clear"} - {"number", "extra"}

    # Low-level access -------------------------------------------------------

    def _address(self, table: str, index: int, at: int) -> int:
        return self.tables[table].start(index) + at

    def _bit_address(self, bits: Bits, index: int) -> tuple[int, int]:
        table = self.tables[bits.table]
        if table.bit_stride:
            position = index * table.bit_stride + bits.shift
            return table.offset + bits.byte + position // 8, position % 8
        return self._address(bits.table, index, bits.byte), bits.shift

    def read_bits(self, image: bytes | bytearray, bits: Bits, index: int) -> int:
        addr, shift = self._bit_address(bits, index)
        return (image[addr] >> shift) & ((1 << bits.width) - 1)

    def write_bits(self, image: bytearray, bits: Bits, index: int, value: int) -> None:
        mask = (1 << bits.width) - 1
        if not 0 <= value <= mask:
            raise ChannelError(f"value {value} does not fit {bits.width} bits")
        addr, shift = self._bit_address(bits, index)
        image[addr] = (image[addr] & ~(mask << shift)) | (value << shift)

    def read_raw(self, image: bytes | bytearray, num: Num, index: int) -> bytes:
        addr = self._address(num.table, index, num.at)
        return bytes(image[addr:addr + num.size])

    def read_num(self, image: bytes | bytearray, num: Num, index: int) -> int:
        """The stored number, in its own units."""
        raw = self.read_raw(image, num, index)
        if num.kind == "uint":
            return int.from_bytes(raw, num.endian)
        ordered = raw if num.endian == "big" else raw[::-1]
        value = 0
        for byte in ordered:
            hi, lo = byte >> 4, byte & 0x0F
            if hi > 9 or lo > 9:
                raise ChannelError(f"invalid BCD bytes {raw.hex()}")
            value = value * 100 + hi * 10 + lo
        return value

    def write_num(self, image: bytearray, num: Num, index: int, value: int) -> None:
        if num.kind == "uint":
            raw = value.to_bytes(num.size, num.endian)
        else:
            digits = f"{value:0{num.size * 2}d}"
            if len(digits) > num.size * 2:
                raise ChannelError(f"{value} does not fit {num.size} BCD bytes")
            raw = bytes(int(digits[i:i + 2], 16) for i in range(0, len(digits), 2))
            if num.endian == "little":
                raw = raw[::-1]
        addr = self._address(num.table, index, num.at)
        image[addr:addr + num.size] = raw

    def read_hz(self, image: bytes | bytearray, num: Num, index: int) -> int:
        hz = self.read_num(image, num, index) * num.unit_hz
        for step in num.steps_hz:
            rest = hz % step
            if rest and step - rest < num.unit_hz:
                return hz + step - rest
        return hz

    def write_hz(self, image: bytearray, num: Num, index: int, hz: int) -> None:
        stored = hz // num.unit_hz
        self.write_num(image, num, index, stored)
        if self.read_hz(image, num, index) != hz:
            raise ChannelError(f"{hz} Hz cannot be stored: the radio keeps frequencies in "
                               f"units of {num.unit_hz} Hz")

    def fill(self, image: bytearray, table: str, index: int, at: int, size: int, value: int) -> None:
        addr = self._address(table, index, at)
        image[addr:addr + size] = bytes([value]) * size

    def _choice(self, group: str) -> Choice:
        return self.spec[group]

    # Channels ---------------------------------------------------------------

    def is_empty(self, image: bytes | bytearray, index: int) -> bool:
        for cond in self.spec["empty_when"]:
            if _condition(self, image, index, cond):
                return True
        return False

    def in_use(self, image: bytes | bytearray, number: int | str) -> bool:
        part = self.part(number)
        return not part.is_empty(image, part._index(number))

    def decode(self, image: bytes | bytearray, number: int | str) -> Channel | None:
        """The channel at a memory number or special name, or None when the slot is unused."""
        part = self.part(number)
        if part is not self:
            return part.decode(image, number)
        index = self._index(number)
        if self.is_empty(image, index):
            return None
        if str(number) in self.spec.get("locked", {}):
            raise ChannelError(self.spec["locked"][str(number)])
        freq = self.read_hz(image, self.spec["freq"], index)
        duplex, offset = _decode_tx(self, image, index, freq)
        tx, rx = _decode_tones(self, image, index)
        return Channel(
            number=number, freq_hz=freq, name=self._decode_name(image, index), duplex=duplex,
            offset_hz=offset, mode=self._decode_choice(image, "mode", index) or "FM",
            tx_tone=str(tx) if tx else "", rx_tone=str(rx) if rx else "",
            power=self._decode_power(image, index),
            skip=self._decode_choice(image, "skip", index) == "skip" if "skip" in self.spec else False,
            extra=self._decode_extra(image, index),
        )

    def _decode_extra(self, image, index: int) -> dict:
        """The extra fields whose stored value the definition knows."""
        found = {}
        for name, item in self.extras.items():
            if item.kind == "mode_variant":
                found.update({name: v for v in item.spec["values"] if self._has_variant(image, item, v, index)})
                continue
            try:
                found[name] = item.read(image, self.references(item), self._address(item.table, index, 0))
            except SettingError:
                continue
        return found

    def _has_variant(self, image, item: SettingField, variant: str, index: int) -> bool:
        combos = item.spec["values"][variant].get(self._decode_choice(image, "mode", index), ())
        fields = self._choice("mode").fields
        return any(all(self.read_bits(image, fields[k], index) == v for k, v in combo.items()) for combo in combos)

    def _write_variant(self, image: bytearray, item: SettingField, variant, mode: str, index: int, asked: bool) -> None:
        """Give the channel's mode one of its forms. One that was only kept, not asked for, and
        does not exist in a new mode gives way to the plain mode."""
        combos = item.spec["values"].get(variant, {}).get(mode) if isinstance(variant, str) else None
        if combos is None:
            if asked:
                fits = [name for name, modes in item.spec["values"].items() if mode in modes]
                raise SettingError(f"{item.name} is one of {', '.join(fits)} in mode {mode}")
            return
        if not self._has_variant(image, item, variant, index):
            for name, value in combos[0].items():
                self.write_bits(image, self._choice("mode").fields[name], index, value)

    def transmit_frequencies(self, channel: Channel) -> list[int]:
        """Every frequency the radio can transmit on with this channel."""
        tx = channel.tx_hz()
        if tx is None and "inhibit" in self.spec["tx"]:
            return []
        found = [] if tx is None else [tx]
        if channel.freq_hz not in found and any(
                value and self.extras[name].spec.get("transmits_on_receive") for name, value in channel.extra.items()):
            found.append(channel.freq_hz)
        return found

    def channels(self, image: bytes | bytearray) -> tuple[list[Channel], list[dict]]:
        """All used numbered channels, and the slots that could not be decoded."""
        return self._decode_all(image, self.numbers)

    def special_channels(self, image: bytes | bytearray) -> tuple[list[Channel], list[dict]]:
        """All used special channels, and those that could not be decoded."""
        return self._decode_all(image, [name for part in self.sets for name in part.numbers])

    def _decode_all(self, image: bytes | bytearray, numbers) -> tuple[list[Channel], list[dict]]:
        found, problems = [], []
        for number in numbers:
            try:
                ch = self.decode(image, number)
            except ChannelError as exc:
                problems.append({"number": number, "problem": str(exc)})
                continue
            if ch is not None:
                found.append(ch)
        return found, problems

    def check(self, channel: Channel, old: Channel | None = None) -> list[str]:
        """Reasons this radio cannot hold the channel, which replaces old; empty when it can."""
        try:
            part = self.part(channel.number)
        except ChannelError as exc:
            part, reasons = self, [str(exc)]
        else:
            reasons = []
        if part is not self:
            return part.check(channel, old)
        for name, value in channel.extra.items():
            item = self.extras.get(name)
            if item is None:
                known = ", ".join(self.extras) or "none"
                reasons.append(f"extra field {name} is not one of this radio's ({known})")
            elif item.read_only and (old is None or old.extra.get(name) != value):
                reasons.append(f"{name} is read only: {item.read_only}")
        if self.special and self.special.ranges_hz:
            low, high = self.special.ranges_hz[self._index(channel.number)]
            if not low <= channel.freq_hz <= high:
                reasons.append(f"it has to stay between {low} and {high} Hz")
        if channel.skip and "skip" not in self.spec and self.special:
            reasons.append("it has no skip")
        if channel.name and "name" not in self.spec:
            reasons.append("it has no name")
        if not _inside(channel.freq_hz, self.rx_ranges_hz):
            reasons.append(f"{channel.freq_hz} Hz is outside the radio's receive ranges")
        tx = channel.tx_hz()
        if tx is not None and tx <= 0:
            reasons.append("transmit frequency is not positive")
        if channel.mode not in self.modes:
            reasons.append(f"mode {channel.mode} is not one of {', '.join(self.modes)}")
        if channel.duplex not in self.duplexes:
            reasons.append(f"duplex {channel.duplex!r} is not supported; use one of "
                           f"{', '.join(repr(d) for d in self.duplexes)}")
        kept_power = old is not None and old.power == channel.power
        if self.power_levels and channel.power not in self.power_watts() and not kept_power:
            reasons.append(f"power must be one of {', '.join(p.name for p in self.power_levels)}")
        name = channel.name.upper() if self.name_upper else channel.name
        if "name" in self.spec and len(name) > self.name_length:
            reasons.append(f"name is longer than {self.name_length} characters")
        bad = sorted(set(c for c in name if c not in self.name_charset))
        if bad:
            reasons.append(f"name has characters the radio cannot show: {''.join(bad)!r}")
        if not reasons:
            image = bytearray(self.image_size)
            # A form of the mode that was only kept may give way to the new mode, so it is no reason.
            kept = {name for name, item in self.extras.items() if item.kind == "mode_variant"
                    and old is not None and old.extra.get(name) == channel.extra.get(name)}
            asked = replace(channel, power=self.default_power() if kept_power else channel.power,
                            extra={k: v for k, v in channel.extra.items() if k not in kept})
            try:
                self._write_groups(image, self._index(channel.number), asked, None)
            except ChannelError as exc:
                reasons.append(str(exc))
        return reasons

    def default_power(self) -> str:
        return self.power_levels[-1].name if self.power_levels else ""

    def apply(self, image: bytearray, number: int | str, channel: Channel | None) -> None:
        """Write a channel into the image, or clear the slot when channel is None."""
        part = self.part(number)
        if part is not self:
            part.apply(image, number, channel)
            return
        index = self._index(number)
        if str(number) in self.spec.get("locked", {}):
            raise ChannelError(f"channel {number}: {self.spec['locked'][str(number)]}")
        old = None if self.is_empty(image, index) else self.decode(image, number)
        if channel is None:
            referenced = [] if old is None else self.references_to(image, number)
            if referenced:
                raise ChannelError(referenced[0])
            self.clear(image, number)
            return
        if channel.number != number:
            raise ChannelError("channel number does not match the slot")
        if old is None and "edit_only" in self.spec:
            raise ChannelError(f"channel {number}: {self.spec['edit_only']}")
        if channel.mode in self.spec.get("mode_read_only", ()) and (old is None or old.mode != channel.mode):
            raise ChannelError(f"channel {number}: {channel.mode} channels need settings this definition "
                               "does not cover; create them on the radio or with its own software")
        missing = [name for name in self.spec["mode_needs"].get(channel.mode, ()) if name not in channel.extra]
        if missing and (old is None or old.mode != channel.mode):
            raise ChannelError(f"channel {number}: a {channel.mode} channel needs extra {', '.join(missing)}")
        reasons = self.check(channel, old)
        if reasons:
            raise ChannelError(f"channel {number}: " + "; ".join(reasons))
        if self.special and self.special.ascending:
            self._check_order(image, index, channel)
        if old is None:
            count = self._count_after(image, index, True)
            _run_ops(self, image, index, self.spec["create"])
            if count is not None:
                self.write_num(image, _num(self.spec["stored_count"]), 0, count)
        self._write_groups(image, index, channel, old)

    def _count_after(self, image, index: int, used: bool) -> int | None:
        """The stored number of channels once a slot is added or cleared; None on a radio that
        does not keep its channels without gaps."""
        if "stored_count" not in self.spec:
            return None
        num = _num(self.spec["stored_count"])
        count = int.from_bytes(self.read_raw(image, num, 0), num.endian)
        if index != (count if used else count - 1):
            raise ChannelError(f"channel {self.first + index}: the radio keeps channels without gaps; only "
                               + (f"{self.first + count} can be added next" if used
                                  else f"the last one, {self.first + count - 1}, can be cleared"))
        return index + used

    def _check_order(self, image: bytes | bytearray, index: int, channel: Channel) -> None:
        for i in (index - 1, index + 1):
            if not 0 <= i < self.count or self.is_empty(image, i):
                continue
            other = self.read_hz(image, self.spec["freq"], i)
            if channel.freq_hz <= other if i < index else channel.freq_hz >= other:
                raise ChannelError(f"channel {channel.number}: there is one of these per band, in order, so it has "
                                   f"to stay {'above' if i < index else 'below'} {self.numbers[i]} ({other} Hz)")

    def clear(self, image: bytearray, number: int | str) -> None:
        """Empty a slot whatever refers to it; ``references_to`` tells what does."""
        part = self.part(number)
        index = part._index(number)
        if part.is_empty(image, index):
            return
        if str(number) in part.spec.get("locked", {}):
            raise ChannelError(f"channel {number}: {part.spec['locked'][str(number)]}")
        if "edit_only" in part.spec:
            raise ChannelError(f"channel {number}: {part.spec['edit_only']}")
        if "clear" not in part.spec:
            raise ChannelError(f"channel {number} always holds a frequency; change it instead")
        count = part._count_after(image, index, False)
        _run_ops(part, image, index, part.spec["clear"])
        if count is not None:
            part.write_num(image, _num(part.spec["stored_count"]), 0, count)

    def references_to(self, image: bytes | bytearray, number: int | str) -> list[str]:
        """What refers to a channel and has to let go of it before the slot can be empty."""
        part = self.part(number)
        return [f"channel {number}: {cond['reason']}" for cond in part.spec.get("refuse_clear_if", [])
                if _condition(part, image, part._index(number), cond)]

    def apply_checksums(self, image: bytearray) -> None:
        for start, stop, at in self.checksums:
            image[at] = sum(image[start:stop + 1]) & 0xFF

    def checksums_ok(self, image: bytes | bytearray) -> bool:
        return all(image[at] == sum(image[start:stop + 1]) & 0xFF for start, stop, at in self.checksums)

    def check_image(self, image: bytes | bytearray) -> None:
        if len(image) != self.image_size:
            raise DefinitionError(f"image is {len(image)} bytes; {self.model} images are {self.image_size}")
        for at, expected in self.magic:
            if bytes(image[at:at + len(expected)]) != expected:
                raise DefinitionError(f"image does not carry the {self.model} marker at offset {at}")

    # Groups -----------------------------------------------------------------

    def _index(self, number: int | str) -> int:
        return self.numbers.index(number)

    @cached_property
    def _channels_by_index(self) -> dict[int, int | str]:
        """The channel behind each index that other parts of the image use."""
        return {(self.special.index if self.special else 0) + i: number for i, number in enumerate(self.numbers)}

    def references(self, item: SettingField) -> dict[int, int | str]:
        """The channels a setting can name, by the index it stores."""
        if item.kind != "channel":
            return {}
        sets = [s for s in self.sets if s.special.id in item.spec.get("sets", ())]
        return {i: number for part in (self, *sets) for i, number in part._channels_by_index.items()}

    def _write_groups(self, image: bytearray, index: int, ch: Channel, old: Channel | None) -> None:
        def changed(*names):
            return old is None or any(getattr(old, n) != getattr(ch, n) for n in names)

        if changed("freq_hz"):
            self.write_hz(image, self.spec["freq"], index, ch.freq_hz)
            for item in self.spec.get("derived", []):
                self.write_bits(image, _bits(item["bits"]), index, _from_freq(item, ch.freq_hz))
        kept_simplex = old is not None and not old.duplex and not ch.duplex and self.spec["tx"]["scheme"] == "offset"
        if changed("freq_hz", "duplex", "offset_hz") and not kept_simplex:   # some radios keep an offset for later
            _encode_tx(self, image, index, ch)
        if changed("mode"):
            self._encode_choice(image, "mode", index, ch.mode)
        if changed("tx_tone", "rx_tone"):
            _encode_tones(self, image, index, parse_tone(ch.tx_tone), parse_tone(ch.rx_tone))
        if "name" in self.spec and changed("name"):
            self._encode_name(image, index, ch.name)
        if self.power_levels and changed("power"):
            level = next((p for p in self.power_levels if p.name == ch.power), None)
            if level is None:
                raise ChannelError(f"power {ch.power} is not a level the definition knows")
            self.write_bits(image, _bits(self.spec["power"]["bits"]), index, level.value)
        if "skip" in self.spec and changed("skip"):
            self._encode_choice(image, "skip", index, "skip" if ch.skip else "scan")
        held = self._decode_extra(image, index)
        for name, value in ch.extra.items():
            wanted = old is None or name not in old.extra or old.extra[name] != value
            if self.extras[name].kind == "mode_variant":
                self._write_variant(image, self.extras[name], value, ch.mode, index, wanted)
            elif wanted and (name not in held or held[name] != value):
                item = self.extras[name]
                item.write(image, value, self.references(item), self._address(item.table, index, 0))

    def _decode_choice(self, image, group: str, index: int) -> str | None:
        choice = self._choice(group)
        current = {name: self.read_bits(image, bits, index) for name, bits in choice.fields.items()}
        for value, combos in choice.values.items():
            for combo in combos:
                if all(current[k] == v for k, v in combo.items()):
                    return value
        return None

    def _encode_choice(self, image: bytearray, group: str, index: int, value: str) -> None:
        choice = self._choice(group)
        for name, v in choice.values[value][0].items():
            self.write_bits(image, choice.fields[name], index, v)

    def _decode_power(self, image, index: int) -> str:
        if not self.power_levels:
            return ""
        value = self.read_bits(image, _bits(self.spec["power"]["bits"]), index)
        for level in self.power_levels:
            if level.value == value:
                return level.name
        return f"stored {value}"

    def _decode_name(self, image, index: int) -> str:
        if "name" not in self.spec:
            return ""
        spec = self.spec["name"]
        addr = self._address(spec["table"], index, spec["at"])
        raw = bytes(image[addr:addr + self.name_length])
        text = raw.replace(b"\xff", b" ").replace(b"\x00", b" ").decode("latin-1")
        return text.rstrip()

    def _encode_name(self, image: bytearray, index: int, name: str) -> None:
        spec = self.spec["name"]
        if self.name_upper:
            name = name.upper()
        data = name.encode("latin-1").ljust(self.name_length, bytes([spec["pad"]]))
        data += bytes([spec.get("tail_fill", spec["pad"])]) * spec.get("tail", 0)
        addr = self._address(spec["table"], index, spec["at"])
        image[addr:addr + len(data)] = data
        _run_ops(self, image, index, spec.get("also", []))

    # Settings ---------------------------------------------------------------

    def settings_of(self, image: bytes | bytearray) -> dict[str, SettingField]:
        """The settings this image's radio has, as it stores them."""
        return {name: item.fitted(image) for name, item in self.settings.items() if item.applies(image)}

    def setting_values(self, image: bytes | bytearray) -> dict[str, dict]:
        """What each setting of this image's radio holds: its value, or the stored bytes
        when they are not a value the definition knows."""
        found = {}
        for name, item in self.settings_of(image).items():
            try:
                found[name] = {"value": item.read(image, self.references(item))}
            except SettingError:
                found[name] = {"value": None, "stored": item.raw(image).hex()}
        return found

    def list_settings(self, image: bytes | bytearray) -> list[dict]:
        known = self.settings_of(image)
        return [{"name": name, **_describe_field(known[name]), **held}
                for name, held in self.setting_values(image).items()]

    def write_settings(self, image: bytearray, values: dict) -> list[str]:
        """Write settings into the image; returns what could not be written and why.
        Other bytes, and settings that already hold the value, are left alone."""
        before = bytes(image)
        known, held = self.settings_of(image), self.setting_values(image)
        problems = []
        for name, value in values.items():
            item = known.get(name)
            if name not in self.settings:
                problems.append(f"{self.model} has no setting {name}")
            elif item is None:
                problems.append(f"{name} is not documented for this radio's firmware")
            elif item.read_only:
                problems.append(f"{name} is read only: {item.read_only}")
            elif held[name] != {"value": value}:
                try:
                    self._write_setting(image, item, value)
                except ChannelError as exc:
                    problems.append(str(exc))
        now = self.setting_values(image)
        for name in now:
            other = self.settings[name].spec.get("differs_from")
            if (name in values or other in values) and other in now and now[name] == now[other]:
                problems.append(f"{name} and {other} must differ")
        self._apply_block_checksums(before, image)
        return problems

    def _apply_block_checksums(self, before: bytes, image: bytearray) -> None:
        for start, stop, at in self.block_checksums:
            if image[start:stop + 1] != before[start:stop + 1]:
                image[at] = sum(image[start:stop + 1]) & 0xFF

    # Lists ------------------------------------------------------------------

    def describe_lists(self) -> dict[str, dict]:
        return {name: {"label": item.label, "numbers": [item.numbers[0], item.numbers[-1]],
                       "fields": {key: _describe_field(f) for key, f in item.fields.items()},
                       **({"note": item.note} if item.note else {})}
                for name, item in self.lists.items()}

    def list_entries(self, image: bytes | bytearray, name: str) -> dict[int, dict]:
        return self.lists[name].entries(image, self._channels_by_index)

    def write_lists(self, image: bytearray, changes: dict) -> list[str]:
        """Change, add or remove (None) list entries; returns what could not be done and why.
        Removals run from the highest number down, the rest from the lowest up, so that
        entries kept without gaps can go or come together."""
        before, problems = bytes(image), []
        for name, entries in changes.items():
            if name not in self.lists or not isinstance(entries, dict):
                problems.append(f"{self.model} has no list {name}; it has {', '.join(self.lists) or 'none'}"
                                if name not in self.lists else f"{name} needs an object of numbers and entries")
                continue
            try:
                wanted = {int(number): values for number, values in entries.items()}
            except ValueError:
                problems.append(f"{name}: entries are named by their number")
                continue
            held = bytes(image)
            for number in sorted(wanted, key=lambda n: (wanted[n] is not None, n if wanted[n] is not None else -n)):
                try:
                    self.lists[name].write(image, number, wanted[number], self._channels_by_index)
                except SettingError as exc:
                    problems.append(str(exc))
            if image != held and not problems:
                try:
                    self.lists[name].finish(image, self._channels_by_index)
                except SettingError as exc:
                    problems.append(str(exc))
        self._apply_block_checksums(before, image)
        return problems

    def dangling(self, image: bytes | bytearray) -> set[str]:
        """What names a channel or a list entry that is not in use."""
        found = set()
        for item in self.lists.values():
            found |= item.references(image, self._channels_by_index)
        for ch in self.channels(image)[0]:
            found |= {(f"channel {ch.number}", self.extras[name].spec["refers_to"], value)
                      for name, value in ch.extra.items()
                      if "refers_to" in self.extras[name].spec and not isinstance(value, str)
                      and ch.mode in self.extras[name].spec.get("refers_in", self.modes)}
        for name, held in self.setting_values(image).items():
            target = self.settings[name].spec.get("refers_to")
            if target and held["value"] is not None and not isinstance(held["value"], str):
                found.add((name, target, held["value"]))

        def used(target: str, number: int) -> bool:
            if target == CHANNELS:
                return number in self.numbers and self.in_use(image, number)
            return self.lists[target].is_used(image, number)

        return {f"{where} names {self.lists[target].label.lower() if target != CHANNELS else 'channel'} {number}, "
                "which is not in use" for where, target, number in found if not used(target, number)}

    def _write_setting(self, image: bytearray, item: SettingField, value) -> None:
        channels = self.references(item)
        item.encode(value, channels)
        if item.kind == "channel" and value is not None and not self.in_use(image, value):
            raise SettingError(f"{item.name}: channel {value} is not in use")
        item.write(image, value, channels)

    def vfo_channel(self, image: bytes | bytearray, vfo: dict) -> Channel:
        """A VFO as a channel, for the checks that channels get."""
        held = {key: self.settings[vfo[key]].read(image, {})
                for key in ("freq", "shift", "offset", "power", "bandwidth")}
        duplex = held["shift"] if held["shift"] != "off" and held["offset"] else ""
        return Channel(self.first, held["freq"], vfo["name"], duplex, held["offset"] if duplex else 0,
                       "FM" if held["bandwidth"] == "wide" else "NFM", power=held["power"])

    def undocumented(self, image: bytes | bytearray) -> list[tuple[int, int]]:
        """Ranges of the image (start, stop) that nothing in the definition describes."""
        known = bytearray(self.image_size)

        def mark(start: int, stop: int) -> None:
            known[start:stop] = b"\x01" * (stop - start)

        for at, expected in self.magic:
            mark(at, at + len(expected))
        for _, _, at in self.checksums + self.block_checksums:
            mark(at, at + 1)
        for part in (self, *self.sets):
            for t in part.tables.values():
                mark(t.offset, t.offset + part.count * t.stride if t.stride else t.end(part.count))
        for area in self.areas:
            mark(area["at"], area["at"] + area["size"])
        for item in self.settings_of(image).values():
            for at in item.covers():
                mark(at, at + 1)
        for item in self.lists.values():
            for start, stop in item.covers():
                mark(start, stop)
        ranges, start = [], None
        for at, seen in enumerate(known + b"\x01"):
            if not seen and start is None:
                start = at
            elif seen and start is not None:
                ranges.append((start, at))
                start = None
        return ranges


def _describe_field(item: SettingField) -> dict:
    data = {"label": item.label, "group": item.spec.get("group", "")}
    data.update({"read_only": item.read_only} if item.read_only else {"takes": item.allowed()})
    if "note" in item.spec:
        data["note"] = item.spec["note"]
    return data


# Tone schemes ---------------------------------------------------------------

def _decode_tones(d: RadioDefinition, image, index: int) -> tuple[Tone | None, Tone | None]:
    spec = d.spec["tones"]
    scheme = spec["scheme"]
    dcs = DCS_LISTS[spec.get("dcs", "standard")]
    if scheme == "code16":
        return tuple(tone_from_code(d.read_num(image, _num(spec[k]), index), spec) for k in ("tx", "rx"))
    if scheme == "flag_index":
        types = {v: k for k, v in spec["types"].items()}
        out = []
        for side in ("tx", "rx"):
            kind = types.get(d.read_bits(image, _bits(spec[f"{side}_type"]), index), "none")
            code = d.read_bits(image, _bits(spec[f"{side}_code"]), index)
            if kind == "ctcss" and code < len(CTCSS_TONES):
                out.append(Tone("ctcss", CTCSS_TONES[code]))
            elif kind in ("dcs", "dcs_reversed") and code < len(dcs):
                out.append(Tone("dcs", dcs[code], kind == "dcs_reversed"))
            else:
                out.append(None)
        return out[0], out[1]
    if scheme == "type_index":
        out = []
        for side in ("tx", "rx"):
            kind = {v: k for k, v in spec["types"].items()}.get(d.read_bits(image, _bits(spec[f"{side}_type"]), index))
            if kind == "ctcss":
                i = d.read_bits(image, _bits(spec[f"{side}_ctcss"]), index) - spec.get("ctcss_index_offset", 0)
                out.append(Tone("ctcss", CTCSS_TONES[i]) if 0 <= i < len(CTCSS_TONES) else None)
            elif kind == "dcs":
                value = d.read_num(image, _num(spec[f"{side}_dcs"]), index)
                inverted = value >= spec["inverted_add"]
                code = int(f"{value - spec['inverted_add'] if inverted else value:o}")
                out.append(Tone("dcs", code, inverted) if code in dcs else None)
            else:
                out.append(None)
        return out[0], out[1]
    if scheme == "bcd16":
        return tuple(_bcd16_decode(d.read_num(image, _num(spec[k]), index), spec, dcs) for k in ("tx", "rx"))
    if scheme == "single_tone":
        mode = d.read_bits(image, _bits(spec["mode"]), index)
        pattern = spec["modes"][mode] if mode < len(spec["modes"]) else None
        if not pattern:
            return None, None
        pol_index = d.read_bits(image, _bits(spec["polarity"]["bits"]), index)
        pols = spec["polarity"]["values"]
        pol = pols[pol_index] if pol_index < len(pols) and pols[pol_index] else ["N", "N"]
        tone_i = d.read_bits(image, _bits(spec["tone"]), index)
        dcs_i = d.read_bits(image, _bits(spec["dcs_code"]), index)
        out = []
        for side, kind in enumerate(pattern):
            if kind == "ctcss" and tone_i < len(CTCSS_TONES):
                out.append(Tone("ctcss", CTCSS_TONES[tone_i]))
            elif kind == "dcs" and dcs_i < len(dcs):
                out.append(Tone("dcs", dcs[dcs_i], pol[side] == "R"))
            else:
                out.append(None)
        return out[0], out[1]
    raise DefinitionError(f"unknown tone scheme {scheme}")


BCD16_DCS = {"8": False, "c": True}   # first digit of a stored DCS code: sent normal or reversed


def _bcd16_decode(value: int, spec: dict, dcs: tuple[int, ...]) -> Tone | None:
    digits = f"{value:04x}"
    if value in spec["none"] or not digits[1:].isdigit():
        return None
    if digits[0] in BCD16_DCS:
        code = int(digits[1:])
        return Tone("dcs", code, BCD16_DCS[digits[0]]) if code in dcs else None
    hz = round(int(digits) / 10, 1) if digits.isdigit() else 0
    return Tone("ctcss", hz) if hz in CTCSS_TONES else None


def _encode_tones(d: RadioDefinition, image: bytearray, index: int,
                  tx: Tone | None, rx: Tone | None) -> None:
    spec = d.spec["tones"]
    scheme = spec["scheme"]
    dcs = DCS_LISTS[spec.get("dcs", "standard")]

    def dcs_index(tone: Tone) -> int:
        if tone.value not in dcs:
            raise ChannelError(f"DCS {tone.value:03d} is not available on this radio")
        return dcs.index(tone.value)

    if scheme == "code16":
        for key, tone in (("tx", tx), ("rx", rx)):
            d.write_num(image, _num(spec[key]), index, tone_to_code(tone, spec))
        return
    if scheme == "bcd16":
        for key, tone in (("tx", tx), ("rx", rx)):
            if tone is None:
                value = spec["none"][0]
            elif tone.kind == "ctcss":
                value = int(f"{round(tone.value * 10)}", 16)
            else:
                dcs_index(tone)
                prefix = next(p for p, reversed_ in BCD16_DCS.items() if reversed_ == tone.reversed)
                value = int(f"{prefix}{tone.value:03d}", 16)
            d.write_num(image, _num(spec[key]), index, value)
        return
    if scheme == "flag_index":
        for side, tone in (("tx", tx), ("rx", rx)):
            if tone is None:
                kind, code = "none", 0
            elif tone.kind == "ctcss":
                kind, code = "ctcss", CTCSS_TONES.index(tone.value)
            else:
                kind, code = ("dcs_reversed" if tone.reversed else "dcs"), dcs_index(tone)
            d.write_bits(image, _bits(spec[f"{side}_type"]), index, spec["types"][kind])
            d.write_bits(image, _bits(spec[f"{side}_code"]), index, code)
        return
    if scheme == "type_index":
        for side, tone in (("tx", tx), ("rx", rx)):
            kind = tone.kind if tone else "none"
            d.write_bits(image, _bits(spec[f"{side}_type"]), index, spec["types"][kind])
            if tone and tone.kind == "ctcss":
                d.write_bits(image, _bits(spec[f"{side}_ctcss"]), index,
                             CTCSS_TONES.index(tone.value) + spec.get("ctcss_index_offset", 0))
            elif tone:
                dcs_index(tone)
                value = int(f"{tone.value:d}", 8) + (spec["inverted_add"] if tone.reversed else 0)
                d.write_num(image, _num(spec[f"{side}_dcs"]), index, value)
        if "squelch" in spec:
            squelch = spec["squelch"]
            d.write_bits(image, _bits(squelch["bits"]), index, squelch["tone" if rx else "carrier"])
        return
    if scheme == "single_tone":
        kinds = [tx.kind if tx else "", rx.kind if rx else ""]
        if tx and rx and tx.kind == rx.kind and tx.value != rx.value:
            raise ChannelError("this radio keeps one tone and one DCS code per channel; "
                               "transmit and receive must use the same value")
        try:
            mode = next(i for i, p in enumerate(spec["modes"]) if p == kinds)
        except StopIteration:
            raise ChannelError(f"this radio has no squelch type for transmit {kinds[0] or 'none'} "
                               f"and receive {kinds[1] or 'none'}") from None
        d.write_bits(image, _bits(spec["mode"]), index, mode)
        for tone in (tx, rx):
            if tone and tone.kind == "ctcss":
                d.write_bits(image, _bits(spec["tone"]), index, CTCSS_TONES.index(tone.value))
            elif tone:
                d.write_bits(image, _bits(spec["dcs_code"]), index, dcs_index(tone))
        if "dcs" in kinds:
            pol = ["R" if t and t.kind == "dcs" and t.reversed else "N" for t in (tx, rx)]
            try:
                value = spec["polarity"]["values"].index(pol)
            except ValueError:
                raise ChannelError(f"this radio cannot send DCS {pol[0]} and receive {pol[1]}") from None
            d.write_bits(image, _bits(spec["polarity"]["bits"]), index, value)
        return
    raise DefinitionError(f"unknown tone scheme {scheme}")


# Transmit frequency schemes -----------------------------------------------

def _decode_tx(d: RadioDefinition, image, index: int, freq: int) -> tuple[str, int]:
    spec = d.spec["tx"]
    if "inhibit" in spec and d.read_bits(image, _bits(spec["inhibit"]), index):
        return "off", 0
    if spec["scheme"] == "absolute":
        num = _num(spec["freq"])
        raw = d.read_raw(image, num, index)
        if raw in (b"\xff" * num.size, b"\x00" * num.size):
            return "off", 0
        tx = d.read_hz(image, num, index)
        if tx == freq:
            return "", 0
        if abs(tx - freq) > spec["split_above_hz"]:
            return "split", tx
        return ("+" if tx > freq else "-"), abs(tx - freq)
    offset = d.read_hz(image, _num(spec["offset"]), index)
    value = d.read_bits(image, _bits(spec["duplex"]), index)
    off = spec.get("off")
    if off and value == off["value"] and offset == freq:
        return "off", 0
    if offset == 0 and spec.get("zero_offset_is_simplex", False):
        return "", 0
    names = {v: k for k, v in spec["values"].items()}
    duplex = names.get(value, "")
    return duplex, (offset if duplex else 0)


def _encode_tx(d: RadioDefinition, image: bytearray, index: int, ch: Channel) -> None:
    spec = d.spec["tx"]
    if "inhibit" in spec:
        d.write_bits(image, _bits(spec["inhibit"]), index, int(ch.duplex == "off"))
    if spec["scheme"] == "absolute":
        num = _num(spec["freq"])
        tx = ch.freq_hz if ch.duplex == "off" and "inhibit" in spec else ch.tx_hz()
        if tx is None:
            d.fill(image, num.table, index, num.at, num.size, 0xFF)
        else:
            d.write_hz(image, num, index, tx)
        return
    offset_num, duplex_bits = _num(spec["offset"]), _bits(spec["duplex"])
    if "inhibit" in spec and ch.duplex == "off":
        d.write_bits(image, duplex_bits, index, spec["values"][""])
        d.write_hz(image, offset_num, index, 0)
        return
    if ch.duplex == "off":
        d.write_bits(image, duplex_bits, index, spec["off"]["value"])
        d.write_hz(image, offset_num, index, ch.freq_hz)
        return
    d.write_bits(image, duplex_bits, index, spec["values"][ch.duplex])
    d.write_hz(image, offset_num, index, ch.offset_hz if ch.duplex else 0)


# Conditions and operations ------------------------------------------------

def _condition(d: RadioDefinition, image, index: int, cond: dict) -> bool:
    if "bits" in cond:
        return d.read_bits(image, _bits(cond["bits"]), index) == cond["equals"]
    if "raw" in cond:
        num = _num(cond["raw"])
        return d.read_raw(image, num, index).hex() in cond["in"]
    if "num" in cond:
        num = _num(cond["num"])
        value = int.from_bytes(d.read_raw(image, num, index), num.endian)
        if cond.get("at_most_index"):
            return value <= index
        return value == _referred_as(d, index) if cond.get("equals_index") else value in cond["in"]
    if "references" in cond:
        ref = cond["references"]
        for group in range(ref.get("groups", 1)):
            base = ref["offset"] + group * ref.get("group_stride", 0)
            for i in range(ref["count"]):
                addr = base + i * ref["size"]
                value = int.from_bytes(image[addr:addr + ref["size"]], ref["endian"])
                if value != ref["free"] and value & ref["mask"] == _referred_as(d, index):
                    return True
        return False
    raise DefinitionError(f"unknown condition {cond}")


def _referred_as(d: RadioDefinition, index: int) -> int:
    return index + (d.special.index if d.special else 0)


def _run_ops(d: RadioDefinition, image: bytearray, index: int, ops: list[dict]) -> None:
    for op in ops:
        if "fill" in op:
            d.fill(image, op["table"], index, op.get("at", 0), op["size"], op["fill"])
        elif "bits" in op:
            d.write_bits(image, _bits(op["bits"]), index, op["value"])
        else:
            raise DefinitionError(f"unknown operation {op}")


def _from_freq(item: dict, hz: int) -> int:
    for low, high, value in item["from_freq"]:
        if low <= hz <= high:
            return value
    return item["default"]


def _inside(hz: int, ranges) -> bool:
    return any(low <= hz <= high for low, high in ranges)


# Loading --------------------------------------------------------------------

def _bits(raw) -> Bits:
    return raw if isinstance(raw, Bits) else Bits(raw.get("table", "record"), raw["byte"],
                                                  raw.get("shift", 0), raw.get("width", 1))


def _num(raw) -> Num:
    return raw if isinstance(raw, Num) else Num(
        raw.get("table", "record"), raw["at"], raw["size"], raw.get("type", "uint"),
        raw.get("endian", "little"), raw.get("unit_hz", 1), tuple(raw.get("steps_hz", ())))


def _need(raw: dict, key: str, where: str):
    if key not in raw:
        raise DefinitionError(f"{where}: field missing: {key}")
    return raw[key]


def _parse_choice(raw: dict, where: str) -> Choice:
    fields = {name: _bits(b) for name, b in _need(raw, "fields", where).items()}
    values = {}
    for value, combos in _need(raw, "values", where).items():
        combos = combos if isinstance(combos, list) else [combos]
        for combo in combos:
            if set(combo) - set(fields):
                raise DefinitionError(f"{where}: {value} names unknown fields")
        values[value] = tuple(combos)
    return Choice(fields, values)


def _parse_checksums(raw: list) -> tuple[tuple[int, int, int], ...]:
    return tuple((int(c["start"]), int(c["stop"]), int(c["at"])) for c in raw)


def _parse_tables(raw: dict) -> dict[str, Table]:
    return {name: Table(int(t["offset"]), int(t.get("stride", 0)), int(t.get("bit_stride", 0)),
                        tuple((int(r["from"]), int(r["offset"])) for r in t.get("runs", [])))
            for name, t in raw.items()}


def _with_shared_settings(raw: dict, where: str) -> dict:
    """The definition with the settings, vfos and areas of the built-in one it names in
    ``settings_like``. Its own come on top; a setting given as null is left out."""
    if "settings_like" not in raw:
        return raw
    path = BUILTIN_DIR / f"{raw['settings_like']}.json"
    if not path.exists():
        raise DefinitionError(f"{where}: settings_like names no built-in definition")
    base = _with_shared_settings(json.loads(path.read_text(encoding="utf-8")), path.name)
    settings = {**base.get("settings", {}), **raw.get("settings", {})}
    return {"vfos": base.get("vfos", []), "areas": base.get("areas", []), **raw,
            "settings": {name: spec for name, spec in settings.items() if spec is not None}}


def _parse_vfos(raw: list, settings: dict[str, SettingField], levels, where: str) -> tuple[dict, ...]:
    """Each VFO names the settings that decide where and how it transmits."""
    needs = {"shift": {"off", "+", "-"}, "bandwidth": {"wide", "narrow"}, "power": {p.name for p in levels}}
    for vfo in raw:
        for key in ("name", "freq", "shift", "offset", "power", "bandwidth"):
            _need(vfo, key, f"{where} vfos")
        for key in ("freq", "offset", *needs):
            if vfo[key] not in settings:
                raise DefinitionError(f"{where}: {vfo['name']}: no setting {vfo[key]}")
        for key, values in needs.items():
            if set(settings[vfo[key]].spec.get("values", ())) != values:
                raise DefinitionError(f"{where}: {vfo[key]} needs the values {', '.join(sorted(values))}")
    return tuple(raw)


def parse_definition(raw: dict, path: Path | None = None) -> RadioDefinition:
    where = path.name if path else "radio definition"
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise DefinitionError(f"{where}: format must be {FORMAT}")
    raw = _with_shared_settings(raw, where)
    ch = _need(raw, "channels", where)
    tables = _parse_tables(_need(ch, "tables", where))
    if "record" not in tables:
        raise DefinitionError(f"{where}: channels.tables needs a record table")
    spec = {k: v for k, v in ch.items() if k not in ("first", "count", "tables")}
    for key in ("freq", "tx", "mode", "tones", "name", "empty_when") + (
            () if "edit_only" in spec else ("create", "clear")):
        _need(spec, key, f"{where} channels")
    spec["freq"] = _num(spec["freq"])
    spec["mode_read_only"] = tuple(spec["mode"].get("read_only", ()))
    spec["mode_needs"] = spec["mode"].get("needs", {})
    spec["mode"] = _parse_choice(spec["mode"], f"{where} mode")
    unknown_modes = set(spec["mode"].values) - set(BANDWIDTH_HZ)
    if unknown_modes:
        raise DefinitionError(f"{where}: unknown modes {sorted(unknown_modes)}")
    if "skip" in spec:
        spec["skip"] = _parse_choice(spec["skip"], f"{where} skip")
        if set(spec["skip"].values) != {"skip", "scan"}:
            raise DefinitionError(f"{where}: skip needs the values skip and scan")
    if spec["tx"].get("scheme") not in ("absolute", "offset"):
        raise DefinitionError(f"{where}: tx.scheme must be absolute or offset")
    if spec["tones"].get("scheme") not in ("code16", "flag_index", "type_index", "bcd16", "single_tone"):
        raise DefinitionError(f"{where}: tones.scheme must be code16, flag_index, type_index, bcd16 or single_tone")
    if spec["tones"].get("dcs", "standard") not in DCS_LISTS:
        raise DefinitionError(f"{where}: tones.dcs must be one of {', '.join(DCS_LISTS)}")
    levels = tuple(PowerLevel(p["name"], float(p["watts"]), int(p["value"]))
                   for p in spec.get("power", {}).get("levels", []))
    name = spec["name"]
    image = _need(raw, "image", where)
    size = int(_need(image, "size", where))
    entries = {name: t.stride for name, t in tables.items() if t.stride}
    try:
        settings = parse_fields(raw.get("settings", {}), {"": size}, "", f"{where} settings")
        extras = parse_fields(spec.get("extra", {}), entries, "record", f"{where} channels.extra")
        lists = parse_lists(raw.get("lists", {}), _parse_tables, int(_need(ch, "first", where)), size, where)
        for item in (*settings.values(), *extras.values(), *(f for one in lists.values() for f in one.fields.values())):
            if item.spec.get("refers_to", CHANNELS) not in (CHANNELS, *lists):
                raise SettingError(f"{where}: {item.name}: refers_to names no list")
    except SettingError as exc:
        raise DefinitionError(str(exc)) from exc
    for area in raw.get("areas", []):
        for key in ("at", "size", "holds", "why"):
            _need(area, key, f"{where} areas")
        if area["at"] < 0 or area["at"] + area["size"] > size:
            raise DefinitionError(f"{where}: area {area['holds']} runs past the end of the image")
    definition = RadioDefinition(
        id=_need(raw, "id", where), vendor=_need(raw, "vendor", where), model=_need(raw, "model", where),
        protocol=_need(raw, "protocol", where), image_size=size,
        magic=tuple((int(m["at"]), bytes.fromhex(m["hex"])) for m in image.get("magic", [])),
        checksums=_parse_checksums(image.get("checksums", [])),
        block_checksums=_parse_checksums(image.get("block_checksums", [])),
        settings=settings, extras=extras, vfos=_parse_vfos(raw.get("vfos", []), settings, levels, where),
        areas=tuple(raw.get("areas", [])), lists=lists,
        rx_ranges_hz=tuple(tuple(r) for r in _need(raw, "rx_ranges_hz", where)),
        tx_ranges_hz=tuple(tuple(r) for r in _need(raw, "tx_ranges_hz", where)),
        first=int(_need(ch, "first", where)), count=int(_need(ch, "count", where)), tables=tables,
        spec=spec, power_levels=levels, name_length=int(_need(name, "length", where)),
        name_charset=_need(name, "charset", where), name_upper=bool(name.get("upper", False)),
        chirp=raw.get("chirp", {}), notes=tuple(raw.get("notes", [])), sources=tuple(raw.get("sources", [])),
        after_write=raw.get("after_write", ""), firmware_update=_parse_firmware_update(raw, where),
        path=path,
    )
    sets = tuple(_parse_special(definition, s, where) for s in ch.get("special", []))
    for part in (definition, *sets):
        if max(t.end(part.count) for t in part.tables.values()) > size:
            raise DefinitionError(f"{where}: channel tables run past the end of the image")
    names = [name for part in sets for name in part.numbers]
    if len({name.lower() for name in names}) != len(names) or any(channel_number(n) != n for n in names):
        raise DefinitionError(f"{where}: the names of special channels must differ and not be numbers")
    known = {part.special.id for part in sets}
    for item in settings.values():
        if not known.issuperset(item.spec.get("sets", ())):
            raise DefinitionError(f"{where}: {item.name}: sets names no special channels")
    definition = replace(definition, sets=sets, tried=raw.get("tried_on_radio", {}))
    for kind, record in definition.tried.items():
        if kind not in definition.kinds:
            raise DefinitionError(f"{where}: tried_on_radio has no {kind}, only {', '.join(definition.kinds)}")
        if set(record) != {"fields", "result"} or not all(record.values()):
            raise DefinitionError(f"{where}: tried_on_radio: {kind} needs the fields that were written on a real "
                                  "radio and the result")
        if unknown := set(record["fields"]) - definition.fields_of(kind):
            raise DefinitionError(f"{where}: tried_on_radio: {kind} has no field {', '.join(sorted(unknown))}")
    return definition


def _parse_firmware_update(raw: dict, where: str) -> dict:
    update = raw.get("firmware_update", {})
    if update and set(update) not in ({"why_not"}, {"loader", "bootloaders", "how", "tried"}):
        raise DefinitionError(f"{where}: firmware_update needs loader, bootloaders, how and tried, or why_not")
    return update


def _parse_special(main: RadioDefinition, raw: dict, where: str) -> RadioDefinition:
    """A special set as a definition of its own: the channel description of the radio with the
    set's tables and names, without the groups and extra fields it does not have."""
    where = f"{where} special"
    unknown = set(raw) - {"id", "label", "names", "first", "count", "index", "tables", "without", "ranges_hz",
                          "ascending", "empty_when", "create", "clear"}
    if unknown:
        raise DefinitionError(f"{where}: unknown {', '.join(sorted(unknown))}")
    first, count = int(raw.get("first", 1)), int(_need(raw, "count", where))
    templates = _need(raw, "names", where)
    names = tuple(name.replace("{n}", str(n)) for n in range(first, first + count) for name in templates)
    ranges = tuple(tuple(r) for r in raw.get("ranges_hz", []) for _ in raw["names"])
    if ranges and len(ranges) != len(names):
        raise DefinitionError(f"{where}: ranges_hz needs one range per number")
    tables = {name: Table(int(t["offset"]), int(t["stride"])) for name, t in _need(raw, "tables", where).items()}
    if "record" not in tables:
        raise DefinitionError(f"{where}: tables needs a record table")
    without = set(raw.get("without", ()))
    spec = {k: v for k, v in main.spec.items() if k not in without | {"clear", "special"}}
    spec.update({k: raw[k] for k in ("empty_when", "create", "clear") if k in raw})
    extras = {name: item for name, item in main.extras.items() if item.table in tables and name not in without}
    return replace(main, first=0, count=len(names), tables=tables, spec=spec, extras=extras, settings={}, vfos=(),
                   areas=(), special=SpecialSet(_need(raw, "id", where), _need(raw, "label", where), names,
                                                int(raw.get("index", 0)), ranges, bool(raw.get("ascending", False))))


def load_definitions(dirs: tuple[Path, ...]) -> dict[str, RadioDefinition]:
    """Definitions from each directory; a later directory may replace an earlier id."""
    found: dict[str, RadioDefinition] = {}
    for directory in dirs:
        for path in sorted(Path(directory).glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise DefinitionError(f"cannot read {path}: {exc}") from exc
            definition = parse_definition(raw, path)
            found[definition.id] = definition
    return found


def roundtrip(definition: RadioDefinition, image: bytes) -> dict:
    """Rewrite every channel of an image from its decoded value, as if it were new, and
    every setting and list entry.

    ``problems`` lists channels that cannot be decoded, cannot be written or decode
    differently afterwards: those point at a wrong field in the definition.
    ``changed_offsets`` lists bytes that differ after rewriting; some radios store
    padding or unused bits differently from what a new channel gets, so these are a
    hint to check, not an error. So are ``unreadable_settings``, which hold a value the
    definition does not know.
    """
    work = bytearray(image)
    channels, undecodable = definition.channels(image)
    special, undecodable_special = definition.special_channels(image)
    channels, undecodable = channels + special, undecodable + undecodable_special
    problems = [f"channel {p['number']}: {p['problem']}" for p in undecodable]
    for ch in channels:
        try:
            part = definition.part(ch.number)
            part._write_groups(work, part._index(ch.number), ch, None)
        except ChannelError as exc:
            problems.append(f"channel {ch.number}: {exc}")
            continue
        if definition.decode(work, ch.number) != ch:
            problems.append(f"channel {ch.number}: decodes differently after rewriting")
    unreadable = []
    known = definition.settings_of(image)
    for name, held in definition.setting_values(image).items():
        item = known[name]
        if "stored" in held:
            unreadable.append(f"{name}: stored value {held['stored']}")
        elif not item.read_only:
            item.write(work, held["value"], definition.references(item))
            if item.read(work, definition.references(item)) != held["value"]:
                problems.append(f"setting {name}: decodes differently after rewriting")
    numbered = definition._channels_by_index
    for item in definition.lists.values():
        for number, entry in item.entries(image, numbered).items():
            unreadable += [f"{item.label} {number} {name}: stored value {held}"
                           for name, held in entry.pop("stored", {}).items()]
            for name, value in entry.items():
                if not item.fields[name].read_only:
                    item.fields[name].write(work, value, numbered, item.base(item.fields[name], number))
            if any(item.entry(work, number, numbered)[name] != value for name, value in entry.items()):
                problems.append(f"{item.label} {number}: decodes differently after rewriting")
        try:
            item.finish(work, numbered)
        except SettingError as exc:
            problems.append(str(exc))
    changed = [i for i in range(len(image)) if work[i] != image[i]]
    return {"channels": len(channels), "problems": problems, "changed_offsets": changed,
            "unreadable_settings": unreadable}
