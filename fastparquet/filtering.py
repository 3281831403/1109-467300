"""Row-wise evaluation of fastparquet filter expressions.

The filter syntax is the same one accepted by :meth:`fastparquet.api.ParquetFile.to_pandas`:

* a single clause is a ``(column, op, value)`` tuple;
* a flat list of clauses ``[(c1, op1, v1), (c2, op2, v2), ...]`` is one
  conjunction (AND);
* a list of such groups ``[[(c1, op1, v1), ...], [(c2, op2, v2), ...]]`` is a
  disjunction (OR) of conjunctions (DNF).

The statistics-based row-group pruning in :mod:`fastparquet.api` uses the same
normalisation, but the row-wise evaluator historically treated a flat clause
list as an OR of independent clauses.  That made a multi-clause rule such as
``[("region", "==", "north"), ("amount", "<", 80)]`` select rows that only
satisfied one of the clauses (for instance a south partition row with a small
amount).  The helpers here evaluate the expression with the documented
AND/OR semantics and treat missing (null/empty) values as non-matching instead
of coercing them to zero.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from fastparquet.util import ops

__all__ = [
    "normalize_filters",
    "is_filter_expression",
    "clause_mask",
    "evaluate_and_group",
    "evaluate_filters",
]


def is_clause(obj):
    """True if ``obj`` looks like a ``(column, op, value)`` filter tuple."""
    return (
        isinstance(obj, (tuple, list))
        and len(obj) == 3
        and isinstance(obj[0], str)
        and isinstance(obj[1], str)
    )


def is_filter_expression(obj):
    """True if ``obj`` is a filter expression (flat AND list or DNF)."""
    if obj is None:
        return False
    if is_clause(obj):
        return True
    if not isinstance(obj, (list, tuple)) or len(obj) == 0:
        return False
    first = obj[0]
    if is_clause(first):
        # Flat list of clauses (single AND group).
        return all(is_clause(part) for part in obj)
    # DNF: outer list of AND groups.
    return all(isinstance(group, (list, tuple)) and
               all(is_clause(clause) for clause in group)
               for group in obj)


def normalize_filters(filters):
    """Normalise a filter expression into a list of AND-groups (DNF).

    Returns an empty list for ``None``/empty input, which denotes a match-all
    expression.  A bare clause tuple is wrapped as well.
    """
    if filters is None:
        return []
    if isinstance(filters, (list, tuple)) and len(filters) == 0:
        return []
    if is_clause(filters):
        return [[tuple(filters)]]
    if not isinstance(filters, (list, tuple)):
        raise TypeError(
            "filters must be a clause tuple, a flat list of clauses or a "
            "list of AND-groups; got %r" % (type(filters),))
    first = filters[0]
    if is_clause(first):
        return [[tuple(clause) for clause in filters]]
    groups = []
    for group in filters:
        if is_clause(group):
            # Tolerate a DNF that accidentally contains a bare clause.
            groups.append([tuple(group)])
        else:
            groups.append([tuple(clause) for clause in group])
    return groups


def bool_mask(result, length):
    """Convert a comparison result to a plain boolean numpy array.

    Missing values (``pd.NA``, ``None``, ``NaN``) become ``False``: a null
    amount must never compare as zero and a null row must not satisfy a
    selective rule.
    """
    if isinstance(result, pd.Series):
        try:
            return result.astype("boolean").fillna(False).to_numpy(dtype=bool)
        except (TypeError, ValueError):
            result = result.to_numpy()
    arr = np.asarray(result)
    if arr.dtype == np.bool_:
        return arr
    if arr.ndim == 0:
        arr = arr.reshape(1)
    out = np.zeros(length, dtype=bool)
    flat = arr.ravel()
    for i, value in enumerate(flat[:length]):
        if value is None or value is pd.NA:
            continue
        try:
            if isinstance(value, float) and np.isnan(value):
                continue
        except (TypeError, ValueError):
            pass
        out[i] = bool(value)
    return out


def clause_mask(column, op, value, length=None):
    """Evaluate one ``(column, op, value)`` clause against a pandas Series."""
    if length is None:
        length = len(column)
    if op == "in":
        result = column.isin(value)
    elif op in ("not in", "not_in"):
        result = ~column.isin(value)
    elif op == "~":
        result = ~column
    elif op in ops:
        result = ops[op](column, value)
    else:
        raise ValueError(
            "Unsupported filter operator %r; supported: ==, =, !=, >, >=, "
            "<, <=, in, not in, ~" % (op,))
    return bool_mask(result, length)


def evaluate_and_group(df, group):
    """Evaluate one AND-group of clauses against a decoded DataFrame."""
    and_mask = np.ones(len(df), dtype=bool)
    for clause in group:
        name, op, value = clause
        if name not in df.columns:
            raise KeyError(
                "Filter column %r is not present in the decoded data frame; "
                "include it in the columns read for row-wise filtering."
                % name)
        and_mask &= clause_mask(df[name], op, value, len(df))
        if not and_mask.any():
            # Nothing can satisfy this group anymore; still evaluate remaining
            # clauses? No -- short-circuit is safe for AND and saves work.
            break
    return and_mask


def evaluate_filters(df, filters):
    """Evaluate a full filter expression (DNF) row-wise against ``df``.

    Returns a boolean numpy array of length ``len(df)`` where ``True`` means
    the row matches the expression.  Null operands never match.
    """
    groups = normalize_filters(filters)
    if not groups:
        return np.ones(len(df), dtype=bool)
    out = np.zeros(len(df), dtype=bool)
    for group in groups:
        out |= evaluate_and_group(df, group)
    return out
