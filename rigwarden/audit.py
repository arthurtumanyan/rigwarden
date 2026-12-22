"""Append-only audit log in which each entry carries the hash of the previous one."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

GENESIS = "0" * 64


def _digest(entry: dict) -> str:
    body = json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._seq, self._prev = 0, GENESIS
        if self.path.exists():
            ok, detail = verify(self.path)
            if not ok:
                raise ValueError(f"audit log failed verification: {detail}")
            lines = self.path.read_text(encoding="utf-8").splitlines()
            if lines:
                last = json.loads(lines[-1])
                self._seq, self._prev = last["seq"], last["hash"]

    def record(self, event: str, data: dict) -> dict:
        with self._lock:
            entry = {"seq": self._seq + 1, "ts": time.time(), "event": event,
                     "data": data, "prev": self._prev}
            entry["hash"] = _digest(entry)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
            self._seq, self._prev = entry["seq"], entry["hash"]
            return entry

    def tail(self, count: int) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines[-max(1, min(count, 500)):]]


def verify(path: Path | str) -> tuple[bool, str]:
    prev, seq = GENESIS, 0
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return False, f"line {number} is not JSON"
        stored = entry.pop("hash", None)
        if entry.get("prev") != prev or entry.get("seq") != seq + 1:
            return False, f"line {number} breaks the chain"
        if stored != _digest(entry):
            return False, f"line {number} was altered"
        prev, seq = stored, entry["seq"]
    return True, f"{seq} entries intact"
