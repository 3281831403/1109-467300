"""Flow declarations and minimal per-acceptance bookmark planning.

The flow plan is the *only* source of dependency truth: a task declares which
other tasks it waits for.  The planner then resolves those declarations to
bookmarks that have real commit evidence in the ledger.  It never inspects the
bookmark manager's current global set, so unrelated activity sharing a manager
(such as branch R's newer R1) cannot leak into a Q acceptance list.
"""

from __future__ import annotations

from dataclasses import dataclass

from .compaction import ProofRegistry, compact_bookmarks
from .ledger import CommitLedger, stable_attempt_id
from .model import (
    BookmarkSelection,
    DbBookmark,
    SelectionEntry,
    SelectionRole,
)


class DependencyNotCommitted(RuntimeError):
    """A declared dependency has no committed evidence yet."""


@dataclass(frozen=True)
class TaskDependency:
    """One declared wait edge.

    ``attempt_id`` pins the dependency to a specific stable commit attempt
    (e.g. Q2 explicitly depends on P's retry ``ATT-P-2`` carrying P2).  When
    omitted, the dependency resolves to the latest committed attempt of the
    named task at planning time; an already-signed acceptance always keeps the
    exact bookmarks its own commit observed.
    """

    task_id: str
    attempt_id: str | None = None


@dataclass(frozen=True)
class FlowTask:
    task_id: str
    database: str
    dependencies: tuple[TaskDependency, ...] = ()
    label: str | None = None


class FlowPlan:
    """Declarative task graph for one parallel mapping run."""

    def __init__(self) -> None:
        self._tasks: dict[str, FlowTask] = {}

    def declare(
        self,
        task_id: str,
        database: str,
        dependencies: tuple[TaskDependency | str, ...] = (),
        *,
        label: str | None = None,
    ) -> FlowTask:
        deps: list[TaskDependency] = []
        for dependency in dependencies:
            if isinstance(dependency, TaskDependency):
                deps.append(dependency)
            else:
                deps.append(TaskDependency(task_id=dependency))
        task = FlowTask(
            task_id=task_id,
            database=database,
            dependencies=tuple(deps),
            label=label,
        )
        if task_id in self._tasks:
            raise ValueError(
                f"task {task_id!r} already declared in this flow plan"
            )
        self._tasks[task_id] = task
        return task

    def get(self, task_id: str) -> FlowTask:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise KeyError(
                f"task {task_id!r} is not declared in the flow plan"
            ) from exc

    def tasks(self) -> tuple[FlowTask, ...]:
        return tuple(self._tasks.values())

    def edges(self) -> tuple[tuple[FlowTask, TaskDependency], ...]:
        return tuple(
            (task, dep)
            for task in self._tasks.values()
            for dep in task.dependencies
        )


