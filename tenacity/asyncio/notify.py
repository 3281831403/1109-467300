# Copyright 2026 the tenacity authors.
#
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

"""Notification-driven supplementary reads for :class:`AsyncRetrying`.

A directory service publishes a :class:`PartitionNotification` whenever a
partition may hold new data.  Instead of always sleeping for the whole wait
window, an asynchronous collection call can wait for *its own* partitions and
start a supplementary read as soon as a relevant notification is published,
falling back to the wait limit when nothing arrives.

The :class:`NotificationBus` is shared between calls and remembers every
notification it has seen, so a notification published before a call started
waiting is still available to it.  Each call tracks independently which
notifications it has already used: a notification consumed by one call never
affects another, and within a single call a notification can trigger at most
one early read.
"""

import asyncio
import dataclasses
import time
import typing as t
from collections.abc import Mapping

from tenacity._utils import override

_NEG_INF = float("-inf")


def _now() -> float:
    return time.monotonic()


@dataclasses.dataclass(frozen=True, slots=True)
class PartitionNotification:
    """A notice that ``partition`` may hold data at ``sequence`` (or higher)."""

    partition: t.Hashable
    sequence: int
    published_at: float = dataclasses.field(default_factory=_now)

    @override
    def __repr__(self) -> str:
        return (
            f"PartitionNotification(partition={self.partition!r}, "
            f"sequence={self.sequence!r}, published_at={self.published_at!r})"
        )


@dataclasses.dataclass(frozen=True, slots=True)
class NotificationTrigger:
    """Why a supplementary read was released.

    ``notification`` is the :class:`PartitionNotification` that released the
    read, or ``None`` when the wait limit was reached without one.
    """

    notification: PartitionNotification | None

    @property
    def timed_out(self) -> bool:
        """Return whether the read was released by the wait limit."""
        return self.notification is None


class _NotificationWait:
    """Per-call bookkeeping for one waiting collection call.

    Each collection call owns a private instance, so consuming a notification
    never affects any other call.
    """

    __slots__ = ("_bus", "_consumed", "_last_observed", "_partitions")

    def __init__(
        self,
        bus: "NotificationBus",
        partitions: t.Collection[t.Hashable],
        last_observed: t.Mapping[t.Hashable, int],
    ) -> None:
        self._bus = bus
        # Preserve order while removing duplicates.
        self._partitions: list[t.Hashable] = list(dict.fromkeys(partitions))
        # (partition, sequence) pairs that have already released a read for
        # this call, so a re-sent notification at the same sequence cannot
        # trigger it again.
        self._consumed: set[tuple[t.Hashable, int]] = set()
        # Copy the caller-provided map; never retain a reference to live state.
        self._last_observed: dict[t.Hashable, int] = dict(last_observed)

    def _eligible(self, notification: PartitionNotification) -> bool:
        if notification.partition not in self._partitions:
            return False
        if (notification.partition, notification.sequence) in self._consumed:
            return False
        # A notification at or below a version the call has already observed
        # can no longer release a read ahead of the wait limit.
        return notification.sequence > self._last_observed.get(
            notification.partition, _NEG_INF
        )

    def _snapshot(self) -> list[PartitionNotification]:
        return [
            notification
            for notification in self._bus.snapshot()
            if self._eligible(notification)
        ]

    @staticmethod
    def _pick(
        eligible: t.Collection[PartitionNotification],
    ) -> PartitionNotification:
        # The newest eligible notification wins, so a call that starts waiting
        # late goes straight to the latest published version rather than replaying
        # every older notice. Ties (same timestamp) break on sequence then partition
        # for a deterministic choice.
        return max(
            eligible,
            key=lambda item: (item.published_at, item.sequence, repr(item.partition)),
        )

    async def wait(self, timeout: float) -> NotificationTrigger:
        """Wait up to ``timeout`` seconds for an eligible notification.

        Notifications already published at the wait-limit instant win over the
        timeout; a notification published only after the timeout has settled is
        left for a later round.
        """
        deadline = _now() + max(0.0, timeout)
        event = self._bus._register()  # noqa: SLF001
        try:
            while True:
                # Clear before snapshotting so a publish landing in between is
                # neither missed (it is in the snapshot) nor able to leave the
                # event stuck for the next round.
                event.clear()
                eligible = self._snapshot()
                if eligible:
                    notification = self._pick(eligible)
                    self._consumed.add((notification.partition, notification.sequence))
                    return NotificationTrigger(notification)

                remaining = deadline - _now()
                if remaining <= 0:
                    return NotificationTrigger(None)

                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    # Yield one loop iteration before settling the timeout.
                    # A notification published at the deadline (before the
                    # timeout settled) is now observable and takes precedence;
                    # one published only afterwards is left for a later round.
                    await asyncio.sleep(0)
                    eligible = self._snapshot()
                    if eligible:
                        notification = self._pick(eligible)
                        self._consumed.add(
                            (notification.partition, notification.sequence)
                        )
                        return NotificationTrigger(notification)
                    return NotificationTrigger(None)
        finally:
            self._bus._unregister(event)  # noqa: SLF001

    def note_observed(self, observed: t.Mapping[t.Hashable, int]) -> None:
        """Record the highest version actually seen on each partition."""
        for partition, sequence in observed.items():
            current = self._last_observed.get(partition, _NEG_INF)
            if sequence > current:
                self._last_observed[partition] = sequence


