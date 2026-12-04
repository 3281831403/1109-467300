"""Provenance-aware trusted mean reporting for historical usage over Whisper tiers.

The station keeps two layers for usage records:

* the fine layer stores measured original occurrences (second-granularity
  timestamps, a stable label per original record and the measured value); *
the old coarse Whisper archives only retain aggregated averages, which lose
  the sample counts needed to recompute a trustworthy mean.

Signed bucket corroboration documents (``BucketAttestation``) therefore register
the valid sample count and sum for each bucket keyed by the same original source
file, the bucket granularity (``secondsPerPoint``) and the actual bucket start
used by the storage alignment (``timestamp - timestamp % secondsPerPoint``).

Corrections (``Correction``) amend a signed register entry and must name the
exact attestation they revise.  A late occurrence carrying a label that may
already be inside a signed bucket register is held as an attribution miss until
an independent signed ``AttributionCertificate`` proves whether the base ledger
counted it.  Coarser hourly attestations may overlap the half-hour synthesis;
revision tags make overlaps and mixed-version combinations visible instead of
double counting.

The reporter never prorates a bucket aggregate across a window that cuts through
the bucket.  A query segment is precisely covered only when an exact evidence
cell covers the whole segment (a fully contained signed bucket batch, or
complete fine records inside the segment); every other segment is reported as
not precisely covered together with the missing records and the evidence that
exists for the enclosing bucket.

Whisper is used for the fine/coarse time-series storage and for tier selection:
ordinary ``whisper.fetch`` keeps its retention-based archive choice, while a
forced ``archiveToSelect`` is resolved with Whisper's own
``parseRetentionDef`` and the selected archive's ``secondsPerPoint`` is the
bucket alignment convention used here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

try:  # Whisper is the host repository module; the engine also works without it.
    import whisper as _whisper
except Exception:  # pragma: no cover - import guard for standalone use
    _whisper = None


SECOND = 1
MINUTE = 60
HALF_HOUR = 30 * MINUTE
HOUR = 60 * MINUTE

DEFAULT_SIGNING_KEY = "gsb1109-personal-59498-demo-key"

ATTRIBUTION_PENDING = "pending_attribution"
ATTRIBUTION_ADMITTED = "admitted_additional"
ATTRIBUTION_DEDUPED = "deduped_already_counted"


class UsageReconcileError(Exception):
    """Base class for reconciliation errors."""


class InvalidSignature(UsageReconcileError):
    """A signed evidence document failed signature verification."""


class EvidenceNotFound(UsageReconcileError):
    """A correction or certificate references evidence that is absent."""


class InvalidWindow(UsageReconcileError):
    """A query window is invalid."""


def align_bucket(timestamp: int, seconds_per_point: int) -> int:
    """Return the actual stored bucket start for a timestamp and step."""
    if seconds_per_point <= 0:
        raise ValueError("seconds_per_point must be positive")
    return int(timestamp) - (int(timestamp) % int(seconds_per_point))


def parse_granularity(value: Any) -> Optional[int]:
    """Resolve a tier expression to seconds using Whisper's own convention.

    Accepts an integer number of seconds or a retention-style string such as
    ``"30m"`` / ``"1h"`` / ``"1800"``.  When Whisper is importable the exact
    ``parseRetentionDef(str(value) + ":1")[0]`` path used by
    ``whisper.file_fetch(archiveToSelect=...)`` is reused.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip()
    if _whisper is not None:
        try:
            return int(_whisper.parseRetentionDef(text + ":1")[0])
        except Exception:
            pass
    multipliers = {
        "s": 1,
        "sec": 1,
        "second": 1,
        "seconds": 1,
        "m": 60,
        "min": 60,
        "minute": 60,
        "minutes": 60,
        "h": 3600,
        "hour": 3600,
        "hours": 3600,
        "d": 86400,
        "day": 86400,
        "days": 86400,
    }
    if text.isdigit():
        return int(text)
    for suffix, multiplier in multipliers.items():
        if text.endswith(suffix):
            number = text[: -len(suffix)]
            if number.isdigit():
                return int(number) * multiplier
    raise ValueError("Invalid granularity: %r" % (value,))


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )


