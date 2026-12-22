"""Space weather from NOAA SWPC JSON products.

SWPC changed several products around 31 March 2026 from a header-row table
to objects with explicit keys and unquoted numbers. The parser accepts both
layouts and reports the age of the newest value so stale data is visible.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone

KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
FLUX_URL = "https://services.swpc.noaa.gov/products/10cm-flux-30-day.json"


class FeedError(ValueError):
    """A feed that could not be fetched or parsed."""


def _rows(payload) -> list[dict]:
    if not isinstance(payload, list) or not payload:
        raise FeedError("feed is not a non-empty list")
    if all(isinstance(item, dict) for item in payload):
        return [{str(k).lower(): v for k, v in item.items()} for item in payload]
    if all(isinstance(item, list) for item in payload):
        header = [str(h).lower() for h in payload[0]]
        return [dict(zip(header, row)) for row in payload[1:]]
    raise FeedError("feed mixes rows and objects")


def _time(value) -> datetime:
    text = str(value).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise FeedError(f"unreadable time_tag {value!r}")


def latest(payload, field_names: tuple[str, ...]) -> dict:
    """Return the newest row's value for the first field name present."""
    rows = _rows(payload)
    best = None
    for row in rows:
        if "time_tag" not in row:
            continue
        key = next((name for name in field_names if name in row), None)
        if key is None or row[key] in (None, ""):
            continue
        try:
            value = float(row[key])
        except (TypeError, ValueError):
            continue
        when = _time(row["time_tag"])
        if best is None or when > best[0]:
            best = (when, value)
    if best is None:
        raise FeedError(f"no usable {field_names[0]} value in feed")
    return {"value": best[1], "time": best[0].isoformat()}


def _fetch(url: str, timeout_s: float):
    request = urllib.request.Request(url, headers={"User-Agent": "rigwarden"})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise FeedError(f"{url}: {exc}") from exc


def space_weather(timeout_s: float = 10.0, now: float | None = None, fetch=_fetch) -> dict:
    now = time.time() if now is None else now
    result: dict = {"source": "NOAA SWPC", "fetched_at": now}
    for name, url, fields in (("kp", KP_URL, ("kp",)),
                              ("f107", FLUX_URL, ("flux", "f10.7", "f107"))):
        try:
            item = latest(fetch(url, timeout_s), fields)
            item["age_s"] = round(now - datetime.fromisoformat(item["time"]).timestamp())
            result[name] = item
        except FeedError as exc:
            result[name] = {"error": str(exc)}
    return result
