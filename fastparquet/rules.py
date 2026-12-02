"""Multi-rule conditional extraction with row tags and source positions.

The procurement-audit use case is: register several conditional rules, each
expressed with fastparquet's usual filter syntax, read the matching rows once
each, and carry on every result row the number of every rule that matched it
together with the row's original position in the parquet dataset.  A row that
satisfies several rules is returned a single time with all of its rule numbers
attached.

Example
-------
>>> from fastparquet import ParquetFile
>>> pf = ParquetFile("purchases")
>>> rules = [
...     (1, [("region", "==", "north"), ("amount", "<", 80)]),
...     (2, [("region", "==", "north"), ("status", "!=", "过审")]),
...     (3, [("region", "==", "south")]),
... ]
>>> df = pf.read_rules(rules, columns=["order_id", "amount", "status"])
>>> df[["order_id", "row_number", "rule_ids"]]
"""
from __future__ import annotations

from collections import OrderedDict

import numpy as np
import pandas as pd

from fastparquet.api import ParquetFile, filter_out_cats, filter_out_stats
from fastparquet.filtering import evaluate_filters, normalize_filters

__all__ = [
    "Rule",
    "coerce_rules",
    "select_rules",
    "read_rules",
    "read_with_rules",
    "read_by_rules",
    "filter_rules",
]


class Rule:
    """One registered extraction rule.

    Parameters
    ----------
    id:
        Rule number/label reported on every matching row.  When rules are
        registered as bare filter expressions the registration position
        (1-based) is used.
    filters:
        The original fastparquet filter expression: a flat list of clauses
        (AND) or a DNF list of AND-groups.  ``None``/empty means "match all
        rows".
    name:
        Optional human-readable rule description, kept in result metadata.
    """

    __slots__ = ("id", "filters", "name")

    def __init__(self, id, filters, name=None):
        self.id = id
        self.filters = filters
        self.name = name

    def __repr__(self):
        return "Rule(id=%r, filters=%r, name=%r)" % (
            self.id, self.filters, self.name)

    def __eq__(self, other):
        return (isinstance(other, Rule) and self.id == other.id and
                self.filters == other.filters and self.name == other.name)

    def to_dict(self):
        return OrderedDict(id=self.id, filters=self.filters, name=self.name)


def _looks_like_id_pair(spec):
    """A ``(rule_id, filters)`` pair, as opposed to a filter expression."""
    if not isinstance(spec, (tuple, list)) or len(spec) != 2:
        return False
    rule_id, expression = spec
    if not isinstance(rule_id, (int, str, np.integer, np.str_)):
        return False
    if isinstance(rule_id, bool):
        return False
    return isinstance(expression, (list, tuple)) or expression is None


def _rule_from_spec(spec, default_id):
    if isinstance(spec, Rule):
        return Rule(spec.id if spec.id is not None else default_id,
                    spec.filters, spec.name)
    if isinstance(spec, dict):
        rule_id = spec.get("id", spec.get("rule_id",
                           spec.get("rule_no", spec.get("number", default_id))))
        filters = spec.get("filters", spec.get("filter",
                          spec.get("expression", spec.get("expr",
                                   spec.get("condition")))))
        name = spec.get("name", spec.get("label", spec.get("description")))
        return Rule(rule_id, filters, name)
    if _looks_like_id_pair(spec):
        return Rule(spec[0], spec[1], None)
    # Anything else is treated as a bare filter expression.
    return Rule(default_id, spec, None)


def coerce_rules(rules):
    """Normalise the many accepted rule registrations into ``Rule`` objects.

    Accepted shapes:

    * ``[Rule(1, f), ...]``;
    * ``[(1, f1), (2, f2), ...]`` (id + original filter expression);
    * ``[f1, f2, f3]`` -- ids default to 1, 2, 3 in registration order;
    * ``{1: f1, 2: f2}`` -- mapping of rule id to filter expression;
    * ``[{"id": 1, "filters": f1, "name": "..."}, ...]``;
    * a single ``Rule`` or a single ``(id, filters)`` pair.
    """
    if rules is None:
        raise ValueError("rules must be a non-empty sequence of rules")
    if isinstance(rules, Rule):
        return [_rule_from_spec(rules, 1)]
    if isinstance(rules, dict):
        out = []
        for position, (rule_id, expression) in enumerate(rules.items(), start=1):
            out.append(Rule(rule_id, expression, None))
        return out
    if _looks_like_id_pair(rules):
        return [_rule_from_spec(rules, 1)]
    if not isinstance(rules, (list, tuple)):
        raise TypeError(
            "rules must be a Rule, a mapping, or a sequence of rule "
            "specifications; got %r" % (type(rules),))
    out = []
    for position, spec in enumerate(rules, start=1):
        out.append(_rule_from_spec(spec, position))
    if not out:
        raise ValueError("rules must contain at least one rule")
    return out


def _rule_candidate_row_group(pf, rg, rule):
    """Whether statistics/partition metadata cannot exclude this RG for rule.

    This is deliberately conservative: a row group is dropped only when the
    group statistics or hive partition path prove that no row can match.  When
    statistics are missing or inconclusive the group is kept and every row is
    checked against the decoded values.
    """
    groups = normalize_filters(rule.filters)
    if not groups:
        return True, groups
    for group in groups:
        if (not filter_out_stats(rg, group, pf.schema) and
                not filter_out_cats(rg, group, pf.partition_meta)):
            return True, groups
    return False, groups