def sign_fields(fields: dict[str, Any], key: Optional[str] = None) -> str:
    payload = canonical_json(fields)
    if key:
        return hmac.new(key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def fmt_count_sum(total: Optional[float], count: int) -> str:
    if total is None:
        return "无精确合计"
    if float(total).is_integer():
        total_text = str(int(total))
    else:
        total_text = ("%.6f" % total).rstrip("0").rstrip(".")
    return "%s/%d" % (total_text, count)


def fmt_clock(timestamp: int, tz: Optional[timezone] = None) -> str:
    moment = datetime.fromtimestamp(int(timestamp), tz=tz or timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M:%S%z")


@dataclass(frozen=True)
class BucketKey:
    source_file: str
    seconds_per_point: int
    bucket_start: int

    @property
    def bucket_end(self) -> int:
        return self.bucket_start + self.seconds_per_point

    def interval(self) -> tuple[int, int]:
        return (self.bucket_start, self.bucket_end)

    def contains(self, timestamp: int) -> bool:
        return self.bucket_start <= int(timestamp) < self.bucket_end

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "seconds_per_point": self.seconds_per_point,
            "bucket_start": self.bucket_start,
        }


@dataclass
class Sample:
    """One original measured occurrence in the fine layer."""

    label: str
    source_file: str
    timestamp: int
    value: float
    sample_id: Optional[str] = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "source_file": self.source_file,
            "timestamp": int(self.timestamp),
            "value": float(self.value),
            "sample_id": self.sample_id,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Sample":
        return cls(
            label=data["label"],
            source_file=data["source_file"],
            timestamp=int(data["timestamp"]),
            value=float(data["value"]),
            sample_id=data.get("sample_id"),
            note=data.get("note", ""),
        )


@dataclass
class BucketAttestation:
    """Signed bucket corroboration: registered valid count and sum."""

    attestation_id: str
    source_file: str
    seconds_per_point: int
    bucket_start: int
    count: int
    total: float
    signed_by: str
    signature: Optional[str] = None
    version: str = "rev-1"
    issued_at: Optional[int] = None
    note: str = ""

    @property
    def key(self) -> BucketKey:
        return BucketKey(self.source_file, self.seconds_per_point, self.bucket_start)

    @property
    def bucket_end(self) -> int:
        return self.bucket_start + self.seconds_per_point

    def signed_fields(self) -> dict[str, Any]:
        return {
            "attestation_id": self.attestation_id,
            "source_file": self.source_file,
            "seconds_per_point": int(self.seconds_per_point),
            "bucket_start": int(self.bucket_start),
            "count": int(self.count),
            "total": float(self.total),
            "signed_by": self.signed_by,
            "version": self.version,
            "issued_at": self.issued_at,
            "note": self.note,
        }

    def sign(self, key: Optional[str] = None) -> "BucketAttestation":
        self.signature = sign_fields(self.signed_fields(), key)
        return self

    def verify(self, key: Optional[str] = None) -> bool:
        if not self.signature:
            return False
        expected = sign_fields(self.signed_fields(), key)
        return hmac.compare_digest(expected, self.signature)

    def to_dict(self) -> dict[str, Any]:
        data = self.signed_fields()
        data["signature"] = self.signature
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BucketAttestation":
        return cls(
            attestation_id=data["attestation_id"],
            source_file=data["source_file"],
            seconds_per_point=int(data["seconds_per_point"]),
            bucket_start=int(data["bucket_start"]),
            count=int(data["count"]),
            total=float(data["total"]),
            signed_by=data["signed_by"],
            signature=data.get("signature"),
            version=data.get("version", "rev-1"),
            issued_at=data.get("issued_at"),
            note=data.get("note", ""),
        )


@dataclass
class Correction:
    """Signed correction of one entry inside a previously signed bucket."""

    correction_id: str
    source_file: str
    seconds_per_point: int
    bucket_start: int
    base_attestation_id: str
    old_value: float
    new_value: float
    signed_by: str
    signature: Optional[str] = None
    target_label: Optional[str] = None
    count_delta: int = 0
    version: str = "rev-2"
    issued_at: Optional[int] = None
    reason: str = ""

    @property
    def delta(self) -> float:
        return float(self.new_value) - float(self.old_value)

    def signed_fields(self) -> dict[str, Any]:
        return {
            "correction_id": self.correction_id,
            "source_file": self.source_file,
            "seconds_per_point": int(self.seconds_per_point),
            "bucket_start": int(self.bucket_start),
            "base_attestation_id": self.base_attestation_id,
            "target_label": self.target_label,
            "old_value": float(self.old_value),
            "new_value": float(self.new_value),
            "count_delta": int(self.count_delta),
            "signed_by": self.signed_by,
            "version": self.version,
            "issued_at": self.issued_at,
            "reason": self.reason,
        }

    def sign(self, key: Optional[str] = None) -> "Correction":
        self.signature = sign_fields(self.signed_fields(), key)
        return self

    def verify(self, key: Optional[str] = None) -> bool:
        if not self.signature:
            return False
        expected = sign_fields(self.signed_fields(), key)
        return hmac.compare_digest(expected, self.signature)

    def to_dict(self) -> dict[str, Any]:
        data = self.signed_fields()
        data["signature"] = self.signature
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Correction":
        return cls(
            correction_id=data["correction_id"],
            source_file=data["source_file"],
            seconds_per_point=int(data["seconds_per_point"]),
            bucket_start=int(data["bucket_start"]),
            base_attestation_id=data["base_attestation_id"],
            old_value=float(data["old_value"]),
            new_value=float(data["new_value"]),
            signed_by=data["signed_by"],
            signature=data.get("signature"),
            target_label=data.get("target_label"),
            count_delta=int(data.get("count_delta", 0)),
            version=data.get("version", "rev-2"),
            issued_at=data.get("issued_at"),
            reason=data.get("reason", ""),
        )


@dataclass
class AttributionCertificate:
    """Independent signed proof for a late labeled occurrence."""

    certificate_id: str
    label: str
    source_file: str
    seconds_per_point: int
    bucket_start: int
    timestamp: int
    base_ledger_counted: bool
    signed_by: str
    signature: Optional[str] = None
    version: str = "rev-4"
    issued_at: Optional[int] = None
    note: str = ""

    def signed_fields(self) -> dict[str, Any]:
        return {
            "certificate_id": self.certificate_id,
            "label": self.label,
            "source_file": self.source_file,
            "seconds_per_point": int(self.seconds_per_point),
            "bucket_start": int(self.bucket_start),
            "timestamp": int(self.timestamp),
            "base_ledger_counted": bool(self.base_ledger_counted),
            "signed_by": self.signed_by,
            "version": self.version,
            "issued_at": self.issued_at,
            "note": self.note,
        }

    def sign(self, key: Optional[str] = None) -> "AttributionCertificate":
        self.signature = sign_fields(self.signed_fields(), key)
        return self

    def verify(self, key: Optional[str] = None) -> bool:
        if not self.signature:
            return False
        expected = sign_fields(self.signed_fields(), key)
        return hmac.compare_digest(expected, self.signature)

    def to_dict(self) -> dict[str, Any]:
        data = self.signed_fields()
        data["signature"] = self.signature
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AttributionCertificate":
        return cls(
            certificate_id=data["certificate_id"],
            label=data["label"],
            source_file=data["source_file"],
            seconds_per_point=int(data["seconds_per_point"]),
            bucket_start=int(data["bucket_start"]),
            timestamp=int(data["timestamp"]),
            base_ledger_counted=bool(data["base_ledger_counted"]),
            signed_by=data["signed_by"],
            signature=data.get("signature"),
            version=data.get("version", "rev-4"),
            issued_at=data.get("issued_at"),
            note=data.get("note", ""),
        )


@dataclass
class LostFineBlock:
    """Registry entry for original fine records that were lost."""

    loss_id: str
    source_file: str
    bucket_step: int
    bucket_start: int
    fine_granularity: int = SECOND
    expected_count: Optional[int] = None
    corroborated_by: Optional[str] = None
    reason: str = ""
    reported_at: Optional[int] = None

    @property
    def bucket_end(self) -> int:
        return self.bucket_start + self.bucket_step

    def to_dict(self) -> dict[str, Any]:
        return {
            "loss_id": self.loss_id,
            "source_file": self.source_file,
            "bucket_step": int(self.bucket_step),
            "bucket_start": int(self.bucket_start),
            "fine_granularity": int(self.fine_granularity),
            "expected_count": self.expected_count,
            "corroborated_by": self.corroborated_by,
            "reason": self.reason,
            "reported_at": self.reported_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LostFineBlock":
        return cls(
            loss_id=data["loss_id"],
            source_file=data["source_file"],
            bucket_step=int(data["bucket_step"]),
            bucket_start=int(data["bucket_start"]),
            fine_granularity=int(data.get("fine_granularity", SECOND)),
            expected_count=data.get("expected_count"),
            corroborated_by=data.get("corroborated_by"),
            reason=data.get("reason", ""),
            reported_at=data.get("reported_at"),
        )


@dataclass
class JournalEntry:
    seq: int
    revision: int
    kind: str
    obj: Any


class EvidenceLedger:
    """Append-only, revision-pinned registry of all evidence layers."""

    def __init__(
        self, signing_key: Optional[str] = DEFAULT_SIGNING_KEY, verify_on_ingest: bool = True
    ):
        self.signing_key = signing_key
        self.verify_on_ingest = verify_on_ingest
        self.journal: list[JournalEntry] = []
        self._seq = 0

    def _append(self, kind: str, obj: Any, revision: Optional[int] = None) -> Any:
        self._seq += 1
        seq = self._seq
        if revision is None:
            revision = seq
        if self.verify_on_ingest and hasattr(obj, "verify"):
            if getattr(obj, "signature", None):
                if not obj.verify(self.signing_key):
                    raise InvalidSignature(
                        "Signature verification failed for %s %s"
                        % (
                            kind,
                            getattr(
                                obj,
                                "attestation_id",
                                getattr(obj, "correction_id", getattr(obj, "certificate_id", "?")),
                            ),
                        )
                    )
        self.journal.append(JournalEntry(seq=seq, revision=int(revision), kind=kind, obj=obj))
        return obj

    def add_sample(self, sample: Sample, revision: Optional[int] = None) -> Sample:
        return self._append("sample", sample, revision)

    def add_attestation(
        self, attestation: BucketAttestation, revision: Optional[int] = None
    ) -> BucketAttestation:
        return self._append("attestation", attestation, revision)

    def add_correction(self, correction: Correction, revision: Optional[int] = None) -> Correction:
        base_ids = {e.obj.attestation_id for e in self.journal if e.kind == "attestation"}
        if correction.base_attestation_id not in base_ids:
            raise EvidenceNotFound(
                "Correction %s references unknown attestation %s"
                % (correction.correction_id, correction.base_attestation_id)
            )
        return self._append("correction", correction, revision)

    def add_certificate(
        self, certificate: AttributionCertificate, revision: Optional[int] = None
    ) -> AttributionCertificate:
        return self._append("certificate", certificate, revision)

    def add_loss(self, loss: LostFineBlock, revision: Optional[int] = None) -> LostFineBlock:
        return self._append("loss", loss, revision)

    def view(self, revision: Optional[int] = None) -> "LedgerView":
        if revision is None:
            entries = list(self.journal)
            pinned = max((e.revision for e in self.journal), default=0)
        else:
            entries = [e for e in self.journal if e.revision <= int(revision)]
            pinned = int(revision)
        return LedgerView(entries, pinned)

    def revision_of(self, obj: Any) -> Optional[int]:
        for entry in self.journal:
            if entry.obj is obj:
                return entry.revision
        return None

    def manifest(self) -> dict[str, Any]:
        data: dict[str, Any] = {"signing_key": self.signing_key, "records": []}
        for entry in self.journal:
            record = {"kind": entry.kind, "revision": entry.revision, "record": entry.obj.to_dict()}
            data["records"].append(record)
        return data

    @classmethod
    def from_manifest(
        cls, manifest: dict[str, Any], verify_on_ingest: bool = True
    ) -> "EvidenceLedger":
        ledger = cls(signing_key=manifest.get("signing_key"), verify_on_ingest=verify_on_ingest)
        factories = {
            "sample": Sample.from_dict,
            "attestation": BucketAttestation.from_dict,
            "correction": Correction.from_dict,
            "certificate": AttributionCertificate.from_dict,
            "loss": LostFineBlock.from_dict,
        }
        for item in manifest.get("records", []):
            kind = item["kind"]
            obj = factories[kind](item["record"])
            revision = item.get("revision")
            if kind == "sample":
                ledger.add_sample(obj, revision)
            elif kind == "attestation":
                ledger.add_attestation(obj, revision)
            elif kind == "correction":
                ledger.add_correction(obj, revision)
            elif kind == "certificate":
                ledger.add_certificate(obj, revision)
            elif kind == "loss":
                ledger.add_loss(obj, revision)
        return ledger


class LedgerView:
    def __init__(self, entries: list[JournalEntry], revision: int):
        self.entries = entries
        self.revision = revision

    def of_kind(self, kind: str) -> list[Any]:
        return [e.obj for e in self.entries if e.kind == kind]

    def revision_of(self, obj: Any) -> int:
        for entry in self.entries:
            if entry.obj is obj:
                return entry.revision
        return 0


class FineSource:
    """Protocol for a fine-layer reader (e.g. a Whisper-backed source)."""

    def fetch_samples(self, start: int, end: int) -> list[Sample]:  # pragma: no cover
        raise NotImplementedError


class InMemoryFineSource(FineSource):
    def __init__(self, samples: Iterable[Sample] = ()):
        self.samples = list(samples)
        self.fetch_calls = 0

    def fetch_samples(self, start: int, end: int) -> list[Sample]:
        self.fetch_calls += 1
        return [s for s in self.samples if start <= int(s.timestamp) < end]


class WhisperFineSource(FineSource):
    """Read fine occurrences from a real Whisper file through ordinary fetch.

    Tier selection is left to Whisper when ``archive_to_select`` is None
    (retention-based normal fetch); passing a granularity forces the matching
    archive exactly as ``whisper.file_fetch(archiveToSelect=...)`` does.
    Returned slots are mapped back to their actual stored bucket keys using the
    returned ``timeInfo`` grid (``timeInfo[0] + index * step``).
    """

    def __init__(
        self,
        path: str,
        source_file: Optional[str] = None,
        now: Optional[int] = None,
        label_for: Optional[Callable[[int, float, int], Optional[str]]] = None,
    ):
        if _whisper is None:
            raise UsageReconcileError("whisper module is not available")
        self.path = path
        self.source_file = source_file or os.path.basename(path)
        self.now = now
        self.label_for = label_for
        self.fetch_calls = 0
        self.cache_hits = 0
        self._cache: dict[tuple[int, int, Optional[int]], list[Sample]] = {}

    def selected_archive(
        self, start: int, end: int, archive_to_select: Any = None
    ) -> dict[str, Any]:
        info = _whisper.info(self.path)
        if info is None:
            raise UsageReconcileError("Cannot read whisper header: %s" % self.path)
        now = int(self.now if self.now is not None else _whisper.time.time())
        from_time = int(start)
        oldest_time = now - info["maxRetention"]
        if from_time < oldest_time:
            from_time = oldest_time
        forced = parse_granularity(archive_to_select)
        archive = None
        for candidate in info["archives"]:
            if forced is not None:
                if candidate["secondsPerPoint"] == forced:
                    archive = candidate
                    break
                archive = None
            else:
                if candidate["retention"] >= now - from_time:
                    archive = candidate
                    break
        if forced is not None and archive is None:
            raise ValueError("Invalid granularity: %s" % (archive_to_select))
        if archive is None:
            raise UsageReconcileError("No archive covers %s..%s" % (start, end))
        return archive

    def fetch_samples(self, start: int, end: int, archive_to_select: Any = None) -> list[Sample]:
        key = (int(start), int(end), parse_granularity(archive_to_select))
        if key in self._cache:
            self.cache_hits += 1
            return list(self._cache[key])
        self.fetch_calls += 1
        selected = self.selected_archive(start, end, archive_to_select)
        step = int(selected["secondsPerPoint"])
        # Whisper's fetch grid labels slots one step past an aligned fromTime;
        # read one extra step on the left so a record stored at the window's
        # actual bucket start is not skipped, then filter back to the exact W.
        fetch_from = int(start) - step
        fetch_granularity = archive_to_select if archive_to_select is not None else step
        result = _whisper.fetch(
            self.path, fetch_from, int(end), now=self.now, archiveToSelect=fetch_granularity
        )
        samples: list[Sample] = []
        if result is not None:
            (grid_start, _grid_end, step), values = result
            for index, value in enumerate(values):
                if value is None:
                    continue
                point_key = int(grid_start) + index * int(step)
                if not (int(start) <= point_key < int(end)):
                    continue
                label = None
                if self.label_for is not None:
                    label = self.label_for(point_key, float(value), index)
                if label is None:
                    label = "wsp:%d" % point_key
                samples.append(
                    Sample(
                        label=str(label),
                        source_file=self.source_file,
                        timestamp=point_key,
                        value=float(value),
                    )
                )
        self._cache[key] = samples
        return list(samples)


@dataclass
class ResolvedBatch:
    attestation: BucketAttestation
    total: float
    count: int
    chain_ids: list[str] = field(default_factory=list)
    chain_revisions: list[int] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    correction_outcomes: list[tuple[Correction, float, int]] = field(default_factory=list)
    admitted: list[tuple[AttributionCertificate, Sample]] = field(default_factory=list)
    deduped: list[AttributionCertificate] = field(default_factory=list)
    pending_labels: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def key(self) -> BucketKey:
        return self.attestation.key

    @property
    def interval(self) -> tuple[int, int]:
        return self.attestation.key.interval()

    @property
    def latest_revision(self) -> int:
        return max(self.chain_revisions or [0])


@dataclass
class PreciseSegment:
    start: int
    end: int
    total: float
    count: int
    kind: str
    step: Optional[int]
    key: Optional[BucketKey]
    evidence_ids: list[str]
    revisions: list[int]
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "total": self.total,
            "count": self.count,
            "mean": (self.total / self.count) if self.count else None,
            "kind": self.kind,
            "seconds_per_point": self.step,
            "bucket_key": self.key.to_dict() if self.key else None,
            "evidence_ids": self.evidence_ids,
            "revisions": self.revisions,
            "detail": self.detail,
        }


@dataclass
class UncoveredSegment:
    start: int
    end: int
    reason: str
    step: Optional[int] = None
    coarse_reference: Optional[dict[str, Any]] = None
    known_records: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "reason": self.reason,
            "seconds_per_point": self.step,
            "coarse_reference": self.coarse_reference,
            "known_records": self.known_records,
        }


