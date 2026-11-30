"""Tests for the scripted KV semantics and the evidence-vault clerk."""

from __future__ import annotations

from datetime import datetime

import pytest
from nats.key_value import KeyValueOp, KeyNotFoundError

from archive_handoff.clerk import ArchiveClerk, CaseState, FrozenMaterial, WithholdReason
from archive_handoff.handoff_journal import (
    ApprovalReceived,
    ArchiveLine,
    DetailRecorded,
    Journal,
    SealPurgeReceived,
)
from archive_handoff.scenarios import (
    BASE_TIME,
    JOURNALS,
    journal_freeze_first,
    journal_purge_before_sealing,
    journal_unreadable_gap,
)
from archive_handoff.scripted_kv import ScriptedKV, utc_clock


def _at(pos: int) -> datetime:
    return utc_clock(BASE_TIME, pos)


class TestScriptedKVSemantics:
    """The scripted bucket must behave like the real KV bucket for reads."""

    def test_put_and_get_by_revision(self) -> None:
        bucket = ScriptedKV("t", history=5)
        first = bucket.put("k", b"v1", now=_at(0))
        second = bucket.put("k", b"v2", now=_at(1))

        assert (first, second) == (1, 2)
        assert bucket.get("k", 1).value == b"v1"
        assert bucket.get("k", 2).value == b"v2"
        assert bucket.get("k").revision == 2
        assert bucket.get("k", 1).operation is KeyValueOp.PUT

    def test_history_depth_evicts_old_revisions(self) -> None:
        bucket = ScriptedKV("t", history=2)
        bucket.put("k", b"v1", now=_at(0))
        bucket.put("k", b"v2", now=_at(1))
        bucket.put("k", b"v3", now=_at(2))

        with pytest.raises(KeyNotFoundError):
            bucket.get("k", 1)
        assert bucket.get("k", 2).value == b"v2"
        assert bucket.get("k").value == b"v3"

    def test_purge_removes_history_and_leaves_marker(self) -> None:
        bucket = ScriptedKV("t", history=5)
        bucket.put("k", b"v1", now=_at(0))
        bucket.put("k", b"v2", now=_at(1))
        marker = bucket.purge("k", now=_at(2))

        assert bucket.read_entry("k", marker).operation is KeyValueOp.PURGE
        with pytest.raises(KeyNotFoundError):
            bucket.get("k")
        for revision in (1, 2):
            with pytest.raises(KeyNotFoundError):
                bucket.get("k", revision)

    def test_delete_marker_hidden_from_public_get_visible_internally(self) -> None:
        bucket = ScriptedKV("t", history=5)
        put_revision = bucket.put("k", b"v1", now=_at(0))
        marker = bucket.delete("k", now=_at(1))

        with pytest.raises(KeyNotFoundError):
            bucket.get("k")
        marker_entry = bucket.read_entry("k", marker)
        assert marker_entry.operation is KeyValueOp.DELETE
        assert bucket.read_entry("k", put_revision).operation is KeyValueOp.PUT

    def test_revision_of_another_subject_is_not_returned(self) -> None:
        bucket = ScriptedKV("t", history=5)
        bucket.put("a", b"x", now=_at(0))
        bucket.put("b", b"y", now=_at(1))

        with pytest.raises(KeyNotFoundError):
            bucket.read_entry("a", 2)

    def test_rebuilt_row_takes_a_new_revision(self) -> None:
        bucket = ScriptedKV("t", history=2)
        original = bucket.put("a", b"same-bytes", now=_at(0))
        bucket.delete("a", now=_at(1))
        rebuilt = bucket.put("a", b"same-bytes", now=_at(2))

        assert rebuilt != original
        with pytest.raises(KeyNotFoundError):
            bucket.get("a", original)
        assert bucket.get("a").revision == rebuilt

    def test_frozen_material_rejects_byte_identical_rebuilt_row(self) -> None:
        bucket = ScriptedKV("t", history=2)
        original_revision = bucket.put("a", b"same-bytes", now=_at(0))
        original_entry = bucket.get("a", original_revision)
        frozen = FrozenMaterial.from_entry(original_entry, _at(0), 0)
        assert frozen.matches_entry(original_entry)

        bucket.delete("a", now=_at(1))
        rebuilt_revision = bucket.put("a", b"same-bytes", now=_at(2))

        assert not frozen.matches_entry(bucket.get("a", rebuilt_revision))
        assert frozen.revision == original_revision


