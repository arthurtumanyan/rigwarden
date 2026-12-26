"""Backup, edit plans and confirmed writes for radios on a programming cable.

A write goes through four gates, all on the station host:

1. the rig's ``memory.write`` is true in the station config;
2. the plan has no problems: every channel it adds or changes fits the radio, and
   every one that can transmit does so inside the licence profile (or outside the
   radio's own transmit ranges, where the radio cannot key at all); a VFO whose
   settings it changes and a list entry with a transmit frequency are held to the same
   rule, and read-only settings stay as they are;
3. the plan was made from the rig's latest backup;
4. the operator confirms that one write, through the client, by typing the code
   shown with the changes.

The protocol then adds its own checks (see ``protocols``).
"""

from __future__ import annotations

import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace

from ..licence import Profile
from ..licence import check_transmission as licence_check
from .channel import Channel, ChannelError, channel_from_dict, from_chirp_csv, normalise, to_chirp_csv
from .definition import BANDWIDTH_HZ, DefinitionError, RadioDefinition
from .protocols import ProtocolError, open_radio, protocol_for
from .store import ImageStore, StoreError

PLAN_TTL_S = 3600
WARNINGS_SHOWN = 10  # in the text the operator confirms; the plan has them all
UNTRIED_SHOWN = 8    # fields of one kind in the warning about untried writes


class ProgrammingError(ValueError):
    """A memory request that cannot be carried out; the message says why."""


@dataclass
class Plan:
    id: str
    rig: str
    radio: str
    base: str
    image: str
    code: str
    changes: list[dict]
    settings: list[dict]
    lists: list[dict]
    restores: str       # the backup the plan puts back, or ""
    bytes_changed: int
    problems: list[str]
    warnings: list[str]
    after_write: str
    created: float

    def summary(self) -> dict:
        data = asdict(self)
        data.pop("code")
        data["writable"] = not self.problems
        return data


def tx_verdict(ch: Channel, definition: RadioDefinition, profile: Profile,
               station_max_power_w: float) -> tuple[bool, str]:
    """Whether a channel may hold its transmit frequencies under the licence."""
    allowed, reason = True, "receive only"
    for tx in definition.transmit_frequencies(ch):
        if not any(low <= tx <= high for low, high in definition.tx_ranges_hz):
            reason = f"the {definition.model} cannot transmit on {tx} Hz"
            continue
        watts = definition.power_watts().get(ch.power, max(definition.power_watts().values(), default=1.0))
        verdict = licence_check(profile, dial_hz=tx, rig_mode="AM" if ch.mode in ("AM", "NAM") else "FM",
                                emission="phone", bandwidth_hz=BANDWIDTH_HZ[ch.mode], power_w=watts,
                                station_max_power_w=station_max_power_w)
        allowed, reason = verdict.allowed, "; ".join(verdict.reasons)
        if not allowed:
            break
    return allowed, reason


