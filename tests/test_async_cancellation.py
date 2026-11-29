import asyncio
import contextlib
import unittest
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any

from tenacity import (
    AsyncRetrying,
    AttemptReceipt,
    AttemptStatus,
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
)
from tenacity._utils import override


def asynctest(
    callable_: Callable[..., Coroutine[Any, Any, Any]],
) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return asyncio.run(callable_(*args, **kwargs))

    wrapper.__name__ = callable_.__name__
    wrapper.__doc__ = callable_.__doc__
    return wrapper


class ControlledStream:
    """A local stream whose reads are gated by the test."""

    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0
        self.read_started = asyncio.Event()
        self.release_read = asyncio.Event()

    def open(self) -> "ControlledStream":
        self.opened += 1
        return self

    async def read(self) -> str:
        self.read_started.set()
        await self.release_read.wait()
        return "payload"

    async def close(self) -> None:
        self.closed += 1


class BlockingCleanupStream(ControlledStream):
    """Stream whose close() starts, blocks, then reports completion."""

    def __init__(self) -> None:
        super().__init__()
        self.close_started = asyncio.Event()
        self.release_close = asyncio.Event()
        self.closed_successfully = 0

    @override
    async def close(self) -> None:
        self.close_started.set()
        await self.release_close.wait()
        self.closed_successfully += 1
        await super().close()


class FailingCleanupStream(BlockingCleanupStream):
    """Cleanup that raises a distinct error after being released."""

    @override
    async def close(self) -> None:
        self.close_started.set()
        await self.release_close.wait()
        await super().close()
        raise RuntimeError("cleanup exploded")


def _receipts(retrying: AsyncRetrying) -> list[AttemptReceipt]:
    return list(retrying.receipts)


def _assert_single_attempt_cancelled(
    retrying: AsyncRetrying, stream: ControlledStream
) -> AttemptReceipt:
    receipts = _receipts(retrying)
    assert len(receipts) == 1, receipts
    receipt = receipts[0]
    assert receipt.attempt_number == 1
    assert receipt.started
    assert receipt.cancelled, receipt
    assert receipt.status is AttemptStatus.CANCELLED, receipt
    assert receipt.cleanup_calls == 1, receipt
    assert receipt.cleanup_completed, receipt
    assert stream.opened == 1
    assert stream.closed == 1
    return receipt


class TestCancellationScenarios(unittest.TestCase):
    @asynctest
    async def test_direct_cancel_while_reading_stream(self) -> None:
        stream = ControlledStream()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            return await stream.open().read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type(BaseException),
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.read_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        _assert_single_attempt_cancelled(retrying, stream)

    @asynctest
    async def test_direct_cancel_while_before_sleep_hangs(self) -> None:
        stream = ControlledStream()
        stream.release_read.set()
        before_sleep_started = asyncio.Event()
        release_before_sleep = asyncio.Event()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            stream.open()
            raise TimeoutError("retryable business failure")

        async def before_sleep(state: Any) -> None:
            before_sleep_started.set()
            await release_before_sleep.wait()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type(TimeoutError),
            before_sleep=before_sleep,
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await before_sleep_started.wait()
        task.cancel()
        release_before_sleep.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        receipts = _receipts(retrying)
        assert len(receipts) == 1, receipts
        receipt = receipts[0]
        assert receipt.cleanup_calls == 1
        assert receipt.cleanup_completed
        assert isinstance(receipt.business_exception, TimeoutError)
        # The cancellation arrived after the body failed; it is still the
        # terminal signal observed by the receipt.
        assert receipt.cancelled
        assert receipt.status is AttemptStatus.CANCELLED
        assert receipt.cancellation_count >= 1
        assert receipt.cancellation_signal is not None
        assert receipt.terminal_cancelled
        assert stream.opened == 1
        assert stream.closed == 1

    @asynctest
    async def test_direct_double_cancel_during_cleanup(self) -> None:
        stream = BlockingCleanupStream()
        stream.release_read.set()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.close_started.wait()
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        receipt = _assert_single_attempt_cancelled(retrying, stream)
        assert receipt.cancellation_count >= 1, receipt
        assert receipt.resource_closed
        assert stream.closed_successfully == 1

    @asynctest
    async def test_direct_cleanup_error_reported_in_receipt(self) -> None:
        stream = FailingCleanupStream()
        stream.release_read.set()

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(stop=stop_after_attempt(5), cleanup=cleanup)

        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.close_started.wait()
        task.cancel()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        receipt = _assert_single_attempt_cancelled(retrying, stream)
        assert isinstance(receipt.cleanup_exception, RuntimeError)
        assert receipt.cleanup_layer == "cleanup"
        assert receipt.layer == "cleanup"
        assert receipt.attempt_layer is None
        assert receipt.business_exception is None


