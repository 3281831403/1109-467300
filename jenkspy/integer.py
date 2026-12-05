# -*- coding: utf-8 -*-
"""
Exact integer natural breaks (Fisher-Jenks) with arbitrary-precision arithmetic.

This module provides an explicitly opt-in integer binning mode for ``jenkspy``.
Unlike the historical float64 implementation (see :mod:`jenkspy.core` and the
compiled ``jenkspy.jenks`` extension), every cost comparison is performed with
exact integer/rational mathematics, so values around ``2**53`` (where float64
cannot distinguish consecutive integers) or as small as ``-2**63`` are handled
without any loss of information.

The segmentation is performed on the sorted **distinct** integer values with
their multiplicities as weights.  Consequently, rows sharing the same value
are never split across classes, and the runtime depends on the number of
distinct values rather than on the total number of rows.

When several partitions have the same minimal within-group sum of squared
deviations, the partition whose internal upper bounds
(``breaks[1:-1]``, ordered from low to high) is lexicographically smallest is
selected.  A value exactly equal to an internal upper bound is assigned to the
lower class (the class whose upper bound it is), matching the historical
``JenksNaturalBreaks`` labeling convention.
"""
from __future__ import annotations

import json
import os
from bisect import bisect_left
from collections.abc import Iterable as IterableType
from collections.abc import Mapping as MappingType
from math import gcd
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

# Optional compiled accelerator (jenkspy/src/_integer_core.c).  It is an exact
# port of the pure-Python DP below using arbitrary-precision PyLong arithmetic.
# Set JENKSPY_INTEGER_PURE_PY=1 to force the readable pure-Python implementation.
_native_core = None
if os.environ.get("JENKSPY_INTEGER_PURE_PY") != "1":
    try:
        from . import _integer_core as _native_core  # type: ignore
    except Exception:  # pragma: no cover - extension is optional
        _native_core = None

__all__ = [
    "IntegerBreaksError",
    "integer_jenks_breaks",
    "jenks_integer_breaks",
    "jenks_breaks_integer",
    "exact_integer_jenks_breaks",
    "compute_integer_breaks",
    "labels_from_inner_breaks",
    "classify_integer_breaks",
    "IntegerBreaks",
    "IntegerJenksNaturalBreaks",
    "extract_labeled_rows",
    "build_integer_report",
    "integer_break_report",
    "integer_report_to_json",
    "integer_report_from_json",
    "save_integer_report",
    "load_integer_report",
]

REPORT_FORMAT = "jenkspy.integer-breaks-report"
REPORT_VERSION = 1
BOUNDARY_RULE = "value_equal_to_inner_upper_bound_goes_to_lower_class"

NumberOrLabel = Any


class IntegerBreaksError(ValueError):
    """Raised when integer break computation or saved breaks are invalid."""


def _coerce_n_classes(n_classes: Any) -> int:
    if isinstance(n_classes, float) and int(n_classes) == n_classes:
        n_classes = int(n_classes)
    if isinstance(n_classes, bool) or not isinstance(n_classes, int):
        raise TypeError(
            "Number of class have to be a positive integer: "
            "expected an instance of 'int' but found {}"
            .format(type(n_classes))
        )
    if n_classes < 1:
        raise ValueError(
            "Number of class have to be an integer greater than or equal to 1"
        )
    return n_classes


def _to_python_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, float):
        if not value.is_integer():
            raise TypeError(
                "Integer binning only accepts integer values, got non-integral "
                "float {!r}; use the default float path for floating point data."
                .format(value)
            )
        return int(value)
    raise TypeError(
        "Integer binning only accepts integer values, got {} ({!r})"
        .format(type(value).__name__, value)
    )


