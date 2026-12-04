"""Crash-safe inspection-track publishing for factory shift hand-over.

The module keeps two layers apart:

* a durable append-only event ledger (revisions, watermark, sign-offs and
  publication intents/commits);
* derived publication snapshots (segments, aligned arrays and the immutable
  original-sample locator table).

A publication is rendered from the snapshot stored in its intent.  An
interruption after the artifacts have been written but before the commit can
therefore be recovered without changing the publication number, evidence or
array structure.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import simplekml
from simplekml import AltitudeMode, Types
from simplekml.base import Kmlable


FIELDS = ("time", "position", "concentration")
FIELD_ALIASES = {
    "time": "time",
    "actual_time": "time",
    "occurred_at": "time",
    "position": "position",
    "gps": "position",
    "location": "position",
    "concentration": "concentration",
    "conc": "concentration",
}
ARRAY_NAMES = (
    "original_sample",
    "concentration",
    "time_revision",
    "position_revision",
    "concentration_revision",
)


class InvalidMessage(ValueError):
    """An input message cannot be normalised or violates a ledger invariant."""


class PublicationBeforeWatermark(ValueError):
    """A publication was requested before a shift watermark was received."""


class SimulatedInterruption(RuntimeError):
    """Raised by the crash-injection hook used by recovery tests."""

    def __init__(self, manifest: dict[str, Any]):
        super().__init__("simulated interruption after artifacts, before commit")
        self.manifest = manifest


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_time(value: str) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise InvalidMessage("timestamp must include a UTC offset: {0}".format(value))
    return parsed


def _normalise_number(value: Any, kind: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise InvalidMessage("{0} value is not numeric: {1!r}".format(kind, value))
    if not (number == number) or number in (float("inf"), float("-inf")):
        raise InvalidMessage("{0} value is not finite: {1!r}".format(kind, value))
    return number


def _normalise_position(value: Any) -> dict[str, float]:
    if isinstance(value, dict):
        if {"lat", "lon"}.issubset(value):
            lat = _normalise_number(value["lat"], "latitude")
            lon = _normalise_number(value["lon"], "longitude")
            alt = _normalise_number(value.get("alt", 0), "altitude")
        elif {"latitude", "longitude"}.issubset(value):
            lat = _normalise_number(value["latitude"], "latitude")
            lon = _normalise_number(value["longitude"], "longitude")
            alt = _normalise_number(value.get("altitude", 0), "altitude")
        else:
            raise InvalidMessage("position dict needs lat/lon: {0!r}".format(value))
    elif isinstance(value, (list, tuple)) and len(value) in (2, 3):
        # KML order is longitude, latitude, altitude.
        lon = _normalise_number(value[0], "longitude")
        lat = _normalise_number(value[1], "latitude")
        alt = _normalise_number(value[2] if len(value) == 3 else 0, "altitude")
    else:
        raise InvalidMessage("position must be [lon, lat, alt] or lat/lon dict")
    if not -180 <= lon <= 180 or not -90 <= lat <= 90:
        raise InvalidMessage("position out of range: {0!r}".format(value))
    return {"lon": lon, "lat": lat, "alt": alt}


def _reported(value: Any, extra: dict[str, Any]) -> bool:
    if "reported" in extra:
        return bool(extra["reported"])
    if "missing" in extra:
        return not bool(extra["missing"])
    return value is not None


@dataclass(frozen=True)
class Revision:
    sample: str
    field: str
    revision: int
    value: Any
    reported: bool
    confirmed: bool
    supersedes_sample: str | None
    supersedes_revision: int | None
    msg_id: str
    order: int | None
    seq: int = 0
    segment: int = 0
    index_in_segment: int = 0

    @property
    def payload_hash(self) -> str:
        return sha256_json(
            {
                "sample": self.sample,
                "field": self.field,
                "revision": self.revision,
                "value": self.value,
                "reported": self.reported,
                "supersedes_sample": self.supersedes_sample,
                "supersedes_revision": self.supersedes_revision,
            }
        )

    @property
    def content_hash(self) -> str:
        return sha256_json(
            {
                "sample": self.sample,
                "field": self.field,
                "revision": self.revision,
                "value": self.value,
                "reported": self.reported,
                "confirmed": self.confirmed,
                "supersedes_sample": self.supersedes_sample,
                "supersedes_revision": self.supersedes_revision,
            }
        )

    def evidence(self) -> dict[str, Any]:
        supersedes = None
        if self.supersedes_sample is not None:
            supersedes = {
                "sample": self.supersedes_sample,
                "revision": self.supersedes_revision,
            }
        return {
            "sample": self.sample,
            "field": self.field,
            "revision": self.revision,
            "value": self.value,
            "reported": self.reported,
            "confirmed": self.confirmed,
            "supersedes": supersedes,
            "content_hash": self.content_hash,
            "msg_id": self.msg_id,
        }


def normalise_revision(raw: dict[str, Any], msg_id: str | None = None) -> Revision:
    sample = raw.get("sample", raw.get("original_sample"))
    if sample is None:
        raise InvalidMessage("revision is missing original sample number")
    sample = str(sample).strip()
    if not sample:
        raise InvalidMessage("original sample number is empty")

    raw_field = str(raw.get("field", "")).strip().lower()
    if raw_field not in FIELD_ALIASES:
        raise InvalidMessage("unknown field: {0!r}".format(raw.get("field")))
    field = FIELD_ALIASES[raw_field]

    try:
        revision = int(raw["revision"])
    except (KeyError, TypeError, ValueError):
        raise InvalidMessage("revision number must be an integer")
    if revision < 1:
        raise InvalidMessage("revision number must be positive")

    value = raw.get("value")
    reported = _reported(value, raw)
    if reported and value is None:
        raise InvalidMessage("reported value cannot be null")
    if not reported:
        value = None

    if reported:
        if field == "time":
            value = str(value).strip()
            _parse_time(value)
        elif field == "position":
            value = _normalise_position(value)
        else:
            value = _normalise_number(value, "concentration")

    status = str(raw.get("status", "confirmed")).strip().lower()
    if status not in ("confirmed", "pending"):
        raise InvalidMessage("status must be confirmed or pending")
    confirmed = status == "confirmed"

    supersedes = raw.get("supersedes")
    if supersedes is None and "supersedes_sample" in raw:
        supersedes = {
            "sample": raw.get("supersedes_sample"),
            "revision": raw.get("supersedes_revision"),
        }
    sup_sample = None
    sup_revision = None
    if supersedes is not None:
        if not isinstance(supersedes, dict):
            raise InvalidMessage("supersedes must be an object")
        if supersedes.get("sample") is not None:
            sup_sample = str(supersedes["sample"]).strip()
        if supersedes.get("revision") is not None:
            try:
                sup_revision = int(supersedes["revision"])
            except (TypeError, ValueError):
                raise InvalidMessage("supersedes.revision must be an integer")
    if confirmed and revision > 1:
        if sup_sample is None or sup_revision is None:
            raise InvalidMessage(
                "confirmed revision {0}.{1} r{2} must name the replaced sample "
                "and previous revision".format(sample, field, revision)
            )
        if sup_sample != sample:
            raise InvalidMessage(
                "cross-sample supersedes rejected: {0}.{1} r{2} points at {3} r{4}".format(
                    sample, field, revision, sup_sample, sup_revision
                )
            )
        if sup_revision >= revision:
            raise InvalidMessage("supersedes revision must be older than the new revision")
    if sup_sample is not None and sup_sample != sample:
        raise InvalidMessage(
            "cross-sample supersedes rejected: {0}.{1} r{2} points at {3} r{4}".format(
                sample, field, revision, sup_sample, sup_revision
            )
        )

    order = raw.get("order")
    if order is not None:
        try:
            order = int(order)
        except (TypeError, ValueError):
            raise InvalidMessage("order must be an integer")

    return Revision(
        sample=sample,
        field=field,
        revision=revision,
        value=value,
        reported=reported,
        confirmed=confirmed,
        supersedes_sample=sup_sample,
        supersedes_revision=sup_revision,
        msg_id=msg_id or str(raw.get("msg_id", "")),
        order=order,
        segment=int(raw.get("segment", 0) or 0),
        index_in_segment=int(raw.get("index_in_segment", 0) or 0),
    )


def normalise_signoff(raw: dict[str, Any], msg_id: str | None = None) -> dict[str, Any]:
    signoff_id = str(raw.get("signoff_id", "")).strip()
    if not signoff_id:
        raise InvalidMessage("signoff is missing signoff_id")
    items = raw.get("items")
    if not isinstance(items, list) or not items:
        raise InvalidMessage("signoff must list at least one item")
    normalised_items = []
    for item in items:
        sample = str(item.get("sample", "")).strip()
        raw_field = str(item.get("field", "")).strip().lower()
        if not sample or raw_field not in FIELD_ALIASES:
            raise InvalidMessage("signoff item needs sample and known field")
        try:
            revision = int(item["revision"])
        except (KeyError, TypeError, ValueError):
            raise InvalidMessage("signoff item revision must be an integer")
        normalised_items.append(
            {
                "sample": sample,
                "field": FIELD_ALIASES[raw_field],
                "revision": revision,
                "content_hash": item.get("content_hash"),
                "value": item.get("value"),
                "scope": item.get("scope", "item"),
                "approve": bool(item.get("approve", True)),
                "confirmed": bool(item.get("confirmed", False)),
            }
        )
    base = raw.get("base_publication")
    if base is not None:
        try:
            base = int(base)
        except (TypeError, ValueError):
            raise InvalidMessage("base_publication must be an integer")
    result = {
        "signoff_id": signoff_id,
        "items": normalised_items,
        "base_publication": base,
        "msg_id": msg_id or str(raw.get("msg_id", "")),
    }
    result["content_hash"] = sha256_json(result)
    return result


def normalise_watermark(raw: dict[str, Any], msg_id: str | None = None) -> dict[str, Any]:
    watermark_id = str(raw.get("watermark_id", raw.get("id", ""))).strip()
    if not watermark_id:
        raise InvalidMessage("watermark is missing watermark_id")
    as_of = str(raw.get("as_of", "")).strip()
    if not as_of:
        raise InvalidMessage("watermark is missing as_of")
    _parse_time(as_of)
    result = {
        "watermark_id": watermark_id,
        "as_of": as_of,
        "shift": raw.get("shift"),
        "msg_id": msg_id or str(raw.get("msg_id", "")),
    }
    result["content_hash"] = sha256_json(
        {
            "watermark_id": watermark_id,
            "as_of": as_of,
            "shift": result["shift"],
        }
    )
    return result










def _key(sample, field, revision):
    return sample, field, int(revision)


class Ledger:
    """Append-only JSONL ledger with deterministic replay.

    State is derived only from the event log.  ``variants`` keeps every
    distinct content seen for a revision number; ``visible`` only contains
    confirmed revisions that are safe to publish.
    """

    def __init__(self, path, fsync=True):
        self.path = Path(path)
        self.fsync = fsync
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.artifact_dir = self.path.parent / (self.path.stem + "_artifacts")
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch()
        self.replay()

    def _append(self, event):
        event = dict(event)
        event["seq"] = len(self._events) + 1
        event["created_at"] = _now_iso()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json(event) + "\n")
            handle.flush()
            if self.fsync:
                os.fsync(handle.fileno())
        self._events.append(event)
        self._apply(event)

    def replay(self):
        self._events = []
        self._variants = {}
        self._visible = {}
        self._review = {}
        self._seen_messages = set()
        self._watermark = None
        self._signoffs = []
        self._publications = []
        self._intents = {}
        for line_no, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError("corrupt ledger line {0}: {1}".format(line_no, exc))
            if event.get("seq") != len(self._events) + 1:
                raise RuntimeError("ledger sequence gap at line {0}".format(line_no))
            self._events.append(event)
            self._apply(event)

    @staticmethod
    def _revision(event):
        return Revision(
            sample=event["sample"],
            field=event["field"],
            revision=int(event["revision"]),
            value=event["value"],
            reported=bool(event["reported"]),
            confirmed=bool(event.get("confirmed")),
            supersedes_sample=event.get("supersedes_sample"),
            supersedes_revision=event.get("supersedes_revision"),
            msg_id=event["msg_id"],
            order=event.get("order"),
            seq=event["seq"],
            segment=int(event.get("segment", 0) or 0),
            index_in_segment=int(event.get("index_in_segment", 0) or 0),
        )

    def _apply(self, event):
        kind = event.get("type")
        if kind == "revision":
            revision = self._revision(event)
            self._seen_messages.add(revision.msg_id)
            self._variants.setdefault(_key(revision.sample, revision.field, revision.revision), {})[
                revision.content_hash
            ] = revision
            self._review.pop(_key(revision.sample, revision.field, revision.revision), None)
            self._reconcile((revision.sample, revision.field))
        elif kind == "held":
            revision = self._revision(event)
            self._seen_messages.add(revision.msg_id)
            self._variants.setdefault(_key(revision.sample, revision.field, revision.revision), {})[
                revision.content_hash
            ] = revision
            self._reconcile((revision.sample, revision.field))
        elif kind == "review":
            self._seen_messages.add(event["msg_id"])
            review_key = _key(event["sample"], event["field"], event["revision"])
            self._review[review_key] = event
            incoming = self._revision(event)
            self._variants.setdefault(review_key, {})[incoming.content_hash] = incoming
            self._reconcile((event["sample"], event["field"]))
        elif kind == "signoff":
            signoff = event["signoff"]
            self._seen_messages.add(signoff["msg_id"])
            self._signoffs.append(signoff)
            self._apply_signoff(signoff)
        elif kind == "watermark":
            if self._watermark is not None:
                raise RuntimeError("ledger contains more than one watermark")
            self._watermark = event["watermark"]
            self._seen_messages.add(event["watermark"]["msg_id"])
        elif kind == "publication_intent":
            self._intents[int(event["publication"])] = event
        elif kind == "publication_commit":
            committed = event["publication"]
            self._intents.pop(int(committed["publication"]), None)
            self._publications.append(committed)
        elif kind == "publication_void":
            self._intents.pop(int(event["publication"]), None)
        elif kind == "rejection":
            if event.get("msg_id"):
                self._seen_messages.add(event["msg_id"])
        else:
            raise RuntimeError("unknown ledger event type: {0!r}".format(kind))

    def _reconcile(self, sample_field):
        confirmed_by_revision = {}
        for (sample, field, revision), variants in self._variants.items():
            if (sample, field) != sample_field:
                continue
            active = [item for item in variants.values() if item.confirmed]
            if len(active) == 1:
                confirmed_by_revision[revision] = active[0]
        if not confirmed_by_revision:
            self._visible.pop(sample_field, None)
            return
        highest = max(confirmed_by_revision)
        at_highest = self._variants.get(_key(sample_field[0], sample_field[1], highest), {})
        if len(at_highest) != 1:
            self._visible.pop(sample_field, None)
            return
        if any(not item.confirmed for item in at_highest.values()):
            self._visible.pop(sample_field, None)
            return
        self._visible[sample_field] = confirmed_by_revision[highest]

    def _apply_signoff(self, signoff):
        for item in signoff["items"]:
            key = _key(item["sample"], item["field"], item["revision"])
            variants = self._variants.get(key, {})
            if item.get("confirmed"):
                # Confirm only what the sign-off actually identifies.  When
                # it does not select one variant, leave the ambiguity in
                # review rather than approving both sides.
                if len(variants) > 1 and not (
                    item.get("content_hash") or item.get("value") is not None
                ):
                    continue
                for variant_key, variant in list(variants.items()):
                    self._variants[key][variant_key] = replace(variant, confirmed=True)
                self._review.pop(key, None)
                self._reconcile((item["sample"], item["field"]))
                continue
            selector = item.get("content_hash")
            if selector is None and item.get("value") is not None:
                selector = "value:" + sha256_json(item["value"])
            if selector is None:
                continue
            target = None
            for variant in variants.values():
                if selector == variant.content_hash or selector == "value:" + sha256_json(variant.value):
                    target = variant
                    break
            if target is None:
                raise InvalidMessage(
                    "signoff selector does not match any variant of {0}.{1} r{2}".format(
                        item["sample"], item["field"], item["revision"]
                    )
                )
            self._variants[key][target.content_hash] = replace(target, confirmed=True)
            self._review.pop(key, None)
            self._reconcile((item["sample"], item["field"]))

    @property
    def watermark(self):
        return self._watermark

    @property
    def publications(self):
        return list(self._publications)

    @property
    def events(self):
        return list(self._events)

    @property
    def visible(self):
        return dict(self._visible)

    @property
    def reviews(self):
        return dict(self._review)

    def ingest(self, raw):
        msg_id = str(raw.get("msg_id", "")).strip()
        if not msg_id:
            raise InvalidMessage("every input message needs a msg_id")
        if msg_id in self._seen_messages:
            return {"status": "duplicate", "msg_id": msg_id}
        try:
            revision = normalise_revision(raw, msg_id)
        except InvalidMessage as exc:
            self._seen_messages.add(msg_id)
            self._append({"type": "rejection", "msg_id": msg_id, "reason": str(exc)})
            return {"status": "rejected", "msg_id": msg_id, "reason": str(exc)}

        key = _key(revision.sample, revision.field, revision.revision)
        variants = self._variants.get(key, {})
        existing = variants.get(revision.content_hash)
        if existing is not None:
            self._seen_messages.add(msg_id)
            return {"status": "duplicate", "msg_id": msg_id}

        # A differing content at a revision number already seen is never
        # auto-applied.  It is quarantined for an explicit content sign-off.
        if variants:
            self._seen_messages.add(msg_id)
            for variant_key, variant in list(variants.items()):
                variants[variant_key] = replace(variant, confirmed=False)
            self._append(
                {
                    "type": "review",
                    "msg_id": msg_id,
                    "sample": revision.sample,
                    "field": revision.field,
                    "revision": revision.revision,
                    "value": revision.value,
                    "reported": revision.reported,
                    "confirmed": revision.confirmed,
                    "supersedes_sample": revision.supersedes_sample,
                    "supersedes_revision": revision.supersedes_revision,
                    "order": revision.order,
                    "segment": revision.segment,
                    "index_in_segment": revision.index_in_segment,
                    "existing_hash": next(iter(variants)),
                    "incoming_hash": revision.content_hash,
                    "reason": "same revision with different content; awaiting sign-off",
                }
            )
            self._reconcile((revision.sample, revision.field))
            return {"status": "pending_review", "msg_id": msg_id, "key": key}

        if revision.revision > 1 and revision.supersedes_revision is not None:
            predecessor = self._variants.get(_key(revision.sample, revision.field, revision.supersedes_revision), {})
            confirmed_predecessors = [item for item in predecessor.values() if item.confirmed]
            if len(confirmed_predecessors) != 1:
                self._seen_messages.add(msg_id)
                self._append(
                    {
                        "type": "rejection",
                        "msg_id": msg_id,
                        "reason": "named predecessor is missing or ambiguous",
                    }
                )
                return {"status": "rejected", "msg_id": msg_id, "reason": "predecessor missing"}
            current = self._visible.get((revision.sample, revision.field))
            if current is None or current.revision != revision.supersedes_revision:
                self._seen_messages.add(msg_id)
                self._append(
                    {
                        "type": "rejection",
                        "msg_id": msg_id,
                        "reason": "named predecessor is not the current revision",
                    }
                )
                return {"status": "rejected", "msg_id": msg_id, "reason": "predecessor mismatch"}

        self._seen_messages.add(msg_id)
        self._append(
            {
                "type": "revision" if revision.confirmed else "held",
                "msg_id": msg_id,
                "sample": revision.sample,
                "field": revision.field,
                "revision": revision.revision,
                "value": revision.value,
                "reported": revision.reported,
                "confirmed": revision.confirmed,
                "supersedes_sample": revision.supersedes_sample,
                "supersedes_revision": revision.supersedes_revision,
                "order": revision.order,
                "segment": revision.segment,
                "index_in_segment": revision.index_in_segment,
                "content_hash": revision.content_hash,
            }
        )
        if revision.confirmed and (revision.sample, revision.field) in self._visible:
            return {"status": "applied", "msg_id": msg_id}
        return {"status": "pending_review", "msg_id": msg_id}

    def ingest_signoff(self, raw):
        msg_id = str(raw.get("msg_id", "")).strip()
        if not msg_id:
            raise InvalidMessage("every input message needs a msg_id")
        if msg_id in self._seen_messages:
            return {"status": "duplicate", "msg_id": msg_id}
        try:
            signoff = normalise_signoff(raw, msg_id)
        except InvalidMessage as exc:
            self._seen_messages.add(msg_id)
            return {"status": "rejected", "msg_id": msg_id, "reason": str(exc)}
        for item in signoff["items"]:
            if item.get("confirmed"):
                if _key(item["sample"], item["field"], item["revision"]) not in self._variants:
                    self._seen_messages.add(msg_id)
                    return {"status": "rejected", "msg_id": msg_id, "reason": "signoff names unknown revision"}
        self._seen_messages.add(msg_id)
        self._append({"type": "signoff", "signoff": signoff})
        return {"status": "applied", "msg_id": msg_id}

    def ingest_watermark(self, raw):
        msg_id = str(raw.get("msg_id", "")).strip()
        if not msg_id:
            raise InvalidMessage("every input message needs a msg_id")
        if msg_id in self._seen_messages:
            return {"status": "duplicate", "msg_id": msg_id}
        try:
            watermark = normalise_watermark(raw, msg_id)
        except InvalidMessage as exc:
            self._seen_messages.add(msg_id)
            return {"status": "rejected", "msg_id": msg_id, "reason": str(exc)}
        if self._watermark is not None:
            return {"status": "duplicate", "msg_id": msg_id, "reason": "watermark already fixed"}
        self._seen_messages.add(msg_id)
        self._append({"type": "watermark", "watermark": watermark})
        return {"status": "applied", "msg_id": msg_id}


def _when_seconds(value):
    return _parse_time(value).timestamp()


def visible_rows(ledger):
    samples = sorted(
        {
            event["sample"]
            for event in ledger.events
            if event.get("type") in ("revision", "held", "review") and "sample" in event
        }
        | {row[0] for row in ledger._variants}
    )
    rows = []
    excluded = []
    for sample in samples:
        time_rev = ledger._visible.get((sample, "time"))
        position_rev = ledger._visible.get((sample, "position"))
        conc_rev = ledger._visible.get((sample, "concentration"))
        if time_rev is None or not time_rev.reported or time_rev.value is None:
            excluded.append({"sample": sample, "reason": "no confirmed actual time"})
            continue
        if position_rev is None or not position_rev.reported or position_rev.value is None:
            excluded.append({"sample": sample, "reason": "no confirmed position at watermark"})
            continue
        review_items = [
            review
            for (rs, rf, _), review in ledger.reviews.items()
            if (rs, rf) == (sample, "position")
        ]
        if review_items:
            excluded.append(
                {
                    "sample": sample,
                    "reason": "conflicting position revisions await review",
                    "pending_revision": review_items[0]["revision"],
                }
            )
            continue
        rows.append(
            {
                "sample": sample,
                "time": time_rev.value,
                "position": position_rev.value,
                "concentration": conc_rev.value if conc_rev and conc_rev.reported else None,
                "time_revision": time_rev.revision,
                "position_revision": position_rev.revision,
                "concentration_revision": conc_rev.revision if conc_rev and conc_rev.reported else 0,
                "time_hash": time_rev.content_hash,
                "position_hash": position_rev.content_hash,
                "concentration_hash": conc_rev.content_hash if conc_rev and conc_rev.reported else "",
                "order": time_rev.order,
                "segment": time_rev.segment,
                "index_in_segment": time_rev.index_in_segment,
            }
        )
    rows.sort(
        key=lambda row: (
            _when_seconds(row["time"]),
            row["segment"] if row["segment"] else 999,
            row["index_in_segment"],
            row["sample"],
        )
    )
    return rows, excluded


def _fmt(value):
    return repr(float(value))


def _sample_layout(ledger):
    """Stable original order of samples, including ones missing positions."""
    layout = []
    for event in ledger.events:
        if event.get("type") not in ("revision", "held"):
            continue
        if event.get("field") != "time":
            continue
        layout.append(
            (
                int(event.get("segment", 0) or 0),
                int(event.get("index_in_segment", 0) or 0),
                event["sample"],
            )
        )
    if not layout:
        return []
    seen = {}
    for segment, index, sample in layout:
        rank = (segment if segment else 999, index, sample)
        if sample not in seen or rank < seen[sample]:
            seen[sample] = rank
    return [sample for sample, _ in sorted(seen.items(), key=lambda item: item[1])]


def _build_segments(rows, layout, missing):
    """Render one track unless a planned sample has no position."""
    row_by_sample = {row["sample"]: row for row in rows}
    segments = []
    current = []
    for sample in layout:
        if sample in missing:
            if current:
                segments.append(current)
                current = []
            continue
        if sample in row_by_sample:
            current.append(row_by_sample[sample])
    if current:
        segments.append(current)
    return segments


def build_snapshot(ledger):
    if ledger.watermark is None:
        raise PublicationBeforeWatermark("shift watermark has not been received")
    rows, excluded = visible_rows(ledger)
    layout = _sample_layout(ledger)
    missing = {item["sample"] for item in excluded}
    segments = _build_segments(rows, layout, missing)
    plan_positions = {sample: index for index, sample in enumerate(layout)}
    locators = []
    for segment_index, segment in enumerate(segments, 1):
        for index, row in enumerate(segment):
            locators.append(
                {
                    "sample": row["sample"],
                    "original_slot": plan_positions.get(row["sample"]),
                    "segment": segment_index,
                    "index_in_segment": index,
                    "when": row["time"],
                    "lon": _fmt(row["position"]["lon"]),
                    "lat": _fmt(row["position"]["lat"]),
                    "alt": _fmt(row["position"]["alt"]),
                    "time_revision": row["time_revision"],
                    "position_revision": row["position_revision"],
                    "concentration_revision": row["concentration_revision"],
                    "concentration": None if row["concentration"] is None else _fmt(row["concentration"]),
                }
            )
    for item in excluded:
        sample = item["sample"]
        conc = ledger._visible.get((sample, "concentration"))
        locators.append(
            {
                "sample": sample,
                "original_slot": plan_positions.get(sample),
                "segment": None,
                "index_in_segment": None,
                "when": None,
                "lon": None,
                "lat": None,
                "alt": None,
                "concentration": (
                    None
                    if conc is None or not conc.reported
                    else _fmt(conc.value)
                ),
                "concentration_revision": conc.revision if conc is not None else 0,
                "status": "missing_position",
                "reason": item["reason"],
            }
        )
    base = max((item["publication"] for item in ledger.publications), default=0)
    snapshot = {
        "publication": base + 1,
        "watermark": ledger.watermark,
        "layout": layout,
        "segments": segments,
        "locators": locators,
        "excluded": excluded,
    }
    snapshot["evidence_hash"] = sha256_json(
        {key: value for key, value in snapshot.items() if key != "evidence_hash"}
    )
    return snapshot


def _apply_track_arrays(track, schema_id, segment):
    """Attach arrays inside <gx:Track>, aligned one value per point."""
    from simplekml.schema import ExtendedData as _ED, SchemaData as _SD

    array_names = [
        ("original_sample", [row["sample"] for row in segment]),
        (
            "concentration",
            [
                "" if row["concentration"] is None else repr(float(row["concentration"]))
                for row in segment
            ],
        ),
        ("time_revision", [str(row["time_revision"]) for row in segment]),
        ("position_revision", [str(row["position_revision"]) for row in segment]),
        ("concentration_revision", [str(row["concentration_revision"]) for row in segment]),
    ]
    schema_data = _SD(schemaurl=schema_id)
    for name, values in array_names:
        schema_data.newgxsimplearraydata(name, values)
    extended = _ED()
    extended.schemadata = schema_data
    track._kml["ExtendedData"] = extended


def render_kml(snapshot, path):
    Kmlable._globalid = 0
    kml = simplekml.Kml(name="出厂巡检轨迹", open=1)
    schema = kml.newschema(name="track_arrays")
    schema.newgxsimplearrayfield(name="original_sample", type=Types.string, displayname="原采样号")
    schema.newgxsimplearrayfield(name="concentration", type=Types.float, displayname="浓度")
    schema.newgxsimplearrayfield(name="time_revision", type=Types.int, displayname="时刻修订")
    schema.newgxsimplearrayfield(name="position_revision", type=Types.int, displayname="位置修订")
    schema.newgxsimplearrayfield(name="concentration_revision", type=Types.int, displayname="浓度修订")

    sample_schema = kml.newschema(name="sample_records")
    sample_schema.newsimplefield(name="original_sample", type=Types.string, displayname="原采样号")
    sample_schema.newsimplefield(name="original_slot", type=Types.int, displayname="原序位")
    sample_schema.newsimplefield(name="segment", type=Types.int, displayname="所在段")
    sample_schema.newsimplefield(name="index_in_segment", type=Types.int, displayname="段内序号")
    sample_schema.newsimplefield(name="concentration", type=Types.float, displayname="浓度")
    sample_schema.newsimplefield(name="time_revision", type=Types.int, displayname="时刻修订")
    sample_schema.newsimplefield(name="position_revision", type=Types.int, displayname="位置修订")
    sample_schema.newsimplefield(name="concentration_revision", type=Types.int, displayname="浓度修订")
    sample_schema.newsimplefield(name="evidence_hash", type=Types.string, displayname="证据哈希")

    folder = kml.newfolder(name="轨迹段")
    for segment_index, segment in enumerate(snapshot["segments"], 1):
        track = folder.newgxtrack(
            name="段 {0}（{1} 点）".format(segment_index, len(segment)),
            altitudemode=AltitudeMode.clamptoground,
        )
        track.newwhen([row["time"] for row in segment])
        track.newgxcoord(
            [
                (
                    row["position"]["lon"],
                    row["position"]["lat"],
                    row["position"]["alt"],
                )
                for row in segment
            ]
        )
        _apply_track_arrays(track, schema.id, segment)

    points = kml.newfolder(name="原采样点")
    for locator in snapshot["locators"]:
        if locator.get("status") == "missing" or locator.get("lon") is None:
            continue
        placemark = points.newpoint(
            name="{0} / 段{1} #{2}".format(
                locator["sample"], locator["segment"], locator["index_in_segment"]
            ),
            coords=[(float(locator["lon"]), float(locator["lat"]), float(locator["alt"]))],
        )
        placemark.extendeddata.schemadata.schemaurl = sample_schema.id
        values = {
            "original_sample": locator["sample"],
            "original_slot": locator.get("original_slot", ""),
            "segment": locator["segment"],
            "index_in_segment": locator["index_in_segment"],
            "concentration": "" if locator.get("concentration") is None else locator["concentration"],
            "time_revision": locator["time_revision"],
            "position_revision": locator["position_revision"],
            "concentration_revision": locator["concentration_revision"],
            "evidence_hash": snapshot["evidence_hash"],
        }
        for name, value in values.items():
            placemark.extendeddata.schemadata.newsimpledata(name, value)

    if snapshot["excluded"]:
        excluded_folder = kml.newfolder(name="待核对（未入轨迹）")
        for item in snapshot["excluded"]:
            placemark = simplekml.Folder(name=item["sample"])
            placemark.description = "{0}；未写入任何轨迹点或数组".format(item["reason"])
            placemark._kml["ExtendedData"] = __import__("simplekml").ExtendedData()
            placemark._kml["ExtendedData"].newdata("status", "待核对")
            excluded_folder._features.append(placemark)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    kml.save(str(path), format=True)
    return path




def _write_text_atomic(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_csv(path, rows, fields):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    os.replace(tmp, path)


class Publisher:
    def __init__(self, ledger, output_dir=None):
        self.ledger = ledger
        self.output_dir = Path(output_dir) if output_dir else ledger.artifact_dir

    def artifact_paths(self, publication):
        return {
            "kml": self.output_dir / "shift-{0}.kml".format(publication),
            "locators": self.output_dir / "locators-{0}.csv".format(publication),
            "manifest": self.output_dir / "publish-{0}.json".format(publication),
        }

    def prepare(self):
        snapshot = build_snapshot(self.ledger)
        publication = snapshot["publication"]
        paths = self.artifact_paths(publication)
        return snapshot, paths

    def render(self, snapshot, paths):
        render_kml(snapshot, paths["kml"])
        _write_csv(
            paths["locators"],
            snapshot["locators"],
            [
                "sample",
                "original_slot",
                "segment",
                "index_in_segment",
                "when",
                "lon",
                "lat",
                "alt",
                "time_revision",
                "position_revision",
                "concentration_revision",
                "status",
            ],
        )
        manifest = {
            "publication": snapshot["publication"],
            "watermark": snapshot["watermark"],
            "evidence_hash": snapshot["evidence_hash"],
            "kml_sha256": sha256_bytes(paths["kml"].read_bytes()),
            "locators_sha256": sha256_bytes(paths["locators"].read_bytes()),
            "locators": snapshot["locators"],
            "segments": [
                {
                    "segment": index,
                    "samples": [row["sample"] for row in segment],
                    "point_count": len(segment),
                }
                for index, segment in enumerate(snapshot["segments"], 1)
            ],
            "excluded": snapshot["excluded"],
            "arrays": {
                "names": list(ARRAY_NAMES),
                "per_segment": {
                    str(index): len(segment)
                    for index, segment in enumerate(snapshot["segments"], 1)
                },
            },
        }
        _write_text_atomic(paths["manifest"], canonical_json(manifest))
        return manifest

    def publish(self, interrupt_after_render=None):
        snapshot, paths = self.prepare()
        if self.ledger.watermark is None:
            raise PublicationBeforeWatermark("shift watermark has not been received")
        publication = snapshot["publication"]
        intent = {"type": "publication_intent", "publication": publication, "snapshot": snapshot}
        self.ledger._append(intent)
        manifest = self.render(snapshot, paths)
        if interrupt_after_render is not None:
            interrupt_after_render(manifest)
        self.ledger._append(
            {
                "type": "publication_commit",
                "publication": {
                    "publication": publication,
                    "evidence_hash": snapshot["evidence_hash"],
                    "kml_sha256": manifest["kml_sha256"],
                    "locators_sha256": manifest["locators_sha256"],
                    "locators": snapshot["locators"],
                    "segments": manifest["segments"],
                    "excluded": snapshot["excluded"],
                    "artifacts": {key: str(value) for key, value in paths.items()},
                },
            }
        )
        return manifest

    def recover(self):
        pending = sorted(self.ledger._intents.values(), key=lambda event: int(event["publication"]))
        if not pending:
            return []
        recovered = []
        for intent in pending:
            snapshot = intent["snapshot"]
            paths = self.artifact_paths(int(snapshot["publication"]))
            manifest = self.render(snapshot, paths)
            ok = True
            existing = {
                "kml_sha256": sha256_bytes(paths["kml"].read_bytes()),
                "locators_sha256": sha256_bytes(paths["locators"].read_bytes()),
            }
            if existing["kml_sha256"] != manifest["kml_sha256"] or existing[
                "locators_sha256"
            ] != manifest["locators_sha256"]:
                ok = False
            self.ledger._append(
                {
                    "type": "publication_commit",
                    "publication": {
                        "publication": int(snapshot["publication"]),
                        "evidence_hash": snapshot["evidence_hash"],
                        "kml_sha256": manifest["kml_sha256"],
                        "locators_sha256": manifest["locators_sha256"],
                        "locators": snapshot["locators"],
                        "segments": manifest["segments"],
                        "excluded": snapshot["excluded"],
                        "recovered": ok,
                        "artifacts": {key: str(value) for key, value in paths.items()},
                    },
                }
            )
            recovered.append(manifest)
        return recovered


def lookup_locator(locators, sample=None, segment=None, index=None):
    matches = []
    for row in locators:
        if sample is not None and row.get("sample") != sample:
            continue
        if segment is not None and row.get("segment") != segment:
            continue
        if index is not None and row.get("index_in_segment") != index:
            continue
        matches.append(row)
    return matches


def write_locator_query(ledger, out_path):
    """Prove old-version lookups are immutable and version-scoped."""
    result = {"publications": [], "queries": []}
    for publication in ledger.publications:
        locators = publication["locators"]
        result["publications"].append(
            {
                "publication": publication["publication"],
                "evidence_hash": publication["evidence_hash"],
                "locator_count": len(locators),
                "locators": locators,
            }
        )
    for publication in ledger.publications:
        locators = publication["locators"]
        for sample in ("A", "B", "C", "D"):
            found = lookup_locator(locators, sample=sample)
            result["queries"].append(
                {
                    "publication": publication["publication"],
                    "query": {"sample": sample},
                    "matches": found,
                    "unique": len(found) == 1,
                }
            )
        result["queries"].append(
            {
                "publication": publication["publication"],
                "query": {"segment": 1, "index": 1},
                "matches": lookup_locator(locators, segment=1, index=1),
            }
        )
    _write_text_atomic(out_path, json.dumps(result, ensure_ascii=False, indent=2))
    return result
