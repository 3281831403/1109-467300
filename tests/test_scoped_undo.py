"""Scoped staged writes and upper-attempt retry requests.

The scenarios mirror a three-layer archive reader: an outer attempt opens a
whole archive, a middle attempt checks a partition, and an inner attempt reads a
single page.  Successful reads stage data which must survive until its enclosing
scope finishes, while retrying a layer first retracts everything that layer's
current attempt staged, newest write first, exactly once.
"""

import asyncio
import typing

import pytest

import tenacity
from tenacity import (
    AttemptManager,
    Retrying,
    RetryRequest,
    TryAgain,
    stop_after_attempt,
    wait_none,
)


class VersionChanged(Exception):
    pass


class DictionaryNotReady(Exception):
    pass


class Staging:
    def __init__(self) -> None:
        self.entries: list[tuple[str, typing.Any]] = []
        self.undo_log: list[typing.Any] = []
        self.published: list[typing.Any] = []

    def stage(self, kind: str, amount: typing.Any) -> None:
        self.entries.append((kind, amount))
        tenacity.add_undo(self.remove, kind, amount)

    def remove(self, kind: str, amount: typing.Any) -> None:
        self.undo_log.append(amount)
        for index in range(len(self.entries) - 1, -1, -1):
            if self.entries[index] == (kind, amount):
                del self.entries[index]
                return
        raise AssertionError(f"{kind} {amount!r} is not staged")

    def publish(self) -> None:
        self.published = [entry for entry in self.entries if entry[0] == "amount"]
        self.entries = []


class Archive:
    """A fake archive whose index version changes after the first read."""

    def __init__(self, staging: Staging) -> None:
        self.staging = staging
        self.version = 1
        self.open_calls = 0
        self.page_attempts: dict[int, int] = {}
        self.total_page_attempts: dict[int, int] = {}
        self.replay_enabled = False
        self.stale_request_replayed = False
        self.fail_progress_undo = False
        self.changed_at: VersionChanged | None = None
        self.retry_request: RetryRequest | None = None
        self.page_two_retried = False

    def open_archive(self, attempt: AttemptManager) -> None:
        self.outer_attempt = attempt
        self.open_calls += 1
        partition = Retrying(stop=stop_after_attempt(2), wait=wait_none(), reraise=True)

        def check_partition() -> None:
            partition_attempt = tenacity.current_attempt()
            with partition_attempt:
                self.check_partition(partition_attempt)

        partition(check_partition)
        self.staging.publish()

    def check_partition(self, attempt: AttemptManager) -> None:
        self.read_page(1)
        progress(self.staging, 1, self.fail_progress_undo)
        self.read_page(2)

    def read_page(self, page: int) -> None:
        retrying = Retrying(stop=stop_after_attempt(3), wait=wait_none(), reraise=True)

        def body() -> None:
            attempt = tenacity.current_attempt()
            with attempt:
                self.attempt_page(page, attempt)

        retrying(body)

    def attempt_page(self, page: int, attempt: AttemptManager) -> None:
        number = self.page_attempts.get(page, 0) + 1
        self.page_attempts[page] = number
        self.total_page_attempts[page] = self.total_page_attempts.get(page, 0) + 1
        if page == 2 and number == 1 and not self.page_two_retried:
            self.page_two_retried = True
            raise DictionaryNotReady("dictionary")
        amount = (12, 18)[page - 1] if self.version == 1 else (13, 19)[page - 1]
        self.staging.stage("amount", amount)
        if page == 2 and self.version == 1:
            self.version = 2
            changed = VersionChanged("archive index changed")
            self.changed_at = changed
            self.retry_request = attempt.make_retry_request(self.outer_attempt, changed)
            raise self.retry_request
        if (
            page == 1
            and self.version == 2
            and self.replay_enabled
            and not self.stale_request_replayed
        ):
            self.stale_request_replayed = True
            raise self.retry_request


def progress(staging: Staging, page: int, fail: bool) -> None:
    staging.entries.append(("progress", page))
    if fail:
        tenacity.add_undo(_failing_undo, staging, page)
    else:
        tenacity.add_undo(staging.remove, "progress", page)


def _failing_undo(staging: Staging, page: int) -> None:
    staging.undo_log.append(f"error:{page}")
    raise RuntimeError("cannot undo partition progress")


def test_archive_example_rolls_back_and_reopens() -> None:
    staging = Staging()
    archive = Archive(staging)
    retrying = Retrying(stop=stop_after_attempt(5), wait=wait_none(), reraise=True)

    def outer() -> None:
        attempt = tenacity.current_attempt()
        with attempt:
            archive.open_archive(attempt)

    retrying(outer)

    assert staging.published == [("amount", 13), ("amount", 19)]
    assert staging.entries == []
    assert archive.open_calls == 2
    assert archive.total_page_attempts[2] == 3
    assert staging.undo_log[:3] == [18, 1, 12]


def test_failed_undo_rolls_back_rest_and_keeps_original_error() -> None:
    staging = Staging()
    archive = Archive(staging)
    archive.fail_progress_undo = True
    retrying = Retrying(stop=stop_after_attempt(5), wait=wait_none(), reraise=True)

    def outer() -> None:
        attempt = tenacity.current_attempt()
        with attempt:
            archive.open_archive(attempt)

    with pytest.raises(VersionChanged) as caught:
        retrying(outer)

    error = caught.value
    assert error is archive.changed_at
    assert error.__traceback__ is not None
    # The amount staged before the failed marker is still retracted; only the
    # marker whose undo itself failed remains.
    assert ("amount", 12) not in staging.entries
    assert "error:1" in staging.undo_log
    assert archive.open_calls == 1
    errors = getattr(error, "rollback_errors", [])
    assert any(isinstance(item, RuntimeError) for item in errors)