def extract_labeled_rows(
    x: Any,
    labels: Optional[Sequence[NumberOrLabel]] = None,
) -> Tuple[List[int], Optional[List[NumberOrLabel]]]:
    """
    Normalize a supported labeled input into ``(integer_values, row_labels)``.

    Supported inputs:

    - a plain sequence of integer values (optionally with ``labels``);
    - a mapping ``{row_label: integer_value}`` (insertion order is kept);
    - a pandas-like ``Series`` exposing ``index`` and iteration of values;
    - a sequence of ``(row_label, value)`` pairs (detected when ``labels`` is
      not supplied and every element is a length-2 tuple/list).

    The original input order is always preserved.
    """
    if isinstance(x, (str, bytes)) or not isinstance(x, IterableType):
        raise TypeError("A sequence of integer values is expected")

    if isinstance(x, MappingType):
        row_labels = list(x.keys())
        values = [_to_python_int(v) for v in x.values()]
        if labels is not None:
            raise ValueError("'labels' cannot be combined with a mapping input")
        return values, row_labels

    if hasattr(x, "index") and hasattr(x, "values") and not isinstance(x, np.ndarray):
        try:
            row_labels = list(x.index)
        except TypeError:
            row_labels = None
        values = [_to_python_int(v) for v in iter(x)]
        if labels is not None:
            row_labels = list(labels)
        return values, row_labels

    raw = list(x)

    if labels is not None:
        labels = list(labels)
        if len(labels) != len(raw):
            raise ValueError(
                "The number of labels ({}) does not match the number of rows ({})"
                .format(len(labels), len(raw))
            )
        values = [_to_python_int(v) for v in raw]
        return values, labels

    if raw and all(
        isinstance(item, (tuple, list)) and len(item) == 2 for item in raw
    ):
        row_labels = [item[0] for item in raw]
        values = [_to_python_int(item[1]) for item in raw]
        return values, row_labels

    values = [_to_python_int(v) for v in raw]
    return values, None


def _compress(values: Sequence[int]) -> Tuple[List[int], List[int]]:
    """Sort values and run-length encode them into distinct values and weights."""
    ordered = sorted(values)
    distinct: List[int] = []
    weights: List[int] = []
    previous = ordered[0]
    count = 1
    for value in ordered[1:]:
        if value == previous:
            count += 1
        else:
            distinct.append(previous)
            weights.append(count)
            previous = value
            count = 1
    distinct.append(previous)
    weights.append(count)
    return distinct, weights


