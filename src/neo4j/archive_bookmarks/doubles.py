"""Local driver doubles for verifying bookmark reception without a server.

``DriverDouble`` reproduces the bookmark call protocol of the real sync
workspace (see ``neo4j/_sync/work/workspace.py``):

1. ``bookmarks = bookmark_manager.get_bookmarks()`` — the collection sent on
   the wire when acquiring the connection / running the transaction;
2. the session keeps ``last_from_bookmark_manager`` (the returned set plus any
   session-initial bookmarks);
3. after a successful commit the driver calls
   ``bookmark_manager.update_bookmarks(previous, new_bookmarks)`` with the
   server-issued new bookmarks;
4. a rolled-back / failed transaction never calls ``update_bookmarks`` with
   new tokens.

Every call is recorded as a :class:`DriverRun`, so the verification table can
show exactly which raw bookmarks each simulated driver session received.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import DATABASE_LABELS


class TransactionRolledBack(RuntimeError):
    """Raised by the double when a scripted write is revoked before commit."""


@dataclass(frozen=True)
class DriverRun:
    run_id: str
    label: str
    database: str
    mode: str
    wire_bookmarks: tuple[str, ...]
    initial_bookmarks: tuple[str, ...]
    new_bookmarks: tuple[str, ...]
    committed: bool
    scope_kind: str | None
    scope_subject: str | None
    error: str | None = None

    @property
    def wire_set(self) -> frozenset[str]:
        return frozenset(self.wire_bookmarks)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "label": self.label,
            "database": self.database,
            "database_label": DATABASE_LABELS.get(
                self.database, self.database
            ),
            "mode": self.mode,
            "wire_bookmarks": list(self.wire_bookmarks),
            "initial_bookmarks": list(self.initial_bookmarks),
            "new_bookmarks": list(self.new_bookmarks),
            "committed": self.committed,
            "scope_kind": self.scope_kind,
            "scope_subject": self.scope_subject,
            "error": self.error,
        }


@dataclass
class FakeDatabase:
    """A scripted database side (库甲 / 库乙) with a proof authority."""

    database: str
    label: str = ""
    received: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    issued_tokens: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = DATABASE_LABELS.get(self.database, self.database)

    def record_received(self, label: str, bookmarks: tuple[str, ...]) -> None:
        self.received.append((label, tuple(bookmarks)))

    def issue(
        self,
        new_bookmarks: tuple[str, ...] | list[str],
    ) -> tuple[str, ...]:
        tokens = tuple(new_bookmarks)
        self.issued_tokens.extend(tokens)
        return tokens

    def prove_mutual_containment(
        self,
        registry,
        left_token: str,
        right_token: str,
        proof_id: str,
        *,
        canonical_token: str | None = None,
        issued_at: str | None = None,
    ):
        from .compaction import MUTUAL_CONTAINMENT, ContainmentProof

        proof = ContainmentProof(
            proof_id=proof_id,
            database=self.database,
            left_token=left_token,
            right_token=right_token,
            issuer=f"db-authority:{self.database}",
            kind=MUTUAL_CONTAINMENT,
            canonical_token=canonical_token,
            issued_at=issued_at,
        )
        registry.add(proof)
        return proof

    def record_one_way_containment(
        self,
        registry,
        left_token: str,
        right_token: str,
        fact_id: str,
    ):
        from .compaction import ONE_WAY_CONTAINMENT, ContainmentProof

        fact = ContainmentProof(
            proof_id=fact_id,
            database=self.database,
            left_token=left_token,
            right_token=right_token,
            issuer=f"db-authority:{self.database}",
            kind=ONE_WAY_CONTAINMENT,
        )
        registry.add(fact)
        return fact


class _BaseDriverDouble:
    def __init__(
        self,
        manager,
        databases: dict[str, FakeDatabase] | None = None,
        *,
        run_id_prefix: str = "DRV",
        run_id_start: int = 0,
    ):
        self.manager = manager
        self.databases = databases or {}
        self.runs: list[DriverRun] = []
        self._counter = run_id_start
        self._run_id_prefix = run_id_prefix

    def database(self, database: str) -> FakeDatabase:
        if database not in self.databases:
            self.databases[database] = FakeDatabase(database)
        return self.databases[database]

    def _next_run_id(self) -> str:
        self._counter += 1
        return f"{self._run_id_prefix}-{self._counter:03d}"

    def _scope_info(self):
        scope = self.manager.current_scope()
        if scope is None:
            return None, None
        subject = scope.attempt_id or (
            f"{scope.task_id}#{scope.attempt_no}"
            if scope.task_id
            else scope.selection.subject_id
        )
        return scope.kind, subject


class DriverDouble(_BaseDriverDouble):
    """Synchronous driver double used by the verification script/tests."""

    def run_write(
        self,
        label: str,
        database: str,
        *,
        new_bookmarks: tuple[str, ...] | list[str] = (),
        fail: bool = False,
        initial_bookmarks: tuple[str, ...] | list[str] = (),
    ) -> DriverRun:
        run_id = self._next_run_id()
        scope_kind, scope_subject = self._scope_info()
        bookmark_set = self.manager.get_bookmarks()
        bmm = tuple(bookmark_set)
        last_from_manager = tuple({*bmm, *tuple(initial_bookmarks)})
        wire = tuple(sorted(bookmark_set))

        db = self.database(database)
        run = DriverRun(
            run_id=run_id,
            label=label,
            database=database,
            mode="write",
            wire_bookmarks=wire,
            initial_bookmarks=tuple(sorted(initial_bookmarks)),
            new_bookmarks=(),
            committed=False,
            scope_kind=scope_kind,
            scope_subject=scope_subject,
        )
        if fail:
            self.runs.append(
                DriverRun(**{**run.__dict__, "error": "TransactionRolledBack"})
            )
            raise TransactionRolledBack(
                f"{label} on {database} was revoked before commit"
            )

        new_tokens = db.issue(new_bookmarks)
        db.record_received(label, bmm)
        # Exactly like the workspace: update with the snapshot used at start.
        self.manager.update_bookmarks(last_from_manager, new_tokens)
        completed = DriverRun(
            **{
                **run.__dict__,
                "new_bookmarks": tuple(sorted(new_tokens)),
                "committed": True,
            }
        )
        self.runs.append(completed)
        return completed

    def run_read(
        self,
        label: str,
        database: str,
        *,
        initial_bookmarks: tuple[str, ...] | list[str] = (),
    ) -> DriverRun:
        run_id = self._next_run_id()
        scope_kind, scope_subject = self._scope_info()
        bookmark_set = self.manager.get_bookmarks()
        wire = tuple(sorted(bookmark_set))
        db = self.database(database)
        db.record_received(label, tuple(bookmark_set))
        run = DriverRun(
            run_id=run_id,
            label=label,
            database=database,
            mode="read",
            wire_bookmarks=wire,
            initial_bookmarks=tuple(sorted(initial_bookmarks)),
            new_bookmarks=(),
            committed=True,
            scope_kind=scope_kind,
            scope_subject=scope_subject,
        )
        self.runs.append(run)
        return run


class AsyncDriverDouble(_BaseDriverDouble):
    """Async mirror of :class:`DriverDouble` for the async manager."""

    async def run_write(
        self,
        label: str,
        database: str,
        *,
        new_bookmarks: tuple[str, ...] | list[str] = (),
        fail: bool = False,
        initial_bookmarks: tuple[str, ...] | list[str] = (),
    ) -> DriverRun:
        run_id = self._next_run_id()
        scope_kind, scope_subject = self._scope_info()
        bookmark_set = await self.manager.get_bookmarks()
        bmm = tuple(bookmark_set)
        last_from_manager = tuple({*bmm, *tuple(initial_bookmarks)})
        wire = tuple(sorted(bookmark_set))

        db = self.database(database)
        run = DriverRun(
            run_id=run_id,
            label=label,
            database=database,
            mode="write",
            wire_bookmarks=wire,
            initial_bookmarks=tuple(sorted(initial_bookmarks)),
            new_bookmarks=(),
            committed=False,
            scope_kind=scope_kind,
            scope_subject=scope_subject,
        )
        if fail:
            self.runs.append(
                DriverRun(**{**run.__dict__, "error": "TransactionRolledBack"})
            )
            raise TransactionRolledBack(
                f"{label} on {database} was revoked before commit"
            )

        new_tokens = db.issue(new_bookmarks)
        db.record_received(label, bmm)
        await self.manager.update_bookmarks(last_from_manager, new_tokens)
        completed = DriverRun(
            **{
                **run.__dict__,
                "new_bookmarks": tuple(sorted(new_tokens)),
                "committed": True,
            }
        )
        self.runs.append(completed)
        return completed

    async def run_read(
        self,
        label: str,
        database: str,
        *,
        initial_bookmarks: tuple[str, ...] | list[str] = (),
    ) -> DriverRun:
        run_id = self._next_run_id()
        scope_kind, scope_subject = self._scope_info()
        bookmark_set = await self.manager.get_bookmarks()
        wire = tuple(sorted(bookmark_set))
        db = self.database(database)
        db.record_received(label, tuple(bookmark_set))
        run = DriverRun(
            run_id=run_id,
            label=label,
            database=database,
            mode="read",
            wire_bookmarks=wire,
            initial_bookmarks=tuple(sorted(initial_bookmarks)),
            new_bookmarks=(),
            committed=True,
            scope_kind=scope_kind,
            scope_subject=scope_subject,
        )
        self.runs.append(run)
        return run
