from typing import Any

import pytest

from tomlkit import dumps
from tomlkit import migrate
from tomlkit import parse
from tomlkit.exceptions import MigrationError


COLLECTOR_DOCUMENT = (
    "legacy.timeout = 0x00_FF # 读超时\n"
    "[network.http.metrics]\n"
    "sent = true\n"
    "[audit]\n"
    "keep = true\n"
    "[network]\n"
    "retry = 3 # 重试\n"
    "[old] # 保留\n"
    "limit = 16 # 上限"
)

COLLECTOR_MOVES = [
    (("legacy", "timeout"), ("network", "retry", "request_timeout")),
    (("network", "retry"), ("legacy",)),
    (("old", "limit"), ("network", "http", "chunk_limit")),
]

COLLECTOR_EXPECTED = (
    "legacy = 3 # 重试\n"
    "[network]\n"
    "retry.request_timeout = 0x00_FF # 读超时\n"
    "http.chunk_limit = 16 # 上限\n"
    "[network.http.metrics]\n"
    "sent = true\n"
    "[audit]\n"
    "keep = true\n"
    "[old] # 保留"
)


def test_migrate_batch_moves_scalars_to_new_paths() -> None:
    document = parse(COLLECTOR_DOCUMENT)

    migrate(document, COLLECTOR_MOVES)

    assert dumps(document) == COLLECTOR_EXPECTED

    reread = parse(dumps(document))
    assert reread["network"]["retry"]["request_timeout"] == 255
    assert reread["legacy"] == 3
    assert reread["network"]["http"]["chunk_limit"] == 16
    # Untouched tables keep both their content and their position.
    assert reread["network"]["http"]["metrics"]["sent"] is True
    assert reread["audit"]["keep"] is True
    # The old leaf keys are gone.
    assert reread.unwrap()["old"] == {}


def test_migrate_result_does_not_depend_on_submission_order() -> None:
    import itertools

    outputs = set()
    for ordering in itertools.permutations(COLLECTOR_MOVES):
        document = parse(COLLECTOR_DOCUMENT)
        migrate(document, list(ordering))
        outputs.add(dumps(document))

    assert outputs == {COLLECTOR_EXPECTED}


def test_migrate_accepts_a_mapping_of_moves() -> None:
    document = parse(COLLECTOR_DOCUMENT)

    migrate(document, dict(COLLECTOR_MOVES))

    assert dumps(document) == COLLECTOR_EXPECTED


def test_migrate_treats_quoted_dotted_key_as_one_segment() -> None:
    document = parse('a."b.c" = 1\n')

    migrate(document, [(("a", "b.c"), ("d", "e.f"))])

    assert dumps(document) == 'd."e.f" = 1\n'


def test_migrate_keeps_explicit_empty_table_but_drops_implicit_super_table() -> None:
    document = parse(COLLECTOR_DOCUMENT)

    migrate(document, COLLECTOR_MOVES)

    rendered = dumps(document)
    # The implicit `legacy` super table disappears once its only leaf moves.
    assert "[legacy]" not in rendered
    # The explicitly declared `[old]` header stays in place even when empty.
    assert rendered.endswith("[old] # 保留")
    # There is still no trailing newline.
    assert not rendered.endswith("\n")


def test_migrate_preserves_value_style_and_inline_comments() -> None:
    document = parse(COLLECTOR_DOCUMENT)

    migrate(document, COLLECTOR_MOVES)

    rendered = dumps(document)
    assert "retry.request_timeout = 0x00_FF # 读超时" in rendered
    assert "http.chunk_limit = 16 # 上限" in rendered
    assert "legacy = 3 # 重试" in rendered


def test_migrate_preserves_trailing_newline_when_present() -> None:
    document = parse("a = 1\n[t]\nx = 2\n")

    migrate(document, [(("t", "x"), ("t", "y"))])

    assert dumps(document) == "a = 1\n[t]\ny = 2\n"


def test_migrate_without_trailing_newline_adds_none() -> None:
    document = parse("a = 1\n[t]\nx = 2")

    migrate(document, [(("t", "x"), ("t", "y"))])

    assert dumps(document) == "a = 1\n[t]\ny = 2"
    assert not dumps(document).endswith("\n")


def test_migrate_keeps_crlf_without_final_newline() -> None:
    document = parse("a = 1\r\nb = 2")

    migrate(document, [(("b",), ("c",))])

    assert dumps(document) == "a = 1\r\nc = 2"


def test_migrate_allows_super_table_to_become_scalar_when_fully_moved() -> None:
    document = parse("x.y = 1\na = 2\n")

    migrate(document, [(("x", "y"), ("q",)), (("a",), ("x",))])

    assert dumps(document) == "q = 1\nx = 2\n"


@pytest.mark.parametrize(
    "source,moves,message",
    [
        (
            "legacy.timeout = 1\nlegacy.keep = true\n[network]\nretry = 3\n",
            [
                (("legacy", "timeout"), ("network", "retry", "x")),
                (("network", "retry"), ("legacy",)),
            ],
            "legacy",
        ),
        (
            "[legacy]\ntimeout = 1\n[network]\nretry = 3\n",
            [
                (("legacy", "timeout"), ("network", "retry", "x")),
                (("network", "retry"), ("legacy",)),
            ],
            "legacy",
        ),
        ("a = 1\n", [(("a", "b"), ("c",))], "a.b"),
        ("a = 1\nb = 2\n", [(("a",), ("z",)), (("b",), ("z",))], "z"),
        ("a = 1\nb = 2\n", [(("a",), ("b", "c"))], "b"),
        ("a = 2\n[x]\ny = 1\n", [(("a",), ("x",))], "x"),
        ("x.y = 1\nx.z = 2\na = 3\n", [(("a",), ("x",))], "x"),
        ("[t]\nk = 1\n", [(("t",), ("u",))], "t"),
        ("a = 2\n[[t]]\nk = 1\n", [(("a",), ("t", "m"))], "t"),
    ],
)
def test_migrate_rejects_conflicts_and_missing_keys(
    source: str, moves: list[Any], message: str
) -> None:
    document = parse(source)
    before = dumps(document)

    with pytest.raises(MigrationError) as excinfo:
        migrate(document, moves)

    assert message in str(excinfo.value)
    # A failed batch leaves the document byte-for-byte untouched.
    assert dumps(document) == before


def test_migrate_rejects_empty_batch() -> None:
    with pytest.raises(MigrationError):
        migrate(parse("a = 1\n"), [])


@pytest.mark.parametrize("bad_path", [("", ("a",)), ("a", 123)])
def test_migrate_rejects_invalid_paths(bad_path: tuple[Any, Any]) -> None:
    with pytest.raises(MigrationError):
        migrate(parse("a = 1\n"), [bad_path])


def test_migrate_writes_under_concrete_table_without_new_header() -> None:
    document = parse("[a.b]\nx = 1\n")

    migrate(document, [(("a", "b", "x"), ("a", "b", "c", "d"))])

    assert dumps(document) == "[a.b]\nc.d = 1\n"


def test_migrate_rejects_nested_targets_before_touching_document() -> None:
    document = parse("a = 1\nb = 2\n")
    before = dumps(document)

    with pytest.raises(MigrationError):
        migrate(document, [(("a",), ("x",)), (("b",), ("x", "y"))])

    assert dumps(document) == before


def test_migrate_merges_sibling_targets_under_a_new_prefix() -> None:
    document = parse("a = 1\nb = 2\n")

    migrate(document, [(("a",), ("x", "y")), (("b",), ("x", "z"))])

    assert dumps(document) == "x.y = 1\nx.z = 2\n"