def _exact_integer_breaks_core(
    distinct: Sequence[int],
    weights: Sequence[int],
    n_classes: int,
) -> Tuple[List[int], List[int]]:
    """
    Compute the optimal integer breaks.

    Returns ``(breaks, cuts)`` where ``breaks`` has length ``n_classes + 1``
    (minimum, internal upper bounds, maximum) and ``cuts`` are the exclusive
    prefix lengths of the first ``n_classes - 1`` groups into the distinct
    value array.
    """
    m = len(distinct)
    k = n_classes
    if k > m:
        raise ValueError(
            "Number of class have to be an integer greater than or equal to 1 and "
            "smaller than or equal to the number of unique values to use"
        )

    prefix_weight = [0] * (m + 1)
    prefix_sum = [0] * (m + 1)
    prefix_sq = [0] * (m + 1)
    for i, (value, weight) in enumerate(zip(distinct, weights)):
        prefix_weight[i + 1] = prefix_weight[i] + weight
        prefix_sum[i + 1] = prefix_sum[i] + weight * value
        prefix_sq[i + 1] = prefix_sq[i] + weight * value * value

    def segment_cost(i: int, j: int) -> Tuple[int, int]:
        """Exact SSE of distinct-value half-open segment ``[i, j)`` as n/d."""
        total_weight = prefix_weight[j] - prefix_weight[i]
        total_sum = prefix_sum[j] - prefix_sum[i]
        total_sq = prefix_sq[j] - prefix_sq[i]
        numerator = total_weight * total_sq - total_sum * total_sum
        return numerator, total_weight

    # suffix_dp[g][s] = minimum exact cost (reduced n/d pairs) to partition
    # the distinct suffix [s, m) into exactly g non-empty groups.  Costs are
    # kept as exact rational pairs; comparisons use cross multiplication so
    # no floating point is involved anywhere.
    suffix_dp: List[Optional[List[Optional[Tuple[int, int]]]]] = [None] * (k + 1)

    base: List[Optional[Tuple[int, int]]] = [None] * (m + 1)
    base[m] = (0, 1)
    for s in range(m):
        numerator, denominator = segment_cost(s, m)
        divisor = gcd(numerator, denominator)
        base[s] = (numerator // divisor, denominator // divisor)
    suffix_dp[1] = base

    for g in range(2, k + 1):
        previous = suffix_dp[g - 1]
        current: List[Optional[Tuple[int, int]]] = [None] * (m + 1)
        max_cut = m - g + 1  # largest feasible first-cut prefix length
        pw = prefix_weight
        ps = prefix_sum
        pq = prefix_sq

        def divide_conquer(lo: int, hi: int, opt_lo: int, opt_hi: int) -> None:
            if lo > hi:
                return
            mid = (lo + hi) // 2
            cut_lo = opt_lo if opt_lo > mid + 1 else mid + 1
            cut_hi = opt_hi if opt_hi < max_cut else max_cut

            pw_mid = pw[mid]
            ps_mid = ps[mid]
            pq_mid = pq[mid]

            best_num: Optional[int] = None
            best_den: Optional[int] = None
            best_cut = cut_lo

            for cut in range(cut_lo, cut_hi + 1):
                total_weight = pw[cut] - pw_mid
                total_sum = ps[cut] - ps_mid
                total_sq = pq[cut] - pq_mid
                segment_num = total_weight * total_sq - total_sum * total_sum
                segment_den = total_weight

                prev_num, prev_den = previous[cut]  # type: ignore[misc]
                candidate_num = prev_num * segment_den + segment_num * prev_den
                candidate_den = prev_den * segment_den

                if best_num is None or candidate_num * best_den < best_num * candidate_den:
                    best_num = candidate_num
                    best_den = candidate_den
                    best_cut = cut

            divisor = gcd(best_num, best_den)  # type: ignore[arg-type]
            current[mid] = (best_num // divisor, best_den // divisor)  # type: ignore[operator]

            divide_conquer(lo, mid - 1, opt_lo, best_cut)
            divide_conquer(mid + 1, hi, best_cut, opt_hi)

        divide_conquer(0, m - g, 1, max_cut)
        suffix_dp[g] = current

    # Left-to-right greedy reconstruction: at every boundary pick the smallest
    # cut that still achieves the optimal total cost.  Because distinct values
    # are strictly increasing, this minimizes the next internal upper bound
    # and yields the required lexicographically smallest bound tuple.
    start = 0
    groups_left = k
    cuts: List[int] = []
    while groups_left > 1:
        table = suffix_dp[groups_left]
        next_table = suffix_dp[groups_left - 1]
        state_cost = table[start]  # type: ignore[index]
        chosen: Optional[int] = None
        for cut in range(start + 1, m - groups_left + 2):
            segment_num, segment_den = segment_cost(start, cut)
            prev_num, prev_den = next_table[cut]  # type: ignore[index,misc]
            candidate_num = prev_num * segment_den + segment_num * prev_den
            candidate_den = prev_den * segment_den
            if candidate_num * state_cost[1] == state_cost[0] * candidate_den:
                chosen = cut
                break
        if chosen is None:  # pragma: no cover - guarded by DP correctness
            raise IntegerBreaksError("Failed to reconstruct optimal integer breaks")
        cuts.append(chosen)
        start = chosen
        groups_left -= 1

    breaks = [distinct[0]]
    breaks.extend(distinct[cut - 1] for cut in cuts)
    breaks.append(distinct[-1])
    return breaks, cuts


def compute_integer_breaks(
    distinct: Sequence[int],
    weights: Sequence[int],
    n_classes: int,
) -> List[int]:
    """
    Return the exact optimal integer breaks for already-compressed distinct
    values and their multiplicities.  Uses the compiled accelerator when
    available and falls back to :func:`_exact_integer_breaks_core`.
    """
    if _native_core is not None:
        return [int(value) for value in _native_core.integer_breaks(
            list(distinct), list(weights), n_classes)]
    breaks, _cuts = _exact_integer_breaks_core(distinct, weights, n_classes)
    return breaks


def integer_jenks_breaks(
    values: Sequence[Any],
    n_classes: int,
    *,
    labels: Optional[Sequence[NumberOrLabel]] = None,
) -> List[int]:
    """
    Compute exact integer natural breaks (Fisher-Jenks) on integer ``values``.

    Parameters
    ----------
    values : sequence of int
        Integer readings (Python ints or numpy integer scalars/arrays).
        Arbitrary precision is supported, so values beyond float64 exact
        integer range (e.g. ``2**53`` or ``-2**63``) are handled correctly.
    n_classes : int
        Number of classes, between 1 and the number of distinct values.
    labels : optional sequence
        Accepted for API symmetry with the labeled report helpers; the break
        computation only depends on the values.

    Returns
    -------
    breaks : list of int
        Length ``n_classes + 1``: minimum value, the ``n_classes - 1``
        internal upper bounds, and the maximum value.  Every returned break is
        an exact Python ``int`` and is an actual value from the input, so
        equal-valued rows are never split.
    """
    n_classes = _coerce_n_classes(n_classes)
    int_values, _ = extract_labeled_rows(values, labels)
    if not int_values:
        raise ValueError("A non-empty sequence of integer values is expected")
    distinct, weights = _compress(int_values)
    return compute_integer_breaks(distinct, weights, n_classes)


# Descriptive aliases for the explicitly selected integer entry point.
jenks_integer_breaks = integer_jenks_breaks
jenks_breaks_integer = integer_jenks_breaks
integer_breaks = integer_jenks_breaks
exact_integer_jenks_breaks = integer_jenks_breaks


def labels_from_inner_breaks(
    value: Any,
    inner_breaks: Sequence[int],
) -> int:
    """
    Return the class label of ``value`` under saved internal upper bounds.

    The rule is ``value <= upper_bound`` for the first matching class, i.e. a
    value exactly equal to an internal break belongs to the lower class.
    ``inner_breaks`` must be sorted strictly increasing.
    """
    return bisect_left(inner_breaks, _to_python_int(value))


def classify_integer_breaks(
    breaks: Sequence[int],
    values: Sequence[Any],
) -> List[int]:
    """
    Classify ``values`` using only a saved full ``breaks`` list (length k+1).

    This is the "next shift" entry point: it never recomputes breaks.  The
    returned labels use the same upper-inclusive rule as ``fit``.
    """
    break_ints = [_to_python_int(b) for b in breaks]
    if len(break_ints) < 2:
        raise IntegerBreaksError("A breaks list must contain at least min and max")
    if any(break_ints[i] >= break_ints[i + 1] for i in range(len(break_ints) - 1)):
        # Equal adjacent breaks are allowed when the first/last class is a
        # singleton whose min equals its max (e.g. [x, x, y]); only strict
        # inversions are invalid.
        if any(break_ints[i] > break_ints[i + 1] for i in range(len(break_ints) - 1)):
            raise IntegerBreaksError("Saved breaks must be non-decreasing")
    inner = break_ints[1:-1]
    return [labels_from_inner_breaks(v, inner) for v in values]


class IntegerBreaks:
    """
    A break-only classifier for the handover ("next shift") workflow.

    Construct it from saved integer breaks (the full ``breaks_`` array of
    length ``n_classes + 1``, or an explicit list of internal upper bounds)
    and classify readings without recomputing anything.
    """

    def __init__(
        self,
        breaks: Sequence[int],
        n_classes: Optional[int] = None,
        *,
        inner_breaks: Optional[Sequence[int]] = None,
    ) -> None:
        self.breaks_: Optional[List[int]]
        if inner_breaks is not None:
            self.inner_breaks_ = [_to_python_int(b) for b in inner_breaks]
            self.breaks_ = None
            self.n_classes = (
                _coerce_n_classes(n_classes)
                if n_classes is not None
                else len(self.inner_breaks_) + 1
            )
        else:
            full = [_to_python_int(b) for b in breaks]
            if n_classes is not None:
                n_classes = _coerce_n_classes(n_classes)
                if len(full) == n_classes - 1:
                    # A list of internal upper bounds was passed directly.
                    self.inner_breaks_ = full
                    self.breaks_ = None
                    self.n_classes = n_classes
                elif len(full) == n_classes + 1:
                    self.breaks_ = full
                    self.inner_breaks_ = full[1:-1]
                    self.n_classes = n_classes
                else:
                    raise IntegerBreaksError(
                        "Expected {} breaks (n_classes+1) or {} inner breaks, got {}"
                        .format(n_classes + 1, n_classes - 1, len(full))
                    )
            else:
                self.breaks_ = full
                self.inner_breaks_ = full[1:-1]
                self.n_classes = len(self.inner_breaks_) + 1

        if any(self.inner_breaks_[i] > self.inner_breaks_[i + 1]
               for i in range(len(self.inner_breaks_) - 1)):
            raise IntegerBreaksError("Saved inner breaks must be non-decreasing")
        if self.breaks_ is not None and any(
            self.breaks_[i] > self.breaks_[i + 1]
            for i in range(len(self.breaks_) - 1)
        ):
            raise IntegerBreaksError("Saved breaks must be non-decreasing")

    @classmethod
    def from_report(cls, report: MappingType) -> "IntegerBreaks":
        """Build a classifier from a report produced by :func:`build_integer_report`."""
        if REPORT_FORMAT in report:
            breaks = report.get("breaks")
            if breaks is None:
                raise IntegerBreaksError("Report is missing 'breaks'")
            return cls(breaks, n_classes=report.get("n_classes"))
        if "inner_breaks" in report:
            return cls([], n_classes=report.get("n_classes"),
                       inner_breaks=report["inner_breaks"])
        raise IntegerBreaksError("Unrecognized integer breaks report")

    def label(self, value: Any) -> int:
        return labels_from_inner_breaks(value, self.inner_breaks_)

    def predict(self, x: Union[Any, IterableType]) -> Union[int, np.ndarray]:
        if not isinstance(x, IterableType) or isinstance(x, (str, bytes)):
            return self.label(x)
        labels = [self.label(v) for v in x]
        return np.asarray(labels, dtype=np.int64)

    def classify(self, values: Sequence[Any]) -> List[int]:
        return [self.label(v) for v in values]

    def group(self, values: Sequence[Any]) -> List[List[int]]:
        """Group values in input order, returning lists of exact integer values."""
        rows = [_to_python_int(v) for v in values]
        groups: List[List[int]] = [[] for _ in range(self.n_classes)]
        for value, label in zip(rows, self.classify(rows)):
            groups[label].append(value)
        return groups


class IntegerJenksNaturalBreaks:
    """
    Exact-integer counterpart of :class:`jenkspy.JenksNaturalBreaks`.

    It fits optimal integer breaks with exact math and keeps, for every input
    row, its bin label and its original position inside its group.  Optional
    row labels (IDs) are preserved and serialized in reports so a second shift
    can verify break values, row labels and within-group order from the saved
    breaks alone.
    """

    def __init__(self, n_classes: int = 6) -> None:
        self.n_classes = _coerce_n_classes(n_classes)
        self.breaks_: List[int] = []
        self.inner_breaks_: List[int] = []
        self.labels_: Optional[np.ndarray] = None
        self.groups_: List[List[int]] = []
        self.row_labels_: Optional[List[NumberOrLabel]] = None
        self.group_labels_: List[List[NumberOrLabel]] = []
        self.values_: List[int] = []

    def __repr__(self) -> str:
        return f"IntegerJenksNaturalBreaks(n_classes={self.n_classes})"

    def fit(
        self,
        x: Any,
        labels: Optional[Sequence[NumberOrLabel]] = None,
    ) -> "IntegerJenksNaturalBreaks":
        values, row_labels = extract_labeled_rows(x, labels)
        if not values:
            raise ValueError("A non-empty sequence of integer values is expected")
        self.values_ = values
        self.row_labels_ = row_labels if row_labels is not None else list(range(len(values)))

        distinct, weights = _compress(values)
        self.breaks_ = compute_integer_breaks(distinct, weights, self.n_classes)
        self.inner_breaks_ = self.breaks_[1:-1]

        bin_labels = [labels_from_inner_breaks(v, self.inner_breaks_) for v in values]
        self.labels_ = np.asarray(bin_labels, dtype=np.int64)

        self.groups_ = [[] for _ in range(self.n_classes)]
        self.group_labels_ = [[] for _ in range(self.n_classes)]
        for value, row_label, bin_label in zip(values, self.row_labels_, bin_labels):
            self.groups_[bin_label].append(value)
            self.group_labels_[bin_label].append(row_label)
        return self

    def predict(self, x: Union[Any, IterableType]) -> np.ndarray:
        if self.labels_ is None:
            raise AttributeError("This IntegerJenksNaturalBreaks instance is not fitted yet")
        classifier = IntegerBreaks(self.breaks_, n_classes=self.n_classes)
        result = classifier.predict(x)
        if isinstance(result, int):
            return np.asarray(result, dtype=np.int64)
        return result

    def get_label_(self, val: Any, idx: int = 0) -> int:
        return labels_from_inner_breaks(val, self.inner_breaks_)

    def group(self, x: Sequence[Any]) -> List[List[int]]:
        if self.labels_ is None:
            raise AttributeError("This IntegerJenksNaturalBreaks instance is not fitted yet")
        return IntegerBreaks(self.breaks_).group(x)

    def to_dict(self) -> Dict[str, Any]:
        bin_labels = self.labels_.tolist() if self.labels_ is not None else []
        return {
            "format": REPORT_FORMAT,
            "version": REPORT_VERSION,
            "mode": "integer-exact",
            "boundary_rule": BOUNDARY_RULE,
            "n_classes": self.n_classes,
            "breaks": list(self.breaks_),
            "inner_breaks": list(self.inner_breaks_),
            "row_labels": list(self.row_labels_) if self.row_labels_ is not None else None,
            "rows": [
                {"label": row_label, "value": value, "bin": bin_label}
                for value, row_label, bin_label in zip(
                    self.values_, self.row_labels_ or [], bin_labels)
            ],
            "groups": [
                {
                    "bin": g,
                    "upper_bound": self.breaks_[g + 1],
                    "labels": list(self.group_labels_[g]),
                    "values": list(self.groups_[g]),
                }
                for g in range(self.n_classes)
            ],
        }

    def to_json(self) -> str:
        return integer_report_to_json(self.to_dict())

    @classmethod
    def from_dict(cls, data: MappingType) -> "IntegerJenksNaturalBreaks":
        instance = cls(n_classes=data["n_classes"])
        instance.breaks_ = [_to_python_int(b) for b in data["breaks"]]
        instance.inner_breaks_ = [_to_python_int(b) for b in data["inner_breaks"]]

        rows = data.get("rows")
        if rows:
            instance.values_ = [_to_python_int(row["value"]) for row in rows]
            instance.row_labels_ = [row.get("label") for row in rows]
            instance.labels_ = np.asarray(
                [int(row["bin"]) for row in rows], dtype=np.int64)
        else:
            instance.row_labels_ = list(data.get("row_labels") or [])
            instance.labels_ = None

        instance.groups_ = [list(group["values"]) for group in data.get("groups", [])]
        instance.group_labels_ = [
            list(group.get("labels", [])) for group in data.get("groups", [])]
        if not instance.groups_:
            instance.groups_ = [[] for _ in range(instance.n_classes)]
            instance.group_labels_ = [[] for _ in range(instance.n_classes)]
        if instance.labels_ is None and data.get("groups"):
            instance.labels_ = np.asarray(
                [bin_index
                 for group in data["groups"]
                 for bin_index in [group["bin"]] * len(group["values"])],
                dtype=np.int64,
            )
        return instance

    @classmethod
    def from_json(cls, text: str) -> "IntegerJenksNaturalBreaks":
        return cls.from_dict(integer_report_from_json(text))

    def save_json(self, path: str) -> None:
        """Write this fit's handover report as pretty JSON to ``path``."""
        save_integer_report(self.to_dict(), path)

    @classmethod
    def load_json(cls, path: str) -> "IntegerJenksNaturalBreaks":
        """Load a model/report previously written with :meth:`save_json`."""
        return cls.from_dict(load_integer_report(path))

    @classmethod
    def from_breaks(
        cls,
        breaks: Sequence[int],
        n_classes: Optional[int] = None,
    ) -> "IntegerJenksNaturalBreaks":
        classifier = IntegerBreaks(breaks, n_classes=n_classes)
        instance = cls(n_classes=classifier.n_classes)
        if classifier.breaks_ is not None:
            instance.breaks_ = list(classifier.breaks_)
        else:
            instance.breaks_ = list(classifier.inner_breaks_)
        instance.inner_breaks_ = list(classifier.inner_breaks_)
        return instance

    def as_classifier(self) -> IntegerBreaks:
        return IntegerBreaks(self.breaks_, n_classes=self.n_classes)


# Convenience alias mirroring the scikit-learn-style class name.
IntegerJenksBreaks = IntegerJenksNaturalBreaks


def build_integer_report(
    rows: Any,
    n_classes: int,
    *,
    labels: Optional[Sequence[NumberOrLabel]] = None,
    name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Fit exact integer breaks on labeled ``rows`` and return a JSON-serializable
    handover report.

    ``rows`` may be a plain sequence of integers, a mapping
    ``{row_label: value}``, a pandas-like ``Series``, or a sequence of
    ``(label, value)`` pairs (see :func:`extract_labeled_rows`).

    The report contains the exact break integers, every original row with its
    fit-time bin, and per-group labels/values in the original within-group
    order.  The next shift can rebuild an :class:`IntegerBreaks` classifier
    from ``report["breaks"]`` alone and obtain identical bin numbers.
    """
    model = IntegerJenksNaturalBreaks(n_classes)
    model.fit(rows, labels=labels)
    report = model.to_dict()
    if name is not None:
        report["name"] = name
    return report


# Short descriptive alias used by the narrative/handover workflow.
integer_break_report = build_integer_report


def integer_report_to_json(report: MappingType) -> str:
    return json.dumps(report, ensure_ascii=False, separators=(",", ":"))


def integer_report_from_json(text: str) -> Dict[str, Any]:
    return json.loads(text)


def save_integer_report(report: MappingType, path: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)


def load_integer_report(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)
