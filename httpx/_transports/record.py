"""
Recording and replay transports for HTTP interactions.

The transports in this module are intended for capture tests.  A local
stand-in transport produces an HTTP exchange, ``RecordingTransport`` saves
it, and ``ReplayTransport`` later serves the same exchange from the saved
data without any network access.

Each request is associated with a business ID and an occurrence number,
normally supplied through request extensions::

    request = client.build_request(
        "GET",
        "https://example.org/report",
        extensions={"business_id": "A", "occurrence": 1},
    )

A stand-in may declare that the current step waits for another recorded
interaction to reach a particular position::

    await recorder.wait_for("B", 1, direction="request", chunk=1)

Named checkpoints are also supported, which is useful when the wait is for
a semantic confirmation rather than a raw chunk::

    recorder.checkpoint("B-confirmed")
    await recorder.wait_for(name="B-confirmed")

Waits are stored as part of the recording.  Replay enforces them but does
not require the stand-in to run again.  Interactions without a dependency
are free to be started in a different order.
"""

from __future__ import annotations

import base64
import contextvars
import json
import typing
from dataclasses import dataclass, field

import anyio

from .._exceptions import (
    MissingConfirmationError,
    RecordReplayError,
    RecordingError,
    ReplayError,
    ReplayInteractionNotFoundError,
    ReplayMismatchError,
    ReplayMissingConfirmationError,
)
from .._models import Request, Response
from .._types import AsyncByteStream
from .base import AsyncBaseTransport

__all__ = [
    "AsyncRecordTransport",
    "AsyncRecordingTransport",
    "AsyncReplayTransport",
    "Position",
    "RecordTransport",
    "Recording",
    "RecordingTransport",
    "ReplayTransport",
    "load_recording",
]

REQUEST = "request"
RESPONSE = "response"
DIRECTIONS = (REQUEST, RESPONSE)

BUSINESS_ID_EXTENSION = "business_id"
OCCURRENCE_EXTENSION = "occurrence"

_METADATA_KEYS = {
    "business_id": (
        "business_id",
        "business-id",
        "business",
        "interaction_id",
        "interaction-id",
        "httpx_business_id",
        "httpx-business-id",
    ),
    "occurrence": (
        "occurrence",
        "occurrence_index",
        "occurrence-index",
        "occurrence_number",
        "occurrence-number",
        "httpx_occurrence",
        "httpx-occurrence",
    ),
}

_HEADER_KEYS = {
    "business_id": ("x-business-id", "x-httpx-business-id"),
    "occurrence": ("x-occurrence", "x-httpx-occurrence"),
}


def _b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64decode(data: str) -> bytes:
    return base64.b64decode(data.encode("ascii"))


def _json_safe(value: typing.Any) -> typing.Any:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return None
    return value


@dataclass(frozen=True)
class Position:
    """
    A position inside a recorded interaction.

    ``direction`` is either ``"request"`` or ``"response"``, and ``chunk``
    is the zero based index of the chunk in that direction.
    """

    business_id: str
    occurrence: int
    direction: str = RESPONSE
    chunk: int = 0

    def __post_init__(self) -> None:
        if self.direction not in DIRECTIONS:
            raise ValueError(
                "The direction must be either 'request' or 'response'."
            )

    @property
    def chunk_number(self) -> int:
        return self.chunk + 1

    def to_dict(self) -> dict[str, typing.Any]:
        return {
            "business_id": self.business_id,
            "occurrence": self.occurrence,
            "direction": self.direction,
            "chunk": self.chunk,
        }

    @classmethod
    def from_dict(cls, data: typing.Mapping[str, typing.Any]) -> Position:
        return cls(
            business_id=str(data["business_id"]),
            occurrence=int(data["occurrence"]),
            direction=str(data.get("direction", RESPONSE)),
            chunk=int(data.get("chunk", 0)),
        )

    def __str__(self) -> str:
        return (
            f"business {self.business_id!r} occurrence {self.occurrence} "
            f"{self.direction} chunk {self.chunk}"
        )


def _position(
    business_id: str | tuple[typing.Any, ...] | Position,
    occurrence: int | None = None,
    *,
    direction: str = RESPONSE,
    chunk: int = 0,
) -> Position:
    if isinstance(business_id, Position):
        return business_id
    if isinstance(business_id, tuple):
        if len(business_id) == 2:
            business_id, occurrence = business_id
        elif len(business_id) == 3:
            business_id, occurrence, chunk = business_id
        elif len(business_id) == 4:
            business_id, occurrence, direction, chunk = business_id
        else:
            raise TypeError("A position tuple needs 2, 3, or 4 items.")
    if occurrence is None:
        raise TypeError("A position needs a business ID and an occurrence.")
    return Position(
        business_id=str(business_id),
        occurrence=int(occurrence),
        direction=direction,
        chunk=int(chunk),
    )


