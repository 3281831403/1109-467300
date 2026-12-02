"""
Shortest valid EDTF recommendations for archive date labels.

The archive stores two kinds of multi-day labels:

* ``OneOfASet`` (``[...]``) - the record falls on exactly one of the listed
  members.
* ``MultipleDates`` (``{...}``) - the record explicitly occurs on every listed
  member.

A recommendation is only equivalent to a label when it preserves the set
quantifier and the exact member multiset, including each member's precision and
its uncertain (``?``) / approximate (``~`` / ``%``) qualifiers.

A ``Consecutives`` range (``a..b``) stands for the whole contiguous calendar
segment between its bounds. It may only replace members when every calendar
unit in that segment is actually covered. A deliberately discontinuous mask must
never be closed by a range, because the range would assert the undocumented
units in the middle. Only bounded Gregorian day, month and year precision is
collapsed into ranges; qualified, unspecified or season members stay discrete.

Every recommended string round-trips through :func:`edtf.parse_edtf`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum

from edtf.parser.parser_classes import (
    Consecutives,
    Date,
    EDTFObject,
    EarlierConsecutives,
    LaterConsecutives,
    MultipleDates,
    OneOfASet,
    Season,
    UncertainOrApproximate,
)
from edtf.parser.parser_classes import (
    PRECISION_DAY,
    PRECISION_MONTH,
    PRECISION_YEAR,
)

ONE_OF = "one_of"
ALL_OF = "all_of"

_COLLAPSIBLE_PRECISIONS = frozenset(
    {PRECISION_DAY, PRECISION_MONTH, PRECISION_YEAR}
)


def _format_year(year: int) -> str:
    """Format a year the way the EDTF grammar stores it, e.g. ``-0042``."""
    if year < 0:
        return f"-{abs(year):04d}"
    return f"{year:04d}"


class Quantifier(str, Enum):
    ONE_OF = ONE_OF
    ALL_OF = ALL_OF


@dataclass(frozen=True)
class Member:
    """One precise member of a label.

    ``key`` identifies the member including its precision and qualifiers, so
    two members that share a calendar position but differ in uncertainty never
    compare equal.
    """

    text: str
    precision: str | None
    uncertain: bool
    approximate: bool
    key: tuple
    sort_key: tuple
    base_text: str
    collapsible: bool

    def __str__(self) -> str:
        return self.text


def _signature(quantifier: str | None, members: tuple[Member, ...]) -> object:
    keys = [member.key for member in members]
    if quantifier == ONE_OF:
        # One-of members are alternatives, so order and repetition do not matter.
        return quantifier, frozenset(keys)
    # All-of members are each an occurrence, so preserve the multiset in order.
    return quantifier, tuple(sorted(keys))


def _safe_sort_key(key: tuple) -> tuple:
    return tuple("" if part is None else part for part in key)


@dataclass(frozen=True)
class Label:
    """A parsed archive label: a quantifier plus its exact members."""

    quantifier: str
    members: tuple[Member, ...]

    @property
    def signature(self) -> object:
        return _signature(self.quantifier, self.members)


@dataclass(frozen=True)
class Recommendation:
    """Result of searching the approved expressions for a label."""

    expression: str | None
    quantifier: str | None
    members: tuple[Member, ...]
    equivalent: bool
    byte_length: int | None
    canonical_expression: str
    distinguishing_difference: str | None

    def __str__(self) -> str:
        return self.expression or ""


def _core(obj: EDTFObject) -> Date:
    """Return the plain date backing a possibly qualified member."""
    if isinstance(obj, UncertainOrApproximate):
        return obj.date
    return obj  # type: ignore[return-value]


def _is_collapsible(core: EDTFObject, precision: str | None) -> bool:
    """Whether plain ``a..b`` bounds may be built from this member.

    The ``Consecutives`` grammar only accepts concrete ``Date`` bounds, so
    qualified (``PartialUncertainOrApproximate``), unspecified (``XX``) and
    season members can never be absorbed into a range.
    """
    if type(core) is not Date or precision not in _COLLAPSIBLE_PRECISIONS:
        return False
    if precision == PRECISION_DAY:
        if not (core.month is not None and core.day is not None):
            return False
        # The parser accepts e.g. '2001-02-29'; a calendar-invalid day can be
        # stored but must not anchor or join a real consecutive segment.
        try:
            date(int(core.year), int(core.month), int(core.day))
        except ValueError:
            return False
        return True
    if precision == PRECISION_MONTH:
        return core.month is not None
    return True


def _numeric(value: str | None, default: int) -> int:
    if value is None or not str(value).isdigit():
        return default
    return int(value)


def _member(obj: EDTFObject) -> Member:
    core = _core(obj)
    precision = getattr(core, "precision", None)
    uncertain = bool(getattr(obj, "is_uncertain", False))
    approximate = bool(
        getattr(obj, "is_approximate", False)
        or getattr(obj, "is_uncertain_and_approximate", False)
    )
    year = core.year
    month = core.month
    day = core.day
    season = getattr(core, "season", None)
    base_text = str(core)
    key = (
        precision,
        year,
        month,
        day,
        season,
        uncertain,
        approximate,
    )

    # Chronological ordering from each member's earliest strict position.
    # Unspecified (X) parts fall back to the start of that component.
    sort_year = int(str(year).replace("X", "0")) if year is not None else 0
    sort_month = _numeric(month, 1)
    sort_day = _numeric(day, 1)
    if isinstance(core, Season):
        sort_month = _numeric(season, sort_month)
    sort_key = (sort_year, sort_month, sort_day, base_text)

    return Member(
        text=str(obj),
        precision=precision,
        uncertain=uncertain,
        approximate=approximate,
        key=key,
        sort_key=sort_key,
        base_text=base_text,
        collapsible=_is_collapsible(core, precision)
        and not uncertain
        and not approximate,
    )


def _members_of(obj: EDTFObject) -> tuple[Member, ...]:
    if isinstance(obj, OneOfASet | MultipleDates):
        members: list[Member] = []
        for element in obj.objects:
            if isinstance(element, EarlierConsecutives | LaterConsecutives):
                # Open-ended '..date' / 'date..' ranges have no finite end.
                raise ValueError(
                    f"Range '{element}' is open-ended and cannot be matched "
                    "against a finite bounded label"
                )
            if isinstance(element, Consecutives):
                expanded = _expand_consecutives(element)
                if expanded is None:
                    # A range mixing precision or otherwise unenumerable within
                    # the bounded Gregorian archive cannot equal a finite label.
                    raise ValueError(
                        f"Range '{element}' is not a bounded day/month/year "
                        "segment and cannot be matched against a finite label"
                    )
                members.extend(expanded)
            else:
                members.append(_member(element))
        return tuple(members)
    return (_member(obj),)


def parse_label(text: str) -> Label:
    """Parse an archive label into a :class:`Label`."""
    from edtf import parse_edtf

    obj = parse_edtf(text)
    if isinstance(obj, OneOfASet):
        quantifier = ONE_OF
    elif isinstance(obj, MultipleDates):
        quantifier = ALL_OF
    else:
        quantifier = ALL_OF
    return Label(quantifier=quantifier, members=_members_of(obj))


def _range_step_keys(precision: str, lower: Date, upper: Date):
    """Yield the member keys covered by a validated consecutive segment."""
    if precision == PRECISION_DAY:
        start = date(int(lower.year), int(lower.month), int(lower.day))
        end = date(int(upper.year), int(upper.month), int(upper.day))
        if end < start:
            return None
        current = start
        while current <= end:
            yield (
                precision,
                _format_year(current.year),
                f"{current.month:02d}",
                f"{current.day:02d}",
                None,
                False,
                False,
            )
            current += timedelta(days=1)
        return

    if precision == PRECISION_MONTH:
        start_index = int(lower.year) * 12 + int(lower.month) - 1
        end_index = int(upper.year) * 12 + int(upper.month) - 1
        if end_index < start_index:
            return None
        for index in range(start_index, end_index + 1):
            year, month = divmod(index, 12)
            yield (
                precision,
                _format_year(year),
                f"{month + 1:02d}",
                None,
                None,
                False,
                False,
            )
        return

    start_year = int(lower.year)
    end_year = int(upper.year)
    if end_year < start_year:
        return None
    for year in range(start_year, end_year + 1):
        yield (
            PRECISION_YEAR,
            _format_year(year),
            None,
            None,
            None,
            False,
            False,
        )


def _expand_consecutives(consecutives: Consecutives):
    """Expand a range into its exact concrete members, or ``None``.

    ``None`` means the range is open-ended, mixes precision, or is otherwise
    not enumerable within the bounded Gregorian archive.
    """
    lower = consecutives.lower
    upper = consecutives.upper
    if lower is None or upper is None:
        return None
    if not isinstance(lower, Date) or not isinstance(upper, Date):
        return None
    precision = lower.precision
    if precision != upper.precision or precision not in _COLLAPSIBLE_PRECISIONS:
        return None
    try:
        keys = list(_range_step_keys(precision, lower, upper))
    except (ValueError, OverflowError):
        return None
    if not keys:
        return None
    return [_member_from_key(key) for key in keys]


def _member_from_key(key: tuple) -> Member:
    precision, year, month, day, _season, uncertain, approximate = key
    if precision == PRECISION_DAY:
        base_text = f"{year}-{month}-{day}"
        sort_key = (int(year), int(month), int(day), base_text)
    elif precision == PRECISION_MONTH:
        base_text = f"{year}-{month}"
        sort_key = (int(year), int(month), 1, base_text)
    else:
        base_text = year
        sort_key = (int(year), 1, 1, base_text)
    text = base_text
    if uncertain and approximate:
        text = f"{base_text}%"
    elif uncertain:
        text = f"{base_text}?"
    elif approximate:
        text = f"{base_text}~"
    return Member(
        text=text,
        precision=precision,
        uncertain=uncertain,
        approximate=approximate,
        key=key,
        sort_key=sort_key,
        base_text=base_text,
        collapsible=True,
    )


@dataclass(frozen=True)
class _Term:
    """A candidate set expression and the exact members it covers."""

    text: str
    quantifier: str | None
    members: tuple[Member, ...]

    @property
    def byte_length(self) -> int:
        return len(self.text.encode("utf-8"))

    @property
    def signature(self) -> object:
        return _signature(self.quantifier, self.members)


def _term_from_approved(text: str, obj: EDTFObject) -> _Term:
    if isinstance(obj, OneOfASet):
        quantifier = ONE_OF
    elif isinstance(obj, MultipleDates):
        quantifier = ALL_OF
    else:
        # A bare approved date carries neither set quantifier, so it can never
        # be equivalent to a set label; expose its single member for the
        # difference report.
        quantifier = None
    return _Term(
        text=text, quantifier=quantifier, members=_members_of(obj)
    )


def _sorted_members(members: tuple[Member, ...]) -> tuple[Member, ...]:
    return tuple(sorted(members, key=lambda member: member.sort_key))


def _canonical_term(label: Label) -> _Term:
    """Build the shortest term derivable from the label itself.

    Consecutive members sharing precision and qualifiers collapse into a
    ``a..b`` segment; everything else stays a discrete, explicitly listed
    member.
    """
    ordered = _sorted_members(label.members)
    pieces: list[str] = []
    run: list[Member] = []

    def flush() -> None:
        if not run:
            return
        if len(run) >= 2 and run[0].collapsible:
            pieces.append(f"{run[0].base_text}..{run[-1].base_text}")
        else:
            pieces.extend(member.text for member in run)
        run.clear()

    previous: Member | None = None
    for member in ordered:
        if previous is not None and _is_contiguous(previous, member):
            run.append(member)
        else:
            flush()
            run = [member]
        previous = member
    flush()

    bracket_open, bracket_close = (
        ("[", "]") if label.quantifier == ONE_OF else ("{", "}")
    )
    # The grammar requires at least two elements inside a set, so a lone
    # member is rendered as the bare member expression. A lone range still
    # needs its set brackets because bare 'a..b' is not a valid expression.
    if len(pieces) == 1 and ".." not in pieces[0]:
        text = pieces[0]
    else:
        text = bracket_open + ", ".join(pieces) + bracket_close
    return _Term(text=text, quantifier=label.quantifier, members=ordered)


def _is_contiguous(first: Member, second: Member) -> bool:
    if not (
        first.collapsible
        and second.collapsible
        and first.precision == second.precision
        and first.uncertain == second.uncertain
        and first.approximate == second.approximate
    ):
        return False
    if first.precision == PRECISION_DAY:
        first_date = date(
            int(first.key[1]), int(first.key[2]), int(first.key[3])
        )
        second_date = date(
            int(second.key[1]), int(second.key[2]), int(second.key[3])
        )
        return second_date.toordinal() - first_date.toordinal() == 1
    if first.precision == PRECISION_MONTH:
        first_index = int(first.key[1]) * 12 + int(first.key[2])
        second_index = int(second.key[1]) * 12 + int(second.key[2])
        return second_index - first_index == 1
    return int(second.key[1]) - int(first.key[1]) == 1


def _quantifier_difference(label: Label, term: _Term) -> str | None:
    if term.quantifier != label.quantifier:
        if term.quantifier is None:
            return (
                "approved expression is a bare date with no set quantifier; "
                f"label is a {label.quantifier} set"
            )
        return (
            "set quantifier differs: "
            f"label is '{label.quantifier}' but approved expression is "
            f"'{term.quantifier}'"
        )
    return None


def _member_differences(label: Label, term: _Term) -> list[str]:
    key_to_member = {member.key: member for member in term.members}
    key_to_member.update(
        {member.key: member for member in label.members}
    )

    label_counts = Counter(member.key for member in label.members)
    term_counts = Counter(member.key for member in term.members)
    missing = label_counts - term_counts
    extra = term_counts - label_counts

    differences: list[str] = []
    for key in sorted(missing, key=_safe_sort_key):
        count = missing[key]
        detail = f" x{count}" if count > 1 else ""
        differences.append(
            f"approved expression omits member "
            f"'{key_to_member[key].text}'{detail}"
        )
    for key in sorted(extra, key=_safe_sort_key):
        count = extra[key]
        detail = f" x{count}" if count > 1 else ""
        differences.append(
            f"approved expression adds unsupported member "
            f"'{key_to_member[key].text}'{detail}"
        )
    return differences


def differences_between(label_text: str, candidate_text: str) -> list[str]:
    """Return readable reasons a candidate is not equivalent to a label.

    An empty list means the two expressions carry the same quantifier and the
    same exact member multiset.
    """
    from edtf import parse_edtf

    label = parse_label(label_text)
    try:
        candidate = parse_edtf(candidate_text)
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        return [f"candidate is not a valid EDTF expression: {exc}"]

    try:
        term = _term_from_approved(candidate_text, candidate)
    except ValueError as exc:
        return [str(exc)]

    differences: list[str] = []
    quantifier_difference = _quantifier_difference(label, term)
    if quantifier_difference:
        differences.append(quantifier_difference)
    if term.quantifier == label.quantifier:
        differences.extend(_member_differences(label, term))
    return differences


def recommend_shortest(
    label_text: str,
    approved_texts: list[str] | tuple[str, ...],
    *,
    byte_limit: int | None = None,
) -> Recommendation:
    """Find the shortest approved EDTF expression equivalent to a label.

    Equivalence requires:

    * the same quantifier (``[...]`` one-of vs. ``{...}`` all-of);
    * the same exact members, preserving precision and per-member
      uncertainty/approximation;
    * ranges that only cover members present in the label - a range spanning an
      undocumented calendar unit is rejected.

    When no approved expression is equivalent, ``expression`` is ``None`` and
    ``distinguishing_difference`` names a legal date or set-quantifier contrast
    that separates the label from the closest approved candidate.
    """
    from edtf import is_valid_edtf, parse_edtf

    label = parse_label(label_text)
    canonical = _canonical_term(label)
    assert is_valid_edtf(canonical.text)
    members = _sorted_members(label.members)

    matching: list[_Term] = []
    over_budget: list[_Term] = []
    rejected: list[tuple[str, list[str]]] = []

    for text in approved_texts:
        if not is_valid_edtf(text):
            rejected.append((text, [f"'{text}' is not valid EDTF"]))
            continue
        obj = parse_edtf(text)
        try:
            term = _term_from_approved(text, obj)
        except ValueError as exc:
            rejected.append((text, [str(exc)]))
            continue
        if term.quantifier != label.quantifier:
            rejected.append(
                (text, [_quantifier_difference(label, term) or "quantifier mismatch"])
            )
            continue
        member_differences = _member_differences(label, term)
        if member_differences:
            rejected.append((text, member_differences))
            continue
        if byte_limit is not None and term.byte_length > byte_limit:
            over_budget.append(term)
            continue
        matching.append(term)

    if matching:
        best = min(matching, key=lambda term: (term.byte_length, term.text))
        parsed_back = parse_edtf(best.text)
        assert parsed_back is not None
        return Recommendation(
            expression=best.text,
            quantifier=label.quantifier,
            members=members,
            equivalent=True,
            byte_length=best.byte_length,
            canonical_expression=canonical.text,
            distinguishing_difference=None,
        )

    if over_budget:
        smallest = min(over_budget, key=lambda term: term.byte_length)
        difference = (
            f"shortest approved equivalent is {smallest.byte_length} bytes, "
            f"exceeding the byte budget of {byte_limit}"
        )
    elif rejected:
        # Prefer a member-level (legal date) difference over a quantifier one.
        preferred = min(
            rejected,
            key=lambda item: 0
            if any("member" in reason for reason in item[1])
            else 1,
        )
        difference = f"'{preferred[0]}': {preferred[1][0]}"
    else:
        difference = (
            "no approved expression matches the label; the normalized label "
            f"form is '{canonical.text}'"
        )

    return Recommendation(
        expression=None,
        quantifier=label.quantifier,
        members=members,
        equivalent=False,
        byte_length=None,
        canonical_expression=canonical.text,
        distinguishing_difference=difference,
    )
