from __future__ import annotations

import pytest

from tomlkit import dumps
from tomlkit import normalize_projection
from tomlkit import parse
from tomlkit.exceptions import ProjectionColumnError
from tomlkit.exceptions import ProjectionConflictError


EXAMPLE = """\
[source.orders]
columns = [
    "d", "d2",

    "m",

    "f",

    "b",

    "a", "a2",

    "e",
]
casts = [
    "identity", "identity", "string", 'decimal'  # f
]

[other]
x = 1
"""

EXPECTED = """\
[source.orders]
columns = [
    "d", "d2",

    "m",

    "b",

    "a", "a2",

    "e",

    "f",
]
casts = [
    "identity", "identity", "string", "identity", "identity", "identity", "identity", 'decimal'  # f
]

[other]
x = 1
"""

LOCKS = ["m"]
DEPENDENCIES = {"a": "b", "e": "a", "f": "m"}


def test_example_projection_is_reordered_and_casts_follow_their_columns() -> None:
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]

    result = normalize_projection(
        doc, "source.orders", locked=LOCKS, dependencies=DEPENDENCIES
    )

    assert result is table
    assert list(table["columns"]) == ["d", "d2", "m", "b", "a", "a2", "e", "f"]
    assert [str(cast) for cast in table["casts"]] == [
        "identity",
        "identity",
        "string",
        "identity",
        "identity",
        "identity",
        "identity",
        "decimal",
    ]
    assert dumps(doc) == EXPECTED


def test_projection_normalization_is_idempotent() -> None:
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]
    table.normalize_projection(locked=LOCKS, dependencies=DEPENDENCIES)
    first = dumps(doc)

    reparsed = parse(first)
    reparsed["source"]["orders"].normalize_projection(
        locked=LOCKS, dependencies=DEPENDENCIES
    )

    assert dumps(reparsed) == first


def test_a_locked_column_conflicting_with_a_dependency_keeps_arrays_unchanged() -> (
    None
):
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]
    before = dumps(doc)

    with pytest.raises(ProjectionConflictError) as error:
        table.normalize_projection(
            locked=LOCKS,
            dependencies={**DEPENDENCIES, "d": "m"},
        )

    assert "d, d2" in str(error.value)
    assert error.value.group == "d, d2"
    assert error.value.column == "m"
    assert error.value.position == 3
    assert dumps(doc) == before


def test_a_missing_column_is_reported_and_nothing_changes() -> None:
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]
    before = dumps(doc)

    with pytest.raises(ProjectionColumnError):
        table.normalize_projection(locked=["missing"])

    assert dumps(doc) == before


def test_a_missing_dependency_is_reported_and_nothing_changes() -> None:
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]
    before = dumps(doc)

    with pytest.raises(ProjectionColumnError):
        table.normalize_projection(dependencies={"a": "missing"})

    assert dumps(doc) == before


def test_more_casts_than_columns_is_rejected_without_changing_the_table() -> None:
    source = """\
[t]
columns = ["a", "b"]
casts = ["identity", "identity", "identity"]
"""
    doc = parse(source)
    before = dumps(doc)

    with pytest.raises(ProjectionColumnError):
        doc["t"].normalize_projection()

    assert dumps(doc) == before


def test_duplicate_columns_are_rejected_without_changing_the_table() -> None:
    source = """\
[t]
columns = ["a", "a"]
casts = ["identity", "identity"]
"""
    doc = parse(source)
    before = dumps(doc)

    with pytest.raises(ProjectionColumnError):
        doc["t"].normalize_projection()

    assert dumps(doc) == before


def test_trailing_implicit_identities_are_omitted_again() -> None:
    source = """\
[t]
columns = [
    "b",

    "a",
]
casts = ["string"]
"""
    doc = parse(source)

    doc["t"].normalize_projection()

    assert dumps(doc["t"]) == """\
columns = [
    "a",

    "b",
]
casts = ["identity", "string"]
"""


def test_group_order_is_lexicographic_by_the_first_column() -> None:
    source = """\
[t]
columns = [
    "z", "z2",

    "b",

    "a", "a2",
]
casts = ["identity"]
"""
    doc = parse(source)

    doc["t"].normalize_projection()

    assert list(doc["t"]["columns"]) == ["a", "a2", "b", "z", "z2"]


def test_a_dependency_cycle_is_reported_and_nothing_changes() -> None:
    source = """\
[t]
columns = [
    "a",

    "b",
]
casts = ["identity"]
"""
    doc = parse(source)
    before = dumps(doc)

    with pytest.raises(ProjectionConflictError):
        doc["t"].normalize_projection(dependencies={"a": "b", "b": "a"})

    assert dumps(doc) == before


def test_a_column_can_be_locked_by_its_position() -> None:
    source = """\
[t]
columns = [
    "b",

    "a",
]
casts = ["identity"]
"""
    doc = parse(source)

    doc["t"].normalize_projection(locked=[1])

    assert list(doc["t"]["columns"]) == ["b", "a"]


def test_inline_tables_are_not_supported() -> None:
    doc = parse('t = {columns = ["a"], casts = ["identity"]}')

    with pytest.raises(ProjectionColumnError):
        normalize_projection(doc["t"])


def test_the_table_method_and_module_function_share_the_behavior() -> None:
    doc = parse(EXAMPLE)
    table = doc["source"]["orders"]

    table.reorder_projection(locked=LOCKS, dependencies=DEPENDENCIES)

    assert list(table["columns"]) == ["d", "d2", "m", "b", "a", "a2", "e", "f"]