def test_stale_request_aborts_without_extra_open() -> None:
    staging = Staging()
    archive = Archive(staging)
    archive.replay_enabled = True
    retrying = Retrying(stop=stop_after_attempt(5), wait=wait_none(), reraise=True)

    def outer() -> None:
        attempt = tenacity.current_attempt()
        with attempt:
            archive.open_archive(attempt)

    with pytest.raises(VersionChanged) as caught:
        retrying(outer)

    assert caught.value is archive.changed_at
    assert archive.open_calls == 2
    # Round 1's write was retracted once and must never be retracted again.
    assert staging.undo_log.count(12) == 1
    assert staging.undo_log.count(13) == 1
    assert staging.entries == []


def test_direct_async_call_supports_requests() -> None:
    calls = 0
    undo: list[str] = []

    async def outer_body() -> None:
        nonlocal calls
        calls += 1
        attempt = tenacity.current_attempt()
        with attempt:
            tenacity.add_undo(undo.append, f"outer-{calls}")

            async def inner_body() -> None:
                inner = tenacity.current_attempt()
                with inner:
                    tenacity.add_undo(undo.append, f"inner-{calls}")
                    if calls == 1:
                        raise inner.make_retry_request(attempt, ValueError("redo"))

            await tenacity.AsyncRetrying(
                stop=stop_after_attempt(2), wait=wait_none(), reraise=True
            )(inner_body)

    async def outer() -> None:
        await tenacity.AsyncRetrying(
            stop=stop_after_attempt(2), wait=wait_none(), reraise=True
        )(outer_body)

    asyncio.run(outer())
    assert calls == 2
    # The outer attempt's redo retracts the whole attempt, newest write first.
    assert undo == ["inner-1", "outer-1"]


def test_try_again_without_scopes_still_retries() -> None:
    attempts = 0

    @tenacity.retry(stop=stop_after_attempt(3), wait=wait_none())
    def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TryAgain
        return "ok"

    assert flaky() == "ok"
    assert attempts == 3


def test_stop_after_one_with_reraise_reports_original_and_no_writes() -> None:
    staging = Staging()
    archive = Archive(staging)

    def outer() -> None:
        attempt = tenacity.current_attempt()
        with attempt:
            archive.open_archive(attempt)

    with pytest.raises(VersionChanged) as caught:
        tenacity.Retrying(stop=stop_after_attempt(1), wait=wait_none(), reraise=True)(
            outer
        )

    assert caught.value is archive.changed_at
    assert staging.entries == []
    assert staging.published == []
    assert archive.open_calls == 1


def test_retry_error_without_reraise_still_rolls_back() -> None:
    staging = Staging()
    archive = Archive(staging)

    def outer() -> None:
        attempt = tenacity.current_attempt()
        with attempt:
            archive.open_archive(attempt)

    with pytest.raises(tenacity.RetryError):
        tenacity.Retrying(stop=stop_after_attempt(1), wait=wait_none())(outer)

    assert staging.entries == []
    assert staging.published == []


def test_for_attempt_with_pattern_supports_scoped_undo() -> None:
    staging = Staging()
    retrying = Retrying(stop=stop_after_attempt(3), wait=wait_none(), reraise=True)
    attempts = 0

    def body() -> None:
        nonlocal attempts
        attempts += 1
        staging.stage("amount", attempts)
        if attempts < 3:
            raise ValueError("retry")

    for attempt in retrying:
        with attempt:
            body()

    assert attempts == 3
    # Each failed attempt is retracted when it ends, in write order.
    assert staging.undo_log == [1, 2]
    assert staging.entries == [("amount", 3)]


def test_nested_scopes_roll_back_newest_write_first() -> None:
    order: list[str] = []
    raised = False

    def outer_body() -> None:
        tenacity.add_undo(order.append, "outer-1")

        def middle_body() -> None:
            middle = tenacity.current_attempt()
            tenacity.add_undo(order.append, "middle-1")

            def inner_body() -> None:
                nonlocal raised
                inner = tenacity.current_attempt()
                with inner:
                    tenacity.add_undo(order.append, "inner-1")
                    tenacity.add_undo(order.append, "inner-2")
                    if not raised:
                        raised = True
                        raise inner.make_retry_request(middle, ValueError("redo"))

            for inner_attempt in Retrying(
                stop=stop_after_attempt(3), wait=wait_none(), reraise=True
            ):
                with inner_attempt:
                    inner_body()

        for middle_attempt in Retrying(
            stop=stop_after_attempt(2), wait=wait_none(), reraise=True
        ):
            with middle_attempt:
                middle_body()

        # Only the redone attempt's writes were retracted; the outer attempt's
        # write is still staged and is not part of that rollback.
        assert order == ["inner-2", "inner-1", "middle-1"]

    for attempt in Retrying(stop=stop_after_attempt(2), wait=wait_none(), reraise=True):
        with attempt:
            outer_body()
