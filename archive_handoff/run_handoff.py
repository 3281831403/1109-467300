"""Replay the handover journals and verify the archive outcomes.

Run with the workspace sources on the path::

    PYTHONPATH="nats-core/src:nats-jetstream/src:nats-key-value/src:." \\
        python -m archive_handoff.run_handoff

The run covers, in order:

1. Continuous replays of all three journals with full audit trails.
2. The breakpoint handoff on the freeze-first journal: checkpoint to a local
   archive, reopen a successor clerk, and prove it reaches the same final
   dispositions as the uninterrupted run.
3. Evidence proofs: frozen originals outliving bucket eviction, the rebuilt
   A row never substituting for revision 30, shared B38 material, and the
   eviction-vs-purge ambiguity when only the bucket is consulted.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from nats.key_value import KeyNotFoundError, KeyValueOp

from archive_handoff.clerk import ArchiveClerk, CaseState, WithholdReason
from archive_handoff.scenarios import JOURNALS


def _print_case(case) -> None:
    print(f"    case {case.approval_id}: {case.state.value:<8} opened@{case.opened_journal_pos} "
          f"sealed@{case.sealed_journal_pos} -> {case.disposition_reason()}")
    for ref, status in case.ref_status.items():
        key, revision = ref
        if status.material is not None:
            print(f"        {key}@{revision}: frozen rev {status.material.revision} "
                  f"value={status.material.value!r} verified@pos {status.verified_journal_pos}")
        else:
            print(f"        {key}@{revision}: pending/missing ({status.note})")
        if status.revoked:
            print(f"            sealing permission revoked: {status.note}")
    for withdrawal in case.withdrawals:
        print(f"        post-seal withdrawal {withdrawal.seal_id}: "
              f"{withdrawal.key}@{withdrawal.original_revision} noticed@pos {withdrawal.noticed_journal_pos}")


def replay(name: str) -> ArchiveClerk:
    bucket, journal = JOURNALS[name]()
    clerk = ArchiveClerk(bucket, journal)
    clerk.run()
    print(f"\n=== journal: {name} ({len(journal)} events) ===")
    for line in clerk.audit_trail:
        print("  " + line)
    print("  -- final dispositions --")
    for case in clerk.cases().values():
        _print_case(case)
    return clerk


def assert_continuous_expectations() -> dict[str, ArchiveClerk]:
    clerks = {}

    freeze = replay("freeze-first")
    case_41 = freeze.get_case("41")
    case_46 = freeze.get_case("46")
    assert case_41.state is CaseState.SEALED
    assert case_41.sealed_journal_pos == 6
    assert len(case_41.withdrawals) == 1 and case_41.withdrawals[0].seal_id == "SP-1"
    assert case_46.state is CaseState.WITHHELD
    assert case_46.withhold_reasons[("B", 38)] is WithholdReason.REVOKED
    clerks["freeze-first"] = freeze

    purge_first = replay("purge-before-sealing")
    for approval_id in ("41", "46"):
        case = purge_first.get_case(approval_id)
        assert case.state is CaseState.WITHHELD
        assert case.withhold_reasons[("B", 38)] is WithholdReason.REVOKED
        assert case.ref_status[("A", 30) if approval_id == "41" else ("A", 47)].material is not None
    assert purge_first.get_case("41").sealed_journal_pos is None
    clerks["purge-before-sealing"] = purge_first

    gap = replay("unreadable-gap")
    for approval_id in ("55", "56"):
        case = gap.get_case(approval_id)
        assert case.state is CaseState.WITHHELD
        reasons = set(case.withhold_reasons.values())
        assert reasons == {WithholdReason.MISSING}
    clerks["unreadable-gap"] = gap
    return clerks


def handoff_demo() -> None:
    print("\n=== breakpoint handoff (freeze-first, checkpoint after approval 41 is frozen) ===")
    checkpoint_dir = Path(tempfile.mkdtemp(prefix="archive-handoff-"))
    checkpoint_path = checkpoint_dir / "checkpoint.json"

    bucket, journal = JOURNALS["freeze-first"]()
    first_clerk = ArchiveClerk(bucket, journal)
    first_clerk.run(until_pos=5)
    case_41 = first_clerk.get_case("41")
    assert case_41.state is CaseState.COLLECTED and case_41.all_collected()
    first_clerk.save_checkpoint(str(checkpoint_path))
    print(f"  breakpoint written: processed_pos={first_clerk.processed_pos}, file={checkpoint_path}")

    successor = ArchiveClerk.resume_from_checkpoint(str(checkpoint_path), bucket, journal)
    print("  successor reopened with frozen real revisions; replaying the rest of the original flow")
    successor.run()
    for line in successor.audit_trail[len(first_clerk.audit_trail):]:
        print("  " + line)

    continuous = ArchiveClerk(*JOURNALS["freeze-first"]())
    continuous.run()
    for approval_id, case in successor.cases().items():
        reference = continuous.get_case(approval_id)
        assert case.state is reference.state
        assert case.sealed_journal_pos == reference.sealed_journal_pos
        assert case.disposition_reason() == reference.disposition_reason()
        for ref, status in case.ref_status.items():
            ref_status = reference.ref_status[ref]
            assert status.revoked == ref_status.revoked
            assert status.missing == ref_status.missing
            if status.material:
                assert status.material == ref_status.material
    print("  handoff result matches the uninterrupted run for every case, ref and frozen revision")
    _evidence_proofs(bucket, successor)


def _evidence_proofs(bucket, clerk: ArchiveClerk) -> None:
    print("\n=== evidence proofs ===")
    case_41 = clerk.get_case("41")
    frozen_a = case_41.ref_status[("A", 30)].material
    assert frozen_a is not None and frozen_a.revision == 30

    try:
        bucket.get("A", 30)
        raise AssertionError("revision 30 should no longer be readable")
    except KeyNotFoundError:
        print("  bucket can no longer produce A@30 (evicted after delete + rebuild)")
    rebuilt = bucket.get("A")
    assert rebuilt.revision == 47 and rebuilt.value == frozen_a.value
    print(f"  rebuilt A is byte-identical but carries revision {rebuilt.revision}, not 30")
    assert case_41.ref_status[("A", 30)].material.revision == 30
    print("  sealed case 41 still holds the frozen A@30 original; the rebuilt row never replaced it")

    shared_41 = case_41.ref_status[("B", 38)].material
    shared_46 = clerk.get_case("46").ref_status[("B", 38)].material
    assert shared_41 is not None and shared_41 == shared_46
    print("  approvals 41 and 46 froze identical B@38 material while both could still read it")

    print("  bucket-only view of an unreadable old revision:")
    for probe_bucket, probes in (
        (bucket, (("A", 30),)),
        (JOURNALS["unreadable-gap"]()[0], (("C", 5), ("D", 7))),
    ):
        for key, revision in probes:
            try:
                probe_bucket.read_entry(key, revision)
            except KeyNotFoundError:
                print(f"    read_entry({key!r}, {revision}) -> KeyNotFoundError: eviction vs purge indistinguishable "
                      "from the bucket alone; the clerk keeps a pending gap record and waits for the caller's flow")

    gap_bucket, gap_journal = JOURNALS["unreadable-gap"]()
    gap_clerk = ArchiveClerk(gap_bucket, gap_journal)
    gap_clerk.run()
    note = gap_clerk.get_case("55").ref_status[("C", 5)].note
    assert "cannot tell ordinary history eviction from an evidenced purge" in note
    d_status = gap_clerk.get_case("56").ref_status[("D", 7)]
    assert d_status.missing and not d_status.revoked
    assert gap_bucket.read_entry("D", 8).operation is KeyValueOp.PURGE
    print("  unreadable-gap journal: C@5 eviction and D@7 purge both surface as missing/pending, "
          "never as invented revocations; D's PURGE marker at revision 8 is observable separately")


def main() -> None:
    assert_continuous_expectations()
    handoff_demo()
    print("\nAll assertions passed.")


if __name__ == "__main__":
    main()
