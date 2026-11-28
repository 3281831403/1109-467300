from __future__ import annotations

import json

import anyio
import pytest

import httpx
from tests.concurrency import sleep

REPORT_URL = "https://reports.example.org/report"
STATUS_URL = "https://reports.example.org/status"

A = {"business_id": "A", "occurrence": 1}
B = {"business_id": "B", "occurrence": 1}
STATUS = {"business_id": "status", "occurrence": 1}


async def chunks(*parts: bytes):
    for part in parts:
        await sleep(0)
        yield part


class ByteStream(httpx.AsyncByteStream):
    def __init__(self, iterable) -> None:
        self._iterable = iterable

    async def __aiter__(self):
        async for chunk in self._iterable:
            yield chunk


class GatedChunks(httpx.AsyncByteStream):
    """
    A request body that yields its first chunk immediately, then waits for a
    gate before yielding the second chunk.
    """

    def __init__(self, first: bytes, gate: anyio.Event) -> None:
        self.first = first
        self.gate = gate
        self.second: bytes | None = None
        self.reads: list[bytes] = []
        self.reached_gate = anyio.Event()

    def release(self, second: bytes) -> None:
        self.second = second
        self.gate.set()

    async def __aiter__(self):
        self.reads.append(self.first)
        yield self.first
        self.reached_gate.set()
        await self.gate.wait()
        assert self.second is not None
        self.reads.append(self.second)
        yield self.second


class ReportStandIn(httpx.AsyncBaseTransport):
    """
    The local stand-in from the scenario.

    A reads its first request chunk and returns response headers.  It
    publishes ``schema-v7`` and then waits for B's confirmation before
    publishing its manifest.  B reads its batch number, waits for the schema
    version from A, reads the second request chunk, and only then confirms
    the schema.  The ``202`` waits for the manifest.
    """

    def __init__(self) -> None:
        self.recorder: httpx.RecordingTransport | None = None
        self.events: list[str] = []
        self.a_headers = anyio.Event()
        self.a_version = anyio.Event()
        self.a_manifest = anyio.Event()

    async def handle_async_request(self, request):
        business_id = request.extensions["business_id"]
        body = request.stream.__aiter__()

        if business_id == "status":
            await body.__anext__()
            return httpx.Response(200, content=b"status-idle")

        if business_id == "A":
            assert await body.__anext__() == b"header-request"
            assert self.recorder is not None
            self.events.append("A headers")

            async def stream():
                await self.recorder.wait_for(
                    "B", 1, direction="request", chunk=0
                )
                yield b"schema-v7"
                self.a_version.set()
                self.events.append("A version")
                await self.recorder.wait_for(name="B-confirmed")
                yield b"manifest"
                self.events.append("A manifest")
                self.a_manifest.set()

            response = httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                stream=ByteStream(stream()),
            )
            self.a_headers.set()
            return response

        if business_id == "B":
            assert await body.__anext__() == b"batch-1"
            assert self.recorder is not None
            self.events.append("B batch")
            await self.recorder.wait_for(
                "A", 1, direction="response", chunk=0
            )
            assert await body.__anext__() == b"use-schema-v7"
            self.events.append("B schema")
            self.recorder.checkpoint("B-confirmed")
            await self.recorder.wait_for(
                "A", 1, direction="response", chunk=1
            )
            self.events.append("B accepted")
            return httpx.Response(202, content=b"accepted")

        raise AssertionError(business_id)


def a_request(first: bytes = b"header-request", second: bytes = b"header-unused"):
    return httpx.Request(
        "POST",
        REPORT_URL,
        content=chunks(first, second),
        extensions=A,
    )


def b_request(second: bytes = b"use-schema-v7"):
    return httpx.Request(
        "POST",
        REPORT_URL,
        content=chunks(b"batch-1", second),
        extensions=B,
    )