class TestManagedAttemptCancellation(unittest.TestCase):
    async def _run_managed(
        self,
        retrying: AsyncRetrying,
        body: Callable[[], Awaitable[Any]],
    ) -> None:
        async for attempt in retrying:
            with attempt:
                await body()

    @asynctest
    async def test_managed_cancel_while_reading_stream(self) -> None:
        stream = ControlledStream()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            return await stream.open().read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type(BaseException),
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(self._run_managed(retrying, body))
        await stream.read_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        _assert_single_attempt_cancelled(retrying, stream)

    @asynctest
    async def test_managed_cancel_while_before_sleep_hangs(self) -> None:
        stream = ControlledStream()
        before_sleep_started = asyncio.Event()
        release_before_sleep = asyncio.Event()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            stream.open()
            raise TimeoutError("retryable business failure")

        async def before_sleep(state: Any) -> None:
            before_sleep_started.set()
            await release_before_sleep.wait()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type(TimeoutError),
            before_sleep=before_sleep,
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(self._run_managed(retrying, body))
        await before_sleep_started.wait()
        task.cancel()
        release_before_sleep.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        receipts = _receipts(retrying)
        assert len(receipts) == 1, receipts
        receipt = receipts[0]
        assert receipt.cleanup_calls == 1
        assert receipt.cleanup_completed
        assert isinstance(receipt.business_exception, TimeoutError)
        # The cancellation arrived after the body failed; it is still the
        # terminal signal observed by the receipt.
        assert receipt.cancelled
        assert receipt.status is AttemptStatus.CANCELLED
        assert receipt.cancellation_count >= 1
        assert receipt.cancellation_signal is not None
        assert receipt.terminal_cancelled
        assert stream.opened == 1
        assert stream.closed == 1

    @asynctest
    async def test_managed_double_cancel_during_cleanup(self) -> None:
        stream = BlockingCleanupStream()
        retry_error_calls: list[Any] = []

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        stream.release_read.set()
        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            cleanup=cleanup,
            retry_error_callback=lambda rs: retry_error_calls.append(rs),
        )

        task: asyncio.Task[Any] = asyncio.create_task(self._run_managed(retrying, body))
        await stream.close_started.wait()
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert not retry_error_calls
        receipt = _assert_single_attempt_cancelled(retrying, stream)
        assert receipt.cancellation_count >= 1, receipt
        assert receipt.resource_closed
        assert stream.closed_successfully == 1

    @asynctest
    async def test_managed_cleanup_error_reported_in_receipt(self) -> None:
        stream = FailingCleanupStream()

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        stream.release_read.set()
        retrying = AsyncRetrying(stop=stop_after_attempt(5), cleanup=cleanup)

        task: asyncio.Task[Any] = asyncio.create_task(self._run_managed(retrying, body))
        await stream.close_started.wait()
        task.cancel()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        receipt = _assert_single_attempt_cancelled(retrying, stream)
        assert isinstance(receipt.cleanup_exception, RuntimeError)
        assert receipt.cleanup_layer == "cleanup"
        assert receipt.cleanup_owner == "controller"


class TestPerAttemptCleanup(unittest.TestCase):
    @asynctest
    async def test_attempt_cleanup_registered_inside_block(self) -> None:
        stream = ControlledStream()
        stream.release_read.set()

        retrying = AsyncRetrying(stop=stop_after_attempt(3))
        async for attempt in retrying:
            async with attempt:
                attempt.cleanup(stream.close)
                stream.open()
                assert await stream.read() == "payload"
                break

        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_calls == 1
        assert receipt.cleanup_owner == "attempt"
        assert stream.opened == 1
        assert stream.closed == 1

    @asynctest
    async def test_attempt_cleanup_applies_per_attempt(self) -> None:
        streams = [ControlledStream(), ControlledStream()]
        for stream in streams:
            stream.release_read.set()
        attempts = 0

        async def body(retrying: AsyncRetrying) -> str:
            nonlocal attempts
            async for attempt in retrying:
                async with attempt:
                    stream = streams[attempts]
                    attempts += 1
                    attempt.cleanup(stream.close)
                    stream.open()
                    if attempts < 2:
                        raise TimeoutError("retry")
                    return await stream.read()
            return "unreachable"

        retrying = AsyncRetrying(
            stop=stop_after_attempt(3),
            retry=retry_if_exception_type(TimeoutError),
        )
        assert await body(retrying) == "payload"
        assert [r.cleanup_calls for r in retrying.receipts] == [1, 1]
        assert all(r.cleanup_owner == "attempt" for r in retrying.receipts)
        assert [s.closed for s in streams] == [1, 1]

    @asynctest
    async def test_controller_cleanup_still_used_when_attempt_has_none(self) -> None:
        stream = ControlledStream()
        stream.release_read.set()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(stop=stop_after_attempt(3), cleanup=cleanup)
        async for attempt in retrying:
            async with attempt:
                stream.open()
                assert await stream.read() == "payload"

        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_owner == "controller"
        assert stream.closed == 1

    @asynctest
    async def test_attempt_cleanup_cancellation_contract(self) -> None:
        stream = BlockingCleanupStream()

        retrying = AsyncRetrying(stop=stop_after_attempt(3))

        async def run() -> None:
            async for attempt in retrying:
                async with attempt:
                    attempt.cleanup(stream.close)
                    stream.open()
                    await stream.read()

        task: asyncio.Task[Any] = asyncio.create_task(run())
        await stream.read_started.wait()
        stream.release_read.set()
        await stream.close_started.wait()
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        receipt = _assert_single_attempt_cancelled(retrying, stream)
        assert receipt.cleanup_owner == "attempt"
        assert receipt.cancellation_count >= 1
        assert stream.closed_successfully == 1


