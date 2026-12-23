"""Call sign parts: portable designators and the CQ WPX prefix."""

from __future__ import annotations

import re

# Suffixes that say how a station operates, not where it is. /MM and /AM are
# kept apart because a maritime or aeronautical mobile station is in no country.
OPERATING_SUFFIXES = frozenset({"P", "M", "A", "E", "J", "QRP"})
NO_COUNTRY_SUFFIXES = frozenset({"MM", "AM"})

_PART = re.compile(r"^[A-Z0-9]+$")


def split(call: str) -> tuple[str, str | None, bool]:
    """Return the home call, the location designator (or None) and whether
    the station is maritime or aeronautical mobile.

    K1ABC/4 gives ("K1ABC", "4", False); PA/N8BJQ/P gives ("N8BJQ", "PA", False).
    """
    parts = call.upper().split("/")
    if not all(_PART.fullmatch(p) for p in parts):
        raise ValueError(f"call sign {call!r} is not valid")
    floating = any(p in NO_COUNTRY_SUFFIXES for p in parts)
    parts = [p for p in parts if p not in OPERATING_SUFFIXES | NO_COUNTRY_SUFFIXES]
    if not parts:
        raise ValueError(f"call sign {call!r} has no call in it")
    if len(parts) == 1:
        return parts[0], None, floating
    # The designator is the shorter part; a home call is at least three characters.
    home = max(parts, key=len)
    others = [p for p in parts if p is not home]
    return home, min(others, key=len), floating


def _leading_prefix(call: str) -> str:
    last_digit = max((i for i, c in enumerate(call) if c.isdigit()), default=-1)
    if last_digit < 0:
        return call[:2] + "0"
    return call[:last_digit + 1]


def wpx_prefix(call: str) -> str | None:
    """The CQ WPX prefix of a call sign, or None for a maritime or aeronautical mobile.

    Follows the CQ WPX rules: the letter and numeral group that starts the call;
    a portable designator replaces it, gaining a zero after its second letter
    when it has no numeral; a call without numerals gains a zero after its
    first two letters; a single-digit designator replaces the call area digit.
    """
    home, designator, floating = split(call)
    if floating:
        return None
    if designator is None:
        return _leading_prefix(home)
    if designator.isdigit() and len(designator) == 1:
        prefix = _leading_prefix(home)
        return prefix[:-1] + designator if prefix[-1].isdigit() else prefix + designator
    if not any(c.isdigit() for c in designator):
        return designator[:2] + "0"
    return _leading_prefix(designator)