class AcceptancePlanner:
    """Builds minimal bookmark selections from declarations + evidence."""

    def __init__(
        self,
        ledger: CommitLedger,
        proofs: ProofRegistry | None = None,
        flow: FlowPlan | None = None,
    ) -> None:
        self._ledger = ledger
        self._proofs = proofs or ProofRegistry()
        self._flow = flow

    @property
    def ledger(self) -> CommitLedger:
        return self._ledger

    @property
    def proofs(self) -> ProofRegistry:
        return self._proofs

    def attach_flow(self, flow: FlowPlan) -> None:
        self._flow = flow

    def evidence_rank(self) -> dict[str, int]:
        """Token -> monotonic commit-evidence rank (later log seq wins)."""

        rank: dict[str, int] = {}
        for record in self._ledger.commits:
            seq = record.log_seq or record.attempt_no
            for bookmark in record.produced:
                rank[bookmark.token] = max(rank.get(bookmark.token, 0), seq)
        return rank

    def find_producer(self, bookmark: DbBookmark):
        for record in self._ledger.commits:
            if bookmark in record.produced:
                return record
        return None

    def _resolve_dependency(self, dependency: TaskDependency):
        if dependency.attempt_id is not None:
            record = self._ledger.get_commit(dependency.attempt_id)
            if record is None:
                raise DependencyNotCommitted(
                    f"declared dependency {dependency.task_id!r} pinned to "
                    f"{dependency.attempt_id!r} has no committed evidence"
                )
            return record
        record = self._ledger.latest_committed(dependency.task_id)
        if record is None:
            raise DependencyNotCommitted(
                f"declared dependency task {dependency.task_id!r} has no "
                "committed evidence yet; the task must wait"
            )
        return record

    def _compact(
        self,
        entries: list[SelectionEntry],
        proofs: ProofRegistry | tuple | None,
        subject_id: str,
    ) -> BookmarkSelection:
        bookmarks = [entry.bookmark for entry in entries]
        active_proofs = proofs if proofs is not None else self._proofs
        survivors, records = compact_bookmarks(
            bookmarks, active_proofs, evidence_rank=self.evidence_rank()
        )
        survivor_set = set(survivors)
        compacted_entries = [
            entry for entry in entries if entry.bookmark in survivor_set
        ]
        return BookmarkSelection(
            subject_id=subject_id,
            entries=tuple(compacted_entries),
            compactions=records,
        )

    def plan_task_attempt(
        self,
        task: FlowTask,
        attempt_no: int,
        *,
        dependencies: tuple[TaskDependency, ...] | None = None,
        proofs: ProofRegistry | tuple | None = None,
    ) -> BookmarkSelection:
        """Forward plan for a new write/read attempt.

        Returns only the prerequisite bookmarks the attempt must start with
        (the resolved declared dependencies).  The task's own not-yet-produced
        output is intentionally absent.
        """

        deps = task.dependencies if dependencies is None else dependencies
        subject_id = stable_attempt_id(task.task_id, attempt_no)
        entries: list[SelectionEntry] = []
        for dependency in deps:
            record = self._resolve_dependency(dependency)
            for bookmark in record.produced:
                entries.append(
                    SelectionEntry(
                        bookmark=bookmark,
                        role=SelectionRole.DECLARED_DEPENDENCY.value,
                        task_id=record.task_id,
                        attempt_id=record.attempt_id,
                    )
                )
        return self._compact(entries, proofs, subject_id)

    def plan_for_task_id(
        self,
        task_id: str,
        attempt_no: int,
        *,
        proofs: ProofRegistry | tuple | None = None,
    ) -> BookmarkSelection:
        if self._flow is None:
            raise RuntimeError("no FlowPlan attached to the planner")
        return self.plan_task_attempt(
            self._flow.get(task_id), attempt_no, proofs=proofs
        )

    def acceptance_for_commit(
        self,
        attempt_id: str,
        *,
        proofs: ProofRegistry | tuple | None = None,
    ) -> BookmarkSelection:
        """Frozen minimal read list for an already-signed commit attempt.

        Built strictly from the record's real completion evidence: the
        bookmarks the attempt actually observed (its causal inputs, e.g. Q1's
        P1) followed by the bookmarks it produced (e.g. Q1).  Re-resolution
        against current ledger state is deliberately avoided, so a later P2
        can never rewrite Q1's pinned P1.
        """

        record = self._ledger.get_commit(attempt_id)
        if record is None:
            raise DependencyNotCommitted(
                f"acceptance {attempt_id!r} has no committed evidence"
            )
        entries: list[SelectionEntry] = []
        for bookmark in record.observed:
            producer = self.find_producer(bookmark)
            entries.append(
                SelectionEntry(
                    bookmark=bookmark,
                    role=SelectionRole.OBSERVED_INPUT.value,
                    task_id=producer.task_id if producer is not None else None,
                    attempt_id=producer.attempt_id
                    if producer is not None
                    else None,
                )
            )
        for bookmark in record.produced:
            entries.append(
                SelectionEntry(
                    bookmark=bookmark,
                    role=SelectionRole.COMMITTED_OUTPUT.value,
                    task_id=record.task_id,
                    attempt_id=record.attempt_id,
                )
            )
        return self._compact(entries, proofs, f"acceptance:{attempt_id}")

    #: Semantic alias used by the archive report.
    frozen_checklist = acceptance_for_commit
