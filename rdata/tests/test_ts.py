"""Tests of the alignment of R ``ts`` objects on their original grids."""

from fractions import Fraction

import numpy as np
import pandas as pd
import pytest

from rdata.conversion import (
    TS_METADATA_ATTR,
    AmbiguousTSPError,
    TSPIncompatibleError,
    combine_ts,
    decompose_ts,
    interpret_ts,
    resolve_ts,
    select_window,
    ts_constructor,
    ts_interpretations,
    ts_metadata,
)
from rdata.missing import R_FLOAT_NA, R_INT_NA, is_na

YEAR = 2000


def _instrument_a() -> tuple[str, object]:
    """Frequency 3, two values at 1/3 and 2/3 of the year."""
    start = YEAR + Fraction(1, 3) + 1e-7
    end = YEAR + Fraction(2, 3) - 1e-7
    record = interpret_ts(
        np.array([10.0, 30.0]),
        (float(start), float(end), 3.0),
    )
    return "instrument_a", record


def _instrument_b() -> tuple[str, object]:
    """Frequency 6, values at 2/6, 3/6 and 4/6, middle one missing."""
    start = YEAR + Fraction(2, 6) - 2e-7
    end = YEAR + Fraction(4, 6) + 1e-7
    record = interpret_ts(
        np.array([100.0, R_FLOAT_NA, 300.0]),
        (float(start), float(end), 6.0),
    )
    return "instrument_b", record


def test_interpret_ts_snaps_header_to_unique_grid() -> None:
    """Only the grid that can hold the body values is accepted."""
    _, record = _instrument_a()
    metadata = record.metadata

    assert metadata.frequency == 3  # noqa: PLR2004
    assert len(metadata.interpretations) == 1
    assert metadata.grid_start == YEAR + Fraction(1, 3)
    assert metadata.grid_end == YEAR + Fraction(2, 3)

    expected = pd.Series(
        [10.0, 30.0],
        index=[YEAR + Fraction(1, 3), YEAR + Fraction(2, 3)],
    )
    pd.testing.assert_series_equal(record.series, expected)


def test_tsp_mapping_and_int_payload() -> None:
    """The header can be passed as a mapping; integer NA are supported."""
    record = interpret_ts(
        np.array([1, R_INT_NA], dtype=np.int32),
        {
            "start": float(YEAR + Fraction(1, 2)),
            "end": float(YEAR + 1),
            "frequency": 2.0,
        },
    )
    assert record.metadata.frequency == 2  # noqa: PLR2004
    assert is_na(record.series.to_numpy()).tolist() == [False, True]


def test_combine_ts_aligns_coincident_fractional_positions() -> None:
    """The 1/3 year positions of both instruments coincide exactly."""
    (name_a, record_a), (name_b, record_b) = (
        _instrument_a(),
        _instrument_b(),
    )
    combined = combine_ts({name_a: record_a.series, name_b: record_b.series})

    assert list(combined.index) == [
        YEAR + Fraction(1, 3),
        YEAR + Fraction(1, 2),
        YEAR + Fraction(2, 3),
    ]

    first = YEAR + Fraction(1, 3)
    middle = YEAR + Fraction(1, 2)
    last = YEAR + Fraction(2, 3)

    # Both endpoints are reported by both instruments.
    assert combined.loc[first, name_a] == 10.0  # noqa: PLR2004
    assert combined.loc[first, name_b] == 100.0  # noqa: PLR2004
    assert combined.loc[last, name_a] == 30.0  # noqa: PLR2004
    assert combined.loc[last, name_b] == 300.0  # noqa: PLR2004

    # Instrument A did not report the middle point, while B reported NA.
    assert is_na(np.array(combined.loc[middle, name_a]))
    assert is_na(np.array(combined.loc[middle, name_b]))


def test_combine_ts_no_common_grid_with_coprime_freqs() -> None:
    """Only reported time points appear, never a full LCM year grid."""
    record_a = interpret_ts(
        np.array([1.0]),
        (float(YEAR + Fraction(1, 2)), float(YEAR + Fraction(1, 2)), 2.0),
    )
    record_b = interpret_ts(
        np.array([1.0, 2.0]),
        (
            float(YEAR + Fraction(1, 3)),
            float(YEAR + Fraction(2, 3)),
            3.0,
        ),
    )
    combined = combine_ts(
        [("a", record_a.series), ("b", record_b.series)],
    )

    assert list(combined.index) == [
        YEAR + Fraction(1, 3),
        YEAR + Fraction(1, 2),
        YEAR + Fraction(2, 3),
    ]
    assert YEAR + Fraction(1, 6) not in combined.index
    assert YEAR + Fraction(5, 6) not in combined.index


