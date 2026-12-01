"""
Regression tests for dependency ownership across sync-task timeouts.

A synchronous task runs in a thread-pool worker and may stay blocked in a
driver read after its timeout has already produced a result. Its dependency
borrows (for example a connection from a pool) must stay exclusively owned
by that invocation until the worker thread actually finishes. The
dependency context is closed exactly once afterwards, and shutdown drains
such lingering teardowns before the connection pool is stopped.
"""

import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Generator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from taskiq_dependencies import Depends

from taskiq.abc.middleware import TaskiqMiddleware
from taskiq.message import TaskiqMessage
from taskiq.receiver import Receiver
from tests.receiver.receiver_listener_support import ControlledBroker


class _ResultSavedMarker(TaskiqMiddleware):
    """Signals when a specific task's result has been saved/published."""

    def __init__(self, task_id: str) -> None:
        super().__init__()
        self.task_id = task_id
        self.saved = asyncio.Event()

    async def post_save(self, message: TaskiqMessage, result: Any) -> None:
        if message.task_id == self.task_id:
            self.saved.set()


@dataclass
class FakeConnection:
    """A connection handle recording the reads performed on it."""

    name: str
    reads: list[str] = field(default_factory=list)


class FakeConnectionPool:
    """
    Deterministic two-connection pool with strict return accounting.

    Acquisitions hand out the next available connection in FIFO order, so
    while connection ``conn-0`` is borrowed the only acquirable connection
    is ``conn-1``. Every return is recorded and a double return raises.
    """

    def __init__(self, size: int = 2) -> None:
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self.connections = [
            FakeConnection(name=f"conn-{index}") for index in range(size)
        ]
        self._available: list[FakeConnection] = list(self.connections)
        self.borrowed: dict[str, FakeConnection] = {}
        self.returned: list[str] = []
        self._returned_set: set[str] = set()
        self.lifecycle: list[tuple[str, str]] = []
        self.closed = False

    def acquire(self) -> FakeConnection:
        with self._condition:
            while not self._available:
                self._condition.wait(timeout=1.0)
            connection = self._available.pop(0)
            self.borrowed[connection.name] = connection
            self.lifecycle.append(("borrow", connection.name))
            return connection

    def release(self, connection: FakeConnection) -> None:
        with self._condition:
            if connection.name in self._returned_set:
                raise AssertionError(
                    f"Connection {connection.name} was returned to the pool twice.",
                )
            self._returned_set.add(connection.name)
            self.returned.append(connection.name)
            self.borrowed.pop(connection.name, None)
            self._available.append(connection)
            self.lifecycle.append(("return", connection.name))
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self.closed = True
            for connection in self.connections:
                self.lifecycle.append(("close", connection.name))
            self._condition.notify_all()

    async def wait_for_return(self, connection_name: str, timeout: float = 3.0) -> None:
        """Wait until a connection has been returned exactly once."""
        deadline = time.monotonic() + timeout
        while connection_name not in self._returned_set:
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Connection {connection_name} was not returned. "
                    f"Returned so far: {self.returned}.",
                )
            await asyncio.sleep(0.01)


class BlockingDriverRead:
    """A driver read that blocks a worker thread until released."""

    def __init__(
        self,
        *,
        raise_on_finish: bool = False,
        on_finish: Any = None,
    ) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.raise_on_finish = raise_on_finish
        self.on_finish = on_finish
        self.error = RuntimeError("driver read failed after timeout")

    def read(self, connection: FakeConnection) -> str:
        self.started.set()
        if not self.release.wait(timeout=5.0):
            raise RuntimeError("Blocking driver read was never released.")
        if self.raise_on_finish:
            raise self.error
        self.finished.set()
        if self.on_finish is not None:
            self.on_finish()
        return f"read-on-{connection.name}"


def make_connection_dependency(
    pool: FakeConnectionPool,
    teardown_event: asyncio.Event | None = None,
) -> Any:
    """Build a generator dependency that borrows and returns a pool connection."""

    def get_connection() -> Generator[FakeConnection, None, None]:
        connection = pool.acquire()
        try:
            yield connection
        finally:
            pool.release(connection)
            if teardown_event is not None:
                teardown_event.set()

    return get_connection


def make_receiver(executor: ThreadPoolExecutor) -> Receiver:
    """Create a Receiver backed by the controlled queue broker."""
    return Receiver(
        ControlledBroker(),
        executor=executor,
        run_startup=False,
    )


def message(
    task_name: str,
    task_id: str,
    *,
    timeout: str | None = None,
) -> TaskiqMessage:
    labels: dict[str, str] = {}
    if timeout is not None:
        labels["timeout"] = timeout
    return TaskiqMessage(
        task_id=task_id,
        task_name=task_name,
        labels=labels,
        args=[],
        kwargs={},
    )