@dataclass
class UsageReport:
    start: int
    end: int
    tier: Optional[int]
    revision: Optional[int]
    precise_segments: list[PreciseSegment]
    uncovered_segments: list[UncoveredSegment]
    missing_records: list[dict[str, Any]]
    pending_attributions: list[dict[str, Any]]
    corrections_applied: list[dict[str, Any]]
    evidence_used: list[dict[str, Any]]
    notes: list[str]
    overlaps: list[dict[str, Any]] = field(default_factory=list)
    version_warnings: list[dict[str, Any]] = field(default_factory=list)
    cross_checks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_sum(self) -> Optional[float]:
        if not self.precise_segments:
            return None
        return sum(seg.total for seg in self.precise_segments)

    @property
    def total_count(self) -> int:
        return sum(seg.count for seg in self.precise_segments)

    @property
    def mean(self) -> Optional[float]:
        count = self.total_count
        if not count or self.total_sum is None:
            return None
        return self.total_sum / count

    @property
    def fully_precise(self) -> bool:
        return not self.uncovered_segments and bool(self.precise_segments)

    @property
    def covered_seconds(self) -> int:
        return sum(seg.end - seg.start for seg in self.precise_segments)

    @property
    def window_seconds(self) -> int:
        return self.end - self.start

    @property
    def coverage_fraction(self) -> float:
        span = self.window_seconds
        return (self.covered_seconds / span) if span else 1.0

    def totals_text(self) -> str:
        return fmt_count_sum(self.total_sum, self.total_count)

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": {"start": self.start, "end": self.end},
            "tier_seconds_per_point": self.tier,
            "revision": self.revision,
            "total_sum": self.total_sum,
            "total_count": self.total_count,
            "mean": self.mean,
            "totals": self.totals_text(),
            "fully_precise": self.fully_precise,
            "coverage_fraction": self.coverage_fraction,
            "covered_seconds": self.covered_seconds,
            "window_seconds": self.window_seconds,
            "precise_segments": [s.to_dict() for s in self.precise_segments],
            "uncovered_segments": [s.to_dict() for s in self.uncovered_segments],
            "missing_records": self.missing_records,
            "pending_attributions": self.pending_attributions,
            "corrections_applied": self.corrections_applied,
            "evidence_used": self.evidence_used,
            "overlaps": self.overlaps,
            "version_warnings": self.version_warnings,
            "cross_checks": self.cross_checks,
            "notes": self.notes,
        }

    def format_text(self, tz: Optional[timezone] = None) -> str:
        tz = tz or timezone(timedelta(hours=8))
        lines: list[str] = []
        lines.append(
            "查询窗口 %s ~ %s（%d 秒）"
            % (fmt_clock(self.start, tz), fmt_clock(self.end, tz), self.window_seconds)
        )
        lines.append(
            "选档 secondsPerPoint=%s；归档版本 revision=%s；时间覆盖 %.0f%%"
            % (
                self.tier,
                self.revision if self.revision is not None else "latest",
                100.0 * self.coverage_fraction,
            )
        )
        if self.total_sum is None:
            lines.append("可信精确合计：无可核精确均值（精确样本 0 条）")
        else:
            lines.append(
                "可信精确合计：%s；均值=%.6f（sum/count）"
                % (self.totals_text(), self.mean if self.mean is not None else 0.0)
            )
        for seg in self.precise_segments:
            lines.append(
                "  [精确覆盖] %s ~ %s  %s (%s) 证据=%s"
                % (
                    fmt_clock(seg.start, tz)[11:19],
                    fmt_clock(seg.end, tz)[11:19],
                    fmt_count_sum(seg.total, seg.count),
                    seg.detail or seg.kind,
                    ",".join(seg.evidence_ids),
                )
            )
        for seg in self.uncovered_segments:
            lines.append(
                "  [未能精确覆盖] %s ~ %s：%s"
                % (fmt_clock(seg.start, tz)[11:19], fmt_clock(seg.end, tz)[11:19], seg.reason)
            )
            if seg.coarse_reference:
                ref = seg.coarse_reference
                lines.append(
                    "      整桶旁证参考（禁止按比例截取）：%s 桶 %s，签证 %s = %s，桶均值 %s"
                    % (
                        ref.get("seconds_per_point"),
                        fmt_clock(ref["bucket_start"], tz)[11:16],
                        ref.get("attestation_id"),
                        fmt_count_sum(ref.get("total"), ref.get("count", 0)),
                        ref.get("mean"),
                    )
                )
        for item in self.corrections_applied:
            lines.append(
                "  [更正采用证据] %s：依据底证 %s（%s 签），%s 的一笔 %s→%s（delta=%s），修订后桶 %s"
                % (
                    item["correction_id"],
                    item["base_attestation_id"],
                    item["signed_by"],
                    item.get("target_label") or "原记录",
                    item["old_value"],
                    item["new_value"],
                    item["delta"],
                    fmt_count_sum(item["result_total"], item["result_count"]),
                )
            )
        for item in self.pending_attributions:
            lines.append(
                "  [缺归属] 标签 %s @ %s 值 %s：%s"
                % (
                    item["label"],
                    fmt_clock(item["timestamp"], tz)[11:19],
                    item["value"],
                    item["reason"],
                )
            )
        for item in self.missing_records:
            lines.append(
                "  [缺原记录] %s：%s 粒度桶 %s 细记录佚失（应有 %s 条，旁证 %s）%s"
                % (
                    item["loss_id"],
                    item["source_file"],
                    fmt_clock(item["bucket_start"], tz)[11:16],
                    item.get("expected_count"),
                    item.get("corroborated_by"),
                    item.get("reason", ""),
                )
            )
        for warning in self.version_warnings:
            lines.append("  [版本混用] %s" % warning["message"])
        for check in self.cross_checks:
            lines.append(
                "  [旁证核对] %s：粗档 %s=%s；其修订版本下合成=%s；当前合成=%s；%s"
                % (
                    check["evidence_id"],
                    check["seconds_per_point"],
                    fmt_count_sum(check["coarse_total"], check["coarse_count"]),
                    check["synthesis_at_evidence_revision"],
                    self.totals_text(),
                    "与该版本一致" if check["matches_at_its_revision"] else "不一致",
                )
            )
        for note in self.notes:
            lines.append("  [说明] %s" % note)
        return "\n".join(lines)


