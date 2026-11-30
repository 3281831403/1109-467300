"""Deterministic, in-memory stand-in for a JetStream-backed KV bucket.

No ``nats-server`` binary is available in this workspace, so the handover
drama is replayed against a scripted stream that reproduces the parts of the
real KV semantics the archive clerk relies on. The read entry points mirror
``nats.key_value.KeyValue`` one-to-one:

* :meth:`ScriptedKV.get`        -> ``KeyValue.get`` (raises on DEL/PURGE)
* :meth:`ScriptedKV.read_entry` -> ``KeyValue._get`` (entry regardless of op)
* :meth:`ScriptedKV.put` / ``delete`` / ``purge`` -> the same named methods

The returned objects are genuine ``KeyValueEntry`` instances built with the
package's own header/op helpers, so clerk code behaves exactly as it would
against a live bucket. The stream enforces ``max_msgs_per_subject`` history,
physically evicting over-limit revisions (the "旧修订已逐出" condition) and
implements KV purge as subject rollup plus a PURGE marker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from nats.jetstream.errors import MessageNotFoundError
from nats.key_value import (
    KV_DEL,
    KV_OP,
    KV_PURGE,
    MSG_ROLLUP,
    MSG_ROLLUP_SUBJECT,
    KeyValueEntry,
    KeyValueOp,
    KeyNotFoundError,
    _key_valid,
    _op_from_headers,
)


@dataclass(frozen=True)
class StoredMessage:
    """One message inside the backing JetStream stream."""

    sequence: int
    subject: str
    data: bytes
    time: datetime
    headers: dict[str, str]


class ScriptedKV:
    """Scripted KV bucket with the same observable read semantics as the real one."""

    def __init__(self, bucket: str, *, history: int = 2) -> None:
        self._bucket = bucket
        self._history = history
        self._prefix = f"$KV.{bucket}."
        self._messages: dict[int, StoredMessage] = {}
        self._subject_seqs: dict[str, list[int]] = {}
        self._next_seq = 1

    @property
    def bucket(self) -> str:
        return self._bucket

    @property
    def first_seq(self) -> int | None:
        return min(self._messages) if self._messages else None

    @property
    def last_seq(self) -> int | None:
        return max(self._messages) if self._messages else None

    def _subject(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def _append(self, key: str, data: bytes, headers: dict[str, str], *, now: datetime) -> StoredMessage:
        subject = self._subject(key)
        message = StoredMessage(
            sequence=self._next_seq,
            subject=subject,
            data=data,
            time=now,
            headers=dict(headers),
        )
        self._messages[self._next_seq] = message
        self._subject_seqs.setdefault(subject, []).append(self._next_seq)
        self._next_seq += 1
        self._enforce_history(subject)
        return message

    def _enforce_history(self, subject: str) -> None:
        """Mirror max_msgs_per_subject: oldest revisions physically leave the stream."""
        seqs = self._subject_seqs.get(subject, [])
        while len(seqs) > self._history:
            evicted = seqs.pop(0)
            self._messages.pop(evicted, None)

    def put(self, key: str, value: bytes, *, now: datetime) -> int:
        if not _key_valid(key):
            raise KeyNotFoundError(key)
        return self._append(key, value, {}, now=now).sequence

    def delete(self, key: str, *, now: datetime) -> int:
        if not _key_valid(key):
            raise KeyNotFoundError(key)
        return self._append(key, b"", {KV_OP: KV_DEL}, now=now).sequence

    def purge(self, key: str, *, now: datetime) -> int:
        """Subject rollup: every prior revision for the key is removed, then a PURGE marker lands."""
        if not _key_valid(key):
            raise KeyNotFoundError(key)
        subject = self._subject(key)
        for seq in self._subject_seqs.pop(subject, []):
            self._messages.pop(seq, None)
        marker = self._append(
            key,
            b"",
            {KV_OP: KV_PURGE, MSG_ROLLUP: MSG_ROLLUP_SUBJECT},
            now=now,
        )
        return marker.sequence

    def get_message(self, sequence: int) -> StoredMessage:
        """Stream-level read by sequence; mirrors ``Stream.get_message`` failures."""
        message = self._messages.get(sequence)
        if message is None:
            raise MessageNotFoundError(f"message sequence {sequence} not found")
        return message

    def get_last_message_for_subject(self, subject: str) -> StoredMessage:
        seqs = self._subject_seqs.get(subject)
        if not seqs:
            raise MessageNotFoundError(f"no message for subject {subject}")
        return self._messages[seqs[-1]]

    def read_entry(self, key: str, revision: int | None = None) -> KeyValueEntry:
        """Entry point mirroring ``KeyValue._get``: returns the entry regardless of operation."""
        if not _key_valid(key):
            raise KeyNotFoundError(key)
        subject = self._subject(key)
        try:
            if revision is not None:
                message = self.get_message(revision)
            else:
                message = self.get_last_message_for_subject(subject)
        except MessageNotFoundError as exc:
            raise KeyNotFoundError(key) from exc

        if revision is not None and message.subject != subject:
            raise KeyNotFoundError(key)

        return KeyValueEntry(
            bucket=self._bucket,
            key=key,
            value=message.data,
            revision=message.sequence,
            created=message.time,
            delta=0,
            operation=_op_from_headers(message.headers),
        )

    def get(self, key: str, revision: int | None = None) -> KeyValueEntry:
        """Entry point mirroring public ``KeyValue.get``: PUT rows only, else KeyNotFoundError."""
        entry = self.read_entry(key, revision)
        if entry.operation != KeyValueOp.PUT:
            raise KeyNotFoundError(key)
        return entry

    def snapshot_subject_seqs(self) -> dict[str, list[int]]:
        """Diagnostic view of which revisions still physically exist, per subject."""
        return {subject: list(seqs) for subject, seqs in self._subject_seqs.items()}

    def physically_evict(self, key: str) -> None:
        """Simulate downtime loss (max-age/max-ms eviction or stream truncation).

        Unlike :meth:`purge`, no marker is appended and the sequence counter does
        not move: the revisions simply stop being readable, exactly as old
        revisions that have already left the stream before a handover resumes.
        """
        subject = self._subject(key)
        for seq in self._subject_seqs.pop(subject, []):
            self._messages.pop(seq, None)


def utc_clock(base: datetime, position: int) -> datetime:
    """Deterministic timestamp for journal position ``position``."""
    return base.astimezone(timezone.utc).replace(microsecond=0) + timedelta(seconds=position)
