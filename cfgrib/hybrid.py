"""Hybrid half-level pressure calibration for revisioned GRIB shards.

A GRIB message reported on ``typeOfLevel == "hybrid"`` only carries the
integer half-level number ``h`` of the hybrid (sigma-pressure) vertical
coordinate.  The physical pressure of that half-level is::

    P(h) = A(h) + B(h) * Ps

where ``A(h)`` and ``B(h)`` are the hybrid coordinate coefficients confirmed
by the coefficient messages of the **same** ensemble member and forecast run
(场次), and ``Ps`` is the surface pressure confirmed by that member's own
surface-pressure message.  Two members may report the same ``h`` while their
``A``/``B`` tables and their ``Ps`` values differ, so the plain cfgrib array
view (where equal level numbers line up side by side along the ``number``
dimension) is not enough to obtain physical pressure.

This module provides the archive-side calibration ledger:

* :class:`HybridArchive` ingests GRIB shards and answers
  :meth:`HybridArchive.query` with a fully evidenced :class:`PressureReading`;
  scanning reads message headers for every message but only decodes the small
  coefficient / surface-pressure component messages, never the forecast
  fields, and queries are in-memory lookups;
* shard revision numbers (改版号) and ordering (先后) are carried by
  :class:`ShardRef` and used to fold later deliveries over earlier ones, while
  every winning evidence keeps its own shard and message location;
* missing ``A``, ``B`` or ``Ps`` evidence is reported as structured
  :class:`EvidenceGap` items scoped to the exact member / run / half-level;
  evidence is never borrowed from another member, run or half-level;
* coefficient state is shared only between tables whose exact content
  fingerprint is identical (:class:`CalibrationRegistry`);
* every reading exposes the used half-level, the original units, the
  coefficient table identity and the location of the surface value.

Role identification is driven by :class:`RoleProfile`.  The canonical writer
used by the bundled tests and demo tags the ``A`` and ``B`` component
messages with the raw GRIB2 parameter codes ``(discipline=0, category=3,
number=240)`` and ``(0, 3, 241)`` respectively; surface pressure uses the
standard Pressure code ``(0, 3, 0)`` / ``paramId=134``.  Site-specific
encodings can be added through a custom :class:`RoleProfile`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import typing as T

import attr
import numpy as np

try:
    import eccodes  # type: ignore
except ImportError:  # pragma: no cover
    eccodes = None  # type: ignore


ROLE_A = "A"
ROLE_B = "B"
ROLE_PS = "Ps"
ROLE_DATA = "data"

FORMULA_TEXT = "P = A + B * Ps"

CANONICAL_A_CODE = (0, 3, 240)
CANONICAL_B_CODE = (0, 3, 241)
PRESSURE_CODE = (0, 3, 0)
PRESSURE_PARAM_IDS = (134,)

GAP_MISSING_A = "missing_coefficient_A"
GAP_MISSING_B = "missing_coefficient_B"
GAP_MISSING_PS = "missing_surface_pressure"
GAP_MISSING_LEVEL_LABEL = "missing_level_label"
GAP_NO_RUN = "no_evidence_for_run"
GAP_AMBIGUOUS_RUN = "ambiguous_run"

MISSING_LONG_SENTINEL = 2147483647

_PRESSURE_UNIT_CANONICAL = {
    "pa": "Pa",
    "pascal": "Pa",
    "pascals": "Pa",
    "hpa": "hPa",
    "hectopascal": "hPa",
    "hectopascals": "hPa",
    "kpa": "kPa",
    "kilopascal": "kPa",
    "kilopascals": "kPa",
    "mbar": "mbar",
    "millibar": "mbar",
    "millibars": "mbar",
    "mb": "mbar",
    "bar": "bar",
}


class HybridPressureError(Exception):
    """Base class for hybrid pressure calibration errors."""


class EvidenceMissingError(HybridPressureError):
    """Raised by strict queries when the evidence for a reading is incomplete."""

    def __init__(self, reading: "PressureReading") -> None:
        self.reading = reading
        self.gaps = list(reading.gaps)
        codes = ", ".join(gap.code for gap in self.gaps) or "unknown"
        super().__init__(
            "Hybrid pressure evidence incomplete for member=%r level=%s: %s"
            % (reading.member, reading.level, codes)
        )


def _json_safe(value: T.Any) -> T.Any:
    if isinstance(value, (np.generic,)):
        return _json_safe(value.item())
    if isinstance(value, (np.ndarray,)):
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return value.decode("ascii", errors="replace")
    if isinstance(value, float) and (np.isnan(value) or np.isinf(value)):
        return None
    return value


@attr.frozen
class MessageLocation:
    """Physical location of a GRIB message inside a shard file."""

    path: str
    message_index: int
    offset: int
    edition: T.Optional[int] = None
    keys: T.Dict[str, T.Any] = attr.Factory(dict)

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "path": self.path,
            "message_index": self.message_index,
            "offset": self.offset,
            "edition": self.edition,
            "keys": _json_safe(self.keys),
        }


@attr.frozen
class RunKey:
    """Identity of a forecast run / 场次: member plus reference time and step."""

    member: T.Any
    data_date: T.Optional[int] = None
    data_time: T.Optional[int] = None
    step: T.Optional[str] = None

    @property
    def identity(self) -> T.Tuple[T.Any, T.Optional[int], T.Optional[int], T.Optional[str]]:
        return (self.member, self.data_date, self.data_time, self.step)

    def matches(
        self,
        member: T.Any = None,
        data_date: T.Optional[int] = None,
        data_time: T.Optional[int] = None,
        step: T.Optional[str] = None,
    ) -> bool:
        if member is not None and member != self.member:
            return False
        if data_date is not None:
            if self.data_date is None or int(data_date) != int(self.data_date):
                return False
        if data_time is not None:
            if self.data_time is None or int(data_time) != int(self.data_time):
                return False
        if step is not None and str(step) != str(self.step or ""):
            return False
        return True

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "member": _json_safe(self.member),
            "data_date": self.data_date,
            "data_time": self.data_time,
            "step": self.step,
        }


@attr.frozen
class ShardRef:
    """Archive shard identity with its revision number and delivery order."""

    shard_id: str
    path: str
    revision: int
    order: int
    kind: str = "full"
    sidecar: T.Optional[str] = None

    @property
    def precedence(self) -> T.Tuple[int, int]:
        """Later delivery order wins; revision breaks ties within one order."""
        return (int(self.order), int(self.revision))

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "shard_id": self.shard_id,
            "path": self.path,
            "revision": self.revision,
            "order": self.order,
            "kind": self.kind,
            "sidecar": self.sidecar,
            "precedence": list(self.precedence),
        }


@attr.frozen
class Evidence:
    """One confirmed coefficient or surface-pressure value from one message."""

    role: str
    value: float
    units: str
    location: MessageLocation
    run: RunKey
    level: T.Optional[int]
    shard: T.Optional[ShardRef] = None
    label_status: str = "labeled"
    matched_by: str = ""
    value_count: int = 1
    constant: bool = True

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "role": self.role,
            "value": _json_safe(self.value),
            "units": self.units,
            "level": self.level,
            "label_status": self.label_status,
            "matched_by": self.matched_by,
            "value_count": self.value_count,
            "constant": self.constant,
            "location": self.location.to_dict(),
            "run": self.run.to_dict(),
            "shard": self.shard.to_dict() if self.shard is not None else None,
        }


@attr.frozen
class EvidenceGap:
    """A structured report of missing or unresolvable calibration evidence."""

    code: str
    message: str
    run: RunKey
    level: T.Optional[int]
    role: T.Optional[str] = None
    location: T.Optional[MessageLocation] = None
    detail: T.Dict[str, T.Any] = attr.Factory(dict)

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "code": self.code,
            "message": self.message,
            "run": self.run.to_dict(),
            "level": self.level,
            "role": self.role,
            "location": self.location.to_dict() if self.location is not None else None,
            "detail": _json_safe(self.detail),
        }


@attr.frozen
class RoleRule:
    """A single GRIB-message role matching rule."""

    role: str
    name_regexes: T.Tuple[str, ...] = ()
    codes: T.Tuple[T.Tuple[int, int, int], ...] = ()
    param_ids: T.Tuple[int, ...] = ()
    level_types: T.Tuple[str, ...] = ()


@attr.frozen
class RoleProfile:
    """Ordered role classification rules; first matching rule wins."""

    rules: T.Tuple[RoleRule, ...] = ()


DEFAULT_ROLE_PROFILE = RoleProfile(
    rules=(
        RoleRule(
            ROLE_A,
            name_regexes=(
                r"hybrid[\s_\-]*a(?:coefficient)?$",
                r"^a[\s_\-]*coefficient$",
                r"coefficient[\s_\-]*a$",
                r"^hyba$",
                r"^coef?a$",
            ),
            codes=(CANONICAL_A_CODE,),
        ),
        RoleRule(
            ROLE_B,
            name_regexes=(
                r"hybrid[\s_\-]*b(?:coefficient)?$",
                r"^b[\s_\-]*coefficient$",
                r"coefficient[\s_\-]*b$",
                r"^hybb$",
                r"^coef?b$",
            ),
            codes=(CANONICAL_B_CODE,),
        ),
        RoleRule(
            ROLE_PS,
            name_regexes=(
                r"^surface[\s_\-]*pressure$",
                r"^sp$",
                r"^ps$",
            ),
            codes=(PRESSURE_CODE,),
            param_ids=PRESSURE_PARAM_IDS,
            level_types=("surface",),
        ),
    )
)


def _as_int(value: T.Any) -> T.Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _normalize_units(units: T.Optional[str]) -> str:
    if units is None:
        return "unknown"
    text = str(units).strip()
    return text or "unknown"


def pressure_unit_family(units: T.Optional[str]) -> T.Optional[str]:
    """Return the canonical pressure unit name when ``units`` is a pressure unit."""
    if not units:
        return None
    key = re.sub(r"[\s/]+", "", str(units).lower())
    return _PRESSURE_UNIT_CANONICAL.get(key)


def evaluate_hybrid_pressure(a: T.Any, b: T.Any, surface_pressure: T.Any) -> float:
    """Evaluate the confirmed hybrid half-level formula ``P = A + B * Ps``."""
    return float(a) + float(b) * float(surface_pressure)


def _float_fingerprint_value(value: float) -> str:
    return struct.pack("<d", float(value)).hex()


@attr.frozen
class LevelCoefficients:
    """A/B coefficients confirmed for one half-level of one run."""

    level: int
    a: T.Optional[Evidence] = None
    b: T.Optional[Evidence] = None


class CoefficientTable:
    """Exact coefficient table for one member/run binding.

    The fingerprint covers the half-level labels and the exact decoded
    ``A``/``B`` values plus their original units.  Tables with the same
    fingerprint are the only tables allowed to share calibration state.
    """

    def __init__(self, run: RunKey, levels: T.Mapping[int, LevelCoefficients]) -> None:
        self.run = run
        self.levels = dict(sorted(levels.items()))
        self.fingerprint = self._compute_fingerprint(self.levels)
        self.table_id = self.fingerprint[:16]
        self.units = {
            role: evidence.units
            for entry in self.levels.values()
            for role, evidence in ((ROLE_A, entry.a), (ROLE_B, entry.b))
            if evidence is not None
        }

    @staticmethod
    def _compute_fingerprint(levels: T.Mapping[int, LevelCoefficients]) -> str:
        payload = []
        for level, entry in sorted(levels.items()):
            row: T.List[T.Any] = [int(level)]
            for evidence in (entry.a, entry.b):
                if evidence is None:
                    row.extend([None, None, None])
                else:
                    row.extend(
                        [
                            _float_fingerprint_value(evidence.value),
                            str(evidence.units),
                            evidence.label_status,
                        ]
                    )
            payload.append(row)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def exactly_matches(self, other: "CoefficientTable") -> bool:
        """True only when every coefficient value, unit and label is identical."""
        return self.fingerprint == other.fingerprint

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "table_id": self.table_id,
            "fingerprint": self.fingerprint,
            "run": self.run.to_dict(),
            "units": dict(self.units),
            "levels": [
                {
                    "level": level,
                    "a": entry.a.to_dict() if entry.a is not None else None,
                    "b": entry.b.to_dict() if entry.b is not None else None,
                }
                for level, entry in self.levels.items()
            ],
        }


class CalibrationRegistry:
    """Share one calibration state object per exact coefficient fingerprint."""

    def __init__(self) -> None:
        self._tables: T.Dict[str, CoefficientTable] = {}

    def register(self, table: CoefficientTable) -> T.Tuple[CoefficientTable, bool]:
        existing = self._tables.get(table.fingerprint)
        if existing is None:
            self._tables[table.fingerprint] = table
            return table, False
        return existing, True

    def get(self, fingerprint: str) -> T.Optional[CoefficientTable]:
        return self._tables.get(fingerprint)

    def fingerprints(self) -> T.List[str]:
        return sorted(self._tables)


@attr.frozen
class PressureReading:
    """Fully evidenced pressure result for one member/run/half-level query."""

    member: T.Any
    run: RunKey
    level: int
    status: str
    formula: str = FORMULA_TEXT
    pressure: T.Optional[float] = None
    pressure_units: T.Optional[str] = None
    a: T.Optional[float] = None
    b: T.Optional[float] = None
    ps: T.Optional[float] = None
    a_units: T.Optional[str] = None
    b_units: T.Optional[str] = None
    ps_units: T.Optional[str] = None
    coefficient_table_id: T.Optional[str] = None
    coefficient_fingerprint: T.Optional[str] = None
    calibration_shared: bool = False
    shared_with: T.List[RunKey] = attr.Factory(list)
    coefficient_evidence: T.Dict[str, Evidence] = attr.Factory(dict)
    surface_evidence: T.Optional[Evidence] = None
    gaps: T.List[EvidenceGap] = attr.Factory(list)
    warnings: T.List[str] = attr.Factory(list)
    shards: T.List[ShardRef] = attr.Factory(list)
    validity: T.Dict[str, T.Any] = attr.Factory(dict)
    member_label: T.Optional[str] = None

    @property
    def valid(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "status": self.status,
            "valid": self.valid,
            "member": _json_safe(self.member),
            "member_label": self.member_label,
            "run": self.run.to_dict(),
            "half_level": self.level,
            "formula": self.formula,
            "pressure": _json_safe(self.pressure),
            "pressure_units": self.pressure_units,
            "inputs": {
                "A": {"value": _json_safe(self.a), "units": self.a_units},
                "B": {"value": _json_safe(self.b), "units": self.b_units},
                "Ps": {"value": _json_safe(self.ps), "units": self.ps_units},
            },
            "coefficient_table": {
                "table_id": self.coefficient_table_id,
                "fingerprint": self.coefficient_fingerprint,
                "calibration_shared": self.calibration_shared,
                "shared_with": [run.to_dict() for run in self.shared_with],
            },
            "coefficient_evidence": {
                role: evidence.to_dict() for role, evidence in sorted(self.coefficient_evidence.items())
            },
            "surface_evidence": self.surface_evidence.to_dict() if self.surface_evidence is not None else None,
            "shards": [shard.to_dict() for shard in self.shards],
            "gaps": [gap.to_dict() for gap in self.gaps],
            "warnings": list(self.warnings),
            "validity": _json_safe(self.validity),
        }

    def to_json(self, indent: T.Optional[int] = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def _header_snapshot(gid: T.Any) -> T.Dict[str, T.Any]:
    keys = (
        "editionNumber",
        "centre",
        "gridType",
        "paramId",
        "paramIdECMF",
        "shortName",
        "name",
        "parameterName",
        "parameterCategory",
        "parameterNumber",
        "discipline",
        "units",
        "parameterUnits",
        "typeOfLevel",
        "level",
        "typeOfFirstFixedSurface",
        "nameOfFirstFixedSurface",
        "scaledValueOfFirstFixedSurface",
        "scaleFactorOfFirstFixedSurface",
        "typeOfSecondFixedSurface",
        "number",
        "perturbationNumber",
        "dataDate",
        "dataTime",
        "stepRange",
        "step",
        "offset",
        "Ni",
        "Nj",
        "numberOfDataPoints",
        "bitmapPresent",
        "tablesVersion",
    )
    snapshot: T.Dict[str, T.Any] = {}
    for key in keys:
        try:
            snapshot[key] = eccodes.codes_get(gid, key)
        except Exception:
            continue
    return snapshot


def classify_header(header: T.Mapping[str, T.Any], profile: RoleProfile = DEFAULT_ROLE_PROFILE) -> T.Tuple[T.Optional[str], str]:
    """Classify a message header into ``A``/``B``/``Ps``/``None``.

    Rules are evaluated in profile order; parameter codes and ids are exact
    matches, name rules are regular expressions against lower-cased names.
    """
    short_name = str(header.get("shortName") or "").lower()
    full_name = str(header.get("name") or header.get("parameterName") or "").lower()
    level_type = str(header.get("typeOfLevel") or "").lower()
    code = (
        _as_int(header.get("discipline")),
        _as_int(header.get("parameterCategory")),
        _as_int(header.get("parameterNumber")),
    )
    param_id = _as_int(header.get("paramId"))

    for rule in profile.rules:
        if rule.level_types and level_type not in {item.lower() for item in rule.level_types}:
            continue
        if rule.param_ids and param_id in rule.param_ids:
            return rule.role, "paramId"
        if rule.codes and code in rule.codes:
            return rule.role, "parameterCode"
        for pattern in rule.name_regexes:
            if re.search(pattern, short_name) or re.search(pattern, full_name):
                return rule.role, "name"
    return None, ""


def _run_from_header(header: T.Mapping[str, T.Any], member_override: T.Any = None) -> RunKey:
    member = member_override
    if member is None:
        member = header.get("number")
    if member is None:
        member = header.get("perturbationNumber")
    step = header.get("stepRange")
    if step is None:
        step = header.get("step")
    return RunKey(
        member=_json_safe(member),
        data_date=_as_int(header.get("dataDate")),
        data_time=_as_int(header.get("dataTime")),
        step=None if step is None else str(step),
    )


def _level_from_header(header: T.Mapping[str, T.Any], role: str) -> T.Tuple[T.Optional[int], str]:
    if role == ROLE_PS:
        return 0, "labeled"
    raw_scaled = header.get("scaledValueOfFirstFixedSurface")
    raw_int = _as_int(raw_scaled)
    if raw_int is not None and raw_int >= MISSING_LONG_SENTINEL:
        return None, "missing_label"
    surface_type = header.get("typeOfFirstFixedSurface")
    if str(surface_type) in ("255", "missing"):
        return None, "missing_label"
    level = header.get("level")
    level_int = _as_int(level)
    if level is None or level_int is None:
        return None, "missing_label"
    return level_int, "labeled"


def _scalar_values(gid: T.Any) -> T.Tuple[T.Optional[float], int, bool]:
    array = eccodes.codes_get_array(gid, "values")
    values = np.asarray(array, dtype=np.float64).reshape(-1)
    if values.size == 0:
        return None, 0, True
    first = float(values[0])
    constant = bool(np.all(values == values[0]))
    return first, int(values.size), constant


def scan_shard(
    path: str,
    shard: ShardRef,
    profile: RoleProfile = DEFAULT_ROLE_PROFILE,
) -> T.List[Evidence]:
    """Scan one GRIB shard and extract confirmed A/B/Ps evidence.

    All messages are read at header level; only messages classified as
    coefficient or surface-pressure components have their data section decoded.
    Forecast data fields are never decoded here.
    """
    if eccodes is None:  # pragma: no cover
        raise HybridPressureError("the eccodes Python package is required to scan GRIB shards")

    evidence: T.List[Evidence] = []
    with open(path, "rb") as handle:
        message_index = 0
        while True:
            try:
                gid = eccodes.codes_grib_new_from_file(handle)
            except Exception as exc:  # pragma: no cover - defensive around corrupt files
                raise HybridPressureError("failed to read GRIB message in %r: %s" % (path, exc)) from exc
            if gid is None:
                break
            message_index += 1
            try:
                header = _header_snapshot(gid)
                offset = _as_int(header.get("offset"))
                if offset is None:
                    offset = -1
                location = MessageLocation(
                    path=os.path.abspath(path),
                    message_index=message_index,
                    offset=offset,
                    edition=_as_int(header.get("editionNumber")),
                    keys=header,
                )
                role, matched_by = classify_header(header, profile)
                if role is None or role == ROLE_DATA:
                    continue
                value, value_count, constant = _scalar_values(gid)
                if value is None:
                    continue
                run = _run_from_header(header)
                level, label_status = _level_from_header(header, role)
                units = _normalize_units(header.get("units") or header.get("parameterUnits"))
                evidence.append(
                    Evidence(
                        role=role,
                        value=value,
                        units=units,
                        location=location,
                        run=run,
                        level=level,
                        shard=shard,
                        label_status=label_status,
                        matched_by=matched_by,
                        value_count=value_count,
                        constant=constant,
                    )
                )
            finally:
                eccodes.codes_release(gid)
    return evidence


def _winner(entries: T.Sequence[Evidence]) -> Evidence:
    """Resolve the winning evidence using shard precedence, stable on ties."""
    return max(entries, key=lambda item: item.shard.precedence if item.shard is not None else (0, 0))


class HybridArchive:
    """Archive of revisioned GRIB shards with per-member/run calibration ledger."""

    def __init__(
        self,
        profile: T.Optional[RoleProfile] = None,
        member_labels: T.Optional[T.Mapping[T.Any, str]] = None,
    ) -> None:
        self.profile = profile or DEFAULT_ROLE_PROFILE
        self.member_labels: T.Dict[T.Any, str] = self._normalize_labels(member_labels or {})
        self.shards: T.List[ShardRef] = []
        self.evidence: T.List[Evidence] = []
        self.registry = CalibrationRegistry()

    @classmethod
    def load(
        cls,
        path: str,
        profile: T.Optional[RoleProfile] = None,
        member_labels: T.Optional[T.Mapping[T.Any, str]] = None,
        revision: T.Optional[int] = None,
        order: T.Optional[int] = None,
    ) -> "HybridArchive":
        """Load a single GRIB file or every ``*.grib*`` file in a directory.

        Shard ``revision``/``order`` are taken from explicit arguments or a
        ``<path>.shard.json`` sidecar; directory loads order files by name and
        assign sequence numbers.
        """
        archive = cls(profile=profile, member_labels=member_labels)
        if os.path.isdir(path):
            names = sorted(
                name
                for name in os.listdir(path)
                if name.lower().endswith((".grib", ".grib1", ".grib2", ".grb", ".grb2"))
            )
            for index, name in enumerate(names, start=1):
                archive.add_grib(os.path.join(path, name), order=index)
        else:
            archive.add_grib(path, revision=revision, order=order)
        return archive

    @staticmethod
    def _normalize_labels(labels: T.Mapping[T.Any, str]) -> T.Dict[T.Any, str]:
        normalized: T.Dict[T.Any, str] = {}
        for key, label in labels.items():
            text_key = str(key)
            normalized[int(text_key) if text_key.isdigit() else key] = str(label)
        return normalized

    def add_grib(
        self,
        path: str,
        *,
        shard_id: T.Optional[str] = None,
        revision: T.Optional[int] = None,
        order: T.Optional[int] = None,
        kind: str = "full",
        profile: T.Optional[RoleProfile] = None,
        sidecar: bool = True,
    ) -> ShardRef:
        """Ingest one GRIB shard and register its revision/order metadata."""
        sidecar_path: T.Optional[str] = None
        sidecar_data: T.Dict[str, T.Any] = {}
        if sidecar:
            candidates = (path + ".shard.json", os.path.splitext(path)[0] + ".shard.json")
            for candidate in candidates:
                if os.path.isfile(candidate):
                    sidecar_path = candidate
                    with open(candidate, "r", encoding="utf-8") as handle:
                        sidecar_data = json.load(handle)
                    break

        labels = sidecar_data.get("member_labels")
        if isinstance(labels, dict):
            self.member_labels.update(self._normalize_labels(labels))

        resolved_revision = int(revision if revision is not None else sidecar_data.get("revision", 1))
        resolved_order = int(order if order is not None else sidecar_data.get("order", len(self.shards) + 1))
        resolved_id = shard_id or str(sidecar_data.get("shard_id") or os.path.basename(path))
        resolved_kind = str(sidecar_data.get("kind") or kind)

        ref = ShardRef(
            shard_id=resolved_id,
            path=os.path.abspath(path),
            revision=resolved_revision,
            order=resolved_order,
            kind=resolved_kind,
            sidecar=os.path.abspath(sidecar_path) if sidecar_path else None,
        )
        self.shards.append(ref)
        self.evidence.extend(scan_shard(path, ref, profile or self.profile))
        return ref

    def add_evidence(self, evidence: Evidence) -> None:
        """Add programmatically confirmed evidence (advanced/sidecar ingestion)."""
        self.evidence.append(evidence)

    def _resolve_member_id(self, member: T.Any) -> T.Any:
        if member in self.member_labels:
            return member
        for member_id, label in self.member_labels.items():
            if str(label) == str(member):
                return member_id
        if isinstance(member, str) and member.isdigit():
            return int(member)
        return member

    def runs(self) -> T.List[RunKey]:
        return sorted({evidence.run for evidence in self.evidence}, key=lambda run: run.identity)

    def _filtered_evidence(self, revision: T.Optional[int]) -> T.List[Evidence]:
        if revision is None:
            return list(self.evidence)
        return [
            evidence
            for evidence in self.evidence
            if evidence.shard is not None and evidence.shard.revision == int(revision)
        ]

    def _ledger(self, evidence_set: T.Sequence[Evidence]) -> T.Dict[T.Tuple[RunKey, T.Optional[int], str], T.List[Evidence]]:
        ledger: T.Dict[T.Tuple[RunKey, T.Optional[int], str], T.List[Evidence]] = {}
        for evidence in evidence_set:
            ledger.setdefault((evidence.run, evidence.level, evidence.role), []).append(evidence)
        return ledger

    def _matching_runs(
        self,
        member: T.Any,
        run: T.Optional[RunKey],
        data_date: T.Optional[int],
        data_time: T.Optional[int],
        step: T.Optional[str],
        evidence_set: T.Sequence[Evidence],
    ) -> T.List[RunKey]:
        member_id = self._resolve_member_id(member)
        date_filter = data_date if data_date is not None else (run.data_date if run is not None else None)
        time_filter = data_time if data_time is not None else (run.data_time if run is not None else None)
        step_filter = step if step is not None else (run.step if run is not None else None)
        runs = sorted({evidence.run for evidence in evidence_set}, key=lambda item: item.identity)
        return [
            candidate
            for candidate in runs
            if candidate.matches(
                member=member_id,
                data_date=date_filter,
                data_time=time_filter,
                step=step_filter,
            )
        ]

    def coefficient_tables(self, revision: T.Optional[int] = None) -> T.Dict[RunKey, CoefficientTable]:
        """Build the exact coefficient table for every run from winning evidence."""
        evidence_set = self._filtered_evidence(revision)
        ledger = self._ledger(evidence_set)
        tables: T.Dict[RunKey, CoefficientTable] = {}
        runs = sorted({evidence.run for evidence in evidence_set}, key=lambda run: run.identity)
        for run in runs:
            levels: T.Dict[int, LevelCoefficients] = {}
            level_numbers = {
                level
                for (candidate_run, level, role) in ledger
                if candidate_run == run and level is not None and role in (ROLE_A, ROLE_B)
            }
            for level in sorted(level_numbers):
                a_entries = ledger.get((run, level, ROLE_A), [])
                b_entries = ledger.get((run, level, ROLE_B), [])
                a_evidence = _winner(a_entries) if a_entries else None
                b_evidence = _winner(b_entries) if b_entries else None
                levels[level] = LevelCoefficients(level=level, a=a_evidence, b=b_evidence)
            if levels:
                tables[run] = CoefficientTable(run=run, levels=levels)
        for table in tables.values():
            self.registry.register(table)
        return tables

    def query(
        self,
        *,
        member: T.Any,
        level: int,
        run: T.Optional[RunKey] = None,
        data_date: T.Optional[int] = None,
        data_time: T.Optional[int] = None,
        step: T.Optional[str] = None,
        revision: T.Optional[int] = None,
    ) -> PressureReading:
        """Compute the evidenced pressure for one member/run/half-level query.

        Missing evidence never raises here; the returned
        :class:`PressureReading` has ``status="incomplete"`` and structured
        ``gaps``.  Use :meth:`pressure` for a strict numeric API.
        """
        level_int = int(level)
        evidence_set = self._filtered_evidence(revision)
        ledger = self._ledger(evidence_set)
        member_id = self._resolve_member_id(member)
        member_label = self.member_labels.get(member_id) or self.member_labels.get(member)

        matching_runs = self._matching_runs(member, run, data_date, data_time, step, evidence_set)
        if len(matching_runs) > 1:
            run_key = run or RunKey(member=member_id, data_date=data_date, data_time=data_time, step=step)
            gap = EvidenceGap(
                code=GAP_AMBIGUOUS_RUN,
                message="multiple forecast runs match member=%r filters=%r; specify data_date/data_time/step"
                % (member_id, (data_date, data_time, step)),
                run=run_key,
                level=level_int,
            )
            return self._incomplete_reading(
                member=member_id,
                member_label=member_label,
                run=run_key,
                level=level_int,
                gaps=[gap],
            )
        if not matching_runs:
            run_key = run or RunKey(
                member=member_id,
                data_date=data_date,
                data_time=data_time,
                step=str(step) if step is not None else None,
            )
            gap = EvidenceGap(
                code=GAP_NO_RUN,
                message="no GRIB evidence found for member=%r run=%r" % (member_id, run_key.to_dict()),
                run=run_key,
                level=level_int,
            )
            return self._incomplete_reading(
                member=member_id,
                member_label=member_label,
                run=run_key,
                level=level_int,
                gaps=[gap],
            )

        run_key = matching_runs[0]

        def entries_for(role: str, queried_level: T.Optional[int]) -> T.List[Evidence]:
            return ledger.get((run_key, queried_level, role), [])

        a_entries = entries_for(ROLE_A, level_int)
        b_entries = entries_for(ROLE_B, level_int)
        ps_entries = entries_for(ROLE_PS, 0) or entries_for(ROLE_PS, None)
        unlabeled_a = entries_for(ROLE_A, None)
        unlabeled_b = entries_for(ROLE_B, None)

        a_evidence = _winner(a_entries) if a_entries else None
        b_evidence = _winner(b_entries) if b_entries else None
        ps_evidence = _winner(ps_entries) if ps_entries else None

        gaps: T.List[EvidenceGap] = []
        involved: T.List[Evidence] = []

        def add_role_gaps(
            role: str,
            confirmed: T.Optional[Evidence],
            unlabeled: T.Sequence[Evidence],
            missing_code: str,
        ) -> None:
            if confirmed is not None:
                involved.append(confirmed)
                if confirmed.label_status != "labeled":
                    gaps.append(
                        EvidenceGap(
                            code=GAP_MISSING_LEVEL_LABEL,
                            message="%s coefficient message at %s has no usable half-level label"
                            % (role, confirmed.location.path),
                            run=run_key,
                            level=level_int,
                            role=role,
                            location=confirmed.location,
                        )
                    )
                return
            gaps.append(
                EvidenceGap(
                    code=missing_code,
                    message="missing usable %s coefficient for member=%r run=%s half-level h=%d"
                    % (role, member_id, run_key.to_dict(), level_int),
                    run=run_key,
                    level=level_int,
                    role=role,
                )
            )
            # Unlabeled component messages of this role are reported as the
            # evidence defect they are; they are never attached to h and never
            # replaced by another half-level's coefficients.
            for unlabeled_evidence in unlabeled:
                involved.append(unlabeled_evidence)
                gaps.append(
                    EvidenceGap(
                        code=GAP_MISSING_LEVEL_LABEL,
                        message=(
                            "found %s component message (value=%r at %s message #%d) but its half-level "
                            "label is missing; it cannot be attached to h=%d and no other level's "
                            "coefficients may be used in its place"
                        )
                        % (
                            unlabeled_evidence.role,
                            unlabeled_evidence.value,
                            unlabeled_evidence.location.path,
                            unlabeled_evidence.location.message_index,
                            level_int,
                        ),
                        run=run_key,
                        level=level_int,
                        role=unlabeled_evidence.role,
                        location=unlabeled_evidence.location,
                        detail={"value": unlabeled_evidence.value, "matched_by": unlabeled_evidence.matched_by},
                    )
                )

        add_role_gaps(ROLE_A, a_evidence, unlabeled_a, GAP_MISSING_A)
        add_role_gaps(ROLE_B, b_evidence, unlabeled_b, GAP_MISSING_B)

        if ps_evidence is None:
            gaps.append(
                EvidenceGap(
                    code=GAP_MISSING_PS,
                    message="missing surface pressure Ps for member=%r run=%s; cannot borrow another member"
                    % (member_id, run_key.to_dict()),
                    run=run_key,
                    level=level_int,
                    role=ROLE_PS,
                )
            )
        else:
            involved.append(ps_evidence)

        tables = self.coefficient_tables(revision=revision)
        table = tables.get(run_key)
        table_id = table.table_id if table is not None else None
        fingerprint = table.fingerprint if table is not None else None
        shared_with: T.List[RunKey] = []
        calibration_shared = False
        if table is not None:
            shared_with = [
                other_run
                for other_run, other_table in tables.items()
                if other_table.fingerprint == table.fingerprint and other_run != run_key
            ]
            calibration_shared = bool(shared_with)
            self.registry.register(table)

        warnings: T.List[str] = []
        pressure: T.Optional[float] = None
        pressure_units: T.Optional[str] = None
        if not gaps and a_evidence is not None and b_evidence is not None and ps_evidence is not None:
            pressure = evaluate_hybrid_pressure(a_evidence.value, b_evidence.value, ps_evidence.value)
            a_family = pressure_unit_family(a_evidence.units)
            ps_family = pressure_unit_family(ps_evidence.units)
            if a_family is not None:
                pressure_units = a_family
            elif ps_family is not None:
                pressure_units = ps_family
            else:
                pressure_units = a_evidence.units if a_evidence.units != "unknown" else ps_evidence.units
                warnings.append(
                    "coefficient/Ps units are not standard pressure units (A=%r, B=%r, Ps=%r); "
                    "P is reported in the native message unit system"
                    % (a_evidence.units, b_evidence.units, ps_evidence.units)
                )
            if a_family and ps_family and a_family != ps_family:
                warnings.append(
                    "A units %r and Ps units %r differ; no conversion was applied to the raw confirmed values"
                    % (a_evidence.units, ps_evidence.units)
                )

        shard_refs: T.List[ShardRef] = []
        for evidence in involved:
            if evidence.shard is not None and evidence.shard not in shard_refs:
                shard_refs.append(evidence.shard)
        shard_refs.sort(key=lambda ref: ref.precedence)

        status = "ok" if not gaps else "incomplete"
        validity = {
            "complete": not gaps,
            "formula": FORMULA_TEXT,
            "half_level": level_int,
            "roles_required": [ROLE_A, ROLE_B, ROLE_PS],
            "roles_confirmed": [
                role
                for role, evidence in (
                    (ROLE_A, a_evidence),
                    (ROLE_B, b_evidence),
                    (ROLE_PS, ps_evidence),
                )
                if evidence is not None and evidence.label_status == "labeled"
            ],
            "gap_codes": [gap.code for gap in gaps],
            "revision_filter": revision,
        }

        return PressureReading(
            member=member_id,
            member_label=member_label,
            run=run_key,
            level=level_int,
            status=status,
            pressure=pressure,
            pressure_units=pressure_units,
            a=a_evidence.value if a_evidence is not None else None,
            b=b_evidence.value if b_evidence is not None else None,
            ps=ps_evidence.value if ps_evidence is not None else None,
            a_units=a_evidence.units if a_evidence is not None else None,
            b_units=b_evidence.units if b_evidence is not None else None,
            ps_units=ps_evidence.units if ps_evidence is not None else None,
            coefficient_table_id=table_id,
            coefficient_fingerprint=fingerprint,
            calibration_shared=calibration_shared,
            shared_with=shared_with,
            coefficient_evidence={
                role: evidence
                for role, evidence in ((ROLE_A, a_evidence), (ROLE_B, b_evidence))
                if evidence is not None
            },
            surface_evidence=ps_evidence,
            gaps=gaps,
            warnings=warnings,
            shards=shard_refs,
            validity=validity,
        )

    def _incomplete_reading(
        self,
        *,
        member: T.Any,
        member_label: T.Optional[str],
        run: RunKey,
        level: int,
        gaps: T.List[EvidenceGap],
    ) -> PressureReading:
        return PressureReading(
            member=member,
            member_label=member_label,
            run=run,
            level=level,
            status="incomplete",
            gaps=gaps,
            validity={
                "complete": False,
                "formula": FORMULA_TEXT,
                "half_level": level,
                "roles_required": [ROLE_A, ROLE_B, ROLE_PS],
                "roles_confirmed": [],
                "gap_codes": [gap.code for gap in gaps],
            },
        )

    def pressure(self, *, member: T.Any, level: int, **kwargs: T.Any) -> float:
        """Strict numeric query; raise :class:`EvidenceMissingError` on gaps."""
        reading = self.query(member=member, level=level, **kwargs)
        if not reading.valid or reading.pressure is None:
            raise EvidenceMissingError(reading)
        return reading.pressure

    def query_all(
        self,
        *,
        member: T.Optional[T.Any] = None,
        levels: T.Optional[T.Sequence[int]] = None,
        revision: T.Optional[int] = None,
    ) -> T.List[PressureReading]:
        """Query every member/run/level binding known to the archive."""
        evidence_set = self._filtered_evidence(revision)
        ledger = self._ledger(evidence_set)
        targets: T.List[T.Tuple[T.Any, RunKey, int]] = []
        for (run, level, role), entries in ledger.items():
            if role not in (ROLE_A, ROLE_B):
                continue
            if level is None:
                continue
            if member is not None and self._resolve_member_id(member) != run.member:
                continue
            if levels is not None and int(level) not in {int(item) for item in levels}:
                continue
            targets.append((run.member, run, int(level)))
        targets = sorted(set(targets), key=lambda item: (str(item[0]), item[1].identity, item[2]))
        return [
            self.query(member=target_member, level=target_level, run=run, revision=revision)
            for target_member, run, target_level in targets
        ]

    def manifest(self) -> T.Dict[str, T.Any]:
        """JSON-safe archive manifest with shards, runs and coefficient tables."""
        tables = self.coefficient_tables()
        role_counts: T.Dict[str, int] = {}
        for evidence in self.evidence:
            role_counts[evidence.role] = role_counts.get(evidence.role, 0) + 1
        return {
            "shards": [shard.to_dict() for shard in sorted(self.shards, key=lambda ref: ref.precedence)],
            "runs": [run.to_dict() for run in self.runs()],
            "member_labels": {str(key): str(value) for key, value in self.member_labels.items()},
            "evidence_counts": role_counts,
            "coefficient_tables": [table.to_dict() for table in sorted(tables.values(), key=lambda table: table.fingerprint)],
            "shared_calibration_fingerprints": self.registry.fingerprints(),
        }


def query_hybrid_pressure(
    path: str,
    *,
    member: T.Any,
    level: int,
    revision: T.Optional[int] = None,
    profile: T.Optional[RoleProfile] = None,
    **kwargs: T.Any,
) -> PressureReading:
    """Convenience one-shot query over a single GRIB file or shard directory."""
    archive = HybridArchive.load(path, profile=profile)
    return archive.query(member=member, level=level, revision=revision, **kwargs)


def run_key_from_xarray(dataset: T.Any) -> RunKey:
    """Build a :class:`RunKey` from a cfgrib/xarray dataset's ``time``/``step`` coords."""
    data_date = data_time = None
    step: T.Optional[str] = None
    if "time" in dataset.coords:
        time_values = np.asarray(dataset["time"].values)
        try:
            moment = np.datetime64(time_values).astype("datetime64[s]").item()
            data_date = int(moment.strftime("%Y%m%d"))
            data_time = int(moment.strftime("%H%M"))
        except (TypeError, ValueError, AttributeError):
            pass
    if "step" in dataset.coords:
        step_values = np.asarray(dataset["step"].values)
        try:
            hours = float(np.timedelta64(step_values, "ns") / np.timedelta64(1, "h"))
            step = str(int(round(hours)))
        except (TypeError, ValueError):
            step = str(step_values)
    return RunKey(member=None, data_date=data_date, data_time=data_time, step=step)


