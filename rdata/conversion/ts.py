"""
Alignment of R time series (``ts``) on their original time grids.

R stores a ``ts`` object as a plain vector plus a ``tsp`` header with the
start, end and sampling frequency. The header values are floating point
years, so two series reporting the same theoretical position (e.g. 1/3 of
a year sampled at frequencies 3 and 6) may differ in their last decimals.

This module snaps each header to the only equidistant grid that can
actually hold the stored values, joins several series on the union of
their real time points (without building a common higher frequency
grid) and lets the result be split back into the original series.

"""
from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import pandas as pd

from ..missing import get_na_value

if TYPE_CHECKING:
    import numpy.typing as npt

#: Default tolerance, in years, accepted when snapping the floating point
#: ``tsp`` endpoints to the equidistant grid of the series.
DEFAULT_TSP_TOLERANCE: Final[float] = 1e-6

#: Attribute under which the recovered header metadata are stored.
TS_METADATA_ATTR: Final[str] = "rdata_ts_metadata"


class TSPIncompatibleError(ValueError):
    """Raised when a ``tsp`` header cannot describe the stored values."""


class AmbiguousTSPError(ValueError):
    """Raised when several grids are compatible with a ``tsp`` header."""

    def __init__(
        self,
        name: str,
        interpretations: Sequence[TSInterpretation],
    ) -> None:
        """Build the error with every grid compatible with the header."""
        self.name = name
        self.interpretations = tuple(interpretations)
        super().__init__(
            f"The tsp header of series {name!r} admits "
            f"{len(self.interpretations)} valid interpretations: "
            f"{self.interpretations!r}. Resolve it with "
            "ts_interpretations before combining.",
        )


@dataclass(frozen=True)
class TSInterpretation:
    """One equidistant grid compatible with the header of a series.

    Attributes:
        start: Snapped start of the grid, in fractional years.
        end: Snapped end of the grid, in fractional years.
        frequency: Samples per year of the grid.

    """

    start: Fraction
    end: Fraction
    frequency: int


@dataclass(frozen=True)
class TSMetadata:
    """Header and grid information recovered from a R ``ts`` object.

    Attributes:
        start: Raw ``tsp`` start, in floating point years, as recorded.
        end: Raw ``tsp`` end, in floating point years, as recorded.
        frequency: Number of samples per year of the original series.
        grid_start: Start of the selected grid, in fractional years.
        grid_end: End of the selected grid, in fractional years.
        tolerance: Tolerance, in years, used to snap the raw endpoints.
        interpretations: All grids compatible with the raw header.

    """

    start: float
    end: float
    frequency: int
    grid_start: Fraction
    grid_end: Fraction
    tolerance: float
    interpretations: tuple[TSInterpretation, ...]

    @property
    def grid(self) -> TSInterpretation:
        """Selected grid, guaranteed to be among the interpretations."""
        selected = TSInterpretation(
            self.grid_start,
            self.grid_end,
            self.frequency,
        )
        assert selected in self.interpretations
        return selected


@dataclass(frozen=True)
class TSSeriesRecord:
    """One time series together with its recovered metadata.

    Attributes:
        series: Series indexed by fractional years. It is indexed by
            :class:`~fractions.Fraction` (or integers for annual data,
            as in :func:`~rdata.conversion.ts_constructor`).
        metadata: Recovered header metadata, also available through
            ``series.attrs``.

    """

    series: pd.Series[Any]
    metadata: TSMetadata


def _as_frequency(frequency: float) -> int:
    frequency_int = int(frequency)
    if not np.isclose(float(frequency_int), frequency):
        msg = f"Non-integer ts frequency {frequency!r} is not supported."
        raise ValueError(msg)
    if frequency_int < 1:
        msg = f"ts frequency must be positive, got {frequency!r}."
        raise ValueError(msg)
    return frequency_int


def _unpack_tsp(
    tsp: Sequence[float] | Mapping[str, float],
) -> tuple[float, float, float]:
    if isinstance(tsp, Mapping):
        try:
            return float(tsp["start"]), float(tsp["end"]), float(
                tsp["frequency"],
            )
        except KeyError as exc:
            msg = "tsp mapping must contain 'start', 'end' and 'frequency'."
            raise ValueError(msg) from exc

    if len(tsp) != 3:  # noqa: PLR2004
        msg = "tsp must contain exactly the start, end and frequency."
        raise ValueError(msg)

    return float(tsp[0]), float(tsp[1]), float(tsp[2])