class Reconciler:
    """Combine signed bucket evidence, fine records, corrections and proofs."""

    def __init__(
        self,
        ledger: Optional[EvidenceLedger] = None,
        samples: Iterable[Sample] = (),
        fine_source: Optional[FineSource] = None,
        source_file: Optional[str] = None,
    ):
        self.ledger = ledger or EvidenceLedger()
        self._direct_samples = list(samples)
        self.fine_source = fine_source
        self.source_file = source_file

    def report(
        self, start: int, end: int, tier: Optional[Any] = None, revision: Optional[int] = None
    ) -> UsageReport:
        start = int(start)
        end = int(end)
        if start > end:
            raise InvalidWindow("from %s is after until %s" % (start, end))
        view = self.ledger.view(revision)
        tier_seconds = parse_granularity(tier)
        if tier_seconds is None:
            steps = [
                a.seconds_per_point
                for a in view.of_kind("attestation")
                if self._source_matches(a.source_file)
            ]
            tier_seconds = min(steps) if steps else SECOND
        samples = self._gather_samples(view, start, end)
        batches = self._resolve_all_batches(view, samples)
        primary: dict[BucketKey, ResolvedBatch] = {}
        for batch in batches:
            if batch.key.seconds_per_point != tier_seconds:
                continue
            existing = primary.get(batch.key)
            if existing is None or batch.chain_revisions[0] >= existing.chain_revisions[0]:
                primary[batch.key] = batch
        core = self._build_segments(start, end, tier_seconds, view, samples, primary, batches)
        report = UsageReport(
            start=start,
            end=end,
            tier=tier_seconds,
            revision=view.revision if revision is not None else None,
            **core,
        )
        self._annotate_cross_evidence(report, view, tier_seconds, batches)
        return report

    def _source_matches(self, source_file: str) -> bool:
        return self.source_file is None or source_file == self.source_file

    def _gather_samples(self, view: LedgerView, start: int, end: int) -> list[Sample]:
        samples = [s for s in view.of_kind("sample")]
        samples.extend(self._direct_samples)
        if self.fine_source is not None:
            samples.extend(self.fine_source.fetch_samples(start, end))
        filtered = [
            s
            for s in samples
            if self._source_matches(s.source_file) and start <= int(s.timestamp) < end
        ]
        seen: set[tuple[Any, ...]] = set()
        unique: list[Sample] = []
        for sample in filtered:
            identity = (
                sample.source_file,
                sample.label,
                int(sample.timestamp),
                float(sample.value),
            )
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(sample)
        return unique

    def _resolve_all_batches(self, view: LedgerView, samples: list[Sample]) -> list[ResolvedBatch]:
        corrections = view.of_kind("correction")
        certificates = view.of_kind("certificate")
        batches: list[ResolvedBatch] = []
        for attestation in view.of_kind("attestation"):
            if not self._source_matches(attestation.source_file):
                continue
            batch = ResolvedBatch(
                attestation=attestation,
                total=float(attestation.total),
                count=int(attestation.count),
                chain_ids=[attestation.attestation_id],
                chain_revisions=[view.revision_of(attestation)],
            )
            running_total = float(attestation.total)
            running_count = int(attestation.count)
            for correction in corrections:
                if correction.base_attestation_id != attestation.attestation_id:
                    continue
                if not (
                    correction.source_file == attestation.source_file and
                    correction.seconds_per_point == attestation.seconds_per_point and
                    correction.bucket_start == attestation.bucket_start
                ):
                    raise UsageReconcileError(
                        "Correction %s does not match bucket of base %s"
                        % (correction.correction_id, attestation.attestation_id)
                    )
                running_total += correction.delta
                running_count += int(correction.count_delta)
                batch.total = running_total
                batch.count = running_count
                batch.corrections.append(correction)
                batch.correction_outcomes.append((correction, running_total, running_count))
                batch.chain_ids.append(correction.correction_id)
                batch.chain_revisions.append(view.revision_of(correction))
            bucket_samples = [
                s
                for s in samples
                if s.source_file == attestation.source_file and
                align_bucket(s.timestamp, attestation.seconds_per_point) ==
                attestation.bucket_start
            ]
            resolved_labels: set[str] = set()
            for certificate in certificates:
                if not (
                    certificate.source_file == attestation.source_file and
                    certificate.seconds_per_point == attestation.seconds_per_point and
                    certificate.bucket_start == attestation.bucket_start
                ):
                    continue
                matched = [s for s in bucket_samples if s.label == certificate.label]
                if certificate.base_ledger_counted:
                    batch.deduped.append(certificate)
                    resolved_labels.add(certificate.label)
                    if not matched:
                        batch.notes.append(
                            "签单 %s 判定标签 %s 已在底账计数，但细层未读到同标签记录"
                            % (certificate.certificate_id, certificate.label)
                        )
                    continue
                sample = matched[0] if matched else None
                if sample is None:
                    batch.notes.append(
                        "签单 %s 证明标签 %s 原未计，但当前细层找不到该读数"
                        % (certificate.certificate_id, certificate.label)
                    )
                    continue
                batch.total += float(sample.value)
                batch.count += 1
                batch.admitted.append((certificate, sample))
                batch.chain_ids.append(certificate.certificate_id)
                batch.chain_revisions.append(view.revision_of(certificate))
                resolved_labels.add(certificate.label)
            for sample in bucket_samples:
                if sample.label in resolved_labels:
                    continue
                cert_for_label = [
                    c
                    for c in certificates
                    if c.label == sample.label and c.source_file == attestation.source_file
                ]
                if cert_for_label:
                    continue
                batch.pending_labels.append(
                    {
                        "label": sample.label,
                        "source_file": sample.source_file,
                        "timestamp": int(sample.timestamp),
                        "value": float(sample.value),
                        "seconds_per_point": attestation.seconds_per_point,
                        "bucket_start": attestation.bucket_start,
                        "reason": (
                            "标签 %s 的原发生已写入细层，但其是否已包含在签证 %s "
                            "登记的 %d 条有效样本中无法证明；前半细记录已佚失，"
                            "同一标签不能既加新读数又确定扣旧"
                            % (sample.label, attestation.attestation_id, attestation.count)
                        ),
                    }
                )
            batches.append(batch)
        return batches

    def _build_segments(
        self,
        start: int,
        end: int,
        tier: int,
        view: LedgerView,
        samples: list[Sample],
        primary: dict[BucketKey, ResolvedBatch],
        all_batches: list[ResolvedBatch],
    ) -> dict[str, Any]:
        precise: list[PreciseSegment] = []
        uncovered: list[UncoveredSegment] = []
        missing: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        applied: list[dict[str, Any]] = []
        evidence: dict[str, dict[str, Any]] = {}
        notes: list[str] = []

        losses = [loss for loss in view.of_kind("loss") if self._source_matches(loss.source_file)]
        for loss in losses:
            if loss.bucket_start < end and loss.bucket_end > start:
                missing.append(loss.to_dict())
                evidence[loss.loss_id] = {
                    "id": loss.loss_id,
                    "kind": "lost_fine_block",
                    "role": "missing_records",
                    "signed_by": None,
                    "revision": view.revision_of(loss),
                }

        def remember(
            obj_id: str,
            kind: str,
            role: str,
            signed_by: Optional[str] = None,
            revision: Optional[int] = None,
        ) -> None:
            evidence.setdefault(
                obj_id,
                {
                    "id": obj_id,
                    "kind": kind,
                    "role": role,
                    "signed_by": signed_by,
                    "revision": revision,
                },
            )

        first_grid = align_bucket(start, tier)
        cursor = first_grid
        while cursor < end:
            grid_start = cursor
            grid_end = cursor + tier
            seg_start = max(start, grid_start)
            seg_end = min(end, grid_end)
            whole_bucket = seg_start == grid_start and seg_end == grid_end
            key = BucketKey(
                self.source_file or _source_from(samples, all_batches), tier, grid_start
            )
            batch = primary.get(key)
            if batch is not None:
                att = batch.attestation
                remember(
                    att.attestation_id,
                    "bucket_attestation",
                    "base_bucket_evidence",
                    att.signed_by,
                    view.revision_of(att),
                )
                for correction, result_total, result_count in batch.correction_outcomes:
                    remember(
                        correction.correction_id,
                        "correction",
                        "correction_evidence",
                        correction.signed_by,
                        view.revision_of(correction),
                    )
                    applied.append(
                        {
                            "correction_id": correction.correction_id,
                            "base_attestation_id": correction.base_attestation_id,
                            "signed_by": correction.signed_by,
                            "target_label": correction.target_label,
                            "old_value": correction.old_value,
                            "new_value": correction.new_value,
                            "delta": correction.delta,
                            "bucket_start": correction.bucket_start,
                            "seconds_per_point": correction.seconds_per_point,
                            "result_total": result_total,
                            "result_count": result_count,
                            "revision": view.revision_of(correction),
                        }
                    )
                for certificate, sample in batch.admitted:
                    remember(
                        certificate.certificate_id,
                        "attribution_certificate",
                        "admission_proof",
                        certificate.signed_by,
                        view.revision_of(certificate),
                    )
                    remember(
                        sample.sample_id or sample.label,
                        "fine_sample",
                        "admitted_late_record",
                        None,
                        None,
                    )
                for certificate in batch.deduped:
                    remember(
                        certificate.certificate_id,
                        "attribution_certificate",
                        "dedup_proof",
                        certificate.signed_by,
                        view.revision_of(certificate),
                    )
                for item in batch.pending_labels:
                    pending.append(item)
                    remember(item["label"], "fine_sample", "unattributed_occurrence", None, None)
                for note in batch.notes:
                    notes.append(note)
                if whole_bucket:
                    precise.append(
                        PreciseSegment(
                            start=grid_start,
                            end=grid_end,
                            total=batch.total,
                            count=batch.count,
                            kind="signed_bucket_batch",
                            step=tier,
                            key=key,
                            evidence_ids=list(batch.chain_ids),
                            revisions=list(batch.chain_revisions),
                            detail="签证 %s%s"
                            % (
                                att.attestation_id,
                                ("+%d 更正" % len(batch.corrections)) if batch.corrections else "",
                            ),
                        )
                    )
                else:
                    uncovered.append(
                        UncoveredSegment(
                            start=seg_start,
                            end=seg_end,
                            reason=(
                                "窗口切穿 %ds 桶 [%d,%d)：该桶只有整桶签证 %s=%s，"
                                "缺少子窗内的秒级原记录，不能按桶均值/比例截取"
                                % (
                                    tier,
                                    grid_start,
                                    grid_end,
                                    att.attestation_id,
                                    fmt_count_sum(att.total, att.count),
                                )
                            ),
                            step=tier,
                            coarse_reference={
                                "attestation_id": att.attestation_id,
                                "seconds_per_point": tier,
                                "bucket_start": grid_start,
                                "count": att.count,
                                "total": att.total,
                                "mean": att.total / att.count if att.count else None,
                                "version": att.version,
                            },
                            known_records=[
                                {
                                    "label": item["label"],
                                    "timestamp": item["timestamp"],
                                    "value": item["value"],
                                    "attribution": ATTRIBUTION_PENDING,
                                }
                                for item in batch.pending_labels
                                if seg_start <= item["timestamp"] < seg_end
                            ],
                        )
                    )
            else:
                bucket_samples = [
                    s for s in samples if align_bucket(s.timestamp, tier) == grid_start
                ]
                in_segment = [s for s in bucket_samples if seg_start <= s.timestamp < seg_end]
                loss_here = next(
                    (
                        loss
                        for loss in losses
                        if loss.bucket_step == tier and loss.bucket_start == grid_start
                    ),
                    None,
                )
                if in_segment and loss_here is None:
                    total = sum(float(s.value) for s in in_segment)
                    ids = [s.sample_id or s.label for s in in_segment]
                    for sample in in_segment:
                        remember(
                            sample.sample_id or sample.label,
                            "fine_sample",
                            "measured_original",
                            None,
                            None,
                        )
                    if whole_bucket:
                        precise.append(
                            PreciseSegment(
                                start=grid_start,
                                end=grid_end,
                                total=total,
                                count=len(in_segment),
                                kind="fine_records",
                                step=tier,
                                key=key,
                                evidence_ids=ids,
                                revisions=[],
                                detail="细层实测 %d 条" % len(in_segment),
                            )
                        )
                    else:
                        precise.append(
                            PreciseSegment(
                                start=seg_start,
                                end=seg_end,
                                total=total,
                                count=len(in_segment),
                                kind="fine_records_subwindow",
                                step=tier,
                                key=key,
                                evidence_ids=ids,
                                revisions=[],
                                detail="子窗内细层实测 %d 条" % len(in_segment),
                            )
                        )
                else:
                    reason = "该段没有可核的精确样本"
                    if loss_here is not None:
                        reason = "%ds 桶 %d 的细层原记录已佚失（%s），且窗口未完整覆盖整桶签证" % (
                            tier,
                            grid_start,
                            loss_here.loss_id,
                        )
                    elif not in_segment:
                        reason = "窗口段 [%d,%d) 内没有细层记录，也没有覆盖该段的整桶签证" % (
                            seg_start,
                            seg_end,
                        )
                    known = [
                        {
                            "label": s.label,
                            "timestamp": s.timestamp,
                            "value": s.value,
                            "attribution": ATTRIBUTION_PENDING,
                        }
                        for s in in_segment
                    ]
                    uncovered.append(
                        UncoveredSegment(
                            start=seg_start,
                            end=seg_end,
                            reason=reason,
                            step=tier,
                            known_records=known,
                        )
                    )
            cursor += tier

        return {
            "precise_segments": precise,
            "uncovered_segments": uncovered,
            "missing_records": missing,
            "pending_attributions": pending,
            "corrections_applied": applied,
            "evidence_used": list(evidence.values()),
            "notes": notes,
        }

    def _annotate_cross_evidence(
        self, report: UsageReport, view: LedgerView, tier: int, batches: list[ResolvedBatch]
    ) -> None:
        start, end = report.start, report.end
        primary_intervals = [(s.start, s.end) for s in report.precise_segments]
        primary_intervals += [(u.start, u.end) for u in report.uncovered_segments]
        current_max_rev = max(
            (r for seg in report.precise_segments for r in seg.revisions), default=view.revision
        )
        cross_checks: list[dict[str, Any]] = []
        overlaps: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        for batch in batches:
            key = batch.key
            if key.seconds_per_point == tier:
                continue
            c_start, c_end = batch.interval
            if c_end <= start or c_start >= end:
                continue
            att = batch.attestation
            coarse_rev = view.revision_of(att)
            overlapped = [
                {"start": ps, "end": pe}
                for ps, pe in primary_intervals
                if ps < c_end and pe > c_start
            ]
            overlap_entry = {
                "evidence_id": att.attestation_id,
                "kind": "coarse_bucket_attestation",
                "seconds_per_point": key.seconds_per_point,
                "bucket_start": key.bucket_start,
                "interval": [c_start, c_end],
                "coarse_total": batch.total,
                "coarse_count": batch.count,
                "version": att.version,
                "revision": coarse_rev,
                "overlaps_primary_segments": overlapped,
                "role": "cross_tier_corroboration_only",
            }
            overlaps.append(overlap_entry)
            report.evidence_used.append(
                {
                    "id": att.attestation_id,
                    "kind": "bucket_attestation",
                    "role": "cross_tier_corroboration",
                    "signed_by": att.signed_by,
                    "revision": coarse_rev,
                }
            )

            pinned_view = self.ledger.view(coarse_rev)
            pinned_samples = self._gather_samples(pinned_view, c_start, c_end)
            pinned_batches = self._resolve_all_batches(pinned_view, pinned_samples)
            pinned_primary: dict[BucketKey, ResolvedBatch] = {}
            for pinned_batch in pinned_batches:
                if pinned_batch.key.seconds_per_point != tier:
                    continue
                existing = pinned_primary.get(pinned_batch.key)
                if (
                    existing is None or
                    pinned_batch.chain_revisions[0] >= existing.chain_revisions[0]
                ):
                    pinned_primary[pinned_batch.key] = pinned_batch
            pinned_core = self._build_segments(
                c_start, c_end, tier, pinned_view, pinned_samples, pinned_primary, pinned_batches
            )
            pinned_sum = sum(s.total for s in pinned_core["precise_segments"])
            pinned_count = sum(s.count for s in pinned_core["precise_segments"])
            matches = abs(pinned_sum - float(att.total)) < 1e-9 and pinned_count == int(att.count)
            cross_checks.append(
                {
                    "evidence_id": att.attestation_id,
                    "seconds_per_point": key.seconds_per_point,
                    "coarse_total": batch.total,
                    "coarse_count": batch.count,
                    "evidence_revision": coarse_rev,
                    "synthesis_at_evidence_revision": fmt_count_sum(pinned_sum, pinned_count),
                    "matches_at_its_revision": matches,
                    "current_synthesis": report.totals_text(),
                    "current_revision": report.revision,
                    "stale_against_current": coarse_rev < current_max_rev,
                }
            )
            overlapping_chain_revs = [
                r
                for seg in report.precise_segments
                for r in seg.revisions
                if seg.start < c_end and seg.end > c_start
            ]
            latest_primary_rev = max(overlapping_chain_revs or [current_max_rev])
            if coarse_rev < latest_primary_rev:
                warnings.append(
                    {
                        "type": "mixed_versions",
                        "coarse_evidence_id": att.attestation_id,
                        "coarse_revision": coarse_rev,
                        "primary_latest_revision": latest_primary_rev,
                        "message": (
                            "更粗的 %ds 旁证 %s（revision=%s，%s=%s）只对修订前状态成立；"
                            "它与修订后 %ds 半小时统计（最新 revision=%s）时间重叠但版本不同，"
                            "只能作修订前交叉核对，不能与修订后合计相加或混用"
                            % (
                                key.seconds_per_point,
                                att.attestation_id,
                                coarse_rev,
                                att.version,
                                fmt_count_sum(att.total, att.count),
                                tier,
                                latest_primary_rev,
                            )
                        ),
                    }
                )

        report.overlaps = overlaps
        report.version_warnings = warnings
        report.cross_checks = cross_checks


