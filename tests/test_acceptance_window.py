from __future__ import annotations

from decimal import Decimal

import pytest
import tomlkit

from tomlkit import write_acceptance_window
from tomlkit.exceptions import IndistinguishableReadingsError
from tomlkit.exceptions import NoFeasibleShiftError
from tomlkit.exceptions import NonFiniteBoundError


DOC = """\
[quality.orders]
lower = 1.00000_00000_0000000E+00 # 含下限
upper = 1.00000_00000_0000010E+00 # 不含上限
label = "keep me"
"""

READING_START = "1.0000000000000001"
READING_STEP = "0.0000000000000001"
BUSINESS_LOWER = "1.00000000000000011"
BUSINESS_UPPER = "1.00000000000000032"


def _publish(doc, max_shift, **overrides):
    kwargs = {
        "reading_start": READING_START,
        "reading_step": READING_STEP,
        "reading_count": 4,
        "lower": BUSINESS_LOWER,
        "upper": BUSINESS_UPPER,
        "max_shift": max_shift,
    }
    kwargs.update(overrides)
    return write_acceptance_window(doc, "quality.orders", **kwargs)


def _readings():
    start = Decimal(READING_START)
    step = Decimal(READING_STEP)
    return [start + i * step for i in range(4)]


def test_publish_window_matches_both_readers():
    doc = tomlkit.parse(DOC)
    result = _publish(doc, "0.00000000000000002")

    text = tomlkit.dumps(doc)
    assert "lower = 1.00000_00000_0000013E+00 # 含下限" in text
    assert "upper = 1.00000_00000_0000034E+00 # 不含上限" in text
    assert 'label = "keep me"' in text

    assert result.shift == Decimal("0.00000000000000002")
    # The exact decimal width of the business window is preserved.
    assert result.upper - result.lower == Decimal(BUSINESS_UPPER) - Decimal(
        BUSINESS_LOWER
    )

    # Re-read the file and simulate both consumers.
    reread = tomlkit.parse(text)
    bounds = reread["quality"]["orders"]
    float_lower = float(bounds["lower"])
    float_upper = float(bounds["upper"])
    exact_lower = Decimal(bounds["lower"].as_string().replace("_", ""))
    exact_upper = Decimal(bounds["upper"].as_string().replace("_", ""))

    expected = [False, True, True, False]
    for reading, accepted in zip(_readings(), expected):
        assert (exact_lower <= reading < exact_upper) == accepted
        assert (float_lower <= float(str(reading)) < float_upper) == accepted


def test_written_values_behave_like_normal_floats():
    doc = tomlkit.parse(DOC)
    _publish(doc, "0.00000000000000002")

    reread = tomlkit.parse(tomlkit.dumps(doc))
    bounds = reread["quality"]["orders"]
    assert bounds["lower"] == float("1.00000000000000013")
    assert bounds["upper"] == float("1.00000000000000034")
    assert isinstance(bounds["lower"], float)

    bounds["lower"] = 2.5
    assert bounds["lower"] == 2.5


def test_shift_range_too_small_leaves_document_untouched():
    doc = tomlkit.parse(DOC)
    with pytest.raises(NoFeasibleShiftError) as exc:
        _publish(doc, "0.00000000000000001")

    assert "0.00000000000000001" in str(exc.value)
    assert tomlkit.dumps(doc) == DOC


def test_indistinguishable_readings_block_publishing():
    doc = tomlkit.parse(DOC)
    # This window accepts only the third reading, but the second and third
    # readings round to the same binary64 value.
    with pytest.raises(IndistinguishableReadingsError) as exc:
        _publish(
            doc,
            "0.001",
            lower="1.00000000000000025",
            upper="1.00000000000000035",
        )

    assert exc.value.readings == ("1.0000000000000002", "1.0000000000000003")
    assert "1.0000000000000002" in str(exc.value)
    assert "1.0000000000000003" in str(exc.value)
    assert tomlkit.dumps(doc) == DOC


@pytest.mark.parametrize(
    ("lower_line", "upper_line", "field"),
    [
        ("lower = inf", "upper = 1.5", "lower"),
        ("lower = 1.5", "upper = nan", "upper"),
        ("lower = -inf", "upper = nan", "lower"),
    ],
)
def test_non_finite_bounds_are_reported_and_kept(lower_line, upper_line, field):
    original = f"[quality.orders]\n{lower_line}\n{upper_line}\n"
    doc = tomlkit.parse(original)

    with pytest.raises(NonFiniteBoundError) as exc:
        _publish(doc, "0.00000000000000002")

    assert exc.value.field == field
    assert tomlkit.dumps(doc) == original


def test_tie_between_opposite_shifts_prefers_the_smaller_signed_one():
    doc = tomlkit.parse("[w]\nlower = 0.4\nupper = 0.6\n")
    result = write_acceptance_window(
        doc,
        "w",
        reading_start="0.5",
        reading_step="0.1",
        reading_count=1,
        lower="0.45",
        upper="0.65",
        max_shift="0.05",
    )

    assert result.shift == Decimal("-0.05")
    text = tomlkit.dumps(doc)
    assert "lower = 0.4" in text
    assert "upper = 0.6" in text


def test_zero_shift_preferred_when_already_consistent():
    doc = tomlkit.parse("[w]\nlower = 0.4\nupper = 0.6\n")
    result = write_acceptance_window(
        doc,
        "w",
        reading_start="0.5",
        reading_step="0.1",
        reading_count=1,
        lower="0.4",
        upper="0.6",
        max_shift="0.2",
    )

    assert result.shift == 0
    assert tomlkit.dumps(doc) == "[w]\nlower = 0.4\nupper = 0.6\n"


def test_unrepresentable_window_width_is_rejected():
    doc = tomlkit.parse(DOC)
    # The width 1.95e-16 cannot be written with 17 decimal places, whatever
    # the shift.
    with pytest.raises(NoFeasibleShiftError):
        _publish(
            doc,
            "0.001",
            lower="1.00000000000000010",
            upper="1.000000000000000305",
        )

    assert tomlkit.dumps(doc) == DOC


def test_table_path_accepts_a_sequence_of_keys():
    doc = tomlkit.parse(DOC)
    result = _publish(doc, "0.00000000000000002", reading_count=4)
    assert result.shift == Decimal("0.00000000000000002")

    doc = tomlkit.parse(DOC)
    write_acceptance_window(
        doc,
        ("quality", "orders"),
        reading_start=READING_START,
        reading_step=READING_STEP,
        reading_count=4,
        lower=BUSINESS_LOWER,
        upper=BUSINESS_UPPER,
        max_shift="0.00000000000000002",
    )
    assert "lower = 1.00000_00000_0000013E+00" in tomlkit.dumps(doc)