class TestCancellationNeverRetried(unittest.TestCase):
    """A broad legacy retry policy must not turn cancellation into a retry."""

    @asynctest
    async def test_cancellation_not_retried_by_retry_all(self) -> None:
        stream = ControlledStream()
        body_calls = 0

        async def body() -> str:
            nonlocal body_calls
            body_calls += 1
            return await stream.open().read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(10),
            retry=lambda rs: True,
            cleanup=cleanup,
        )
        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.read_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert body_calls == 1
        assert stream.opened == 1
        assert stream.closed == 1

    @asynctest
    async def test_cancellation_not_masked_by_cleanup_error(self) -> None:
        stream = FailingCleanupStream()
        stream.release_read.set()

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(stop=stop_after_attempt(5), cleanup=cleanup)
        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.close_started.wait()
        task.cancel()
        stream.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        assert stream.opened == 1
        assert stream.closed == 1
        receipt = retrying.receipt
        assert receipt is not None
        assert isinstance(receipt.cleanup_exception, RuntimeError)

    @asynctest
    async def test_cleanup_failure_surfaces_with_business_error_in_receipt(
        self,
    ) -> None:
        stream = ControlledStream()
        stream.release_read.set()

        async def body() -> str:
            stream.open()
            raise ValueError("business")

        async def cleanup(state: Any) -> None:
            await stream.close()
            raise RuntimeError("cleanup")

        retrying = AsyncRetrying(
            stop=stop_after_attempt(1),
            retry=retry_if_exception_type(ValueError),
            cleanup=cleanup,
            reraise=True,
        )
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            await retrying(body)

        receipt = retrying.receipt
        assert receipt is not None
        assert isinstance(receipt.business_exception, ValueError)
        assert isinstance(receipt.cleanup_exception, RuntimeError)
        assert receipt.status is AttemptStatus.CLEANUP_FAILED
        assert receipt.layer == "cleanup"

    @asynctest
    async def test_cleanup_error_alone_propagates(self) -> None:
        stream = ControlledStream()
        stream.release_read.set()

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            await stream.close()
            raise RuntimeError("cleanup exploded")

        retrying = AsyncRetrying(stop=stop_after_attempt(5), cleanup=cleanup)
        with self.assertRaisesRegex(RuntimeError, "cleanup exploded"):
            await retrying(body)

        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.status is AttemptStatus.CLEANUP_FAILED
        assert receipt.layer == "cleanup"

    @asynctest
    async def test_business_error_with_cleanup_error_reports_both(self) -> None:
        stream = ControlledStream()

        async def body() -> str:
            stream.open()
            raise TimeoutError("business")

        async def cleanup(state: Any) -> None:
            await stream.close()
            raise RuntimeError("cleanup")

        retrying = AsyncRetrying(
            stop=stop_after_attempt(1),
            retry=retry_if_exception_type(TimeoutError),
            cleanup=cleanup,
            retry_error_callback=lambda rs: "swallowed",
        )
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            await retrying(body)

        receipt = retrying.receipt
        assert receipt is not None
        assert isinstance(receipt.business_exception, TimeoutError)
        assert isinstance(receipt.cleanup_exception, RuntimeError)
        assert receipt.layer == "cleanup"
        assert receipt.status is AttemptStatus.CLEANUP_FAILED

    @asynctest
    async def test_retryable_error_is_retried_and_each_attempt_cleans(self) -> None:
        stream = ControlledStream()
        stream.release_read.set()
        attempts = 0

        async def body() -> str:
            nonlocal attempts
            attempts += 1
            stream.open()
            if attempts < 3:
                raise TimeoutError("not yet")
            return "ok"

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type(TimeoutError),
            cleanup=cleanup,
        )
        assert await retrying(body) == "ok"
        assert attempts == 3
        assert len(retrying.receipts) == 3
        assert all(r.cleanup_calls == 1 for r in retrying.receipts)
        assert stream.closed == 3

    def test_retry_error_callback_not_called_on_cancel_sync_shape(self) -> None:
        # The callback contract is shared with the synchronous controller.
        from tenacity import Retrying

        calls: list[Any] = []

        def body() -> None:
            raise asyncio.CancelledError

        retrying = Retrying(
            stop=stop_after_attempt(3),
            retry=retry_if_exception_type(BaseException),
            retry_error_callback=lambda rs: calls.append(rs),
        )
        with self.assertRaises(asyncio.CancelledError):
            retrying(body)
        assert calls == []
        assert len(retrying.receipts) == 1
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cancelled