def _source_from(samples: list[Sample], batches: list[ResolvedBatch]) -> str:
    if samples:
        return samples[0].source_file
    if batches:
        return batches[0].key.source_file
    return "default"


def make_attestation(
    attestation_id: str,
    source_file: str,
    seconds_per_point: int,
    bucket_start: int,
    count: int,
    total: float,
    signed_by: str = "bucket-signer",
    key: Optional[str] = DEFAULT_SIGNING_KEY,
    version: str = "rev-1",
    issued_at: Optional[int] = None,
    note: str = "",
) -> BucketAttestation:
    return BucketAttestation(
        attestation_id=attestation_id,
        source_file=source_file,
        seconds_per_point=seconds_per_point,
        bucket_start=bucket_start,
        count=count,
        total=total,
        signed_by=signed_by,
        version=version,
        issued_at=issued_at,
        note=note,
    ).sign(key)


def make_correction(
    correction_id: str,
    source_file: str,
    seconds_per_point: int,
    bucket_start: int,
    base_attestation_id: str,
    old_value: float,
    new_value: float,
    signed_by: str = "correction-signer",
    key: Optional[str] = DEFAULT_SIGNING_KEY,
    target_label: Optional[str] = None,
    count_delta: int = 0,
    version: str = "rev-2",
    issued_at: Optional[int] = None,
    reason: str = "",
) -> Correction:
    return Correction(
        correction_id=correction_id,
        source_file=source_file,
        seconds_per_point=seconds_per_point,
        bucket_start=bucket_start,
        base_attestation_id=base_attestation_id,
        old_value=old_value,
        new_value=new_value,
        signed_by=signed_by,
        target_label=target_label,
        count_delta=count_delta,
        version=version,
        issued_at=issued_at,
        reason=reason,
    ).sign(key)