def status_request():
    return httpx.Request(
        "POST",
        STATUS_URL,
        content=chunks(b"status-query"),
        extensions=STATUS,
    )


async def record_scenario() -> httpx.RecordingTransport:
    stand_in = ReportStandIn()
    transport = httpx.RecordingTransport(stand_in)
    stand_in.recorder = transport

    async with httpx.AsyncClient(transport=transport) as client:
        async with anyio.create_task_group() as task_group:
            results: dict[str, httpx.Response] = {}

            async def run_a() -> None:
                results["a"] = await client.send(a_request())

            async def run_b() -> None:
                await stand_in.a_headers.wait()
                results["b"] = await client.send(b_request())

            task_group.start_soon(run_a)
            await stand_in.a_headers.wait()
            task_group.start_soon(run_b)

        assert results["a"].text == "schema-v7manifest"
        assert results["b"].status_code == 202
        assert results["b"].text == "accepted"

        status = await client.send(status_request())
        assert status.text == "status-idle"

    return transport


def reload(transport: httpx.RecordingTransport) -> httpx.Recording:
    return httpx.Recording.from_json(transport.to_json())


@pytest.mark.anyio
async def test_record_and_replay_with_reordered_start() -> None:
    stand_in = ReportStandIn()
    transport = httpx.RecordingTransport(stand_in)
    stand_in.recorder = transport

    async with httpx.AsyncClient(transport=transport) as client:
        async with anyio.create_task_group() as task_group:
            results: dict[str, httpx.Response] = {}

            async def run_a() -> None:
                results["a"] = await client.send(a_request())

            async def run_b() -> None:
                await stand_in.a_headers.wait()
                results["b"] = await client.send(b_request())

            task_group.start_soon(run_a)
            await stand_in.a_headers.wait()
            task_group.start_soon(run_b)

        assert results["a"].text == "schema-v7manifest"
        assert results["b"].status_code == 202
        assert results["b"].text == "accepted"
        status = await client.send(status_request())
        assert status.text == "status-idle"

    assert stand_in.events == [
        "A headers",
        "B batch",
        "A version",
        "B schema",
        "A manifest",
        "B accepted",
    ]

    data = json.loads(transport.to_json())
    interactions = {
        (item["business_id"], item["occurrence"]): item
        for item in data["interactions"]
    }
    a_steps = interactions[("A", 1)]["steps"]
    b_steps = interactions[("B", 1)]["steps"]

    # The second request chunk of A was never consumed by the stand-in.
    assert [step for step in a_steps if step["op"] == "read"] == [
        {"op": "read", "chunk": 0, "data": "aGVhZGVyLXJlcXVlc3Q="}
    ]
    assert [
        step["chunk"] for step in a_steps if step["op"] == "response_chunk"
    ] == [0, 1]
    assert any(step["op"] == "wait" for step in a_steps)
    assert any(step["op"] == "wait" for step in b_steps)
    assert any(step["op"] == "checkpoint" for step in b_steps)

    # Reload the recording before replaying it.
    replay = httpx.ReplayTransport(reload(transport))
    timeline: list[str] = []

    async with httpx.AsyncClient(transport=replay) as client:
        async with anyio.create_task_group() as task_group:
            replay_result: dict[str, httpx.Response] = {}

            async def run_b_first() -> None:
                replay_result["b"] = await client.send(b_request())
                timeline.append("B 202")

            async def run_a_second() -> None:
                await sleep(0.01)
                replay_result["a"] = await client.send(a_request())
                timeline.append("A complete")

            task_group.start_soon(run_b_first)
            await sleep(0.01)
            task_group.start_soon(run_a_second)

        assert replay_result["a"].text == "schema-v7manifest"
        assert replay_result["b"].status_code == 202
        assert replay_result["b"].text == "accepted"

        status = await client.send(status_request())
        assert status.text == "status-idle"

    assert timeline == ["A complete", "B 202"]

    # Replay must not read request chunks that the stand-in never consumed.
    tracking = GatedChunks(b"header-request", anyio.Event())
    tracking.second = b"header-unused"
    tracking.gate.set()
    replay = httpx.ReplayTransport(reload(transport))

    async with httpx.AsyncClient(transport=replay) as client:
        request = httpx.Request(
            "POST", REPORT_URL, content=tracking, extensions=A
        )
        b_task: httpx.Response | None = None
        async with anyio.create_task_group() as task_group:

            async def run_a() -> None:
                nonlocal b_task
                b_task = await client.send(request)

            async def run_b() -> None:
                await sleep(0)
                await client.send(b_request())

            task_group.start_soon(run_b)
            task_group.start_soon(run_a)

        assert b_task is not None
        assert b_task.text == "schema-v7manifest"

    assert tracking.reads == [b"header-request"]