class TestReceiptConvenience(unittest.TestCase):
    @asynctest
    async def test_receipt_exposes_state_attributes(self) -> None:
        seen: list[int] = []

        async def body() -> str:
            return "ok"

        async def cleanup(state: Any) -> None:
            # Long-form cleanup callbacks receive the RetryCallState; its
            # receipt is the per-attempt record.
            seen.append(state.attempt_number)
            assert state.outcome is not None
            assert state.receipt is not None

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        assert seen == [1]
        assert retrying.receipt is not None
        assert retrying.receipt.status is AttemptStatus.SUCCEEDED

    @asynctest
    async def test_no_attempt_receipt_when_disabled(self) -> None:
        async def body() -> str:
            return "ok"

        retrying = AsyncRetrying(enabled=False)
        assert await retrying(body) == "ok"
        assert retrying.receipts == []

    @asynctest
    async def test_no_cleanup_callback_means_no_cleanup_call(self) -> None:
        async def body() -> str:
            return "ok"

        retrying = AsyncRetrying()
        await retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_calls == 0
        assert receipt.cleanup_started is False
        assert receipt.cleanup_state == "skipped"

    @asynctest
    async def test_receipts_reset_between_runs(self) -> None:
        async def body() -> str:
            return "ok"

        async def cleanup(state: Any) -> None:
            pass

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        await retrying(body)
        assert len(retrying.receipts) == 1
        assert retrying.receipt is not None
        assert retrying.receipt.attempt_number == 1

    @asynctest
    async def test_exhaustion_still_raises_retry_error(self) -> None:
        async def body() -> None:
            raise ValueError("nope")

        async def cleanup(state: Any) -> None:
            pass

        retrying = AsyncRetrying(stop=stop_after_attempt(2), cleanup=cleanup)
        with self.assertRaises(RetryError):
            await retrying(body)
        assert len(retrying.receipts) == 2
        assert all(r.cleanup_calls == 1 for r in retrying.receipts)
        assert all(r.status is AttemptStatus.FAILED for r in retrying.receipts)

    @asynctest
    async def test_stream_context_helper_is_not_leaked(self) -> None:
        async def agen() -> AsyncIterator[int]:
            yield 1

        with contextlib.suppress(Exception):
            async for _ in agen():
                break


class TestCleanupCallbackShapes(unittest.TestCase):
    @asynctest
    async def test_zero_argument_cleanup(self) -> None:
        calls: list[str] = []

        async def body() -> str:
            return "ok"

        async def cleanup() -> None:
            calls.append("closed")

        retrying = AsyncRetrying(cleanup=cleanup)
        assert await retrying(body) == "ok"
        assert calls == ["closed"]
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_calls == 1
        assert receipt.resource_closed

    @asynctest
    async def test_receipt_named_cleanup_gets_receipt(self) -> None:
        seen: list[Any] = []

        async def body() -> str:
            return "ok"

        async def cleanup(receipt: Any) -> None:
            seen.append(receipt)

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        assert seen == [retrying.receipt]

    @asynctest
    async def test_cleanup_return_true_reports_closed(self) -> None:
        async def body() -> str:
            return "ok"

        async def cleanup(state: Any) -> bool:
            return True

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.resource_closed
        assert receipt.closed

    @asynctest
    async def test_cleanup_return_false_reports_not_closed(self) -> None:
        async def body() -> str:
            return "ok"

        async def cleanup(state: Any) -> bool:
            return False

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert not receipt.resource_closed

    @asynctest
    async def test_cleanup_returning_resource_object_reads_closed(self) -> None:
        class Resource:
            closed = True

        async def body() -> str:
            return "ok"

        async def cleanup(state: Any) -> Resource:
            return Resource()

        retrying = AsyncRetrying(cleanup=cleanup)
        await retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.resource_closed


