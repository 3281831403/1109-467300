"""
Exact decimal arithmetic for SQLite.

SQLite stores ``DecimalField`` values as text (``VARCHAR(40)``), so the native
``CAST(x AS NUMERIC)`` emulation goes through ``REAL`` (float64) and loses
precision for large amounts.  This module registers SQL functions that keep
decimal math exact:

- ``TORTOISE_DECIMAL_COMPARE(a, b)``: exact three-way comparison, used for
  filters (``__gt``/``__gte``/``__lt``/``__lte``/exact/``__not``).
- ``TORTOISE_DECIMAL_SUM(x)``: exact decimal ``SUM`` aggregate.  Single
  amounts fit in signed 64-bit cents, but totals may exceed that range, so
  the sum is accumulated as a Python ``Decimal`` and returned as text.
- ``TORTOISE_DECIMAL_SORT_KEY(x)``: order-preserving text key, so
  ``ORDER BY`` on decimals sorts numerically instead of lexicographically.
"""

from __future__ import annotations

from decimal import Context, Decimal
from typing import Any

import aiosqlite
from pypika_tortoise import functions
from pypika_tortoise.enums import SqlTypes
from pypika_tortoise.terms import BasicCriterion, Equality, Term, ValueWrapper

DECIMAL_COMPARE_FUNC = "TORTOISE_DECIMAL_COMPARE"
DECIMAL_SUM_FUNC = "TORTOISE_DECIMAL_SUM"
DECIMAL_SORT_KEY_FUNC = "TORTOISE_DECIMAL_SORT_KEY"

# Totals may exceed the 64-bit range of a single amount; keep generous headroom.
_SUM_CONTEXT = Context(prec=100)


def _to_decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def decimal_compare(left: Any, right: Any) -> int | None:
    """Exact three-way comparison of two decimal values (-1, 0 or 1)."""
    if left is None or right is None:
        return None
    left_decimal = _to_decimal(left)
    right_decimal = _to_decimal(right)
    return (left_decimal > right_decimal) - (left_decimal < right_decimal)


class DecimalSum:
    """SQLite aggregate summing decimal text values without precision loss."""

    def __init__(self) -> None:
        self._total: Decimal | None = None

    def step(self, value: Any) -> None:
        if value is None:
            return
        decimal_value = _to_decimal(value)
        if self._total is None:
            self._total = decimal_value
        else:
            self._total = _SUM_CONTEXT.add(self._total, decimal_value)

    def finalize(self) -> str | None:
        return None if self._total is None else str(self._total)


def decimal_sort_key(value: Any) -> str | None:
    """
    Maps a decimal to a text key whose lexicographic (bytewise) order matches
    the numeric order, so SQLite can ``ORDER BY`` decimals exactly.
    """
    if value is None:
        return None
    decimal_value = _to_decimal(value)
    if decimal_value.is_zero():
        return "1"
    sign, digits, exponent = decimal_value.normalize().as_tuple()
    adjusted = len(digits) + exponent - 1
    body = f"{adjusted + 500000:06d}" + "".join(str(digit) for digit in digits)
    if sign:
        # Negatives order as the complement of their absolute value.
        return "0" + "".join(chr(0x10FFFF - ord(char)) for char in body)
    return "2" + body


async def install_decimal_functions(connection: aiosqlite.Connection) -> None:
    await connection.create_function(DECIMAL_COMPARE_FUNC, 2, decimal_compare)
    await connection.create_function(DECIMAL_SORT_KEY_FUNC, 1, decimal_sort_key)
    # aiosqlite does not expose create_aggregate, defer to the worker thread.
    await connection._execute(connection._conn.create_aggregate, DECIMAL_SUM_FUNC, 1, DecimalSum)


class _DecimalComparable:
    """
    Mixin for pypika terms that must compare as exact decimals on SQLite.

    Comparisons are rendered as ``TORTOISE_DECIMAL_COMPARE(operand, value) OP 0``
    instead of relying on SQLite's type-ordered (and float-lossy) comparison.
    """

    __hash__ = Term.__hash__

    def _decimal_operand(self) -> Term:
        return self  # type: ignore[return-value]

    def _decimal_criterion(self, comparator: Equality, other: Any) -> BasicCriterion:
        compare = functions.Function(
            DECIMAL_COMPARE_FUNC, self._decimal_operand(), Term.wrap_constant(other)
        )
        return BasicCriterion(comparator, compare, ValueWrapper(0))

    def __eq__(self, other: Any) -> BasicCriterion:  # type: ignore[override]
        return self._decimal_criterion(Equality.eq, other)

    def __ne__(self, other: Any) -> BasicCriterion:  # type: ignore[override]
        return self._decimal_criterion(Equality.ne, other)

    def __gt__(self, other: Any) -> BasicCriterion:
        return self._decimal_criterion(Equality.gt, other)

    def __ge__(self, other: Any) -> BasicCriterion:
        return self._decimal_criterion(Equality.gte, other)

    def __lt__(self, other: Any) -> BasicCriterion:
        return self._decimal_criterion(Equality.lt, other)

    def __le__(self, other: Any) -> BasicCriterion:
        return self._decimal_criterion(Equality.lte, other)


class DecimalCast(_DecimalComparable, functions.Cast):
    """
    ``CAST(x AS NUMERIC)`` that keeps exact decimal comparisons.

    Arithmetic and ordering still see the plain cast, but comparisons run
    against the raw stored text so no float rounding is involved.
    """

    def __init__(self, term: Any, alias: str | None = None) -> None:
        super().__init__(term, SqlTypes.NUMERIC, alias=alias)

    def _decimal_operand(self) -> Term:
        return self.args[0]


class DecimalSumFunction(_DecimalComparable, functions.DistinctOptionFunction):
    """Exact decimal ``SUM`` aggregate for SQLite."""

    def __init__(self, term: Any, alias: str | None = None) -> None:
        super().__init__(DECIMAL_SUM_FUNC, term, alias=alias)


class DecimalSortKeyFunction(functions.Function):
    """Order-preserving sort key for exact decimal ``ORDER BY`` on SQLite."""

    def __init__(self, term: Any, alias: str | None = None) -> None:
        super().__init__(DECIMAL_SORT_KEY_FUNC, term, alias=alias)


def exact_decimal_aggregate(term: Term) -> Term:
    """
    Replaces ``SUM(CAST(x AS NUMERIC))`` with the exact decimal sum aggregate.

    Other aggregates (``MIN``/``MAX``/``AVG``/``COUNT``) are returned unchanged.
    """
    if isinstance(term, functions.Sum):
        arg = term.args[0]
        if isinstance(arg, functions.Cast):
            # Skip the lossy NUMERIC cast; the aggregate reads the stored text.
            arg = arg.args[0]
        result: functions.DistinctOptionFunction = DecimalSumFunction(arg, alias=term.alias)
        if term._distinct:
            result = result.distinct()
        result._filters = term._filters
        result._include_filter = term._include_filter
        return result
    return term
