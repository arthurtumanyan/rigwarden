"""Settings a radio keeps beside its channels, and the extra fields of a channel.

A definition declares each one as a field: where it is, how it is stored and which
values the radio takes. ``RADIOS.md`` describes the format. Kinds:

- ``number``: stored as an unsigned or BCD number or one decimal digit per byte,
  shown as ``stored * scale + add``; ``special`` names stored values such as "off";
- ``choice``: one of a list of named values;
- ``bool``: on or off;
- ``text`` and ``digits``: characters, or one index into a digit list per byte (or per
  half byte, ``packed``);
- ``channel``: a memory number, or None;
- ``tone``: a CTCSS or DCS tone as channels write it, "" for none;
- ``mode_variant``: for a channel, which of the forms of its mode it has, such as
  automatic or fixed.

A field with ``read_only`` is decoded and never written. A stored value that the
declaration does not explain is reported as it is stored, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .channel import DCS_LISTS, ChannelError, parse_tone, tone_from_code, tone_to_code


class SettingError(ChannelError):
    """A setting value the radio or the definition does not allow."""


KINDS = {
    "number": {"stored", "endian", "scale", "add", "min", "max", "ranges", "unit", "special"},
    "choice": {"endian", "values"},
    "bool": {"inverted"},
    "text": {"pad", "charset", "pattern", "full", "length_at"},
    "digits": {"pad", "digits", "digits_when", "full", "packed", "length_at"},
    "channel": {"endian", "none", "sets"},
    "tone": {"endian", "none", "ctcss_min", "reversed_add", "dcs"},
    "mode_variant": {"values"},
}
COMMON = {"label", "group", "kind", "at", "table", "size", "shift", "width", "copies", "also", "from_freq",
          "when", "differs_from", "transmits_on_receive", "note", "read_only", "count", "items", "stride", "first",
          "refers_to", "refers_in", "within", "needed"}


@dataclass(frozen=True)
class SettingField:
    name: str
    kind: str
    at: int
    size: int
    spec: dict
    table: str = ""           # for channel fields: the table whose entry holds it

    @property
    def label(self) -> str:
        return self.spec["label"]

    @property
    def read_only(self) -> str:
        return self.spec.get("read_only", "")

    def covers(self) -> set[int]:
        """Offsets of every byte the field may write."""
        bytes_ = set()
        for at in (self.at, *self.spec.get("copies", ())):
            bytes_.update(range(at, at + self.size))
        for op in self.spec.get("also", ()):
            bytes_.update(range(op["at"], op["at"] + (len(op["hex"]) // 2 if "hex" in op else 1)))
        if "from_freq" in self.spec:
            bytes_.add(self.spec["from_freq"]["at"])
        if "length_at" in self.spec:
            bytes_.add(self.spec["length_at"])
        return bytes_

    def allowed(self) -> dict:
        """The values the field takes, for the caller to choose from."""
        spec = self.spec
        if self.kind == "number":
            out = {"ranges": self._ranges()}
            if spec.get("scale", 1) != 1:
                out["step"] = spec["scale"]
            if "unit" in spec:
                out["unit"] = spec["unit"]
            if "special" in spec:
                out["or"] = list(spec["special"])
            return out
        if self.kind in ("choice", "mode_variant"):
            return {"values": list(spec["values"])}
        if self.kind == "tone":
            return {"tone": 'such as "88.5", "D023N" or "D023R"; "" for none'}
        if self.kind == "bool":
            return {"values": [True, False]}
        if self.kind == "channel":
            return {"channel": "a used memory number" + (" or null" if "none" in spec else ""),
                    **({"or_special": spec["sets"]} if "sets" in spec else {})}
        return {"length": self.length, "characters": spec["charset" if self.kind == "text" else "digits"]}

    @property
    def length(self) -> int:
        """How many characters a text or a code holds."""
        return self.size * (2 if self.spec.get("packed") else 1)

    def _ranges(self) -> list[list[int]]:
        return self.spec.get("ranges") or [[self.spec["min"], self.spec["max"]]]

    def applies(self, image: bytes | bytearray) -> bool:
        """Whether this image's radio has the field (``when`` matches a text in the image)."""
        return "when" not in self.spec or _matches(image, self.spec["when"])

    def fitted(self, image: bytes | bytearray) -> SettingField:
        """The field as this image's radio stores it: with the digits of ``digits_when`` where that matches."""
        other = self.spec.get("digits_when")
        if other is None or not _matches(image, other):
            return self
        return replace(self, spec={**self.spec, "digits": other["digits"]})

    # Reading ----------------------------------------------------------------

    def raw(self, image: bytes | bytearray, base: int = 0) -> bytes:
        """The stored bytes; for a bit field, one byte with its value."""
        data = bytes(image[base + self.at:base + self.at + self.size])
        if "width" in self.spec:
            return bytes([(data[0] >> self.spec.get("shift", 0)) & ((1 << self.spec["width"]) - 1)])
        return data

    def read(self, image: bytes | bytearray, channels: dict[int, int | str], base: int = 0):
        """The value, or a SettingError when what is stored is not a known value. channels
        gives the channel behind each stored index, for the fields that name channels."""
        raw, spec = self.raw(image, base), self.spec
        unknown = SettingError(f"{self.name}: stored value {raw.hex()} is not one the definition knows")
        if self.kind == "text":
            if "length_at" in spec:
                raw = raw[:image[base + spec["length_at"]]]
            end = next((i for i, b in enumerate(raw) if b in (0x00, 0xFF)), len(raw))
            text = raw[:end].rstrip(bytes([spec["pad"], 0x20])).decode("latin-1")
            if any(c not in spec["charset"] for c in text):
                raise unknown
            return text
        if self.kind == "digits":
            if spec.get("packed"):
                raw = bytes(digit for byte in raw for digit in (byte >> 4, byte & 0x0F))
            if "length_at" in spec:
                if image[base + spec["length_at"]] > len(raw):
                    raise unknown
                used = raw[:image[base + spec["length_at"]]]
            else:
                used = raw.partition(bytes([spec["pad"]]))[0]
            if any(b >= len(spec["digits"]) or spec["digits"][b] == " " for b in used):
                raise unknown
            return "".join(spec["digits"][b] for b in used)
        stored = self._to_int(raw, unknown)
        if self.kind == "tone":
            tone = tone_from_code(stored, spec)
            if tone is None and stored not in spec["none"]:
                raise unknown
            return str(tone) if tone else ""
        if self.kind == "bool":
            if stored > 1:
                raise unknown
            return bool(stored) != spec.get("inverted", False)
        if self.kind == "choice":
            for name, value in spec["values"].items():
                if value == stored:
                    return name
            raise unknown
        if self.kind == "channel":
            if stored == spec.get("none"):
                return None
            if stored not in channels:
                raise unknown
            return channels[stored]
        for name, value in spec.get("special", {}).items():
            if value == stored:
                return name
        number = stored * spec.get("scale", 1) + spec.get("add", 0)
        if not any(low <= number <= high for low, high in self._ranges()):
            raise unknown
        return number

    def _to_int(self, raw: bytes, unknown: SettingError) -> int:
        stored = self.spec.get("stored", "uint")
        if stored == "uint":
            return int.from_bytes(raw, self.spec.get("endian", "little"))
        digits = raw.hex() if stored == "bcd" else "".join(f"{b:x}" for b in raw)
        if len(digits) != (2 * self.size if stored == "bcd" else self.size) or not digits.isdecimal():
            raise unknown
        return int(digits)

    # Writing ----------------------------------------------------------------

    def encode(self, value, channels: dict[int, int | str]) -> bytes:
        """The bytes for a value, or a SettingError saying what the radio takes."""
        spec = self.spec
        if self.kind in ("text", "digits"):
            return self._encode_characters(value)
        if self.kind == "tone":
            if not isinstance(value, str):
                raise SettingError(f"{self.name} is a tone such as '88.5' or 'D023N', or ''")
            return tone_to_code(parse_tone(value), spec).to_bytes(self.size, spec.get("endian", "little"))
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise SettingError(f"{self.name} is true or false")
            stored = int(value != spec.get("inverted", False))
        elif self.kind == "choice":
            if not isinstance(value, str) or value not in spec["values"]:
                raise SettingError(f"{self.name} is one of {', '.join(spec['values'])}")
            stored = spec["values"][value]
        elif self.kind == "channel":
            if value is None and "none" in spec:
                stored = spec["none"]
            else:
                stored = self._index_of(value, channels)
        else:
            stored = self._encode_number(value)
        if spec.get("stored") == "bcd":
            return bytes.fromhex(f"{stored:0{2 * self.size}d}")
        if spec.get("stored") == "digit_bytes":
            return bytes(int(d) for d in f"{stored:0{self.size}d}")
        return stored.to_bytes(self.size, spec.get("endian", "little"))

    def _index_of(self, value, channels: dict[int, int | str]) -> int:
        if isinstance(value, (int, str)) and not isinstance(value, bool):
            for index, number in channels.items():
                if number == value:
                    return index
        numbers = [n for n in channels.values() if isinstance(n, int)]
        names = [n for n in channels.values() if isinstance(n, str)]
        raise SettingError(f"{self.name} is a memory number, {numbers[0]} to {numbers[-1]}"
                           + (f", or a special channel, {names[0]} to {names[-1]}" if names else "")
                           + (", or null" if "none" in self.spec else ""))

    def _encode_number(self, value) -> int:
        spec = self.spec
        if isinstance(value, str) and value in spec.get("special", {}):
            return spec["special"][value]
        limits = " or ".join(f"{low} to {high}" for low, high in self._ranges())
        scale = spec.get("scale", 1)
        takes = (f"{self.name} takes {limits}{' ' + spec['unit'] if 'unit' in spec else ''}"
                 + (f" in steps of {scale}" if scale != 1 else "")
                 + "".join(f" or {name!r}" for name in spec.get("special", {})))
        if isinstance(value, bool) or not isinstance(value, int):
            raise SettingError(takes)
        stored, rest = divmod(value - spec.get("add", 0), scale)
        if rest or not any(low <= value <= high for low, high in self._ranges()):
            raise SettingError(takes)
        return stored

    def _encode_characters(self, value) -> bytes:
        spec = self.spec
        if not isinstance(value, str):
            raise SettingError(f"{self.name} is a text")
        if len(value) > self.length:
            raise SettingError(f"{self.name} is longer than {self.length} characters")
        known = spec["charset"] if self.kind == "text" else spec["digits"].replace(" ", "")
        bad = sorted({c for c in value if c not in known})
        if bad:
            raise SettingError(f"{self.name} cannot hold {''.join(bad)!r}")
        if spec.get("full") and value and len(value) != self.length:
            raise SettingError(f"{self.name} needs {self.length} characters, or none")
        if "pattern" in spec and value and not re.search(spec["pattern"], value):
            raise SettingError(f"{self.name} cannot be {value!r}: {spec.get('note', spec['pattern'])}")
        data = (value.encode("latin-1") if self.kind == "text"
                else bytes(spec["digits"].index(c) for c in value))
        data = data.ljust(self.length, bytes([spec["pad"]]))
        if spec.get("packed"):
            return bytes(high << 4 | low for high, low in zip(data[::2], data[1::2]))
        return data

    def write(self, image: bytearray, value, channels: dict[int, int | str], base: int = 0) -> None:
        """Store a value, with its copies and the bytes that go with it."""
        data = self.encode(value, channels)
        for at in (self.at, *self.spec.get("copies", ())):
            if "width" in self.spec:
                _put_bits(image, base + at, self.spec, data[0])
            else:
                image[base + at:base + at + self.size] = data
        if "length_at" in self.spec:
            image[base + self.spec["length_at"]] = len(value)
        for op in self.spec.get("also", ()):
            if "hex" in op:
                extra = bytes.fromhex(op["hex"])
                image[base + op["at"]:base + op["at"] + len(extra)] = extra
            else:
                _put_bits(image, base + op["at"], op, op["value"])
        follow = self.spec.get("from_freq")
        if follow:
            band = next((v for low, high, v in follow["ranges"] if low <= value <= high), follow["default"])
            _put_bits(image, base + follow["at"], follow, band)


