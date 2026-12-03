# Copyright 2021-2026 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""
Offline tests for the verify-first ObjectStore download entry.

No nats-server is required: a fake JetStream layer serves metadata and chunk
subscriptions, which makes disconnect, replacement and partial-write scenarios
fully deterministic.
"""

import asyncio
import base64
import json
import pathlib
import tempfile
from collections import deque
from hashlib import sha256
from types import SimpleNamespace

import pytest

from nats.aio.msg import Msg
from nats.js import api
from nats.js.errors import (
    BadObjectMetaError,
    DigestMismatchError,
    NotFoundError,
    ObjectChunkError,
    ObjectDeliveryError,
    ObjectIncompleteError,
    ObjectVersionMismatchError,
)
from nats.js.object_store import (
    OBJ_CHUNKS_PRE_TEMPLATE,
    OBJ_META_PRE_TEMPLATE,
    OBJ_SPOOL_PREFIX,
    ObjectStore,
)

BUCKET = "BUCKET"
STREAM = "OBJ_BUCKET"
NAME = "doc"


def meta_subject(name=NAME):
    encoded = base64.urlsafe_b64encode(name.encode()).decode()
    return OBJ_META_PRE_TEMPLATE.format(bucket=BUCKET, obj=encoded)


def chunk_subject(nuid):
    return OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=BUCKET, obj=nuid)


def split_chunks(body, size):
    return [body[i : i + size] for i in range(0, len(body), size)]


def digest_of(body):
    return "SHA-256=" + base64.urlsafe_b64encode(sha256(body).digest()).decode()


def make_info(nuid, chunks, body=None, name=NAME):
    body = b"".join(chunks) if body is None else body
    return api.ObjectInfo(
        name=name,
        bucket=BUCKET,
        nuid=nuid,
        size=len(body),
        chunks=len(chunks),
        digest=digest_of(body),
        options=api.ObjectMetaOptions(max_chunk_size=3),
    )


def make_msg(subject, stream_seq, num_pending, data):
    reply = f"$JS.ACK.{STREAM}.CONSUMER.1.{stream_seq}.{stream_seq}.0.{num_pending}"
    return Msg(None, subject=subject, reply=reply, data=data)


class _MsgIterator:
    def __init__(self, messages):
        self._messages = deque(messages)

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0)
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.popleft()


class FakeSubscription:
    def __init__(self, messages):
        self._message_iterator = _MsgIterator(messages)
        self.unsubscribed = False

    async def unsubscribe(self):
        self.unsubscribed = True


class FakeJetStream:
    """
    Scriptable JetStream stand-in for ObjectStore downloads.

    ``rounds[subject]`` states how many stored chunks each successive
    subscription delivers before its iterator ends; a zero limit models the
    server claiming there are no more messages. ``scripted_rounds[subject]``
    is keyed by subscription call index and allows explicit
    (stream sequence, data) deliveries such as redelivered or foreign chunks.
    """

    def __init__(self):
        self.meta = {}
        self.chunks = {}
        self.rounds = {}
        self.scripted_rounds = {}
        self.calls = []
        self.get_info_calls = {}
        self.recertify_gate = None
        self.get_info_failure = None
        self._call_index = {}

    async def get_last_msg(self, stream, subject):
        count = self.get_info_calls.get(subject, 0) + 1
        self.get_info_calls[subject] = count
        if count >= 2 and self.recertify_gate is not None:
            await self.recertify_gate.wait()
        if count >= 2 and self.get_info_failure is not None:
            raise self.get_info_failure
        info = self.meta[subject]
        return SimpleNamespace(data=json.dumps(info.as_dict()).encode())

    async def subscribe(self, subject, stream=None, ordered_consumer=False, config=None):
        start_seq = config.opt_start_seq if config is not None else None
        index = self._call_index.get(subject, 0)
        self._call_index[subject] = index + 1
        self.calls.append((subject, start_seq))

        script = self.scripted_rounds.get(subject, {}).get(index)
        if script is not None:
            total = len(self.chunks[subject.rsplit(".", 1)[1]])
            messages = [make_msg(subject, seq, max(total - seq, 0), data) for seq, data in script]
            return FakeSubscription(messages)

        plan = self.rounds.get(subject)
        limit = plan[min(index, len(plan) - 1)] if plan else None

        first_seq = start_seq or 1
        nuid = subject.rsplit(".", 1)[1]
        all_chunks = self.chunks[nuid]
        last_index = len(all_chunks) if limit is None else min(len(all_chunks), first_seq - 1 + limit)

        messages = []
        for i in range(first_seq - 1, last_index):
            stream_seq = i + 1
            messages.append(make_msg(subject, stream_seq, len(all_chunks) - stream_seq, all_chunks[i]))
        return FakeSubscription(messages)


def new_store(fake):
    return ObjectStore(name=BUCKET, stream=STREAM, js=fake)


def spool_snapshot():
    return set(pathlib.Path(tempfile.gettempdir()).glob(OBJ_SPOOL_PREFIX + "*"))


class PartialWriter:
    """Accepts only a few bytes per write call; order must be preserved."""

    def __init__(self, bite=2):
        self.bite = bite
        self.buffer = bytearray()
        self.calls = 0

    def write(self, data):
        self.calls += 1
        written = min(self.bite, len(data))
        self.buffer.extend(data[:written])
        return written


class RejectAfterWriter:
    """Accepts the first ``limit`` bytes, then refuses every further write."""

    def __init__(self, limit=5):
        self.limit = limit
        self.buffer = bytearray()
        self.calls = 0

    def write(self, data):
        self.calls += 1
        if len(self.buffer) >= self.limit:
            raise RuntimeError("sink closed after the accepted prefix")
        written = min(self.limit - len(self.buffer), len(data))
        self.buffer.extend(data[:written])
        return written


class UntouchableWriter:
    def __init__(self):
        self.touches = 0

    def write(self, data):
        self.touches += 1
        raise AssertionError("destination writer must stay empty until verification succeeds")


@pytest.mark.asyncio
async def test_empty_and_three_chunk_objects_share_download_entry():
    fake = FakeJetStream()
    empty_info = make_info("NUID-EMPTY", [])
    body = b"abcdefghi"
    chunks = split_chunks(body, 3)
    info = make_info("NUID-3", chunks)
    fake.meta[meta_subject("empty")] = empty_info
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks

    store = new_store(fake)

    before = spool_snapshot()
    empty_result = await store.download("empty")
    assert empty_result.data == b""
    assert empty_result.delivered_size == 0
    assert empty_result.delivered_digest == digest_of(b"")
    assert fake.calls == []

    result = await store.download(NAME)
    assert result.info.nuid == "NUID-3"
    assert result.data == body
    assert result.delivered_size == len(body)
    assert result.delivered_digest == digest_of(body)
    assert spool_snapshot() == before

    # The legacy entry point delegates to the same verify-first download.
    aliased = await store.get(NAME)
    assert aliased.data == body
    assert aliased.delivered_digest == digest_of(body)


@pytest.mark.asyncio
async def test_writer_receives_nothing_until_object_is_complete():
    fake = FakeJetStream()
    chunks = split_chunks(b"abcdefghi", 3)
    info = make_info("NUID-3", chunks)
    subject = chunk_subject("NUID-3")
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks
    # The first subscription delivers two chunks, the next one claims no more.
    fake.rounds[subject] = [2, 0]

    writer = UntouchableWriter()
    before = spool_snapshot()
    with pytest.raises(ObjectIncompleteError) as exc:
        await new_store(fake).download(NAME, writeinto=writer, max_resume_attempts=1)

    assert "3 chunk" in str(exc.value)
    assert writer.touches == 0
    assert spool_snapshot() == before
    assert [call[0] for call in fake.calls] == [subject, subject]


@pytest.mark.asyncio
async def test_corrupted_final_chunk_reports_digest_error_before_delivery():
    fake = FakeJetStream()
    good = split_chunks(b"abcdefghi", 3)
    corrupted = [good[0], good[1], b"ghX"]
    info = make_info("NUID-3", good)
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = corrupted

    writer = UntouchableWriter()
    before = spool_snapshot()
    with pytest.raises(DigestMismatchError):
        await new_store(fake).download(NAME, writeinto=writer)

    assert writer.touches == 0
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_short_writes_are_retried_until_ordered_delivery_completes():
    fake = FakeJetStream()
    body = b"abcdefghi"
    chunks = split_chunks(body, 3)
    info = make_info("NUID-3", chunks)
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks

    writer = PartialWriter(bite=2)
    before = spool_snapshot()
    result = await new_store(fake).download(NAME, writeinto=writer)

    assert bytes(writer.buffer) == body
    assert writer.calls > 1
    assert result.data == b""
    assert result.delivered_size == len(body)
    assert result.delivered_digest == digest_of(body)
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_writer_rejection_after_five_bytes_is_distinct_from_verification():
    fake = FakeJetStream()
    body = b"abcdefghi"
    chunks = split_chunks(body, 3)
    info = make_info("NUID-3", chunks)
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks

    writer = RejectAfterWriter(limit=5)
    before = spool_snapshot()
    with pytest.raises(ObjectDeliveryError) as exc:
        await new_store(fake).download(NAME, writeinto=writer)

    assert bytes(writer.buffer) == body[:5]
    assert exc.value.delivered_size == 5
    assert exc.value.delivered_digest == digest_of(body[:5])
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_download_resumes_from_confirmed_sequence_within_same_version():
    fake = FakeJetStream()
    body = b"abcdefghi"
    chunks = split_chunks(body, 3)
    subject = chunk_subject("NUID-3")
    info = make_info("NUID-3", chunks)
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks
    fake.rounds[subject] = [2]

    result = await new_store(fake).download(NAME)

    assert result.data == body
    assert fake.calls == [(subject, None), (subject, 3)]
    assert fake.get_info_calls[meta_subject()] == 2


@pytest.mark.asyncio
async def test_redelivered_chunk_stays_bound_to_certified_version():
    fake = FakeJetStream()
    body = b"abcdefghi"
    chunks = split_chunks(body, 3)
    subject = chunk_subject("NUID-3")
    info = make_info("NUID-3", chunks)
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks
    # First round drops the connection after two chunks; the re-fetch
    # redelivers chunk 2 before handing over the missing chunk 3.
    fake.rounds[subject] = [2]
    fake.scripted_rounds[subject] = {1: [(2, chunks[1]), (3, chunks[2])]}

    result = await new_store(fake).download(NAME)

    assert result.data == body
    assert fake.calls == [(subject, None), (subject, 3)]


@pytest.mark.asyncio
async def test_replacement_version_cannot_complete_a_locked_download():
    fake = FakeJetStream()
    old_body = b"abcdefghi"
    old_chunks = split_chunks(old_body, 3)
    new_body = b"abcdefzzz"
    new_chunks = split_chunks(new_body, 3)
    old_info = make_info("NUID-OLD", old_chunks)
    new_info = make_info("NUID-NEW", new_chunks)

    subject = meta_subject()
    chunk = chunk_subject("NUID-OLD")
    fake.meta[subject] = old_info
    fake.chunks["NUID-OLD"] = old_chunks
    fake.chunks["NUID-NEW"] = new_chunks
    fake.rounds[chunk] = [2, 0]
    gate = asyncio.Event()
    fake.recertify_gate = gate

    store = new_store(fake)
    writer = UntouchableWriter()
    before = spool_snapshot()
    task = asyncio.create_task(store.download(NAME, writeinto=writer, max_resume_attempts=1))
    await asyncio.sleep(0.05)
    assert fake.get_info_calls[subject] == 2

    # Same name, same length and identical first two chunks, different stream.
    fake.meta[subject] = new_info
    gate.set()

    with pytest.raises(ObjectVersionMismatchError) as exc:
        await task

    assert "NUID-OLD" in str(exc.value)
    assert "NUID-NEW" in str(exc.value)
    assert writer.touches == 0
    # The replacement was detected before another subscription was opened.
    assert fake.calls == [(chunk, None)]
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_uncertifiable_resume_keeps_writer_empty_with_clear_reason():
    fake = FakeJetStream()
    chunks = split_chunks(b"abcdefghi", 3)
    info = make_info("NUID-3", chunks)
    subject = chunk_subject("NUID-3")
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks
    fake.rounds[subject] = [2, 0]
    fake.get_info_failure = NotFoundError()

    writer = UntouchableWriter()
    before = spool_snapshot()
    with pytest.raises(ObjectVersionMismatchError) as exc:
        await new_store(fake).download(NAME, writeinto=writer, max_resume_attempts=1)

    assert "re-certify" in str(exc.value)
    assert writer.touches == 0
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_foreign_chunk_subject_is_rejected_before_spool_tail():
    fake = FakeJetStream()
    chunks = split_chunks(b"abcdefghi", 3)
    info = make_info("NUID-3", chunks)
    subject = chunk_subject("NUID-3")
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks

    foreign_subject = chunk_subject("NUID-OTHER")
    fake.scripted_rounds[subject] = {0: [(1, chunks[0]), (2, chunks[1])]}
    original_subscribe = fake.subscribe

    async def subscribe(subject, stream=None, ordered_consumer=False, config=None):
        sub = await original_subscribe(subject, stream=stream, ordered_consumer=ordered_consumer, config=config)
        for msg in sub._message_iterator._messages:
            if msg.metadata.sequence.stream == 2:
                msg.subject = foreign_subject
        return sub

    fake.subscribe = subscribe

    writer = UntouchableWriter()
    before = spool_snapshot()
    with pytest.raises(ObjectVersionMismatchError):
        await new_store(fake).download(NAME, writeinto=writer)
    assert writer.touches == 0
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_stream_sequence_gap_is_rejected():
    fake = FakeJetStream()
    chunks = split_chunks(b"abcdefghi", 3)
    info = make_info("NUID-3", chunks)
    subject = chunk_subject("NUID-3")
    fake.meta[meta_subject()] = info
    fake.chunks["NUID-3"] = chunks
    fake.scripted_rounds[subject] = {0: [(1, chunks[0]), (3, chunks[2])]}

    with pytest.raises(ObjectChunkError):
        await new_store(fake).download(NAME)


@pytest.mark.asyncio
async def test_interleaved_generations_deliver_only_certified_versions():
    old_body = b"abcdefghi"
    old_chunks = split_chunks(old_body, 3)
    new_body = b"abcdefzzz"
    new_chunks = split_chunks(new_body, 3)
    old_info = make_info("NUID-OLD", old_chunks)
    new_info = make_info("NUID-NEW", new_chunks)

    fake_old = FakeJetStream()
    fake_old.meta[meta_subject()] = old_info
    fake_old.chunks["NUID-OLD"] = old_chunks
    old_subject = chunk_subject("NUID-OLD")
    # The old subscription exits early and never gets to redeliver its tail.
    fake_old.rounds[old_subject] = [2, 0]
    gate = asyncio.Event()
    fake_old.recertify_gate = gate

    fake_new = FakeJetStream()
    fake_new.meta[meta_subject()] = new_info
    fake_new.chunks["NUID-NEW"] = new_chunks

    writer_old = UntouchableWriter()
    writer_new = PartialWriter(bite=4)
    before = spool_snapshot()

    old_task = asyncio.create_task(new_store(fake_old).download(NAME, writeinto=writer_old, max_resume_attempts=1))
    await asyncio.sleep(0.05)
    assert fake_old.get_info_calls[meta_subject()] == 2

    # The same-named entry is replaced while the old generation is parked.
    fake_old.meta[meta_subject()] = new_info

    new_result = await new_store(fake_new).download(NAME, writeinto=writer_new)
    assert new_result.info.nuid == "NUID-NEW"
    assert bytes(writer_new.buffer) == new_body

    gate.set()
    results = await asyncio.gather(old_task, return_exceptions=True)
    assert isinstance(results[0], ObjectVersionMismatchError)

    assert writer_old.touches == 0
    assert fake_old.calls == [(old_subject, None)]
    assert new_result.delivered_size == len(new_body)
    assert new_result.delivered_digest == digest_of(new_body)
    assert spool_snapshot() == before


@pytest.mark.asyncio
async def test_nonempty_object_without_registered_chunks_is_bad_meta():
    fake = FakeJetStream()
    info = make_info("NUID-BAD", [b"abc"], body=b"abc")
    info.chunks = 0
    fake.meta[meta_subject()] = info

    with pytest.raises(BadObjectMetaError):
        await new_store(fake).download(NAME)