@dataclass
class RecordedInteraction:
    business_id: str
    occurrence: int
    method: str
    url: str
    request_headers: list[list[str]] = field(default_factory=list)
    steps: list[dict[str, typing.Any]] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, int]:
        return (self.business_id, self.occurrence)

    def to_dict(self) -> dict[str, typing.Any]:
        return {
            "business_id": self.business_id,
            "occurrence": self.occurrence,
            "method": self.method,
            "url": self.url,
            "request_headers": self.request_headers,
            "steps": self.steps,
        }

    @classmethod
    def from_dict(
        cls, data: typing.Mapping[str, typing.Any]
    ) -> RecordedInteraction:
        return cls(
            business_id=str(data["business_id"]),
            occurrence=int(data["occurrence"]),
            method=str(data.get("method", "GET")),
            url=str(data.get("url", "")),
            request_headers=[
                [str(item[0]), str(item[1])]
                for item in data.get("request_headers", [])
            ],
            steps=[dict(step) for step in data.get("steps", [])],
        )


class Recording:
    """
    The interactions captured by a ``RecordingTransport``.

    A recording may be serialised with ``to_json()``, or written to and
    read from a file with ``save()`` and ``load()``.
    """

    VERSION = 1

    def __init__(
        self, interactions: typing.Iterable[RecordedInteraction] | None = None
    ) -> None:
        self.interactions = list(interactions or [])

    def __len__(self) -> int:
        return len(self.interactions)

    def __iter__(self) -> typing.Iterator[RecordedInteraction]:
        return iter(self.interactions)

    def __getitem__(self, key: int | tuple[str, int]) -> RecordedInteraction:
        if isinstance(key, int):
            return self.interactions[key]
        interaction = self.get(key)
        if interaction is None:
            raise KeyError(key)
        return interaction

    def get(self, key: tuple[str, int]) -> RecordedInteraction | None:
        for interaction in self.interactions:
            if interaction.key == key:
                return interaction
        return None

    def add(self, interaction: RecordedInteraction) -> None:
        self.interactions.append(interaction)

    def to_dict(self) -> dict[str, typing.Any]:
        return {
            "version": self.VERSION,
            "interactions": [item.to_dict() for item in self.interactions],
        }

    @classmethod
    def from_dict(cls, data: typing.Mapping[str, typing.Any]) -> Recording:
        version = int(data.get("version", cls.VERSION))
        if version != cls.VERSION:
            raise ValueError(f"Unsupported recording version {version!r}.")
        return cls(
            RecordedInteraction.from_dict(item)
            for item in data.get("interactions", [])
        )

    def to_json(self, **kwargs: typing.Any) -> str:
        return json.dumps(self.to_dict(), **kwargs)

    @classmethod
    def from_json(cls, data: str) -> Recording:
        return cls.from_dict(json.loads(data))

    def save(self, path: typing.Any, **kwargs: typing.Any) -> None:
        kwargs.setdefault("indent", 2)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(self.to_json(**kwargs))

    @classmethod
    def load(cls, path: typing.Any) -> Recording:
        with open(path, encoding="utf-8") as stream:
            return cls.from_json(stream.read())

    def __repr__(self) -> str:
        return f"<Recording interactions={len(self.interactions)}>"


def load_recording(
    source: Recording
    | RecordedInteraction
    | typing.Mapping[str, typing.Any]
    | typing.Iterable[RecordedInteraction]
    | str
    | typing.IO[str],
) -> Recording:
    """
    Coerce a recording source into a ``Recording``.

    The source may be a ``Recording``, a mapping, a list of interactions,
    a JSON string, a path to a JSON file, or an open text file.
    """
    if isinstance(source, Recording):
        return source
    if isinstance(source, RecordedInteraction):
        return Recording([source])
    if isinstance(source, dict):
        return Recording.from_dict(source)
    if hasattr(source, "read"):
        return Recording.from_json(source.read())
    if hasattr(source, "__fspath__"):
        return Recording.load(source)
    if isinstance(source, str):
        if source.lstrip().startswith("{"):
            return Recording.from_json(source)
        return Recording.load(source)
    if isinstance(source, (list, tuple)):
        return Recording(source)
    raise TypeError(f"Cannot load a recording from {type(source)!r}.")


class _WaitFailed(Exception):
    def __init__(self, failure: BaseException) -> None:
        self.failure = failure
        super().__init__(failure)


class _WaitUnavailable(Exception):
    pass


class _WaitIncomplete(Exception):
    pass


