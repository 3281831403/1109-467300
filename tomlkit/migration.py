from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Union
from typing import cast

from tomlkit.container import Container
from tomlkit.container import OutOfOrderTableProxy
from tomlkit.exceptions import MigrationError
from tomlkit.items import AbstractTable
from tomlkit.items import AoT
from tomlkit.items import DottedKey
from tomlkit.items import Item
from tomlkit.items import Key
from tomlkit.items import Null
from tomlkit.items import SingleKey
from tomlkit.items import Table
from tomlkit.items import Whitespace


KeyPath = Sequence[str]
"""A sequence of key segments locating a scalar inside a document.

Each element is one key segment, so a quoted key containing a dot (``"a.b"``)
stays a single element instead of being split.
"""

Move = tuple[tuple[str, ...], tuple[str, ...]]
"""One relocation as a ``(source_path, destination_path)`` pair."""

DictNode = Union[Container, Table, OutOfOrderTableProxy]
"""Something that can hold nested key/value pairs."""

_DICT_TYPES = (Container, Table, OutOfOrderTableProxy)


def migrate(
    document: Container,
    moves: Mapping[KeyPath, KeyPath] | Iterable[tuple[KeyPath, KeyPath]],
) -> Container:
    """Move several scalar values to new paths in a single, atomic batch.

    Every value is read from its source before any change is made, so the
    outcome does not depend on the order in which the moves are submitted.
    If any source is missing, two moves target the same path, or a
    destination is blocked by an existing scalar or a table that is not being
    moved away, a :class:`~tomlkit.exceptions.MigrationError` is raised and the
    document is left completely untouched.

    Paths are sequences of key segments; a bare string stands for a single
    segment, which lets a quoted key containing dots be passed as one element.

    :param document: the document to edit in place.
    :param moves: either ``(source, destination)`` pairs or a mapping of
        sources to destinations.
    :return: the same document, updated in place.
    """
    normalized = _normalize_moves(moves)
    sources = [source for source, _ in normalized]
    moved_paths = set(sources)

    _validate_sources(document, sources)
    _validate_unique_targets(normalized)
    for _, destination in normalized:
        _validate_destination(document, destination, moved_paths)

    values: dict[tuple[str, ...], Item] = {
        source: cast(Item, _resolve_path(document, source)) for source in sources
    }
    ordinals = _leaf_ordinals(document)
    had_trailing_newline = document.as_string().endswith("\n")

    _remove_sources(document, sources)
    # Write in the order the sources appeared in the original document, so the
    # rendered result never depends on the order the moves were passed in.
    for source, destination in sorted(normalized, key=lambda move: ordinals[move[0]]):
        _write_value(document, destination, values[source])

    if not had_trailing_newline:
        _strip_trailing_newline(document)

    return document


def _normalize_moves(
    moves: Mapping[KeyPath, KeyPath] | Iterable[tuple[KeyPath, KeyPath]],
) -> list[Move]:
    pairs = list(moves.items()) if isinstance(moves, Mapping) else list(moves)
    normalized = [
        (_coerce_path(source), _coerce_path(target)) for source, target in pairs
    ]
    if not normalized:
        raise MigrationError("No key moves were provided.")
    return normalized


def _coerce_path(path: KeyPath | str) -> tuple[str, ...]:
    try:
        segments: tuple[str, ...] = (path,) if isinstance(path, str) else tuple(path)
    except TypeError:
        raise MigrationError(f"Invalid key path: {path!r}.") from None
    if not segments or any(part == "" for part in segments):
        raise MigrationError(f"Invalid key path: {path!r}.")
    return segments


def _render_path(path: tuple[str, ...]) -> str:
    return ".".join(SingleKey(segment).as_string() for segment in path)


def _is_implicit_super_table(node: DictNode) -> bool:
    if isinstance(node, Table):
        return node._is_super_table is True
    if isinstance(node, OutOfOrderTableProxy):
        return all(table._is_super_table is True for table in node._tables)
    return False


def _node_length(node: DictNode) -> int:
    if isinstance(node, OutOfOrderTableProxy):
        return len(node._internal_container)
    return len(node)


def _node_contains(node: DictNode, segment: str) -> bool:
    return SingleKey(segment) in node


def _node_item(node: DictNode, segment: str) -> Item | OutOfOrderTableProxy:
    key = SingleKey(segment)
    if isinstance(node, OutOfOrderTableProxy):
        return node._internal_container.item(key)
    return node.item(key)


def _resolve_path(
    document: Container, path: tuple[str, ...]
) -> Item | OutOfOrderTableProxy:
    node: object = document
    for segment in path:
        if not isinstance(node, _DICT_TYPES) or not _node_contains(node, segment):
            raise MigrationError(f'Missing source key "{_render_path(path)}".')
        node = _node_item(node, segment)
    return node  # type: ignore[return-value]


def _validate_sources(document: Container, sources: list[tuple[str, ...]]) -> None:
    for source in sources:
        node = _resolve_path(document, source)
        if isinstance(node, (AbstractTable, AoT, OutOfOrderTableProxy)):
            raise MigrationError(
                f'Source "{_render_path(source)}" is not a scalar value.'
            )


def _validate_unique_targets(moves: list[Move]) -> None:
    destinations = [destination for _, destination in moves]
    seen: set[tuple[str, ...]] = set()
    for destination in destinations:
        if destination in seen:
            raise MigrationError(
                f'Multiple moves target "{_render_path(destination)}".'
            )
        seen.add(destination)
    # A scalar written at one target cannot sit above a leaf written at another
    # target: that would require the same path to be both a value and a table.
    for target in destinations:
        for other in destinations:
            if len(other) < len(target) and target[: len(other)] == other:
                raise MigrationError(
                    f'Cannot write "{_render_path(target)}": '
                    f'"{_render_path(other)}" is itself a scalar move target.'
                )


