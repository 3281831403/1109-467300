# ruff: noqa: S101 # Asserts are ok in tests

import pytest

from edtf import (
    Member,
    ONE_OF,
    ALL_OF,
    differences_between,
    is_valid_edtf,
    parse_edtf,
    parse_label,
    recommend_shortest,
)


def _member_texts(recommendation):
    return [member.text for member in recommendation.members]


def test_contiguous_choice_collapses_to_range_when_all_days_approved():
    label = "[2000-02-28, 2000-02-29, 2000-03-01]"
    approved = [
        "[2000-02-28..2000-03-01]",
        "[2000-02-28, 2000-02-29, 2000-03-01]",
    ]

    result = recommend_shortest(label, approved)

    assert result.equivalent is True
    assert result.expression == "[2000-02-28..2000-03-01]"
    assert result.quantifier == ONE_OF
    assert _member_texts(result) == [
        "2000-02-28",
        "2000-02-29",
        "2000-03-01",
    ]
    assert is_valid_edtf(result.expression)
    assert type(parse_edtf(result.expression)).__name__ == "OneOfASet"
    assert result.byte_length < len(label.encode("utf-8"))


def test_discontinuous_mask_is_not_closed_by_a_range():
    # 2000 is a leap year, so the range 02-28..03-01 would also assert 02-29,
    # which the second card does not approve.
    label = "[2000-02-28, 2000-03-01]"
    approved = [
        "[2000-02-28..2000-03-01]",
        "[2000-02-28, 2000-03-01]",
    ]

    result = recommend_shortest(label, approved)

    assert result.equivalent is True
    assert result.expression == "[2000-02-28, 2000-03-01]"
    assert _member_texts(result) == ["2000-02-28", "2000-03-01"]

    differences = differences_between(
        label, "[2000-02-28..2000-03-01]"
    )
    assert any("2000-02-29" in reason for reason in differences)
    assert any("adds unsupported member" in reason for reason in differences)


def test_non_leap_year_range_is_correctly_contiguous():
    # 2001 is not a leap year, so 02-28..03-01 genuinely covers exactly the
    # two listed days: there is no Feb 29 to bridge or invent.
    label = "[2001-02-28, 2001-03-01]"
    result = recommend_shortest(label, ["[2001-02-28..2001-03-01]"])

    assert result.equivalent is True
    assert result.expression == "[2001-02-28..2001-03-01]"
    assert _member_texts(result) == ["2001-02-28", "2001-03-01"]


def test_calendar_invalid_member_stays_discrete():
    # The parser accepts '2001-02-29', but that is not a real Gregorian day, so
    # it must never anchor or join a consecutive range.
    label = "[2001-02-28, 2001-02-29]"
    invalid = next(
        member for member in parse_label(label).members
        if member.text == "2001-02-29"
    )
    assert invalid.collapsible is False

    result = recommend_shortest(label, [])
    assert result.equivalent is False
    assert result.canonical_expression == "[2001-02-28, 2001-02-29]"


def test_uncertainty_stays_attached_to_its_own_member():
    label = "[2000-02-28?, 2000-03-01]"
    approved = [
        "[2000-02-28, 2000-03-01]",
        "[2000-02-28?, 2000-03-01]",
    ]

    result = recommend_shortest(label, approved)

    assert result.equivalent is True
    uncertain = next(
        member for member in result.members if member.text == "2000-02-28?"
    )
    certain = next(
        member for member in result.members if member.text == "2000-03-01"
    )
    assert uncertain.uncertain is True
    assert certain.uncertain is False
    # A qualified member cannot be absorbed into a plain consecutive range.
    assert uncertain.collapsible is False

    differences = differences_between(
        label, "[2000-02-28, 2000-03-01]"
    )
    assert differences


def test_choice_and_all_of_with_same_dates_get_different_recommendations():
    choice_label = "[2000-02-28, 2000-03-01]"
    all_label = "{2000-02-28, 2000-03-01}"
    approved = [
        "[2000-02-28, 2000-03-01]",
        "{2000-02-28, 2000-03-01}",
    ]

    choice = recommend_shortest(choice_label, approved)
    all_of = recommend_shortest(all_label, approved)

    assert choice.expression == "[2000-02-28, 2000-03-01]"
    assert all_of.expression == "{2000-02-28, 2000-03-01}"
    assert choice.quantifier == ONE_OF
    assert all_of.quantifier == ALL_OF

    # The matching bracket type must never be reused across quantifiers.
    assert differences_between(choice_label, "{2000-02-28, 2000-03-01}")
    assert differences_between(all_label, "[2000-02-28, 2000-03-01]")


