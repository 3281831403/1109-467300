"""Tests for the task-scoped bookmark acceptance subsystem (GSB1109-59407).

These tests encode every rule from the task statement with hermetic fakes:
stable commit attempt numbers, flow-declared dependencies, evidence-pinned
acceptance lists, proof-only compaction, idempotent restart replay, refusal
to fabricate receipts for rolled-back writes, and unchanged behaviour of the
stock driver bookmark manager when task filtering is not enabled.
"""

from __future__ import annotations

import json

import pytest

from neo4j._sync.bookmark_manager import Neo4jBookmarkManager
from neo4j.api import BookmarkManager, Bookmarks
from neo4j.archive_bookmarks import (
    AcceptancePlanner,
    CommitLedger,
    CommitReceipt,
    CommitStatus,
    DbBookmark,
    DriverDouble,
    FakeDatabase,
    FlowPlan,
    ProofRegistry,
    TaskDependency,
    TaskScopedBookmarkManager,
    TransactionRolledBack,
    compact_bookmarks,
    stable_attempt_id,
)
from neo4j.archive_bookmarks.ledger import CommitEvidenceMissingError
from neo4j.archive_bookmarks.scenario import run_verification

JIA = "jia"
YI = "yi"


# ---------------------------------------------------------------------------
# Full narrative
# ---------------------------------------------------------------------------


def test_full_verification_scenario_all_checks_pass() -> None:
    result = run_verification(None)

    assert result.all_passed, [
        f"{check.code}: {check.detail}" for check in result.failed_checks()
    ]
    assert len(result.checks) == 24
    codes = {check.code for check in result.checks}
    assert {
        "P1_COMMIT",
        "Q1_SEES_P1",
        "Q_CHECK_EXACT_LIST",
        "Q_CHECK_NO_R1_LEAK",
        "Q1_PINNED_TO_P1",
        "Q2_SWITCH_TO_P2",
        "COMPACTION_PROOF_ONLY",
        "REPLAY_IDEMPOTENT",
        "REPLAY_RECOVER_Q1_P1",
        "REPLAY_W_NO_RECEIPT",
        "REPLAY_P2_DOES_NOT_REWRITE_Q1",
        "LEGACY_UNSCOPED_TASK_MANAGER",
    } <= codes


def test_file_backed_verification_writes_table_and_durable_streams(
    tmp_path,
) -> None:
    result = run_verification(tmp_path)
    report = result.report_dict()

    assert result.all_passed
    json.dumps(report, ensure_ascii=False)  # fully JSON-serializable
    assert (
        tmp_path / "bookmark_table.json"
    ).exists() is False  # script writes it
    assert (tmp_path / "commit_log.jsonl").exists()
    assert (tmp_path / "commit_log.attempts.jsonl").exists()
    assert (tmp_path / "receipts.jsonl").exists()

    log_lines = [
        json.loads(line)
        for line in (tmp_path / "commit_log.jsonl").read_text().splitlines()
    ]
    assert [entry["attempt_id"] for entry in log_lines] == [
        "ATT-P-1",
        "ATT-Q-1",
        "ATT-P-2",
        "ATT-Q-2",
    ]
    q1 = next(entry for entry in log_lines if entry["attempt_id"] == "ATT-Q-1")
    assert q1["task_id"] == "Q"
    assert q1["attempt_no"] == 1
    assert q1["observed"] == [{"database": JIA, "token": "P1", "raw": "P1"}]


def test_repeated_file_backed_runs_are_deterministic(tmp_path) -> None:
    first = run_verification(tmp_path)
    second = run_verification(tmp_path)

    assert first.all_passed and second.all_passed
    log = tmp_path / "commit_log.jsonl"
    assert len(log.read_text().strip().splitlines()) == 4


# ---------------------------------------------------------------------------
# Ledger identity / idempotency / receipts
# ---------------------------------------------------------------------------