class Programmer:
    def __init__(self, rigs, definitions: dict[str, RadioDefinition], store: ImageStore,
                 profile: Profile, station_max_power_w: float, open_port=open_radio, sleep=time.sleep):
        self.links = {rig.id: rig.memory for rig in rigs if rig.memory is not None}
        self.definitions = definitions
        self.store = store
        self.profile = profile
        self.max_power = station_max_power_w
        self.open_port = open_port
        self.sleep = sleep
        self.plans: dict[str, Plan] = {}
        self._radio_lock = threading.Lock()
        self._settled_at: dict[str, float] = {}   # by port: when the next transfer may start
        for rig_id, link in self.links.items():
            if link.radio not in definitions:
                raise DefinitionError(f"rig {rig_id}: no radio definition {link.radio!r}; "
                                      f"known: {', '.join(sorted(definitions))}")
            definition = definitions[link.radio]
            if link.firmware and not {"firmware_markers", "write_versions"} & definition.protocol.keys():
                raise DefinitionError(f"rig {rig_id}: memory.firmware has no use with {link.radio}, whose "
                                      "definition has no firmware_markers or write_versions")
            self._protocol(link, definition)

    def _protocol(self, link, definition: RadioDefinition):
        params = {**definition.protocol, "checked_firmware": link.firmware}
        return protocol_for(params, definition.image_size, self.sleep)

    @contextmanager
    def _transfer(self, link, protocol):
        """The rig's port, open for one transfer, once the radio has settled after the last one."""
        with self._radio_lock:
            wait = self._settled_at.get(link.port, 0.0) - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            port = self.open_port(link.port, protocol.baud, protocol.timeout)
            try:
                yield port
            finally:
                port.close()
                self._settled_at[link.port] = time.monotonic() + protocol.settle

    def _link(self, rig_id: str):
        try:
            return self.links[rig_id]
        except KeyError:
            raise ProgrammingError(f"rig {rig_id} has no programming cable in the station config") from None

    def _image(self, image_id: str) -> tuple[bytes, dict, RadioDefinition]:
        try:
            image, meta = self.store.load(image_id)
        except StoreError as exc:
            raise ProgrammingError(str(exc)) from exc
        definition = self.definitions.get(meta["radio"])
        if definition is None:
            raise ProgrammingError(f"image {image_id} is for {meta['radio']}, which has no definition now")
        return image, meta, definition

    def radios(self) -> dict:
        return {
            "radios": [d.summary() for d in self.definitions.values()],
            "rigs": {rig: {"radio": link.radio, "port": link.port, "write_enabled": link.write,
                           "latest_backup": self.store.latest_backup(rig)}
                     for rig, link in self.links.items()},
        }

    def backup(self, rig_id: str) -> dict:
        link = self._link(rig_id)
        definition = self.definitions[link.radio]
        protocol = self._protocol(link, definition)
        with self._transfer(link, protocol) as port:
            result = protocol.download(port)
        try:
            definition.check_image(result.image)
        except DefinitionError as exc:
            raise ProgrammingError(f"the radio sent an image that does not fit {definition.model}: {exc}") from exc
        if definition.checksums and not definition.checksums_ok(result.image):
            raise ProgrammingError("the image read from the radio fails its checksum; read it again")
        meta = self.store.save(result.image, {"radio": definition.id, "rig": rig_id, "source": "radio",
                                              "info": result.info})
        self.store.record("backup", rig_id, meta["id"])
        channels, problems = definition.channels(result.image)
        special, special_problems = definition.special_channels(result.image)
        return {"image": meta["id"], "radio": definition.id, "info": result.info, "used_channels": len(channels),
                "special_channels": len(special), "undecodable": problems + special_problems}

    def backups(self, rig_id: str) -> dict:
        self._link(rig_id)
        return {"rig": rig_id, "backups": [
            {"image": image, "read": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))}
            for image, ts in reversed(self.store.backups(rig_id).items())]}

    def channels(self, image_id: str, first: int = 0, last: int = 0) -> dict:
        image, meta, definition = self._image(image_id)
        channels, problems = definition.channels(image)
        if first or last:
            channels = [c for c in channels if (not first or c.number >= first) and (not last or c.number <= last)]
        else:
            special, special_problems = definition.special_channels(image)
            channels, problems = channels + special, problems + special_problems
        return {"image": image_id, "radio": definition.id, "source": meta["source"],
                "channels": [c.as_dict() for c in channels], "undecodable": problems}

    def settings(self, image_id: str, group: str = "") -> dict:
        image, meta, definition = self._image(image_id)
        listed = definition.list_settings(image)
        if group:
            listed = [s for s in listed if s["group"] == group]
        return {"image": image_id, "radio": definition.id, "source": meta["source"], "settings": listed,
                "groups": sorted({f.spec.get("group", "") for f in definition.settings.values()}),
                "not_editable": [{k: area[k] for k in ("holds", "why")} for area in definition.areas],
                "undocumented_bytes": sum(stop - start for start, stop in definition.undocumented(image))}

    def lists(self, image_id: str, name: str = "", first: int = 0, last: int = 0) -> dict:
        image, meta, definition = self._image(image_id)
        shown = {"image": image_id, "radio": definition.id, "source": meta["source"]}
        if not name:
            return {**shown, "lists": {key: {**about, "used": sum(item.is_used(image, n) for n in item.numbers)}
                                       for (key, about), item in zip(definition.describe_lists().items(),
                                                                     definition.lists.values())}}
        if name not in definition.lists:
            raise ProgrammingError(f"{definition.model} has no list {name}; it has "
                                   f"{', '.join(definition.lists) or 'none'}")
        return {**shown, "name": name, "entries": [
            {"number": number, **entry} for number, entry in definition.list_entries(image, name).items()
            if number >= first and (not last or number <= last)]}

    def diff(self, image_a: str, image_b: str) -> dict:
        a, meta_a, definition = self._image(image_a)
        b, meta_b, _ = self._image(image_b)
        if meta_a["radio"] != meta_b["radio"]:
            raise ProgrammingError("the two images belong to different radios")
        return {"radio": definition.id, "changes": _diff(definition, a, b),
                "settings": _settings_diff(definition, a, b), "lists": _lists_diff(definition, a, b)}

    def plan(self, rig_id: str, changes: list[dict], clear: list[int | str], csv_text: str, settings: dict,
             lists: dict, restore: str = "") -> dict:
        link = self._link(rig_id)
        definition = self.definitions[link.radio]
        base_id = self.store.latest_backup(rig_id)
        if base_id is None:
            raise ProgrammingError(f"take a backup of {rig_id} first; plans start from the radio's latest backup")
        base, base_meta, _ = self._image(base_id)
        work, warnings, kept = bytearray(base), [], None
        if restore:
            kept = self._backup_of(rig_id, restore, base_meta)
            for start, stop in self._protocol(link, definition).write_areas():
                work[start:stop] = kept[start:stop]
            if left := sum(x != y for x, y in zip(work, kept)):
                warnings.append(f"{left} bytes differ from backup {restore} in parts that rigwarden never writes; "
                                "they stay as the radio has them")
        problems: list[str] = []
        cleared = []
        for number in sorted(map(definition.number, clear), key=lambda n: (isinstance(n, str), n), reverse=True):
            try:
                if definition.in_use(work, number):
                    definition.clear(work, number)
                    cleared.append(number)
            except ChannelError as exc:
                problems.append(str(exc))
        wanted = []
        try:
            if csv_text:
                power_names = {p.watts: p.name for p in definition.power_levels}
                wanted += [(asdict(ch), True) for ch in from_chirp_csv(csv_text, power_names)]
            wanted += [(dict(c), False) for c in changes]
        except ChannelError as exc:
            raise ProgrammingError(str(exc)) from exc
        for fields, whole in wanted:
            try:
                ch = self._merge(definition, work, fields, whole)
                definition.apply(work, ch.number, ch)
                if ch.skip and "skip" not in definition.spec:
                    warnings.append(f"channel {ch.number}: skip is left out, this radio keeps none per channel; "
                                    "what it scans is in its scan lists or its own menu")
            except ChannelError as exc:
                problems.append(str(exc))
        problems += definition.write_settings(work, settings)
        problems += definition.write_lists(work, lists)
        problems += sorted(definition.dangling(work) - definition.dangling(base if kept is None else kept))
        for number in cleared:
            if not definition.in_use(work, number):
                problems += definition.references_to(work, number)
        definition.apply_checksums(work)
        diff = _diff(definition, base, bytes(work))
        settings_diff = _settings_diff(definition, base, bytes(work))
        lists_diff = _lists_diff(definition, base, bytes(work))
        kept_settings = {} if kept is None else definition.setting_values(kept)
        settings_now = definition.setting_values(work)
        for vfo, problem in self._vfo_problems(definition, work, {item["name"] for item in settings_diff}):
            if kept is not None and all(kept_settings.get(name) == settings_now.get(name) for name in vfo.values()):
                warnings.append(f"{problem} (as in backup {restore})")
            else:
                problems.append(problem)
        for item, problem in self._list_problems(definition, work, lists_diff):
            now, was = ({} if image is None else definition.list_entries(image, item["list"]) for image in (work, kept))
            if was.get(item["number"]) == now[item["number"]]:
                warnings.append(f"{problem} (as in backup {restore})")
            else:
                problems.append(problem)
        for item in diff:
            if item["after"] is None:
                continue
            ok, reason = tx_verdict(Channel(**{k: v for k, v in item["after"].items() if k != "tx_hz"}),
                                    definition, self.profile, self.max_power)
            item["transmit"] = reason
            if not ok and kept is not None and (
                    _slot_bytes(definition, work, item["number"]) == _slot_bytes(definition, kept, item["number"])):
                warnings.append(f"channel {item['number']} transmits outside the licence, as in backup {restore}: "
                                f"{reason}")
            elif not ok:
                problems.append(f"channel {item['number']}: transmit not allowed: {reason}")
        for ch in definition.channels(bytes(work))[0]:
            if any(item["number"] == ch.number for item in diff):
                continue
            ok, reason = tx_verdict(ch, definition, self.profile, self.max_power)
            if not ok:
                warnings.append(f"channel {ch.number} (unchanged) transmits outside the licence: {reason}")
        meta = self.store.save(bytes(work), {"radio": definition.id, "rig": rig_id, "source": "plan",
                                             "parent": base_id})
        warnings = _untried(definition, base, diff, settings_diff, lists_diff) + warnings
        self._expire()
        plan = Plan(id=secrets.token_hex(4), rig=rig_id, radio=definition.id, base=base_id, image=meta["id"],
                    code=secrets.token_hex(2).upper(), changes=diff, settings=settings_diff,
                    lists=lists_diff,
                    restores=restore, bytes_changed=sum(x != y for x, y in zip(base, work)),
                    problems=problems, warnings=warnings, after_write=definition.after_write, created=time.time())
        self.plans[plan.id] = plan
        return plan.summary()

    def _backup_of(self, rig_id: str, image_id: str, latest: dict) -> bytes:
        """An earlier backup of the rig, from the radio that the latest backup came from."""
        if image_id not in self.store.backups(rig_id):
            raise ProgrammingError(f"{image_id} is no backup of {rig_id}; memory_backups lists them")
        image, meta, _ = self._image(image_id)
        was, now = meta.get("info", {}), latest.get("info", {})
        for key in ("model", "firmware", "version", "ident"):
            if was.get(key) != now.get(key):
                raise ProgrammingError(f"backup {image_id} was read with {key} {was.get(key)!r} and the radio now has "
                                       f"{now.get(key)!r}; its memory may be laid out differently, so it stays as it "
                                       "is")
        return image

    def _vfo_problems(self, definition: RadioDefinition, work: bytearray,
                      changed: set[str]) -> list[tuple[dict, str]]:
        """The VFOs with a changed setting that fail the licence check, each with the reason."""
        problems = []
        for vfo in definition.vfos:
            if not changed.intersection(vfo.values()):
                continue
            try:
                ok, reason = tx_verdict(definition.vfo_channel(work, vfo), definition, self.profile, self.max_power)
            except ChannelError as exc:
                ok, reason = False, str(exc)
            if not ok:
                problems.append((vfo, f"{vfo['name']}: transmit not allowed: {reason}"))
        return problems

    def _list_problems(self, definition: RadioDefinition, work: bytearray,
                       changed: list[dict]) -> list[tuple[dict, str]]:
        """The changed list entries the radio may transmit on that fail the licence check, each with the reason."""
        problems = []
        for item in changed:
            entries = definition.lists[item["list"]]
            entry = definition.list_entries(work, item["list"]).get(item["number"], {}) if entries.transmits else {}
            hz = entry.get(entries.transmits.get("freq"))
            if not isinstance(hz, int):
                continue
            ok, reason = tx_verdict(Channel(definition.first, hz, mode=entries.transmits["mode"]), definition,
                                    self.profile, self.max_power)
            if not ok:
                problems.append((item, f"{item['label']} {item['number']}: transmit not allowed: {reason}"))
        return problems

    @staticmethod
    def _merge(definition: RadioDefinition, work: bytearray, fields: dict, whole: bool) -> Channel:
        if "number" not in fields:
            raise ChannelError("each change needs a channel number")
        if not isinstance(fields.get("extra", {}), dict):
            raise ChannelError("extra must be an object of field names and values")
        number = definition.number(fields["number"])
        fields = {**fields, "number": number}
        current = definition.decode(work, number) if number in definition.every_number else None
        if current is not None and not whole:
            merged = {**asdict(current), **fields}
        else:
            merged = dict(fields)
        if current is not None:
            # What a new mode needs must be given: the values held under the old mode mean nothing.
            needed = definition.spec["mode_needs"].get(merged.get("mode"), ()) if (
                merged.get("mode") != current.mode) else ()
            held = {name: value for name, value in current.extra.items() if name not in needed}
            merged["extra"] = {**held, **fields.get("extra", {})}
        if not merged.get("power"):
            merged["power"] = current.power if current else definition.default_power()
        channel = channel_from_dict(merged)
        if definition.name_upper:
            channel = replace(channel, name=channel.name.upper())
        return normalise(channel)

    def _expire(self) -> None:
        now = time.time()
        for plan_id in [p.id for p in self.plans.values() if now - p.created > PLAN_TTL_S]:
            del self.plans[plan_id]

    def write_request(self, plan_id: str) -> tuple[Plan, str]:
        """Check every gate but the operator's confirmation; return the plan and the
        text to show the operator with the code."""
        self._expire()
        plan = self.plans.get(plan_id)
        if plan is None:
            raise ProgrammingError(f"no plan {plan_id} (plans last {PLAN_TTL_S // 60} minutes); make it again")
        link = self._link(plan.rig)
        if not link.write:
            raise ProgrammingError(f"writing to {plan.rig} is off; set memory.write to true for it in the "
                               "station config on the host")
        if plan.problems:
            raise ProgrammingError("the plan has problems: " + "; ".join(plan.problems))
        if self.store.latest_backup(plan.rig) != plan.base:
            raise ProgrammingError("a newer backup of this radio exists; make the plan again from it")
        if not plan.changes and not plan.settings and not plan.lists and not (plan.restores and plan.bytes_changed):
            raise ProgrammingError("the plan changes nothing")
        definition = self.definitions[plan.radio]
        counts = [f"{len(items)} {what} change(s)" for items, what in
                  ((plan.changes, "channel"), (plan.settings, "setting"), (plan.lists, "list")) if items]
        if plan.restores:
            counts.insert(0, f"backup {plan.restores} ({plan.bytes_changed} bytes differ)")
        lines = [f"Write {' and '.join(counts)} to {definition.vendor} {definition.model} "
                 f"({plan.rig}, {link.port}):"]
        for item in plan.changes[:20]:
            lines.append("  " + _describe(item))
        if len(plan.changes) > 20:
            lines.append(f"  and {len(plan.changes) - 20} more")
        lines += [f"  {item['label']}: {item['before']!r} -> {item['after']!r}" for item in plan.settings]
        lines += [f"  {item['label']} {item['number']}: {item['change']}"
                  + "".join(f"; {name}: {was!r} -> {now!r}" for name, (was, now) in item["fields"].items())
                  for item in plan.lists]
        lines += [f"WARNING: {text}" for text in plan.warnings[:WARNINGS_SHOWN]]
        if len(plan.warnings) > WARNINGS_SHOWN:
            lines.append(f"  and {len(plan.warnings) - WARNINGS_SHOWN} more warnings in the plan")
        protocol = protocol_for(definition.protocol, definition.image_size)
        if not protocol.random_access:
            lines.append("Put the radio in clone mode and set it to receive before you confirm.")
        if plan.after_write:
            lines.append(plan.after_write)
        lines.append(f"Type {plan.code} to write, or decline.")
        return plan, "\n".join(lines)

    def confirmed(self, plan: Plan, typed: str) -> bool:
        return secrets.compare_digest(typed.strip().upper(), plan.code)

    def discard(self, plan: Plan) -> None:
        """Forget a plan whose confirmation failed, so its code cannot be tried again."""
        self.plans.pop(plan.id, None)

    def write(self, plan: Plan) -> dict:
        """Write a plan whose gates passed and which the operator confirmed."""
        link = self._link(plan.rig)
        definition = self.definitions[plan.radio]
        base, base_meta, _ = self._image(plan.base)
        image, _, _ = self._image(plan.image)
        protocol = self._protocol(link, definition)
        self.discard(plan)
        with self._transfer(link, protocol) as port:
            try:
                result = protocol.upload(port, base, image, base_meta.get("info", {}))
            except ProtocolError as exc:
                self.store.record("write_failed", plan.rig, plan.image, error=str(exc))
                raise ProgrammingError(str(exc)) from exc
        self.store.record("write", plan.rig, plan.image, base=plan.base)
        result.update(image=plan.image, changes=len(plan.changes), settings=len(plan.settings),
                      lists=len(plan.lists), after_write=plan.after_write)
        if not result["verified"]:
            result["next"] = ("the radio did not confirm the data; read it back with memory_verify "
                              "(Yaesu: put the radio in clone mode and start sending on it)")
        return result

    def verify(self, rig_id: str, image_id: str) -> dict:
        """Read the radio back and compare what it holds with an image written to it."""
        expected, meta, definition = self._image(image_id)
        link = self._link(rig_id)
        if meta.get("rig") not in (None, rig_id) or meta["radio"] != link.radio:
            raise ProgrammingError(f"image {image_id} was not made for {rig_id}")
        backup = self.backup(rig_id)
        held, _, _ = self._image(backup["image"])
        differing = sum(1 for x, y in zip(expected, held) if x != y) + abs(len(expected) - len(held))
        changes, settings = _diff(definition, expected, held), _settings_diff(definition, expected, held)
        matches = differing == 0
        self.store.record("verify", rig_id, backup["image"], expected=image_id, matches=matches)
        return {"image": image_id, "backup": backup["image"], "matches": matches,
                "differing_bytes": differing, "changes": changes, "settings": settings,
                "lists": _lists_diff(definition, expected, held)}

    def export(self, image_id: str, fmt: str) -> dict:
        image, _, definition = self._image(image_id)
        if fmt == "img":
            path = self.store.export_chirp(image_id, definition.chirp)
            return {"format": "img", "path": str(path)}
        if fmt == "csv":
            channels, _ = definition.channels(image)
            return {"format": "csv", "csv": to_chirp_csv(channels, definition.power_watts())}
        raise ProgrammingError("format must be img or csv")


