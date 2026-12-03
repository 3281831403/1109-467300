"""Core value objects for the bookmark acceptance ledger."""

from __future__ import annotations

import dataclasses
import enum
from dataclasses import dataclass

#: Logical database identifiers used by the parallel graph mapping flow.
#: 甲 (Jia) is the source database holding node P's cleaning confirmation and
#: the parallel R branch; 乙 (Yi) holds the derived relationship imports Q/W.
DATABASE_JIA = "jia"
DATABASE_YI = "yi"

DATABASE_LABELS: dict[str, str] = {
    DATABASE_JIA: "库甲",
    DATABASE_YI: "库乙",
}

#: Stable display order for reports.  This orders database *columns* only; it
#: is never used to choose or merge opaque bookmark tokens.
DATABASE_ORDER: tuple[str, ...] = (DATABASE_JIA, DATABASE_YI)


class SelectionRole(str, enum.Enum):
    """Why a bookmark appears on an acceptance read list."""

    #: A bookmark produced by a declared dependency task's committed attempt
    #: (resolved from flow declarations + commit evidence).
    DECLARED_DEPENDENCY = "declared_dependency"
    #: A causal input the task's own transaction actually received and used
    #: (captured from the driver call at commit time, frozen in the record).
    OBSERVED_INPUT = "observed_input"
    #: The bookmark this task's successful commit issued (its own output).
    COMMITTED_OUTPUT = "committed_output"


class CommitStatus(str, enum.Enum):
    """Lifecycle status of a write attempt.

    Only ``COMMITTED`` attempts may back a success log entry or receipt and
    contribute bookmarks to acceptance lists.
    """

    COMMITTED = "committed"
    STARTED = "started"
    ROLLED_BACK = "rolled_back"
    #: The driver saw a new bookmark but the archive has not yet obtained
    #: durable commit confirmation (e.g. result callback lost / unconfirmed).
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True, order=True)
class DbBookmark:
    """An opaque bookmark token scoped to the database that issued it.

    The token itself is opaque to the archive: its meaning and ordering are
    defined by the issuing database.  Cross-database causality is tracked via
    the ``database`` provenance, never by string comparison.
    """

    database: str
    token: str

    @property
    def raw(self) -> str:
        """The raw bookmark string handed to / returned by the driver."""

        return self.token

    def to_dict(self) -> dict[str, str]:
        return {
            "database": self.database,
            "token": self.token,
            "raw": self.raw,
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> DbBookmark:
        return cls(database=data["database"], token=data["token"])

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"{DATABASE_LABELS.get(self.database, self.database)}:{self.token}"
        )


@dataclass(frozen=True)
class SelectionEntry:
    """One row of a per-acceptance minimal bookmark read list."""

    bookmark: DbBookmark
    role: str
    task_id: str | None = None
    attempt_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "bookmark": self.bookmark.to_dict(),
            "role": self.role,
            "task_id": self.task_id,
            "attempt_id": self.attempt_id,
        }


@dataclass(frozen=True)
class CompactionRecord:
    """Audit record of a proof-backed bookmark compression."""

    proof_id: str
    database: str
    merged_tokens: tuple[str, ...]
    representative: str
    canonical_source: str

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class BookmarkSelection:
    """The minimal, separately-checkable bookmark list for one acceptance."""

    subject_id: str
    entries: tuple[SelectionEntry, ...]
    compactions: tuple[CompactionRecord, ...] = ()

    def raw_values(self) -> tuple[str, ...]:
        """Raw bookmark strings in evidence/declaration order.

        Order is deterministic (declaration order then commit evidence order)
        and is *not* lexicographic.  Driver consumers treat the collection as
        a set; the order here only keeps reports and replays stable.
        """

        seen: set[str] = set()
        values: list[str] = []
        for entry in self.entries:
            raw = entry.bookmark.raw
            if raw not in seen:
                seen.add(raw)
                values.append(raw)
        return tuple(values)

    def by_database(self) -> dict[str, list[SelectionEntry]]:
        grouped: dict[str, list[SelectionEntry]] = {}
        for entry in self.entries:
            grouped.setdefault(entry.bookmark.database, []).append(entry)
        return grouped

    def database_tokens(self) -> dict[str, list[str]]:
        return {
            database: [entry.bookmark.token for entry in entries]
            for database, entries in self.by_database().items()
        }

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id,
            "raw_values": list(self.raw_values()),
            "by_database": {
                database: [entry.to_dict() for entry in entries]
                for database, entries in self.by_database().items()
            },
            "compactions": [record.to_dict() for record in self.compactions],
        }