class _Session:
    """
    Shared event state and wait relationships for one transport instance.

    AnyIO primitives are used so that replay works with both asyncio and
    trio.  A single notification event is replaced on each change; waiters
    always capture the current event before checking state, which avoids
    missed wakeups.
    """

    def __init__(self) -> None:
        self._event = anyio.Event()
        self._positions: dict[tuple[str, int], set[tuple[str, int]]] = {}
        self._completed: set[tuple[str, int]] = set()
        self._failures: dict[tuple[str, int], BaseException] = {}
        self._checkpoints: dict[
            str, tuple[Position | None, tuple[str, int] | None]
        ] = {}
        self.closed = False

    def _notify(self) -> None:
        event = self._event
        self._event = anyio.Event()
        event.set()

    def close(self) -> None:
        self.closed = True
        self._notify()

    def reach(self, key: tuple[str, int], direction: str, chunk: int) -> None:
        self._positions.setdefault(key, set()).add((direction, chunk))
        self._notify()

    def complete(self, key: tuple[str, int]) -> None:
        self._completed.add(key)
        self._notify()

    def fail(self, key: tuple[str, int], exc: BaseException) -> None:
        if key not in self._failures and key not in self._completed:
            self._failures[key] = exc
        self._notify()

    def checkpoint(
        self,
        name: str,
        position: Position | None = None,
        owner: tuple[str, int] | None = None,
    ) -> None:
        if name not in self._checkpoints:
            self._checkpoints[name] = (position, owner)
            self._notify()
        elif position is not None and self._checkpoints[name][0] is None:
            self._checkpoints[name] = (position, owner)
            self._notify()

    def declare_checkpoint(
        self, name: str, owner: tuple[str, int]
    ) -> None:
        if name not in self._checkpoints:
            self._checkpoints[name] = (None, owner)

    def checkpoint_owner(self, name: str) -> tuple[str, int] | None:
        entry = self._checkpoints.get(name)
        return None if entry is None else entry[1]

    def _check_position(
        self, key: tuple[str, int], direction: str, chunk: int
    ) -> None:
        if (direction, chunk) in self._positions.get(key, set()):
            return
        failure = self._failures.get(key)
        if failure is not None:
            raise _WaitFailed(failure)
        if key in self._completed:
            raise _WaitUnavailable()
        raise _WaitIncomplete()

    async def wait_position(self, target: Position) -> None:
        key = (target.business_id, target.occurrence)
        while True:
            event = self._event
            try:
                self._check_position(key, target.direction, target.chunk)
                return
            except _WaitUnavailable:
                raise ReplayMissingConfirmationError(
                    f"Missing confirmation from business "
                    f"{key[0]!r} occurrence {key[1]}: it finished without "
                    f"reaching {target.direction} chunk {target.chunk}.",
                    business_id=key[0],
                    occurrence=key[1],
                    direction=target.direction,
                    chunk=target.chunk,
                ) from None
            except _WaitFailed as exc:
                raise self._missing_error(
                    key, target.direction, target.chunk, exc.failure
                ) from exc.failure
            except _WaitIncomplete:
                pass
            if self.closed:
                raise RecordReplayError("The transport was closed.")
            await event.wait()

    def _missing_error(
        self,
        key: tuple[str, int],
        direction: str,
        chunk: int,
        failure: BaseException,
    ) -> ReplayMissingConfirmationError:
        return ReplayMissingConfirmationError(
            f"Missing confirmation from business {key[0]!r} occurrence "
            f"{key[1]} at {direction} chunk {chunk}: {failure}",
            business_id=key[0],
            occurrence=key[1],
            direction=direction,
            chunk=chunk,
        )

    async def wait_checkpoint(
        self,
        name: str,
        owner: tuple[str, int] | None = None,
    ) -> Position | None:
        while True:
            event = self._event
            entry = self._checkpoints.get(name)
            if entry is not None:
                position, checkpoint_owner = entry
                if checkpoint_owner is not None:
                    failure = self._failures.get(checkpoint_owner)
                    if failure is not None:
                        raise self._missing_error(
                            checkpoint_owner, REQUEST, 0, failure
                        ) from failure
                if position is not None:
                    return position
                if (
                    checkpoint_owner is not None
                    and checkpoint_owner in self._completed
                ):
                    raise ReplayMissingConfirmationError(
                        f"Missing confirmation {name!r} from business "
                        f"{checkpoint_owner[0]!r} occurrence "
                        f"{checkpoint_owner[1]}.",
                        business_id=checkpoint_owner[0],
                        occurrence=checkpoint_owner[1],
                    )
            if self.closed:
                raise RecordReplayError("The transport was closed.")
            await event.wait()


_current_interaction: contextvars.ContextVar[_InteractionRecorder | None] = (
    contextvars.ContextVar("httpx_recording_interaction", default=None)
)