def make_certificate(
    certificate_id: str,
    label: str,
    source_file: str,
    seconds_per_point: int,
    bucket_start: int,
    timestamp: int,
    base_ledger_counted: bool,
    signed_by: str = "independent-notary",
    key: Optional[str] = DEFAULT_SIGNING_KEY,
    version: str = "rev-4",
    issued_at: Optional[int] = None,
    note: str = "",
) -> AttributionCertificate:
    return AttributionCertificate(
        certificate_id=certificate_id,
        label=label,
        source_file=source_file,
        seconds_per_point=seconds_per_point,
        bucket_start=bucket_start,
        timestamp=timestamp,
        base_ledger_counted=base_ledger_counted,
        signed_by=signed_by,
        version=version,
        issued_at=issued_at,
        note=note,
    ).sign(key)


@dataclass
class CanonicalScenario:
    source_file: str
    workdir: str
    fine_path: str
    coarse_path: str
    hour_start: int
    hour_end: int
    first_bucket_start: int
    second_bucket_start: int
    subwindow_end: int
    late_label: str
    late_timestamp: int
    late_value: float
    signing_key: str
    ledger: EvidenceLedger
    fine_source: WhisperFineSource
    reconciler: Reconciler
    tz: timezone


def build_canonical_scenario(
    workdir: Optional[str] = None,
    late_value: float = 6.0,
    late_label: str = "LABEL-DUP-59498",
    create_whisper_files: bool = True,
) -> CanonicalScenario:
    """Materialize the exact narrative scenario (see USAGE_RECONCILE.md)."""
    tz = timezone(timedelta(hours=8))
    hour_start = int(datetime(2026, 12, 1, 0, 0, 0, tzinfo=tz).timestamp())
    hour_end = hour_start + HOUR
    first_start = hour_start
    second_start = hour_start + HALF_HOUR
    subwindow_end = hour_start + 17 * MINUTE
    late_timestamp = hour_start + 10 * MINUTE + 30
    source_file = "station/usage-2026-12-01.wsp"
    signing_key = DEFAULT_SIGNING_KEY

    workdir = workdir or tempfile.mkdtemp(prefix="gsb-usage-")
    os.makedirs(workdir, exist_ok=True)
    fine_path = os.path.join(workdir, "usage_fine.wsp")
    coarse_path = os.path.join(workdir, "usage_coarse.wsp")
    story_now = hour_end

    if create_whisper_files and _whisper is not None:
        if not os.path.exists(fine_path):
            _whisper.create(
                fine_path,
                [(SECOND, 86400), (HALF_HOUR, 168), (HOUR, 720)],
                aggregationMethod="average",
            )
        fine_points = [
            (second_start + 60, 5.0),
            (second_start + 600, 3.0),
            (second_start + 1200, 4.0),
        ]
        if not os.path.exists(coarse_path):
            _whisper.create(
                coarse_path, [(HALF_HOUR, 168), (HOUR, 720)], aggregationMethod="average"
            )
        coarse_points = [
            (first_start, 10.0),
            (second_start, 4.0),
        ]
        _whisper.update_many(fine_path, fine_points, now=story_now)
        _whisper.update_many(coarse_path, coarse_points, now=story_now)

    label_map = {
        second_start + 60: "B2-RECORD-1",
        second_start + 600: "B2-RECORD-2",
        second_start + 1200: "B2-RECORD-3",
        late_timestamp: late_label,
    }

    def label_for(point_key: int, value: float, index: int) -> Optional[str]:
        return label_map.get(int(point_key))

    fine_source = (
        WhisperFineSource(fine_path, source_file=source_file, now=story_now, label_for=label_for)
        if (create_whisper_files and _whisper is not None)
        else InMemoryFineSource(
            [
                Sample("B2-RECORD-1", source_file, second_start + 60, 5.0),
                Sample("B2-RECORD-2", source_file, second_start + 600, 3.0),
                Sample("B2-RECORD-3", source_file, second_start + 1200, 4.0),
            ]
        )
    )

    ledger = EvidenceLedger(signing_key=signing_key)
    ledger.add_loss(
        LostFineBlock(
            loss_id="LOSS-B1-FINE-01",
            source_file=source_file,
            bucket_step=HALF_HOUR,
            bucket_start=first_start,
            fine_granularity=SECOND,
            expected_count=6,
            corroborated_by="EVID-B1-SIGNED-60-6",
            reason="前半小时秒级细记录佚失，仅剩整桶签证书证",
            reported_at=story_now,
        ),
        revision=1,
    )
    ledger.add_attestation(
        make_attestation(
            "EVID-B1-SIGNED-60-6",
            source_file,
            HALF_HOUR,
            first_start,
            count=6,
            total=60.0,
            signed_by="station-bucket-clerk",
            key=signing_key,
            version="rev-1",
            issued_at=story_now - HOUR,
            note="前半小时桶旁证：有效样本 6 条，与数 60",
        ),
        revision=1,
    )
    ledger.add_attestation(
        make_attestation(
            "EVID-HOUR-SIGNED-72-9",
            source_file,
            HOUR,
            hour_start,
            count=9,
            total=72.0,
            signed_by="station-hour-clerk",
            key=signing_key,
            version="rev-1",
            issued_at=story_now - HOUR,
            note="更粗的小时旁证，同时覆盖前后两个半小时档；仅对修订前状态成立",
        ),
        revision=1,
    )

    ledger.add_correction(
        make_correction(
            "CORR-B1-10-TO-8",
            source_file,
            HALF_HOUR,
            first_start,
            base_attestation_id="EVID-B1-SIGNED-60-6",
            old_value=10.0,
            new_value=8.0,
            target_label="B1-ENTRY-10",
            signed_by="station-correction-desk",
            key=signing_key,
            version="rev-2",
            issued_at=story_now + 60,
            reason="更正说明：前桶原已含 10 的一笔实为 8",
        ),
        revision=2,
    )

    ledger.add_sample(
        Sample(
            label=late_label,
            source_file=source_file,
            timestamp=late_timestamp,
            value=late_value,
            sample_id="FINE-LATE-" + late_label,
            note="后来补来、标签已写入现细层的原发生",
        ),
        revision=3,
    )

    ledger.add_certificate(
        make_certificate(
            "CERT-LATE-NOT-IN-LEDGER",
            late_label,
            source_file,
            HALF_HOUR,
            first_start,
            late_timestamp,
            base_ledger_counted=False,
            signed_by="independent-signing-office",
            key=signing_key,
            version="rev-4",
            issued_at=story_now + 120,
            note="独立签单证明底账该笔原未计，且发生时间属于前桶",
        ),
        revision=4,
    )

    reconciler = Reconciler(ledger=ledger, fine_source=fine_source, source_file=source_file)
    return CanonicalScenario(
        source_file=source_file,
        workdir=workdir,
        fine_path=fine_path,
        coarse_path=coarse_path,
        hour_start=hour_start,
        hour_end=hour_end,
        first_bucket_start=first_start,
        second_bucket_start=second_start,
        subwindow_end=subwindow_end,
        late_label=late_label,
        late_timestamp=late_timestamp,
        late_value=late_value,
        signing_key=signing_key,
        ledger=ledger,
        fine_source=fine_source,
        reconciler=reconciler,
        tz=tz,
    )


