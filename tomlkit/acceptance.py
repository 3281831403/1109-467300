from __future__ import annotations

import math
import re

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from tomlkit.exceptions import AcceptanceWindowError
from tomlkit.exceptions import IndistinguishableReadingsError
from tomlkit.exceptions import NoFeasibleShiftError
from tomlkit.exceptions import NonFiniteBoundError
from tomlkit.items import Float
from tomlkit.toml_document import TOMLDocument


DecimalLike = str | int | float | Decimal | Fraction
"""A value that can be converted to an exact decimal.

Strings (underscores allowed), ints, Decimals and Fractions are converted
exactly; floats are converted to their exact binary value, so prefer
strings or Decimals for decimal-exact input.
"""


@dataclass(frozen=True)
class AcceptanceWindowResult:
    """The outcome of a successful :func:`write_acceptance_window` call."""

    shift: Decimal
    """The signed shift that was applied to both bounds."""

    lower: Decimal
    """The exact decimal value written to the lower bound."""

    upper: Decimal
    """The exact decimal value written to the upper bound."""

    lower_raw: str
    """The TOML literal written to the lower bound."""

    upper_raw: str
    """The TOML literal written to the upper bound."""


_FLOAT_FORMAT_RE = re.compile(
    r"(?P<sign>[+-]?)"
    r"(?P<int>[0-9](?:_?[0-9])*)"
    r"(?P<frac>\.[0-9](?:_?[0-9])*)?"
    r"(?P<exp>[eE][+-]?[0-9](?:_?[0-9])*)?"
    r"$"
)


@dataclass(frozen=True)
class _FloatFormat:
    """The textual shape of a TOML float literal."""

    plus: bool
    int_groups: tuple[int, ...]
    frac_groups: tuple[int, ...]
    frac_digits: int
    has_dot: bool
    exp_suffix: str
    exp_value: int

    @property
    def quantum(self) -> Fraction:
        """The value of one unit in the last written decimal place."""
        return Fraction(10) ** (self.exp_value - self.frac_digits)


def _float_format(raw: str) -> _FloatFormat:
    match = _FLOAT_FORMAT_RE.match(raw)
    if match is None:
        raise AcceptanceWindowError(f"Unsupported float literal format: {raw!r}")

    int_part = match.group("int")
    frac_part = (match.group("frac") or "").lstrip(".")
    exp_suffix = match.group("exp") or ""

    return _FloatFormat(
        plus=match.group("sign") == "+",
        int_groups=tuple(len(group) for group in int_part.split("_")),
        frac_groups=(
            tuple(len(group) for group in frac_part.split("_")) if frac_part else ()
        ),
        frac_digits=len(frac_part.replace("_", "")),
        has_dot=bool(match.group("frac")),
        exp_suffix=exp_suffix,
        exp_value=int(exp_suffix[1:]) if exp_suffix else 0,
    )


def _group_integer(digits: str, groups: tuple[int, ...]) -> str:
    if len(groups) <= 1:
        return digits
    sizes = list(reversed(groups))
    parts = []
    rest = digits
    index = 0
    while rest:
        size = sizes[index] if index < len(sizes) else sizes[0]
        parts.append(rest[-size:])
        rest = rest[:-size]
        index += 1
    return "_".join(reversed(parts))


def _group_fraction(digits: str, groups: tuple[int, ...]) -> str:
    if len(groups) <= 1:
        return digits
    parts = []
    rest = digits
    index = 0
    while rest:
        size = groups[index] if index < len(groups) else groups[-1]
        parts.append(rest[:size])
        rest = rest[size:]
        index += 1
    return "_".join(parts)


def _format_bound(value: Fraction, spec: _FloatFormat) -> str:
    """Render ``value`` with the same places, grouping and exponent as ``spec``."""
    coeff = value / spec.quantum
    if coeff.denominator != 1:
        raise AcceptanceWindowError(
            f"Value {_decimal_text(value)} cannot be written with the "
            "original number of decimal places"
        )

    digits = str(abs(coeff.numerator))
    if spec.frac_digits:
        digits = digits.rjust(spec.frac_digits + 1, "0")
        int_digits, frac_digits = digits[: -spec.frac_digits], digits[-spec.frac_digits :]
    else:
        int_digits, frac_digits = digits, ""

    sign = "-" if coeff.numerator < 0 else "+" if spec.plus else ""
    out = sign + _group_integer(int_digits, spec.int_groups)
    if spec.has_dot:
        out += "." + _group_fraction(frac_digits, spec.frac_groups)
    return out + spec.exp_suffix


