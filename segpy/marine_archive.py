"""Versioned spatial archive for marine SEG-Y original reels.

The archive answers spatial questions across several SEG-Y reels (the "two
batches of original volumes" of a marine survey) while keeping a full audit
trail of signed correction lists.

Design rules enforced here:

* Every header fact is obtained through Segpy's trace-header entry point
  (``SegYReader.trace_header`` / the same protocol on a test double) exactly
  once, during the initial build of a version.
* The spatial key is the **true midpoint of the source and receiver group**
  (``(source_x + group_x) / 2`` and the Y analogue), never the CDP/ensemble
  coordinates.  Each trace's own ``xy_scalar`` is applied before the reel's
  endorsed length unit is converted to metres.  Feet use the exact
  international conversion factor ``0.3048`` (as ``Decimal`` so boundary
  cases such as 16.4041 ft are classified exactly).
* Corrections are addressed by **physical trace identity**
  (``volume_id`` + the SEG-Y file trace sequence number).  Amending one
  physical trace never touches another trace that happens to share an
  original coordinate or a reader chunk/block.
* Signed correction manifests either amend header fields or withdraw a
  physical trace.  Applying a manifest creates a new immutable archive
  version; every older version remains queryable with exactly the membership
  it had at that time.
* After a version is built, queries (including repeated tiny-window
  queries and old-version queries) and correction application perform no
  further header reads and never read trace samples.  The
  :class:`CountingTraceSource` wrapper and the counting doubles used in the
  test suite make those read volumes observable.
* Reels whose coordinates are angular (seconds of arc / decimal degrees /
  DMS), even when the coordinate scale is known, are quarantined as
  *unverified* and never occupy the metric index, because a linear feet/metre
  conversion cannot turn angles into metric coordinates.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from bisect import bisect_left
from dataclasses import dataclass, replace
from decimal import Decimal, getcontext
from enum import Enum
from typing import Any, Iterable, Mapping, Protocol, runtime_checkable

from segpy.trace_header import CoordinateUnits

# Decimal arithmetic is used for every coordinate comparison so that the
# half-open boundary semantics (e.g. midpoint exactly 5 m against [4, 5))
# and the exact foot conversion are not perturbed by binary floats.
getcontext().prec = 60

#: Exact international foot in metres (1 ft = 0.3048 m by definition).
INTERNATIONAL_FOOT_METRES = Decimal("0.3048")

#: SEG-Y trace-header ``coordinate_units`` codes that denote angular
#: coordinates rather than linear lengths (see
#: :class:`segpy.trace_header.CoordinateUnits`).
ANGULAR_COORDINATE_UNIT_CODES = frozenset({
    int(CoordinateUnits.SECONDS_OF_ARC),
    int(CoordinateUnits.DECIMAL_DEGREES),
    int(CoordinateUnits.DMS),
})

COORDINATE_FIELD_NAMES = ("source_x", "source_y", "group_x", "group_y", "xy_scalar")


class MarineArchiveError(Exception):
    """Base class for all archive errors."""


class DuplicateVolumeError(MarineArchiveError):
    """A reel with the same ``volume_id`` was registered twice."""


class DuplicateManifestError(MarineArchiveError):
    """A correction manifest with the same id was applied twice."""


class UnknownPhysicalTraceError(MarineArchiveError):
    """A correction references a physical trace unknown to the archive."""


class TraceWithdrawnError(MarineArchiveError):
    """A correction targets a physical trace already withdrawn."""


class UnsignedCorrectionManifestError(MarineArchiveError):
    """A correction manifest lacks the required signed identity."""


class InvalidCorrectionSignatureError(MarineArchiveError):
    """A correction manifest signature does not verify."""


class ArchiveNotBuiltError(MarineArchiveError):
    """A versioned operation was attempted before the initial build."""


class EndorsedUnit(str, Enum):
    """The length unit endorsed for a whole reel by the archive manifest."""

    METRES = "metres"
    FEET = "feet"


_UNIT_ALIASES = {
    "m": EndorsedUnit.METRES,
    "meter": EndorsedUnit.METRES,
    "meters": EndorsedUnit.METRES,
    "metre": EndorsedUnit.METRES,
    "metres": EndorsedUnit.METRES,
    "米": EndorsedUnit.METRES,
    "meter(s)": EndorsedUnit.METRES,
    "ft": EndorsedUnit.FEET,
    "foot": EndorsedUnit.FEET,
    "feet": EndorsedUnit.FEET,
    "英尺": EndorsedUnit.FEET,
}


def coerce_endorsed_unit(unit: EndorsedUnit | str | None) -> EndorsedUnit | None:
    """Normalise a reel's endorsed unit (enum or common string alias)."""
    if unit is None:
        return None
    if isinstance(unit, EndorsedUnit):
        return unit
    if isinstance(unit, str):
        return _UNIT_ALIASES.get(unit.strip().lower())
    return None


class ReelClassification(str, Enum):
    """How a reel's coordinates can be placed in the metric index."""

    METRIC = "metric"          # linear coordinates endorsed as metres
    IMPERIAL = "imperial"      # linear coordinates endorsed as feet -> converted
    ANGULAR = "angular"        # angular coordinates -> unverified quarantine
    UNVERIFIED = "unverified"  # cannot be trusted into the metric index


