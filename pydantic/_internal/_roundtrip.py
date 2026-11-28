"""Round-trip validation for generator functions wrapped with `validate_call`.

A cleaner hands readings to a warehouse one at a time. The warehouse confirms a
reading by sending the number of items it received, and the cleaner only asks the
device for the next reading once that confirmation has been validated.

The synchronous wrapper validates each yielded reading, each value sent back and the
total returned when the generator finishes. The asynchronous wrapper additionally
keeps the result of every confirmation keyed by the reading occurrence and a request
id, so that a warehouse task which timed out while waiting can retrieve the result of
the very same confirmation without driving the device a second time.
"""

from __future__ import annotations

import asyncio
import contextvars
import enum
from collections.abc import AsyncGenerator, Callable, Generator
from types import TracebackType
from typing import Any

import pydantic_core

from ..roundtrip import (
    AcknowledgementConflict,
    AcknowledgementError,
    Rescan,
    StaleAcknowledgement,
    StreamClosedError,
)

__all__ = (
    'Rescan',
    'AcknowledgementError',
    'AcknowledgementConflict',
    'StaleAcknowledgement',
    'StreamClosedError',
)


class _StreamState(enum.Enum):
    OPEN = 'open'
    CLOSING = 'closing'
    CLOSED = 'closed'


def _normalize_throw(typ: Any, value: Any, traceback: TracebackType | None) -> BaseException:
    """Normalize the arguments of `throw` / `athrow` into an exception instance."""
    if isinstance(typ, BaseException):
        if value is not None:
            raise TypeError('instance exception may not have a separate value')
        return typ
    if isinstance(typ, type) and issubclass(typ, BaseException):
        if value is None:
            return typ()
        if isinstance(value, BaseException):
            if type(value) is not typ and not isinstance(value, typ):
                raise TypeError('exception type does not match instance')
            return value
        return typ(value)
    raise TypeError('exceptions must derive from BaseException')


def _relocate_error(
    error: pydantic_core.ValidationError, prefix: tuple[Any, ...], title: str
) -> pydantic_core.ValidationError:
    """Rebuild a validation error, prefixing every error location with `prefix`."""
    details: list[pydantic_core.InitErrorDetails] = []
    for detail in error.errors():
        init_detail: pydantic_core.InitErrorDetails = {
            'type': detail['type'],
            'loc': prefix + tuple(detail.get('loc') or ()),
            'input': detail.get('input'),
        }
        if 'ctx' in detail:
            init_detail['ctx'] = detail['ctx']
        details.append(init_detail)
    return pydantic_core.ValidationError.from_exception_data(title, details)