@pytest.mark.anyio
async def test_replay_headers_and_version_before_b_second_chunk() -> None:
    transport = await record_scenario()
    replay = httpx.ReplayTransport(reload(transport))
    events: list[str] = []

    b_gate = anyio.Event()
    b_second_read = anyio.Event()

    async with httpx.AsyncClient(transport=replay) as client:
        async with anyio.create_task_group() as task_group:

            async def run_b() -> None:
                body = _tracking_body(
                    [b"batch-1", b"use-schema-v7"],
                    events,
                    "B",
                    b_second_read,
                )
                request = httpx.Request(
                    "POST", REPORT_URL, content=body, extensions=B
                )
                response = await client.send(request)
                events.append(f"B {response.status_code}")

            async def run_a() -> None:
                response = await client.send(a_request(), stream=True)
                events.append(f"A {response.status_code} headers")
                stream = response.aiter_raw()
                first = await stream.__anext__()
                events.append(f"A version {first.decode()}")
                assert first == b"schema-v7"
                assert not b_second_read.is_set()
                await b_second_read.wait()
                rest = [part async for part in stream]
                events.append("A manifest " + b"".join(rest).decode())

            task_group.start_soon(run_b)
            await sleep(0)
            task_group.start_soon(run_a)

        status = await client.send(status_request())
        assert status.text == "status-idle"

    assert events[:4] == [
        "B read batch-1",
        "A 200 headers",
        "A version schema-v7",
        "B read use-schema-v7",
    ]
    assert events[-2:] == ["A manifest manifest", "B 202"]


async def _tracking_body(parts, events, label, second_read):
    for index, part in enumerate(parts):
        events.append(f"{label} read {part.decode()}")
        if index == 1:
            second_read.set()
        await sleep(0)
        yield part


async def _run_failure_scenario(
    *, mode: str
) -> tuple[list[BaseException], list[str], GatedChunks]:
    """
    Start A, let it publish the headers and schema version, then have B wait
    for its second request chunk.  At that point either feed the wrong
    version or cancel B while it waits.
    """
    recording = await record_scenario()
    replay = httpx.ReplayTransport(reload(recording))
    errors: list[BaseException] = []
    events: list[str] = []
    gate = anyio.Event()
    body = GatedChunks(b"batch-1", gate)
    b_cancelled = anyio.Event()
    a_waiting = anyio.Event()

    async with httpx.AsyncClient(transport=replay) as client:
        async with anyio.create_task_group() as task_group:
            b_scope = anyio.CancelScope()

            async def run_b() -> None:
                request = httpx.Request(
                    "POST", REPORT_URL, content=body, extensions=B
                )
                with b_scope:
                    try:
                        response = await client.send(request)
                        events.append(f"B {response.status_code}")
                    except BaseException as exc:  # noqa: BLE001
                        errors.append(exc)
                        if mode == "cancel":
                            b_cancelled.set()
                        return
                if b_scope.cancelled_caught:
                    b_cancelled.set()

            async def run_a() -> None:
                response = await client.send(a_request(), stream=True)
                events.append(f"A {response.status_code} headers")
                stream = response.aiter_raw()
                try:
                    first = await stream.__anext__()
                    events.append(f"A version {first.decode()}")
                    a_waiting.set()
                    rest = [part async for part in stream]
                    events.append("A manifest " + b"".join(rest).decode())
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            task_group.start_soon(run_b)
            task_group.start_soon(run_a)

            await a_waiting.wait()
            await body.reached_gate.wait()
            assert not body.gate.is_set()

            if mode == "mismatch":
                body.release(b"use-schema-v6")
            else:
                b_scope.cancel()
                await sleep(0.01)
                assert b_cancelled.is_set()

        status = await client.send(status_request())
        events.append(f"status {status.text}")

    return errors, events, body