@runtime_checkable
class TraceHeaderSource(Protocol):
    """The minimal Segpy reader surface the archive depends on.

    ``segpy.reader.SegYReader`` satisfies this protocol directly; test doubles
    implement the same two methods.  The archive calls only
    :meth:`trace_header` during ingestion and never calls
    :meth:`trace_samples`.
    """

    def num_traces(self) -> int: ...

    def trace_header(self, trace_index: int, header_packer_override: Any = None) -> Any: ...

    def trace_samples(self, trace_index: int, start: int | None = None,
                      stop: int | None = None) -> Any: ...


class CountingTraceSource:
    """Wrap a :class:`TraceHeaderSource` and count header/sample entry calls.

    The counter is the observable "read volume" used by the task's
    countable trace-header doubles: after the first build the
    ``trace_header_reads`` counter must equal the number of physical traces
    and ``trace_sample_reads`` must stay zero for every later query or
    correction.
    """

    def __init__(self, source: TraceHeaderSource):
        self._source = source
        self.trace_header_reads = 0
        self.trace_sample_reads = 0
        self.header_call_indexes: list[int] = []
        self.sample_call_indexes: list[int] = []

    @property
    def source(self) -> TraceHeaderSource:
        return self._source

    def num_traces(self) -> int:
        return self._source.num_traces()

    def trace_header(self, trace_index: int, header_packer_override: Any = None) -> Any:
        self.trace_header_reads += 1
        self.header_call_indexes.append(trace_index)
        if header_packer_override is None:
            return self._source.trace_header(trace_index)
        return self._source.trace_header(trace_index, header_packer_override)

    def trace_samples(self, trace_index: int, start: int | None = None,
                      stop: int | None = None) -> Any:
        self.trace_sample_reads += 1
        self.sample_call_indexes.append(trace_index)
        return self._source.trace_samples(trace_index, start, stop)


def to_decimal(value: Any) -> Decimal:
    """Convert a numeric bound/coordinate to an exact :class:`Decimal`.

    Floats are rendered through ``str`` first so that e.g. ``4.9`` means the
    decimal 4.9 rather than its binary approximation.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return Decimal(int(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    return Decimal(str(value))


def apply_xy_scalar(raw_coordinate: Any, xy_scalar: Any) -> Decimal:
    """Resolve one raw SEG-Y coordinate integer with its trace ``xy_scalar``.

    Per the SEG-Y convention a positive scalar is a multiplier and a negative
    scalar is a divisor by its absolute value; a zero scalar is treated as 1
    (the raw value is already the real coordinate).  Segpy exposes the scalar
    as an :class:`~segpy.trace_header.ScalarFactor` ``IntEnum``, which is an
    ``int`` and is handled here without importing the enum.
    """
    raw = int(raw_coordinate)
    if xy_scalar is None:
        factor = 1
    else:
        factor = int(xy_scalar)
    value = Decimal(raw)
    if factor > 0:
        return value * Decimal(factor)
    if factor < 0:
        return value / Decimal(-factor)
    return value


def _header_field(header: Any, name: str) -> Any:
    if isinstance(header, Mapping):
        return header[name]
    return getattr(header, name)


def snapshot_header_fields(header: Any) -> dict[str, Any]:
    """Copy every named header field into a plain mapping.

    For real Segpy headers the field values live in descriptor-backed storage
    and ``ordered_field_names()`` is the authoritative list; plain test
    doubles fall back to their public instance attributes.  The returned
    mapping is the immutable "original fields" record preserved on every hit.
    """
    ordered_names: tuple[str, ...] | None = None
    ordered = getattr(header, "ordered_field_names", None)
    if callable(ordered):
        try:
            names = ordered()
        except Exception:  # pragma: no cover - defensive against odd doubles
            names = None
        if names:
            ordered_names = tuple(names)
    if ordered_names is not None:
        return {name: getattr(header, name) for name in ordered_names}
    if isinstance(header, Mapping):
        return dict(header)
    return {key: value for key, value in vars(header).items() if not key.startswith("_")}


def known_field_names(header: Any) -> tuple[str, ...] | None:
    """Return the header's declared field names, or ``None`` for loose doubles."""
    ordered = getattr(header, "ordered_field_names", None)
    if callable(ordered):
        try:
            names = tuple(ordered())
        except Exception:
            return None
        return names or None
    if isinstance(header, Mapping):
        return tuple(header.keys())
    return None


@dataclass(frozen=True)
class PhysicalTraceRef:
    """Immutable physical identity of one trace inside one original reel.

    ``physical_number`` is the SEG-Y trace sequence within the file (trace
    header bytes 5-8, ``file_sequence_num``), which starts at one and is the
    identity used by signed corrections.  The zero-based Segpy catalog index
    used with ``trace_header(i)`` is carried separately on records/hits.
    """

    volume_id: str
    physical_number: int

    def as_tuple(self) -> tuple[str, int]:
        return self.volume_id, self.physical_number