def test_shortest_approved_expression_wins_under_byte_budget():
    label = "[2000-02-28, 2000-02-29, 2000-03-01]"
    approved = [
        "[2000-02-28, 2000-02-29, 2000-03-01]",
        "[2000-02-28..2000-03-01]",
    ]

    within_budget = recommend_shortest(label, approved, byte_limit=40)
    over_budget = recommend_shortest(label, approved, byte_limit=10)

    assert within_budget.expression == "[2000-02-28..2000-03-01]"
    assert within_budget.byte_length == len(
        "[2000-02-28..2000-03-01]".encode("utf-8")
    )
    assert over_budget.equivalent is False
    assert over_budget.expression is None
    assert "byte budget" in over_budget.distinguishing_difference


def test_equivalent_range_inside_an_all_of_set():
    label = "{2000-02-28, 2000-02-29, 2000-03-01}"
    approved = ["{2000-02-28..2000-03-01}"]

    result = recommend_shortest(label, approved)

    assert result.equivalent is True
    assert result.expression == "{2000-02-28..2000-03-01}"
    assert type(parse_edtf(result.expression)).__name__ == "MultipleDates"


def test_month_precision_segments_collapse_correctly():
    label = "[2000-02, 2000-03, 2000-04]"
    result = recommend_shortest(label, ["[2000-02..2000-04]"])

    assert result.equivalent is True
    assert result.expression == "[2000-02..2000-04]"
    assert [member.precision for member in result.members] == [
        "month",
        "month",
        "month",
    ]

    gap = recommend_shortest(
        "[2000-02, 2000-04]", ["[2000-02..2000-04]"]
    )
    assert gap.equivalent is False
    assert "2000-03" in gap.distinguishing_difference


def test_unspecified_member_is_never_range_collapsed():
    label = "[2000-02-XX, 2000-03-01]"
    approved = ["[2000-02-XX, 2000-03-01]"]
    result = recommend_shortest(label, approved)

    assert result.equivalent is True
    assert result.expression == "[2000-02-XX, 2000-03-01]"
    unspecified = next(
        member for member in result.members if member.text == "2000-02-XX"
    )
    assert unspecified.collapsible is False


def test_parse_label_distinguishes_quantifiers_and_members():
    choice = parse_label("[2000-02-28?, 2000-03-01]")
    all_of = parse_label("{2000-02-28?, 2000-03-01}")

    assert choice.quantifier == ONE_OF
    assert all_of.quantifier == ALL_OF
    assert choice.signature != all_of.signature
    assert all(isinstance(member, Member) for member in choice.members)


def test_recommendation_without_approved_list_has_no_equivalent():
    label = "[2000-03-01, 2000-02-28, 2000-02-29]"
    result = recommend_shortest(label, [])

    assert result.equivalent is False
    assert result.expression is None
    # The normalized form is still produced, valid, and range-compacted.
    assert result.canonical_expression == "[2000-02-28..2000-03-01]"
    assert is_valid_edtf(result.canonical_expression)


def test_invalid_approved_expression_is_reported():
    result = recommend_shortest(
        "[2000-02-28, 2000-03-01]", ["not-an-edtf-date"]
    )

    assert result.equivalent is False
    assert result.expression is None
    assert "not valid EDTF" in result.distinguishing_difference


def test_duplicate_members_are_counted_in_all_of_sets():
    label = "{2000-02-28, 2000-02-28}"
    approved_single = "{2000-02-28}"

    result = recommend_shortest(label, [approved_single])

    assert result.equivalent is False
    assert any(
        "2000-02-28" in reason for reason in
        differences_between(label, approved_single)
    )


def test_open_ended_ranges_cannot_match_a_finite_label():
    label = "[2000-02-28, 2000-03-01]"

    later = recommend_shortest(label, ["[2000-02-28..]"])
    earlier = recommend_shortest(label, ["[..2000-03-01]"])

    assert later.equivalent is False
    assert earlier.equivalent is False
    assert "open-ended" in later.distinguishing_difference
    assert "open-ended" in earlier.distinguishing_difference
    assert differences_between(label, "[2000-02-28..]")


def test_mixed_precision_members_never_share_a_range():
    label = "[2000-02, 2000-03-01]"
    result = recommend_shortest(label, ["[2000-02, 2000-03-01]"])

    assert result.equivalent is True
    assert result.expression == "[2000-02, 2000-03-01]"
    assert {member.precision for member in result.members} == {"month", "day"}


def test_year_level_consecutives_collapse():
    result = recommend_shortest("[1999, 2000, 2001]", ["[1999..2001]"])

    assert result.equivalent is True
    assert result.expression == "[1999..2001]"
    assert [member.text for member in result.members] == ["1999", "2000", "2001"]


def test_approximate_qualifier_is_preserved_per_member():
    result = recommend_shortest(
        "[2000-02-28~, 2000-03-01]",
        ["[2000-02-28~, 2000-03-01]"],
    )

    qualified = next(m for m in result.members if m.text == "2000-02-28~")
    plain = next(m for m in result.members if m.text == "2000-03-01")
    assert qualified.approximate is True
    assert qualified.collapsible is False
    assert plain.approximate is False