def _decimal_text(value: Fraction) -> str:
    """Render a finite decimal fraction as plain decimal text."""
    num, den = value.numerator, value.denominator
    twos = fives = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den != 1:
        raise AcceptanceWindowError(f"{value} is not a finite decimal")

    places = max(twos, fives)
    num *= 2 ** (places - twos) * 5 ** (places - fives)
    digits = str(abs(num))
    if places:
        digits = digits.rjust(places + 1, "0")
        text = digits[:-places] + "." + digits[-places:]
    else:
        text = digits
    return ("-" if num < 0 else "") + text


def _to_fraction(value: DecimalLike, name: str) -> Fraction:
    if isinstance(value, str):
        value = value.replace("_", "")
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as e:
        raise AcceptanceWindowError(f"Invalid decimal value for {name}: {value!r}") from e


def _ordered_shifts(
    base: Fraction, modulus: Fraction, lo: Fraction, hi: Fraction
) -> Iterable[Fraction]:
    """Yield ``base + k * modulus`` within ``[lo, hi]`` closest to zero first.

    Ties between opposite shifts are broken in favor of the smaller signed
    shift.
    """
    k_lo = math.ceil((lo - base) / modulus)
    k_hi = math.floor((hi - base) / modulus)
    # base + k_zero * modulus is the smallest non-negative lattice point.
    k_zero = math.ceil(-base / modulus)
    neg_k, pos_k = k_zero - 1, k_zero
    while True:
        has_neg = neg_k >= k_lo
        has_pos = pos_k <= k_hi
        if not (has_neg or has_pos):
            return
        if has_neg:
            s_neg = base + neg_k * modulus
        if has_pos:
            s_pos = base + pos_k * modulus
        if has_neg and (not has_pos or abs(s_neg) <= abs(s_pos)):
            yield s_neg
            neg_k -= 1
        else:
            yield s_pos
            pos_k += 1


def _resolve_table(doc: TOMLDocument, table: str | Iterable[str]) -> Any:
    path = table.split(".") if isinstance(table, str) else list(table)
    node: Any = doc
    for part in path:
        node = node[part]
    return node


def _bound_item(node: Any, key: str) -> Float:
    item = node[key]
    if not isinstance(item, Float):
        raise AcceptanceWindowError(
            f'Acceptance window bound "{key}" must be a TOML float, '
            f"got {type(item).__name__}"
        )
    return item


