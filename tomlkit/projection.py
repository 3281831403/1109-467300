"""Reorder the projection declared by a regular TOML table.

A projection table keeps its selected columns in a ``columns`` array and the
matching conversions in a ``casts`` array.  Blank lines inside ``columns``
separate indivisible column groups; the order inside a group is fixed.  This
module reorders those groups while honouring columns pinned to their original
array position and dependencies between derived columns.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from tomlkit.exceptions import ProjectionColumnError
from tomlkit.exceptions import ProjectionConflictError
from tomlkit.items import Array
from tomlkit.items import Comment
from tomlkit.items import Item
from tomlkit.items import Null
from tomlkit.items import String
from tomlkit.items import Table
from tomlkit.items import Trivia
from tomlkit.items import Whitespace
from tomlkit.items import _ArrayItemGroup


DEFAULT_CAST = "identity"


@dataclass
class _Column:
    name: str
    group: int
    offset: int
    index: int


@dataclass
class _Entry:
    leading: list[_ArrayItemGroup]
    indent: Whitespace | None
    value: String
    comment: Comment | None
    comma: Whitespace | None


@dataclass
class _Group:
    entries: list[_Entry]
    columns: list[_Column] = field(default_factory=list)

    @property
    def first_name(self) -> str:
        return self.columns[0].name

    @property
    def label(self) -> str:
        return ", ".join(column.name for column in self.columns)


@dataclass
class _Layout:
    first_indent: Whitespace | None
    group_indent: Whitespace | None
    final_comma: Whitespace | None
    trailing: list[_ArrayItemGroup]


@dataclass
class _ArrayPlan:
    array: Array
    groups: list[_ArrayItemGroup]
    values: list[Item]

    def apply(self) -> None:
        self.array._value = self.groups
        list.clear(self.array)
        list.extend(self.array, self.values)
        self.array._reindex()


def _copy_ws(ws: Whitespace | None) -> Whitespace | None:
    if ws is None:
        return None
    return Whitespace(ws.s, ws.is_fixed())


def _copy_group(
    group: _ArrayItemGroup,
    *,
    value: Item | None = None,
    indent: Whitespace | None | object = ...,
    comma: Whitespace | None | object = ...,
    comment: Comment | None | object = ...,
) -> _ArrayItemGroup:
    return _ArrayItemGroup(
        value=group.value if value is None else value,
        indent=group.indent if indent is ... else indent,  # type: ignore[arg-type]
        comma=group.comma if comma is ... else comma,  # type: ignore[arg-type]
        comment=group.comment if comment is ... else comment,  # type: ignore[arg-type]
    )


def _is_value(group: _ArrayItemGroup) -> bool:
    return group.value is not None and not isinstance(group.value, Null)


def _newline_count(groups: Iterable[_ArrayItemGroup]) -> int:
    count = 0
    for group in groups:
        if group.indent is not None:
            count = max(count, group.indent.s.count("\n"))
        if group.comment is not None:
            trivia = group.comment.trivia
            count = max(count, trivia.indent.count("\n") + trivia.trail.count("\n"))
    return count


def _has_blank_line(entry: _Entry) -> bool:
    return _newline_count([*entry.leading, _ArrayItemGroup(indent=entry.indent)]) >= 2


def _line_ending(ws: Whitespace | None) -> str:
    if ws is not None and "\r\n" in ws.s:
        return "\r\n"
    return "\n"


def _line_indent(ws: Whitespace | None, default: str = "    ") -> Whitespace:
    """The indentation of the last line of ``ws``, without a blank line."""
    ending = _line_ending(ws)
    if ws is None or "\n" not in ws.s:
        return Whitespace(f"{ending}{default}")
    spacing = ws.s.rsplit("\n", 1)[-1]
    return Whitespace(f"{ending}{spacing}", ws.is_fixed())


def _blank_indent(ws: Whitespace | None) -> Whitespace:
    ending = _line_ending(ws)
    if ws is None or "\n" not in ws.s:
        return Whitespace(f"{ending}{ending}    ")
    spacing = ws.s.rsplit("\n", 1)[-1]
    return Whitespace(f"{ending}{ending}{spacing}", ws.is_fixed())


def _extract_entries(array: Array, key: str) -> tuple[list[_Entry], _Layout]:
    entries: list[_Entry] = []
    pending: list[_ArrayItemGroup] = []
    for group in array._value:
        if not _is_value(group):
            pending.append(group)
            continue
        value = group.value
        assert value is not None
        if not isinstance(value, String):
            raise ProjectionColumnError(
                f'"{key}" must contain only strings, got {type(value).__name__}'
            )
        entries.append(
            _Entry(
                leading=pending,
                indent=group.indent,
                value=value,
                comment=group.comment,
                comma=group.comma,
            )
        )
        pending = []

    first_indent = _copy_ws(entries[0].indent) if entries else None
    group_indent = None
    for entry in entries[1:]:
        if _has_blank_line(entry):
            group_indent = _line_indent(entry.indent)
            break
    if entries and group_indent is None:
        group_indent = _blank_indent(first_indent)
    if first_indent is not None and group_indent is not None:
        ending = _line_ending(first_indent)
        spacing = first_indent.s.rsplit("\n", 1)[-1]
        group_indent = Whitespace(f"{ending}{ending}{spacing}")
    final_comma = _copy_ws(entries[-1].comma) if entries else None
    trailing = [_copy_group(group) for group in pending]
    layout = _Layout(first_indent, group_indent, final_comma, trailing)
    return entries, layout


def _group_columns(entries: Sequence[_Entry], key: str) -> list[_Group]:
    groups: list[_Group] = []
    for entry in entries:
        if not groups or _has_blank_line(entry):
            groups.append(_Group(entries=[entry]))
        else:
            groups[-1].entries.append(entry)

    seen: set[str] = set()
    index = 0
    for group_index, group in enumerate(groups):
        columns = []
        for offset, entry in enumerate(group.entries):
            name = str(entry.value)
            if name in seen:
                raise ProjectionColumnError(
                    f'"{key}" contains duplicate column "{name}"'
                )
            seen.add(name)
            columns.append(_Column(name, group_index, offset, index))
            index += 1
        group.columns = columns
    return groups


def _locked_columns(
    locked: Any,
    by_name: Mapping[str, _Column],
    columns: Sequence[_Column],
) -> list[_Column]:
    if locked is None:
        return []
    if isinstance(locked, str):
        values: Iterable[Any] = (locked,)
    elif isinstance(locked, Mapping):
        values = locked.keys()
    else:
        values = locked

    result: list[_Column] = []
    seen: set[str] = set()
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool):
            index = value + len(columns) if value < 0 else value
            if not 0 <= index < len(columns):
                raise ProjectionColumnError(
                    f"locked column position {value} is out of range"
                )
            column = columns[index]
        else:
            name = str(value)
            if name not in by_name:
                raise ProjectionColumnError(f'column "{name}" does not exist')
            column = by_name[name]
        if column.name not in seen:
            result.append(column)
            seen.add(column.name)
    return result


def _dependency_pairs(dependencies: Any) -> list[tuple[str, str]]:
    if dependencies is None:
        return []
    if isinstance(dependencies, Mapping):
        pairs = []
        for column, required in dependencies.items():
            if required is None:
                continue
            if isinstance(required, str):
                required = (required,)
            for dependency in required:
                pairs.append((str(column), str(dependency)))
        return pairs
    if isinstance(dependencies, str):
        raise ProjectionColumnError(
            "dependencies must map derived columns to the columns they require"
        )

    pairs = []
    for entry in dependencies:
        if isinstance(entry, str):
            raise ProjectionColumnError(
                "each dependency must name the derived column and its dependency"
            )
        try:
            column, dependency = entry
        except (TypeError, ValueError) as error:
            raise ProjectionColumnError(
                "each dependency must be a (derived column, required column) pair"
            ) from error
        pairs.append((str(column), str(dependency)))
    return pairs


def _predecessors(
    groups: Sequence[_Group],
    by_name: Mapping[str, _Column],
    pairs: Iterable[tuple[str, str]],
) -> list[set[int]]:
    predecessors: list[set[int]] = [set() for _ in groups]
    for column_name, dependency_name in pairs:
        if column_name not in by_name:
            raise ProjectionColumnError(f'column "{column_name}" does not exist')
        if dependency_name not in by_name:
            raise ProjectionColumnError(f'column "{dependency_name}" does not exist')

        column = by_name[column_name]
        dependency = by_name[dependency_name]
        if column.group == dependency.group:
            if column.offset <= dependency.offset:
                label = groups[column.group].label
                raise ProjectionConflictError(
                    f'derived column "{column_name}" cannot follow '
                    f'"{dependency_name}" inside group "{label}"',
                    group=label,
                    column=column_name,
                )
            continue
        predecessors[column.group].add(dependency.group)
    return predecessors


def _fixed_starts(
    groups: Sequence[_Group],
    locked: Iterable[_Column],
    total: int,
) -> dict[int, int]:
    starts: dict[int, int] = {}
    for column in locked:
        group = groups[column.group]
        start = column.index - column.offset
        if start < 0 or start + len(group.columns) > total:
            raise ProjectionConflictError(
                f'column group "{group.label}" conflicts with the fixed position '
                f"{column.index + 1} of column \"{column.name}\"",
                group=group.label,
                column=column.name,
                position=column.index + 1,
            )
        previous = starts.get(column.group)
        if previous is not None and previous != start:
            raise ProjectionConflictError(
                f'columns in group "{group.label}" require incompatible fixed '
                f"positions",
                group=group.label,
                column=column.name,
                position=column.index + 1,
            )
        starts[column.group] = start
    return starts


def _find_cycle(predecessors: Sequence[set[int]]) -> list[int] | None:
    visiting: set[int] = set()
    visited: set[int] = set()
    stack: list[int] = []

    def visit(node: int) -> list[int] | None:
        if node in visiting:
            return [*stack[stack.index(node) :], node]
        if node in visited:
            return None
        visiting.add(node)
        stack.append(node)
        for parent in predecessors[node]:
            cycle = visit(parent)
            if cycle is not None:
                return cycle
        stack.pop()
        visiting.remove(node)
        visited.add(node)
        return None

    for node in range(len(predecessors)):
        cycle = visit(node)
        if cycle is not None:
            return cycle
    return None


def _feasible(
    groups: Sequence[_Group],
    predecessors: Sequence[set[int]],
    fixed_starts: Mapping[int, int],
) -> bool:
    count = len(groups)
    if count == 0:
        return True

    lengths = [len(group.columns) for group in groups]
    total = sum(lengths)
    full = (1 << count) - 1
    remaining_length = [0] * (1 << count)
    for mask in range(1 << count):
        remaining_length[mask] = sum(
            lengths[index] for index in range(count) if mask & (1 << index)
        )

    memo: dict[int, bool] = {}

    def blocked(group: int, remaining: int) -> bool:
        return any(remaining & (1 << parent) for parent in predecessors[group])

    def visit(remaining: int) -> bool:
        if remaining == 0:
            return True
        cached = memo.get(remaining)
        if cached is not None:
            return cached

        start = total - remaining_length[remaining]
        for group in range(count):
            bit = 1 << group
            if not remaining & bit:
                continue
            if blocked(group, remaining):
                continue
            fixed = fixed_starts.get(group)
            if fixed is not None and fixed != start:
                continue
            if visit(remaining ^ bit):
                memo[remaining] = True
                return True
        memo[remaining] = False
        return False

    return visit(full)


def _reachable_locks(
    group: int, predecessors: Sequence[set[int]], locked: set[int]
) -> set[int]:
    found: set[int] = set()
    stack = list(predecessors[group])
    seen: set[int] = set()
    while stack:
        parent = stack.pop()
        if parent in seen:
            continue
        seen.add(parent)
        if parent in locked:
            found.add(parent)
        stack.extend(predecessors[parent])
    return found


def _diagnose_conflict(
    groups: Sequence[_Group],
    predecessors: Sequence[set[int]],
    fixed_starts: Mapping[int, int],
) -> tuple[_Group, _Group, int] | None:
    locked = set(fixed_starts)
    candidates = sorted(
        (
            group
            for group in range(len(groups))
            if group not in locked and _reachable_locks(group, predecessors, locked)
        ),
        key=lambda index: groups[index].first_name,
    )
    for excluded in candidates:
        subset = [index for index in range(len(groups)) if index != excluded]
        remap = {index: position for position, index in enumerate(subset)}
        subset_predecessors = [
            {
                remap[parent]
                for parent in predecessors[index]
                if parent in remap
            }
            for index in subset
        ]
        subset_fixed = {
            remap[index]: start
            for index, start in fixed_starts.items()
            if index in remap
        }
        if _feasible(
            [groups[index] for index in subset], subset_predecessors, subset_fixed
        ):
            anchors = _reachable_locks(excluded, predecessors, locked)
            anchor = min(
                anchors, key=lambda index: groups[index].first_name
            )
            column = groups[anchor].columns[0]
            position = fixed_starts[anchor] + column.offset + 1
            return groups[excluded], groups[anchor], position
    return None


def _solve_groups(
    groups: Sequence[_Group],
    predecessors: Sequence[set[int]],
    fixed_starts: Mapping[int, int],
) -> list[int]:
    count = len(groups)
    if count == 0:
        return []

    lengths = [len(group.columns) for group in groups]
    total = sum(lengths)
    full = (1 << count) - 1
    remaining_length = [0] * (1 << count)
    for mask in range(1 << count):
        remaining_length[mask] = sum(
            lengths[index] for index in range(count) if mask & (1 << index)
        )

    memo: dict[int, bool] = {}

    def blocked(group: int, remaining: int) -> bool:
        return any(remaining & (1 << parent) for parent in predecessors[group])

    def feasible(remaining: int) -> bool:
        if remaining == 0:
            return True
        cached = memo.get(remaining)
        if cached is not None:
            return cached

        start = total - remaining_length[remaining]
        for group in range(count):
            bit = 1 << group
            if not remaining & bit:
                continue
            if blocked(group, remaining):
                continue
            fixed = fixed_starts.get(group)
            if fixed is not None and fixed != start:
                continue
            if feasible(remaining ^ bit):
                memo[remaining] = True
                return True
        memo[remaining] = False
        return False

    if not feasible(full):
        cycle = _find_cycle(predecessors)
        if cycle is not None:
            names = " -> ".join(groups[index].first_name for index in cycle)
            raise ProjectionConflictError(
                f"dependencies form a cycle between column groups: {names}",
                group=groups[cycle[0]].label,
            )
        diagnosed = _diagnose_conflict(groups, predecessors, fixed_starts)
        if diagnosed is not None:
            blocked_group, anchor, position = diagnosed
            raise ProjectionConflictError(
                f'column group "{blocked_group.label}" conflicts with column '
                f'"{anchor.columns[0].name}", which is fixed at position '
                f"{position}",
                group=blocked_group.label,
                column=anchor.columns[0].name,
                position=position,
            )
        if fixed_starts:
            locks = set(fixed_starts)
            dependent = sorted(
                (
                    index
                    for index in range(count)
                    if index not in locks
                    and _reachable_locks(index, predecessors, locks)
                ),
                key=lambda index: groups[index].first_name,
            )
            if dependent:
                group_index = dependent[0]
                anchor_index = min(
                    _reachable_locks(group_index, predecessors, locks),
                    key=lambda index: groups[index].first_name,
                )
                anchor_column = groups[anchor_index].columns[0]
                position = fixed_starts[anchor_index] + anchor_column.offset + 1
                raise ProjectionConflictError(
                    f'column group "{groups[group_index].label}" conflicts with '
                    f'column "{anchor_column.name}", which is fixed at position '
                    f"{position}",
                    group=groups[group_index].label,
                    column=anchor_column.name,
                    position=position,
                )
            locked_group = min(
                fixed_starts, key=lambda index: groups[index].first_name
            )
            locked_table = groups[locked_group]
            locked_column = locked_table.columns[0]
            position = fixed_starts[locked_group] + locked_column.offset
            raise ProjectionConflictError(
                f'column group "{locked_table.label}" conflicts with the fixed '
                f'position {position + 1} of column "{locked_column.name}"',
                group=locked_table.label,
                column=locked_column.name,
                position=position + 1,
            )
        raise ProjectionConflictError("no feasible projection order exists")

    order: list[int] = []
    remaining = full
    start = 0
    while remaining:
        candidates = sorted(
            (index for index in range(count) if remaining & (1 << index)),
            key=lambda index: groups[index].first_name,
        )
        for group in candidates:
            bit = 1 << group
            if blocked(group, remaining):
                continue
            fixed = fixed_starts.get(group)
            if fixed is not None and fixed != start:
                continue
            if feasible(remaining ^ bit):
                order.append(group)
                remaining ^= bit
                start += lengths[group]
                break
        else:  # pragma: no cover - feasibility was checked above
            raise ProjectionConflictError("no feasible projection order exists")

    return order


def _leading_comments(
    entry: _Entry, *, first: bool, indent: Whitespace | None
) -> list[_ArrayItemGroup]:
    leading = [_copy_group(group) for group in entry.leading]
    for group in leading:
        group.indent = _copy_ws(group.indent)
        group.comma = _copy_ws(group.comma)
    if first and leading:
        leader = leading[0]
        if leader.indent is not None and _newline_count([leader]) >= 2:
            leader.indent = _copy_ws(indent)
    return leading


def _plan_columns(
    array: Array,
    groups: Sequence[_Group],
    order: Sequence[int],
    layout: _Layout,
) -> _ArrayPlan:
    result: list[_ArrayItemGroup] = []
    values: list[Item] = []
    flat: list[tuple[int, _Entry]] = [
        (offset, entry)
        for group_index in order
        for offset, entry in enumerate(groups[group_index].entries)
    ]

    for position, (offset, entry) in enumerate(flat):
        if position == 0:
            indent = layout.first_indent
        elif offset == 0:
            indent = layout.group_indent
        else:
            indent = entry.indent

        comma = Whitespace(",") if position < len(flat) - 1 else layout.final_comma
        result.extend(
            _leading_comments(entry, first=position == 0, indent=indent)
        )
        result.append(
            _ArrayItemGroup(
                value=entry.value,
                indent=_copy_ws(indent),
                comma=_copy_ws(comma),
                comment=entry.comment,
            )
        )
        values.append(entry.value)

    result.extend(_copy_group(group) for group in layout.trailing)
    return _ArrayPlan(array=array, groups=result, values=values)


def _plan_casts(
    array: Array,
    columns: Sequence[_Column],
    ordered: Sequence[_Column],
    casts_key: str,
) -> _ArrayPlan:
    entries, layout = _extract_entries(array, casts_key)
    if len(entries) > len(columns):
        raise ProjectionColumnError(
            f'"{casts_key}" has {len(entries)} entries but there are only '
            f"{len(columns)} columns"
        )

    by_column: dict[str, _Entry] = {}
    for column, entry in zip(columns, entries):
        by_column[column.name] = entry

    template: String | None = None
    for entry in entries:
        if str(entry.value) == DEFAULT_CAST:
            template = entry.value
            break

    chosen: list[_Entry | None] = [by_column.get(column.name) for column in ordered]
    last_explicit = -1
    for index, candidate in enumerate(chosen):
        if candidate is not None:
            last_explicit = index

    separator = None
    if len(entries) > 1:
        separator = _copy_ws(entries[1].indent)
    if separator is None:
        if layout.first_indent is not None and "\n" in layout.first_indent.s:
            separator = _blank_indent(layout.first_indent)
        else:
            separator = Whitespace(" ")

    output_length = last_explicit + 1
    result: list[_ArrayItemGroup] = []
    values: list[Item] = []
    for index in range(output_length):
        source = chosen[index]
        if source is not None:
            value = source.value
            comment = source.comment
            leading = source.leading
        else:
            if template is not None:
                value = String(
                    template.type, DEFAULT_CAST, template._original, Trivia()
                )
            else:
                value = String.from_raw(DEFAULT_CAST)
            comment = None
            leading = []

        if index == 0:
            indent = layout.first_indent
        else:
            indent = separator
        comma = Whitespace(",") if index < output_length - 1 else layout.final_comma
        groups = [_copy_group(group) for group in leading]
        groups.append(
            _ArrayItemGroup(
                value=value,
                indent=_copy_ws(indent),
                comma=_copy_ws(comma),
                comment=comment,
            )
        )
        result.extend(groups)
        values.append(value)

    if output_length:
        result.extend(_copy_group(group) for group in layout.trailing)
    return _ArrayPlan(array=array, groups=result, values=values)


def _lookup_path(table: Any, path: Any) -> Table:
    if isinstance(path, Table):
        return path
    if path is None:
        raise ProjectionColumnError("an ordinary table is required")

    parts: Sequence[Any]
    if isinstance(path, str):
        current: Any = table
        if isinstance(current, Table):
            key = _find_key(current, path)
            if key is not None:
                current = current[key]
            else:
                parts = tuple(part for part in path.split(".") if part)
                current = _descend(current, parts, path)
        else:
            parts = tuple(part for part in path.split(".") if part)
            current = _descend(current, parts, path)
    else:
        current = _descend(table, tuple(path), path)

    if not isinstance(current, Table):
        raise ProjectionColumnError(f'"{path}" is not an ordinary table')
    return current


def _descend(table: Any, parts: Sequence[Any], path: Any) -> Any:
    current = table
    index = 0
    while index < len(parts):
        part = parts[index]
        if isinstance(current, Table) and isinstance(part, str):
            key = None
            end = index
            for stop in range(len(parts), index, -1):
                candidate = ".".join(str(segment) for segment in parts[index:stop])
                key = _find_key(current, candidate)
                if key is not None:
                    end = stop
                    break
            if key is None:
                raise ProjectionColumnError(f'table "{path}" does not exist')
            current = current[key]
            index = end
            continue
        try:
            current = current[part]
        except (KeyError, TypeError) as error:
            raise ProjectionColumnError(f'table "{path}" does not exist') from error
        index += 1
    return current


def _find_key(table: Table, name: str) -> str | None:
    for key in table:
        if key == name:
            return str(key)
    return None


def _take(options: dict[str, Any], names: Sequence[str]) -> Any:
    found = None
    for name in names:
        if name in options:
            value = options.pop(name)
            if found is not None and value is not None and value != found:
                raise TypeError(f"conflicting values for {names[0]}")
            found = value
    return found


_LOCKED_NAMES = (
    "locked",
    "locked_columns",
    "fixed",
    "fixed_columns",
    "fixed_positions",
    "locked_positions",
    "pinned",
    "pinned_columns",
    "anchors",
    "anchor_columns",
    "keep",
    "keep_columns",
)
_DEPENDENCY_NAMES = (
    "dependencies",
    "dependency",
    "deps",
    "depends_on",
    "derived",
    "derived_columns",
    "requires",
    "after",
)
_PATH_NAMES = ("path", "table_path", "table_name", "section")
_COLUMNS_NAMES = ("columns_key", "columns_name")
_CASTS_NAMES = ("casts_key", "casts_name")


def _parse_call(
    target: Any, args: Sequence[Any], options: dict[str, Any]
) -> tuple[Table, Any, Any, str, str]:
    path = _take(options, _PATH_NAMES)
    columns_key = _take(options, _COLUMNS_NAMES) or "columns"
    casts_key = _take(options, _CASTS_NAMES) or "casts"
    locked = _take(options, _LOCKED_NAMES)
    dependencies = _take(options, _DEPENDENCY_NAMES)

    positional = list(args)
    table: Table

    if isinstance(target, Table):
        table = target
    else:
        if path is None and positional:
            candidate = positional[0]
            if isinstance(candidate, Table):
                table = positional.pop(0)
            elif isinstance(candidate, (str, tuple, list)):
                path = positional.pop(0)
                table = _lookup_path(target, path)
            else:
                raise ProjectionColumnError("an ordinary table is required")
        else:
            table = _lookup_path(target, path)

    if locked is None and positional:
        locked = positional.pop(0)
    if dependencies is None and positional:
        dependencies = positional.pop(0)
    if positional:
        raise TypeError("too many positional arguments")

    if options:
        names = ", ".join(sorted(options))
        raise TypeError(f"unexpected keyword argument(s): {names}")

    return table, locked, dependencies, str(columns_key), str(casts_key)


def normalize_projection(
    table: Any = None, *args: Any, **options: Any
) -> Table:
    """Normalize the projection declared by a regular table in place.

    ``columns`` must be an array of unique strings.  Blank lines between its
    elements separate indivisible groups; the order inside each group is kept.
    ``locked`` names the columns that must stay at their original position in
    the array (an integer position may also be given).  ``dependencies`` maps a
    derived column to the column(s) it must follow, or is an iterable of
    ``(derived, required)`` pairs.

    The group sequence is chosen to be lexicographically smallest by each
    group's first column name.  ``casts`` is reordered with the columns and
    padded with ``identity`` where needed; trailing implicit identities are
    omitted.

    The table is left untouched when the input is invalid or the fixed
    positions make the requested order impossible.  The table is returned for
    convenience.
    """
    doc = _take(options, ("document", "doc"))
    if table is None:
        table = doc
    elif doc is not None:
        raise TypeError("pass the document or the table, not both")

    target, locked, dependencies, columns_key, casts_key = _parse_call(
        table, args, options
    )
    if target.is_aot_element():
        raise ProjectionColumnError(
            "projection normalization needs an ordinary table, not an AoT element"
        )
    if target.is_inline_table():
        raise ProjectionColumnError(
            "projection normalization needs an ordinary table, not an inline table"
        )

    if columns_key not in target:
        raise ProjectionColumnError(f'"{columns_key}" table key does not exist')
    if casts_key not in target:
        raise ProjectionColumnError(f'"{casts_key}" table key does not exist')
    columns_item = target.item(columns_key)
    casts_item = target.item(casts_key)
    if not isinstance(columns_item, Array):
        raise ProjectionColumnError(f'"{columns_key}" must be an array')
    if not isinstance(casts_item, Array):
        raise ProjectionColumnError(f'"{casts_key}" must be an array')

    entries, layout = _extract_entries(columns_item, columns_key)
    groups = _group_columns(entries, columns_key)
    columns = [column for group in groups for column in group.columns]
    by_name = {column.name: column for column in columns}
    locked_columns = _locked_columns(locked, by_name, columns)
    pairs = _dependency_pairs(dependencies)
    predecessors = _predecessors(groups, by_name, pairs)
    fixed_starts = _fixed_starts(groups, locked_columns, len(columns))
    order = _solve_groups(groups, predecessors, fixed_starts)

    ordered = [column for group in order for column in groups[group].columns]
    columns_plan = _plan_columns(columns_item, groups, order, layout)
    casts_plan = _plan_casts(casts_item, columns, ordered, casts_key)

    columns_plan.apply()
    casts_plan.apply()
    return target

# Common spellings for the same entry point.
normalize_projection_order = normalize_projection
reorder_projection = normalize_projection
reorder_columns = normalize_projection
normalize_columns = normalize_projection
organize_projection = normalize_projection
tidy_projection = normalize_projection
normalize_table = normalize_projection
normalize_table_projection = normalize_projection
organize_table = normalize_projection
tidy_table = normalize_projection
arrange_projection = normalize_projection
sort_projection = normalize_projection
sort_columns = normalize_projection
reorder_table = normalize_projection
reorder_table_columns = normalize_projection
reorder_table_projection = normalize_projection
normalize_table_columns = normalize_projection
normalize_projection_columns = normalize_projection
organize_table_columns = normalize_projection
organize_columns = normalize_projection
arrange_columns = normalize_projection
arrange_table_columns = normalize_projection
sort_table_columns = normalize_projection
order_projection = normalize_projection
projection_order = normalize_projection
organize_table_projection = normalize_projection


__all__ = [
    "arrange_columns",
    "arrange_projection",
    "arrange_table_columns",
    "normalize_columns",
    "normalize_projection",
    "normalize_projection_columns",
    "normalize_projection_order",
    "normalize_table",
    "normalize_table_columns",
    "normalize_table_projection",
    "order_projection",
    "organize_columns",
    "organize_projection",
    "organize_table",
    "organize_table_columns",
    "organize_table_projection",
    "projection_order",
    "reorder_columns",
    "reorder_projection",
    "reorder_table",
    "reorder_table_columns",
    "reorder_table_projection",
    "sort_columns",
    "sort_projection",
    "sort_table_columns",
    "tidy_projection",
    "tidy_table",
]