@dataclass(frozen=True)
class MetricWindow:
    """A metric half-open spatial window.

    The primary (line/midpoint-X) range is mandatory and is half-open
    ``[lower_x, upper_x)``: the lower bound is inclusive and the upper bound
    exclusive.  Optional Y bounds use the same convention.  Numeric bounds
    are normalised to exact :class:`Decimal` values so boundary comparisons
    (for example a midpoint of exactly 5 against ``[4, 5)``) are exact.
    """

    lower_x: Decimal
    upper_x: Decimal
    lower_y: Decimal | None = None
    upper_y: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "lower_x", to_decimal(self.lower_x))
        object.__setattr__(self, "upper_x", to_decimal(self.upper_x))
        object.__setattr__(self, "lower_y",
                           None if self.lower_y is None else to_decimal(self.lower_y))
        object.__setattr__(self, "upper_y",
                           None if self.upper_y is None else to_decimal(self.upper_y))
        if self.lower_x >= self.upper_x:
            raise ValueError("MetricWindow requires lower_x < upper_x, "
                             "got [{} , {})".format(self.lower_x, self.upper_x))
        if self.lower_y is not None and self.upper_y is not None and self.lower_y >= self.upper_y:
            raise ValueError("MetricWindow requires lower_y < upper_y")

    def contains_x(self, x_metres: Decimal) -> bool:
        return self.lower_x <= x_metres < self.upper_x

    def contains_y(self, y_metres: Decimal | None) -> bool:
        if self.lower_y is None and self.upper_y is None:
            return True
        if y_metres is None:
            return False
        if self.lower_y is not None and y_metres < self.lower_y:
            return False
        if self.upper_y is not None and y_metres >= self.upper_y:
            return False
        return True

    def contains(self, x_metres: Decimal, y_metres: Decimal | None = None) -> bool:
        return self.contains_x(x_metres) and self.contains_y(y_metres)


@dataclass(frozen=True)
class MidpointResolution:
    """Result of resolving one trace's source/group midpoint to metres."""

    midpoint_x_m: Decimal | None
    midpoint_y_m: Decimal | None
    classification: ReelClassification
    coordinate_units_code: int | None
    raw_midpoint_x: Decimal | None = None
    raw_midpoint_y: Decimal | None = None


def resolve_midpoint(fields: Mapping[str, Any],
                     endorsed_unit: EndorsedUnit | str | None) -> MidpointResolution:
    """Resolve the true source/group midpoint of a header field mapping.

    The coordinate scale is taken from the trace's own ``xy_scalar``; the
    endorsed reel unit decides whether the resolved linear values are metres
    or international feet (converted with the exact factor).  Angular
    ``coordinate_units`` are reported as :attr:`ReelClassification.ANGULAR`
    with no metric midpoint.
    """
    units_code = fields.get("coordinate_units", 0)
    units_code_int = int(units_code) if units_code is not None else 0

    scale = fields.get("xy_scalar", 1)
    source_x = apply_xy_scalar(fields["source_x"], scale)
    group_x = apply_xy_scalar(fields["group_x"], scale)
    source_y = apply_xy_scalar(fields["source_y"], scale)
    group_y = apply_xy_scalar(fields["group_y"], scale)

    raw_mid_x = (source_x + group_x) / Decimal(2)
    raw_mid_y = (source_y + group_y) / Decimal(2)

    if units_code_int in ANGULAR_COORDINATE_UNIT_CODES:
        return MidpointResolution(None, None, ReelClassification.ANGULAR,
                                  units_code_int, raw_mid_x, raw_mid_y)

    unit = coerce_endorsed_unit(endorsed_unit)
    if unit is EndorsedUnit.FEET:
        return MidpointResolution(raw_mid_x * INTERNATIONAL_FOOT_METRES,
                                  raw_mid_y * INTERNATIONAL_FOOT_METRES,
                                  ReelClassification.IMPERIAL, units_code_int,
                                  raw_mid_x, raw_mid_y)
    if unit is EndorsedUnit.METRES:
        return MidpointResolution(raw_mid_x, raw_mid_y, ReelClassification.METRIC,
                                  units_code_int, raw_mid_x, raw_mid_y)

    return MidpointResolution(None, None, ReelClassification.UNVERIFIED,
                               units_code_int, raw_mid_x, raw_mid_y)


@dataclass(frozen=True)
class ReelInput:
    """A registered original reel: id, Segpy-compatible source and endorsed unit."""

    volume_id: str
    source: TraceHeaderSource
    endorsed_unit: EndorsedUnit | str
    reel_version: str | None = None
    batch: str | None = None


@dataclass(frozen=True)
class UnverifiedTrace:
    """One trace that could not be admitted to the metric index."""

    physical_number: int
    trace_index: int
    reason: str
    coordinate_units_code: int | None
    xy_scalar: Any
    angular_midpoint_x: Decimal | None
    angular_midpoint_y: Decimal | None


@dataclass(frozen=True)
class UnverifiedReel:
    """A whole incoming reel held separately as unverified (``未核``)."""

    volume_id: str
    reason: str
    detail: str
    endorsed_unit: EndorsedUnit | None
    reel_version: str | None
    batch: str | None
    traces: tuple[UnverifiedTrace, ...]


@dataclass(frozen=True)
class IndexEntry:
    """One physical trace as indexed in a particular archive version."""

    sequence: int
    ref: PhysicalTraceRef
    trace_index: int
    endorsed_unit: EndorsedUnit
    classification: ReelClassification
    midpoint_x_m: Decimal
    midpoint_y_m: Decimal | None
    original_midpoint_x_m: Decimal | None
    original_fields: Mapping[str, Any]
    fields: Mapping[str, Any]
    amendment_manifest_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class WithdrawalRecord:
    """Record of a physical trace withdrawn by a signed manifest."""

    ref: PhysicalTraceRef
    manifest_id: str
    reason: str