def test_stable_attempt_identity_and_resend_is_consumed_once() -> None:
    ledger = CommitLedger()
    assert stable_attempt_id("Q", 1) == "ATT-Q-1"

    record, created = ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "Q1")],
        observed=[DbBookmark(JIA, "P1")],
        receipt_id="RCP-Q-1",
    )
    assert created is True
    assert record.attempt_id == "ATT-Q-1"

    # A resend of the same commit keeps the stable number and must not mutate
    # the original evidence (e.g. it cannot replace observed P1 with P2).
    resent, created_again = ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "EVIL-Q2")],
        observed=[DbBookmark(JIA, "P2")],
        receipt_id="RCP-Q-1",
    )
    assert created_again is False
    assert resent is record
    assert resent.produced == (DbBookmark(YI, "Q1"),)
    assert resent.observed == (DbBookmark(JIA, "P1"),)
    assert len(ledger.commits) == 1
    assert ledger.duplicate_consumptions == 1


def test_receipt_deduplication_by_receipt_id_and_attempt() -> None:
    ledger = CommitLedger()
    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=["P1"],
        receipt_id="RCP-P-1",
    )
    receipt = CommitReceipt(
        receipt_id="RCP-P-1",
        attempt_id="ATT-P-1",
        task_id="P",
        attempt_no=1,
        database=JIA,
        bookmarks=("P1",),
    )
    assert ledger.add_receipt(receipt) is False  # already created with commit
    other = CommitReceipt(
        receipt_id="RCP-P-1-DELIVERY-2",
        attempt_id="ATT-P-1",
        task_id="P",
        attempt_no=1,
        database=JIA,
        bookmarks=("P1",),
    )
    # Same receipt id as a stored one is the dedup key; a new receipt id for
    # the same attempt is accepted as another existing receipt copy.
    assert ledger.add_receipt(other) is True
    assert len(ledger.receipts) == 2
    assert ledger.duplicate_consumptions >= 1


def test_receipt_cannot_be_issued_for_rolled_back_or_unknown_attempt() -> None:
    ledger = CommitLedger()
    ledger.record_attempt(
        task_id="W",
        attempt_no=1,
        database=YI,
        status=CommitStatus.ROLLED_BACK,
        note="started write then revoked",
    )
    with pytest.raises(CommitEvidenceMissingError):
        ledger.issue_receipt("ATT-W-1", "RCP-W-1")
    with pytest.raises(CommitEvidenceMissingError):
        ledger.issue_receipt("ATT-NOPE-9", "RCP-NOPE")
    assert all(receipt.task_id != "W" for receipt in ledger.receipts)


def test_replay_deduplicates_log_and_receipt_streams(tmp_path) -> None:
    log_path = tmp_path / "commit_log.jsonl"
    ledger = CommitLedger(log_path=log_path)
    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "P1")],
    )
    ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "Q1")],
        observed=[DbBookmark(JIA, "P1")],
        receipt_id="RCP-Q-1",
    )
    ledger.record_attempt(
        task_id="W", attempt_no=1, database=YI, status=CommitStatus.ROLLED_BACK
    )
    receipts_path = tmp_path / "receipts.jsonl"
    ledger.export_receipts_jsonl(receipts_path)

    log_entries = [
        json.loads(line) for line in log_path.read_text().splitlines()
    ]
    receipt_entries = [
        json.loads(line) for line in receipts_path.read_text().splitlines()
    ]
    q1_log = next(e for e in log_entries if e["attempt_id"] == "ATT-Q-1")
    q1_rcp = next(e for e in receipt_entries if e["attempt_id"] == "ATT-Q-1")

    restarted = CommitLedger()
    report = restarted.replay(
        log_entries + [q1_log],  # duplicate Q1 log delivery
        receipt_entries + [q1_rcp],  # duplicate Q1 receipt delivery
    )

    assert report.log_entries_seen == 3
    assert report.log_entries_applied == 2
    assert report.log_duplicates_ignored == 1
    assert report.receipts_seen == 2
    assert report.receipts_applied == 1
    assert report.receipts_duplicates_ignored == 1
    assert {c.attempt_id for c in restarted.commits} == {"ATT-P-1", "ATT-Q-1"}

    planner = AcceptancePlanner(restarted)
    recovered = planner.acceptance_for_commit("ATT-Q-1")
    assert recovered.raw_values() == ("P1", "Q1")
    with pytest.raises(CommitEvidenceMissingError):
        restarted.issue_receipt("ATT-W-1", "RCP-W-FAKE")


