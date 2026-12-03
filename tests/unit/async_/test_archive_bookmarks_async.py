"""Async coverage for the task-scoped bookmark manager and async driver double."""

from __future__ import annotations

import pytest

from neo4j.api import AsyncBookmarkManager, Bookmarks
from neo4j.archive_bookmarks import (
    CommitLedger,
    DbBookmark,
    TaskDependency,
)
from neo4j.archive_bookmarks.async_manager import (
    AsyncTaskScopedBookmarkManager,
)
from neo4j.archive_bookmarks.doubles import AsyncDriverDouble, FakeDatabase

JIA = "jia"
YI = "yi"


@pytest.mark.asyncio
async def test_async_task_manager_implements_interface_and_scoped_reception() -> (
    None
):
    ledger = CommitLedger()
    ledger.record_commit(
        task_id="P",
        attempt_no=1,
        database=JIA,
        produced=[DbBookmark(JIA, "P1")],
        receipt_id="RCP-P-1",
    )
    ledger.record_commit(
        task_id="Q",
        attempt_no=1,
        database=YI,
        produced=[DbBookmark(YI, "Q1")],
        observed=[DbBookmark(JIA, "P1")],
    )

    manager = AsyncTaskScopedBookmarkManager(ledger=ledger)
    assert isinstance(manager, AsyncBookmarkManager)

    driver = AsyncDriverDouble(
        manager,
        databases={JIA: FakeDatabase(JIA), YI: FakeDatabase(YI)},
    )

    # Unscoped async read uses the stock global manager (empty initially).
    assert await manager.get_bookmarks() == set()

    # Q1's write session is filtered to the declared P1 prerequisite.
    with manager.task_attempt_scope(
        "Q", 1, YI, dependencies=(TaskDependency("P"),)
    ):
        write_run = await driver.run_write(
            "Q async write", YI, new_bookmarks=("Q1",)
        )
    assert write_run.wire_set == {"P1"}
    assert write_run.committed is True

    # The acceptance verification read receives the frozen {P1, Q1} list.
    with manager.acceptance_scope("ATT-Q-1"):
        read_run = await driver.run_read("Q async acceptance", YI)
    assert read_run.wire_set == {"P1", "Q1"}

    # Outside a scope the async interface still behaves like the stock manager.
    assert await manager.get_bookmarks() == {"Q1"}


@pytest.mark.asyncio
async def test_async_task_manager_accepted_by_real_async_driver() -> None:
    import neo4j

    manager = AsyncTaskScopedBookmarkManager(ledger=CommitLedger())
    driver = neo4j.AsyncGraphDatabase.driver(
        "bolt://127.0.0.1:1", bookmark_manager=manager
    )
    try:
        assert driver._default_workspace_config.bookmark_manager is manager
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_async_unscoped_manager_keeps_supplier_and_chaining() -> None:
    snapshots: list[set[str]] = []
    manager = AsyncTaskScopedBookmarkManager(
        initial_bookmarks=Bookmarks.from_raw_values(("a", "b")),
        bookmarks_supplier=lambda: Bookmarks.from_raw_values(("s",)),
        bookmarks_consumer=lambda bookmarks: snapshots.append(
            set(bookmarks.raw_values)
        ),
    )

    assert await manager.get_bookmarks() == {"a", "b", "s"}
    await manager.update_bookmarks(("a",), ("c",))
    assert await manager.get_bookmarks() == {"b", "c", "s"}
    assert snapshots[-1] == {"b", "c"}