class TestFreezeFirstJournal:
    def test_sealed_41_keeps_evidence_and_records_later_withdrawal(self) -> None:
        clerk = ArchiveClerk(*journal_freeze_first())
        clerk.run()

        case_41 = clerk.get_case("41")
        assert case_41.state is CaseState.SEALED
        assert case_41.sealed_journal_pos == 6
        assert case_41.ref_status[("A", 30)].material.revision == 30
        assert case_41.ref_status[("B", 38)].material.revision == 38
        assert len(case_41.withdrawals) == 1
        withdrawal = case_41.withdrawals[0]
        assert (withdrawal.seal_id, withdrawal.original_revision) == ("SP-1", 38)
        assert withdrawal.noticed_journal_pos == 11
        assert "later_purged" in case_41.disposition_reason()

    def test_case_46_withheld_after_purge_but_holds_frozen_material(self) -> None:
        clerk = ArchiveClerk(*journal_freeze_first())
        clerk.run()

        case_46 = clerk.get_case("46")
        assert case_46.state is CaseState.WITHHELD
        assert case_46.withhold_reasons[("B", 38)] is WithholdReason.REVOKED
        assert case_46.ref_status[("B", 38)].material is not None
        assert case_46.ref_status[("A", 47)].material.revision == 47

    def test_rebuilt_a_never_replaces_frozen_revision_30(self) -> None:
        bucket, journal = journal_freeze_first()
        clerk = ArchiveClerk(bucket, journal)
        clerk.run()

        frozen = clerk.get_case("41").ref_status[("A", 30)].material
        with pytest.raises(KeyNotFoundError):
            bucket.get("A", 30)
        rebuilt = bucket.get("A")
        assert rebuilt.revision == 47 and rebuilt.value == frozen.value
        assert frozen.revision == 30

    def test_approvals_share_identical_b38_material(self) -> None:
        clerk = ArchiveClerk(*journal_freeze_first())
        clerk.run()

        material_41 = clerk.get_case("41").ref_status[("B", 38)].material
        material_46 = clerk.get_case("46").ref_status[("B", 38)].material
        assert material_41 == material_46
        assert material_41 is not material_46


class TestPurgeBeforeSealingJournal:
    @pytest.mark.parametrize("approval_id", ["41", "46"])
    def test_both_approvals_withheld_when_purge_known_before_line(self, approval_id: str) -> None:
        clerk = ArchiveClerk(*journal_purge_before_sealing())
        clerk.run()

        case = clerk.get_case(approval_id)
        assert case.state is CaseState.WITHHELD
        assert case.sealed_journal_pos is None
        assert case.withhold_reasons[("B", 38)] is WithholdReason.REVOKED
        assert case.withdrawals == []

    def test_contrast_with_freeze_first_timing(self) -> None:
        early = ArchiveClerk(*journal_freeze_first())
        early.run()
        late = ArchiveClerk(*journal_purge_before_sealing())
        late.run()

        assert early.get_case("41").state is CaseState.SEALED
        assert late.get_case("41").state is CaseState.WITHHELD


class TestUnreadableGapJournal:
    @pytest.mark.parametrize("approval_id,ref", [("55", ("C", 5)), ("56", ("D", 7))])
    def test_gaps_stay_pending_without_invented_revocation(self, approval_id: str, ref: tuple[str, int]) -> None:
        bucket, journal = journal_unreadable_gap()
        clerk = ArchiveClerk(bucket, journal)
        clerk.run()

        case = clerk.get_case(approval_id)
        status = case.ref_status[ref]
        assert case.state is CaseState.WITHHELD
        assert case.withhold_reasons[ref] is WithholdReason.MISSING
        assert status.missing and not status.revoked
        assert "cannot tell ordinary history eviction from an evidenced purge" in status.note

    def test_purge_marker_is_separately_observable(self) -> None:
        bucket, journal = journal_unreadable_gap()
        ArchiveClerk(bucket, journal).run()

        assert bucket.read_entry("D", 8).operation is KeyValueOp.PURGE