@pytest.mark.anyio
async def test_recording_round_trips_through_json_and_file(tmp_path) -> None:
    transport = await record_scenario()

    path = tmp_path / "recording.json"
    transport.save(path)
    loaded = httpx.Recording.load(path)
    replay = httpx.ReplayTransport(loaded)

    async with httpx.AsyncClient(transport=replay) as client:
        async with anyio.create_task_group() as task_group:
            results: dict[str, httpx.Response] = {}

            async def run_b() -> None:
                results["b"] = await client.send(b_request())

            async def run_a() -> None:
                await sleep(0.01)
                results["a"] = await client.send(a_request())

            task_group.start_soon(run_b)
            task_group.start_soon(run_a)

        assert results["a"].text == "schema-v7manifest"
        assert results["b"].status_code == 202

        status = await client.send(status_request())
        assert status.text == "status-idle"


@pytest.mark.anyio
async def test_replay_unknown_business_reports_occurrence() -> None:
    transport = await record_scenario()
    replay = httpx.ReplayTransport(reload(transport))

    async with httpx.AsyncClient(transport=replay) as client:
        request = httpx.Request(
            "POST",
            REPORT_URL,
            content=chunks(b"batch-1", b"use-schema-v7"),
            extensions={"business_id": "B", "occurrence": 2},
        )
        with pytest.raises(httpx.ReplayInteractionNotFoundError) as exc_info:
            await client.send(request)

    assert exc_info.value.business_id == "B"
    assert exc_info.value.occurrence == 2

    errors, events, body = await _run_failure_scenario(mode="mismatch")

    mismatch = next(
        error for error in errors if isinstance(error, httpx.ReplayMismatchError)
    )
    assert mismatch.business_id == "B"
    assert mismatch.occurrence == 1
    assert mismatch.direction == "request"
    assert mismatch.chunk == 1
    assert mismatch.chunk_number == 2
    assert mismatch.expected == b"use-schema-v7"
    assert mismatch.actual == b"use-schema-v6"

    missing = next(
        error
        for error in errors
        if isinstance(error, httpx.ReplayMissingConfirmationError)
    )
    assert missing.business_id == "B"
    assert missing.occurrence == 1

    assert "A 200 headers" in events
    assert "A version schema-v7" in events
    assert not any(event.startswith("A manifest") for event in events)
    assert "B 202" not in events
    assert events[-1] == "status status-idle"
    assert body.reads == [b"batch-1", b"use-schema-v6"]


@pytest.mark.anyio
async def test_replay_cancelled_target_keeps_cancellation() -> None:
    errors, events, body = await _run_failure_scenario(mode="cancel")

    cancelled_type = anyio.get_cancelled_exc_class()
    assert any(isinstance(error, cancelled_type) for error in errors)
    assert any(
        isinstance(error, httpx.ReplayMissingConfirmationError)
        for error in errors
    )

    assert "A 200 headers" in events
    assert "A version schema-v7" in events
    assert not any(event.startswith("A manifest") for event in events)
    assert "B 202" not in events
    assert events[-1] == "status status-idle"
    # B never received the second chunk, because it was cancelled waiting.
    assert body.reads == [b"batch-1"]
