"""Country lookup from an AD1C country file (cty.dat), as used for CQ contests.

Each entity starts with a header line of eight colon-separated fields: name,
CQ zone, ITU zone, continent, latitude (north positive), longitude (west
positive), UTC offset and primary prefix, where a leading ``*`` marks an
entity that counts only for the CQ and WAE country lists. Alias lines follow,
comma separated and ending with ``;``. An alias starting with ``=`` is a whole
call sign; any alias may carry overrides: (CQ zone), [ITU zone],
<latitude/longitude>, {continent} and ~UTC offset~.

Only the zones, continent and country are kept; coordinates and UTC offsets
are ignored. The file is supplied by the station host
and is not shipped with rigwarden. Its entity list is the CQ country list
(DXCC plus WAE and IG9/IH9), which is what CQ contests count.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from .callsign import split

CONTINENTS = frozenset({"AF", "AN", "AS", "EU", "NA", "OC", "SA"})

_ALIAS = re.compile(
    r"^(=?)([A-Z0-9/]+)"
    r"(?:\((\d+)\)|\[(\d+)\]|<(-?[\d.]+)/(-?[\d.]+)>|\{([A-Z]{2})\}|~(-?[\d.]+)~)*$"
)
_OVERRIDE = re.compile(r"\((\d+)\)|\[(\d+)\]|\{([A-Z]{2})\}")


class CtyError(ValueError):
    """The country file cannot be read or is malformed."""


@dataclass(frozen=True)
class Location:
    country: str
    prefix: str
    cq_zone: int
    itu_zone: int
    continent: str


class CountryFile:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        try:
            text = self.path.read_text(encoding="latin-1")
        except OSError as exc:
            raise CtyError(f"cannot read country file {self.path}: {exc}") from exc
        self._exact: dict[str, Location] = {}
        self._prefixes: dict[str, Location] = {}
        self._parse(text)
        if not self._prefixes:
            raise CtyError(f"{self.path} holds no entities")

    def _parse(self, text: str) -> None:
        entity: Location | None = None
        pending = ""
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            if not line[0].isspace():
                fields = [f.strip() for f in line.split(":")]
                if len(fields) < 8:
                    raise CtyError(f"line {number}: entity header needs eight fields")
                try:
                    entity = Location(
                        country=fields[0], prefix=fields[7].lstrip("*"),
                        cq_zone=int(fields[1]), itu_zone=int(fields[2]), continent=fields[3],
                    )
                except ValueError as exc:
                    raise CtyError(f"line {number}: {exc}") from exc
                if entity.continent not in CONTINENTS:
                    raise CtyError(f"line {number}: unknown continent {entity.continent}")
                continue
            if entity is None:
                raise CtyError(f"line {number}: alias line before any entity")
            pending += line.strip()
            if not pending.endswith(";"):
                continue
            for alias in filter(None, pending[:-1].split(",")):
                self._add_alias(entity, alias.strip(), number)
            pending = ""

    def _add_alias(self, entity: Location, alias: str, number: int) -> None:
        match = _ALIAS.fullmatch(alias)
        if not match:
            raise CtyError(f"line {number}: cannot read alias {alias!r}")
        location = entity
        for cq, itu, cont in _OVERRIDE.findall(alias):
            if cq:
                location = replace(location, cq_zone=int(cq))
            if itu:
                location = replace(location, itu_zone=int(itu))
            if cont:
                location = replace(location, continent=cont)
        table = self._exact if match.group(1) else self._prefixes
        table[match.group(2)] = location

    def lookup(self, call: str) -> Location | None:
        """Location of a call sign, or None for a maritime or aeronautical mobile
        or a call that matches no prefix."""
        call = call.upper()
        if call in self._exact:
            return self._exact[call]
        home, designator, floating = split(call)
        if floating:
            return None
        if designator is None:
            if home in self._exact:
                return self._exact[home]
            key = home
        elif designator.isdigit() and len(designator) == 1:
            digits = [i for i, c in enumerate(home) if c.isdigit()]
            key = home[:digits[0]] + designator + home[digits[0] + 1:] if digits else home
        else:
            key = designator
        for size in range(len(key), 0, -1):
            location = self._prefixes.get(key[:size])
            if location is not None:
                return location
        return None
