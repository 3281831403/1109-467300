"""Independent re-verification of archived HyperLogLog register snapshots.

The regular :class:`~datasketch.hyperloglog.HyperLogLog` constructor trusts
imported registers and its ``count()`` method keeps the historical estimation
logic untouched. This module adds a separate, read-only audit entry point for
old warehouse partitions whose surviving state is nothing but the register
array.

Each archived snapshot may carry a trustworthy mode declaration recovered
next to the archive:

* :attr:`HLLMode.HLL32` - the original 32-bit HyperLogLog
  (:class:`~datasketch.hyperloglog.HyperLogLog`), or
* :attr:`HLLMode.HLL64` - the 64-bit HyperLogLog++
  (:class:`~datasketch.hyperloglog.HyperLogLogPlusPlus`).

Every register is first checked against the ranks reachable in the declared
mode. A register stores ``max_rank - bit_length(suffix) + 1`` with
``max_rank = hash_range_bit - p``, so an all-zero suffix yields the sentinel
rank ``max_rank + 1`` and the reachable register range is
``[0, hash_range_bit - p + 1]``. A register outside that range is evidence of
corruption: when a mode is declared the position is reported as corrupt and
the data is never silently reinterpreted under another estimator; when no
mode is available the same evidence is reported as unverified.

For snapshots whose registers are all reachable, the raw harmonic-mean
estimate is classified against the intervals the existing estimator actually
defines. A usable, comparable number is only returned when the raw estimate
falls inside an interval the existing algorithm serves; snapshots driven past
the 32-bit hash-space boundary are reported as saturated together with the
linear-counting lower bound that the observed zero registers can still prove.

The audit never mutates the input arrays and never converts an archived
register array into a different estimator type.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Sequence, Tuple, Union

import numpy as np

from datasketch.hyperloglog import HyperLogLog, HyperLogLogPlusPlus
from datasketch.hyperloglog_const import _thresholds


class HLLMode(str, Enum):
    """The hash-space mode an archived snapshot was declared with."""

    HLL32 = "hll32"
    HLL64 = "hll64"


class AuditStatus(str, Enum):
    """Outcome of auditing one register snapshot."""

    NORMAL = "normal"
    NEAR_BOUNDARY = "near_boundary"
    SATURATED = "saturated"
    CORRUPT = "corrupt"
    UNVERIFIED = "unverified"


# Default relative distance used to flag a raw estimate sitting next to one of
# the open-interval boundaries. Matches the 15% convention already used by
# HyperLogLog.count() when warning about the small-range correction threshold.
DEFAULT_BOUNDARY_TOLERANCE = 0.15

_MODE_HASH_BITS = {
    HLLMode.HLL32: HyperLogLog._hash_range_bit,
    HLLMode.HLL64: HyperLogLogPlusPlus._hash_range_bit,
}

_MODE_SKETCH_CLASS = {
    HLLMode.HLL32: HyperLogLog,
    HLLMode.HLL64: HyperLogLogPlusPlus,
}

_STATUSES_WITHOUT_USABLE_VALUE = frozenset(
    {AuditStatus.SATURATED, AuditStatus.CORRUPT, AuditStatus.UNVERIFIED}
)


@dataclass(frozen=True)
class RegisterAudit:
    """The audit verdict for one register snapshot.

    Attributes:
        mode: The declared mode, or ``None`` when no declaration is available.
        p: Precision parameter inferred from the register length (``m == 2**p``).
        m: Number of registers.
        max_rank: ``hash_range_bit - p`` of the declared mode (the largest
            rank produced by a non-zero hash suffix), or ``None`` when no mode
            was declared. The all-zero suffix sentinel is one above this value.
        status: The classification of the snapshot.
        raw_estimate: The uncorrected harmonic-mean estimate
            ``alpha * m**2 / sum(2**-rank)``; ``None`` when the registers
            contain values that cannot be validated.
        usable_estimate: A value produced by the existing estimator on a
            defensive copy, available only when the raw estimate lies inside
            an interval the existing algorithm serves; otherwise ``None``.
        observed_lower_bound: Linear-counting bound ``m * ln(m / num_zero)``
            derived solely from the observed zero registers; ``inf`` when no
            register is zero.
        first_bad_position: Index of the first register whose rank is not
            reachable (negative or above the mode's sentinel rank), or ``None``.
        bad_positions: All unreachable register positions, in ascending order.
        notes: Human-readable explanations behind the verdict.
    """

    mode: Optional[HLLMode]
    p: int
    m: int
    max_rank: Optional[int]
    status: AuditStatus
    raw_estimate: Optional[float]
    usable_estimate: Optional[float]
    observed_lower_bound: float
    first_bad_position: Optional[int]
    bad_positions: Tuple[int, ...]
    notes: Tuple[str, ...]

    @property
    def is_usable(self) -> bool:
        """Whether ``usable_estimate`` carries a comparable value."""
        return self.usable_estimate is not None


@dataclass(frozen=True)
class BatchAuditReport:
    """Aggregated verdict for a batch of archived snapshots."""

    results: Tuple[RegisterAudit, ...]

    @property
    def usable_estimates(self) -> Tuple[Optional[float], ...]:
        """One entry per snapshot: the safe value, or ``None``."""
        return tuple(result.usable_estimate for result in self.results)

    @property
    def observed_lower_bounds(self) -> Tuple[float, ...]:
        """The observation-based lower bound for every snapshot."""
        return tuple(result.observed_lower_bound for result in self.results)

    @property
    def all_usable(self) -> bool:
        """Whether every snapshot in the batch produced a usable value."""
        return all(result.is_usable for result in self.results)

    @property
    def first_bad_location(self) -> Optional[Tuple[int, int]]:
        """The first ``(snapshot_index, register_index)`` that fails audit."""
        for snapshot_index, result in enumerate(self.results):
            if result.first_bad_position is not None:
                return snapshot_index, result.first_bad_position
        return None


Snapshot = Union[np.ndarray, Tuple[np.ndarray, Optional[HLLMode]]]


def _coerce_mode(mode: Optional[Union[HLLMode, type]]) -> Optional[HLLMode]:
    if mode is None:
        return None
    if isinstance(mode, HLLMode):
        return mode
    if isinstance(mode, type):
        if issubclass(mode, HyperLogLogPlusPlus):
            return HLLMode.HLL64
        if issubclass(mode, HyperLogLog):
            return HLLMode.HLL32
    raise TypeError(
        "mode must be an HLLMode, HyperLogLog/HyperLogLogPlusPlus class, or None; "
        "got %r" % (mode,)
    )


def _coerce_reg(reg: np.ndarray) -> Tuple[np.ndarray, int, int]:
    if not isinstance(reg, np.ndarray):
        raise ValueError("The audited register must be a numpy.ndarray.")
    if reg.ndim != 1:
        raise ValueError("The audited register must be a one-dimensional array.")
    if not np.issubdtype(reg.dtype, np.integer):
        raise ValueError("The audited register must contain integer ranks.")
    m = reg.size
    p = m.bit_length() - 1
    if not (4 <= p <= 16) or (1 << p) != m:
        raise ValueError(
            "The audited register has incorrect size %d: expect a power of 2 "
            "giving a precision p in range [4 : 16]." % m
        )
    return reg, p, m


def _linear_counting_bound(reg: np.ndarray, m: int) -> float:
    num_zero = m - int(np.count_nonzero(reg))
    if num_zero == 0:
        return float("inf")
    return float(m * np.log(m / float(num_zero)))


def _raw_estimate(alpha: float, m: int, reg: np.ndarray) -> float:
    harmonic_sum = float(np.sum(np.power(0.5, reg.astype(np.float64))))
    return alpha * float(m * m) / harmonic_sum


def _estimator_value(sketch_class, reg: np.ndarray) -> Optional[float]:
    """Run the existing estimator verbatim on a defensive copy.

    Returns ``None`` when the existing estimator itself cannot produce a
    number for this state (for example linear counting with no zero
    registers) instead of letting the archived snapshot raise.
    """
    sketch = sketch_class(reg=reg.copy())
    with warnings.catch_warnings():
        # The audit emits its own boundary notes; silence the count() warning.
        warnings.simplefilter("ignore")
        try:
            return float(sketch.count())
        except (ZeroDivisionError, FloatingPointError):
            return None


def _classify_32bit(p: int, m: int, raw: float, tolerance: float) -> Tuple[AuditStatus, Tuple[str, ...]]:
    small_range_threshold = 2.5 * m
    # The large-range correction region is the open interval beginning at this
    # boundary. The existing estimator keeps E == boundary in the normal
    # range (its branch is ``e <= boundary``), so only a value strictly above
    # the boundary is adjudicated as past the hash-space limit; a float that
    # rounds exactly onto the edge still belongs to the normal interval.
    normal_range_upper_bound = (1.0 / 30.0) * (1 << 32)
    notes = []
    if raw > normal_range_upper_bound:
        notes.append(
            "raw estimate %.6g has passed the open 32-bit normal-range upper "
            "boundary %.6g (2^32 / 30): the hash space is saturated and no "
            "usable high-bit-corrected value can be given."
            % (raw, normal_range_upper_bound)
        )
        return AuditStatus.SATURATED, tuple(notes)
    near_upper = (normal_range_upper_bound - raw) / normal_range_upper_bound <= tolerance
    near_lower = abs(raw - small_range_threshold) / small_range_threshold <= tolerance
    if near_upper or near_lower:
        if near_upper:
            notes.append(
                "raw estimate %.6g is within %.2g%% (relative) of the open "
                "32-bit normal-range upper boundary %.6g."
                % (raw, tolerance, normal_range_upper_bound)
            )
        if near_lower:
            notes.append(
                "raw estimate %.6g is within %.2g%% (relative) of the small-range "
                "correction threshold %.6g."
                % (raw, tolerance, small_range_threshold)
            )
        return AuditStatus.NEAR_BOUNDARY, tuple(notes)
    return AuditStatus.NORMAL, tuple(notes)


def _classify_64bit(p: int, m: int, raw: float, tolerance: float) -> Tuple[AuditStatus, Tuple[str, ...]]:
    linear_counting_threshold = float(_thresholds[p - 4])
    bias_correction_threshold = 5.0 * m
    notes = []
    near_linear = abs(raw - linear_counting_threshold) / linear_counting_threshold <= tolerance
    near_bias = abs(raw - bias_correction_threshold) / bias_correction_threshold <= tolerance
    if near_linear or near_bias:
        if near_linear:
            notes.append(
                "raw estimate %.6g is within %.2g%% (relative) of the "
                "HyperLogLog++ linear-counting switch threshold %.6g."
                % (raw, tolerance, linear_counting_threshold)
            )
        if near_bias:
            notes.append(
                "raw estimate %.6g is within %.2g%% (relative) of the "
                "HyperLogLog++ bias-correction boundary %.6g."
                % (raw, tolerance, bias_correction_threshold)
            )
        return AuditStatus.NEAR_BOUNDARY, tuple(notes)
    return AuditStatus.NORMAL, tuple(notes)


def audit_register(
    reg: np.ndarray,
    mode: Optional[Union[HLLMode, type]] = None,
    boundary_tolerance: float = DEFAULT_BOUNDARY_TOLERANCE,
) -> RegisterAudit:
    """Audit one archived HyperLogLog register snapshot without mutating it.

    Args:
        reg: The one-dimensional, integer register array. It is never modified
            and is not retained by the audit beyond the call.
        mode: The trustworthy mode declaration for this snapshot. Accepts an
            :class:`HLLMode` or the ``HyperLogLog`` / ``HyperLogLogPlusPlus``
            class. ``None`` means no declaration was recovered alongside the
            archive.
        boundary_tolerance: Relative distance (in ``[0, 1]``) at which a raw
            estimate is flagged as sitting next to an open-interval boundary.

    Returns:
        RegisterAudit: The verdict, including any usable estimate, the first
        bad position and the observation-based lower bound.
    """
    if not (0.0 <= boundary_tolerance <= 1.0):
        raise ValueError("boundary_tolerance must be in range [0, 1].")
    declared_mode = _coerce_mode(mode)
    reg, p, m = _coerce_reg(reg)

    if declared_mode is None:
        # Without a declaration the widest reachable range is the 64-bit one.
        # Anything outside even that range cannot be judged at all.
        validation_hash_bits = _MODE_HASH_BITS[HLLMode.HLL64]
        max_rank: Optional[int] = None
    else:
        validation_hash_bits = _MODE_HASH_BITS[declared_mode]
        max_rank = validation_hash_bits - p
    # _get_rank stores max_rank - bit_length(suffix) + 1; the all-zero suffix
    # contributes the sentinel max_rank + 1, which is the reachable upper end.
    validation_max_rank = validation_hash_bits - p + 1

    bad_positions = tuple(
        int(index)
        for index in np.flatnonzero(
            np.logical_or(reg < 0, reg > validation_max_rank)
        )
    )
    observed_lower_bound = _linear_counting_bound(reg, m)

    if bad_positions:
        first_bad_position = bad_positions[0]
        if declared_mode is None:
            status = AuditStatus.UNVERIFIED
            notes = (
                "no mode declaration available and register %d holds rank %d, "
                "which is outside the reachable range of even a 64-bit "
                "HyperLogLog++ (max stored rank %d): the snapshot cannot be verified."
                % (first_bad_position, int(reg[first_bad_position]), validation_max_rank),
            )
        else:
            status = AuditStatus.CORRUPT
            notes = (
                "register %d holds rank %d, which is not reachable in %s mode "
                "with p=%d (max stored rank %d): the snapshot is corrupt and is "
                "not reinterpreted under any other estimator."
                % (
                    first_bad_position,
                    int(reg[first_bad_position]),
                    declared_mode.value,
                    p,
                    validation_max_rank,
                ),
            )
        return RegisterAudit(
            mode=declared_mode,
            p=p,
            m=m,
            max_rank=max_rank,
            status=status,
            raw_estimate=None,
            usable_estimate=None,
            observed_lower_bound=observed_lower_bound,
            first_bad_position=first_bad_position,
            bad_positions=bad_positions,
            notes=notes,
        )

    sketch_class = _MODE_SKETCH_CLASS[declared_mode if declared_mode is not None else HLLMode.HLL32]
    alpha = sketch_class(p).alpha
    raw = _raw_estimate(alpha, m, reg)

    if declared_mode is None:
        # The registers fit the widest (64-bit) reachable range, but without a
        # mode declaration there is no existing estimator whose interval the
        # raw figure can be checked against: report it as pending verification
        # and never hand out a comparable value.
        notes = (
            "all registers fit within the widest 64-bit reachable range "
            "(max stored rank %d), but no mode declaration was recovered: the "
            "raw figure %.6g has no estimator basis and cannot be treated as a "
            "comparable estimate." % (validation_max_rank, raw),
        )
        return RegisterAudit(
            mode=None,
            p=p,
            m=m,
            max_rank=None,
            status=AuditStatus.UNVERIFIED,
            raw_estimate=raw,
            usable_estimate=None,
            observed_lower_bound=observed_lower_bound,
            first_bad_position=None,
            bad_positions=(),
            notes=notes,
        )

    if declared_mode == HLLMode.HLL64:
        status, notes = _classify_64bit(p, m, raw, boundary_tolerance)
    else:
        status, notes = _classify_32bit(p, m, raw, boundary_tolerance)

    if status in _STATUSES_WITHOUT_USABLE_VALUE:
        usable_estimate: Optional[float] = None
    else:
        # Reuse the existing estimator verbatim on a defensive copy so the
        # archived array is never mutated or aliased into a live sketch.
        usable_estimate = _estimator_value(sketch_class, reg)
        if usable_estimate is None:
            # The raw value sits in a nominal interval, but the existing
            # estimator cannot serve this state (e.g. linear counting with no
            # zero registers): the audit must not invent a comparable number.
            notes = notes + (
                "the existing estimator cannot produce a value for this state "
                "(its small-range correction needs at least one zero register), "
                "so no usable estimate is returned.",
            )

    return RegisterAudit(
        mode=declared_mode,
        p=p,
        m=m,
        max_rank=max_rank,
        status=status,
        raw_estimate=raw,
        usable_estimate=usable_estimate,
        observed_lower_bound=observed_lower_bound,
        first_bad_position=None,
        bad_positions=(),
        notes=notes,
    )


def audit_snapshots(
    snapshots: Sequence[Snapshot],
    default_mode: Optional[Union[HLLMode, type]] = None,
    boundary_tolerance: float = DEFAULT_BOUNDARY_TOLERANCE,
) -> BatchAuditReport:
    """Audit a batch of archived register snapshots.

    Args:
        snapshots: Each item is either a register array or a
            ``(register_array, mode)`` pair carrying that partition's own
            mode declaration. A bare array is audited under ``default_mode``.
        default_mode: Mode applied to snapshots that do not carry their own
            declaration; ``None`` leaves them without a mode basis.
        boundary_tolerance: Relative distance for boundary warnings, passed
            through to :func:`audit_register`.

    Returns:
        BatchAuditReport: Per-snapshot verdicts plus the batch-level safe
        estimates, first bad location and observation-based lower bounds.
    """
    coerced_default_mode = _coerce_mode(default_mode)
    results = []
    for snapshot in snapshots:
        if isinstance(snapshot, tuple):
            if len(snapshot) != 2:
                raise ValueError(
                    "Each snapshot must be an array or an (array, mode) pair."
                )
            reg, mode = snapshot
        else:
            reg, mode = snapshot, coerced_default_mode
        results.append(audit_register(reg, mode=mode, boundary_tolerance=boundary_tolerance))
    return BatchAuditReport(results=tuple(results))
