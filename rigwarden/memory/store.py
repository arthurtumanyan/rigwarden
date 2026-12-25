"""Memory images kept on the station host: backups read from radios, edited plans,
and CHIRP-compatible exports.

An image is stored under the first 12 hex digits of its SHA-256, with a JSON file
beside it saying which radio it belongs to and where it came from. ``events.jsonl``
records each backup and each write in order, so the latest backup of a rig is the
last backup event for it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from pathlib import Path

CHIRP_MAGIC = b"\x00\xffchirp\xeeimg\x00\x01"
_ID = re.compile(r"^[0-9a-f]{12}$")


class StoreError(ValueError):
    """An unknown image id, or an image that does not belong where it is used."""


class ImageStore:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.images = self.root / "images"
        self.exports = self.root / "exports"
        self.images.mkdir(parents=True, exist_ok=True)
        self._events = self.root / "events.jsonl"
        self._lock = threading.Lock()

    def save(self, image: bytes, meta: dict) -> dict:
        digest = hashlib.sha256(image).hexdigest()
        image_id = digest[:12]
        path = self.images / f"{image_id}.img"
        meta_path = self.images / f"{image_id}.json"
        with self._lock:
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if meta_path.exists():
                return self._seen_again(meta_path, meta, now)
            record = {"id": image_id, "sha256": digest, "size": len(image), "created": now,
                      "sources": [meta.get("source", "")], **meta}
            path.write_bytes(image)
            meta_path.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
            return record

    @staticmethod
    def _seen_again(meta_path: Path, meta: dict, now: str) -> dict:
        """The same bytes stored again. A plan image that a radio later sends back becomes a
        radio image: the radio holds it now. Every origin stays listed in sources."""
        record = json.loads(meta_path.read_text(encoding="utf-8"))
        source = meta.get("source", "")
        sources = record.get("sources") or [record.get("source", "")]
        changed = source not in sources
        if changed:
            sources.append(source)
        record["sources"] = sources
        if source == "radio" and record.get("source") != "radio":
            record.update({k: v for k, v in meta.items() if k != "parent"})
            record["read_from_radio"] = now
            changed = True
        if changed:
            meta_path.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
        return record

    def load(self, image_id: str) -> tuple[bytes, dict]:
        if not _ID.fullmatch(image_id or ""):
            raise StoreError("an image id is 12 lower-case hex digits")
        meta_path = self.images / f"{image_id}.json"
        if not meta_path.exists():
            raise StoreError(f"no image {image_id}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        image = (self.images / f"{image_id}.img").read_bytes()
        if hashlib.sha256(image).hexdigest() != meta["sha256"]:
            raise StoreError(f"image {image_id} does not match its recorded digest")
        return image, meta

    def record(self, event: str, rig: str, image_id: str, **extra) -> None:
        entry = {"ts": time.time(), "event": event, "rig": rig, "image": image_id, **extra}
        with self._lock, self._events.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")

    def backups(self, rig: str) -> dict[str, float]:
        """When the rig's memory was read, by image: the latest time each content was seen, newest last."""
        if not self._events.exists():
            return {}
        seen: dict[str, float] = {}
        for line in self._events.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry["rig"] == rig and entry["event"] == "backup":
                seen.pop(entry["image"], None)
                seen[entry["image"]] = entry["ts"]
        return seen

    def latest_backup(self, rig: str) -> str | None:
        return next(reversed(self.backups(rig)), None)

    def export_chirp(self, image_id: str, chirp: dict) -> Path:
        """The image as a CHIRP .img file in the exports folder."""
        image, meta = self.load(image_id)
        self.exports.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9-]+", "_", f"{chirp.get('vendor', 'radio')}_{chirp.get('model', '')}")
        path = self.exports / f"{name}_{image_id}.img"
        path.write_bytes(chirp_file(image, chirp, meta.get("info", {})))
        return path


def chirp_file(image: bytes, chirp: dict, info: dict) -> bytes:
    """The image with CHIRP's metadata trailer, so CHIRP opens it as this radio."""
    metadata = {"rclass": chirp.get("rclass", ""), "vendor": chirp.get("vendor", ""),
                "model": chirp.get("model", ""), "variant": "", "mem_extra": {}}
    firmware_key = chirp.get("firmware_key")
    if firmware_key and info.get("firmware"):
        metadata[firmware_key] = info["firmware"]
    return image + CHIRP_MAGIC + base64.b64encode(json.dumps(metadata).encode())


def strip_chirp_metadata(data: bytes) -> bytes:
    index = data.find(CHIRP_MAGIC)
    return data if index < 0 else data[:index]
