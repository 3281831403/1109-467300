"""Forensic recovery of the original ``move_argmax`` window configuration.

A collection daily may only have archived a handful of peak-distance
receipts (``bottleneck.move_argmax`` outputs) while the ``window`` and
``min_count`` arguments were lost.  The original samples are still in the
archive, including NaN gaps that keep their original slots.  This module
re-narrows which ``(window, min_count)`` pairs can explain every surviving
receipt.

Only outcomes that the old entry point can actually produce are accepted:
the moving window is the trailing window ``a[i + 1 - w:i + 1]`` (shrunk at
the left edge), NaNs are ignored, ties resolve to the rightmost peak, and a
slot is NaN whenever the window holds fewer than ``min_count`` valid
samples (or is entirely NaN).

The archive may be a long file whose NaN gaps are stored in segments
millions of slots apart.  Candidate windows are therefore never expanded
into one run per setting: for each candidate window a single
``move_argmax(..., min_count=1)`` pass supplies the pure peak selection and
the per-window valid counts are derived with cumulative sums, so every
``min_count`` reduces to interval arithmetic on those counts.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from bottleneck import move_argmax

__all__ = [
    "Candidate",
    "ForensicResult",
    "recover_config",
    "legal_pairs",
]

Pair = tuple[int, int]
Receipt = tuple[tuple[int, ...], float]


@dataclass(frozen=True)
class Candidate:
    """One window that explains every receipt.

    ``min_count`` is only pinned down to the inclusive range
    ``min_count_lo .. min_count_hi``; every value in the range reproduces
    all receipts on the archived samples.  ``audit`` records, per receipt,
    the slot, archived distance, valid sample count in the window, and the
    actual peak slot (``-1`` when the window is entirely NaN).
    """

    window: int
    min_count_lo: int
    min_count_hi: int
    audit: tuple[tuple[int, float, int, int], ...]

    @property
    def pairs(self) -> tuple[Pair, ...]:
        return tuple(
            (self.window, mc) for mc in range(self.min_count_lo, self.min_count_hi + 1)
        )


@dataclass(frozen=True)
class ForensicResult:
    """Outcome of :func:`recover_config`."""

    candidates: tuple[Candidate, ...]
    witness: tuple[Receipt, ...]
    receipts: tuple[Receipt, ...]

    @property
    def pairs(self) -> tuple[Pair, ...]:
        out: list[Pair] = []
        for candidate in self.candidates:
            out.extend(candidate.pairs)
        return tuple(out)

    def is_solved(self) -> bool:
        return bool(self.candidates)


def legal_pairs(max_window: int) -> tuple[Pair, ...]:
    """All legal ``(window, min_count)`` pairs for windows up to ``max_window``."""
    return tuple(
        (window, min_count)
        for window in range(1, max_window + 1)
        for min_count in range(1, window + 1)
    )


def _normalise_receipts(
    receipts: dict[int, float] | dict[tuple[int, ...], float],
    ndim: int,
    axis: int,
) -> dict[tuple[int, ...], float]:
    normalised: dict[tuple[int, ...], float] = {}
    for key, value in receipts.items():
        if ndim == 1 and isinstance(key, (int, np.integer)):
            index = (int(key),)
        else:
            index = tuple(int(part) for part in key)  # type: ignore[arg-type]
        if len(index) != ndim:
            msg = f"receipt index {key!r} does not match array ndim {ndim}"
            raise ValueError(msg)
        if index[axis] < 0:
            msg = f"receipt slot {index[axis]} (along axis {axis}) must be >= 0"
            raise ValueError(msg)
        normalised[index] = float(value)
    return normalised


def recover_config(
    a: np.ndarray,
    receipts: dict[int, float] | dict[tuple[int, ...], float],
    axis: int = -1,
    max_window: int | None = None,
) -> ForensicResult:
    """Recover the ``(window, min_count)`` settings consistent with receipts.

    Parameters
    ----------
    a:
        The archived original samples.  NaNs keep their original slots.
    receipts:
        Surviving peak-distance receipts, mapping a slot (a plain int for a
        1-D archive, otherwise a full index tuple) to the archived distance.
        Use ``float("nan")`` for a receipt that explicitly says NaN.
    axis:
        Axis along which the moving window was taken.
    max_window:
        Largest window to consider; defaults to the axis length (larger
        windows are rejected by ``move_argmax`` anyway).

    Returns
    -------
    ForensicResult
        Every explaining window with its surviving ``min_count`` range and a
        per-receipt audit (slot, archived distance, valid count in the
        window, actual peak slot).  When no setting survives, ``witness``
        holds a minimal set of actual receipts that excludes every legal
        configuration.
    """
    a = np.asarray(a, dtype=np.float64)
    if a.ndim == 0:
        raise ValueError("moving window functions require ndim > 0")
    axis = axis % a.ndim
    n = a.shape[axis]
    if max_window is None:
        max_window = n
    if not 1 <= max_window <= n:
        msg = "max_window must satisfy 1 <= max_window <= a.shape[axis]"
        raise ValueError(msg)

    receipt_map = _normalise_receipts(receipts, a.ndim, axis)
    for index in receipt_map:
        if index[axis] >= n:
            msg = f"receipt slot {index[axis]} is outside the axis length {n}"
            raise ValueError(msg)

    valid = ~np.isnan(a)
    cum_valid = np.cumsum(valid, axis=axis)

    ordered = tuple(sorted(receipt_map.items()))
    candidates: list[Candidate] = []
    exclusions: dict[Receipt, set[Pair]] = {item: set() for item in ordered}

    for window in range(1, max_window + 1):
        base = move_argmax(a, window=window, min_count=1, axis=axis)
        lo, hi = 1, window
        audit: list[tuple[int, float, int, int]] = []

        for index, archived in ordered:
            slot = index[axis]
            start = max(0, slot - window + 1)
            count = int(cum_valid[index])
            if start > 0:
                before = list(index)
                before[axis] = start - 1
                count -= int(cum_valid[tuple(before)])

            actual = float(base[index])
            peak_slot = -1 if np.isnan(actual) else slot - int(actual)
            audit.append((slot, archived, count, peak_slot))
            ruled: set[Pair] = set()

            if np.isnan(archived):
                # NaN is forced by an all-NaN window or min_count > count.
                if count > 0:
                    lo = max(lo, count + 1)
                    ruled = {(window, mc) for mc in range(1, count + 1)}
            elif np.isnan(actual) or actual != archived:
                # The pure peak selection already contradicts the receipt,
                # so no min_count can rescue this window.
                lo, hi = window + 1, 0
                ruled = set(legal_pairs(window))
            else:
                hi = min(hi, count)
                ruled = {(window, mc) for mc in range(count + 1, window + 1)}

            exclusions[(index, archived)].update(ruled)

        if lo <= hi:
            candidates.append(
                Candidate(
                    window=window,
                    min_count_lo=lo,
                    min_count_hi=hi,
                    audit=tuple(audit),
                )
            )

    witness: tuple[Receipt, ...] = ()
    if not candidates:
        witness = _build_witness(exclusions, set(legal_pairs(max_window)))

    return ForensicResult(
        candidates=tuple(candidates),
        witness=witness,
        receipts=ordered,
    )


def _build_witness(
    exclusions: dict[Receipt, set[Pair]],
    all_pairs: set[Pair],
) -> tuple[Receipt, ...]:
    remaining = set(all_pairs)
    chosen: list[Receipt] = []
    available = dict(exclusions)
    while remaining and available:
        key = max(available, key=lambda item: len(remaining & available[item]))
        ruled_out = remaining & available.pop(key)
        if not ruled_out:
            break
        remaining -= ruled_out
        chosen.append(key)
    return tuple(chosen)