def _diff(definition: RadioDefinition, a: bytes, b: bytes) -> list[dict]:
    out = []
    for number in definition.every_number:
        try:
            old, new = definition.decode(a, number), definition.decode(b, number)
        except ChannelError as exc:
            if _slot_bytes(definition, a, number) != _slot_bytes(definition, b, number):
                out.append({"number": number, "change": "changed", "before": None, "after": None,
                            "fields": [], "note": str(exc)})
            continue
        if old == new:
            continue
        if old is None:
            change, fields = "added", []
        elif new is None:
            change, fields = "cleared", []
        else:
            change = "changed"
            fields = [k for k in asdict(old) if k != "extra" and getattr(old, k) != getattr(new, k)]
            fields += [k for k in definition.extras if old.extra.get(k) != new.extra.get(k)]
        out.append({"number": number, "change": change, "before": old.as_dict() if old else None,
                    "after": new.as_dict() if new else None, "fields": fields})
    return out


def _settings_diff(definition: RadioDefinition, a: bytes, b: bytes) -> list[dict]:
    """Settings that differ. A stored value the definition does not know is shown as its bytes."""
    before, after = definition.setting_values(a), definition.setting_values(b)

    def shown(held: dict | None):
        return None if held is None else f"stored {held['stored']}" if "stored" in held else held["value"]

    return [{"name": name, "label": item.label, "before": shown(before.get(name)), "after": shown(after.get(name))}
            for name, item in definition.settings.items() if before.get(name) != after.get(name)]