# ---------------------------------------------------------------------------
# Flow-declared planning and evidence pinning
# ---------------------------------------------------------------------------


def _build_world() -> tuple[FlowPlan, CommitLedger, AcceptancePlanner]:
    flow = FlowPlan()
    flow.declare("P", JIA)
    flow.declare("Q", YI, dependencies=(TaskDependency("P"),))
    flow.declare("R", JIA)
    flow.declare("W", YI, dependencies=(TaskDependency("P"),))

    ledger = CommitLedger()
    planner = AcceptancePlanner(ledger, flow=flow)
    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "P1")],
    )
    ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "Q1")],
        observed=[DbBookmark(JIA, "P1")],
    )
    ledger.record_commit(
        task_id="R",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "R1")],
    )
    return flow, ledger, planner


def test_declared_dependency_resolves_to_committed_evidence_only() -> None:
    flow, ledger, planner = _build_world()

    q_plan = planner.plan_for_task_id("Q", 1)
    assert q_plan.raw_values() == ("P1",)
    assert q_plan.by_database()[JIA][0].role == "declared_dependency"
    assert q_plan.by_database()[JIA][0].attempt_id == "ATT-P-1"

    # R's newer R1 shares the world but is not declared by Q.
    assert "R1" in {c.produced_raw[0] for c in ledger.commits}
    assert all(e.bookmark.token != "R1" for e in q_plan.entries)


def test_missing_committed_dependency_raises_instead_of_guessing() -> None:
    flow = FlowPlan()
    flow.declare("Q", YI, dependencies=(TaskDependency("P"),))
    planner = AcceptancePlanner(CommitLedger(), flow=flow)

    with pytest.raises(Exception, match="P"):
        planner.plan_for_task_id("Q", 1)

    pinned = FlowPlan()
    pinned.declare("Q2", YI, dependencies=(TaskDependency("P", "ATT-P-2"),))
    planner2 = AcceptancePlanner(CommitLedger(), flow=pinned)
    with pytest.raises(Exception, match="ATT-P-2"):
        planner2.plan_for_task_id("Q2", 2)


def test_signed_q1_keeps_p1_after_p_retry_p2_and_q2_pins_p2() -> None:
    flow, ledger, planner = _build_world()

    q1_list = planner.acceptance_for_commit("ATT-Q-1")
    assert q1_list.raw_values() == ("P1", "Q1")

    # P's retry commits a newer P2.
    ledger.record_commit(
        task_id="P",
        attempt_no=2,
        database=JIA,
        produced=[DbBookmark(JIA, "P2")],
    )

    # Re-reading Q1's frozen evidence still yields P1.
    assert planner.acceptance_for_commit("ATT-Q-1").raw_values() == (
        "P1",
        "Q1",
    )

    # A new Q2 explicitly pinned to ATT-P-2 switches.
    q2_task = flow.get("Q")
    q2_plan = planner.plan_task_attempt(
        q2_task, 2, dependencies=(TaskDependency("P", "ATT-P-2"),)
    )
    assert q2_plan.raw_values() == ("P2",)
    ledger.record_commit(
        task_id="Q",
        attempt_no=2,
        database=YI,
        produced=[DbBookmark(YI, "Q2")],
        observed=[DbBookmark(JIA, "P2")],
    )
    q2_list = planner.acceptance_for_commit("ATT-Q-2")
    assert q2_list.raw_values() == ("P2", "Q2")

    # An unpinned new attempt would follow the latest committed P (P2), but
    # that never mutates the signed Q1 list.
    assert planner.plan_task_attempt(flow.get("Q"), 3).raw_values() == ("P2",)
    assert planner.acceptance_for_commit("ATT-Q-1").raw_values() == (
        "P1",
        "Q1",
    )


