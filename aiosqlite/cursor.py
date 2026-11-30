# Copyright Amethyst Reese
# Licensed under the MIT license

import sqlite3
from collections.abc import AsyncIterator, Iterable
from typing import Any, Callable, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Connection
    from .quota import StepBudget


class Cursor:
    def __init__(self, conn: "Connection", cursor: sqlite3.Cursor) -> None:
        self.iter_chunk_size = conn._iter_chunk_size
        self._conn = conn
        self._cursor = cursor

    def __aiter__(self) -> AsyncIterator[sqlite3.Row]:
        """The cursor proxy is also an async iterator."""
        return self._fetch_chunked()

    async def _fetch_chunked(self):
        while True:
            rows = await self.fetchmany(self.iter_chunk_size)
            if not rows:
                return
            for row in rows:
                yield row

    async def _execute(self, fn, *args, **kwargs):
        """Execute the given function on the shared connection's thread."""
        return await self._conn._execute(fn, *args, **kwargs)

    async def _run_budgeted(
        self,
        fn: Callable[..., Any],
        args: tuple,
        budget: "StepBudget",
        count_rows: Callable[[Any], int],
    ) -> Any:
        """Run one worker-thread call and report this cursor on the budget."""
        budget.set_active_cursor(self)
        try:
            return await self._conn._execute_budgeted(
                fn, args, budget, count_rows
            )
        finally:
            budget.set_active_cursor(None)

    async def execute(
        self,
        sql: str,
        parameters: Optional[Iterable[Any]] = None,
        *,
        budget: Optional["StepBudget"] = None,
    ) -> "Cursor":
        """Execute the given query.

        When ``budget`` is given, the statement's SQLite execution steps are
        charged to that cumulative :class:`~aiosqlite.StepBudget` starting
        immediately, before any rows are fetched.
        """
        if parameters is None:
            parameters = []
        if budget is None:
            await self._execute(self._cursor.execute, sql, parameters)
        else:
            await self._run_budgeted(
                self._cursor.execute,
                (sql, parameters),
                budget,
                lambda _result: 0,
            )
        return self

    async def executemany(
        self, sql: str, parameters: Iterable[Iterable[Any]]
    ) -> "Cursor":
        """Execute the given multiquery."""
        await self._execute(self._cursor.executemany, sql, parameters)
        return self

    async def executescript(self, sql_script: str) -> "Cursor":
        """Execute a user script."""
        await self._execute(self._cursor.executescript, sql_script)
        return self

    async def fetchone(
        self, *, budget: Optional["StepBudget"] = None
    ) -> Optional[sqlite3.Row]:
        """Fetch a single row.

        Passing ``budget`` meters the SQLite steps of this fetch and, when a
        row is returned, permanently counts it as delivered on that budget.
        """
        if budget is None:
            return await self._execute(self._cursor.fetchone)

        def count_rows(row: Optional[sqlite3.Row]) -> int:
            return 1 if row is not None else 0

        return await self._run_budgeted(
            self._cursor.fetchone, (), budget, count_rows
        )

    async def fetchmany(
        self,
        size: Optional[int] = None,
        *,
        budget: Optional["StepBudget"] = None,
    ) -> Iterable[sqlite3.Row]:
        """Fetch up to `cursor.arraysize` number of rows.

        Passing ``budget`` meters the SQLite steps of this fetch and records
        every row handed back as permanently delivered on that budget.
        """
        args: tuple[int, ...] = ()
        if size is not None:
            args = (size,)
        if budget is None:
            return await self._execute(self._cursor.fetchmany, *args)
        return await self._run_budgeted(
            self._cursor.fetchmany, args, budget, len
        )

    async def fetchall(
        self, *, budget: Optional["StepBudget"] = None
    ) -> Iterable[sqlite3.Row]:
        """Fetch all remaining rows.

        Passing ``budget`` meters the SQLite steps of this fetch and records
        every returned row as delivered on that budget.
        """
        if budget is None:
            return await self._execute(self._cursor.fetchall)
        return await self._run_budgeted(
            self._cursor.fetchall, (), budget, len
        )

    async def close(self) -> None:
        """Close the cursor."""
        await self._execute(self._cursor.close)

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> Optional[int]:
        return self._cursor.lastrowid

    @property
    def arraysize(self) -> int:
        return self._cursor.arraysize

    @arraysize.setter
    def arraysize(self, value: int) -> None:
        self._cursor.arraysize = value

    @property
    def description(self) -> tuple[tuple[str, None, None, None, None, None, None], ...]:
        return self._cursor.description

    @property
    def row_factory(self) -> Optional[Callable[[sqlite3.Cursor, sqlite3.Row], object]]:
        return self._cursor.row_factory

    @row_factory.setter
    def row_factory(self, factory: Optional[type]) -> None:
        self._cursor.row_factory = factory

    @property
    def connection(self) -> sqlite3.Connection:
        return self._cursor.connection

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