class _SyncRoundtripGenerator:
    """Validator around a synchronous `Generator[Reading, Send, Return]`.

    `_occurrence` is the index of the reading currently waiting for a confirmation; it
    is `-1` before the first reading. Sending a value advances to the next occurrence,
    throwing (e.g. `Rescan`) produces a replacement reading for the same occurrence.
    """

    __slots__ = (
        '_generator',
        '_yield_validator',
        '_send_validator',
        '_return_validator',
        '_title',
        '_occurrence',
        '_closed',
    )

    def __init__(
        self,
        generator: Generator[Any, Any, Any],
        *,
        yield_validator: Callable[..., Any],
        send_validator: Callable[..., Any],
        return_validator: Callable[..., Any] | None,
        title: str,
    ) -> None:
        self._generator = generator
        self._yield_validator = yield_validator
        self._send_validator = send_validator
        self._return_validator = return_validator
        self._title = title
        self._occurrence = -1
        self._closed = False

    def __iter__(self) -> _SyncRoundtripGenerator:
        return self

    def __next__(self) -> Any:
        return self.asend(None)

    def send(self, value: Any) -> Any:
        return self.asend(value)

    def asend(self, value: Any) -> Any:
        """Validate `value`, send it to the generator and validate the next reading."""
        if self._closed:
            raise StopIteration
        if value is not None:
            try:
                value = self._send_validator(value)
            except pydantic_core.ValidationError as error:
                raise _relocate_error(error, ('input', self._occurrence), self._title) from error
        return self._step(lambda: self._generator.send(value), advance=True)

    def throw(self, typ: Any, value: Any = None, traceback: TracebackType | None = None) -> Any:
        """Throw into the generator and validate the replacement reading.

        The replacement takes the place of the current reading, so its occurrence and
        the scanning position do not change.
        """
        if self._closed:
            raise StopIteration
        exception = _normalize_throw(typ, value, traceback)
        return self._step(lambda: self._generator.throw(exception), advance=False)

    def close(self) -> None:
        """Close the underlying generator exactly once."""
        if self._closed:
            return
        self._closed = True
        self._generator.close()

    def _step(self, drive: Callable[[], Any], *, advance: bool) -> Any:
        try:
            raw_reading = drive()
        except StopIteration as stop:
            total = stop.value
            if self._return_validator is not None:
                try:
                    total = self._return_validator(total)
                except pydantic_core.ValidationError as error:
                    self._finalize()
                    raise _relocate_error(error, ('output',), self._title) from error
            self._finalize()
            raise StopIteration(total)
        except BaseException:
            self._finalize()
            raise

        occurrence = self._occurrence + 1 if advance else self._occurrence
        try:
            reading = self._yield_validator(raw_reading)
        except pydantic_core.ValidationError as error:
            self._finalize()
            raise _relocate_error(error, ('output', occurrence), self._title) from error
        self._occurrence = occurrence
        return reading

    def _finalize(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._generator.close()


class _Confirmation:
    """Result holder for one confirmation identified by occurrence and request id."""

    __slots__ = ('occurrence', 'request', 'origin_value', 'context', 'event', 'result', 'error')

    def __init__(self, occurrence: int, request: Any, origin_value: Any, context: contextvars.Context) -> None:
        self.occurrence = occurrence
        self.request = request
        self.origin_value = origin_value
        self.context = context
        self.event = asyncio.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class _AsyncRoundtripGenerator:
    """Validator around an `AsyncGenerator[Reading, Send]` with acknowledgement tracking.

    Every confirmation is identified by the reading occurrence and a warehouse request
    id. Confirmations run as independent tasks in the originating warehouse context and
    their outcome is cached: waiting again with the same key never drives the device or
    runs validation twice.
    """

    __slots__ = (
        '_generator',
        '_yield_validator',
        '_send_validator',
        '_title',
        '_state',
        '_occurrence',
        '_confirmations',
        '_driving',
        '_tasks',
    )

    def __init__(
        self,
        generator: AsyncGenerator[Any, Any],
        *,
        yield_validator: Callable[..., Any],
        send_validator: Callable[..., Any],
        title: str,
    ) -> None:
        self._generator = generator
        self._yield_validator = yield_validator
        self._send_validator = send_validator
        self._title = title
        self._state = _StreamState.OPEN
        self._occurrence = -1
        self._confirmations: dict[tuple[Any, Any], _Confirmation] = {}
        self._driving: set[_Confirmation] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    def __aiter__(self) -> _AsyncRoundtripGenerator:
        return self

    async def __anext__(self) -> Any:
        return await self.asend(None)

    @property
    def current_occurrence(self) -> int:
        """Occurrence number of the reading currently waiting for a confirmation."""
        return self._occurrence

    async def asend(self, value: Any) -> Any:
        """Advance the stream directly, validating the sent value and produced reading."""
        if self._state is _StreamState.CLOSED:
            raise StopAsyncIteration
        if value is not None:
            try:
                value = self._send_validator(value)
            except pydantic_core.ValidationError as error:
                raise _relocate_error(error, ('input', self._occurrence), self._title) from error
        return await self._step(lambda: self._generator.asend(value), advance=True)

    async def athrow(self, typ: Any, value: Any = None, traceback: TracebackType | None = None) -> Any:
        """Throw into the generator and validate the replacement reading.

        The replacement keeps the current occurrence, so the scanning position does not
        change.
        """
        if self._state is _StreamState.CLOSED:
            raise StopAsyncIteration
        exception = _normalize_throw(typ, value, traceback)
        return await self._step(lambda: self._generator.athrow(exception), advance=False)

    async def aclose(self) -> None:
        """Stop accepting confirmations, let in-flight ones finish, then close the stream."""
        if self._state is _StreamState.CLOSED:
            return
        self._state = _StreamState.CLOSING
        if self._driving:
            await asyncio.gather(*(confirmation.event.wait() for confirmation in tuple(self._driving)))
        self._state = _StreamState.CLOSED
        await self._generator.aclose()

    async def acknowledge(self, value: Any, *, occurrence: int, request: Any) -> Any:
        """Acknowledge a reading and return the validated result of that confirmation.

        A confirmation is identified by the reading occurrence and the warehouse request
        id. Repeating both with the same value joins the in-flight confirmation or returns
        its already computed result; validation never runs twice and the device is driven
        once. A different value for the same key raises `AcknowledgementConflict` and does
        not touch the device.

        Args:
            value: The value acknowledged by the warehouse, validated before reaching the
                generator.
            occurrence: The occurrence number of the reading being acknowledged.
            request: The warehouse request id.

        Returns:
            The validated reading yielded in response to the confirmation.
        """
        key = (occurrence, request)
        confirmation = self._confirmations.get(key)
        if confirmation is not None:
            if confirmation.origin_value != value:
                raise AcknowledgementConflict(
                    f'Request {request!r} already acknowledged reading occurrence {occurrence} '
                    f'with value {confirmation.origin_value!r}, got {value!r}'
                )
            return await self._wait_for(confirmation)

        if self._state is not _StreamState.OPEN:
            raise StreamClosedError('Cannot acknowledge a reading once the stream is closing')
        if occurrence != self._occurrence:
            raise StaleAcknowledgement(
                f'Reading occurrence {occurrence} is not waiting for a confirmation '
                f'(current occurrence is {self._occurrence})'
            )
        in_flight = next((candidate for candidate in self._driving if candidate.occurrence == occurrence), None)
        if in_flight is not None:
            raise AcknowledgementConflict(
                f'Reading occurrence {occurrence} already has an in-flight confirmation under request '
                f'{in_flight.request!r}'
            )

        confirmation = _Confirmation(occurrence, request, value, contextvars.copy_context())
        self._confirmations[key] = confirmation
        self._driving.add(confirmation)
        self._spawn(confirmation, value)
        return await self._wait_for(confirmation)

    def _spawn(self, confirmation: _Confirmation, value: Any) -> None:
        async def run() -> None:
            try:
                try:
                    validated = self._send_validator(value)
                except pydantic_core.ValidationError as error:
                    confirmation.error = _relocate_error(error, ('input', confirmation.occurrence), self._title)
                    return
                try:
                    raw_reading = await self._generator.asend(validated)
                except StopAsyncIteration:
                    confirmation.result = None
                    await self._finish()
                    return
                try:
                    confirmation.result = self._yield_validator(raw_reading)
                except pydantic_core.ValidationError as error:
                    confirmation.error = _relocate_error(error, ('output', confirmation.occurrence + 1), self._title)
                    await self._finish()
                    return
                self._occurrence = confirmation.occurrence + 1
            except BaseException as error:
                confirmation.error = error
                await self._finish()
            finally:
                self._driving.discard(confirmation)
                confirmation.event.set()
                self._tasks.discard(task)

        task = asyncio.get_running_loop().create_task(run(), context=confirmation.context)
        # Keep a strong reference so the task cannot be garbage collected while a caller is only
        # waiting on the confirmation event (e.g. after its own wait timed out).
        self._tasks.add(task)

    async def _wait_for(self, confirmation: _Confirmation) -> Any:
        await confirmation.event.wait()
        if confirmation.error is not None:
            raise confirmation.error
        return confirmation.result

    async def _finish(self) -> None:
        """Mark the stream dead and finalize the underlying generator once."""
        if self._state is _StreamState.CLOSED:
            return
        self._state = _StreamState.CLOSED
        await self._generator.aclose()

    async def _step(self, drive: Callable[[], Any], *, advance: bool) -> Any:
        try:
            raw_reading = await drive()
        except StopAsyncIteration:
            self._state = _StreamState.CLOSED
            raise
        except BaseException:
            await self._finish()
            raise

        occurrence = self._occurrence + 1 if advance else self._occurrence
        try:
            reading = self._yield_validator(raw_reading)
        except pydantic_core.ValidationError as error:
            await self._finish()
            raise _relocate_error(error, ('output', occurrence), self._title) from error
        self._occurrence = occurrence
        return reading