def ts_interpretations(
    start: float,
    end: float,
    frequency: float,
    n_values: int,
    *,
    tolerance: float = DEFAULT_TSP_TOLERANCE,
) -> tuple[TSInterpretation, ...]:
    """
    Find every equidistant grid compatible with a ``tsp`` header.

    A grid is valid when both its first and last time points lie no
    farther than ``tolerance`` years from the recorded start and end,
    respectively, and when it contains exactly ``n_values`` points at
    the given ``frequency``.

    Args:
        start: Raw ``tsp`` start, in floating point years.
        end: Raw ``tsp`` end, in floating point years.
        frequency: Samples per year recorded in the header.
        n_values: Number of values stored in the body of the series.
        tolerance: Maximum accepted distance, in years, between each
            raw endpoint and its grid point.

    Returns:
        Valid interpretations, ordered from the closest to the raw
        header to the farthest.

    See Also:
        interpret_ts

    """
    freq = _as_frequency(frequency)

    if n_values < 0:
        msg = "n_values must be non-negative."
        raise ValueError(msg)

    if tolerance < 0:
        msg = "tolerance must be non-negative."
        raise ValueError(msg)

    raw_start = Fraction(start)
    raw_end = Fraction(end)
    start_lower = raw_start - Fraction(tolerance)
    start_upper = raw_start + Fraction(tolerance)
    end_lower = raw_end - Fraction(tolerance)
    end_upper = raw_end + Fraction(tolerance)

    center_slot = round(start * freq)
    reach = max(1, int(np.ceil(tolerance * freq)) + 1)

    candidates: list[TSInterpretation] = []
    for slot in range(center_slot - reach, center_slot + reach + 1):
        grid_start = Fraction(slot, freq)
        if not start_lower <= grid_start <= start_upper:
            continue

        grid_end = grid_start + Fraction(n_values - 1, freq)
        if not end_lower <= grid_end <= end_upper:
            continue

        candidates.append(TSInterpretation(grid_start, grid_end, freq))

    candidates.sort(
        key=lambda interpretation: (
            abs(interpretation.start - raw_start),
            abs(interpretation.end - raw_end),
        ),
    )
    return tuple(candidates)


def _grid_index(
    grid_start: Fraction,
    grid_end: Fraction,
    frequency: int,
) -> npt.NDArray[Any]:
    n_points = int((grid_end - grid_start) * frequency) + 1
    index: npt.NDArray[Any] = np.array(
        [
            grid_start + Fraction(position, frequency)
            for position in range(n_points)
        ],
    )
    if frequency == 1:
        index = index.astype(int)
    return index


def _build_series(
    obj: npt.NDArray[Any],
    metadata: TSMetadata,
) -> pd.Series[Any]:
    index = _grid_index(
        metadata.grid_start,
        metadata.grid_end,
        metadata.frequency,
    )
    series = pd.Series(obj, index=index)
    series.attrs[TS_METADATA_ATTR] = metadata
    return series


def interpret_ts(
    obj: npt.NDArray[Any],
    tsp: Sequence[float] | Mapping[str, float],
    *,
    tolerance: float = DEFAULT_TSP_TOLERANCE,
) -> TSSeriesRecord:
    """
    Snap a raw ``tsp`` header to the grid of a stored time series.

    Args:
        obj: NumPy array with the values of the R ``ts`` object.
        tsp: Raw ``tsp`` attribute, as a ``(start, end, frequency)``
            sequence or as a mapping.
        tolerance: Maximum accepted distance, in years, between each
            raw endpoint and its grid point.

    Returns:
        Record containing the indexed series and its metadata.

    Raises:
        TSPIncompatibleError: If no grid with the reported frequency can
            hold ``obj`` while matching both endpoints within
            ``tolerance``.

    See Also:
        ts_interpretations, combine_ts

    """
    start, end, frequency = _unpack_tsp(tsp)
    freq = _as_frequency(frequency)

    interpretations = ts_interpretations(
        start,
        end,
        freq,
        obj.size,
        tolerance=tolerance,
    )

    if not interpretations:
        msg = (
            f"The tsp header ({start!r}, {end!r}, {freq!r}) is "
            f"incompatible with the {obj.size} stored value(s): no "
            f"equidistant grid of frequency {freq} can place its start "
            f"and end within {tolerance!r} years of the recorded "
            "endpoints."
        )
        raise TSPIncompatibleError(msg)

    selected = interpretations[0]
    metadata = TSMetadata(
        start=start,
        end=end,
        frequency=freq,
        grid_start=selected.start,
        grid_end=selected.end,
        tolerance=tolerance,
        interpretations=interpretations,
    )
    return TSSeriesRecord(_build_series(obj, metadata), metadata)