async def _await_thread_event(event: threading.Event, timeout: float = 3.0) -> None:
    await asyncio.wait_for(asyncio.to_thread(event.wait, timeout), timeout=timeout + 1)


async def test_timed_out_sync_task_keeps_borrow_until_thread_returns() -> None:
    """
    A times out while reading; B runs and borrows the next free connection.

    A's connection must not be returned at timeout. After A's thread finishes
    successfully, its connection is returned exactly once and B's work and
    dependency state stay untouched.
    """
    pool = FakeConnectionPool(size=2)
    driver_a = BlockingDriverRead()
    get_connection = make_connection_dependency(pool)

    def inbox_a(connection: FakeConnection = Depends(get_connection)) -> str:
        return driver_a.read(connection)

    def inbox_b(connection: FakeConnection = Depends(get_connection)) -> str:
        connection.reads.append("B-read")
        return f"B-delivered-on-{connection.name}"

    executor = ThreadPoolExecutor(max_workers=4)
    receiver = make_receiver(executor)
    try:
        result_a = await receiver.run_task(
            inbox_a,
            message("scenario.inbox_a", "task-a", timeout="0.2"),
        )

        assert result_a.is_err
        assert isinstance(result_a.error, TimeoutError)
        await _await_thread_event(driver_a.started)

        # The timeout reply is out, but A's borrow is still exclusive.
        assert pool.returned == []
        assert set(pool.borrowed) == {"conn-0"}

        # B runs immediately and can only take the next available connection.
        result_b = await receiver.run_task(
            inbox_b,
            message("scenario.inbox_b", "task-b"),
        )
        assert not result_b.is_err
        assert result_b.return_value == "B-delivered-on-conn-1"
        assert pool.connections[1].reads == ["B-read"]
        assert pool.connections[0].reads == []

        # B closed its own dependency normally; A still holds conn-0.
        assert pool.returned == ["conn-1"]
        assert set(pool.borrowed) == {"conn-0"}

        # The stuck driver returns later.
        driver_a.release.set()
        await pool.wait_for_return("conn-0")
        await receiver._wait_for_lingering_dependency_closures()

        assert pool.returned == ["conn-1", "conn-0"]
        assert len(pool.returned) == len(set(pool.returned))
        assert pool.connections[1].reads == ["B-read"]
        assert pool.connections[0].reads == []
        assert not pool.closed
    finally:
        driver_a.release.set()
        executor.shutdown(wait=True)


async def test_timed_out_sync_task_late_driver_error_returns_connection_once() -> None:
    """
    Late driver error path still returns A's connection exactly once.

    If A's thread raises a driver error after the timeout, the connection is
    still returned exactly once and B is unaffected. The published result
    remains the timeout.
    """
    pool = FakeConnectionPool(size=2)
    driver_a = BlockingDriverRead(raise_on_finish=True)
    get_connection = make_connection_dependency(pool)

    def inbox_a(connection: FakeConnection = Depends(get_connection)) -> str:
        return driver_a.read(connection)

    def inbox_b(connection: FakeConnection = Depends(get_connection)) -> str:
        connection.reads.append("B-read")
        return f"B-delivered-on-{connection.name}"

    executor = ThreadPoolExecutor(max_workers=4)
    receiver = make_receiver(executor)
    try:
        result_a = await receiver.run_task(
            inbox_a,
            message("scenario.error_a", "task-a-error", timeout="0.2"),
        )
        assert result_a.is_err
        assert isinstance(result_a.error, TimeoutError)
        timeout_result = result_a.error

        result_b = await receiver.run_task(
            inbox_b,
            message("scenario.error_b", "task-b-error"),
        )
        assert not result_b.is_err
        assert result_b.return_value == "B-delivered-on-conn-1"

        driver_a.release.set()
        await pool.wait_for_return("conn-0")
        await receiver._wait_for_lingering_dependency_closures()

        # The timeout result object is untouched and still the reported error.
        assert result_a.error is timeout_result
        assert isinstance(result_a.error, TimeoutError)
        assert pool.returned == ["conn-1", "conn-0"]
        assert len(pool.returned) == len(set(pool.returned))
        assert pool.connections[1].reads == ["B-read"]
        assert pool.borrowed == {}
    finally:
        driver_a.release.set()
        executor.shutdown(wait=True)