def run_canonical_stages(
    scenario: Optional[CanonicalScenario] = None, late_value: float = 6.0
) -> dict[str, UsageReport]:
    scenario = scenario or build_canonical_scenario(late_value=late_value)
    rec = scenario.reconciler
    h0, h1 = scenario.hour_start, scenario.hour_end
    stages: dict[str, UsageReport] = {}
    stages["hour_rev1"] = rec.report(h0, h1, tier=HALF_HOUR, revision=1)
    stages["subwindow_0017_rev1"] = rec.report(
        h0, scenario.subwindow_end, tier=HALF_HOUR, revision=1
    )
    stages["hour_rev2_corrected"] = rec.report(h0, h1, tier=HALF_HOUR, revision=2)
    stages["hour_rev3_label_hold"] = rec.report(h0, h1, tier=HALF_HOUR, revision=3)
    stages["hour_rev4_certified"] = rec.report(h0, h1, tier=HALF_HOUR, revision=4)
    stages["hour_latest"] = rec.report(h0, h1, tier=HALF_HOUR)
    return stages


def run_module_self_check() -> int:
    """Compact headline verification for ``python usage_reconcile.py``."""
    scenario = build_canonical_scenario()
    stages = run_canonical_stages(scenario)
    expected_totals = {
        "hour_rev1": "72/9",
        "hour_rev2_corrected": "70/9",
        "hour_rev3_label_hold": "70/9",
        "hour_rev4_certified": "76/10",
    }
    failures: list[str] = []
    for stage_name, expected in expected_totals.items():
        actual = stages[stage_name].totals_text()
        passed = actual == expected
        print("[%s] %s -> %s (expected %s)"
              % ("PASS" if passed else "FAIL", stage_name, actual, expected))
        if not passed:
            failures.append(stage_name)
    sub = stages["subwindow_0017_rev1"]
    sub_blocked = (
        sub.total_sum is None and
        not sub.fully_precise and
        len(sub.uncovered_segments) == 1
    )
    print("[%s] subwindow_0017_rev1 -> precise=%s uncovered=%d (blocked)"
          % ("PASS" if sub_blocked else "FAIL", sub.fully_precise,
             len(sub.uncovered_segments)))
    if not sub_blocked:
        failures.append("subwindow_0017")
    hold = stages["hour_rev3_label_hold"]
    hold_ok = len(hold.pending_attributions) == 1
    print("[%s] hour_rev3_label_hold -> pending_attributions=%d (expected 1)"
          % ("PASS" if hold_ok else "FAIL", len(hold.pending_attributions)))
    if not hold_ok:
        failures.append("label_hold")
    revised = stages["hour_rev2_corrected"]
    mix_ok = any(warning["type"] == "mixed_versions"
                 for warning in revised.version_warnings)
    print("[%s] hour_rev2_corrected -> mixed_version_warnings=%d"
          % ("PASS" if mix_ok else "FAIL", len(revised.version_warnings)))
    if not mix_ok:
        failures.append("version_mix")
    print()
    print(revised.format_text(scenario.tz))
    if failures:
        print("SELF-CHECK FAILED: %s" % ", ".join(failures))
        return 1
    print("usage_reconcile self-check OK; full narrative: "
          "bin/whisper-usage-report.py demo")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_module_self_check())