def pressure_dataarray(
    dataset: T.Any,
    archive: HybridArchive,
    *,
    member_dim: str = "number",
    level_coord: T.Optional[str] = None,
) -> T.Tuple[T.Any, T.List[PressureReading]]:
    """Align per-member hybrid pressures with a cfgrib ``xarray.Dataset`` view.

    Returns ``(pressure_da, readings)`` where ``pressure_da`` is a
    :class:`xarray.DataArray` with dims ``(member_dim, level_coord)`` and
    NaN for any query with missing evidence.  The original dataset arrays and
    their masks are never modified.
    """
    import xarray as xr

    run = run_key_from_xarray(dataset)
    if member_dim in dataset.dims:
        members = list(np.asarray(dataset[member_dim].values).tolist())
    else:
        members = [None]
    if level_coord is None:
        if "hybrid" in dataset.coords:
            level_coord = "hybrid"
        elif "level" in dataset.coords:
            level_coord = "level"
    if level_coord is not None and level_coord in dataset.coords:
        levels = [int(round(float(value))) for value in np.atleast_1d(np.asarray(dataset[level_coord].values))]
    else:
        levels = [None]

    data = np.full((len(members), len(levels)), np.nan, dtype=np.float64)
    readings: T.List[PressureReading] = []
    for row, member in enumerate(members):
        for column, level in enumerate(levels):
            if level is None:
                continue
            reading = archive.query(member=member, level=level, run=run)
            readings.append(reading)
            if reading.valid and reading.pressure is not None:
                data[row, column] = reading.pressure

    coord_name = level_coord or "half_level"
    pressure_da = xr.DataArray(
        data,
        dims=(member_dim, coord_name),
        coords={
            member_dim: np.asarray(members),
            coord_name: np.asarray(levels, dtype=np.float64),
        },
        attrs={
            "formula": FORMULA_TEXT,
            "standard_name": "air_pressure",
            "long_name": "hybrid half-level pressure from per-member A/B coefficients and surface pressure",
            "units": readings[0].pressure_units if readings and readings[0].pressure_units else "native",
            "cfgrib_hybrid_calibration": "cfgrib.hybrid.HybridArchive",
        },
    )
    return pressure_da, readings


# Conventional aliases for callers that prefer the task vocabulary.
hybrid_pressure = evaluate_hybrid_pressure
compute_hybrid_pressure = evaluate_hybrid_pressure
HybridCalibrationArchive = HybridArchive
HybridPressureResult = PressureReading
MissingEvidence = EvidenceGap
CalibrationTable = CoefficientTable
HybridCalibrationTable = CoefficientTable


def open_hybrid_archive(path: str, **kwargs: T.Any) -> HybridArchive:
    """Open a GRIB file or shard directory as a :class:`HybridArchive`."""
    return HybridArchive.load(path, **kwargs)


def build_hybrid_pressure(path: str, *, member: T.Any, level: int, **kwargs: T.Any) -> PressureReading:
    """One-shot hybrid pressure query over a GRIB file or shard directory."""
    return query_hybrid_pressure(path, member=member, level=level, **kwargs)