def _lists_diff(definition: RadioDefinition, a: bytes, b: bytes) -> list[dict]:
    """List entries that differ, with the fields that changed as [before, after]."""
    out = []
    for name, item in definition.lists.items():
        before, after = definition.list_entries(a, name), definition.list_entries(b, name)
        for number in sorted(before.keys() | after.keys()):
            old, new = before.get(number), after.get(number)
            if old == new:
                continue
            fields = {key: [(old or {}).get(key), (new or {}).get(key)] for key in (*item.fields, "stored")
                      if (old or {}).get(key) != (new or {}).get(key)}
            out.append({"list": name, "label": item.label, "number": number, "fields": fields,
                        "change": "added" if old is None else "removed" if new is None else "changed"})
    return out


def _untried(definition: RadioDefinition, base: bytes, changes: list[dict], settings: list[dict],
             lists: list[dict]) -> list[str]:
    """A warning when the plan writes a field that rigwarden has never written to a real radio of this kind."""
    written: dict[str, set[str]] = {}
    for item in changes:
        kind = "special_channels" if isinstance(item["number"], str) else "channels"
        written.setdefault(kind, set()).update(_written_fields(definition, base, item))
    for item in settings:
        written.setdefault("settings", set()).add(item["name"])
    for item in lists:
        fields = {"clear"} if item["change"] == "removed" else set(item["fields"]) - {"stored"}
        written.setdefault(item["list"], set()).update(fields)
    untried = []
    for kind in definition.kinds:
        if names := sorted(written.get(kind, set()) - set(definition.tried.get(kind, {}).get("fields", ()))):
            more = f" and {len(names) - UNTRIED_SHOWN} more" if len(names) > UNTRIED_SHOWN else ""
            untried.append(f"{kind.replace('_', ' ')} ({', '.join(names[:UNTRIED_SHOWN])}{more})")
    if not untried:
        return []
    return [f"never written to a real {definition.model}, only to a simulated one: {', '.join(untried)}; "
            "check the radio after the write and keep its backup"]