def _matches(image: bytes | bytearray, when: dict) -> bool:
    text = bytes(image[when["at"]:when["at"] + when["size"]]).decode("latin-1")
    return re.search(when["match"], text) is not None


def _put_bits(image: bytearray, addr: int, spec: dict, value: int) -> None:
    mask = ((1 << spec["width"]) - 1) << spec.get("shift", 0)
    image[addr] = (image[addr] & ~mask) | (value << spec.get("shift", 0))


# Loading --------------------------------------------------------------------

def parse_fields(raw: dict, limits: dict[str, int], table: str, where: str) -> dict[str, SettingField]:
    """Fields from their JSON form; an entry with ``count`` or ``items`` becomes one field per
    item, its ``{n}`` replaced by the item's number or name. limits gives the size of the image ("") or of an
    entry of each channel table that a field may lie in, and table the one a field without
    ``table`` lies in."""
    fields: dict[str, SettingField] = {}
    for template, spec in raw.items():
        first = spec.get("first", 1)
        items = spec.get("items") or [str(first + i) for i in range(spec.get("count", 1))]
        for number, item in enumerate(items):
            field = _parse_field(template, {"table": table, **spec}, number, item, limits, where)
            if field.name in fields:
                raise SettingError(f"{where}: {field.name} is declared twice (use {{n}} with count or items)")
            fields[field.name] = field
    for field in fields.values():
        other = field.spec.get("differs_from")
        if other is not None and other not in fields:
            raise SettingError(f"{where}: {field.name} differs_from names no field")
    return fields


