"""End-to-end GSB1109-PERSONAL-59407 verification scenario.

Runs the full narrative with local driver doubles (no network, no Neo4j
server) and collects one check per requirement:

* P1 commits in 库甲; derived Q1 in 库乙 starts from the P1 the write actually
  received and commits Q1.
* R1 is written in 库甲 through the shared manager but stays unconfirmed;
  R's other attempt and the replay branch W are started then rolled back and
  never become receipts.
* The Q1 acceptance read receives exactly the necessary {P1, Q1}; the shared
  manager's unrelated R1 / later P2 never leak in.
* P's retry commits P2; signed Q1 keeps the P1 it really observed; a new Q2
  explicitly pinned to ATT-P-2 switches to {P2, Q2}.
* Bookmark compression happens only with a database mutual-containment proof
  and never by opaque-string sorting.
* The archive restart replays the durable log + receipts idempotently,
  reconstructs Q1's P1 dependency from Q1's own commit evidence, refuses a W
  success receipt, and does not let the restart-time global P2 rewrite Q1.
* The stock driver bookmark manager / unscoped task manager keep reading the
  global set through the unchanged interface.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .._sync.bookmark_manager import Neo4jBookmarkManager
from ..api import Bookmarks
from .compaction import ProofRegistry, compact_bookmarks
from .doubles import DriverDouble, FakeDatabase, TransactionRolledBack
from .flow import AcceptancePlanner, FlowPlan, TaskDependency
from .ledger import (
    CommitEvidenceMissingError,
    CommitLedger,
    CommitStatus,
)
from .manager import TaskScopedBookmarkManager
from .model import (
    DATABASE_JIA,
    DATABASE_YI,
    BookmarkSelection,
    DbBookmark,
    SelectionEntry,
    SelectionRole,
)


@dataclass
class ScenarioCheck:
    code: str
    name: str
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "passed": self.passed,
            "detail": self.detail,
        }


@dataclass
class ScenarioResult:
    checks: list[ScenarioCheck] = field(default_factory=list)
    flow: FlowPlan | None = None
    ledger: CommitLedger | None = None
    replay_ledger: CommitLedger | None = None
    manager: TaskScopedBookmarkManager | None = None
    stock_manager: Neo4jBookmarkManager | None = None
    driver: DriverDouble | None = None
    restart_driver: DriverDouble | None = None
    proofs: ProofRegistry | None = None
    selections: dict[str, object] = field(default_factory=dict)
    runs: list = field(default_factory=list)
    replay_report: object = None
    w_receipt_refused: bool = False
    w_refusal_error: str = ""
    legacy_read: set[str] = field(default_factory=set)
    stock_read: set[str] = field(default_factory=set)
    stock_chained_read: set[str] = field(default_factory=set)
    restart_global_read: set[str] = field(default_factory=set)
    restart_q1_wire: tuple[str, ...] = ()
    compaction: dict = field(default_factory=dict)
    archive_dir: Path | None = None

    def check(
        self, code: str, name: str, condition: bool, detail: str = ""
    ) -> bool:
        self.checks.append(ScenarioCheck(code, name, bool(condition), detail))
        return bool(condition)

    @property
    def all_passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def failed_checks(self) -> list[ScenarioCheck]:
        return [check for check in self.checks if not check.passed]

    def report_dict(self) -> dict:
        ledger = self.ledger
        replay = self.replay_report
        return {
            "task": "GSB1109-PERSONAL-59407",
            "description": "任务筛选书签与归档回放的真实完成路径核验",
            "all_passed": self.all_passed,
            "checks": [check.to_dict() for check in self.checks],
            "summary": {
                "checks_total": len(self.checks),
                "checks_passed": sum(c.passed for c in self.checks),
                "commits": len(ledger.commits) if ledger else 0,
                "attempts": len(ledger.attempts) if ledger else 0,
                "receipts": len(ledger.receipts) if ledger else 0,
                "driver_runs": len(self.runs),
                "duplicate_consumptions_live": (
                    ledger.duplicate_consumptions if ledger else 0
                ),
                "duplicate_consumptions_replay": (
                    self.replay_ledger.duplicate_consumptions
                    if self.replay_ledger
                    else 0
                ),
            },
            "databases": {
                DATABASE_JIA: "库甲（P 清洗确认 / R 分支来源）",
                DATABASE_YI: "库乙（Q 关系导入 / W 回放分支）",
            },
            "flow_edges": [
                {
                    "task": task.task_id,
                    "database": task.database,
                    "declared_dependencies": [
                        {
                            "task": dep.task_id,
                            "pinned_attempt_id": dep.attempt_id,
                        }
                        for dep in task.dependencies
                    ],
                }
                for task in (self.flow.tasks() if self.flow else ())
            ],
            "commit_evidence": (
                [record.to_dict() for record in ledger.commits]
                if ledger
                else []
            ),
            "attempt_journal": (
                [record.to_dict() for record in ledger.attempts]
                if ledger
                else []
            ),
            "receipts": [receipt.to_dict() for receipt in ledger.receipts]
            if ledger
            else [],
            "acceptance_lists": {
                name: selection.to_dict()
                for name, selection in self.selections.items()
                if hasattr(selection, "to_dict")
            },
            "driver_runs": [run.to_dict() for run in self.runs],
            "replay": replay.to_dict() if replay is not None else None,
            "compaction": self.compaction,
            "legacy_compatibility": {
                "stock_manager_initial_plus_supplier_read": sorted(
                    self.stock_read
                ),
                "stock_manager_after_chaining_read": sorted(
                    self.stock_chained_read
                ),
                "task_manager_unscoped_read": sorted(self.legacy_read),
                "restart_manager_global_read_with_p2": sorted(
                    self.restart_global_read
                ),
                "restart_q1_acceptance_wire": list(self.restart_q1_wire),
            },
            "w_receipt_refused": self.w_receipt_refused,
            "w_receipt_refusal_error": self.w_refusal_error,
        }


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    entries: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            entries.append(json.loads(line))
    return entries


def run_verification(archive_dir: str | Path | None = None) -> ScenarioResult:
    result = ScenarioResult()
    archive_path = Path(archive_dir) if archive_dir is not None else None
    if archive_path is not None:
        archive_path.mkdir(parents=True, exist_ok=True)
        # The drill owns these durable streams; start from a clean replay base
        # so repeated verification runs stay deterministic.
        for owned_name in (
            "commit_log.jsonl",
            "commit_log.attempts.jsonl",
            "receipts.jsonl",
        ):
            stale = archive_path / owned_name
            if stale.exists():
                stale.unlink()
    result.archive_dir = archive_path

    proofs = ProofRegistry()
    result.proofs = proofs
    ledger = CommitLedger(
        log_path=archive_path / "commit_log.jsonl" if archive_path else None
    )
    result.ledger = ledger

    flow = FlowPlan()
    flow.declare("P", DATABASE_JIA, label="节点P清洗确认（库甲）")
    flow.declare(
        "Q",
        DATABASE_YI,
        dependencies=(TaskDependency("P"),),
        label="关系Q导入（库乙，声明等待P）",
    )
    flow.declare("R", DATABASE_JIA, label="并行分支R（库甲，与Q组共用管理器）")
    flow.declare(
        "W",
        DATABASE_YI,
        dependencies=(TaskDependency("P"),),
        label="回放第二分支W（仅写未提交，撤销）",
    )
    result.flow = flow

    planner = AcceptancePlanner(ledger, proofs=proofs, flow=flow)
    manager = TaskScopedBookmarkManager(ledger=ledger, planner=planner)
    result.manager = manager
    driver = DriverDouble(
        manager,
        databases={
            DATABASE_JIA: FakeDatabase(DATABASE_JIA),
            DATABASE_YI: FakeDatabase(DATABASE_YI),
        },
    )
    result.driver = driver

    # ------------------------------------------------------- 1. P1 in 库甲
    with manager.task_attempt_scope("P", 1, DATABASE_JIA) as scope_p1:
        run_p1 = driver.run_write(
            "P 清洗确认提交 P1", DATABASE_JIA, new_bookmarks=("P1",)
        )
    record_p1, p1_created = ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=DATABASE_JIA,
        produced=[DbBookmark(DATABASE_JIA, "P1")],
        observed=tuple(entry.bookmark for entry in scope_p1.selection.entries),
        receipt_id="RCP-P-1",
        recorded_at="2026-12-04T01:00:00+00:00",
    )
    result.check(
        "P1_COMMIT",
        "库甲先提交 P1，带稳定尝试号 ATT-P-1 与原任务号 P",
        run_p1.committed
        and run_p1.new_bookmarks == ("P1",)
        and record_p1.attempt_id == "ATT-P-1"
        and record_p1.task_id == "P"
        and record_p1.attempt_no == 1
        and p1_created
        and record_p1.receipt_id == "RCP-P-1",
        (
            f"run={run_p1.run_id} new={run_p1.new_bookmarks} "
            f"receipt={record_p1.receipt_id}"
        ),
    )
    result.check(
        "P1_NO_PREREQ",
        "P1 是源头任务，写会话不携带任何前置书签",
        run_p1.wire_set == frozenset(),
        f"wire={run_p1.wire_bookmarks}",
    )

    # --------------------------------------- 2. Q1 in 库乙 based on really-seen P1
    q1_plan = planner.plan_for_task_id("Q", 1)
    result.selections["q1_write_plan"] = q1_plan
    with manager.task_attempt_scope(
        "Q", 1, DATABASE_YI, dependencies=(TaskDependency("P"),)
    ) as scope_q1:
        run_q1_write = driver.run_write(
            "Q 依据 P1 做一笔写并提交 Q1",
            DATABASE_YI,
            new_bookmarks=("Q1",),
        )
    observed_q1 = tuple(entry.bookmark for entry in scope_q1.selection.entries)
    record_q1, q1_created = ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=DATABASE_YI,
        produced=[DbBookmark(DATABASE_YI, "Q1")],
        observed=observed_q1,
        receipt_id="RCP-Q-1",
        recorded_at="2026-12-04T01:05:00+00:00",
    )
    result.selections["q1_frozen_acceptance"] = planner.acceptance_for_commit(
        "ATT-Q-1"
    )
    result.check(
        "Q1_SEES_P1",
        "Q1 的乙库写会话实际收到并采用库甲 P1（流程声明 Q 等 P）",
        run_q1_write.wire_set == {"P1"}
        and observed_q1 == (DbBookmark(DATABASE_JIA, "P1"),)
        and record_q1.observed == (DbBookmark(DATABASE_JIA, "P1"),),
        f"wire={run_q1_write.wire_bookmarks} observed={record_q1.observed_raw}",
    )
    result.check(
        "Q1_COMMIT_EVIDENCE",
        "Q1 提交证据稳定标识为 ATT-Q-1 / 任务 Q / 尝试号 1，回执 RCP-Q-1",
        record_q1.attempt_id == "ATT-Q-1"
        and record_q1.attempt_no == 1
        and record_q1.receipt_id == "RCP-Q-1"
        and q1_created,
        f"record={record_q1.attempt_id}",
    )

    # ----------------------------- 3. Replay branch W from P1: started, revoked
    w_failed_run = None
    with manager.task_attempt_scope(
        "W", 1, DATABASE_YI, dependencies=(TaskDependency("P"),)
    ) as scope_w:
        try:
            driver.run_write(
                "回放分支 W 仅开始写（同样从 P1 起步）",
                DATABASE_YI,
                fail=True,
            )
        except TransactionRolledBack:
            w_failed_run = driver.runs[-1]
    ledger.record_attempt(
        task_id="W",
        attempt_no=1,
        database=DATABASE_YI,
        status=CommitStatus.ROLLED_BACK,
        note="仅开始写 W，未提交后被撤销；无成功提交日志与回执",
        started_at="2026-12-04T01:06:00+00:00",
        ended_at="2026-12-04T01:07:00+00:00",
    )
    result.check(
        "W_STARTED_FROM_P1",
        "W 分支确实从 P1 起步（写会话收到 P1），但事务被撤销",
        w_failed_run is not None
        and w_failed_run.wire_set == {"P1"}
        and w_failed_run.error == "TransactionRolledBack"
        and scope_w.selection.raw_values() == ("P1",),
        f"failed_run={w_failed_run.run_id if w_failed_run else None}",
    )
    result.check(
        "W_NO_COMMIT",
        "W 没有任何已提交证据，不能进入书签清单或补成功回执",
        ledger.get_commit("ATT-W-1") is None
        and ledger.get_attempt("ATT-W-1").status
        == CommitStatus.ROLLED_BACK.value
        and all(r.receipt_id != "RCP-W-1" for r in ledger.commits),
        "ATT-W-1 absent from commits",
    )
    try:
        ledger.issue_receipt("ATT-W-1", "RCP-W-1-FABRICATED")
        result.w_receipt_refused = False
        result.w_refusal_error = ""
    except CommitEvidenceMissingError as exc:
        result.w_receipt_refused = True
        result.w_refusal_error = str(exc)
    result.check(
        "W_RECEIPT_REFUSED",
        "对未提交撤销的 W 补成功回执被拒绝",
        result.w_receipt_refused,
        result.w_refusal_error,
    )

    # ----------------------------- 4. R1 newer item in 库甲, unconfirmed, shared
    with manager.task_attempt_scope("R", 1, DATABASE_JIA):
        run_r1 = driver.run_write(
            "R 写较新一项 R1（归档可能尚未确认）",
            DATABASE_JIA,
            new_bookmarks=("R1",),
        )
    ledger.record_attempt(
        task_id="R",
        attempt_no=1,
        database=DATABASE_JIA,
        status=CommitStatus.UNCONFIRMED,
        note="驱动替身已返回 R1 并更新共享 manager，但成功日志/回执尚未确认",
        started_at="2026-12-04T01:08:00+00:00",
    )
    result.check(
        "R1_MANAGER_ONLY",
        "R1 进入共享 manager 的全局集合，但台账无已提交证据（尚未确认）",
        run_r1.new_bookmarks == ("R1",)
        and ledger.get_commit("ATT-R-1") is None
        and "R1" in manager.global_manager.get_bookmarks(),
        f"global={sorted(manager.global_manager.get_bookmarks())}",
    )

    # ----------------------------- 5. R's other attempt: uncommitted, rollback
    r2_failed_run = None
    with manager.task_attempt_scope("R", 2, DATABASE_JIA):
        try:
            driver.run_write(
                "R 的另一次尝试（未提交）",
                DATABASE_JIA,
                fail=True,
            )
        except TransactionRolledBack:
            r2_failed_run = driver.runs[-1]
    ledger.record_attempt(
        task_id="R",
        attempt_no=2,
        database=DATABASE_JIA,
        status=CommitStatus.ROLLED_BACK,
        note="R 的另一次写尝试未提交即撤销",
    )
    global_before_q_check = set(manager.global_manager.get_bookmarks())
    result.check(
        "R2_ROLLBACK_NO_BLOCK",
        "R 的另一次未提交尝试被撤销，不产生书签、不改动全局集合、不阻塞 Q",
        r2_failed_run is not None
        and r2_failed_run.error == "TransactionRolledBack"
        and ledger.get_commit("ATT-R-2") is None
        and set(manager.global_manager.get_bookmarks())
        == global_before_q_check
        and "R1" in global_before_q_check,
        f"global={sorted(global_before_q_check)}",
    )

    # ----------------------------- 6. Q spot-check: minimal list P1 + Q1 only
    q1_check_selection = planner.acceptance_for_commit("ATT-Q-1")
    result.selections["q1_spot_check"] = q1_check_selection
    with manager.acceptance_scope("ATT-Q-1"):
        run_q1_check = driver.run_read(
            "抽查 Q1 小验收：等足 P1/Q1 的最小读取",
            DATABASE_YI,
        )
    result.selections["q1_check_by_database"] = q1_check_selection
    result.check(
        "Q_CHECK_EXACT_LIST",
        "抽查 Q 的 driver 替身恰好收到必需书签 {P1, Q1}（分库可核）",
        run_q1_check.wire_set == {"P1", "Q1"}
        and q1_check_selection.database_tokens()
        == {DATABASE_JIA: ["P1"], DATABASE_YI: ["Q1"]},
        f"wire={run_q1_check.wire_bookmarks} "
        f"by_db={q1_check_selection.database_tokens()}",
    )
    result.check(
        "Q_CHECK_NO_R1_LEAK",
        "不因共享 manager 里更新的 R1 数值而把 R1 当作 Q 的甲库因果要求",
        "R1" in global_before_q_check
        and "R1" not in run_q1_check.wire_set
        and all(
            entry.bookmark.token != "R1"
            for entry in q1_check_selection.entries
        ),
        (
            f"shared_global={sorted(global_before_q_check)}; "
            f"q_wire={run_q1_check.wire_bookmarks}"
        ),
    )
    result.check(
        "Q_CHECK_ROLES",
        "清单角色可分别核：P1=已观测跨库来源，Q1=本任务已提交输出",
        [
            (e.bookmark.database, e.bookmark.token, e.role, e.attempt_id)
            for e in q1_check_selection.entries
        ]
        == [
            (
                DATABASE_JIA,
                "P1",
                SelectionRole.OBSERVED_INPUT.value,
                "ATT-P-1",
            ),
            (
                DATABASE_YI,
                "Q1",
                SelectionRole.COMMITTED_OUTPUT.value,
                "ATT-Q-1",
            ),
        ],
        str(
            [
                (e.bookmark.database, e.bookmark.token, e.role)
                for e in q1_check_selection.entries
            ]
        ),
    )

    # ----------------------------- 7. Legacy interface still reads globally
    stock_consumer_snapshots: list[set[str]] = []
    stock = Neo4jBookmarkManager(
        initial_bookmarks=Bookmarks.from_raw_values(("init-1", "init-2")),
        bookmarks_supplier=lambda: Bookmarks.from_raw_values(("supp-1",)),
        bookmarks_consumer=lambda bookmarks: stock_consumer_snapshots.append(
            set(bookmarks.raw_values)
        ),
    )
    result.stock_manager = stock
    result.stock_read = stock.get_bookmarks()
    stock.update_bookmarks(("init-1",), ("new-1",))
    result.stock_chained_read = stock.get_bookmarks()
    unscoped_wire = driver.run_read(
        "未启用按任务筛选的常规 session 读取（走原接口）", DATABASE_YI
    )
    result.legacy_read = set(unscoped_wire.wire_bookmarks)
    result.check(
        "LEGACY_STOCK_MANAGER",
        "现有 Neo4jBookmarkManager 的初始集+supplier+链式更新+consumer 行为不变",
        result.stock_read == {"init-1", "init-2", "supp-1"}
        and result.stock_chained_read == {"init-2", "supp-1", "new-1"}
        and stock_consumer_snapshots[-1] == {"init-2", "new-1"},
        f"read={sorted(result.stock_read)} chained={sorted(result.stock_chained_read)}",
    )
    result.check(
        "LEGACY_UNSCOPED_TASK_MANAGER",
        "TaskScopedBookmarkManager 未进入任务 scope 时照常返回全局书签集合",
        result.legacy_read == global_before_q_check
        and isinstance(manager, Neo4jBookmarkManager) is False
        and hasattr(manager, "get_bookmarks")
        and hasattr(manager, "update_bookmarks"),
        (
            f"unscoped_wire={unscoped_wire.wire_bookmarks} "
            f"global={sorted(global_before_q_check)}"
        ),
    )

    # ----------------------------- 8. P retry returns P2 (later, in 库甲)
    with manager.task_attempt_scope("P", 2, DATABASE_JIA) as scope_p2:
        run_p2 = driver.run_write(
            "P 的重试返回较新 P2", DATABASE_JIA, new_bookmarks=("P2",)
        )
    record_p2, p2_created = ledger.record_commit(
        task_id="P",
        attempt_no=2,
        database=DATABASE_JIA,
        produced=[DbBookmark(DATABASE_JIA, "P2")],
        observed=tuple(entry.bookmark for entry in scope_p2.selection.entries),
        receipt_id="RCP-P-2",
        recorded_at="2026-12-04T02:00:00+00:00",
    )
    q1_frozen_after_p2 = planner.acceptance_for_commit("ATT-Q-1")
    result.selections["q1_after_p2_still_p1"] = q1_frozen_after_p2
    result.check(
        "P2_COMMIT",
        "P 重试以新稳定尝试号 ATT-P-2 提交 P2，成为 P 的最新已提交项",
        run_p2.new_bookmarks == ("P2",)
        and record_p2.attempt_id == "ATT-P-2"
        and ledger.latest_committed("P").attempt_id == "ATT-P-2"
        and p2_created,
        f"latest_P={ledger.latest_committed('P').attempt_id}",
    )
    result.check(
        "Q1_PINNED_TO_P1",
        "P2 出现后，已签 Q1 的验收清单仍冻结在它真实曾看的 P1，不被全局 P2 改写",
        q1_frozen_after_p2.raw_values() == ("P1", "Q1")
        and all(e.bookmark.token != "P2" for e in q1_frozen_after_p2.entries)
        and record_q1.observed_raw == ("P1",),
        f"q1_list_after_p2={q1_frozen_after_p2.raw_values()}",
    )

    # ----------------------------- 9. New Q2 explicitly depends on P2
    q2_deps = (TaskDependency("P", "ATT-P-2"),)
    q2_plan = planner.plan_task_attempt(flow.get("Q"), 2, dependencies=q2_deps)
    result.selections["q2_write_plan"] = q2_plan
    with manager.task_attempt_scope("Q", 2, DATABASE_YI, dependencies=q2_deps):
        run_q2_write = driver.run_write(
            "新 Q2 明确依赖 P2，写后提交 Q2",
            DATABASE_YI,
            new_bookmarks=("Q2",),
        )
    record_q2, q2_created = ledger.record_commit(
        task_id="Q",
        attempt_no=2,
        database=DATABASE_YI,
        produced=[DbBookmark(DATABASE_YI, "Q2")],
        observed=tuple(entry.bookmark for entry in q2_plan.entries),
        receipt_id="RCP-Q-2",
        recorded_at="2026-12-04T02:10:00+00:00",
    )
    q2_acceptance = planner.acceptance_for_commit("ATT-Q-2")
    result.selections["q2_acceptance"] = q2_acceptance
    unpinned_new_q = planner.plan_task_attempt(flow.get("Q"), 3)
    result.check(
        "Q2_SWITCH_TO_P2",
        "明确依赖 P2 的新 Q2 写会话收到 P2（不再是 P1），验收清单为 {P2, Q2}",
        run_q2_write.wire_set == {"P2"}
        and record_q2.observed == (DbBookmark(DATABASE_JIA, "P2"),)
        and q2_acceptance.raw_values() == ("P2", "Q2")
        and q2_acceptance.database_tokens()
        == {DATABASE_JIA: ["P2"], DATABASE_YI: ["Q2"]}
        and q2_created,
        f"q2_wire={run_q2_write.wire_bookmarks} list={q2_acceptance.raw_values()}",
    )
    result.check(
        "Q1_Q2_LISTS_DISTINCT",
        "Q1 与 Q2 两份小验收清单各自正确：Q1=P1/Q1，Q2=P2/Q2",
        q1_frozen_after_p2.raw_values() == ("P1", "Q1")
        and q2_acceptance.raw_values() == ("P2", "Q2")
        and unpinned_new_q.raw_values() == ("P2",),
        f"q1={q1_frozen_after_p2.raw_values()} q2={q2_acceptance.raw_values()} "
        f"unpinned_next={unpinned_new_q.raw_values()}",
    )

    # ----------------------------- 10. Proof-only compaction, no string sort
    jia_db = driver.database(DATABASE_JIA)
    proof = jia_db.prove_mutual_containment(
        proofs,
        "bm-0d7c2a",
        "bm-9f3a11",
        "PRF-JIA-MUTUAL-001",
        canonical_token="bm-9f3a11",
        issued_at="2026-12-04T02:20:00+00:00",
    )
    jia_db.record_one_way_containment(
        proofs, "P1", "P2", "FACT-JIA-ONEWAY-001"
    )
    pair = [
        DbBookmark(DATABASE_JIA, "bm-0d7c2a"),
        DbBookmark(DATABASE_JIA, "bm-9f3a11"),
    ]
    survivors, records = compact_bookmarks(
        pair,
        proofs,
        evidence_rank={"bm-0d7c2a": 1, "bm-9f3a11": 2},
    )
    no_proof_survivors, no_proof_records = compact_bookmarks(
        pair, ProofRegistry()
    )
    # A registry containing only a one-directional containment fact must not
    # authorize compression either.
    oneway_registry = ProofRegistry()
    jia_db.record_one_way_containment(
        oneway_registry, "P1", "P2", "FACT-JIA-ONEWAY-002"
    )
    oneway_survivors, oneway_records = compact_bookmarks(
        [DbBookmark(DATABASE_JIA, "P1"), DbBookmark(DATABASE_JIA, "P2")],
        oneway_registry,
    )
    compact_selection = BookmarkSelection(
        subject_id="compaction_mutual_proof",
        entries=(
            SelectionEntry(
                survivors[0],
                SelectionRole.DECLARED_DEPENDENCY.value,
                task_id="P",
                attempt_id="ATT-P-2",
            ),
        ),
        compactions=records,
    )
    result.selections["compaction_proven"] = compact_selection
    with manager.selection_scope(compact_selection):
        run_compact = driver.run_read(
            "库方互含证明压缩后，替身只收到一条书签", DATABASE_JIA
        )
    control_selection = BookmarkSelection(
        subject_id="compaction_no_proof_control",
        entries=tuple(
            SelectionEntry(b, SelectionRole.DECLARED_DEPENDENCY.value)
            for b in pair
        ),
    )
    result.selections["compaction_no_proof"] = control_selection
    with manager.selection_scope(control_selection):
        run_no_compact = driver.run_read(
            "无互含证明时两条都保留，替身收到两条", DATABASE_JIA
        )
    lexical_choice = sorted(b.token for b in pair)[0]
    result.compaction = {
        "proof": proof.to_dict(),
        "lexicographic_min": lexical_choice,
        "proof_canonical": proof.canonical_token,
        "survivors": [b.token for b in survivors],
        "records": [r.to_dict() for r in records],
        "no_proof_survivors": [b.token for b in no_proof_survivors],
        "no_proof_records": len(no_proof_records),
        "one_way_survivors": [b.token for b in oneway_survivors],
        "one_way_records": len(oneway_records),
        "driver_after_compaction_wire": list(run_compact.wire_bookmarks),
        "driver_without_proof_wire": list(run_no_compact.wire_bookmarks),
    }
    result.check(
        "COMPACTION_PROOF_ONLY",
        "仅有库方相互包含证明才压成一条，且代表取证明指定的规范令牌（非字典序）",
        [b.token for b in survivors] == ["bm-9f3a11"]
        and records[0].representative == "bm-9f3a11"
        and lexical_choice == "bm-0d7c2a"
        and run_compact.wire_set == {"bm-9f3a11"},
        f"lexical_min={lexical_choice} representative={records[0].representative} "
        f"wire={run_compact.wire_bookmarks}",
    )
    result.check(
        "COMPACTION_NO_PROOF_KEEPS_BOTH",
        "无证明或仅有单向包含事实时不压缩，driver 替身仍收到两条",
        len(no_proof_survivors) == 2
        and len(no_proof_records) == 0
        and len(oneway_survivors) == 2
        and len(oneway_records) == 0
        and run_no_compact.wire_set == {"bm-0d7c2a", "bm-9f3a11"},
        f"no_proof={[b.token for b in no_proof_survivors]} "
        f"oneway={[b.token for b in oneway_survivors]} "
        f"control_wire={run_no_compact.wire_bookmarks}",
    )

    # --------------------------------------- 11. Export durable evidence for replay
    receipts_path = archive_path / "receipts.jsonl" if archive_path else None
    if receipts_path is not None:
        ledger.export_receipts_jsonl(receipts_path)

    # --------------------------------------- 12. Archive restart replay + dedup
    replay_ledger = CommitLedger()
    result.replay_ledger = replay_ledger
    if archive_path is not None:
        commit_entries = _read_jsonl(archive_path / "commit_log.jsonl")
        attempt_entries = _read_jsonl(
            archive_path / "commit_log.attempts.jsonl"
        )
        receipt_entries = _read_jsonl(receipts_path)
    else:
        commit_entries = [c.to_dict() for c in ledger.commits]
        attempt_entries = [a.to_dict() for a in ledger.attempts]
        receipt_entries = [r.to_dict() for r in ledger.receipts]

    q1_log_entry = next(
        entry for entry in commit_entries if entry["attempt_id"] == "ATT-Q-1"
    )
    q1_receipt_entry = next(
        entry for entry in receipt_entries if entry["attempt_id"] == "ATT-Q-1"
    )
    # At-least-once delivery / restart re-read: Q1's commit entry and receipt
    # are consumed again (resend keeps the same stable number).
    log_stream = commit_entries + attempt_entries + [q1_log_entry]
    receipt_stream = receipt_entries + [q1_receipt_entry]
    replay_report = replay_ledger.replay(log_stream, receipt_stream)
    result.replay_report = replay_report

    # Explicit resend of the same Q1 commit after replay: still one record.
    resend_result = replay_ledger.ingest_log_entry(
        q1_log_entry, source="resend"
    )
    q1_replayed = replay_ledger.get_commit("ATT-Q-1")
    result.check(
        "REPLAY_IDEMPOTENT",
        "重启回放消费日志+回执，Q1 重复条目只认一次；重送保留同一尝试号/任务号",
        replay_report.log_entries_seen
        == len(commit_entries) + len(attempt_entries) + 1
        and replay_report.log_entries_applied
        == len(commit_entries) + len(attempt_entries)
        and replay_report.log_duplicates_ignored == 1
        and replay_report.receipts_seen == len(receipt_entries) + 1
        and replay_report.receipts_applied == len(receipt_entries)
        and replay_report.receipts_duplicates_ignored == 1
        and len(replay_ledger.commits) == len(commit_entries)
        and q1_replayed is not None
        and q1_replayed.task_id == "Q"
        and q1_replayed.attempt_no == 1
        and q1_replayed.attempt_id == "ATT-Q-1"
        and resend_result.applied is False
        and len(replay_ledger.commits) == len(commit_entries),
        f"report={replay_report.log_entries_applied}/{replay_report.log_entries_seen} "
        f"dup_log={replay_report.log_duplicates_ignored} "
        f"dup_rcp={replay_report.receipts_duplicates_ignored} "
        f"total_dup_consumptions={replay_ledger.duplicate_consumptions}",
    )

    # Recover Q1's original P1 dependency from Q1's real commit evidence.
    replay_planner = AcceptancePlanner(replay_ledger, proofs=ProofRegistry())
    q1_recovered = replay_planner.acceptance_for_commit("ATT-Q-1")
    result.selections["q1_recovered_after_restart"] = q1_recovered
    result.check(
        "REPLAY_RECOVER_Q1_P1",
        "凭 Q1 真实提交证据（其 observed 输入）补回它原来采用的 P1，而非当前最新 P",
        q1_recovered.raw_values() == ("P1", "Q1")
        and q1_replayed.observed == (DbBookmark(DATABASE_JIA, "P1"),)
        and q1_recovered.entries[0].attempt_id == "ATT-P-1",
        f"recovered={q1_recovered.raw_values()} observed={q1_replayed.observed_raw}",
    )

    # W must still have no receipt after restart.
    try:
        replay_ledger.issue_receipt("ATT-W-1", "RCP-W-1-AFTER-RESTART")
        w_replay_refused = False
        w_replay_error = ""
    except CommitEvidenceMissingError as exc:
        w_replay_refused = True
        w_replay_error = str(exc)
    result.check(
        "REPLAY_W_NO_RECEIPT",
        "回放中 W 仅开始写并撤销，重启后同样不能给 W 补成功回执",
        w_replay_refused
        and replay_ledger.get_commit("ATT-W-1") is None
        and replay_ledger.get_attempt("ATT-W-1").status
        == CommitStatus.ROLLED_BACK.value,
        w_replay_error,
    )

    # The restart-time global manager has since been updated to P2 (and R1).
    restart_manager = TaskScopedBookmarkManager(
        ledger=replay_ledger,
        planner=replay_planner,
        initial_bookmarks=Bookmarks.from_raw_values(("P2", "R1")),
    )
    result.restart_manager = restart_manager
    result.restart_global_read = restart_manager.get_bookmarks()
    restart_driver = DriverDouble(
        restart_manager,
        databases={
            DATABASE_JIA: FakeDatabase(DATABASE_JIA),
            DATABASE_YI: FakeDatabase(DATABASE_YI),
        },
        run_id_prefix="DRV-R",
    )
    result.restart_driver = restart_driver
    with restart_manager.acceptance_scope("ATT-Q-1"):
        run_restart_q1 = restart_driver.run_read(
            "重启后按 Q1 真实证据补核（全局此时已有 P2）", DATABASE_YI
        )
    result.restart_q1_wire = run_restart_q1.wire_bookmarks
    result.runs = [*driver.runs, *restart_driver.runs]
    result.check(
        "REPLAY_P2_DOES_NOT_REWRITE_Q1",
        "重启时全局管理器的 P2 不参与 Q1 清单；补核替身仍只收到 P1/Q1",
        result.restart_global_read == {"P2", "R1"}
        and run_restart_q1.wire_set == {"P1", "Q1"}
        and "P2" not in run_restart_q1.wire_set,
        f"restart_global={sorted(result.restart_global_read)} "
        f"q1_replay_wire={run_restart_q1.wire_bookmarks}",
    )

    # Collect all driver runs (the last restart runs were appended after the
    # earlier assignment above in some paths; ensure the full list is attached).
    result.runs = [*driver.runs, *restart_driver.runs]
    return result
