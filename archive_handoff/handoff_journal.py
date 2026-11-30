"""The raw flow handed to the archive clerk.

The caller supplies two things:

1. A KV bucket that can be read through the package's own KV entry points
   (:class:`~archive_handoff.scripted_kv.ScriptedKV`).
2. An ordered journal of *flow* records: detail rows becoming readable,
   approvals citing exact detail revisions, authoritative seal-purge notices,
   and explicit archive lines.

Journal positions are the real publish order. Stream revisions cited by
approvals are real bucket revisions, not journal positions — the two numbering
schemes are deliberately independent, just as stream sequence and wall-clock
arrival order are in a live deployment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from nats.key_value import KeyValueOp


@dataclass(frozen=True)
class BucketAdvance:
    """Stream sequence gap, standing in for unrelated bucket traffic."""

    count: int
    kind: Literal["advance"] = "advance"


@dataclass(frozen=True)
class DetailRecorded:
    """A detail row landed in the bucket (PUT, DEL marker or PURGE marker)."""

    key: str
    revision: int
    value: bytes
    operation: KeyValueOp
    kind: Literal["detail"] = "detail"


@dataclass(frozen=True)
class ApprovalReceived:
    """An approval sheet citing the exact revisions it was built on."""

    approval_id: str
    refs: tuple[tuple[str, int], ...]
    kind: Literal["approval"] = "approval"


@dataclass(frozen=True)
class SealPurgeReceived:
    """Authoritative withdrawal of the sealing permission for one original row."""

    seal_id: str
    key: str
    original_revision: int
    marker_revision: int
    kind: Literal["seal_purge"] = "seal_purge"


@dataclass(frozen=True)
class ArchiveLine:
    """An explicit sealing cutoff: decide once which cases may be sealed."""

    line_id: str
    kind: Literal["archive_line"] = "archive_line"


JournalEvent = BucketAdvance | DetailRecorded | ApprovalReceived | SealPurgeReceived | ArchiveLine


@dataclass
class Journal:
    """Ordered flow plus a clock so every verification gets a stable timestamp."""

    events: list[JournalEvent]
    base_time: datetime
    name: str = "journal"
    notes: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.events)