def _validate_destination(
    document: Container,
    destination: tuple[str, ...],
    moved_paths: set[tuple[str, ...]],
) -> None:
    node: object = document
    for depth, segment in enumerate(destination):
        path_so_far = tuple(destination[: depth + 1])
        is_leaf = depth == len(destination) - 1
        if not isinstance(node, _DICT_TYPES) or not _node_contains(node, segment):
            return
        child = _node_item(node, segment)
        if isinstance(child, AoT):
            raise MigrationError(
                f'Cannot write "{_render_path(destination)}": '
                f'"{_render_path(path_so_far)}" is an array of tables.'
            )
        if isinstance(child, (AbstractTable, OutOfOrderTableProxy)):
            if is_leaf:
                _ensure_table_is_moved_away(child, path_so_far, moved_paths)
                return
            node = child
        elif path_so_far in moved_paths:
            return
        else:
            raise MigrationError(
                f'Cannot write "{_render_path(destination)}": '
                f'"{_render_path(path_so_far)}" already holds a scalar.'
            )


def _ensure_table_is_moved_away(
    table: AbstractTable | OutOfOrderTableProxy,
    table_path: tuple[str, ...],
    moved_paths: set[tuple[str, ...]],
) -> None:
    # An inline table or an explicitly declared header table can never give way
    # to a scalar; only an implicit super table can, and only when fully moved.
    if not isinstance(table, _DICT_TYPES) or not _is_implicit_super_table(table):
        raise MigrationError(
            f'Cannot replace "{_render_path(table_path)}": it is an explicit table.'
        )
    blocking = [
        leaf
        for leaf in _collect_leaf_paths(table, table_path)
        if leaf not in moved_paths
    ]
    if blocking:
        raise MigrationError(
            f'Cannot replace "{_render_path(table_path)}": '
            "it still holds keys that are not being moved."
        )


def _collect_leaf_paths(
    node: AbstractTable | OutOfOrderTableProxy, prefix: tuple[str, ...]
) -> list[tuple[str, ...]]:
    if isinstance(node, OutOfOrderTableProxy):
        container = node._internal_container
    else:
        container = node.value
    leaves: list[tuple[str, ...]] = []
    for key, item in container.body:
        if key is None:
            continue
        path = (*prefix, key.key)
        if isinstance(item, (AbstractTable, OutOfOrderTableProxy)):
            leaves.extend(_collect_leaf_paths(item, path))
        else:
            # An AoT or a scalar both count as content that occupies the table.
            leaves.append(path)
    return leaves


def _leaf_ordinals(document: Container) -> dict[tuple[str, ...], int]:
    """The position of every leaf key in document order.

    Used to sort the writes so the rendered output is independent of the order
    in which the caller submitted the moves.
    """
    ordinals: dict[tuple[str, ...], int] = {}

    def visit(node: DictNode, prefix: tuple[str, ...]) -> None:
        if isinstance(node, OutOfOrderTableProxy):
            container = node._internal_container
        elif isinstance(node, Table):
            container = node.value
        else:
            container = node
        for key, item in container.body:
            if key is None:
                continue
            path = (*prefix, key.key)
            if isinstance(item, _DICT_TYPES):
                visit(item, path)
            else:
                ordinals[path] = len(ordinals)

    visit(document, ())
    return ordinals


def _remove_sources(document: Container, sources: list[tuple[str, ...]]) -> None:
    for source in sources:
        parents: list[tuple[DictNode, str]] = []
        node: DictNode = document
        for segment in source:
            parents.append((node, segment))
            node = _node_item(node, segment)  # type: ignore[assignment]
        parent, leaf_segment = parents[-1]
        del parent[SingleKey(leaf_segment)]
        _prune_empty_super_tables(parents)


def _prune_empty_super_tables(
    parents: list[tuple[DictNode, str]],
) -> None:
    for grandparent, segment in reversed(parents[:-1]):
        table = _node_item(grandparent, segment)
        if (
            isinstance(table, _DICT_TYPES)
            and _is_implicit_super_table(table)
            and _node_length(table) == 0
        ):
            del grandparent[SingleKey(segment)]
        else:
            return


def _write_value(
    document: Container, destination: tuple[str, ...], value: Item
) -> None:
    anchor, cut = _find_anchor(document, destination)
    anchor[_build_key(destination[cut:])] = value


def _find_anchor(
    document: Container, destination: tuple[str, ...]
) -> tuple[DictNode, int]:
    chain: list[DictNode] = [document]
    node: DictNode = document
    depth = 0
    while depth < len(destination):
        if not _node_contains(node, destination[depth]):
            break
        child = _node_item(node, destination[depth])
        if not isinstance(child, _DICT_TYPES):
            break
        node = child
        chain.append(child)
        depth += 1

    concrete = [
        (index, candidate)
        for index, candidate in enumerate(chain)
        if isinstance(candidate, Table) and not _is_implicit_super_table(candidate)
    ]
    if concrete:
        return concrete[-1][1], concrete[-1][0]
    if len(chain) > 1:
        return chain[1], 1
    return document, 0


def _build_key(segments: tuple[str, ...]) -> Key:
    keys = [SingleKey(segment) for segment in segments]
    if len(keys) == 1:
        return keys[0]
    return DottedKey(keys)


def _strip_trailing_newline(document: Container) -> None:
    for _, item in reversed(document.body):
        if isinstance(item, Null):
            continue
        if isinstance(item, Whitespace):
            item._s = _remove_final_newline(item._s)
            return
        item.trivia.trail = _remove_final_newline(item.trivia.trail)
        return


def _remove_final_newline(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text
