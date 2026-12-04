"""Behaviour suite for GSB1109-PERSONAL-59507.

Runs with the workspace venv pytest (stdlib-only solution):

    .venv/bin/pytest test_migration_relay_59507.py -v

Also runnable directly:

    .venv/bin/python test_migration_relay_59507.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE))

import solution as sol  # noqa: E402


# ---------------------------------------------------------------------------
# Key codec / archive identity
# ---------------------------------------------------------------------------


def test_item_007_decodes_to_integer_7_in_old_archive():
    world = sol.build_default_world()
    assert world.old_archive.key_type is int
    token, key, item = world.old_archive.resolve_wire(sol.item_wire("007"))
    assert token == "007"
    assert key == 7
    assert isinstance(key, int) and not isinstance(key, bool)
    assert item is not None and item.key == 7
    assert world.old_archive.get("007") is None


def test_item_007_stays_raw_text_in_current_archive():
    world = sol.build_default_world()
    assert world.current_archive.key_type is str
    token, key, item = world.current_archive.resolve_wire(sol.item_wire("007"))
    assert token == "007"
    assert key == "007"
    assert isinstance(key, str)
    assert item is not None and item.key == "007"
    assert world.current_archive.get(7) is None


def test_same_display_object_is_borrowed_by_both_archives():
    world = sol.build_default_world()
    old_item = world.old_archive.get(7)
    new_item = world.current_archive.get("007")
    assert old_item.display is new_item.display is world.shared_display
    assert old_item.display.display_id == "DISP-007"


def test_archive_alias_normalization():
    assert sol.normalize_archive("旧档") == sol.OLD_ARCHIVE
    assert sol.normalize_archive("NEW") == sol.CURRENT_ARCHIVE
    assert sol.normalize_archive("legacy") == sol.OLD_ARCHIVE
    with pytest.raises(sol.MigrationError):
        sol.normalize_archive("mars")


def test_invalid_item_wire():
    with pytest.raises(sol.InvalidItemWire):
        sol.parse_item_wire("User:42")
    with pytest.raises(sol.InvalidItemWire):
        sol.parse_item_wire("Item:")


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


def test_cross_archive_signature_verifies_and_binds_relation():
    signer = sol.Signer("unit-secret")
    signature = sol.CrossArchiveSignature.issue(
        signer,
        relation_id="REL-X",
        target_archive=sol.CURRENT_ARCHIVE,
        target_wire="Item:007",
    )
    assert signature.verify(signer) is True
    other_signer = sol.Signer("different-secret")
    assert signature.verify(other_signer) is False

    tampered = sol.replace(signature, target_wire="Item:008")
    assert tampered.verify(signer) is False

    with pytest.raises(sol.SignedRelationError):
        sol.Relation(
            relation_id="REL-OTHER",
            target_wire="Item:007",
            cross_signature=signature,
        )


def test_cursor_roundtrip_and_tamper_detection():
    signer = sol.Signer("cursor-secret")
    payload = sol.CursorPayload(
        version=1,
        batch_id="B",
        manifest_id="MAN-B-abc",
        fingerprint="fp",
        next_index=2,
        relation_ids=("R1", "R2", "R3"),
    )
    token = sol.encode_cursor(payload, signer)
    decoded = sol.decode_cursor(token, signer)
    assert decoded == payload
    with pytest.raises(sol.InvalidCursor):
        sol.decode_cursor(token[:-3] + ("abc" if not token.endswith("abc") else "xyz"), signer)
    with pytest.raises(sol.InvalidCursor):
        sol.decode_cursor(token, sol.Signer("wrong"))


# ---------------------------------------------------------------------------
# Headline scenario: three original relations, interleaved pagination
# ---------------------------------------------------------------------------


@pytest.fixture()
def world():
    return sol.build_default_world()


def test_first_page_is_exactly_relation_one_with_saved_cursor(world):
    connection = world.service.page(world.old_batch, first=1, alias="oldFirst")
    assert [edge.node.relation_id for edge in connection.edges] == ["REL-OLD-01"]
    node = connection.edges[0].node
    assert node.route == sol.ROUTE_ORIGINAL
    assert node.source_archive == sol.OLD_ARCHIVE
    assert node.key == 7 and node.key_kind == "int"
    assert node.status == sol.RESOLVED
    assert node.migration_number == "MIG-OLD-7"
    assert connection.page_info.has_next_page is True
    assert connection.page_info.end_cursor == connection.edges[0].cursor
    assert connection.manifest is not None
    assert connection.manifest.relation_ids == ("REL-OLD-01", "REL-OLD-02", "REL-OLD-03")
    assert connection.manifest.verify(world.signer) is True


def test_alias_change_keeps_same_order_and_cursor(world):
    first_a = world.service.page(world.old_batch, first=1, alias="aliasA")
    first_b = world.service.page(world.old_batch, first=1, alias="aliasB")
    assert first_a.page_info.end_cursor == first_b.page_info.end_cursor
    assert [e.node.relation_id for e in first_a.edges] == [
        e.node.relation_id for e in first_b.edges
    ] == ["REL-OLD-01"]
    # Resuming with the cursor captured under one alias works after "switching".
    resumed = world.service.page(
        world.old_batch, after=first_a.page_info.end_cursor, alias="aliasC"
    )
    assert [e.node.relation_id for e in resumed.edges] == ["REL-OLD-02", "REL-OLD-03"]


def _new_batch_foreign_cursor(world: sol.World) -> str:
    before = world.service.read_all(world.new_batch, page_size=1, alias="newAlias")
    assert [node.relation_id for node in before] == ["REL-NEW-01", "REL-NEW-02"]

    first = world.service.page(world.new_batch, first=1)
    second = world.service.page(world.new_batch, first=1, after=first.page_info.end_cursor)
    assert second.page_info.has_next_page is False
    assert [edge.node.relation_id for edge in second.edges] == ["REL-NEW-02"]

    world.append_current_relation(
        sol.Relation(relation_id="REL-NEW-03", target_wire=sol.item_wire("008"))
    )
    after = world.service.recover_relations(world.new_batch)
    assert [node.relation_id for node in after] == [
        "REL-NEW-01",
        "REL-NEW-02",
        "REL-NEW-03",
    ]
    return second.page_info.end_cursor


def test_new_batch_read_fully_then_append(world):
    _new_batch_foreign_cursor(world)


def test_foreign_batch_cursor_is_mismatch(world):
    foreign_cursor = _new_batch_foreign_cursor(world)
    with pytest.raises(sol.CursorBatchMismatch) as excinfo:
        world.service.page(world.old_batch, after=foreign_cursor)
    message = str(excinfo.value)
    assert "BATCH-NEW-59507" in message
    assert "BATCH-OLD-59507" in message
    assert excinfo.value.cursor_batch == "BATCH-NEW-59507"
    assert excinfo.value.requested_batch == "BATCH-OLD-59507"


def test_resume_with_original_cursor_delivers_second_and_third(world):
    first = world.service.page(world.old_batch, first=1)
    continuation = first.page_info.end_cursor

    # Interleave: read the other batch and append a relation, as in the story.
    world.service.read_all(world.new_batch, page_size=1)
    world.append_current_relation(
        sol.Relation(relation_id="REL-NEW-03", target_wire=sol.item_wire("008"))
    )

    resumed = world.service.page(world.old_batch, after=continuation)
    assert [e.node.relation_id for e in resumed.edges] == [
        "REL-OLD-02",
        "REL-OLD-03",
    ]
    second, third = [edge.node for edge in resumed.edges]

    assert second.route == sol.ROUTE_CROSS_SIGNED
    assert second.signature_valid is True
    assert second.source_archive == sol.CURRENT_ARCHIVE
    assert second.key == "007" and second.key_kind == "str"
    assert second.status == sol.RESOLVED
    assert second.migration_number == "MIG-CURRENT-007"
    assert second.display_id == "DISP-007"

    assert third.route == sol.ROUTE_ORIGINAL
    assert third.source_archive == sol.OLD_ARCHIVE
    assert third.key == 7 and third.key_kind == "int"
    assert third.status == sol.RESOLVED
    assert third.migration_number == "MIG-OLD-7"
    # The third relation shares the first relation's target node but must remain.
    assert third.migration_number == first.edges[0].node.migration_number

    assert resumed.page_info.has_next_page is False


def test_relay_walk_page_size_one_recovers_all_three(world):
    ids: list[str] = []
    after = None
    for _ in range(10):
        page = world.service.page(world.old_batch, first=1, after=after)
        ids.extend(edge.node.relation_id for edge in page.edges)
        if not page.page_info.has_next_page:
            break
        after = page.page_info.end_cursor
    assert ids == ["REL-OLD-01", "REL-OLD-02", "REL-OLD-03"]


def test_full_recovery_keeps_positions_and_order(world):
    views = world.service.recover_relations(world.old_batch)
    assert [(v.relation_id, v.position) for v in views] == [
        ("REL-OLD-01", 0),
        ("REL-OLD-02", 1),
        ("REL-OLD-03", 2),
    ]
    assert [v.source_archive for v in views] == [
        sol.OLD_ARCHIVE,
        sol.CURRENT_ARCHIVE,
        sol.OLD_ARCHIVE,
    ]


def test_connection_serializes_to_relay_shape(world):
    connection = world.service.page(world.old_batch, first=1)
    payload = connection.to_dict()
    assert set(payload) == {"batchId", "alias", "edges", "pageInfo", "manifest"}
    edge = payload["edges"][0]
    assert set(edge) == {"cursor", "node"}
    assert edge["node"]["relationId"] == "REL-OLD-01"
    assert set(payload["pageInfo"]) == {
        "hasPreviousPage",
        "hasNextPage",
        "startCursor",
        "endCursor",
    }


# ---------------------------------------------------------------------------
# Migration ledger / directory rules
# ---------------------------------------------------------------------------


def test_same_old_physical_item_records_one_node(world):
    world.service.recover_relations(world.old_batch)
    ref = sol.ItemRef(sol.OLD_ARCHIVE, 7)
    node_a = world.directory.record_physical_item(ref)
    node_b = world.directory.record_physical_item(ref)
    assert node_a is node_b
    assert node_a.migration_number == "MIG-OLD-7"
    assert len(node_a.members) == 1
    old_nodes = [n for n in world.directory.all_nodes() if n.migration_number == "MIG-OLD-7"]
    assert len(old_nodes) == 1


def test_same_token_without_explicit_merge_gets_distinct_numbers(world):
    world.service.recover_relations(world.old_batch)
    old_node = world.directory.node_for_ref(sol.ItemRef(sol.OLD_ARCHIVE, 7))
    new_node = world.directory.node_for_ref(sol.ItemRef(sol.CURRENT_ARCHIVE, "007"))
    assert old_node is not None and new_node is not None
    assert old_node.migration_number == "MIG-OLD-7"
    assert new_node.migration_number == "MIG-CURRENT-007"
    assert old_node.migration_number != new_node.migration_number


def test_explicit_merge_shares_one_migration_number():
    world = sol.build_merged_world()
    views = world.service.recover_relations(world.old_batch)
    old_node = world.directory.node_for_ref(sol.ItemRef(sol.OLD_ARCHIVE, 7))
    new_node = world.directory.node_for_ref(sol.ItemRef(sol.CURRENT_ARCHIVE, "007"))
    assert old_node is not None and new_node is not None
    assert old_node is new_node
    assert old_node.migration_number == "MIG-0007"
    assert {member.ref_id for member in old_node.members} == {"old:7", "current:007"}
    assert [v.relation_id for v in views] == [
        "REL-OLD-01",
        "REL-OLD-02",
        "REL-OLD-03",
    ]
    assert {v.migration_number for v in views} == {"MIG-0007"}


def test_merge_requires_old_and_current_refs(world):
    with pytest.raises(sol.MigrationError):
        world.directory.declare_merge(
            "MIG-BAD",
            sol.ItemRef(sol.CURRENT_ARCHIVE, "001"),
            sol.ItemRef(sol.CURRENT_ARCHIVE, "002"),
        )


# ---------------------------------------------------------------------------
# Broken-link quarantine
# ---------------------------------------------------------------------------


def test_old_broken_link_with_new_same_number_remains_pending():
    world = sol.build_broken_link_world()
    views = world.service.recover_relations(world.old_batch)
    assert len(views) == 1
    view = views[0]
    assert view.found is False
    assert view.status == sol.PENDING_VERIFICATION
    assert view.migration_number is None
    assert view.same_token_present_in_other_archive is True
    assert view.source_archive == sol.OLD_ARCHIVE
    assert view.key == 999
    numbers = {node.migration_number for node in world.directory.all_nodes()}
    assert "MIG-OLD-999" not in numbers
    assert "MIG-CURRENT-999" not in numbers  # broken relation never books the new item


def test_cross_signed_target_missing_is_also_pending():
    world = sol.build_default_world()
    signature = sol.CrossArchiveSignature.issue(
        world.signer,
        relation_id="REL-MISSING-SIGNED",
        target_archive=sol.CURRENT_ARCHIVE,
        target_wire=sol.item_wire("404"),
    )
    batch = sol.Batch("BATCH-MISSING-SIGNED", sol.OLD_ARCHIVE)
    batch.add_relation(
        sol.Relation(
            relation_id="REL-MISSING-SIGNED",
            target_wire=sol.item_wire("404"),
            cross_signature=signature,
        )
    )
    world.service.register_batch(batch)
    view = world.service.recover_relations(batch)[0]
    assert view.route == sol.ROUTE_CROSS_SIGNED
    assert view.status == sol.PENDING_VERIFICATION
    assert view.found is False
    assert view.source_archive == sol.CURRENT_ARCHIVE


def test_invalid_cross_signature_blocks_routing():
    world = sol.build_default_world()
    bad_signature = sol.CrossArchiveSignature.issue(
        sol.Signer("forged-secret"),
        relation_id="REL-BAD-SIG",
        target_archive=sol.CURRENT_ARCHIVE,
        target_wire=sol.item_wire("007"),
    )
    batch = sol.Batch("BATCH-BAD-SIG", sol.OLD_ARCHIVE)
    batch.add_relation(
        sol.Relation(
            relation_id="REL-BAD-SIG",
            target_wire=sol.item_wire("007"),
            cross_signature=bad_signature,
        )
    )
    world.service.register_batch(batch)
    with pytest.raises(sol.SignedRelationError):
        world.service.recover_relations(batch)


# ---------------------------------------------------------------------------
# End-to-end report + CLI entrypoint
# ---------------------------------------------------------------------------


def test_run_scenario_report_all_passed():
    report = sol.run_scenario()
    assert report["allPassed"] is True
    failed = [check for check in report["checks"] if not check["passed"]]
    assert failed == []
    names = {check["name"] for check in report["checks"]}
    for required in (
        "resume_delivers_second_and_third_relations_in_order",
        "another_batch_continuation_cursor_is_reported_mismatch",
        "graphql_alias_does_not_change_original_order_or_cursor",
        "all_three_original_relations_recoverable_in_original_order",
        "same_old_physical_object_records_only_one_migration_node",
        "old_broken_link_with_new_same_number_stays_pending",
        "explicit_directory_merge_shares_one_migration_number",
    ):
        assert required in names


def test_cli_exits_zero_and_emits_report():
    result = subprocess.run(
        [sys.executable, str(WORKSPACE / "solution.py")],
        cwd=str(WORKSPACE),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "RESULT: ALL CHECKS PASSED" in result.stdout
    assert "JSON_REPORT_BEGIN" in result.stdout
    payload = result.stdout.split("JSON_REPORT_BEGIN", 1)[1].split(
        "JSON_REPORT_END", 1
    )[0]
    report = json.loads(payload)
    assert report["allPassed"] is True


# ---------------------------------------------------------------------------
# Optional real GraphQL adapter (skipped when graphql-core is absent)
# ---------------------------------------------------------------------------


def test_graphql_alias_and_mismatch_adapter():
    pytest.importorskip("graphql")
    world = sol.build_default_world()
    assert sol.graphql_available() is True
    section = sol.graphql_alias_demo(world)
    assert section["aliasSameOrder"] is True, section.get("aliasErrors")
    assert section["mismatchReported"] is True, section.get("mismatch")
    assert section["resumeIds"] == ["REL-OLD-02", "REL-OLD-03"]
    assert section["resumeErrors"] == []


def test_graphql_schema_prints():
    graphql = pytest.importorskip("graphql")
    schema = sol.build_graphql_schema()
    printed = graphql.print_schema(schema)
    assert "migrationBatch" in printed
    assert "RelationNode" in printed


if __name__ == "__main__":
    import inspect

    test_functions = [
        value
        for name, value in sorted(globals().items())
        if name.startswith("test_") and callable(value)
    ]
    failures = 0
    skipped = 0
    for test_function in test_functions:
        if test_function.__name__.startswith("test_graphql") and not sol.graphql_available():
            skipped += 1
            print(f"SKIP {test_function.__name__} (graphql-core unavailable)")
            continue
        try:
            parameters = inspect.signature(test_function).parameters
            if "world" in parameters:
                test_function(sol.build_default_world())
            else:
                test_function()
            print(f"PASS {test_function.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL {test_function.__name__}: {exc!r}")
    total = len(test_functions)
    print(f"\n{total - failures - skipped}/{total} tests passed, {skipped} skipped")
    raise SystemExit(1 if failures else 0)
