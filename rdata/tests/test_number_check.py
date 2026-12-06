"""Tests for deferred-string row-number prefix checks."""

from __future__ import annotations

import numpy as np
import pytest

import rdata
from rdata._number_check import (
    NumberSeries,
    RowQuery,
    _run_query,
    _series_from_state,
    read_number_column,
)
from rdata.parser import (
    RData,
    RExtraInfo,
    RObject,
    RObjectInfo,
    RObjectType,
    RVersions,
)
from rdata.unparser import unparse_data


def _symbol(name: str) -> RObject:
    char = RObject(
        info=RObjectInfo(
            type=RObjectType.CHAR,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=name.encode("ascii"),
        attributes=None,
        tag=None,
        referenced_object=None,
    )
    return RObject(
        info=RObjectInfo(
            type=RObjectType.SYM,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=char,
        attributes=None,
        tag=None,
        referenced_object=None,
    )


def _real(values: list[float]) -> RObject:
    return RObject(
        info=RObjectInfo(
            type=RObjectType.REAL,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=np.array(values, dtype=np.float64),
        attributes=None,
        tag=None,
        referenced_object=None,
    )


def _integer(value: int) -> RObject:
    return RObject(
        info=RObjectInfo(
            type=RObjectType.INT,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=np.array([value], dtype=np.int32),
        attributes=None,
        tag=None,
        referenced_object=None,
    )


def _nil() -> RObject:
    return RObject(
        info=RObjectInfo(
            type=RObjectType.NILVALUE,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=None,
        attributes=None,
        tag=None,
        referenced_object=None,
    )


def _compact_state(start: int, step: int, length: int) -> RObject:
    return _real([float(length), float(start), float(step)])


def _deferred_altrep(
    start: int,
    step: int,
    length: int,
    scipen: int,
) -> RObject:
    slots = RObject(
        info=RObjectInfo(
            type=RObjectType.LIST,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=(_symbol("base"), _nil()),
        attributes=None,
        tag=None,
        referenced_object=None,
    )
    altrep_info = RObject(
        info=RObjectInfo(
            type=RObjectType.LIST,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=(_symbol("deferred_string"), slots),
        attributes=None,
        tag=None,
        referenced_object=None,
    )
    state = RObject(
        info=RObjectInfo(
            type=RObjectType.LIST,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=(_compact_state(start, step, length), _integer(scipen)),
        attributes=None,
        tag=None,
        referenced_object=None,
    )
    return RObject(
        info=RObjectInfo(
            type=RObjectType.ALTREP,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=(altrep_info, state, _nil()),
        attributes=None,
        tag=None,
        referenced_object=None,
    )


def _write_deferred_file(
    path: object,
    start: int,
    step: int,
    length: int,
    scipen: int,
) -> None:
    r_data = RData(
        versions=RVersions(format=3, serialized=196610, minimum=131840),
        extra=RExtraInfo(encoding="UTF-8"),
        object=_deferred_altrep(start, step, length, scipen),
    )
    path.write_bytes(
        unparse_data(r_data, file_format="xdr", file_type="rds"),
    )


def _brute(
    series: NumberSeries,
    start: int,
    stop: int,
    a_prefix: str,
    b_prefix: str,
    a_scipen: int,
    b_scipen: int,
) -> tuple[int, int, int]:
    a_rows = []
    b_rows = []
    for row in range(start, min(stop, series.length)):
        value = series.value_at(row)
        if rdata.label_text(value, a_scipen).startswith(a_prefix):
            a_rows.append(row)
        if rdata.label_text(value, b_scipen).startswith(b_prefix):
            b_rows.append(row)
    a_set = set(a_rows)
    b_set = set(b_rows)
    return (
        len(a_set - b_set),
        len(b_set - a_set),
        len(a_set & b_set),
    )


def test_label_text_matches_numpy() -> None:
    """The label helper must reproduce the deferred-string choice."""
    values = [
        -2**31 + 1,
        -123456789,
        -1000,
        -1,
        0,
        1,
        10,
        100,
        999,
        1000,
        1001,
        1010,
        1100,
        10000,
        100000,
        10**9,
        2**31 - 1,
    ]
    for scipen in range(-8, 9):
        for value in values:
            fixed = np.format_float_positional(float(value), trim="-")
            scientific = np.format_float_scientific(
                float(value), trim="-",
            )
            expected = (
                scientific
                if len(fixed) - len(scientific) > scipen
                else fixed
            )
            assert rdata.label_text(value, scipen) == expected


def test_example_common_and_disjoint() -> None:
    """The example must distinguish a common row from disjoint hits."""
    series = NumberSeries(1000, 1000, 3)
    common = _run_query(
        series, RowQuery(0, 3, "100", "1e"), 0, -2,
    )
    assert (common.a_only, common.b_only, common.common) == (0, 0, 1)
    assert common.first_common is not None
    assert common.first_common.row == 0

    disjoint = _run_query(
        series, RowQuery(0, 3, "100", "2e"), 0, -2,
    )
    assert (disjoint.a_only, disjoint.b_only, disjoint.common) == (1, 1, 0)
    assert disjoint.first_common is None


@pytest.mark.parametrize(
    ("series", "prefixes", "scipen_a", "scipen_b"),
    [
        (NumberSeries(0, 1, 40), ["", "0", "1", "1e", "10", "-1"], 0, -2),
        (NumberSeries(-20, 1, 40), ["", "-1", "1e", "-2e"], -2, 0),
        (NumberSeries(9, 1, 30), ["9", "1", "9.", "1e+0"], 0, -1),
        (NumberSeries(100, 1, 90), ["1", "10", "100", "1e"], -2, 0),
    ],
)
def test_counts_match_brute_force(
    series: NumberSeries,
    prefixes: list[str],
    scipen_a: int,
    scipen_b: int,
) -> None:
    """Counts must agree with a row-by-row reference on small ranges."""
    for a_prefix in prefixes:
        for b_prefix in prefixes:
            result = _run_query(
                series,
                RowQuery(0, series.length, a_prefix, b_prefix),
                scipen_a,
                scipen_b,
            )
            expected = _brute(
                series,
                0,
                series.length,
                a_prefix,
                b_prefix,
                scipen_a,
                scipen_b,
            )
            assert (result.a_only, result.b_only, result.common) == expected


def test_counts_are_independent_of_range_length() -> None:
    """A huge arithmetic range must be counted without expanding it."""
    series = NumberSeries(-2**31 + 2, 1, 2**32 - 3)
    result = _run_query(
        series, RowQuery(0, len(series), "1e", "2e"), 0, -2,
    )
    assert result.a_only > 0
    assert result.b_only > 0
    assert result.common == 0


def test_range_across_decimal_digit_boundary() -> None:
    """Samples must reflect the literal spelling at a digit boundary."""
    series = NumberSeries(9990, 1, 20)
    # Crossing from four digits to five changes both literal length and
    # the fixed/scientific choice.
    result = _run_query(
        series, RowQuery(0, len(series), "9", "1000"), -5, 0,
    )
    assert result.a_only > 0
    assert result.b_only > 0
    assert result.common == 0
    assert rdata.label_text(9999, -5) == "9999"
    assert rdata.label_text(10000, -5) == "1e+04"
    assert rdata.label_text(9990, -5) == "9.99e+03"


def test_read_file_keeps_sequence_compact(tmp_path: object) -> None:
    """Reading must recover the compact sequence from the file."""
    path = tmp_path / "deferred.rds"
    _write_deferred_file(path, 1000, 1000, 3, 0)
    column = read_number_column(str(path), extension=".rds")
    assert column.series == NumberSeries(1000, 1000, 3)
    assert column.scipen == 0

    result = rdata.check_row_numbers(
        str(path),
        a_scipen=0,
        b_scipen=-2,
        rows=(0, 3),
        a_prefix="100",
        b_prefix="1e",
    )
    assert isinstance(result, rdata.RowCheckResult)
    assert result.common == 1


def test_two_files_use_one_original_row() -> None:
    """The two machines may arrive in separate files."""
    series = NumberSeries(1000, 1000, 3)
    left = rdata.NumberColumn(series, 0)
    right = rdata.NumberColumn(series, -2)
    result = rdata.check_row_numbers(
        left,
        right,
        a_scipen=0,
        b_scipen=-2,
        query=RowQuery(0, 3, "100", "2e"),
    )
    assert result.a_only == 1
    assert result.b_only == 1
    assert result.common == 0