def resolve_ts(
    record: TSSeriesRecord,
    interpretation: TSInterpretation,
) -> TSSeriesRecord:
    """
    Select one of the valid grids of an ambiguous header.

    Args:
        record: Record returned by :func:`interpret_ts`.
        interpretation: One of the grids listed in
            ``record.metadata.interpretations``.

    Returns:
        New record rebuilt on the selected grid, whose metadata retain
            only that interpretation.

    Raises:
        ValueError: If the given grid is not compatible with the header.

    """
    if interpretation not in record.metadata.interpretations:
        msg = (
            f"{interpretation!r} is not a valid interpretation of the "
            f"header: {record.metadata.interpretations!r}."
        )
        raise ValueError(msg)

    metadata = TSMetadata(
        start=record.metadata.start,
        end=record.metadata.end,
        frequency=record.metadata.frequency,
        grid_start=interpretation.start,
        grid_end=interpretation.end,
        tolerance=record.metadata.tolerance,
        interpretations=(interpretation,),
    )
    return TSSeriesRecord(
        _build_series(record.series.to_numpy(), metadata),
        metadata,
    )


def _legacy_metadata(
    start: float,
    end: float,
    frequency: int,
) -> TSMetadata:
    grid_start = Fraction(
        int(round(start * frequency)),  # noqa: RUF046
        frequency,
    )
    grid_end = Fraction(
        int(round(end * frequency)),  # noqa: RUF046
        frequency,
    )
    interpretation = TSInterpretation(grid_start, grid_end, frequency)
    return TSMetadata(
        start=start,
        end=end,
        frequency=frequency,
        grid_start=grid_start,
        grid_end=grid_end,
        tolerance=0.0,
        interpretations=(interpretation,),
    )


def build_ts_series(
    obj: npt.NDArray[Any],
    start: float,
    end: float,
    frequency: int,
) -> pd.Series[Any]:
    """
    Build the legacy indexed series produced by :func:`ts_constructor`.

    The endpoints are snapped to their nearest grid slot, without a
    tolerance check, and the recovered metadata are attached to the
    returned series.

    Args:
        obj: NumPy array with the values of the R ``ts`` object.
        start: Raw ``tsp`` start, in floating point years.
        end: Raw ``tsp`` end, in floating point years.
        frequency: Samples per year recorded in the header.

    Returns:
        Series indexed by fractional years.

    """
    metadata = _legacy_metadata(start, end, frequency)
    return _build_series(obj, metadata)


def ts_metadata(
    series: pd.Series[Any] | pd.DataFrame,
    name: str | None = None,
) -> TSMetadata:
    """
    Return the metadata recovered for a series or a combined column.

    Args:
        series: Series returned by :func:`interpret_ts` or
            :func:`build_ts_series`, or a combined table returned by
            :func:`combine_ts`.
        name: Column name when querying a combined table.

    Returns:
        Recovered metadata of the series.

    """
    if isinstance(series, pd.DataFrame):
        if name is None:
            msg = "A column name is required to query a combined table."
            raise ValueError(msg)
        metadata = series.attrs[TS_METADATA_ATTR][name]
    else:
        metadata = series.attrs[TS_METADATA_ATTR]

    assert isinstance(metadata, TSMetadata)
    return metadata


def _normalize_series(
    series: Any,  # noqa: ANN401
) -> list[tuple[str, pd.Series[Any]]]:
    if isinstance(series, Mapping):
        items = list(series.items())
    else:
        items = []
        for position, item in enumerate(series):
            if isinstance(item, tuple):
                items.append(item)
            else:
                item_name = item.name if item.name is not None else position
                items.append((item_name, item))

    normalized: list[tuple[str, pd.Series[Any]]] = []
    for name, individual in items:
        if not isinstance(individual, pd.Series):
            msg = f"Series {name!r} is not a pandas.Series."
            raise TypeError(msg)
        normalized.append((str(name), individual))
    return normalized