class TestCheckpointHandover:
    def test_resume_reaches_identical_final_state(self, tmp_path) -> None:
        bucket, journal = journal_freeze_first()
        first = ArchiveClerk(bucket, journal)
        first.run(until_pos=5)
        assert first.get_case("41").state is CaseState.COLLECTED

        checkpoint = tmp_path / "checkpoint.json"
        first.save_checkpoint(str(checkpoint))

        successor = ArchiveClerk.resume_from_checkpoint(str(checkpoint), bucket, journal)
        successor.run()

        continuous = ArchiveClerk(*journal_freeze_first())
        continuous.run()

        assert successor.processed_pos == continuous.processed_pos
        for approval_id, case in successor.cases().items():
            reference = continuous.get_case(approval_id)
            assert case.state is reference.state
            assert case.sealed_journal_pos == reference.sealed_journal_pos
            assert case.disposition_reason() == reference.disposition_reason()
            for ref, status in case.ref_status.items():
                assert status.material == reference.ref_status[ref].material
                assert status.revoked == reference.ref_status[ref].revoked
                assert status.missing == reference.ref_status[ref].missing

    def test_checkpoint_holds_real_frozen_revision_without_bucket_reread(self, tmp_path) -> None:
        bucket, journal = journal_freeze_first()
        first = ArchiveClerk(bucket, journal)
        first.run(until_pos=5)
        checkpoint = tmp_path / "checkpoint.json"
        first.save_checkpoint(str(checkpoint))

        import json

        payload = json.loads(checkpoint.read_text())
        raw_material = payload["cases"]["41"]["ref_status"]["A@30"]["material"]
        assert raw_material["revision"] == 30
        assert payload["processed_pos"] == 5
        assert raw_material["captured_journal_pos"] == 5

    def test_successor_seals_from_checkpoint_even_after_bucket_rows_vanish(self, tmp_path) -> None:
        bucket, journal = journal_freeze_first()
        first = ArchiveClerk(bucket, journal)
        first.run(until_pos=5)
        checkpoint = tmp_path / "checkpoint.json"
        first.save_checkpoint(str(checkpoint))

        # Simulate a break long enough for every cited original to leave the bucket.
        bucket.physically_evict("A")
        bucket.physically_evict("B")
        for ref in (("A", 30), ("B", 38)):
            with pytest.raises(KeyNotFoundError):
                bucket.read_entry(*ref)

        successor = ArchiveClerk.resume_from_checkpoint(str(checkpoint), bucket, journal)
        successor.run()

        case_41 = successor.get_case("41")
        assert case_41.state is CaseState.SEALED
        assert case_41.ref_status[("A", 30)].material.revision == 30
        assert case_41.ref_status[("B", 38)].material.revision == 38


class TestDirectClerkRules:
    def test_foreign_key_revision_cannot_satisfy_a_reference(self) -> None:
        bucket = ScriptedKV("quality", history=5)
        bucket.put("A", b"a", now=_at(0))
        bucket.put("B", b"b", now=_at(1))
        journal = Journal(
            [ApprovalReceived("9", (("A", 2),)), ArchiveLine("L")],
            BASE_TIME,
        )
        clerk = ArchiveClerk(bucket, journal)
        clerk.run()

        case = clerk.get_case("9")
        assert case.state is CaseState.WITHHELD
        assert case.withhold_reasons[("A", 2)] is WithholdReason.MISSING

    def test_seal_purge_on_unseen_row_marks_case_revoked(self) -> None:
        bucket = ScriptedKV("quality", history=5)
        bucket.put("A", b"a", now=_at(0))
        journal = Journal(
            [
                ApprovalReceived("9", (("A", 1), ("B", 2))),
                SealPurgeReceived("SP-x", "B", 2, 2),
                ArchiveLine("L"),
            ],
            BASE_TIME,
        )
        clerk = ArchiveClerk(bucket, journal)
        clerk.run()

        case = clerk.get_case("9")
        assert case.state is CaseState.WITHHELD
        assert case.withhold_reasons[("B", 2)] is WithholdReason.REVOKED
        assert case.ref_status[("A", 1)].material is not None
        assert bucket.read_entry("B", 2).operation is KeyValueOp.PURGE

    def test_detail_event_revision_mismatch_is_a_programming_error(self) -> None:
        bucket = ScriptedKV("quality", history=5)
        journal = Journal([DetailRecorded("A", 99, b"a", KeyValueOp.PUT)], BASE_TIME)
        with pytest.raises(AssertionError):
            ArchiveClerk(bucket, journal).run()


def test_all_three_journals_are_registered() -> None:
    assert set(JOURNALS) == {"freeze-first", "purge-before-sealing", "unreadable-gap"}