class NotificationBus:
    """Shared stream of partition notifications.

    A single bus is typically shared by every collection call watching the same
    directory service.  Notifications are retained forever, so a call that
    starts waiting late can still be released by a notification that was
    published earlier.
    """

    def __init__(self) -> None:
        self._notifications: list[PartitionNotification] = []
        # Maps each waiter's event to the event loop it belongs to (or None).
        self._waiters: dict[asyncio.Event, asyncio.AbstractEventLoop | None] = {}

    def publish(self, partition: t.Hashable, sequence: int) -> PartitionNotification:
        """Publish a notification for ``partition`` at ``sequence``."""
        notification = PartitionNotification(partition=partition, sequence=sequence)
        self._notifications.append(notification)
        self._wake()
        return notification

    def publish_notification(self, notification: PartitionNotification) -> None:
        """Publish a pre-built :class:`PartitionNotification`."""
        self._notifications.append(notification)
        self._wake()

    def _wake(self) -> None:
        if not self._waiters:
            return
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        for event, loop in tuple(self._waiters.items()):
            if current is loop:
                event.set()
            elif loop is not None:
                # Publishing from another thread (e.g. an executor callback).
                loop.call_soon_threadsafe(event.set)

    def _register(self) -> asyncio.Event:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        event = asyncio.Event()
        self._waiters[event] = loop
        return event

    def _unregister(self, event: asyncio.Event) -> None:
        self._waiters.pop(event, None)

    def snapshot(self) -> tuple[PartitionNotification, ...]:
        """Return every notification published so far, in publish order."""
        return tuple(self._notifications)

    def latest(self, partition: t.Hashable) -> PartitionNotification | None:
        """Return the latest notification for ``partition`` if any."""
        result: PartitionNotification | None = None
        for notification in self._notifications:
            if notification.partition == partition:
                result = notification
        return result

    def new_wait(
        self,
        partitions: t.Collection[t.Hashable],
        last_observed: t.Mapping[t.Hashable, int] | None = None,
    ) -> _NotificationWait:
        """Create an independent waiter for one collection call."""
        return _NotificationWait(self, partitions, last_observed or {})


@dataclasses.dataclass(frozen=True, slots=True)
class ReadReceipt:
    """The source's acknowledgement of a supplementary read.

    ``observed`` maps every watched partition to the highest sequence the read
    actually found.  It is populated even when the read comes back empty, so an
    empty read still reports the last known sequence rather than nothing.
    """

    observed: Mapping[t.Hashable, int]

    @override
    def __repr__(self) -> str:
        return f"ReadReceipt(observed={dict(self.observed)!r})"


class NotificationRetry:
    """Configuration for notification-driven supplementary reads.

    Pass an instance as the ``notification`` argument of
    :class:`~tenacity.AsyncRetrying` (or ``@retry``) to let each collection
    call wait for its own partitions instead of sleeping blindly.

    :param bus: shared stream of partition notifications.
    :param partitions: partitions this retrying object's calls watch.
    :param initial_observed: highest sequence already known per partition before
        the first supplementary read (e.g. the value from a previous poll).
    :param receipt_of: extract a :class:`ReadReceipt` from a read result.  When
        omitted, the result is used directly when it already is a receipt.
    """

    def __init__(
        self,
        bus: NotificationBus,
        partitions: t.Collection[t.Hashable],
        initial_observed: t.Mapping[t.Hashable, int] | None = None,
        receipt_of: t.Callable[[t.Any], ReadReceipt | Mapping[t.Hashable, int]]
        | None = None,
    ) -> None:
        if not partitions:
            raise ValueError("NotificationRetry requires at least one partition")
        self.bus = bus
        self.partitions: tuple[t.Hashable, ...] = tuple(dict.fromkeys(partitions))
        self.initial_observed: dict[t.Hashable, int] = dict(initial_observed or {})
        self.receipt_of = receipt_of

    def _to_receipt(self, result: t.Any) -> ReadReceipt:
        if isinstance(result, ReadReceipt):
            return result
        if self.receipt_of is not None:
            extracted = self.receipt_of(result)
            if isinstance(extracted, ReadReceipt):
                return extracted
            return ReadReceipt(extracted)
        raise TypeError(
            "Supplementary read returned no ReadReceipt; supply receipt_of to "
            "NotificationRetry to extract one from the result."
        )

    def start_session(self) -> "NotificationRetrySession":
        """Create the independent waiting state for one collection call."""
        return NotificationRetrySession(self)


class NotificationRetrySession:
    """Per-call waiting state; one instance per wrapped-function invocation."""

    __slots__ = ("_config", "_wait")

    def __init__(self, config: NotificationRetry) -> None:
        self._config = config
        self._wait = config.bus.new_wait(config.partitions, config.initial_observed)

    async def wait(self, timeout: float) -> NotificationTrigger:
        """Wait up to ``timeout`` for a notification, else hit the limit."""
        return await self._wait.wait(timeout)

    def record(self, result: t.Any) -> ReadReceipt:
        """Record a read's receipt and update the call's observed versions."""
        receipt = self._config._to_receipt(result)  # noqa: SLF001
        self._wait.note_observed(receipt.observed)
        return receipt