def _written_fields(definition: RadioDefinition, base: bytes, item: dict) -> set[str]:
    """The fields a channel change writes; of a new channel those that differ from a plain one in its place."""
    if item["change"] == "cleared":
        return {"clear"}
    if item["change"] == "changed":
        return set(item["fields"])
    after = {**item["after"], **item["after"].get("extra", {})}
    plain = Channel(item["number"], after["freq_hz"], mode=definition.modes[0], power=definition.default_power())
    image = bytearray(base)
    try:
        definition.apply(image, plain.number, plain)
        plain = definition.decode(image, plain.number) or plain
    except ChannelError:
        pass   # it cannot stand alone; then every field that holds something counts
    known = {**asdict(plain), **plain.extra}
    return {"freq_hz"} | {name for name in definition.fields_of("channels") - {"clear"}
                          if (after.get(name) or None) != (known.get(name) or None)}


def _slot_bytes(definition: RadioDefinition, image: bytes, number: int | str) -> bytes:
    part = definition.part(number)
    index = part.numbers.index(number)
    starts = [(t.start(index), max(t.stride, 1)) for t in part.tables.values()]
    return b"".join(bytes(image[start:start + size]) for start, size in starts)


def _describe(item: dict) -> str:
    if item["change"] == "cleared":
        return f"{item['number']}: clear (was {item['before']['freq_hz'] / 1e6:.4f} MHz {item['before']['name']})"
    after = item["after"]
    if after is None:
        return f"{item['number']}: {item['change']}"
    tx = after["tx_hz"]
    tx_text = "no TX" if tx is None else f"TX {tx / 1e6:.4f}"
    text = (f"{item['number']}: {item['change']} {after['freq_hz'] / 1e6:.4f} MHz {after['mode']} "
            f"{tx_text} {after['name']!r}")
    if item["fields"]:
        text += f" ({', '.join(item['fields'])})"
    return text