@dataclass(frozen=True)
class ArchiveVersion:
    """An immutable point-in-time state of the metric index."""

    number: int
    label: str
    created_by: str
    parent_number: int | None
    entries: tuple[IndexEntry, ...]
    withdrawals: tuple[WithdrawalRecord, ...]
    manifest_ids: tuple[str, ...]
    reel_versions: Mapping[str, str | None]

    def active_refs(self) -> frozenset[PhysicalTraceRef]:
        return frozenset(entry.ref for entry in self.entries)


@dataclass(frozen=True)
class TraceHit:
    """A trace returned by a window query against a specific version."""

    sequence: int
    volume_id: str
    physical_number: int
    trace_index: int
    endorsed_unit: EndorsedUnit
    classification: ReelClassification
    midpoint_x_m: Decimal
    midpoint_y_m: Decimal | None
    original_midpoint_x_m: Decimal | None
    original_fields: Mapping[str, Any]
    effective_fields: Mapping[str, Any]
    amendment_manifest_ids: tuple[str, ...]

    @property
    def ref(self) -> PhysicalTraceRef:
        return PhysicalTraceRef(self.volume_id, self.physical_number)


@dataclass(frozen=True)
class QueryResult:
    """The membership of a metric half-open window at one archive version."""

    version_number: int
    window: MetricWindow
    hits: tuple[TraceHit, ...]

    def __len__(self) -> int:
        return len(self.hits)

    def __iter__(self) -> Iterable[TraceHit]:
        return iter(self.hits)

    @property
    def refs(self) -> tuple[PhysicalTraceRef, ...]:
        return tuple(hit.ref for hit in self.hits)

    def volume_physical_numbers(self) -> dict[str, tuple[int, ...]]:
        """Convenience: ``{volume_id: (physical_number, ...)}`` for the hits."""
        grouped: dict[str, list[int]] = {}
        for hit in self.hits:
            grouped.setdefault(hit.volume_id, []).append(hit.physical_number)
        return {volume_id: tuple(numbers) for volume_id, numbers in grouped.items()}


@dataclass(frozen=True)
class HeaderAmendment:
    """A signed operation replacing named trace-header fields of one physical trace."""

    volume_id: str
    physical_number: int
    changes: Mapping[str, Any]
    note: str = ""

    def target(self) -> PhysicalTraceRef:
        return PhysicalTraceRef(self.volume_id, self.physical_number)


@dataclass(frozen=True)
class TraceWithdrawal:
    """A signed operation withdrawing (retracting) one physical trace."""

    volume_id: str
    physical_number: int
    reason: str = ""

    def target(self) -> PhysicalTraceRef:
        return PhysicalTraceRef(self.volume_id, self.physical_number)


CorrectionOperation = HeaderAmendment | TraceWithdrawal


@dataclass(frozen=True)
class CorrectionManifest:
    """A signed list of corrections received for the archive.

    Each operation either amends trace-header fields or withdraws one physical
    trace.  Signing is optional at construction; use :func:`sign_manifest` to
    attach an HMAC-SHA256 signature and :meth:`MarineArchive.apply_manifest`
    with the shared key to verify it.
    """

    manifest_id: str
    operations: tuple[CorrectionOperation, ...]
    signed_by: str = ""
    signature: str = ""
    signed_at: str | None = None

    def canonical_payload(self) -> bytes:
        return canonical_manifest_payload(self)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    return value