def test_acceptance_list_groups_sources_and_outputs_per_database() -> None:
    _, _, planner = _build_world()
    selection = planner.acceptance_for_commit("ATT-Q-1")

    assert selection.database_tokens() == {JIA: ["P1"], YI: ["Q1"]}
    roles = {
        (e.bookmark.database, e.bookmark.token): e.role
        for e in selection.entries
    }
    assert roles[(JIA, "P1")] == "observed_input"
    assert roles[(YI, "Q1")] == "committed_output"


# ---------------------------------------------------------------------------
# Proof-backed compaction
# ---------------------------------------------------------------------------


def test_mutual_containment_proof_compacts_to_canonical_not_sorted_string() -> (
    None
):
    registry = ProofRegistry()
    fake_jia = FakeDatabase(JIA)
    proof = fake_jia.prove_mutual_containment(
        registry,
        "bm-0d7c2a",
        "bm-9f3a11",
        "PRF-1",
        canonical_token="bm-9f3a11",
    )
    pair = [DbBookmark(JIA, "bm-0d7c2a"), DbBookmark(JIA, "bm-9f3a11")]

    survivors, records = compact_bookmarks(
        pair, registry, evidence_rank={"bm-0d7c2a": 1, "bm-9f3a11": 2}
    )

    assert sorted(b.token for b in pair)[0] == "bm-0d7c2a"  # lexical trap
    assert [b.token for b in survivors] == ["bm-9f3a11"]
    assert records[0].representative == "bm-9f3a11"
    assert records[0].proof_id == proof.proof_id


def test_without_proof_bookmarks_are_never_compressed() -> None:
    pair = [DbBookmark(JIA, "P1"), DbBookmark(JIA, "P2")]
    survivors, records = compact_bookmarks(pair, ProofRegistry())
    assert [b.token for b in survivors] == ["P1", "P2"]
    assert records == ()


def test_one_way_containment_fact_does_not_authorize_compaction() -> None:
    registry = ProofRegistry()
    FakeDatabase(JIA).record_one_way_containment(
        registry, "P1", "P2", "FACT-1"
    )
    survivors, records = compact_bookmarks(
        [DbBookmark(JIA, "P1"), DbBookmark(JIA, "P2")], registry
    )
    assert [b.token for b in survivors] == ["P1", "P2"]
    assert records == ()
    assert len(registry.mutual_proofs()) == 0


def test_compaction_never_crosses_databases() -> None:
    registry = ProofRegistry()
    FakeDatabase(JIA).prove_mutual_containment(
        registry, "SHARED", "SHARED-ALT", "PRF-JIA"
    )
    bookmarks = [DbBookmark(JIA, "SHARED"), DbBookmark(YI, "SHARED")]
    survivors, records = compact_bookmarks(bookmarks, registry)
    assert len(survivors) == 2
    assert records == ()


# ---------------------------------------------------------------------------
# Manager / driver double contract and backward compatibility
# ---------------------------------------------------------------------------


def test_task_manager_is_driver_bookmark_manager_and_legacy_read_is_global() -> (
    None
):
    ledger = CommitLedger()
    consumer_snapshots: list[set[str]] = []
    manager = TaskScopedBookmarkManager(
        ledger=ledger,
        initial_bookmarks=Bookmarks.from_raw_values(("global-1",)),
        bookmarks_supplier=lambda: Bookmarks.from_raw_values(("supp-1",)),
        bookmarks_consumer=lambda bm: consumer_snapshots.append(
            set(bm.raw_values)
        ),
    )

    assert isinstance(manager, BookmarkManager)
    # No task scope -> stock global semantics incl. supplier.
    assert manager.get_bookmarks() == {"global-1", "supp-1"}

    manager.update_bookmarks(("global-1",), ("global-2",))
    assert manager.get_bookmarks() == {"global-2", "supp-1"}
    assert consumer_snapshots[-1] == {"global-2"}

    # The composed stock manager is the untouched upstream implementation.
    assert isinstance(manager.global_manager, Neo4jBookmarkManager)