def test_select_window_intersects_reported_points() -> None:
    """Query windows only return time points that were actually reported."""
    (name_a, record_a), (name_b, record_b) = (
        _instrument_a(),
        _instrument_b(),
    )
    combined = combine_ts({name_a: record_a.series, name_b: record_b.series})

    first = YEAR + Fraction(1, 3)
    middle = YEAR + Fraction(1, 2)

    window = select_window(combined, first, middle)
    assert list(window.index) == [first, middle]

    open_window = select_window(combined, start=middle)
    assert list(open_window.index) == [
        middle,
        YEAR + Fraction(2, 3),
    ]


def test_decompose_ts_recovers_original_frequency_and_positions() -> None:
    """Each instrument gets its own frequency and reported positions back."""
    (name_a, record_a), (name_b, record_b) = (
        _instrument_a(),
        _instrument_b(),
    )
    combined = combine_ts({name_a: record_a.series, name_b: record_b.series})
    decomposed = decompose_ts(combined)

    assert list(decomposed[name_a].index) == [
        YEAR + Fraction(1, 3),
        YEAR + Fraction(2, 3),
    ]
    assert ts_metadata(decomposed[name_a]).frequency == 3  # noqa: PLR2004

    assert list(decomposed[name_b].index) == [
        YEAR + Fraction(2, 6),
        YEAR + Fraction(3, 6),
        YEAR + Fraction(4, 6),
    ]
    assert ts_metadata(decomposed[name_b]).frequency == 6  # noqa: PLR2004
    assert is_na(decomposed[name_b].to_numpy()).tolist() == [
        False,
        True,
        False,
    ]

    np.testing.assert_array_equal(
        decomposed[name_a].to_numpy(),
        record_a.series.to_numpy(),
    )
    assert ts_metadata(combined, name_a).grid_start == (
        YEAR + Fraction(1, 3)
    )


def test_ambiguous_header_keeps_two_valid_interpretations() -> None:
    """A wide tolerance can make two adjacent starts legal."""
    interpretations = ts_interpretations(
        start=YEAR + 0.25,
        end=YEAR + 0.75,
        frequency=2.0,
        n_values=2,
        tolerance=0.5,
    )

    assert len(interpretations) == 2  # noqa: PLR2004
    assert interpretations[0].start == YEAR
    assert interpretations[1].start == YEAR + Fraction(1, 2)
    assert interpretations[0].end == YEAR + Fraction(1, 2)
    assert interpretations[1].end == YEAR + 1

    record = interpret_ts(
        np.array([1.0, 2.0]),
        (YEAR + 0.25, YEAR + 0.75, 2.0),
        tolerance=0.5,
    )
    with pytest.raises(AmbiguousTSPError, match="2 valid interpretations"):
        combine_ts({"ambiguous": record.series})

    resolved = resolve_ts(record, interpretations[1])
    combined = combine_ts({"ambiguous": resolved.series})
    assert list(combined.index) == [
        YEAR + Fraction(1, 2),
        YEAR + 1,
    ]


def test_incompatible_header_reports_header_and_value_count() -> None:
    """Moving only the end makes no legal start hold the body length."""
    with pytest.raises(TSPIncompatibleError) as excinfo:
        interpret_ts(
            np.array([1.0, 2.0]),
            (
                float(YEAR + Fraction(1, 3)),
                float(YEAR + 1),
                3.0,
            ),
        )

    message = str(excinfo.value)
    assert "2 stored value" in message
    assert "frequency 3" in message


def test_resolve_ts_rejects_foreign_interpretation() -> None:
    """Only grids listed as valid can be selected."""
    _, record = _instrument_a()
    foreign = record.metadata.interpretations[0]
    foreign = type(foreign)(
        foreign.start + Fraction(1, 3),
        foreign.end + Fraction(1, 3),
        foreign.frequency,
    )
    with pytest.raises(ValueError, match="not a valid interpretation"):
        resolve_ts(record, foreign)


def test_ts_constructor_keeps_legacy_series_and_attaches_metadata() -> None:
    """The existing ts-to-Series conversion is preserved."""
    series = ts_constructor(
        np.array([1.0, 2.0, 3.0]),
        {"tsp": (YEAR + Fraction(2, 12), YEAR + Fraction(4, 12), 12.0)},
    )
    expected = pd.Series(
        {
            YEAR + Fraction(2, 12): 1.0,
            YEAR + Fraction(3, 12): 2.0,
            YEAR + Fraction(4, 12): 3.0,
        },
    )
    pd.testing.assert_series_equal(series, expected)

    metadata = series.attrs[TS_METADATA_ATTR]
    assert metadata.frequency == 12  # noqa: PLR2004
    assert metadata.grid_start == YEAR + Fraction(2, 12)


def test_annual_frequency_uses_integer_index() -> None:
    """Frequency one keeps the previous integer year index."""
    record = interpret_ts(
        np.array([1.0, 2.0]),
        (float(YEAR), float(YEAR + 1), 1.0),
    )
    assert list(record.series.index) == [YEAR, YEAR + 1]
    assert isinstance(record.series.index[0], (int, np.integer))
