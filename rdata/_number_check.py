"""Prefix checks for deferred-string labels over compact R sequences.

The entry point is :func:`check_row_numbers`.  It reads RDS/RDA files next
to :func:`rdata.read_rds` / :func:`rdata.read_rda`, but deliberately does
not expand the deferred-string ALTREP or materialize the original column.

Labels are compared literally: a prefix is never parsed as a number.  The
fixed/scientific spelling is chosen exactly as R's deferred strings do --
the scientific spelling is used only when it is shorter than the fixed
spelling by more than ``scipen`` characters.

Every prefix is reduced to disjoint arithmetic value blocks.  Each block
maps to at most one arithmetic progression of original row numbers, so
counts, intersections and endpoint samples are computed without visiting
rows, even when the original column has more than a billion rows.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, TypeAlias

import numpy as np

from .missing import R_INT_NA
from .parser import RData, RObject, RObjectType, parse_file
from .parser._parser import get_altrep_name

_INT_NA: Final = int(np.int32(R_INT_NA))
_INT_MAX: Final = int(np.iinfo(np.int32).max)
_INT_MIN: Final = _INT_NA + 1
_MAX_DIGITS: Final = len(str(_INT_MAX))
Prefix: TypeAlias = str | bytes


def _pow10(exponent: int) -> int:
    return 10**exponent


def _positive_label(value: int, scipen: int) -> str:
    fixed = np.format_float_positional(float(value), trim="-")
    scientific = np.format_float_scientific(float(value), trim="-")
    assert isinstance(fixed, str)
    assert isinstance(scientific, str)
    return scientific if len(fixed) - len(scientific) > scipen else fixed


def label_text(value: int, scipen: int = 0) -> str:
    """Return the deferred-string label for one ordinary R integer.

    Args:
        value: Integer in the ordinary R integer range.
        scipen: Penalty used when choosing between the fixed and scientific
            spellings.  Trailing zeros affect both literal lengths exactly as
            they do in R.

    """
    value = int(value)
    if value < 0:
        return "-" + _positive_label(-value, scipen)
    return _positive_label(value, scipen)


def _as_text(value: Prefix) -> str:
    return value.decode("ascii") if isinstance(value, bytes) else str(value)


def _ceil_div(numerator: int, denominator: int) -> int:
    return -((-numerator) // denominator)


def _solve_congruence(
    coefficient: int,
    constant: int,
    modulus: int,
) -> tuple[int, int] | None:
    """Solve ``coefficient * row = constant (mod modulus)``.

    Returns ``(residue, step)``, so every solution is ``residue`` modulo
    ``step``.
    """
    if modulus <= 1:
        return 0, 1
    coefficient %= modulus
    constant %= modulus
    gcd = math.gcd(coefficient, modulus)
    if constant % gcd:
        return None
    coefficient //= gcd
    constant //= gcd
    modulus //= gcd
    if modulus == 1:
        return 0, 1
    inverse = pow(coefficient, -1, modulus)
    return constant * inverse % modulus, modulus


def _merge_progressions(
    left: tuple[int, int],
    right: tuple[int, int],
) -> tuple[int, int] | None:
    """Intersect two arithmetic progressions of row numbers."""
    left_residue, left_step = left
    right_residue, right_step = right
    gcd = math.gcd(left_step, right_step)
    delta = right_residue - left_residue
    if delta % gcd:
        return None
    right_reduced = right_step // gcd
    modulus = math.lcm(left_step, right_step)
    if modulus == 1:
        return 0, 1
    multiplier = (
        (delta // gcd) * pow(left_step // gcd, -1, right_reduced)
    ) % right_reduced
    return (left_residue + left_step * multiplier) % modulus, modulus


class NumberSeries:
    """An increasing arithmetic progression of ordinary R integers.

    ``start`` is the first original value, ``step`` is the positive constant
    increment, and ``length`` is the number of rows.
    """

    __slots__ = ("length", "start", "step")

    def __init__(self, start: int, step: int, length: int) -> None:
        start = int(start)
        step = int(step)
        length = int(length)
        if length < 0:
            msg = "The sequence length cannot be negative"
            raise ValueError(msg)
        if step <= 0:
            msg = "The sequence step must be a positive integer"
            raise ValueError(msg)
        if length and start + (length - 1) * step > _INT_MAX:
            msg = "The sequence exceeds the ordinary R integer range"
            raise ValueError(msg)
        if start < _INT_MIN or start > _INT_MAX:
            msg = "The sequence start is not an ordinary R integer"
            raise ValueError(msg)
        self.start = start
        self.step = step
        self.length = length

    def __len__(self) -> int:
        return self.length

    def __repr__(self) -> str:
        return (
            "NumberSeries("
            f"start={self.start}, step={self.step}, length={self.length}"
            ")"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, NumberSeries):
            return NotImplemented
        return (
            self.start == other.start
            and self.step == other.step
            and self.length == other.length
        )

    def __hash__(self) -> int:
        return hash((self.start, self.step, self.length))

    def value_at(self, row: int) -> int:
        """Return the original integer at a zero-based row number."""
        if row < 0 or row >= self.length:
            raise IndexError(row)
        return self.start + row * self.step


@dataclass(frozen=True)
class NumberColumn:
    """A compact integer column and the scipen stored with its labels."""

    series: NumberSeries
    scipen: int | None = None


@dataclass(frozen=True)
class RowQuery:
    """A half-open original-row interval and the two machine prefixes."""

    start: int
    stop: int
    a_prefix: Prefix
    b_prefix: Prefix

    def __post_init__(self) -> None:
        start = int(self.start)
        stop = int(self.stop)
        if start < 0 or stop < start:
            msg = "The row interval must be a non-negative half-open range"
            raise ValueError(msg)
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "stop", stop)
        object.__setattr__(self, "a_prefix", _as_text(self.a_prefix))
        object.__setattr__(self, "b_prefix", _as_text(self.b_prefix))

    @property
    def interval(self) -> tuple[int, int]:
        """The half-open row interval."""
        return self.start, self.stop


@dataclass(frozen=True)
class RowSample:
    """One original row together with both machine labels."""

    row: int
    value: int
    a_label: str
    b_label: str

    @property
    def row_number(self) -> int:
        """One-based row number."""
        return self.row + 1

    def as_dict(self) -> dict[str, Any]:
        """Return the sample as a plain dictionary."""
        return {
            "row": self.row,
            "row_number": self.row_number,
            "value": self.value,
            "a": self.a_label,
            "b": self.b_label,
        }

    def __getitem__(self, key: str | int) -> Any:  # noqa: ANN401
        aliases = {
            "index": "row",
            "original_row": "row",
            "number": "value",
            "original": "value",
            "label_a": "a_label",
            "a": "a_label",
            "prefix_a": "a_label",
            "label_b": "b_label",
            "b": "b_label",
            "prefix_b": "b_label",
        }
        if isinstance(key, int) and not isinstance(key, bool):
            return (self.row, self.value, self.a_label, self.b_label)[key]
        return getattr(self, aliases.get(key, key))


@dataclass(frozen=True)
class RowCheckResult:
    """Exact counts and endpoint samples for one query.

    ``a_only`` and ``b_only`` are exclusive counts and ``common`` is the
    exact intersection.  Two non-zero exclusive counts never imply a common
    row; only ``common`` says whether one exists.
    """

    start: int
    stop: int
    a_prefix: str
    b_prefix: str
    a_only: int
    b_only: int
    common: int
    first_a_only: RowSample | None = None
    last_a_only: RowSample | None = None
    first_b_only: RowSample | None = None
    last_b_only: RowSample | None = None
    first_common: RowSample | None = None
    last_common: RowSample | None = None

    @property
    def a_matches(self) -> int:
        """All rows whose A label matches the A prefix."""
        return self.a_only + self.common

    @property
    def b_matches(self) -> int:
        """All rows whose B label matches the B prefix."""
        return self.b_only + self.common

    @property
    def both(self) -> int:
        """Alias of :attr:`common`."""
        return self.common

    @property
    def interval(self) -> tuple[int, int]:
        """The half-open row interval."""
        return self.start, self.stop

    @property
    def samples(self) -> Mapping[str, tuple[RowSample | None, ...]]:
        """First and last samples for each category."""
        return {
            "a_only": (self.first_a_only, self.last_a_only),
            "b_only": (self.first_b_only, self.last_b_only),
            "common": (self.first_common, self.last_common),
        }

    def as_dict(self) -> dict[str, Any]:
        """Return the result, including samples, as a plain dictionary."""
        return {
            "start": self.start,
            "stop": self.stop,
            "a_prefix": self.a_prefix,
            "b_prefix": self.b_prefix,
            "a_only": self.a_only,
            "b_only": self.b_only,
            "common": self.common,
            "a_matches": self.a_matches,
            "b_matches": self.b_matches,
            "first_a_only": self.first_a_only,
            "last_a_only": self.last_a_only,
            "first_b_only": self.first_b_only,
            "last_b_only": self.last_b_only,
            "first_common": self.first_common,
            "last_common": self.last_common,
        }

    def __getitem__(self, key: str) -> Any:  # noqa: ANN401
        aliases = {
            "both": "common",
            "common_count": "common",
            "a_count": "a_matches",
            "b_count": "b_matches",
            "matches_a": "a_matches",
            "matches_b": "b_matches",
            "first_a": "first_a_only",
            "last_a": "last_a_only",
            "first_b": "first_b_only",
            "last_b": "last_b_only",
            "first_both": "first_common",
            "last_both": "last_common",
        }
        return getattr(self, aliases.get(key, key))


@dataclass(frozen=True)
class _Template:
    """Literal shape of one label family.

    A label has ``d`` significant digits followed by ``trailing`` zeros.
    ``chars`` describes the literal characters: ``("digit", i)`` is the i-th
    significant digit, and ``("fixed", text)`` is a required character.
    """

    d: int
    trailing: int
    kind: str
    chars: tuple[tuple[str, int | str], ...]


def _exponent_text(exponent: int) -> str:
    return f"e+{exponent:02d}" if exponent < 100 else f"e+{exponent}"


def _scientific_length(d: int, trailing: int) -> int:
    # numpy's scientific spelling has an explicit exponent sign and a
    # two-digit exponent throughout the ordinary int range.
    mantissa = 1 if d == 1 else d + 1
    return mantissa + 4


def _choose_kind(d: int, trailing: int, scipen: int) -> str:
    # Significance always ends in a nonzero digit here; trailing zeros are
    # separate.  Both spellings are trimmed, so the fixed literal has
    # ``d + trailing`` characters and the scientific one has the mantissa
    # of ``d`` significant digits plus its exponent text.
    fixed_length = d + trailing
    scientific_length = _scientific_length(d, trailing)
    return (
        "scientific"
        if fixed_length - scientific_length > scipen
        else "fixed"
    )


def _template(d: int, trailing: int, kind: str) -> _Template:
    chars: list[tuple[str, int | str]] = [("digit", 0)]
    if kind == "scientific":
        if d > 1:
            chars.append(("fixed", "."))
        chars.extend(("digit", index) for index in range(1, d))
        chars.extend(
            ("fixed", char)
            for char in _exponent_text(d + trailing - 1)
        )
    else:
        chars.extend(("digit", index) for index in range(1, d))
        chars.extend(("fixed", "0") for _ in range(trailing))
    return _Template(d=d, trailing=trailing, kind=kind, chars=tuple(chars))


def _digit_interval(text: str, d: int) -> tuple[int, int]:
    """Range of d-digit significands starting with ``text``."""
    width = d - len(text)
    lo = int(text) * _pow10(width)
    return lo, lo + _pow10(width) - 1


def _match_template(
    prefix: str,
    template: _Template,
) -> tuple[int, int] | None:
    """Significand range matching the literal prefix, if any."""
    digits = ""
    consumed = 0
    for char, (kind, spec) in zip(
        prefix,
        template.chars,
        strict=False,
    ):
        if kind == "digit":
            assert isinstance(spec, int)
            if not char.isdigit():
                return None
            if spec == 0 and char == "0":
                return None
            digits += char
        elif char != spec:
            return None
        consumed += 1

    if consumed < len(prefix):
        return None
    if not digits:
        return _pow10(template.d - 1), _pow10(template.d) - 1
    return _digit_interval(digits, template.d)


@dataclass(frozen=True)
class _Block:
    """Significand arithmetic for one label family.

    Value is ``sign * (10*q + last_digit) * 10^trailing`` for
    ``q`` in ``[q_lo, q_hi]``.  The last decimal digit is kept separate so the
    corresponding value congruence has modulus ``10^(trailing+1)``.
    """

    sign: int
    d: int
    trailing: int
    last: int
    q_lo: int
    q_hi: int

    @property
    def offset(self) -> int:
        return self.last * _pow10(self.trailing)

    @property
    def modulus(self) -> int:
        return _pow10(self.trailing + 1)

    def value_range(self) -> tuple[int, int]:
        """Absolute-value interval covered by the block."""
        factor = _pow10(self.trailing)
        lo = (10 * self.q_lo + self.last) * factor
        hi = (10 * self.q_hi + self.last) * factor
        return lo, hi


def _blocks_for_sign(sign: int, positive: str, scipen: int) -> list[_Block]:
    blocks: list[_Block] = []
    for d in range(1, _MAX_DIGITS + 1):
        for trailing in range(0, _MAX_DIGITS - d + 1):
            template = _template(
                d,
                trailing,
                _choose_kind(d, trailing, scipen),
            )
            match = _match_template(positive, template)
            if match is None:
                continue
            lo, hi = match
            for last in range(1, 10):
                q_lo = max(_ceil_div(lo - last, 10), 0)
                q_hi = (hi - last) // 10
                if q_lo > q_hi:
                    continue
                blocks.append(
                    _Block(sign, d, trailing, last, q_lo, q_hi),
                )
    return blocks


def _blocks_for_prefix(prefix: str, scipen: int) -> list[_Block]:
    """Disjoint blocks covering every label that starts with ``prefix``."""
    prefix = _as_text(prefix)
    if prefix == "":
        return (
            _blocks_for_sign(1, "", scipen)
            + _blocks_for_sign(-1, "", scipen)
            + [_Block(0, 0, 0, 0, 0, 0)]
        )
    if prefix == "-0":
        return []
    if prefix == "0":
        return [_Block(0, 0, 0, 0, 0, 0)]
    if prefix.startswith("-"):
        return _blocks_for_sign(-1, prefix[1:], scipen)
    return _blocks_for_sign(1, prefix, scipen)


def _block_matches(block: _Block, value: int) -> bool:
    if block.sign == 0:
        return value == 0
    if block.sign < 0:
        if value >= 0:
            return False
        magnitude = -value
    else:
        if value <= 0:
            return False
        magnitude = value
    factor = _pow10(block.trailing)
    if magnitude % factor:
        return False
    tail = magnitude // factor
    if tail % 10 != block.last:
        return False
    if not _pow10(block.d - 1) <= tail < _pow10(block.d):
        return False
    return block.q_lo * 10 + block.last <= tail <= (
        block.q_hi * 10 + block.last
    )


def _parse_real_array(value: Any) -> np.ndarray[Any, Any]:  # noqa: ANN401
    if not isinstance(value, np.ndarray):
        msg = "Expected a compact sequence array"
        raise TypeError(msg)
    return value


def _series_from_state(state: RObject) -> NumberSeries:
    """Read the arithmetic original column from an unexpanded ALTREP state."""
    if state.info.type is RObjectType.ALTREP:
        altrep_info, altrep_state, _ = state.value
        if get_altrep_name(altrep_info) not in {
            b"compact_intseq",
            b"compact_realseq",
        }:
            msg = "The deferred string does not wrap a compact sequence"
            raise ValueError(msg)
        return _series_from_state(altrep_state)

    if state.info.type is RObjectType.LIST:
        if not state.value:
            msg = "Empty compact sequence state"
            raise ValueError(msg)
        return _series_from_state(state.value[0])

    if state.info.type is not RObjectType.REAL:
        msg = "The compact sequence is not stored as doubles"
        raise TypeError(msg)

    values = _parse_real_array(state.value)
    if values.size != 3:  # noqa: PLR2004
        msg = (
            "The deferred string holds a materialized vector, not an "
            "arithmetic sequence; a check requires a compact sequence"
        )
        raise ValueError(msg)
    length = int(values[0])
    start = values[1]
    step = values[2]
    if not float(start).is_integer() or not float(step).is_integer():
        msg = "The original column is not an integer arithmetic sequence"
        raise ValueError(msg)
    return NumberSeries(int(start), int(step), length)


def _find_deferred(
    obj: RObject,
    seen: set[int],
) -> RObject | None:
    """Find the deferred string state in a parsed object."""
    if id(obj) in seen:
        return None
    seen.add(id(obj))

    if obj.info.type is RObjectType.ALTREP:
        altrep_info, altrep_state, _ = obj.value
        if get_altrep_name(altrep_info) == b"deferred_string":
            return altrep_state

    if isinstance(obj.value, (tuple, list)):
        for element in obj.value:
            if isinstance(element, RObject):
                found = _find_deferred(element, seen)
                if found is not None:
                    return found

    for child in (obj.attributes, obj.tag, obj.referenced_object):
        if child is not None:
            found = _find_deferred(child, seen)
            if found is not None:
                return found

    return None


def _column_from_parsed(parsed: RData) -> NumberColumn:
    state = _find_deferred(parsed.object, set())
    if state is None:
        msg = "The file does not contain a deferred-string ALTREP"
        raise ValueError(msg)
    series = _series_from_state(state.value[0])
    stored = int(_parse_real_array(state.value[1].value)[0])
    return NumberColumn(series, stored)


def read_number_column(
    file_or_path: Any,  # noqa: ANN401
    *,
    extension: str | None = None,
) -> NumberColumn:
    """Read a deferred-string file without expanding it.

    Args:
        file_or_path: Path or file object accepted by :func:`parse_file`.
        extension: Optional RDS/RDA extension override.

    Returns:
        The compact integer column and the scipen stored in the file.
    """
    if isinstance(file_or_path, RData):
        return _column_from_parsed(file_or_path)
    parsed = parse_file(
        file_or_path,
        expand_altrep=False,
        extension=extension,
    )
    return _column_from_parsed(parsed)


def number_column(parsed: RData) -> NumberColumn:
    """Return the deferred-string integer column from parsed RData."""
    return _column_from_parsed(parsed)


def _resolve_source(source: object) -> NumberColumn:
    if isinstance(source, NumberColumn):
        return source
    if isinstance(source, NumberSeries):
        return NumberColumn(source)
    if isinstance(source, RData):
        return _column_from_parsed(source)
    if isinstance(source, tuple) and len(source) == 2 and isinstance(
        source[0], NumberSeries,
    ):
        return NumberColumn(source[0], int(source[1]))
    if isinstance(source, tuple) and len(source) == 2 and isinstance(
        source[0], NumberColumn,
    ):
        stored = source[1]
        return NumberColumn(
            source[0].series,
            None if stored is None else int(stored),
        )
    extension = None
    name = getattr(source, "name", source)
    if isinstance(name, str) and name.endswith(".rda"):
        extension = ".rda"
    return read_number_column(source, extension=extension)


def _prefix_rows(
    blocks: Sequence[_Block],
    series: NumberSeries,
    start_row: int,
    stop_row: int,
) -> tuple[int, int | None, int | None]:
    """Count and first/last row for one prefix."""
    count = 0
    first = None
    last = None
    for block in blocks:
        found = _block_rows(block, series, start_row, stop_row)
        if found is None:
            continue
        block_count, block_first, block_last = found
        count += block_count
        if first is None or block_first < first:
            first = block_first
        if last is None or block_last > last:
            last = block_last
    return count, first, last


def _exclusive(
    matching: Sequence[_Block],
    other: Sequence[_Block],
    series: NumberSeries,
    start_row: int,
    stop_row: int,
) -> tuple[int, int | None, int | None]:
    total, first_total, last_total = _prefix_rows(
        matching, series, start_row, stop_row,
    )
    both, _, _ = _dual_rows(
        matching, other, series, start_row, stop_row,
    )
    if total == both:
        return 0, None, None
    count = total - both
    first = None
    last = None
    if count:
        first = _first_exclusive_row(
            matching, other, series, start_row, stop_row, total, both,
        )
        last = _last_exclusive_row(
            matching, other, series, start_row, stop_row, total, both,
        )
    return count, first, last


def _first_exclusive_row(
    matching: Sequence[_Block],
    other: Sequence[_Block],
    series: NumberSeries,
    start_row: int,
    stop_row: int,
    total: int,
    both: int,
) -> int | None:
    low = start_row
    high = stop_row - 1
    while low < high:
        middle = (low + high) // 2
        prefix_count, _, _ = _prefix_rows(
            matching, series, start_row, middle + 1,
        )
        prefix_both, _, _ = _dual_rows(
            matching, other, series, start_row, middle + 1,
        )
        if prefix_count - prefix_both > 0:
            high = middle
        else:
            low = middle + 1
    return low


def _last_exclusive_row(
    matching: Sequence[_Block],
    other: Sequence[_Block],
    series: NumberSeries,
    start_row: int,
    stop_row: int,
    total: int,
    both: int,
) -> int | None:
    low = start_row
    high = stop_row - 1
    while low < high:
        middle = (low + high + 1) // 2
        prefix_count, _, _ = _prefix_rows(
            matching, series, middle, stop_row,
        )
        prefix_both, _, _ = _dual_rows(
            matching, other, series, middle, stop_row,
        )
        if prefix_count - prefix_both > 0:
            low = middle
        else:
            high = middle - 1
    return low


def _sample(
    series: NumberSeries,
    row: int | None,
    a_scipen: int,
    b_scipen: int,
) -> RowSample | None:
    if row is None:
        return None
    value = series.value_at(row)
    return RowSample(
        row=row,
        value=value,
        a_label=label_text(value, a_scipen),
        b_label=label_text(value, b_scipen),
    )


def _run_query(
    series: NumberSeries,
    query: RowQuery,
    a_scipen: int,
    b_scipen: int,
) -> RowCheckResult:
    start = query.start
    stop = min(query.stop, series.length)
    a_blocks = _blocks_for_prefix(query.a_prefix, a_scipen)
    b_blocks = _blocks_for_prefix(query.b_prefix, b_scipen)

    a_total, _, _ = _prefix_rows(a_blocks, series, start, stop)
    b_total, _, _ = _prefix_rows(b_blocks, series, start, stop)
    common, common_first, common_last = _dual_rows(
        a_blocks, b_blocks, series, start, stop,
    )
    a_only, first_a_only, last_a_only = _exclusive(
        a_blocks, b_blocks, series, start, stop,
    )
    b_only, first_b_only, last_b_only = _exclusive(
        b_blocks, a_blocks, series, start, stop,
    )
    return RowCheckResult(
        start=start,
        stop=stop,
        a_prefix=query.a_prefix,
        b_prefix=query.b_prefix,
        a_only=a_total - common,
        b_only=b_total - common,
        common=common,
        first_a_only=_sample(series, first_a_only, a_scipen, b_scipen),
        last_a_only=_sample(series, last_a_only, a_scipen, b_scipen),
        first_b_only=_sample(series, first_b_only, a_scipen, b_scipen),
        last_b_only=_sample(series, last_b_only, a_scipen, b_scipen),
        first_common=_sample(series, common_first, a_scipen, b_scipen),
        last_common=_sample(series, common_last, a_scipen, b_scipen),
    )


def check_row_numbers(
    labels: object,
    values: object = None,
    *,
    a_scipen: int | None = None,
    b_scipen: int | None = None,
    query: RowQuery | None = None,
    queries: Iterable[RowQuery] | None = None,
    rows: tuple[int, int] | None = None,
    a_prefix: Prefix | None = None,
    b_prefix: Prefix | None = None,
) -> RowCheckResult | list[RowCheckResult]:
    """Check two label prefixes over one original integer column.

    Args:
        labels: Source of the deferred-string labels.  It can be the path of
            an RDS/RDA file, a :class:`NumberColumn`, a
            :class:`NumberSeries`, ``(series, scipen)`` or
            ``(column, scipen)``.
        values: Optional second source describing the same column.  It is
            accepted so that the two machines can be shipped in separate
            files; a mismatch raises instead of being guessed around.
        a_scipen: scipen of the A machine.  Defaults to the value stored next
            to the labels.
        b_scipen: scipen of the B machine.  Defaults to the stored scipen, or
            to ``a_scipen`` if that was passed explicitly.
        query: One :class:`RowQuery`.  Returns one result.
        queries: Several queries over the same column.  Returns a list.
        rows: Convenience half-open row interval, used with ``a_prefix`` and
            ``b_prefix``.
        a_prefix: Prefix used by the A machine.
        b_prefix: Prefix used by the B machine.

    Returns:
        A :class:`RowCheckResult`, or a list for ``queries``.

    Only ``common`` tells whether a row matches both prefixes.  Neither a
    non-zero pair of exclusive counts nor two non-zero per-machine counts
    implies that a common row exists.

    Examples:
        Use the same original number from both machines:

        >>> series = NumberSeries(1000, 1000, 3)
        >>> result = check_row_numbers(
        ...     series,
        ...     a_scipen=0,
        ...     b_scipen=-2,
        ...     rows=(0, 3),
        ...     a_prefix="100",
        ...     b_prefix="2e",
        ... )
        >>> result.a_only, result.b_only, result.common
        (1, 1, 0)
    """
    column = _resolve_source(labels)
    if values is not None:
        other = _resolve_source(values)
        if other.series != column.series:
            msg = "The two sources do not describe the same original column"
            raise ValueError(msg)
        if column.scipen is None:
            column = NumberColumn(column.series, other.scipen)

    if a_scipen is not None:
        a_effective = int(a_scipen)
    elif column.scipen is not None:
        a_effective = column.scipen
    else:
        msg = (
            "A scipen is required: pass a_scipen or use a source that "
            "stores one"
        )
        raise ValueError(msg)
    if b_scipen is not None:
        b_effective = int(b_scipen)
    elif values is not None:
        b_effective = other.scipen if other.scipen is not None else a_effective
    else:
        b_effective = a_effective

    if query is not None and queries is not None:
        msg = "Pass either query or queries, not both"
        raise ValueError(msg)
    if query is not None:
        return _run_query(column.series, query, a_effective, b_effective)
    if queries is not None:
        return [
            _run_query(column.series, item, a_effective, b_effective)
            for item in queries
        ]
    if rows is not None and a_prefix is not None and b_prefix is not None:
        return _run_query(
            column.series,
            RowQuery(rows[0], rows[1], a_prefix, b_prefix),
            a_effective,
            b_effective,
        )
    msg = "Pass query, queries, or rows together with both prefixes"
    raise ValueError(msg)


def _block_rows(
    block: _Block,
    series: NumberSeries,
    start_row: int,
    stop_row: int,
) -> tuple[int, int, int] | None:
    """Count, first and last matching row for one block."""
    if start_row >= stop_row or series.length == 0:
        return None

    if block.sign == 0:
        if series.start % series.step:
            return None
        row = -series.start // series.step
        if row < start_row or row >= stop_row:
            return None
        return 1, row, row

    value_lo, value_hi = block.value_range()
    if block.sign < 0:
        value_lo, value_hi = -value_hi, -value_lo
    row_lo = max(
        start_row, _ceil_div(value_lo - series.start, series.step),
    )
    row_hi = min(
        stop_row - 1, (value_hi - series.start) // series.step,
    )
    if row_lo > row_hi:
        return None

    target = block.sign * block.offset - series.start
    progression = _solve_congruence(
        series.step,
        target,
        block.modulus,
    )
    if progression is None:
        return None
    residue, step = progression
    first = row_lo + ((residue - row_lo) % step)
    if first > row_hi:
        return None
    last = row_hi - ((row_hi - residue) % step)
    return (last - first) // step + 1, first, last


def _dual_rows(
    left: Sequence[_Block],
    right: Sequence[_Block],
    series: NumberSeries,
    start_row: int,
    stop_row: int,
) -> tuple[int, int | None, int | None]:
    """Count and first/last row matching two prefixes."""
    count = 0
    first = None
    last = None
    for left_block in left:
        left_progression = (
            _solve_congruence(
                series.step,
                left_block.sign * left_block.offset - series.start,
                left_block.modulus,
            )
            if left_block.sign
            else None
        )
        for right_block in right:
            found = _dual_block_rows(
                left_block,
                right_block,
                left_progression,
                series,
                start_row,
                stop_row,
            )
            if found is None:
                continue
            block_count, block_first, block_last = found
            count += block_count
            if first is None or block_first < first:
                first = block_first
            if last is None or block_last > last:
                last = block_last
    return count, first, last


def _dual_block_rows(
    left: _Block,
    right: _Block,
    left_progression: tuple[int, int] | None,
    series: NumberSeries,
    start_row: int,
    stop_row: int,
) -> tuple[int, int, int] | None:
    """Rows shared by two blocks."""
    if left.sign == 0 or right.sign == 0:
        point = left if left.sign == 0 else right
        other = right if left.sign == 0 else left
        found = _block_rows(point, series, start_row, stop_row)
        if found is None:
            return None
        row = found[1]
        if _block_matches(other, series.value_at(row)):
            return 1, row, row
        return None

    if left.sign != right.sign:
        return None

    if left_progression is None:
        return None
    right_progression = _solve_congruence(
        series.step,
        right.sign * right.offset - series.start,
        right.modulus,
    )
    if right_progression is None:
        return None
    merged = _merge_progressions(left_progression, right_progression)
    if merged is None:
        return None

    left_lo, left_hi = left.value_range()
    right_lo, right_hi = right.value_range()
    if left.sign < 0:
        left_lo, left_hi = -left_hi, -left_lo
        right_lo, right_hi = -right_hi, -right_lo
    low = max(left_lo, right_lo)
    high = min(left_hi, right_hi)
    if low > high:
        return None

    row_lo = max(
        start_row, _ceil_div(low - series.start, series.step),
    )
    row_hi = min(
        stop_row - 1, (high - series.start) // series.step,
    )
    if row_lo > row_hi:
        return None

    residue, step = merged
    first = row_lo + ((residue - row_lo) % step)
    if first > row_hi:
        return None
    last = row_hi - ((row_hi - residue) % step)
    return (last - first) // step + 1, first, last