def select_rules(pf, rules, columns=None, *,
                 rule_column="rule_ids",
                 row_number_column="row_number",
                 file_row_number_column="file_row_number",
                 row_group_column="row_group",
                 source_file_column="source_file",
                 add_provenance=True,
                 return_masks=False,
                 **to_pandas_kwargs):
    """Run registered rules over ``pf`` and return unique tagged rows.

    Parameters
    ----------
    pf: ParquetFile
        Open dataset to read.
    rules:
        Rule registration in any shape accepted by :func:`coerce_rules`.
    columns:
        Data columns to include in the result (same meaning as in
        :meth:`ParquetFile.to_pandas`).  ``None`` reads all columns.  Filter
        columns are decoded automatically for rule evaluation even if they are
        not in ``columns``.
    rule_column:
        Name of the result column holding the list of matched rule ids.
    row_number_column:
        Name of the result column holding the zero-based original row position
        in the whole dataset (row groups in metadata order, rows in file
        order).
    file_row_number_column / row_group_column / source_file_column:
        Extra provenance columns: zero-based row position inside the row
        group's file, the row-group index and the source file path.
    add_provenance:
        If False, only ``rule_column`` is added.
    return_masks:
        If True, also return ``(df, masks)`` where ``masks`` is a dict mapping
        rule id to the global boolean hit array (mostly useful for testing).
    **to_pandas_kwargs:
        Extra keyword arguments forwarded to
        :meth:`ParquetFile.to_pandas` for the final filtered read (e.g.
        ``categories`` or ``dtypes``).

    Returns
    -------
    pandas.DataFrame
        One row per purchase order matched by at least one rule, in original
        dataset order and never duplicated.  ``rule_column`` contains a list
        of all matched rule ids in registration order.
    """
    rule_list = coerce_rules(rules)
    row_groups = pf.row_groups
    total_rows = sum(rg.num_rows for rg in row_groups)

    hit_masks = [np.zeros(total_rows, dtype=bool) for _ in rule_list]
    file_row_numbers = np.empty(total_rows, dtype=np.int64)
    row_group_ids = np.empty(total_rows, dtype=np.int64)
    source_files = [None] * total_rows

    offset = 0
    for rg_index, rg in enumerate(row_groups):
        num_rows = rg.num_rows
        group_slice = slice(offset, offset + num_rows)
        file_row_numbers[group_slice] = np.arange(num_rows, dtype=np.int64)
        row_group_ids[group_slice] = rg_index
        source_file = pf.row_group_filename(rg)
        source_files[offset:offset + num_rows] = [source_file] * num_rows

        candidate_rules = []
        needed_columns = OrderedDict()
        for rule_index, rule in enumerate(rule_list):
            candidate, groups = _rule_candidate_row_group(pf, rg, rule)
            if not candidate:
                continue
            candidate_rules.append((rule_index, rule, groups))
            if not groups:
                # Match-all rule: every row in this group hits.
                hit_masks[rule_index][group_slice] = True
                continue
            for group in groups:
                for clause in group:
                    needed_columns.setdefault(clause[0], None)

        if needed_columns:
            # One decode of the columns referenced by candidate rules for this
            # row group.  A partition-only rule therefore never causes
            # amount/status columns to be decoded for its group.
            eval_frame = pf.read_row_group_file(
                rg, list(needed_columns.keys()), None, index=False,
                row_filter=None, partition_meta=pf.partition_meta)
            for rule_index, rule, groups in candidate_rules:
                if not groups:
                    continue
                hit_masks[rule_index][group_slice] = evaluate_filters(
                    eval_frame, rule.filters)

        offset += num_rows

    any_mask = np.zeros(total_rows, dtype=bool)
    hits_by_row = [[] for _ in range(total_rows)]
    for rule, mask in zip(rule_list, hit_masks):
        any_mask |= mask
        for row_index in np.flatnonzero(mask):
            hits_by_row[int(row_index)].append(rule.id)

    selected_rows = np.flatnonzero(any_mask)

    # Single filtered read of the requested output columns; the boolean mask
    # reuses the proven row-wise read path and keeps each selected row once.
    result = pf.to_pandas(
        columns=columns, row_filter=any_mask, index=False,
        **to_pandas_kwargs)
    if len(result) != len(selected_rows):
        raise RuntimeError(
            "Rule read internal error: expected %d rows but read %d"
            % (len(selected_rows), len(result)))

    result[rule_column] = [hits_by_row[int(i)] for i in selected_rows]
    if add_provenance:
        result[row_number_column] = selected_rows.astype(np.int64)
        result[file_row_number_column] = file_row_numbers[selected_rows]
        result[row_group_column] = row_group_ids[selected_rows]
        result[source_file_column] = [source_files[int(i)]
                                       for i in selected_rows]

    result.attrs["rules"] = rule_list
    result.attrs["rule_ids"] = [rule.id for rule in rule_list]
    result.attrs["row_number_base"] = 0

    if return_masks:
        masks_by_id = {rule.id: mask for rule, mask in zip(rule_list, hit_masks)}
        return result, masks_by_id
    return result


def read_rules(source, rules, columns=None, **kwargs):
    """Read a parquet dataset and tag rows with all matched rule numbers.

    ``source`` may be a :class:`ParquetFile` or any path/URL/list accepted by
    its constructor.  See :func:`select_rules` for the rule shapes and result
    columns.  Keyword arguments other than ``columns`` are forwarded to
    :func:`select_rules`.
    """
    if isinstance(source, ParquetFile):
        pf = source
    else:
        pf = ParquetFile(source)
    return select_rules(pf, rules, columns=columns, **kwargs)


# Convenience aliases for the common "read with rules" naming.
read_with_rules = read_rules
read_by_rules = read_rules
filter_rules = read_rules
