"""The three handover journals replayed in this exercise.

Stream revisions are engineered so the cited numbers match the story:
detail row A lands on revision 30, B on 38, the B purge marker on 48, and the
final sealing cutoff is archive line 50. Approval sheet ids (``"41"``,
``"46"``) belong to the caller's flow numbering, not to bucket revisions — the
two spaces are kept separate on purpose.
"""

from __future__ import annotations

from datetime import datetime, timezone

from nats.key_value import KeyValueOp

from archive_handoff.handoff_journal import (
    ApprovalReceived,
    ArchiveLine,
    BucketAdvance,
    DetailRecorded,
    Journal,
    SealPurgeReceived,
)
from archive_handoff.scripted_kv import ScriptedKV

BASE_TIME = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)

A_ORIGINAL = b"detail-A-original"
A_REBUILT = b"detail-A-original"
B_VALUE = b"detail-B-38"


def build_main_bucket() -> ScriptedKV:
    """Bucket with history depth 2, so a third revision per key evicts the oldest."""
    return ScriptedKV("quality", history=2)


def journal_freeze_first() -> tuple[ScriptedKV, Journal]:
    """Case 41 is sealed at an early line; the B purge only arrives afterwards."""
    bucket = build_main_bucket()
    events = [
        BucketAdvance(count=29),
        DetailRecorded("A", 30, A_ORIGINAL, KeyValueOp.PUT),
        BucketAdvance(count=7),
        DetailRecorded("B", 38, B_VALUE, KeyValueOp.PUT),
        BucketAdvance(count=2),
        ApprovalReceived("41", (("A", 30), ("B", 38))),
        ArchiveLine("L-early-41"),
        BucketAdvance(count=5),
        DetailRecorded("A", 46, b"", KeyValueOp.DELETE),
        DetailRecorded("A", 47, A_REBUILT, KeyValueOp.PUT),
        ApprovalReceived("46", (("B", 38), ("A", 47))),
        SealPurgeReceived("SP-1", "B", 38, 48),
        ArchiveLine("L-50"),
    ]
    return bucket, Journal(events, BASE_TIME, name="freeze-first")


def journal_purge_before_sealing() -> tuple[ScriptedKV, Journal]:
    """Both approvals are collected, but the B purge is known before any sealing."""
    bucket = build_main_bucket()
    events = [
        BucketAdvance(count=29),
        DetailRecorded("A", 30, A_ORIGINAL, KeyValueOp.PUT),
        BucketAdvance(count=7),
        DetailRecorded("B", 38, B_VALUE, KeyValueOp.PUT),
        BucketAdvance(count=2),
        ApprovalReceived("41", (("A", 30), ("B", 38))),
        BucketAdvance(count=5),
        DetailRecorded("A", 46, b"", KeyValueOp.DELETE),
        DetailRecorded("A", 47, A_REBUILT, KeyValueOp.PUT),
        ApprovalReceived("46", (("B", 38), ("A", 47))),
        SealPurgeReceived("SP-1", "B", 38, 48),
        ArchiveLine("L-50"),
    ]
    return bucket, Journal(events, BASE_TIME, name="purge-before-sealing")


def journal_unreadable_gap() -> tuple[ScriptedKV, Journal]:
    """Old rows vanish without a seal-purge notice: gaps must stay pending, not guessed."""
    bucket = ScriptedKV("quality", history=1)
    events = [
        BucketAdvance(count=4),
        DetailRecorded("C", 5, b"detail-C-v1", KeyValueOp.PUT),
        DetailRecorded("C", 6, b"detail-C-v2", KeyValueOp.PUT),
        ApprovalReceived("55", (("C", 5),)),
        DetailRecorded("D", 7, b"detail-D-7", KeyValueOp.PUT),
        DetailRecorded("D", 8, b"", KeyValueOp.PURGE),
        ApprovalReceived("56", (("D", 7),)),
        ArchiveLine("L-60"),
    ]
    return bucket, Journal(events, BASE_TIME, name="unreadable-gap")


JOURNALS = {
    "freeze-first": journal_freeze_first,
    "purge-before-sealing": journal_purge_before_sealing,
    "unreadable-gap": journal_unreadable_gap,
}