class _InteractionRecorder:
    def __init__(
        self,
        session: _Session,
        interaction: RecordedInteraction,
    ) -> None:
        self.session = session
        self.interaction = interaction
        self.request_chunks = 0
        self.response_chunks = 0
        self.response_started = False
        self.finished = False

    @property
    def key(self) -> tuple[str, int]:
        return self.interaction.key

    def source(self) -> Position:
        if self.response_started:
            return Position(
                self.interaction.business_id,
                self.interaction.occurrence,
                RESPONSE,
                self.response_chunks,
            )
        return Position(
            self.interaction.business_id,
            self.interaction.occurrence,
            REQUEST,
            self.request_chunks,
        )

    def read(self, data: bytes) -> None:
        chunk = self.request_chunks
        self.request_chunks += 1
        self.interaction.steps.append(
            {"op": "read", "chunk": chunk, "data": _b64encode(data)}
        )
        self.session.reach(self.key, REQUEST, chunk)

    def response_start(
        self,
        status_code: int,
        headers: list[list[str]],
        extensions: dict[str, typing.Any],
    ) -> None:
        self.response_started = True
        self.interaction.steps.append(
            {
                "op": "response_start",
                "status_code": status_code,
                "headers": headers,
                "extensions": extensions,
            }
        )

    def response_chunk(self, data: bytes) -> None:
        chunk = self.response_chunks
        self.response_chunks += 1
        self.interaction.steps.append(
            {"op": "response_chunk", "chunk": chunk, "data": _b64encode(data)}
        )
        self.session.reach(self.key, RESPONSE, chunk)

    def checkpoint(self, name: str) -> Position:
        position = self.source()
        self.interaction.steps.append(
            {
                "op": "checkpoint",
                "name": name,
                "position": position.to_dict(),
            }
        )
        self.session.checkpoint(name, position, self.key)
        return position

    def wait_step(
        self,
        target: Position | None,
        name: str | None,
        owner: tuple[str, int] | None = None,
    ) -> None:
        step: dict[str, typing.Any] = {"op": "wait"}
        if target is not None:
            step["target"] = target.to_dict()
        if name is not None:
            step["name"] = name
        if owner is not None:
            step["owner"] = [owner[0], owner[1]]
        self.interaction.steps.append(step)

    def error(self, exc: BaseException) -> None:
        self.interaction.steps.append(
            {
                "op": "error",
                "type": type(exc).__name__,
                "message": str(exc),
            }
        )
        self.session.fail(self.key, exc)

    def finish(self) -> None:
        if not self.finished:
            self.finished = True
            self.session.complete(self.key)

    def end_response(self) -> None:
        if not self.finished:
            self.interaction.steps.append({"op": "response_end"})
            self.finish()


class _RecordingRequestStream(AsyncByteStream):
    def __init__(
        self, stream: AsyncByteStream, recorder: _InteractionRecorder
    ) -> None:
        self._stream = stream
        self._recorder = recorder

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        # A streaming body may be closed from a different context, so the
        # previous value is restored by assignment rather than by token.
        previous = _current_interaction.get()
        _current_interaction.set(self._recorder)
        try:
            async for chunk in self._stream:
                self._recorder.read(chunk)
                yield chunk
        finally:
            _current_interaction.set(previous)

    async def aclose(self) -> None:
        await self._stream.aclose()


class _RecordingResponseStream(AsyncByteStream):
    def __init__(
        self, stream: AsyncByteStream, recorder: _InteractionRecorder
    ) -> None:
        self._stream = stream
        self._recorder = recorder
        self._closed = False

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        previous = _current_interaction.get()
        _current_interaction.set(self._recorder)
        try:
            async for chunk in self._stream:
                self._recorder.response_chunk(chunk)
                yield chunk
            self._recorder.end_response()
        except BaseException as exc:
            self._recorder.error(exc)
            raise
        finally:
            _current_interaction.set(previous)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        previous = _current_interaction.get()
        _current_interaction.set(self._recorder)
        try:
            await self._stream.aclose()
            self._recorder.end_response()
        finally:
            _current_interaction.set(previous)