def _parse_field(template: str, raw: dict, number: int, item: str, limits: dict[str, int],
                 where: str) -> SettingField:
    kind = raw.get("kind")
    if kind not in KINDS:
        raise SettingError(f"{where}: {template}: kind must be one of {', '.join(KINDS)}")
    unknown = set(raw) - COMMON - KINDS[kind]
    missing = [key for key in ("label", "at") if key not in raw]
    needed = {"number": () if "ranges" in raw else ("min", "max"), "choice": ("values",),
              "text": ("size", "pad", "charset"), "digits": ("size", "pad", "digits"),
              "mode_variant": ("values",),
              "tone": ("size", "none", "ctcss_min", "reversed_add")}.get(kind, ())
    missing += [key for key in needed if key not in raw]
    if unknown or missing:
        raise SettingError(f"{where}: {template}: " + "; ".join(
            [f"unknown {', '.join(sorted(unknown))}"] * bool(unknown)
            + [f"missing {', '.join(missing)}"] * bool(missing)))
    move = number * raw.get("stride", 0)
    spec = {k: v for k, v in raw.items() if k not in ("count", "items", "stride", "first")}
    spec["label"] = raw["label"].replace("{n}", item)
    if "copies" in raw:
        spec["copies"] = [at + move for at in raw["copies"]]
    if "also" in raw:
        spec["also"] = [{"width": 1, **op, "at": op["at"] + move} for op in raw["also"]]
    if "from_freq" in raw:
        spec["from_freq"] = {"width": 1, **raw["from_freq"], "at": raw["from_freq"]["at"] + move}
    if raw.get("dcs", "standard") not in DCS_LISTS:
        raise SettingError(f"{where}: {template}: dcs must be one of {', '.join(DCS_LISTS)}")
    if isinstance(raw.get("values"), list):
        spec["values"] = {name: i for i, name in enumerate(raw["values"])}
    if kind == "bool":
        spec.setdefault("width", 8)
    size = raw.get("size", 1)
    field = SettingField(template.replace("{n}", item.lower()), kind, raw["at"] + move, size, spec, raw["table"])
    if "width" in spec and (size != 1 or spec.get("shift", 0) + spec["width"] > 8):
        raise SettingError(f"{where}: {template}: shift and width must lie in one byte")
    if field.table not in limits or min(field.covers()) < 0 or max(field.covers()) >= limits[field.table]:
        raise SettingError(f"{where}: {template} lies outside {field.table or 'the image'}")
    top = (1 << spec.get("width", 8 * size)) - 1
    stored = [*(spec.get("values", {}) if kind == "choice" else {}).values(), *spec.get("special", {}).values()]
    if any(not 0 <= v <= top for v in stored):
        raise SettingError(f"{where}: {template}: a value does not fit the field")
    if kind == "number":
        top = {"uint": top, "bcd": 100 ** size - 1, "digit_bytes": 10 ** size - 1}.get(spec.get("stored", "uint"), -1)
        for low, high in field._ranges():
            if low < spec.get("add", 0) or (high - spec.get("add", 0)) // spec.get("scale", 1) > top:
                raise SettingError(f"{where}: {template}: the range {low} to {high} does not fit the field")
    return field