def _inferred_metadata(
    individual: pd.Series[Any],
) -> TSMetadata:
    index = individual.index
    if len(index) < 2:  # noqa: PLR2004
        msg = (
            "A series without ts metadata needs at least two time "
            "points to infer its frequency."
        )
        raise ValueError(msg)

    steps = {index[pos + 1] - index[pos] for pos in range(len(index) - 1)}
    if len(steps) != 1:
        msg = "A series without ts metadata must have a uniform index."
        raise ValueError(msg)

    step = steps.pop()
    if not isinstance(step, Fraction) or step.numerator != 1:
        msg = f"Index step {step!r} is not a reciprocal integer year."
        raise ValueError(msg)

    frequency = step.denominator
    start = float(index[0])
    end = float(index[-1])
    return _legacy_metadata(
        start,
        end,
        frequency,
    )


def _fill_value(individual: pd.Series[Any]) -> Any:  # noqa: ANN401
    try:
        return get_na_value(np.dtype(individual.dtype))
    except NotImplementedError:
        return np.nan


def combine_ts(
    series: Any,  # noqa: ANN401
) -> pd.DataFrame:
    """
    Join time series on the union of their actual time points.

    The table only contains time points reported by at least one input
    series: no common higher-frequency grid is built, which matters when
    the series frequencies are different and coprime. Positions not
    reported by a series are filled with its missing value, while values
    explicitly missing in the original report are preserved.

    Args:
        series: Mapping of names to series, iterable of ``(name,
            series)`` pairs or iterable of named series. The series must
            come from :func:`interpret_ts`, :func:`build_ts_series` or
            :func:`~rdata.conversion.ts_constructor`, or carry a uniform
            fractional-year index.

    Returns:
        DataFrame indexed by the sorted union of the reported time
        points, with one column per input series.

    Raises:
        AmbiguousTSPError: If an input header admits several grids and
            the ambiguity has not been resolved beforehand.

    See Also:
        interpret_ts, decompose_ts, select_window

    """
    normalized = _normalize_series(series)

    metadata_by_name: dict[str, TSMetadata] = {}
    grids: dict[str, dict[Any, Any]] = {}
    time_points: set[Any] = set()

    for name, individual in normalized:
        metadata = individual.attrs.get(TS_METADATA_ATTR)
        if metadata is None:
            metadata = _inferred_metadata(individual)
        assert isinstance(metadata, TSMetadata)

        if len(metadata.interpretations) > 1:
            raise AmbiguousTSPError(name, metadata.interpretations)

        metadata_by_name[name] = metadata
        grid = dict(zip(individual.index, individual.array, strict=True))
        grids[name] = grid
        time_points.update(grid.keys())

    union = sorted(time_points)
    data = {
        name: [
            grids[name][time_point]
            if time_point in grids[name]
            else _fill_value(individual)
            for time_point in union
        ]
        for name, individual in normalized
    }

    combined = pd.DataFrame(data, index=union)
    combined.attrs[TS_METADATA_ATTR] = metadata_by_name
    return combined


def select_window(
    combined: pd.DataFrame,
    start: float | Fraction | None = None,
    end: float | Fraction | None = None,
) -> pd.DataFrame:
    """
    Select the reported time points inside an everyday query window.

    Only time points actually present in the table are returned: the
    window is intersected with the reported grids rather than expanded.

    Args:
        combined: Table returned by :func:`combine_ts`.
        start: Start of the window, in fractional years. ``None`` means
            the first reported time point.
        end: End of the window, in fractional years. ``None`` means the
            last reported time point.

    Returns:
        Slice of the combined table within the window.

    """
    labels = list(combined.index)
    start_position = (
        0
        if start is None
        else bisect.bisect_left(labels, Fraction(start))
    )
    end_position = (
        len(labels)
        if end is None
        else bisect.bisect_right(labels, Fraction(end))
    )

    return combined.iloc[start_position:end_position]


def decompose_ts(
    combined: pd.DataFrame,
) -> dict[str, pd.Series[Any]]:
    """
    Split a combined table back into the original per-instrument series.

    Each returned series keeps the frequency and positions of its
    original report: time points introduced only by other instruments
    are dropped, while values explicitly reported as missing are kept.

    Args:
        combined: Table returned by :func:`combine_ts`.

    Returns:
        Mapping of column names to the reconstructed original series.

    See Also:
        combine_ts

    """
    metadata_by_name = combined.attrs[TS_METADATA_ATTR]
    result: dict[str, pd.Series[Any]] = {}

    for name, metadata in metadata_by_name.items():
        assert isinstance(metadata, TSMetadata)
        index = _grid_index(
            metadata.grid_start,
            metadata.grid_end,
            metadata.frequency,
        )
        individual = combined[name].reindex(index)
        individual.attrs[TS_METADATA_ATTR] = metadata
        result[name] = individual

    return result