class _InteractionPlayback:
    def __init__(
        self,
        session: _Session,
        interaction: RecordedInteraction,
        request: Request,
    ) -> None:
        self.session = session
        self.interaction = interaction
        self.request = request
        self.key = interaction.key
        self._steps = interaction.steps
        self._index = 0
        self._request_chunks = 0
        self._request_iterator = request.stream.__aiter__()
        self._status_code: int | None = None
        self._headers: list[list[str]] = []
        self._extensions: dict[str, typing.Any] = {}
        self._finished = False
        self._failed = False

    def _fail(self, exc: BaseException) -> None:
        if not self._failed:
            self._failed = True
            self.session.fail(self.key, exc)

    def _finish(self) -> None:
        if not self._finished:
            self._finished = True
            self.session.complete(self.key)

    def close(self) -> None:
        self._finish()

    async def _next_step(self) -> dict[str, typing.Any] | None:
        if self._index >= len(self._steps):
            return None
        step = self._steps[self._index]
        self._index += 1
        return step

    async def _execute(
        self, step: typing.Mapping[str, typing.Any]
    ) -> bytes | None:
        op = step["op"]
        if op == "read":
            return await self._read_request(step)
        if op == "wait":
            await self._wait(step)
        elif op == "checkpoint":
            position = Position.from_dict(step["position"])
            self.session.checkpoint(str(step["name"]), position, self.key)
        elif op == "response_start":
            self._status_code = int(step["status_code"])
            self._headers = [
                [str(name), str(value)]
                for name, value in step.get("headers", [])
            ]
            self._extensions = {
                key: (
                    _b64decode(value["__bytes__"])
                    if isinstance(value, dict) and "__bytes__" in value
                    else value
                )
                for key, value in step.get("extensions", {}).items()
            }
        elif op == "error":
            raise ReplayError(
                f"Recorded {step.get('type')} for business "
                f"{self.interaction.business_id!r} occurrence "
                f"{self.interaction.occurrence}: {step.get('message')}"
            )
        elif op == "response_chunk":
            chunk = int(step["chunk"])
            data = _b64decode(step["data"])
            self.session.reach(self.key, RESPONSE, chunk)
            return data
        elif op == "response_end":
            self._finish()
        else:  # pragma: no cover
            raise ReplayError(f"Unknown recorded step {op!r}.")
        return None

    async def _wait(self, step: typing.Mapping[str, typing.Any]) -> None:
        # Position waits identify both the interaction and the chunk needed
        # for the confirmation.  Named waits reference a checkpoint declared
        # by the interaction recorded in ``owner``.
        if "target" in step:
            await self.session.wait_position(
                Position.from_dict(step["target"])
            )
            return
        name = step.get("name")
        if name is not None:
            owner = step.get("owner")
            owner_key = (
                None if owner is None else (str(owner[0]), int(owner[1]))
            )
            if owner_key is not None:
                self.session.declare_checkpoint(str(name), owner_key)
            await self.session.wait_checkpoint(str(name), owner_key)
            return
        raise ReplayError("A recorded wait has no target.")  # pragma: no cover

    async def _read_request(
        self, step: typing.Mapping[str, typing.Any]
    ) -> bytes:
        chunk = int(step["chunk"])
        expected = _b64decode(step["data"])
        try:
            actual = await self._request_iterator.__anext__()
        except StopAsyncIteration:
            raise ReplayMismatchError(
                f"Replay request ended before business "
                f"{self.interaction.business_id!r} occurrence "
                f"{self.interaction.occurrence} request chunk {chunk}.",
                business_id=self.interaction.business_id,
                occurrence=self.interaction.occurrence,
                direction=REQUEST,
                chunk=chunk,
                expected=expected,
                actual=None,
            ) from None
        if actual != expected:
            raise ReplayMismatchError(
                f"Replay request mismatch for business "
                f"{self.interaction.business_id!r} occurrence "
                f"{self.interaction.occurrence}, request chunk {chunk} "
                f"(chunk number {chunk + 1}): expected {expected!r}, "
                f"got {actual!r}.",
                business_id=self.interaction.business_id,
                occurrence=self.interaction.occurrence,
                direction=REQUEST,
                chunk=chunk,
                expected=expected,
                actual=actual,
            )
        self._request_chunks += 1
        self.session.reach(self.key, REQUEST, chunk)
        return actual

    async def start(self) -> Response:
        try:
            while self._status_code is None:
                step = await self._next_step()
                if step is None:
                    raise ReplayError(
                        f"The recording for business "
                        f"{self.interaction.business_id!r} occurrence "
                        f"{self.interaction.occurrence} has no response."
                    )
                await self._execute(step)
        except BaseException as exc:
            self._fail(exc)
            raise
        return Response(
            self._status_code,
            headers=self._headers,
            stream=_ReplayResponseStream(self),
            extensions=self._extensions,
        )

    async def chunk(self) -> bytes:
        try:
            while True:
                step = await self._next_step()
                if step is None:
                    self._finish()
                    raise StopAsyncIteration
                data = await self._execute(step)
                if data is not None:
                    return data
        except StopAsyncIteration:
            raise
        except BaseException as exc:
            self._fail(exc)
            raise


class _ReplayResponseStream(AsyncByteStream):
    def __init__(self, playback: _InteractionPlayback) -> None:
        self._playback = playback

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        while True:
            try:
                chunk = await self._playback.chunk()
            except StopAsyncIteration:
                return
            yield chunk

    async def aclose(self) -> None:
        self._playback.close()