async def test_worker_shutdown_drains_lingering_borrows_before_pool_close() -> None:
    """
    Shutdown drains lingering borrows before stopping the pool.

    During worker shutdown the outliving A segment finishes its teardown and
    returns its connection before the connection pool is stopped.
    """
    pool = FakeConnectionPool(size=2)
    driver_a = BlockingDriverRead(
        on_finish=lambda: pool.lifecycle.append(("a-thread-done", "conn-0")),
    )
    b_delivered = threading.Event()
    get_connection = make_connection_dependency(pool)

    saved_marker = _ResultSavedMarker("shutdown-a")
    broker = ControlledBroker().with_middlewares(saved_marker)

    @broker.task(task_name="shutdown.inbox_a")
    def inbox_a(connection: FakeConnection = Depends(get_connection)) -> str:
        return driver_a.read(connection)

    @broker.task(task_name="shutdown.inbox_b")
    def inbox_b(connection: FakeConnection = Depends(get_connection)) -> str:
        connection.reads.append("B-read")
        b_delivered.set()
        return "B-delivered"

    executor = ThreadPoolExecutor(max_workers=4)
    receiver = Receiver(
        broker,
        executor=executor,
        run_startup=False,
        max_async_tasks=2,
        on_exit=lambda _receiver: pool.close(),
    )

    message_a = broker.formatter.dumps(
        message("shutdown.inbox_a", "shutdown-a", timeout="0.2"),
    ).message
    message_b = broker.formatter.dumps(
        message("shutdown.inbox_b", "shutdown-b"),
    ).message
    broker.incoming.put_nowait(message_a)
    broker.incoming.put_nowait(message_b)

    finish_event = asyncio.Event()
    listen_task = asyncio.create_task(receiver.listen(finish_event))

    try:
        await _await_thread_event(driver_a.started)
        await _await_thread_event(b_delivered)
        # Wait until A's timeout result has been saved and is visible.
        await asyncio.wait_for(saved_marker.saved.wait(), timeout=3.0)

        # A's timeout is published, but its thread is still blocked and
        # its connection borrow must still be exclusive to A.
        assert pool.returned == ["conn-1"]
        assert "conn-0" in pool.borrowed

        async def release_driver_after_shutdown() -> None:
            await finish_event.wait()
            # Let the runner reach its shutdown drain before releasing.
            await asyncio.sleep(0.05)
            driver_a.release.set()

        release_task = asyncio.create_task(release_driver_after_shutdown())
        finish_event.set()

        await asyncio.wait_for(listen_task, timeout=5.0)
        await release_task

        assert pool.closed is True
        a_done_index = next(
            index
            for index, (kind, connection_name) in enumerate(pool.lifecycle)
            if kind == "a-thread-done" and connection_name == "conn-0"
        )
        return_a_index = next(
            index
            for index, (kind, connection_name) in enumerate(pool.lifecycle)
            if kind == "return" and connection_name == "conn-0"
        )
        close_index = next(
            index
            for index, (kind, _connection_name) in enumerate(pool.lifecycle)
            if kind == "close"
        )
        # The stuck thread finishes, its borrow is returned, and only then
        # is the connection pool stopped during worker shutdown.
        assert a_done_index < return_a_index < close_index
        assert pool.returned.count("conn-0") == 1
        assert pool.connections[1].reads == ["B-read"]
    finally:
        driver_a.release.set()
        if not listen_task.done():
            listen_task.cancel()
            await asyncio.gather(listen_task, return_exceptions=True)
        executor.shutdown(wait=True)


async def test_normal_sync_task_closes_dependency_before_run_task_returns() -> None:
    """Non-timeout sync tasks keep the immediate teardown ordering."""
    pool = FakeConnectionPool(size=1)
    teardown_event = asyncio.Event()
    get_connection = make_connection_dependency(pool, teardown_event)

    def inbox(connection: FakeConnection = Depends(get_connection)) -> str:
        assert connection.name == "conn-0"
        return "ok"

    executor = ThreadPoolExecutor(max_workers=2)
    receiver = make_receiver(executor)
    try:
        result = await receiver.run_task(
            inbox,
            message("normal.sync", "normal-sync"),
        )

        assert result.return_value == "ok"
        assert not result.is_err
        assert teardown_event.is_set()
        assert pool.returned == ["conn-0"]
        assert receiver._lingering_dependency_closures == set()
    finally:
        executor.shutdown(wait=True)


async def test_cancellable_async_timeout_closes_dependency_immediately() -> None:
    """Async tasks are cancelled by the timeout and keep immediate teardown."""
    teardown_event = asyncio.Event()

    async def get_async_connection() -> AsyncGenerator[Any, None]:
        try:
            yield object()
        finally:
            teardown_event.set()

    async def inbox(connection: Any = Depends(get_async_connection)) -> None:
        await asyncio.sleep(2.0)

    receiver = Receiver(ControlledBroker(), run_startup=False)
    result = await receiver.run_task(
        inbox,
        message("normal.async", "normal-async", timeout="0.2"),
    )

    assert result.is_err
    assert isinstance(result.error, TimeoutError)
    assert teardown_event.is_set()
    assert receiver._lingering_dependency_closures == set()