def write_acceptance_window(
    doc: TOMLDocument,
    table: str | Iterable[str],
    *,
    lower_key: str = "lower",
    upper_key: str = "upper",
    reading_start: DecimalLike,
    reading_step: DecimalLike,
    reading_count: int,
    lower: DecimalLike,
    upper: DecimalLike,
    max_shift: DecimalLike,
) -> AcceptanceWindowResult:
    """Rewrite an acceptance window so two kinds of readers agree on it.

    The window is the pair of float bounds ``lower_key``/``upper_key`` inside
    ``table`` (a dotted path or a sequence of keys). Both bounds are shifted
    together by one signed amount, so the exact decimal width of the business
    window ``[lower, upper)`` is preserved. After the rewrite, reading the
    file back accepts exactly the readings the business window accepts, both

    - for a reader that rounds every reading and bound once to the nearest
      IEEE 754 binary64 value (ties to even) before comparing, and
    - for a reader that compares the exact decimal text.

    ``reading_start``, ``reading_step`` and ``reading_count`` describe every
    reading the device can possibly report; all of them are checked, whether
    or not they have been observed yet. ``max_shift`` bounds the absolute
    shift. Among all feasible shifts the one with the smallest absolute
    distance wins; ties are broken in favor of the smaller signed shift.

    The two bounds are written back with the number of decimal places, the
    digit grouping and the exponent style of the original lines; every other
    field and comment is left untouched. On any failure the document is left
    unchanged and an :class:`AcceptanceWindowError` subclass is raised:

    - :class:`NonFiniteBoundError` if an existing bound is ``inf`` or ``nan``,
    - :class:`IndistinguishableReadingsError` if two possible readings share
      one binary64 value but not one acceptance decision,
    - :class:`NoFeasibleShiftError` if no shift within ``max_shift`` works.
    """
    node = _resolve_table(doc, table)
    lower_item = _bound_item(node, lower_key)
    upper_item = _bound_item(node, upper_key)

    for key, item in ((lower_key, lower_item), (upper_key, upper_item)):
        value = float(item)
        if math.isinf(value) or math.isnan(value):
            raise NonFiniteBoundError(key, item.as_string())

    start = _to_fraction(reading_start, "reading_start")
    step = _to_fraction(reading_step, "reading_step")
    business_lower = _to_fraction(lower, "lower")
    business_upper = _to_fraction(upper, "upper")
    limit = _to_fraction(max_shift, "max_shift")

    if step <= 0:
        raise AcceptanceWindowError("reading_step must be positive")
    if reading_count < 1:
        raise AcceptanceWindowError("reading_count must be at least 1")
    if business_lower >= business_upper:
        raise AcceptanceWindowError("lower must be less than upper")
    if limit < 0:
        raise AcceptanceWindowError("max_shift must not be negative")

    readings = [start + i * step for i in range(reading_count)]
    accepted = [business_lower <= r < business_upper for r in readings]
    floats = [float(r) for r in readings]

    # Readings that collapse to one binary64 value are indistinguishable to
    # the float reader; if the business window separates them, no shift of
    # the window can ever fix that.
    seen: dict[float, tuple[Fraction, bool]] = {}
    for reading, rounded, ok in zip(readings, floats, accepted):
        previous = seen.get(rounded)
        if previous is None:
            seen[rounded] = (reading, ok)
        elif previous[1] != ok:
            raise IndistinguishableReadingsError(
                _decimal_text(previous[0]), _decimal_text(reading)
            )

    lower_format = _float_format(lower_item.as_string())
    upper_format = _float_format(upper_item.as_string())

    # A shift is only writable if both shifted bounds stay multiples of the
    # quantum of their respective lines. The quanta are powers of ten, so
    # one of them divides the other.
    q_lower, q_upper = lower_format.quantum, upper_format.quantum
    base_lower = (-business_lower) % q_lower
    base_upper = (-business_upper) % q_upper
    modulus = max(q_lower, q_upper)
    if (base_lower - base_upper) % min(q_lower, q_upper) != 0:
        raise NoFeasibleShiftError(str(max_shift))
    base = base_upper if q_lower <= q_upper else base_lower

    # Past these shifts both readers reject every reading, so the acceptance
    # pattern is frozen and no further candidate needs to be tried; this
    # keeps the search bounded by the reading range, not by max_shift.
    max_float = Fraction(max(floats))
    min_float = Fraction(min(floats))
    pos_stop = max(max(readings), max(2 * max_float, Fraction(1))) - business_lower
    neg_stop = min(min(readings), min(2 * min_float, Fraction(-1))) - business_upper
    lo = max(-limit, neg_stop - modulus)
    hi = min(limit, pos_stop + modulus)

    for shift in _ordered_shifts(base, modulus, lo, hi):
        new_lower = business_lower + shift
        new_upper = business_upper + shift
        lower_raw = _format_bound(new_lower, lower_format)
        upper_raw = _format_bound(new_upper, upper_format)
        float_lower = float(lower_raw.replace("_", ""))
        float_upper = float(upper_raw.replace("_", ""))
        if all(
            (new_lower <= r < new_upper) == ok
            and (float_lower <= f < float_upper) == ok
            for r, f, ok in zip(readings, floats, accepted)
        ):
            break
    else:
        raise NoFeasibleShiftError(str(max_shift))

    node[lower_key] = Float(float_lower, lower_item.trivia, lower_raw)
    node[upper_key] = Float(float_upper, upper_item.trivia, upper_raw)

    return AcceptanceWindowResult(
        shift=Decimal(_decimal_text(shift)),
        lower=Decimal(lower_raw.replace("_", "")),
        upper=Decimal(upper_raw.replace("_", "")),
        lower_raw=lower_raw,
        upper_raw=upper_raw,
    )