def test_scoped_driver_session_receives_only_the_task_plan() -> None:
    flow = FlowPlan()
    flow.declare("P", JIA)
    flow.declare("Q", YI, dependencies=(TaskDependency("P"),))
    ledger = CommitLedger()
    planner = AcceptancePlanner(ledger, flow=flow)
    manager = TaskScopedBookmarkManager(ledger=ledger, planner=planner)
    driver = DriverDouble(
        manager, databases={JIA: FakeDatabase(JIA), YI: FakeDatabase(YI)}
    )

    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "P1")],
    )

    with manager.task_attempt_scope(
        "Q", 1, YI, dependencies=(TaskDependency("P"),)
    ) as scope:
        run = driver.run_write("Q write", YI, new_bookmarks=("Q1",))
        assert scope.wire_bookmarks == ["P1"]

    assert run.wire_set == {"P1"}
    assert run.new_bookmarks == ("Q1",)
    # The shared global manager still performed normal chaining.
    assert manager.global_manager.get_bookmarks() == {"Q1"}


def test_rollback_run_records_error_and_does_not_update_manager() -> None:
    manager = TaskScopedBookmarkManager(ledger=CommitLedger())
    driver = DriverDouble(manager, databases={YI: FakeDatabase(YI)})

    with manager.task_attempt_scope("W", 1, YI):
        with pytest.raises(TransactionRolledBack):
            driver.run_write("W", YI, fail=True)

    assert driver.runs[-1].error == "TransactionRolledBack"
    assert driver.runs[-1].committed is False
    assert manager.global_manager.get_bookmarks() == set()


def test_acceptance_scope_uses_frozen_evidence_even_with_polluted_global() -> (
    None
):
    ledger = CommitLedger()
    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "P1")],
    )
    ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "Q1")],
        observed=[DbBookmark(JIA, "P1")],
    )
    # Shared manager has since accumulated unrelated/newer tokens.
    manager = TaskScopedBookmarkManager(
        ledger=ledger,
        initial_bookmarks=Bookmarks.from_raw_values(("R1", "P2")),
    )
    driver = DriverDouble(
        manager, databases={JIA: FakeDatabase(JIA), YI: FakeDatabase(YI)}
    )

    assert manager.get_bookmarks() == {"R1", "P2"}  # unscoped legacy read

    with manager.acceptance_scope("ATT-Q-1"):
        run = driver.run_read("Q spot check", YI)

    assert run.wire_set == {"P1", "Q1"}
    assert "R1" not in run.wire_set and "P2" not in run.wire_set


def test_stock_bookmark_manager_contract_unchanged() -> None:
    # Direct regression against the upstream implementation used by sessions
    # that never opt into task filtering.
    manager = Neo4jBookmarkManager(
        initial_bookmarks=Bookmarks.from_raw_values(("db1:bm1", "db3:bm1")),
        bookmarks_supplier=lambda: Bookmarks.from_raw_values(("db9:extra",)),
    )
    assert manager.get_bookmarks() == {"db1:bm1", "db3:bm1", "db9:extra"}

    manager.update_bookmarks(("db1:bm1",), ("db1:bm2",))
    assert manager.get_bookmarks() == {"db3:bm1", "db1:bm2", "db9:extra"}


def test_task_manager_is_accepted_by_real_driver_and_session() -> None:
    import neo4j

    manager = TaskScopedBookmarkManager(ledger=CommitLedger())
    driver = neo4j.GraphDatabase.driver(
        "bolt://127.0.0.1:1", bookmark_manager=manager
    )
    try:
        assert driver._default_workspace_config.bookmark_manager is manager
        session = driver.session()
        try:
            # The real session picks up the task-aware manager through the
            # unchanged session configuration path.
            assert session._bookmark_manager is manager
        finally:
            session.close()
    finally:
        driver.close()