class RecordingTransport(AsyncBaseTransport):
    """
    Wrap an async stand-in transport and record its interactions.

    The wrapped transport is expected to be the local stand-in used by the
    test, not a network transport.  Business metadata is read from request
    extensions by default, with ``business_id`` and ``occurrence`` as the
    standard keys.  If no occurrence is supplied for a business ID, the
    interactions are numbered from 1 in the order seen.

    While serving an interaction the stand-in may call ``wait_for()`` and
    ``checkpoint()`` to describe dependencies.  The returned recording is
    available as ``.recording`` and may be saved with ``.save()``.
    """

    def __init__(
        self,
        transport: AsyncBaseTransport,
        *,
        recording: Recording | None = None,
        business_id_key: str = BUSINESS_ID_EXTENSION,
        occurrence_key: str = OCCURRENCE_EXTENSION,
        metadata: typing.Callable[
            [Request], tuple[typing.Any, typing.Any] | None
        ]
        | None = None,
        default_business_id: str | None = None,
    ) -> None:
        self.transport = transport
        self.recording = recording if recording is not None else Recording()
        self.business_id_key = business_id_key
        self.occurrence_key = occurrence_key
        self.metadata = metadata
        self.default_business_id = default_business_id
        self._session = _Session()
        self._occurrences: dict[str, int] = {}
        self._interactions: dict[tuple[str, int], _InteractionRecorder] = {}
        self._closed = False

    def _metadata(self, request: Request) -> tuple[str, int]:
        if self.metadata is not None:
            result = self.metadata(request)
            if result is not None:
                return str(result[0]), int(result[1])

        extensions = request.extensions
        business_id = extensions.get(self.business_id_key)
        occurrence = extensions.get(self.occurrence_key)
        if business_id is None:
            for name in _METADATA_KEYS["business_id"]:
                if name in extensions:
                    business_id = extensions[name]
                    break
        if occurrence is None:
            for name in _METADATA_KEYS["occurrence"]:
                if name in extensions:
                    occurrence = extensions[name]
                    break
        if business_id is None:
            for name in _HEADER_KEYS["business_id"]:
                if name in request.headers:
                    business_id = request.headers[name]
                    break
        if occurrence is None:
            for name in _HEADER_KEYS["occurrence"]:
                if name in request.headers:
                    occurrence = request.headers[name]
                    break
        if business_id is None:
            business_id = self.default_business_id
        if business_id is None:
            business_id = f"{request.method} {request.url}"

        business_id = str(business_id)
        if occurrence is None:
            occurrence = self._occurrences.get(business_id, 0) + 1
        occurrence = int(occurrence)
        self._occurrences[business_id] = max(
            self._occurrences.get(business_id, 0), occurrence
        )
        return business_id, occurrence

    async def handle_async_request(self, request: Request) -> Response:
        business_id, occurrence = self._metadata(request)
        key = (business_id, occurrence)
        if key in self._interactions and not self._interactions[key].finished:
            raise RecordingError(
                f"Business {business_id!r} occurrence {occurrence} is "
                "already being recorded."
            )

        interaction = RecordedInteraction(
            business_id=business_id,
            occurrence=occurrence,
            method=request.method,
            url=str(request.url),
            request_headers=[
                [str(name), str(value)]
                for name, value in request.headers.multi_items()
            ],
        )
        self.recording.add(interaction)
        recorder = _InteractionRecorder(self._session, interaction)
        self._interactions[key] = recorder

        stream = request.stream
        if not isinstance(stream, AsyncByteStream):  # pragma: no cover
            raise RecordingError(
                "RecordingTransport requires an async request stream."
            )
        request.stream = _RecordingRequestStream(stream, recorder)

        token = _current_interaction.set(recorder)
        try:
            response = await self.transport.handle_async_request(request)
        except BaseException as exc:
            recorder.error(exc)
            raise
        finally:
            _current_interaction.reset(token)

        recorder.response_start(
            response.status_code,
            [
                [str(name), str(value)]
                for name, value in response.headers.multi_items()
            ],
            _response_extensions(response),
        )

        response_stream = response.stream
        if hasattr(response, "_content"):
            # A response created with ``content=...`` has already been read,
            # so the wrapped stream will not be iterated again.  Record the
            # buffered content directly.
            if response.content:
                recorder.response_chunk(response.content)
            recorder.end_response()
        elif not isinstance(response_stream, AsyncByteStream):  # pragma: no cover
            raise RecordingError(
                "RecordingTransport requires an async response stream."
            )
        else:
            response.stream = _RecordingResponseStream(
                response_stream, recorder
            )
        return response

    def checkpoint(self, name: str) -> Position:
        """
        Declare a named checkpoint for the interaction being served.

        Other interactions can wait for the name with ``wait_for(name=...)``.
        The returned position is informational; a named wait is matched
        against the name, not against the position.
        """
        recorder = _current_interaction.get()
        if recorder is None:
            raise RecordingError(
                "checkpoint() must be called while serving an interaction."
            )
        return recorder.checkpoint(name)

    mark_checkpoint = checkpoint

    def _recorder(
        self, interaction: tuple[str, int] | None
    ) -> _InteractionRecorder | None:
        if interaction is None:
            return _current_interaction.get()
        return self._interactions.get(interaction)

    async def wait_for(
        self,
        business_id: str | tuple[typing.Any, ...] | Position | None = None,
        occurrence: int | None = None,
        direction: str = RESPONSE,
        chunk: int = 0,
        *,
        name: str | None = None,
        interaction: tuple[str, int] | None = None,
        timeout: float | None = None,
    ) -> Position | None:
        """
        Wait for another interaction, recording the dependency.

        The current interaction is normally inferred from the request or
        response stream being served.  It can be given explicitly with
        ``interaction=(business_id, occurrence)``.

        With ``name``, wait for a named checkpoint.  Otherwise wait for the
        given business ID/occurrence to reach ``direction`` and ``chunk``.
        """
        recorder = self._recorder(interaction)
        if recorder is None:  # pragma: no cover - explicit interaction use
            owner = interaction
            if owner is None:
                raise RecordingError(
                    "wait_for() must be called while serving an interaction."
                )
        else:
            owner = recorder.key

        if name is not None:
            if timeout is None:
                await self._session.wait_checkpoint(name)
            else:  # pragma: no cover - convenience only
                with anyio.fail_after(timeout):
                    await self._session.wait_checkpoint(name)
            if recorder is not None:
                recorder.wait_step(
                    None, name, self._session.checkpoint_owner(name)
                )
            return None

        if business_id is None:
            raise TypeError("wait_for() needs a business ID or a name.")
        target = _position(
            business_id,
            occurrence,
            direction=direction,
            chunk=chunk,
        )
        if timeout is None:
            await self._session.wait_position(target)
        else:  # pragma: no cover - convenience only
            with anyio.fail_after(timeout):
                await self._session.wait_position(target)
        if recorder is not None:
            recorder.wait_step(target, None)
        return target

    wait = wait_for

    async def wait_for_request(
        self,
        business_id: str,
        occurrence: int,
        chunk: int = 0,
        *,
        interaction: tuple[str, int] | None = None,
        timeout: float | None = None,
    ) -> Position | None:
        return await self.wait_for(
            business_id,
            occurrence,
            direction=REQUEST,
            chunk=chunk,
            interaction=interaction,
            timeout=timeout,
        )

    wait_for_request_chunk = wait_for_request

    async def wait_for_response(
        self,
        business_id: str,
        occurrence: int,
        chunk: int = 0,
        *,
        interaction: tuple[str, int] | None = None,
        timeout: float | None = None,
    ) -> Position | None:
        return await self.wait_for(
            business_id,
            occurrence,
            direction=RESPONSE,
            chunk=chunk,
            interaction=interaction,
            timeout=timeout,
        )

    wait_for_response_chunk = wait_for_response

    def record_wait(
        self,
        business_id: str | tuple[typing.Any, ...] | Position | None = None,
        occurrence: int | None = None,
        direction: str = RESPONSE,
        chunk: int = 0,
        *,
        name: str | None = None,
        interaction: tuple[str, int] | None = None,
    ) -> Position | None:
        """
        Declare a dependency without waiting for it.

        This is useful when the stand-in already handles its own
        synchronisation but the dependency should still be replayed.
        """
        recorder = self._recorder(interaction)
        if recorder is None:
            raise RecordingError(
                "record_wait() must be called while serving an interaction."
            )
        target = (
            None
            if business_id is None
            else _position(
                business_id,
                occurrence,
                direction=direction,
                chunk=chunk,
            )
        )
        recorder.wait_step(target, name)
        return target

    mark_wait = record_wait

    def to_dict(self) -> dict[str, typing.Any]:
        return self.recording.to_dict()

    def to_json(self, **kwargs: typing.Any) -> str:
        return self.recording.to_json(**kwargs)

    def save(self, path: typing.Any, **kwargs: typing.Any) -> None:
        self.recording.save(path, **kwargs)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for recorder in self._interactions.values():
            recorder.finish()
        self._session.close()
        await self.transport.aclose()


