"""Lists a radio keeps beside its channels: zones, scan lists, groups, contacts, messages.

A definition declares each one under ``lists``: its ``tables`` (as for channels, one entry
per number), how a used entry is recognised (``used``: a stored ``count`` of entries kept
without gaps, a ``bitmap``, ``flags`` of a byte each, ``unless`` for the bytes a free one
holds, or ``always``), what an unused entry holds (``blank``) and its ``fields``. ``order``
and ``counts`` name what the radio keeps about the list as a whole, ``transmits`` the field
with a frequency the radio may key on. Fields are declared as settings are, with ``at``
counted in the table entry; ``within`` names the members field that a place counts in. Two
more kinds exist here:

- ``flag``: true or false, one bit per entry in a bitmap at the image offset ``at``;
- ``members``: numbers of channels or of entries of another list (``of``), or plain numbers
  within ``numbers`` (such as DMR IDs), each stored as
  number - first + ``add`` in ``size`` bytes, ``stride`` apart, at most ``max``. Either
  they stand one after the other, up to the value ``end`` or as many as the byte at
  ``count_at`` says, or each has a slot of its own (``free`` is an empty one): then their
  order means nothing, a member keeps its slot, and a slot with a bit of ``keep_mask``
  names something else and stays. ``shown`` lists pointers to a used slot, one per entry.

A number field, of a list, a channel or a setting, may carry ``refers_to`` with the same
names as ``of``. ``RADIOS.md`` describes the format.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from .settings import SettingError, SettingField, parse_fields

CHANNELS = "channels"
MEMBER_KEYS = {"kind", "label", "of", "numbers", "table", "at", "size", "stride", "endian", "max", "add", "end",
               "count_at", "free", "keep_mask", "shown", "note", "read_only", "needed"}
USED = ({"count"}, {"bitmap"}, {"flags"}, {"unless"}, {"always"})
ORDERS = {"sorted": {"at", "size", "by", "free"}, "kept": {"at", "size", "free"},
          "keys": {"at", "size", "by", "flag"}, "chain": {"at", "stride", "next", "number"}}


@dataclass(frozen=True)
class MembersField:
    """The members of a list entry."""
    name: str
    spec: dict
    table: str
    first: int              # number of the first channel or entry it can name

    @property
    def label(self) -> str:
        return self.spec["label"]

    @property
    def read_only(self) -> str:
        return self.spec.get("read_only", "")

    def _at(self, item: int) -> int:
        return self.spec["at"] + item * self.spec.get("stride", self.spec["size"])

    def _stored(self, image: bytes | bytearray, base: int) -> list[int]:
        size = self.spec["size"]
        return [int.from_bytes(image[base + at:base + at + size], self.spec.get("endian", "little"))
                for at in map(self._at, range(self.spec["max"]))]

    def _kept(self, stored: int) -> bool:
        """Whether a slot names something that is not a member."""
        return stored != self.spec["free"] and bool(stored & self.spec.get("keep_mask", 0))

    def allowed(self) -> dict:
        what = {"numbers_of": self.spec["of"]} if "of" in self.spec else {"numbers": self.spec["numbers"]}
        return {**what, "at_most": self.spec["max"]}

    def covers(self) -> set[int]:
        bytes_ = {at + i for at in map(self._at, range(self.spec["max"])) for i in range(self.spec["size"])}
        return bytes_ | ({self.spec["count_at"]} if "count_at" in self.spec else set())

    def raw(self, image: bytes | bytearray, base: int = 0) -> bytes:
        return bytes(image[base + at] for at in sorted(self.covers()))

    def read(self, image: bytes | bytearray, channels: dict[int, int | str], base: int = 0) -> list[int]:
        spec, stored = self.spec, self._stored(image, base)
        if "free" in spec:
            stored = sorted({n for n in stored if n != spec["free"] and not self._kept(n)})
        elif "count_at" in spec:
            count = image[base + spec["count_at"]]
            if count > spec["max"]:
                raise SettingError(f"{self.name}: {count} members are stored, at most {spec['max']} are possible")
            stored = stored[:count]
        else:
            count = stored.index(spec["end"]) if spec["end"] in stored else len(stored)
            if any(n != spec["end"] for n in stored[count:]):
                raise SettingError(f"{self.name}: more is stored after the end of the members")
            stored = stored[:count]
        if any(n < spec.get("add", 0) for n in stored):
            raise SettingError(f"{self.name}: a stored member is not a number the definition knows")
        return [n - spec.get("add", 0) + self.first for n in stored]

    def write(self, image: bytearray, value, channels: dict[int, int | str], base: int = 0) -> None:
        spec = self.spec
        if not isinstance(value, list) or any(isinstance(n, bool) or not isinstance(n, int) for n in value):
            raise SettingError(f"{self.name} is a list of numbers")
        if len(value) > spec["max"]:
            raise SettingError(f"{self.name} takes at most {spec['max']} members")
        low, high = spec.get("numbers", (self.first, None))
        if len(set(value)) != len(value) or any(n < low or high is not None and n > high for n in value):
            raise SettingError(f"{self.name} takes each number once, "
                               + (f"from {low} up" if high is None else f"{low} to {high}"))
        size, order = spec["size"], spec.get("endian", "little")
        stored = [n - self.first + spec.get("add", 0) for n in value]
        if any(n >= 1 << 8 * size or n in (spec.get("end"), spec.get("free")) or n & spec.get("keep_mask", 0)
               for n in stored):
            raise SettingError(f"{self.name} has a number that does not fit")
        slots = (self._in_slots(self._stored(image, base), stored) if "free" in spec
                 else stored + [spec.get("end", 0)] * (spec["max"] - len(stored)))
        for item, number in enumerate(slots):
            at = base + self._at(item)
            image[at:at + size] = number.to_bytes(size, order)
        if "count_at" in spec:
            image[base + spec["count_at"]] = len(value)

    def _in_slots(self, slots: list[int], wanted: list[int]) -> list[int]:
        """The slots with members that leave freed and new ones in the first free slots."""
        free = self.spec["free"]
        slots = [n if self._kept(n) or n in wanted and n not in slots[:i] else free for i, n in enumerate(slots)]
        for number in wanted:
            if number not in slots:
                if free not in slots:
                    raise SettingError(f"{self.name} has no free slot for another member")
                slots[slots.index(free)] = number
        return slots

    def first_shown(self, image: bytes | bytearray, base: int, held: int | None = None) -> int:
        """What a pointer to a slot (its byte offset in the list) becomes: held while that slot
        is used, else the first used one, or the free value when there is none."""
        size, free, slots = self.spec["size"], self.spec["free"], self._stored(image, base)
        if held is not None and held // size < len(slots) and slots[held // size] != free:
            return held
        return next((i * size for i, slot in enumerate(slots) if slot != free), free)


@dataclass(frozen=True)
class FlagField:
    """One bit per entry, in a bitmap of its own; base is the entry's place in the list."""
    name: str
    spec: dict

    @property
    def label(self) -> str:
        return self.spec["label"]

    @property
    def read_only(self) -> str:
        return ""

    def allowed(self) -> dict:
        return {"values": [True, False]}

    def read(self, image: bytes | bytearray, channels: dict[int, int | str], base: int = 0) -> bool:
        return bool(image[self.spec["at"] + base // 8] >> base % 8 & 1)

    def write(self, image: bytearray, value, channels: dict[int, int | str], base: int = 0) -> None:
        if not isinstance(value, bool):
            raise SettingError(f"{self.name} is true or false")
        at, bit = self.spec["at"] + base // 8, 1 << base % 8
        image[at] = image[at] | bit if value else image[at] & ~bit


@dataclass(frozen=True)
class RecordList:
    name: str
    label: str
    first: int
    max: int
    used: dict
    blank: dict = field(repr=False)
    tables: dict = field(repr=False)
    fields: dict[str, SettingField | MembersField | FlagField] = field(repr=False)
    order: tuple[dict, ...] = ()
    counts: tuple[dict, ...] = ()
    current: tuple[dict, ...] = ()
    transmits: dict = field(default_factory=dict)
    note: str = ""

    @property
    def numbers(self) -> range:
        return range(self.first, self.first + self.max)

    def base(self, item: SettingField | MembersField | FlagField, number: int) -> int:
        index = number - self.first
        return index if isinstance(item, FlagField) else self.tables[item.table].start(index)

    # Used entries -----------------------------------------------------------

    def _count(self, image: bytes | bytearray) -> int:
        spec = self.used["count"]
        return int.from_bytes(image[spec["at"]:spec["at"] + spec["size"]], spec.get("endian", "little"))

    def is_used(self, image: bytes | bytearray, number: int) -> bool:
        if number not in self.numbers:
            return False
        index = number - self.first
        if "always" in self.used:
            return True
        if "count" in self.used:
            return index < self._count(image)
        if "flags" in self.used:
            return image[self.used["flags"]["at"] + index] == self.used["flags"]["used"]
        if "unless" in self.used:
            free = bytes.fromhex(self.used["unless"]["hex"])
            start = self.tables[self.used["unless"]["table"]].start(index)
            return image[start:start + len(free)] != free
        spec = self.used["bitmap"]
        return bool(image[spec["at"] + index // 8] >> index % 8 & 1) != spec.get("inverted", False)

    def _set_used(self, image: bytearray, number: int, used: bool) -> None:
        """Mark an entry as used or not; entries behind a count stay without gaps."""
        index = number - self.first
        if "always" in self.used:
            raise SettingError(f"{self.label} {number} is always there and cannot be removed")
        if "count" in self.used:
            count = self._count(image)
            if index != (count if used else count - 1):
                raise SettingError(f"{self.label} {number}: the radio keeps them without gaps; only "
                                   + (f"{self.first + count} can be added next" if used
                                      else f"the last one, {self.first + count - 1}, can be removed"))
            spec = self.used["count"]
            image[spec["at"]:spec["at"] + spec["size"]] = (index + used).to_bytes(
                spec["size"], spec.get("endian", "little"))
            return
        if "flags" in self.used:
            image[self.used["flags"]["at"] + index] = self.used["flags"]["used" if used else "free"]
            return
        if "unless" in self.used:
            return   # the entry itself tells, see _blank
        spec = self.used["bitmap"]
        at, bit = spec["at"] + index // 8, 1 << index % 8
        image[at] = image[at] | bit if used != spec.get("inverted", False) else image[at] & ~bit

    def _blank(self, image: bytearray, number: int) -> None:
        """Fill an entry; a count of the entries that lies in the first one keeps its value."""
        kept = self.used.get("count", {"at": 0, "size": 0})
        count = bytes(image[kept["at"]:kept["at"] + kept["size"]])
        for name, table in self.tables.items():
            start, fill = table.start(number - self.first), self.blank.get(name, {})
            data = bytes([fill.get("fill", 0)]) * table.stride
            for at, value in fill.get("set", {}).items():
                part = bytes.fromhex(value)
                data = data[:int(at)] + part + data[int(at) + len(part):]
            image[start:start + table.stride] = data
        image[kept["at"]:kept["at"] + kept["size"]] = count
        for item in self.fields.values():
            if isinstance(item, FlagField):
                item.write(image, False, {}, self.base(item, number))

    # Entries ----------------------------------------------------------------

    def entry(self, image: bytes | bytearray, number: int, channels: dict[int, int | str]) -> dict | None:
        """The entry by field name, or None when it is unused. A field whose stored value
        the definition does not know is given as its bytes under ``stored``."""
        if not self.is_used(image, number):
            return None
        found, stored = {}, {}
        for name, item in self.fields.items():
            try:
                found[name] = item.read(image, channels, self.base(item, number))
            except SettingError:
                stored[name] = item.raw(image, self.base(item, number)).hex()
        return {**found, **({"stored": stored} if stored else {})}

    def entries(self, image: bytes | bytearray, channels: dict[int, int | str]) -> dict[int, dict]:
        found = {number: self.entry(image, number, channels) for number in self.numbers}
        return {number: entry for number, entry in found.items() if entry is not None}

    def write(self, image: bytearray, number: int, values: dict | None, channels: dict[int, int | str]) -> None:
        """Change, add or (values None) remove an entry. Fields left out keep their value,
        and fields that already hold the value are not rewritten."""
        where = f"{self.label} {number}"
        if number not in self.numbers:
            raise SettingError(f"{where} is outside {self.numbers[0]}-{self.numbers[-1]}")
        old = self.entry(image, number, channels)
        if values is None:
            if old is None:
                raise SettingError(f"{where} is not in use")
            self._set_used(image, number, False)
            self._blank(image, number)
            return
        if not isinstance(values, dict):
            raise SettingError(f"{where} needs an object of field names and values, or null to remove it")
        unknown = set(values) - set(self.fields)
        if unknown:
            raise SettingError(f"{where} has no field {', '.join(sorted(unknown))}; "
                               f"its fields are {', '.join(self.fields)}")
        if old is None:
            missing = [name for name, item in self.fields.items() if item.spec.get("needed") and name not in values]
            if missing:
                raise SettingError(f"{where} is new and needs {', '.join(missing)}")
            self._set_used(image, number, True)
            self._blank(image, number)
        for name, value in values.items():
            item = self.fields[name]
            if old is not None and name in old and (old[name] == value or "free" in item.spec and
                                                    isinstance(value, list) and sorted(map(repr, value))
                                                    == sorted(map(repr, old[name]))):
                continue
            if item.read_only:
                raise SettingError(f"{where}: {name} is read only: {item.read_only}")
            try:
                item.write(image, value, channels, self.base(item, number))
            except SettingError as exc:
                raise SettingError(f"{where}: {exc}") from exc
            for pointer in item.spec.get("shown", ()):
                at, size = pointer["at"] + (number - self.first) * pointer["stride"], item.spec["size"]
                order = item.spec.get("endian", "little")
                held = int.from_bytes(image[at:at + size], order)
                if held != item.spec["free"] or not pointer.get("if_set"):
                    image[at:at + size] = item.first_shown(image, self.base(item, number), held).to_bytes(size, order)
        now = self.entry(image, number, channels)
        for name, item in self.fields.items():
            members = now.get(item.spec.get("within"))
            if {name, item.spec.get("within")} & set(values) and members is not None and (
                    isinstance(now.get(name), int) and now[name] > max(1, len(members))):
                raise SettingError(f"{where}: {name} is {now[name]}, but {item.spec['within']} holds {len(members)}")

    def finish(self, image: bytearray, channels: dict[int, int | str]) -> None:
        """Bring what the radio keeps about the list as a whole in line with its entries."""
        entries = self.entries(image, channels) if self.order or self.counts else {}
        keys = {spec["by"] for spec in self.order if "by" in spec} | {
            spec[part]["field"] for spec in self.order for part in ("tag", "flag") if part in spec} | {
            spec["field"] for spec in self.counts if "field" in spec}
        for number, entry in entries.items():
            if not keys <= set(entry):
                raise SettingError(f"{self.label} {number} holds a value the definition does not know, so the "
                                   "radio's order of them cannot be kept; change that entry on the radio first")
        for spec in self.order:
            form = spec.get("form", "sorted")
            if form != "sorted":
                {"kept": self._keep_order, "keys": self._write_keys, "chain": self._write_chain}[form](
                    image, spec, entries)
                continue
            stored = [number - self.first + spec.get("add", 0)
                      for number, _ in sorted(entries.items(), key=lambda pair: pair[1][spec["by"]])]
            if "tag" in spec:
                name, shift = spec["tag"]["field"], spec["tag"]["shift"]
                values = self.fields[name].spec["values"]
                stored = [n | values[entries[n + self.first - spec.get("add", 0)][name]] << shift for n in stored]
            stored += [spec["free"]] * (self.max - len(stored))
            data = b"".join(n.to_bytes(spec["size"], spec.get("endian", "little")) for n in stored)
            image[spec["at"]:spec["at"] + len(data)] = data
        for spec in self.counts:
            count = sum("field" not in spec or entry[spec["field"]] == spec["value"] for entry in entries.values())
            image[spec["at"]:spec["at"] + spec["size"]] = count.to_bytes(spec["size"], spec.get("endian", "little"))
        self._fix_current(image)

    def _keep_order(self, image: bytearray, spec: dict, entries: dict[int, dict]) -> None:
        """Numbers in the order the radio had them, new ones at the end."""
        at, size, endian = spec["at"], spec["size"], spec.get("endian", "little")
        held = [int.from_bytes(image[i:i + size], endian) for i in range(at, at + self.max * size, size)]
        used = {number - self.first for number in entries}
        stored = [n for n in dict.fromkeys(held) if n in used]
        stored += sorted(used.difference(stored))
        stored += [spec["free"]] * (self.max - len(stored))
        image[at:at + self.max * size] = b"".join(n.to_bytes(size, endian) for n in stored)

    def _write_keys(self, image: bytearray, spec: dict, entries: dict[int, dict]) -> None:
        """A key and the number of each entry, sorted by the key: the BCD digits of a field,
        one bit up, above a bit that is set when a choice holds one value."""
        at, size, endian = spec["at"], spec["size"], spec.get("endian", "little")
        flag = spec["flag"]
        records = sorted((int(f"{entry[spec['by']]}", 16) << 1 | (entry[flag["field"]] == flag["value"]),
                          number - self.first) for number, entry in entries.items())
        data = b"".join(part.to_bytes(size, endian) for record in records for part in record)
        image[at:at + 2 * self.max * size] = data.ljust(2 * self.max * size, b"\xff")

    def _write_chain(self, image: bytearray, spec: dict, entries: dict[int, dict]) -> None:
        """Records that each name an entry and the next record. How a radio links them around a
        gap is not known, so there may be none."""
        if list(entries) != list(self.numbers[:len(entries)]):
            raise SettingError(f"{self.label}: the radio chains them, so they are kept without gaps from "
                               f"{self.first} up")
        for index in range(len(entries)):
            start = spec["at"] + index * spec["stride"]
            record = bytearray(spec["stride"])
            record[spec["next"]] = index + 1 if index + 1 < len(entries) else 0xFF
            record[spec["number"]] = index
            image[start:start + spec["stride"]] = record

    def _fix_current(self, image: bytearray) -> None:
        """Keep each stored position (an entry and a pointer to one of its members) on a member
        that exists; else it goes to the first entry that has one, or to none."""
        for state in self.current:
            item = self.fields[state["field"]]
            size, order, free = item.spec["size"], item.spec.get("endian", "little"), item.spec["free"]
            entry, member = (int.from_bytes(image[state[k]:state[k] + size], order) for k in ("entry", "member"))
            shown = free
            if entry < self.max:
                shown = item.first_shown(image, self.base(item, self.first + entry), member)
            if shown == free:
                places = ((n, item.first_shown(image, self.base(item, self.first + n))) for n in range(self.max))
                entry, shown = next(((n, at) for n, at in places if at != free), (free, free))
            image[state["entry"]:state["entry"] + size] = entry.to_bytes(size, order)
            image[state["member"]:state["member"] + size] = shown.to_bytes(size, order)

    def references(self, image: bytes | bytearray, channels: dict[int, int | str]) -> set[tuple[str, str, int]]:
        """(where, channels or a list's name, number) of everything the used entries name."""
        found = set()
        for number, entry in self.entries(image, channels).items():
            for name, item in self.fields.items():
                target = item.spec.get("of") or item.spec.get("refers_to")
                value = entry.get(name)
                if target is None or value is None or isinstance(value, str):
                    continue
                for named in value if isinstance(value, list) else [value]:
                    found.add((f"{self.label} {number}", target, named))
        return found

    def covers(self) -> Iterator[tuple[int, int]]:
        """Ranges of the image (start, stop) that the list describes."""
        for item in self.fields.values():
            if isinstance(item, FlagField):
                yield item.spec["at"], item.spec["at"] + (self.max + 7) // 8
                continue
            pieces = ranges(item.covers())
            for number in self.numbers:
                base = self.base(item, number)
                yield from ((base + start, base + stop) for start, stop in pieces)
            for pointer in item.spec.get("shown", ()):
                for index in range(self.max):
                    at = pointer["at"] + index * pointer["stride"]
                    yield at, at + item.spec["size"]
        for state in self.current:
            for at in (state["entry"], state["member"]):
                yield at, at + self.fields[state["field"]].spec["size"]
        for spec in self.order:
            step = spec["stride"] if "stride" in spec else spec["size"] * (2 if "flag" in spec else 1)
            yield spec["at"], spec["at"] + self.max * step
        for spec in self.counts:
            yield spec["at"], spec["at"] + spec["size"]
        if "count" in self.used:
            yield self.used["count"]["at"], self.used["count"]["at"] + self.used["count"]["size"]
        if "bitmap" in self.used:
            yield self.used["bitmap"]["at"], self.used["bitmap"]["at"] + (self.max + 7) // 8
        if "flags" in self.used:
            yield self.used["flags"]["at"], self.used["flags"]["at"] + self.max


def ranges(offsets: set[int]) -> list[tuple[int, int]]:
    """The offsets as ranges (start, stop)."""
    found: list[tuple[int, int]] = []
    for at in sorted(offsets):
        if found and found[-1][1] == at:
            found[-1] = (found[-1][0], at + 1)
        else:
            found.append((at, at + 1))
    return found


def parse_lists(raw: dict, make_tables, first_channel: int, image_size: int, where: str) -> dict[str, RecordList]:
    """Lists from their JSON form; make_tables turns the JSON tables into Table objects."""
    lists = {}
    firsts = {CHANNELS: first_channel, **{name: int(spec.get("first", 1)) for name, spec in raw.items()}}
    for name, spec in raw.items():
        here = f"{where} lists.{name}"
        missing = [key for key in ("label", "max", "tables", "used", "fields") if key not in spec]
        if missing:
            raise SettingError(f"{here}: missing {', '.join(missing)}")
        if name == CHANNELS or set(spec["used"]) not in USED:
            raise SettingError(f"{here}: a list needs its own name, and used is a count, a bitmap, flags, unless "
                               "or always")
        tables = make_tables(spec["tables"])
        sizes = {key: table.stride for key, table in tables.items()}
        table = next(iter(tables))
        fields = {}
        for key, item in spec["fields"].items():
            if key in ("number", "stored"):
                raise SettingError(f"{here}: {key} cannot name a field, memory_lists uses it for the entry itself")
            if item.get("kind") == "flag":
                if set(item) - {"kind", "label", "at", "note"} or not {"label", "at"} <= set(item) or not (
                        0 <= item["at"] <= image_size - (int(spec["max"]) + 7) // 8):
                    raise SettingError(f"{here}: {key}: a flag has a label and at, the bitmap's place in the image")
                fields[key] = FlagField(key, item)
                continue
            if item.get("kind") != "members":
                fields.update(parse_fields({key: item}, sizes, table, here))
                continue
            if set(item) - MEMBER_KEYS or not {"label", "at", "size", "max"} <= set(item) or (
                    "of" in item) == ("numbers" in item):
                raise SettingError(f"{here}: {key}: members needs label, of or numbers, at, size and max, and takes "
                                   f"{', '.join(sorted(MEMBER_KEYS))}")
            if sum(key in item for key in ("end", "count_at", "free")) != 1 or "free" not in item and (
                    {"keep_mask", "shown"} & set(item)):
                raise SettingError(f"{here}: {key}: members needs one of end, count_at and free; keep_mask and "
                                   "shown go with free")
            if "of" in item and item["of"] not in firsts:
                raise SettingError(f"{here}: {key}: of names no list")
            fields[key] = MembersField(key, item, item.get("table", table), firsts[item["of"]] if "of" in item else 0)
            if max(fields[key].covers()) >= sizes[fields[key].table]:
                raise SettingError(f"{here}: {key} runs past the table entry")
        lists[name] = RecordList(name, spec["label"], firsts[name], int(spec["max"]), spec["used"],
                                 spec.get("blank", {}), tables, fields, tuple(spec.get("order", ())),
                                 tuple(spec.get("counts", ())), tuple(spec.get("current", ())),
                                 spec.get("transmits", {}), spec.get("note", ""))
        named = [(key, one[key]) for one in (*lists[name].order, *lists[name].counts) for key in ("by", "field")
                 if key in one] + [(part, one[part]["field"]) for one in lists[name].order for part in ("tag", "flag")
                                   if part in one]
        if any(fields[key].kind != "choice" if part != "by" else not fields[key].spec.get("needed")
               for part, key in named if key in fields) or any(key not in fields for _, key in named):
            raise SettingError(f"{here}: order goes by a needed field, and tag, flag and counts name a choice")
        if any(one.get("form", "sorted") not in ORDERS or not ORDERS[one.get("form", "sorted")] <= set(one)
               for one in lists[name].order):
            raise SettingError(f"{here}: order needs " + "; ".join(
                f"for {form} {', '.join(sorted(keys))}" for form, keys in ORDERS.items()))
        if any(not isinstance(fields.get(item.spec["within"]), MembersField)
               for item in fields.values() if "within" in item.spec):
            raise SettingError(f"{here}: within names no members field")
        if lists[name].transmits and (lists[name].transmits.get("freq") not in fields
                                      or "mode" not in lists[name].transmits):
            raise SettingError(f"{here}: transmits needs freq, a field, and a mode")
        unless = spec["used"].get("unless")
        if unless and (unless["table"] not in tables or set(bytes.fromhex(unless["hex"])) != {
                spec.get("blank", {}).get(unless["table"], {}).get("fill", 0)}):
            raise SettingError(f"{here}: unless needs a table whose blank fill is those bytes")
        if any("free" not in fields[state["field"]].spec for state in lists[name].current):
            raise SettingError(f"{here}: current needs a field whose members have slots (free)")
        if any(table.start(lists[name].max - 1) + table.stride > image_size for table in tables.values()):
            raise SettingError(f"{here} runs past the end of the image")
    return lists