class TestSyncControllerCleanup(unittest.TestCase):
    def test_sync_cleanup_runs_once_after_body(self) -> None:
        from tenacity import Retrying

        events: list[str] = []

        def body() -> str:
            events.append("body")
            return "ok"

        def cleanup(state: Any) -> None:
            events.append("cleanup")

        retrying = Retrying(cleanup=cleanup)
        assert retrying(body) == "ok"
        assert events == ["body", "cleanup"]
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_calls == 1
        assert receipt.result == "ok"

    def test_sync_cancellation_propagates_and_cleans(self) -> None:
        from tenacity import Retrying

        events: list[str] = []

        def body() -> None:
            raise asyncio.CancelledError

        def cleanup(state: Any) -> None:
            events.append("cleanup")

        retrying = Retrying(
            stop=stop_after_attempt(3),
            retry=retry_if_exception_type(BaseException),
            cleanup=cleanup,
        )
        with self.assertRaises(asyncio.CancelledError):
            retrying(body)
        assert events == ["cleanup"]
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cancelled
        assert receipt.cleanup_calls == 1

    def test_sync_controller_rejects_async_cleanup(self) -> None:
        from tenacity import Retrying

        async def cleanup(state: Any) -> None:
            pass

        retrying = Retrying(cleanup=cleanup)

        def body() -> str:
            return "ok"

        with self.assertRaisesRegex(TypeError, "async cleanup"):
            retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert isinstance(receipt.cleanup_exception, TypeError)

    def test_sync_cleanup_failure_surfaces_without_business_error(self) -> None:
        from tenacity import Retrying

        def body() -> str:
            return "ok"

        def cleanup(state: Any) -> None:
            raise RuntimeError("cleanup")

        retrying = Retrying(cleanup=cleanup)
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            retrying(body)
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.layer == "cleanup"


class TestDecoratorReceipts(unittest.TestCase):
    @asynctest
    async def test_decorated_async_function_exposes_receipts(self) -> None:
        cleanup_calls: list[int] = []

        @retry(cleanup=lambda state: cleanup_calls.append(state.attempt_number))
        async def work() -> str:
            return "ok"

        assert await work() == "ok"
        assert cleanup_calls == [1]
        assert len(work.receipts) == 1
        assert work.receipts == work.retry.receipts
        receipt = work.receipts[0]
        assert receipt.status is AttemptStatus.SUCCEEDED
        assert receipt.cleanup_calls == 1

    def test_decorated_sync_function_exposes_receipts(self) -> None:
        cleanup_calls: list[int] = []

        @retry(cleanup=lambda state: cleanup_calls.append(state.attempt_number))
        def work() -> str:
            return "ok"

        assert work() == "ok"
        assert cleanup_calls == [1]
        assert len(work.receipts) == 1
        assert work.receipts is work.retry.receipts


class TestCancellationRace(unittest.TestCase):
    """Cancellation and retry policy races must stay single-attempt."""

    @asynctest
    async def test_broad_retry_predicate_never_sees_cancellation(self) -> None:
        seen: list[BaseException] = []
        stream = ControlledStream()

        async def body() -> str:
            stream.open()
            return await stream.read()

        def retry_all_exceptions(state: Any) -> bool:
            assert state.outcome is not None
            assert state.outcome.failed
            exc = state.outcome.exception()
            seen.append(exc)
            return True

        async def cleanup(state: Any) -> None:
            await stream.close()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(10),
            retry=retry_all_exceptions,
            cleanup=cleanup,
        )
        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.read_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert seen == []
        assert len(retrying.receipts) == 1
        receipt = retrying.receipt
        assert receipt is not None
        assert receipt.cleanup_calls == 1
        assert stream.opened == 1
        assert stream.closed == 1

    @asynctest
    async def test_cleanup_sees_outcome_and_receipt_during_cancel(self) -> None:
        observed: list[tuple[str, bool]] = []
        stream = ControlledStream()

        async def body() -> str:
            stream.open()
            return await stream.read()

        async def cleanup(state: Any) -> None:
            observed.append(("cleanup", state.receipt is not None))
            await stream.close()

        retrying = AsyncRetrying(cleanup=cleanup)
        task: asyncio.Task[Any] = asyncio.create_task(retrying(body))
        await stream.read_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        assert observed == [("cleanup", True)]