def _response_extensions(
    response: Response,
) -> dict[str, typing.Any]:
    result: dict[str, typing.Any] = {}
    for key, value in response.extensions.items():
        if isinstance(value, bytes):
            result[key] = {"__bytes__": _b64encode(value)}
        else:
            safe = _json_safe(value)
            if safe is not None:
                result[key] = safe
    return result


class ReplayTransport(AsyncBaseTransport):
    """
    Replay interactions from a ``Recording`` without touching the network.

    Request chunks that were not consumed by the stand-in during recording
    are never read.  Recorded waits are enforced, so dependencies between
    interactions are preserved, while independent interactions may be
    started in any order.

    ``strict=True`` additionally validates the request method and URL.
    """

    def __init__(
        self,
        recording: Recording
        | RecordedInteraction
        | typing.Mapping[str, typing.Any]
        | typing.Iterable[RecordedInteraction]
        | str
        | typing.IO[str],
        *,
        business_id_key: str = BUSINESS_ID_EXTENSION,
        occurrence_key: str = OCCURRENCE_EXTENSION,
        metadata: typing.Callable[
            [Request], tuple[typing.Any, typing.Any] | None
        ]
        | None = None,
        strict: bool = False,
    ) -> None:
        self.recording = load_recording(recording)
        self.business_id_key = business_id_key
        self.occurrence_key = occurrence_key
        self.metadata = metadata
        self.strict = strict
        self._session = _Session()
        self._used: set[tuple[str, int]] = set()
        self._playbacks: list[_InteractionPlayback] = []
        self._closed = False

    def _metadata(
        self, request: Request
    ) -> tuple[str | None, int | None]:
        if self.metadata is not None:
            result = self.metadata(request)
            if result is not None:
                return str(result[0]), int(result[1])

        extensions = request.extensions
        business_id = extensions.get(self.business_id_key)
        occurrence = extensions.get(self.occurrence_key)
        if business_id is None:
            for name in _METADATA_KEYS["business_id"]:
                if name in extensions:
                    business_id = extensions[name]
                    break
        if occurrence is None:
            for name in _METADATA_KEYS["occurrence"]:
                if name in extensions:
                    occurrence = extensions[name]
                    break
        if business_id is None:
            for name in _HEADER_KEYS["business_id"]:
                if name in request.headers:
                    business_id = request.headers[name]
                    break
        if occurrence is None:
            for name in _HEADER_KEYS["occurrence"]:
                if name in request.headers:
                    occurrence = request.headers[name]
                    break
        return (
            None if business_id is None else str(business_id),
            None if occurrence is None else int(occurrence),
        )

    def _match(
        self,
        request: Request,
        business_id: str | None,
        occurrence: int | None,
    ) -> RecordedInteraction:
        if business_id is not None and occurrence is not None:
            interaction = self.recording.get((business_id, occurrence))
            if interaction is None:
                raise ReplayInteractionNotFoundError(
                    f"No recorded interaction for business "
                    f"{business_id!r} occurrence {occurrence}.",
                    business_id=business_id,
                    occurrence=occurrence,
                )
            if interaction.key in self._used:
                raise ReplayError(
                    f"Business {business_id!r} occurrence {occurrence} "
                    "has already been replayed."
                )
            return interaction

        candidates = []
        for interaction in self.recording:
            if interaction.key in self._used:
                continue
            if business_id is not None and interaction.business_id != business_id:
                continue
            if occurrence is not None and interaction.occurrence != occurrence:
                continue
            if business_id is None and interaction.method != request.method:
                continue
            if business_id is None and interaction.url != str(request.url):
                continue
            candidates.append(interaction)
        if not candidates:
            raise ReplayInteractionNotFoundError(
                f"No recorded interaction matches "
                f"{request.method} {request.url}."
            )
        return candidates[0]

    async def handle_async_request(self, request: Request) -> Response:
        business_id, occurrence = self._metadata(request)
        interaction = self._match(request, business_id, occurrence)
        self._used.add(interaction.key)

        if self.strict:
            if interaction.method != request.method:
                raise ReplayMismatchError(
                    f"Replay method mismatch for business "
                    f"{interaction.business_id!r} occurrence "
                    f"{interaction.occurrence}: expected "
                    f"{interaction.method!r}, got {request.method!r}."
                )
            if interaction.url != str(request.url):
                raise ReplayMismatchError(
                    f"Replay URL mismatch for business "
                    f"{interaction.business_id!r} occurrence "
                    f"{interaction.occurrence}: expected "
                    f"{interaction.url!r}, got {str(request.url)!r}."
                )

        playback = _InteractionPlayback(self._session, interaction, request)
        self._playbacks.append(playback)
        return await playback.start()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for playback in self._playbacks:
            playback.close()
        self._session.close()


AsyncRecordingTransport = RecordingTransport
AsyncRecordTransport = RecordingTransport
RecordTransport = RecordingTransport
AsyncReplayTransport = ReplayTransport
