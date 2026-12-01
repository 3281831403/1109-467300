r"""Joint segmentation of several signals with shared change points.

This module adds a multi-signal entry point to ``ruptures``.  It is intended
for signals observed on one common time grid, for example quality accounts
from several production lines.  The upper level is described only by shared
change points: every shared change point must also appear in every line's
segmentation.  A line may add its own change points, within its own budget
and its own allowed positions; those extra change points do not have to be
shared with any other line.

The objective is the sum of the lines' native segment costs.  Signals are
never stacked, smoothed or replaced by an aggregate series before the shared
boundaries are located.

The search is exact.  For a fixed tuple of shared boundaries the lines are
independent, so each line is solved by dynamic programming and the results
are added.  Shared boundary tuples are then enumerated.  Per-line budgets
are global: one budget covers the whole line, not one budget per interval
between shared boundaries.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from itertools import combinations
from math import isclose
from typing import Any, Iterable, Iterator, Optional, Sequence

import numpy as np
from numpy.typing import NDArray
from typing_extensions import Self

from ruptures.base import BaseCost, BaseEstimator
from ruptures.costs import cost_factory
from ruptures.exceptions import BadSegmentationParameters, NoJointSegmentation

__all__ = [
    "JointDynp",
    "JointSegmentation",
    "JointSegmentationResult",
    "JointResult",
    "NoJointSegmentation",
    "joint_segmentation",
]

_TOL = dict(rel_tol=1e-12, abs_tol=1e-12)


@dataclass(frozen=True)
class JointSegmentationResult:
    """A joint segmentation and its native costs.

    Attributes:
        upper_bkps: shared change points, excluding the final sample.
        line_bkps: per-line change points including the final sample, which is
            the usual ``ruptures`` convention.
        line_costs: per-line sum of the native segment costs.
        total_cost: sum of ``line_costs``.
        upper_n_bkps: number of shared change points.
        n_samples: number of samples on the common grid.
        line_max_bkps: per-line total budgets that were in force.
        line_own_bkps: per-line change points that are not shared.

    ``upper`` and ``joint_bkps`` include the final sample.  ``common_bkps``
    and ``common_boundaries`` are the shared change points without it.
    Unpacking the result yields ``(upper_bkps, line_bkps, line_costs)``.
    """

    upper_bkps: list[int]
    line_bkps: list[list[int]]
    line_costs: list[float]
    total_cost: float
    n_samples: int
    line_max_bkps: list[int] = field(default_factory=list)

    @property
    def upper_n_bkps(self) -> int:
        """Number of shared change points."""
        return len(self.upper_bkps)

    @property
    def bkps(self) -> list[int]:
        """Upper boundaries including the final sample."""
        return self.upper

    @property
    def lines(self) -> list[list[int]]:
        """Per-line boundaries including the final sample."""
        return [list(bkp) for bkp in self.line_bkps]

    @property
    def upper(self) -> list[int]:
        """Shared boundaries including the final sample."""
        return [*self.upper_bkps, self.n_samples]

    @property
    def joint_bkps(self) -> list[int]:
        """Shared boundaries including the final sample."""
        return self.upper

    @property
    def common_bkps(self) -> list[int]:
        """Shared change points, excluding the final sample."""
        return list(self.upper_bkps)

    @property
    def common_boundaries(self) -> list[int]:
        """Shared change points, excluding the final sample."""
        return list(self.upper_bkps)

    @property
    def upper_boundaries(self) -> list[int]:
        """Shared change points, excluding the final sample."""
        return list(self.upper_bkps)

    @property
    def line_change_points(self) -> list[list[int]]:
        """Per-line change points, excluding the final sample."""
        return [bkp[:-1] for bkp in self.line_bkps]

    @property
    def line_boundaries(self) -> list[list[int]]:
        """Per-line boundaries including the final sample."""
        return [list(bkp) for bkp in self.line_bkps]

    @property
    def line_extra_bkps(self) -> list[list[int]]:
        """Per-line change points that are not shared with every line."""
        shared = set(self.upper_bkps)
        return [[p for p in bkp[:-1] if p not in shared] for bkp in self.line_bkps]

    @property
    def native_costs(self) -> list[float]:
        """Per-line native segment costs."""
        return list(self.line_costs)

    @property
    def per_line_costs(self) -> list[float]:
        """Per-line native segment costs."""
        return list(self.line_costs)

    @property
    def costs(self) -> list[float]:
        """Per-line native segment costs."""
        return list(self.line_costs)

    def as_dict(self) -> dict:
        """Return a plain, JSON-serialisable dictionary."""
        return {
            "upper_bkps": list(self.upper_bkps),
            "upper": self.upper,
            "line_bkps": [list(bkp) for bkp in self.line_bkps],
            "line_extra_bkps": self.line_extra_bkps,
            "line_costs": [float(c) for c in self.line_costs],
            "total_cost": float(self.total_cost),
            "upper_n_bkps": self.upper_n_bkps,
            "n_samples": self.n_samples,
            "line_max_bkps": list(self.line_max_bkps),
        }

    def to_dict(self) -> dict:
        """Alias of :meth:`as_dict`."""
        return self.as_dict()

    def __getitem__(self, item):
        if isinstance(item, str):
            return self.as_dict()[item]
        if item == 0:
            return self.upper_bkps
        if item == 1:
            return self.line_bkps
        if item == 2:
            return self.line_costs
        raise IndexError(item)

    def __iter__(self) -> Iterator:
        yield self.upper_bkps
        yield self.line_bkps
        yield self.line_costs

    def __len__(self) -> int:
        return 3

    def __eq__(self, other) -> bool:
        if isinstance(other, JointSegmentationResult):
            return self.as_dict() == other.as_dict()
        if isinstance(other, tuple):
            return tuple(self) == other
        if isinstance(other, dict):
            return self.as_dict() == other
        return NotImplemented


JointResult = JointSegmentationResult


def _per_line(value: Any, n_lines: int, name: str) -> list:
    """Broadcast a scalar, or validate a one-entry-per-line sequence."""
    if isinstance(value, np.ndarray):
        if value.ndim == 0:
            return [value.item() for _ in range(n_lines)]
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        if len(value) != n_lines:
            raise ValueError(
                "{} must have one entry per line ({}), got {}.".format(
                    name, n_lines, len(value)
                )
            )
        return list(value)
    return [value for _ in range(n_lines)]


def _normalise_allowed(allowed: Any, n_samples: int, jump: int) -> set[int]:
    """Turn a candidate-position specification into internal positions.

    ``None`` means multiples of ``jump``.  Otherwise a boolean mask of length
    ``n_samples + 1`` or any iterable of positions is accepted.  Positions
    ``0`` and ``n_samples`` are endpoints, not change points, and are dropped.
    """
    if allowed is None:
        return set(range(jump, n_samples, jump))
    if isinstance(allowed, np.ndarray):
        if allowed.dtype == bool:
            if allowed.shape != (n_samples + 1,):
                raise ValueError(
                    "A boolean allowed-position mask must have length {}.".format(
                        n_samples + 1
                    )
                )
            return {int(i) for i in np.flatnonzero(allowed) if 0 < i < n_samples}
        allowed = allowed.tolist()
    elif (
        isinstance(allowed, (list, tuple))
        and allowed
        and all(isinstance(item, (bool, np.bool_)) for item in allowed)
    ):
        if len(allowed) != n_samples + 1:
            raise ValueError(
                "A boolean allowed-position mask must have length {}.".format(
                    n_samples + 1
                )
            )
        return {i for i, keep in enumerate(allowed) if keep and 0 < i < n_samples}
    positions = {int(position) for position in allowed}
    return {position for position in positions if 0 < position < n_samples}


def _allowed_per_line(allowed: Any, n_lines: int) -> list[Any]:
    """Return one ``allowed`` specification per line.

    A list/tuple is interpreted as one specification per line only when it
    has exactly ``n_lines`` entries and each entry is itself a position
    specification.  A flat list of positions (or a mask) is therefore shared
    by every line, which makes a single common candidate set convenient.
    """
    if allowed is None:
        return [None for _ in range(n_lines)]
    if isinstance(allowed, np.ndarray):
        if allowed.dtype == bool:
            return [allowed for _ in range(n_lines)]
        return [allowed.tolist() for _ in range(n_lines)]
    if isinstance(allowed, (list, tuple)):
        if len(allowed) == n_lines and all(
            item is None
            or isinstance(item, np.ndarray)
            or isinstance(item, (list, tuple, set, range))
            for item in allowed
        ):
            return list(allowed)
        return [allowed for _ in range(n_lines)]
    return [allowed for _ in range(n_lines)]


def _build_specs(
    models: Any,
    custom_costs: Any,
    params: Any,
    min_size: Any,
    jump: Any,
    n_lines: int,
) -> list[dict]:
    models_per_line = _per_line(models, n_lines, "models")
    customs_per_line = _per_line(custom_costs, n_lines, "custom_costs")
    params_per_line = _per_line(params, n_lines, "params")
    min_size_per_line = _per_line(min_size, n_lines, "min_size")
    jump_per_line = _per_line(jump, n_lines, "jump")

    specs = []
    for line in range(n_lines):
        model = models_per_line[line]
        custom = customs_per_line[line]
        if isinstance(model, BaseCost):
            if custom is not None:
                raise ValueError(
                    "Line {} received both a cost object and custom_costs[{}].".format(
                        line, line
                    )
                )
            custom, model = model, None
        if custom is not None and not isinstance(custom, BaseCost):
            raise TypeError("custom_costs[{}] is not a BaseCost.".format(line))
        specs.append(
            {
                "model": model,
                "custom_cost": custom,
                "params": params_per_line[line],
                "min_size": int(min_size_per_line[line]),
                "jump": int(jump_per_line[line]),
            }
        )
    return specs


def _build_cost(spec: dict) -> BaseCost:
    custom = spec["custom_cost"]
    if custom is not None:
        return custom
    if spec["params"] is None:
        return cost_factory(model=spec["model"])
    return cost_factory(model=spec["model"], **spec["params"])


def _better(candidate: tuple, current: tuple) -> bool:
    """Compare ``(cost, path)`` pairs, with lexicographic path tie-breaking."""
    candidate_cost, candidate_path = candidate
    current_cost, current_path = current
    if not isclose(candidate_cost, current_cost, **_TOL):
        return candidate_cost < current_cost
    return candidate_path < current_path


class JointDynp(BaseEstimator):
    """Dynamic programming for several signals with shared change points.

    For each line ``i`` the constraints are stated on that line's own
    segmentation:

    - its segment costs are the native costs returned by its cost object;
    - it accepts at most ``line_max_bkps[i]`` change points in total, shared
      and line-specific ones included;
    - all its change points belong to ``allowed[i]`` (or to the multiples of
      ``jump[i]`` when ``allowed[i]`` is ``None``);
    - every segment contains at least ``min_size[i]`` samples.

    The upper level chooses exactly ``n_bkps`` shared change points by
    default.  With ``exact=False`` (or with ``max_n_bkps``) it chooses at
    most that many.  Every shared change point must be present in every
    line's segmentation.  The selected solution minimises the sum of the
    lines' native costs.

    No aggregate signal is constructed.  For a fixed set of shared
    boundaries, each line is segmented by itself, so the shared boundaries
    are driven by the lines' own costs rather than by a smoothed overlay.

    Ties on the total cost are settled first by the shared boundary sequence,
    then by the first line's actual boundary sequence, then by the second
    line's, and so on, all in increasing order.

    Args:
        models: model name, cost object, or one such value per line.
        custom_costs: custom cost object, or one per line.
        min_size: minimum segment length, scalar or one per line.
        jump: candidate grid step, scalar or one per line.  Ignored for a
            line whose ``allowed`` entry is not ``None``.
        params: cost-construction parameters, a dict or one per line.
        n_bkps: number of shared change points.  Exact by default.
        max_n_bkps: maximum number of shared change points.  Mutually
            exclusive with ``n_bkps``.
        line_max_bkps: maximum total number of change points per line, scalar
            or one per line.  It is one global budget per line; it is not
            reset between shared-boundary intervals.
        line_own_max_bkps: alternative budget expressed as the maximum number
            of line-specific (non-shared) change points per line.  Mutually
            exclusive with ``line_max_bkps``.
        allowed: allowed internal positions, one specification per line.
            Each specification may be ``None`` (use ``jump``), an iterable of
            positions, or a boolean mask of length ``n_samples + 1``.
        exact: interpretation of ``n_bkps``.  Defaults to ``True``.

    Raises:
        ValueError: for malformed per-line arguments.
        NoJointSegmentation: at prediction time, with structured
            ``conflicts`` if no shared solution satisfies all constraints.
    """

    def __init__(
        self,
        models: Any = "l2",
        custom_costs: Any = None,
        min_size: Any = 2,
        jump: Any = 5,
        params: Any = None,
        n_bkps: Optional[int] = None,
        max_n_bkps: Optional[int] = None,
        line_max_bkps: Any = None,
        allowed: Any = None,
        exact: Optional[bool] = None,
        line_own_max_bkps: Any = None,
        **kwargs: Any,
    ) -> None:
        line_max_bkps = self._pop_alias(
            kwargs,
            line_max_bkps,
            (
                "max_bkps",
                "line_budgets",
                "n_bkps_line",
                "line_n_bkps",
                "max_bkps_line",
                "n_bkps_per_line",
                "line_total_bkps",
            ),
            "line_max_bkps",
        )
        line_own_max_bkps = self._pop_alias(
            kwargs,
            line_own_max_bkps,
            ("own_max_bkps", "line_extra_max_bkps", "extra_bkps", "line_local_bkps"),
            "line_own_max_bkps",
        )
        allowed = self._pop_alias(
            kwargs,
            allowed,
            ("allowed_positions", "candidate_positions", "line_allowed"),
            "allowed",
        )
        if "exact_n_bkps" in kwargs:
            if exact is not None:
                raise TypeError("Give either exact or exact_n_bkps, not both.")
            exact = kwargs.pop("exact_n_bkps")
        if "models_per_line" in kwargs:
            if self.models != "l2":
                raise TypeError("Give either models or models_per_line, not both.")
            models = kwargs.pop("models_per_line")
        if "custom_cost" in kwargs:
            if custom_costs is not None:
                raise TypeError("Give either custom_costs or custom_cost, not both.")
            custom_costs = kwargs.pop("custom_cost")
        if "model" in kwargs:
            if models != "l2":
                raise TypeError("Give either models or model, not both.")
            models = kwargs.pop("model")

        if isinstance(models, np.ndarray):
            models = models.tolist() if models.ndim else models.item()
        if isinstance(custom_costs, np.ndarray) and custom_costs.ndim:
            custom_costs = custom_costs.tolist()
        if kwargs:
            raise TypeError(
                "Unexpected keyword argument(s): {}.".format(", ".join(sorted(kwargs)))
            )

        if n_bkps is not None and max_n_bkps is not None:
            raise ValueError("Give either n_bkps or max_n_bkps, not both.")
        if n_bkps is not None and int(n_bkps) < 0:
            raise ValueError("n_bkps must be non-negative.")
        if max_n_bkps is not None and int(max_n_bkps) < 0:
            raise ValueError("max_n_bkps must be non-negative.")

        self.models = models
        self.custom_costs = custom_costs
        self.min_size = min_size
        self.jump = jump
        self.params = params
        self.n_bkps = None if n_bkps is None else int(n_bkps)
        self.max_n_bkps = None if max_n_bkps is None else int(max_n_bkps)
        self.line_max_bkps = line_max_bkps
        self.line_own_max_bkps = line_own_max_bkps
        self.allowed = allowed
        self.exact = exact

        self.costs: list[BaseCost] = []
        self.signals: list[NDArray] = []
        self.n_samples: Optional[int] = None
        self.n_lines: Optional[int] = None
        self._line_min_size: list[int] = []
        self._line_jump: list[int] = []
        self._line_max_bkps: list[int] = []
        self._line_own_max_bkps: list[Optional[int]] = []
        self._line_allowed: list[set[int]] = []
        self._start_tables: dict[tuple[int, int], tuple] = {}
        self._last_solution: Optional[JointSegmentationResult] = None
        self.result_: Optional[JointSegmentationResult] = None
        self.upper_bkps: Optional[list[int]] = None
        self.line_bkps: Optional[list[list[int]]] = None
        self.line_costs: Optional[list[float]] = None
        self.total_cost: Optional[float] = None

    @staticmethod
    def _pop_alias(
        kwargs: dict, current: Any, aliases: Iterable[str], canonical: str
    ) -> Any:
        for alias in aliases:
            if alias in kwargs:
                if current is not None:
                    raise TypeError(
                        "Give either {} or {}, not both.".format(canonical, alias)
                    )
                current = kwargs.pop(alias)
        return current

    def _resolve_fit_params(self, kwargs: dict) -> dict:
        resolved = {
            "models": self.models,
            "custom_costs": self.custom_costs,
            "params": self.params,
            "min_size": self.min_size,
            "jump": self.jump,
            "allowed": self.allowed,
            "line_max_bkps": self.line_max_bkps,
            "line_own_max_bkps": self.line_own_max_bkps,
        }
        aliases = {
            "model": "models",
            "models_per_line": "models",
            "custom_cost": "custom_costs",
            "max_bkps": "line_max_bkps",
            "line_budgets": "line_max_bkps",
            "n_bkps_line": "line_max_bkps",
            "line_n_bkps": "line_max_bkps",
            "max_bkps_line": "line_max_bkps",
            "n_bkps_per_line": "line_max_bkps",
            "line_total_bkps": "line_max_bkps",
            "own_max_bkps": "line_own_max_bkps",
            "line_extra_max_bkps": "line_own_max_bkps",
            "extra_bkps": "line_own_max_bkps",
            "line_local_bkps": "line_own_max_bkps",
            "allowed_positions": "allowed",
            "candidate_positions": "allowed",
            "line_allowed": "allowed",
        }
        for key, value in kwargs.items():
            target = aliases.get(key, key)
            if target not in resolved:
                raise TypeError("Unexpected keyword argument: {}.".format(key))
            resolved[target] = value
        return resolved

    def _split_signals(
        self, signals: Any, more_signals: tuple, expected_lines: Optional[int] = None
    ) -> list[Any]:
        """Normalise signal arguments into a list with one entry per line."""
        if more_signals:
            return [signals, *more_signals]
        if isinstance(signals, np.ndarray):
            if signals.ndim == 3:
                return [signals[line] for line in range(signals.shape[0])]
            if (
                signals.ndim == 2
                and expected_lines is not None
                and expected_lines == signals.shape[0]
                and expected_lines > 1
            ):
                # A 2D array is normally one multivariate signal.  When the
                # per-line arguments explicitly name as many lines as it has
                # rows, the rows are the lines instead.
                return [signals[line] for line in range(signals.shape[0])]
            return [signals]
        if isinstance(signals, (list, tuple)):
            return list(signals)
        return [signals]

    def _expected_line_count(self, params: dict) -> Optional[int]:
        """Infer a line count from per-line arguments, if one is expressed."""
        candidates = []
        for key in (
            "models",
            "custom_costs",
            "params",
            "min_size",
            "jump",
            "allowed",
            "line_max_bkps",
            "line_own_max_bkps",
        ):
            value = params.get(key)
            if isinstance(value, (list, tuple)):
                candidates.append(len(value))
        if not candidates:
            return None
        first = candidates[0]
        if all(length == first for length in candidates):
            return first
        return None

    def fit(self, signals: Any, *more_signals: Any, **kwargs: Any) -> Self:
        """Prepare one native cost object per line.

        Args:
            signals: a sequence of signals, or the first of several
                positional signals.  Every signal has shape
                ``(n_samples,)`` or ``(n_samples, n_features)`` and all lines
                share the same ``n_samples``.
            *more_signals: further signals when not passing a sequence.

        Returns:
            self

        Raises:
            BadSegmentationParameters: if the lines do not share one time grid.
        """
        params = self._resolve_fit_params(kwargs)

        expected_lines = self._expected_line_count(params)
        signal_list = self._split_signals(signals, more_signals, expected_lines)
        if not signal_list:
            raise BadSegmentationParameters("At least one signal is required.")

        arrays = []
        for line, signal in enumerate(signal_list):
            array = np.asarray(signal)
            if array.ndim not in (1, 2):
                raise BadSegmentationParameters(
                    "Signal {} must be 1D or 2D, got shape {}.".format(
                        line, array.shape
                    )
                )
            if array.shape[0] == 0:
                raise BadSegmentationParameters("Signal {} is empty.".format(line))
            arrays.append(array)

        n_samples = arrays[0].shape[0]
        if any(array.shape[0] != n_samples for array in arrays):
            raise BadSegmentationParameters(
                "Joint segmentation requires one common time grid; got lengths "
                "{}.".format([array.shape[0] for array in arrays])
            )

        n_lines = len(arrays)
        specs = _build_specs(
            params["models"],
            params["custom_costs"],
            params["params"],
            params["min_size"],
            params["jump"],
            n_lines,
        )

        max_bkps = params["line_max_bkps"]
        own_max_bkps = params["line_own_max_bkps"]
        if max_bkps is not None and own_max_bkps is not None:
            raise ValueError(
                "Give either line_max_bkps (total per line) or "
                "line_own_max_bkps (line-specific only), not both."
            )
        if max_bkps is None and own_max_bkps is None:
            smallest = max(1, min(spec["min_size"] for spec in specs))
            default_max = max(0, n_samples // smallest - 1)
            max_bkps = [default_max for _ in range(n_lines)]
            own_max_bkps = [None for _ in range(n_lines)]
        elif max_bkps is not None:
            max_bkps = _per_line(max_bkps, n_lines, "line_max_bkps")
            own_max_bkps = [None for _ in range(n_lines)]
        else:
            own_max_bkps = _per_line(own_max_bkps, n_lines, "line_own_max_bkps")
            smallest = max(1, min(spec["min_size"] for spec in specs))
            default_max = max(0, n_samples // smallest - 1)
            max_bkps = [default_max for _ in range(n_lines)]

        allowed_specs = params["allowed"]
        allowed_per_line = _allowed_per_line(allowed_specs, n_lines)

        costs = []
        line_min_size = []
        line_jump = []
        line_allowed = []
        line_max = []
        line_own_max = []
        for line, (array, spec) in enumerate(zip(arrays, specs)):
            cost = _build_cost(spec)
            if spec["custom_cost"] is not None:
                # One cost object cannot hold two signals; keep the caller's
                # instance untouched and fit an independent copy per line.
                cost = deepcopy(cost)
            cost.fit(array)
            costs.append(cost)
            minimum = max(int(spec["min_size"]), int(getattr(cost, "min_size", 1)), 1)
            jump = max(1, int(spec["jump"]))
            line_min_size.append(minimum)
            line_jump.append(jump)
            line_allowed.append(
                _normalise_allowed(allowed_per_line[line], n_samples, jump)
            )
            budget = int(max_bkps[line])
            if budget < 0:
                raise ValueError(
                    "line_max_bkps[{}] must be non-negative, got {}.".format(
                        line, budget
                    )
                )
            line_max.append(budget)
            own = own_max_bkps[line]
            if own is not None and int(own) < 0:
                raise ValueError(
                    "line_own_max_bkps[{}] must be non-negative, got {}.".format(
                        line, own
                    )
                )
            line_own_max.append(None if own is None else int(own))

        self.signals = arrays
        self.costs = costs
        self.n_samples = n_samples
        self.n_lines = n_lines
        self._line_min_size = line_min_size
        self._line_jump = line_jump
        self._line_max_bkps = line_max
        self._line_own_max_bkps = line_own_max
        self._line_allowed = line_allowed
        self._start_tables = {}
        for line in range(n_lines):
            setattr(self, "_points_{}".format(line), None)
        self._last_solution = None
        self.result_ = None
        self.upper_bkps = None
        self.line_bkps = None
        self.line_costs = None
        self.total_cost = None
        return self

    def _segment_cost(self, line: int, start: int, end: int) -> Optional[float]:
        """Native cost of one line's segment, or ``None`` if inadmissible."""
        if end - start < self._line_min_size[line]:
            return None
        try:
            value = float(self.costs[line].error(start, end))
        except Exception:
            return None
        if np.isnan(value):
            return None
        return value

    def _line_points(self, line: int) -> list[int]:
        """The sorted candidate endpoints of one line, including both ends."""
        key = "_points_{}".format(line)
        points = getattr(self, key, None)
        if points is None:
            points = [0, *sorted(self._line_allowed[line]), self.n_samples]
            setattr(self, key, points)
        return points

    def _start_table(
        self, line: int, start: int
    ) -> dict[int, list[Optional[tuple[float, tuple[int, ...]]]]]:
        """Best local partitions from ``start`` to every later endpoint.

        For a fixed start, one dynamic program covers all admissible ends.
        The result maps each endpoint to a list indexed by the number of
        line-specific change points strictly inside ``[start, end]``.  Among
        equal costs the lexicographically smallest boundary tuple is kept.
        This is the shared subproblem used by all intervals beginning at
        ``start``.
        """
        key = (line, start)
        cached = self._start_tables.get(key)
        if cached is not None:
            return cached

        points = self._line_points(line)
        try:
            start_index = points.index(start)
        except ValueError:
            # ``start`` is not an admissible endpoint for this line.
            self._start_tables[key] = {}
            return {}

        budget = self._line_max_bkps[line]
        own_budget = self._line_own_max_bkps[line]
        max_local = budget if own_budget is None else min(budget, own_budget)
        min_size = self._line_min_size[line]
        tail = points[start_index:]
        n_tail = len(tail)

        # dp[right][t] = best partition of tail[0:right+1] with t local
        # boundaries.  ``tail[0]`` is the fixed start and is never counted.
        dp: list[list[Optional[tuple[float, tuple[int, ...]]]]] = [
            [None for _ in range(max_local + 1)] for _ in range(n_tail)
        ]
        dp[0][0] = (0.0, ())
        for right in range(1, n_tail):
            for left in range(right):
                if tail[right] - tail[left] < min_size:
                    continue
                segment_cost = self._segment_cost(line, tail[left], tail[right])
                if segment_cost is None:
                    continue
                extra = 1 if left > 0 else 0
                if extra > max_local:
                    continue
                for used in range(0, max_local - extra + 1):
                    previous = dp[left][used]
                    if previous is None:
                        continue
                    total_used = used + extra
                    path = previous[1] + ((tail[left],) if extra else ())
                    candidate = (previous[0] + segment_cost, path)
                    current = dp[right][total_used]
                    if current is None or _better(candidate, current):
                        dp[right][total_used] = candidate

        table = {tail[right]: dp[right] for right in range(n_tail)}
        self._start_tables[key] = table
        return table

    def _interval_table(
        self, line: int, start: int, end: int
    ) -> list[Optional[tuple[float, tuple[int, ...]]]]:
        """Best local partition of ``[start, end]`` for each local count.

        Entry ``t`` is ``(cost, internal_boundaries)`` for a partition with
        exactly ``t`` line-specific change points strictly inside the
        interval, or ``None`` when no such partition exists.
        """
        return self._start_table(line, start).get(end, [None])

    def _best_line_partition(
        self, line: int, shared: tuple[int, ...]
    ) -> Optional[tuple[float, tuple[int, ...]]]:
        """Best segmentation of one line containing all ``shared`` points.

        The line's whole budget is shared by every interval between the
        shared points.  Returns ``(cost, all_boundaries)`` or ``None``.
        """
        remaining = self._line_max_bkps[line] - len(shared)
        if remaining < 0:
            return None
        own_budget = self._line_own_max_bkps[line]
        if own_budget is not None:
            remaining = min(remaining, own_budget)

        points = (0, *shared, self.n_samples)
        states: dict[int, tuple[float, tuple[int, ...]]] = {0: (0.0, ())}
        for start, end in zip(points[:-1], points[1:]):
            table = self._interval_table(line, start, end)
            new_states: dict[int, tuple[float, tuple[int, ...]]] = {}
            for used, (base_cost, base_path) in states.items():
                for local_count, entry in enumerate(table):
                    if entry is None or used + local_count > remaining:
                        continue
                    segment_cost, segment_path = entry
                    candidate = (
                        base_cost + segment_cost,
                        base_path + segment_path,
                    )
                    total_used = used + local_count
                    current = new_states.get(total_used)
                    if current is None or _better(candidate, current):
                        new_states[total_used] = candidate
            if not new_states:
                return None
            states = new_states

        best: Optional[tuple[float, tuple[int, ...]]] = None
        for _, (cost, local_path) in states.items():
            full_path = tuple(sorted((*shared, *local_path)))
            candidate = (cost, full_path)
            if best is None or _better(candidate, best):
                best = candidate
        return best

    def _shared_candidates(self) -> list[int]:
        """Internal positions allowed by every line."""
        common = set(range(1, self.n_samples))
        for allowed in self._line_allowed:
            common &= allowed
        return sorted(common)

    def _max_spaced_shared(self, line: int) -> int:
        """Largest shared count compatible with ``line``'s minimum length.

        The positions considered are exactly the shared candidate positions
        (allowed by every line), so this bound is valid for the joint problem.
        A dynamic program gives the exact maximum with the required minimum
        spacing before, between and after the shared positions.
        """
        positions = self._shared_candidates()
        if not positions:
            return 0
        min_size = self._line_min_size[line]
        best = [0] * len(positions)
        for right, position in enumerate(positions):
            if position < min_size:
                continue
            if self.n_samples - position < min_size:
                continue
            best[right] = 1
            for left in range(right):
                if position - positions[left] >= min_size:
                    best[right] = max(best[right], best[left] + 1)
        return max(best, default=0)

    def _candidate_counts(
        self,
        n_bkps: Optional[int],
        max_n_bkps: Optional[int],
        exact: Optional[bool],
    ) -> list[int]:
        if n_bkps is not None and max_n_bkps is not None:
            raise ValueError("Give either n_bkps or max_n_bkps, not both.")
        if n_bkps is None and max_n_bkps is None:
            n_bkps = self.n_bkps
            max_n_bkps = self.max_n_bkps
        if n_bkps is None and max_n_bkps is None:
            raise ValueError(
                "A number of shared change points is required: pass n_bkps or "
                "max_n_bkps, either at construction or to predict()."
            )
        if n_bkps is not None:
            if int(n_bkps) < 0:
                raise ValueError("n_bkps must be non-negative.")
            if exact is None:
                exact = True if self.exact is None else bool(self.exact)
            value = int(n_bkps)
            return [value] if exact else list(range(value + 1))
        if int(max_n_bkps) < 0:
            raise ValueError("max_n_bkps must be non-negative.")
        return list(range(int(max_n_bkps) + 1))

    def _conflicts_for_count(self, count: int) -> list[dict]:
        """Structural reasons why ``count`` shared boundaries cannot work."""
        conflicts = []
        candidates = self._shared_candidates()
        if len(candidates) < count:
            conflicts.append(
                {
                    "type": "shared_positions_shortfall",
                    "required": count,
                    "available": len(candidates),
                    "available_positions": list(candidates),
                    "message": (
                        "{} shared change point(s) are required, but only {} "
                        "position(s) are allowed by every line: {}.".format(
                            count, len(candidates), candidates
                        )
                    ),
                }
            )
        for line in range(self.n_lines):
            if self._line_max_bkps[line] < count:
                conflicts.append(
                    {
                        "type": "line_budget_below_shared_count",
                        "line": line,
                        "line_max_bkps": self._line_max_bkps[line],
                        "shared_count": count,
                        "message": (
                            "Line {} has a budget of {} change point(s), but {} "
                            "shared boundary/boundaries are mandatory.".format(
                                line, self._line_max_bkps[line], count
                            )
                        ),
                    }
                )
            maximum = self._max_spaced_shared(line)
            if maximum < count:
                conflicts.append(
                    {
                        "type": "min_size_vs_shared_count",
                        "line": line,
                        "min_size": self._line_min_size[line],
                        "shared_count": count,
                        "max_spaced_shared": maximum,
                        "message": (
                            "Line {} allows at most {} shared change point(s) "
                            "with minimum segment length {}, so {} cannot be "
                            "placed.".format(
                                line, maximum, self._line_min_size[line], count
                            )
                        ),
                    }
                )
        return conflicts

    def explain_infeasibility(
        self,
        n_bkps: Optional[int] = None,
        max_n_bkps: Optional[int] = None,
        exact: Optional[bool] = None,
    ) -> list[dict]:
        """Return structured conflicts, or an empty list if a solution exists.

        Prediction raises :class:`NoJointSegmentation` with the same
        structures in its ``conflicts`` attribute.
        """
        if self.n_samples is None:
            raise RuntimeError("Call fit() before explain_infeasibility().")
        counts = self._candidate_counts(n_bkps, max_n_bkps, exact)
        conflicts: list[dict] = []
        for count in counts:
            conflicts.extend(self._conflicts_for_count(count))

        found = self._search(counts)
        if found is not None:
            return []
        if not self._shared_candidates():
            conflicts.append(
                {
                    "type": "empty_shared_candidate_set",
                    "line_allowed": [sorted(allowed) for allowed in self._line_allowed],
                    "message": (
                        "No internal position is allowed by every line; the "
                        "per-line allowed positions are {}.".format(
                            [sorted(allowed) for allowed in self._line_allowed]
                        )
                    ),
                }
            )
        if not conflicts:
            conflicts.append(
                {
                    "type": "no_feasible_shared_layout",
                    "counts": list(counts),
                    "message": (
                        "No placement of {} shared change point(s) admits a "
                        "partition of every line within its budget and minimum "
                        "segment length.".format(counts)
                    ),
                }
            )
        return conflicts

    def _enumerate_solutions(
        self, counts: Sequence[int]
    ) -> Iterator[JointSegmentationResult]:
        """Yield every feasible joint solution for the requested counts."""
        candidates = self._shared_candidates()
        for count in counts:
            if count > len(candidates):
                continue
            for shared in combinations(candidates, count):
                line_partitions = []
                feasible = True
                for line in range(self.n_lines):
                    partition = self._best_line_partition(line, shared)
                    if partition is None:
                        feasible = False
                        break
                    line_partitions.append(partition)
                if not feasible:
                    continue

                line_bkps = [
                    [*partition[1], self.n_samples] for partition in line_partitions
                ]
                line_costs = [
                    float(self.costs[line].sum_of_costs(line_bkps[line]))
                    for line in range(self.n_lines)
                ]
                yield JointSegmentationResult(
                    upper_bkps=list(shared),
                    line_bkps=line_bkps,
                    line_costs=line_costs,
                    total_cost=float(sum(line_costs)),
                    n_samples=self.n_samples,
                    line_max_bkps=list(self._line_max_bkps),
                )

    @staticmethod
    def _solution_is_better(
        candidate: JointSegmentationResult,
        current: Optional[JointSegmentationResult],
    ) -> bool:
        if current is None:
            return True
        if not isclose(candidate.total_cost, current.total_cost, **_TOL):
            return candidate.total_cost < current.total_cost
        candidate_key = (
            tuple(candidate.upper_bkps),
            tuple(tuple(bkp) for bkp in candidate.line_bkps),
        )
        current_key = (
            tuple(current.upper_bkps),
            tuple(tuple(bkp) for bkp in current.line_bkps),
        )
        return candidate_key < current_key

    def _search(self, counts: Sequence[int]) -> Optional[JointSegmentationResult]:
        best = None
        for solution in self._enumerate_solutions(counts):
            if self._solution_is_better(solution, best):
                best = solution
        return best

    def candidates(
        self,
        n_bkps: Optional[int] = None,
        max_n_bkps: Optional[int] = None,
        exact: Optional[bool] = None,
        limit: Optional[int] = None,
    ) -> list[JointSegmentationResult]:
        """Return all feasible joint solutions, best first.

        This is useful when the upper level wants to compare alternatives,
        for example two different shared boundaries.  Sorting uses the same
        rule as :meth:`predict`: total native cost, then the shared boundary
        sequence, then the per-line actual boundary sequences from earliest to
        latest.

        Args:
            n_bkps: number of shared change points.
            max_n_bkps: maximum number of shared change points.
            exact: interpretation of ``n_bkps``.
            limit: optional maximum number of solutions to return.
        """
        if self.n_samples is None:
            raise RuntimeError("Call fit() before candidates().")
        counts = self._candidate_counts(n_bkps, max_n_bkps, exact)
        solutions = list(self._enumerate_solutions(counts))
        solutions.sort(
            key=lambda solution: (
                solution.total_cost,
                tuple(solution.upper_bkps),
                tuple(tuple(bkp) for bkp in solution.line_bkps),
            )
        )
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be non-negative.")
            solutions = solutions[:limit]
        return solutions

    def predict(
        self,
        n_bkps: Optional[int] = None,
        max_n_bkps: Optional[int] = None,
        exact: Optional[bool] = None,
        **kwargs: Any,
    ) -> JointSegmentationResult:
        """Return the lowest-cost joint segmentation.

        Args:
            n_bkps: number of shared change points.  Exact by default; pass
                ``exact=False`` to treat it as a maximum.
            max_n_bkps: maximum number of shared change points.
            exact: override the exact/maximum interpretation of ``n_bkps``.
            **kwargs: ``line_max_bkps`` (or aliases) and ``allowed`` update
                the per-line constraints for this prediction.

        Returns:
            JointSegmentationResult: shared boundaries, actual per-line
            boundaries and native segment costs.

        Raises:
            RuntimeError: if called before :meth:`fit`.
            NoJointSegmentation: if no shared solution exists; its
                ``conflicts`` attribute describes the incompatible
                requirements.
        """
        if self.n_samples is None:
            raise RuntimeError("Call fit() before predict().")
        self._apply_predict_overrides(kwargs)
        counts = self._candidate_counts(n_bkps, max_n_bkps, exact)
        best = self._search(counts)
        if best is None:
            if len(counts) == 1:
                conflicts = self._conflicts_for_count(counts[0])
            else:
                conflicts = []
                for count in counts:
                    conflicts.extend(self._conflicts_for_count(count))
            if not conflicts:
                conflicts = (
                    self.explain_infeasibility(
                        n_bkps=max(counts) if counts else None,
                        max_n_bkps=None,
                        exact=True,
                    )
                    if counts
                    else []
                )
            if not conflicts:
                conflicts = [
                    {
                        "type": "no_feasible_shared_layout",
                        "counts": list(counts),
                        "message": (
                            "No shared layout satisfies every line's allowed "
                            "positions, budget and minimum segment length."
                        ),
                    }
                ]
            raise NoJointSegmentation(
                "No joint segmentation satisfies all line and upper-level constraints.",
                conflicts=conflicts,
            )

        self._last_solution = best
        self.result_ = best
        self.upper_bkps = best.upper_bkps
        self.line_bkps = best.line_bkps
        self.line_costs = best.line_costs
        self.total_cost = best.total_cost
        return best

    def _apply_predict_overrides(self, kwargs: dict) -> None:
        budget_keys = (
            "line_n_bkps",
            "line_max_bkps",
            "max_bkps",
            "line_budgets",
            "max_bkps_line",
            "n_bkps_per_line",
        )
        budget = None
        for key in budget_keys:
            if key in kwargs:
                if budget is not None:
                    raise TypeError("Give only one per-line budget argument.")
                budget = kwargs.pop(key)
        if budget is not None:
            budgets = _per_line(budget, self.n_lines, "line_max_bkps")
            self._line_max_bkps = [int(value) for value in budgets]
            if any(value < 0 for value in self._line_max_bkps):
                raise ValueError("line_max_bkps must be non-negative.")
            self._start_tables = {}
            self._last_solution = None
        if "allowed" in kwargs:
            allowed_specs = kwargs.pop("allowed")
            allowed_per_line = _allowed_per_line(allowed_specs, self.n_lines)
            self._line_allowed = [
                _normalise_allowed(
                    allowed_per_line[line], self.n_samples, self._line_jump[line]
                )
                for line in range(self.n_lines)
            ]
            self._start_tables = {}
            for line in range(self.n_lines):
                setattr(self, "_points_{}".format(line), None)
            self._last_solution = None
        if kwargs:
            raise TypeError(
                "Unexpected keyword argument(s): {}.".format(", ".join(sorted(kwargs)))
            )

    def fit_predict(
        self,
        signals: Any,
        *more_signals: Any,
        n_bkps: Optional[int] = None,
        max_n_bkps: Optional[int] = None,
        exact: Optional[bool] = None,
        **kwargs: Any,
    ) -> JointSegmentationResult:
        """Fit and predict in one call."""
        self.fit(signals, *more_signals, **kwargs)
        return self.predict(n_bkps=n_bkps, max_n_bkps=max_n_bkps, exact=exact)


# Alternate spelling for the estimator.
JointSegmentation = JointDynp


def joint_segmentation(
    signals: Any,
    n_bkps: Optional[int] = None,
    models: Any = "l2",
    custom_costs: Any = None,
    min_size: Any = 2,
    jump: Any = 5,
    params: Any = None,
    line_max_bkps: Any = None,
    allowed: Any = None,
    exact: Optional[bool] = None,
    max_n_bkps: Optional[int] = None,
) -> JointSegmentationResult:
    """Functional entry point for joint segmentation.

    Thin wrapper around :class:`JointDynp`; see that class for argument
    semantics and for the deterministic tie-breaking rule.
    """
    estimator = JointDynp(
        models=models,
        custom_costs=custom_costs,
        min_size=min_size,
        jump=jump,
        params=params,
        line_max_bkps=line_max_bkps,
        allowed=allowed,
        exact=exact,
    )
    return estimator.fit_predict(
        signals, n_bkps=n_bkps, max_n_bkps=max_n_bkps, exact=exact
    )