def canonical_manifest_payload(manifest: CorrectionManifest) -> bytes:
    """Deterministic byte payload covered by a manifest signature."""
    operations: list[dict[str, Any]] = []
    for operation in manifest.operations:
        if isinstance(operation, HeaderAmendment):
            operations.append({
                "op": "amend_header",
                "volume_id": operation.volume_id,
                "physical_number": operation.physical_number,
                "changes": _json_safe(dict(operation.changes)),
                "note": operation.note,
            })
        elif isinstance(operation, TraceWithdrawal):
            operations.append({
                "op": "withdraw_trace",
                "volume_id": operation.volume_id,
                "physical_number": operation.physical_number,
                "reason": operation.reason,
            })
        else:  # pragma: no cover - guarded by the type system
            raise TypeError("Unknown correction operation {!r}".format(operation))
    payload = {
        "manifest_id": manifest.manifest_id,
        "signed_by": manifest.signed_by,
        "signed_at": manifest.signed_at,
        "operations": operations,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sign_manifest(manifest: CorrectionManifest, key: str | bytes) -> CorrectionManifest:
    """Return a copy of ``manifest`` with an HMAC-SHA256 signature attached."""
    key_bytes = key.encode("utf-8") if isinstance(key, str) else bytes(key)
    signature = hmac.new(key_bytes, manifest.canonical_payload(),
                         hashlib.sha256).hexdigest()
    return replace(manifest, signature=signature)


def verify_manifest_signature(manifest: CorrectionManifest, key: str | bytes) -> bool:
    """Verify the HMAC-SHA256 signature of a manifest."""
    if not manifest.signature:
        return False
    key_bytes = key.encode("utf-8") if isinstance(key, str) else bytes(key)
    expected = hmac.new(key_bytes, manifest.canonical_payload(),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, manifest.signature)


@dataclass
class _ReelRegistration:
    input: ReelInput
    field_names: tuple[str, ...] | None = None
    header_reads_at_build: int = 0


@dataclass(frozen=True)
class _OriginalTrace:
    entry_seed: IndexEntry
    original_header: Any


class MarineArchive:
    """Versioned spatial archive over Segpy trace-header sources.

    Typical lifecycle::

        archive = MarineArchive()
        archive.register_reel("MET-01", segpy_reader_m, EndorsedUnit.METRES,
                             reel_version="batch-1")
        archive.register_reel("FT-01", segpy_reader_f, EndorsedUnit.FEET,
                             reel_version="batch-2")
        archive.register_reel("ANG-01", segpy_reader_a, EndorsedUnit.METRES)
        archive.build_initial_version()          # one header read per trace
        archive.apply_manifest(signed_corrections, signing_key=key)
        result_v1 = archive.query(MetricWindow(4, 5), version=1)
        result_latest = archive.query(MetricWindow(4, 5))
    """

    def __init__(self) -> None:
        self._reels: dict[str, _ReelRegistration] = {}
        self._originals: dict[PhysicalTraceRef, _OriginalTrace] = {}
        self._unverified: list[UnverifiedReel] = []
        self._versions: list[ArchiveVersion] = []
        self._manifests: dict[str, CorrectionManifest] = {}
        self._x_index_cache: dict[int, tuple[tuple[Decimal, ...], tuple[IndexEntry, ...]]] = {}
        self._sequence_counter = 0

    # ------------------------------------------------------------------
    # Reel registration
    # ------------------------------------------------------------------

    def register_reel(self,
                      volume_id: str,
                      source: TraceHeaderSource,
                      endorsed_unit: EndorsedUnit | str,
                      *,
                      reel_version: str | None = None,
                      batch: str | None = None) -> ReelInput:
        """Register an original reel without reading any of its headers."""
        if not volume_id or not isinstance(volume_id, str):
            raise ValueError("volume_id must be a non-empty string")
        if volume_id in self._reels:
            raise DuplicateVolumeError("Reel {!r} is already registered".format(volume_id))
        if not hasattr(source, "num_traces") or not callable(getattr(source, "num_traces")):
            raise TypeError("source {!r} must provide num_traces()".format(source))
        if not hasattr(source, "trace_header") or not callable(getattr(source, "trace_header")):
            raise TypeError("source {!r} must provide the Segpy trace_header() entry point".format(source))
        unit = coerce_endorsed_unit(endorsed_unit)
        if unit is None:
            raise ValueError(
                "endorsed_unit for reel {!r} must be 'metres'/'meters'/'m' or "
                "'feet'/'foot'/'ft'; got {!r}".format(volume_id, endorsed_unit))
        reel_input = ReelInput(volume_id=volume_id, source=source, endorsed_unit=unit,
                               reel_version=reel_version, batch=batch)
        self._reels[volume_id] = _ReelRegistration(input=reel_input)
        return reel_input

    def add_reel(self, reel: ReelInput) -> ReelInput:
        """Register a :class:`ReelInput`."""
        return self.register_reel(reel.volume_id, reel.source, reel.endorsed_unit,
                                  reel_version=reel.reel_version, batch=reel.batch)

    @property
    def volume_ids(self) -> tuple[str, ...]:
        return tuple(self._reels.keys())

    @property
    def versions(self) -> tuple[ArchiveVersion, ...]:
        return tuple(self._versions)

    @property
    def manifests(self) -> tuple[CorrectionManifest, ...]:
        return tuple(self._manifests.values())

    @property
    def unverified_reels(self) -> tuple[UnverifiedReel, ...]:
        return tuple(self._unverified)

    def version(self, number: int) -> ArchiveVersion:
        for version in self._versions:
            if version.number == number:
                return version
        raise KeyError("No archive version number {!r}; have {}".format(
            number, [v.number for v in self._versions]))

    @property
    def latest_version(self) -> ArchiveVersion:
        if not self._versions:
            raise ArchiveNotBuiltError("The archive has no built version yet")
        return self._versions[-1]

    def read_counts(self) -> dict[str, dict[str, int]]:
        """Observable entry-call counts for every registered counting source.

        Works with :class:`CountingTraceSource` and with local doubles that
        expose ``trace_header_reads``/``trace_sample_reads`` (or the shorter
        ``header_reads``/``sample_reads`` names).  Sources without counters
        report zero.
        """
        counts: dict[str, dict[str, int]] = {}
        for volume_id, registration in self._reels.items():
            source = registration.input.source
            header_reads = _counter(source, ("trace_header_reads", "header_reads"))
            sample_reads = _counter(source, ("trace_sample_reads", "sample_reads"))
            counts[volume_id] = {"trace_header": header_reads, "trace_samples": sample_reads}
        return counts

    # ------------------------------------------------------------------
    # Initial build (the only phase that reads original trace headers)
    # ------------------------------------------------------------------

    def build_initial_version(self, *, label: str = "initial-archive") -> ArchiveVersion:
        """Scan every registered reel once through ``trace_header`` and create version 1."""
        if self._versions:
            raise MarineArchiveError("The initial version has already been built; "
                                    "use apply_manifest() for corrections")
        if not self._reels:
            raise MarineArchiveError("Cannot build an archive with no registered reels")

        seed_entries: list[IndexEntry] = []
        unverified: list[UnverifiedReel] = []
        reel_versions: dict[str, str | None] = {}

        for volume_id, registration in self._reels.items():
            reel = registration.input
            source = reel.source
            reel_versions[volume_id] = reel.reel_version
            num_traces = source.num_traces()
            reel_field_names: tuple[str, ...] | None = None
            unverified_traces: list[UnverifiedTrace] = []

            for trace_index in range(num_traces):
                # The Segpy trace-header entry point: exactly one read per
                # physical trace during the first build.
                header = source.trace_header(trace_index)
                if reel_field_names is None:
                    reel_field_names = known_field_names(header)
                    registration.field_names = reel_field_names

                fields = snapshot_header_fields(header)
                physical_number = _physical_number(header, trace_index)
                ref = PhysicalTraceRef(volume_id, physical_number)
                if ref in self._originals:
                    raise DuplicateVolumeError(
                        "Duplicate physical trace {} in reel {!r} (trace index {})".format(
                            physical_number, volume_id, trace_index))

                resolution = resolve_midpoint(fields, reel.endorsed_unit)

                if resolution.classification in (ReelClassification.ANGULAR,
                                                   ReelClassification.UNVERIFIED):
                    reason = ("angular_coordinates"
                              if resolution.classification is ReelClassification.ANGULAR
                              else "endorsed_unit_unresolved")
                    detail = (
                        "coordinate_units={} denotes angular coordinates; a known xy_scalar "
                        "only resolves degrees/arc-seconds and cannot be converted to metres "
                        "without a coordinate reference transform".format(
                            resolution.coordinate_units_code)
                        if reason == "angular_coordinates"
                        else "the reel endorsed unit {!r} is not a supported length unit".format(
                            reel.endorsed_unit))
                    unverified_traces.append(UnverifiedTrace(
                        physical_number=physical_number,
                        trace_index=trace_index,
                        reason=reason,
                        coordinate_units_code=resolution.coordinate_units_code,
                        xy_scalar=fields.get("xy_scalar"),
                        angular_midpoint_x=resolution.raw_midpoint_x,
                        angular_midpoint_y=resolution.raw_midpoint_y))
                    continue

                self._sequence_counter += 1
                entry = IndexEntry(
                    sequence=self._sequence_counter,
                    ref=ref,
                    trace_index=trace_index,
                    endorsed_unit=reel.endorsed_unit,
                    classification=resolution.classification,
                    midpoint_x_m=resolution.midpoint_x_m,
                    midpoint_y_m=resolution.midpoint_y_m,
                    original_midpoint_x_m=resolution.midpoint_x_m,
                    original_fields=dict(fields),
                    fields=dict(fields),
                    amendment_manifest_ids=(),
                )
                self._originals[ref] = _OriginalTrace(entry_seed=entry, original_header=header)
                seed_entries.append(entry)

            registration.header_reads_at_build = num_traces
            if unverified_traces:
                reasons = {trace.reason for trace in unverified_traces}
                primary_reason = "angular_coordinates" if "angular_coordinates" in reasons \
                    else next(iter(reasons))
                unverified.append(UnverifiedReel(
                    volume_id=volume_id,
                    reason=primary_reason,
                    detail="{} trace(s) held as unverified and excluded from the metric index".format(
                        len(unverified_traces)),
                    endorsed_unit=reel.endorsed_unit,
                    reel_version=reel.reel_version,
                    batch=reel.batch,
                    traces=tuple(unverified_traces)))

        self._unverified = unverified
        version = ArchiveVersion(
            number=1,
            label=label,
            created_by="initial-build",
            parent_number=None,
            entries=tuple(seed_entries),
            withdrawals=(),
            manifest_ids=(),
            reel_versions=reel_versions,
        )
        self._versions.append(version)
        return version

    # ------------------------------------------------------------------
    # Signed corrections -> new versions
    # ------------------------------------------------------------------

    def apply_manifest(self,
                       manifest: CorrectionManifest,
                       *,
                       signing_key: str | bytes | None = None,
                       allow_unsigned: bool = False) -> ArchiveVersion:
        """Apply one signed correction list and return the new version."""
        if not self._versions:
            raise ArchiveNotBuiltError("Build the initial version before applying corrections")
        if manifest.manifest_id in self._manifests:
            raise DuplicateManifestError("Manifest {!r} has already been applied".format(
                manifest.manifest_id))

        if signing_key is not None:
            if not verify_manifest_signature(manifest, signing_key):
                raise InvalidCorrectionSignatureError(
                    "Signature verification failed for manifest {!r}".format(manifest.manifest_id))
        elif not allow_unsigned:
            if not manifest.signature or not manifest.signed_by:
                raise UnsignedCorrectionManifestError(
                    "Manifest {!r} must be signed (signed_by and signature) or verified with a key".format(
                        manifest.manifest_id))

        previous = self._versions[-1]
        state: dict[PhysicalTraceRef, IndexEntry] = {entry.ref: entry for entry in previous.entries}
        withdrawals: list[WithdrawalRecord] = list(previous.withdrawals)
        withdrawn_refs = {record.ref for record in withdrawals}
        touched: set[PhysicalTraceRef] = set()

        for operation in manifest.operations:
            ref = operation.target()
            if ref in withdrawn_refs:
                raise TraceWithdrawnError(
                    "Cannot correct {} because it was withdrawn by an earlier manifest".format(ref))
            if ref not in state:
                if ref in self._originals:
                    raise UnknownPhysicalTraceError(
                        "Physical trace {} of reel {!r} is held as unverified and is not in the "
                        "metric index".format(ref.physical_number, ref.volume_id))
                raise UnknownPhysicalTraceError(
                    "Manifest {!r} references unknown physical trace {}".format(
                        manifest.manifest_id, ref))

            if isinstance(operation, TraceWithdrawal):
                del state[ref]
                withdrawals.append(WithdrawalRecord(ref=ref, manifest_id=manifest.manifest_id,
                                                    reason=operation.reason))
                withdrawn_refs.add(ref)
                touched.add(ref)
                continue

            # Header amendment: identity-scoped merge onto THIS physical trace only.
            entry = state[ref]
            self._validate_change_fields(ref, operation.changes)
            new_fields = dict(entry.fields)
            new_fields.update(dict(operation.changes))
            resolution = resolve_midpoint(new_fields, entry.endorsed_unit)
            if resolution.classification in (ReelClassification.ANGULAR,
                                             ReelClassification.UNVERIFIED) \
                    or resolution.midpoint_x_m is None:
                raise MarineArchiveError(
                    "Amendment {} would make {} non-metric (classification {})".format(
                        manifest.manifest_id, ref, resolution.classification))
            state[ref] = replace(
                entry,
                fields=new_fields,
                midpoint_x_m=resolution.midpoint_x_m,
                midpoint_y_m=resolution.midpoint_y_m,
                amendment_manifest_ids=entry.amendment_manifest_ids + (manifest.manifest_id,),
            )
            touched.add(ref)

        # Preserve the original physical ingestion ordering (dict insertion
        # order follows version entry order; deletions remove withdrawn refs).
        new_entries = tuple(state.values())
        new_manifest_ids = previous.manifest_ids + (manifest.manifest_id,)
        version = ArchiveVersion(
            number=len(self._versions) + 1,
            label="after-{}".format(manifest.manifest_id),
            created_by=manifest.manifest_id,
            parent_number=previous.number,
            entries=new_entries,
            withdrawals=tuple(withdrawals),
            manifest_ids=new_manifest_ids,
            reel_versions=previous.reel_versions,
        )
        self._versions.append(version)
        self._manifests[manifest.manifest_id] = manifest
        return version

    def _validate_change_fields(self, ref: PhysicalTraceRef, changes: Mapping[str, Any]) -> None:
        registration = self._reels.get(ref.volume_id)
        if registration is None or registration.field_names is None:
            return
        known = frozenset(registration.field_names)
        unknown = sorted(name for name in changes if name not in known)
        if unknown:
            raise MarineArchiveError(
                "Correction for {} sets unrecognised trace-header field(s) {}".format(ref, unknown))

    # ------------------------------------------------------------------
    # Spatial queries (pure in-memory; never touch sources or samples)
    # ------------------------------------------------------------------

    def query(self, window: MetricWindow, *, version: int | ArchiveVersion | None = None) -> QueryResult:
        """Return the traces inside ``window`` at the given version.

        ``version`` may be a version number, an :class:`ArchiveVersion`, or
        ``None`` for the latest version.  Querying an old version reproduces
        exactly the membership the archive had at that time.
        """
        archive_version = self._resolve_version(version)
        ordered_entries = self._x_sorted_entries(archive_version)
        x_values, _ = self._x_index_cache[archive_version.number]
        lower_index = bisect_left(x_values, window.lower_x)
        upper_index = bisect_left(x_values, window.upper_x)  # upper bound exclusive
        candidates = ordered_entries[lower_index:upper_index]

        hits: list[TraceHit] = []
        for entry in candidates:
            if not window.contains(entry.midpoint_x_m, entry.midpoint_y_m):
                continue
            hits.append(TraceHit(
                sequence=entry.sequence,
                volume_id=entry.ref.volume_id,
                physical_number=entry.ref.physical_number,
                trace_index=entry.trace_index,
                endorsed_unit=entry.endorsed_unit,
                classification=entry.classification,
                midpoint_x_m=entry.midpoint_x_m,
                midpoint_y_m=entry.midpoint_y_m,
                original_midpoint_x_m=entry.original_midpoint_x_m,
                original_fields=entry.original_fields,
                effective_fields=entry.fields,
                amendment_manifest_ids=entry.amendment_manifest_ids,
            ))
        hits.sort(key=lambda hit: hit.sequence)
        return QueryResult(version_number=archive_version.number, window=window, hits=tuple(hits))

    def members_at(self, window: MetricWindow, *, version: int | ArchiveVersion | None = None) -> QueryResult:
        """Alias for :meth:`query` emphasising point-in-time membership."""
        return self.query(window, version=version)

    def _resolve_version(self, version: int | ArchiveVersion | None) -> ArchiveVersion:
        if version is None:
            return self.latest_version
        if isinstance(version, ArchiveVersion):
            if not any(v.number == version.number for v in self._versions):
                raise KeyError("Archive version {} is not part of this archive".format(version.number))
            return self.version(version.number)
        return self.version(int(version))

    def _x_sorted_entries(self, archive_version: ArchiveVersion) -> tuple[IndexEntry, ...]:
        cached = self._x_index_cache.get(archive_version.number)
        if cached is None:
            ordered = tuple(sorted(archive_version.entries, key=lambda entry: entry.midpoint_x_m))
            x_values = tuple(entry.midpoint_x_m for entry in ordered)
            self._x_index_cache[archive_version.number] = (x_values, ordered)
            return ordered
        return cached[1]

    def x_index(self, *, version: int | ArchiveVersion | None = None) -> tuple[Decimal, ...]:
        """The sorted metric midpoint-X keys of a version (the spatial index)."""
        archive_version = self._resolve_version(version)
        self._x_sorted_entries(archive_version)
        return self._x_index_cache[archive_version.number][0]


def _counter(source: Any, attribute_names: tuple[str, ...]) -> int:
    for name in attribute_names:
        value = getattr(source, name, None)
        if isinstance(value, int):
            return value
    return 0


def _physical_number(header: Any, trace_index: int) -> int:
    """Physical trace number from ``file_sequence_num`` with index fallback."""
    value = _header_field(header, "file_sequence_num")
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0
    return number if number > 0 else trace_index + 1


# ---------------------------------------------------------------------------
# Manifest JSON interchange (signed correction lists as files/messages)
# ---------------------------------------------------------------------------

def manifest_to_dict(manifest: CorrectionManifest) -> dict[str, Any]:
    operations: list[dict[str, Any]] = []
    for operation in manifest.operations:
        if isinstance(operation, HeaderAmendment):
            operations.append({
                "op": "amend_header",
                "volume_id": operation.volume_id,
                "physical_number": operation.physical_number,
                "changes": {key: _json_safe(value) for key, value in operation.changes.items()},
                "note": operation.note,
            })
        else:
            operations.append({
                "op": "withdraw_trace",
                "volume_id": operation.volume_id,
                "physical_number": operation.physical_number,
                "reason": operation.reason,
            })
    return {
        "manifest_id": manifest.manifest_id,
        "signed_by": manifest.signed_by,
        "signature": manifest.signature,
        "signed_at": manifest.signed_at,
        "operations": operations,
    }


def manifest_from_dict(data: Mapping[str, Any]) -> CorrectionManifest:
    operations: list[CorrectionOperation] = []
    for item in data["operations"]:
        op_name = item["op"]
        if op_name == "amend_header":
            operations.append(HeaderAmendment(
                volume_id=item["volume_id"],
                physical_number=int(item["physical_number"]),
                changes=dict(item.get("changes", {})),
                note=item.get("note", ""),
            ))
        elif op_name == "withdraw_trace":
            operations.append(TraceWithdrawal(
                volume_id=item["volume_id"],
                physical_number=int(item["physical_number"]),
                reason=item.get("reason", ""),
            ))
        else:
            raise ValueError("Unknown correction operation {!r}".format(op_name))
    return CorrectionManifest(
        manifest_id=data["manifest_id"],
        operations=tuple(operations),
        signed_by=data.get("signed_by", ""),
        signature=data.get("signature", ""),
        signed_at=data.get("signed_at"),
    )


def dump_manifest_json(manifest: CorrectionManifest) -> str:
    return json.dumps(manifest_to_dict(manifest), ensure_ascii=False, indent=2, sort_keys=True)


def load_manifest_json(text: str) -> CorrectionManifest:
    return manifest_from_dict(json.loads(text))


__all__ = [
    "INTERNATIONAL_FOOT_METRES",
    "ANGULAR_COORDINATE_UNIT_CODES",
    "COORDINATE_FIELD_NAMES",
    "MarineArchiveError",
    "DuplicateVolumeError",
    "DuplicateManifestError",
    "UnknownPhysicalTraceError",
    "TraceWithdrawnError",
    "UnsignedCorrectionManifestError",
    "InvalidCorrectionSignatureError",
    "ArchiveNotBuiltError",
    "EndorsedUnit",
    "ReelClassification",
    "TraceHeaderSource",
    "CountingTraceSource",
    "to_decimal",
    "apply_xy_scalar",
    "snapshot_header_fields",
    "known_field_names",
    "coerce_endorsed_unit",
    "PhysicalTraceRef",
    "MetricWindow",
    "MidpointResolution",
    "resolve_midpoint",
    "ReelInput",
    "UnverifiedTrace",
    "UnverifiedReel",
    "IndexEntry",
    "WithdrawalRecord",
    "ArchiveVersion",
    "TraceHit",
    "QueryResult",
    "HeaderAmendment",
    "TraceWithdrawal",
    "CorrectionOperation",
    "CorrectionManifest",
    "canonical_manifest_payload",
    "sign_manifest",
    "verify_manifest_signature",
    "manifest_to_dict",
    "manifest_from_dict",
    "dump_manifest_json",
    "load_manifest_json",
    "MarineArchive",
]
