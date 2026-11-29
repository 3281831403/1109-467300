# Copyright 2026 Julien Danjou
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

"""Partition-aware backfill support for :class:`~tenacity.AsyncRetrying`.

A supplier can read a manifest in several partitions.  Some partitions stand on
their own, while others are halves of the same manifest and may only be used
together once both halves of the same source version have been read.

This module keeps that bookkeeping out of the retry loop itself: the reader
returns receipts and exception groups, and :class:`PartitionBackfill` decides
which partitions still need to be read and which data may be ingested.
"""

import builtins
import dataclasses
import typing as t
from collections.abc import Iterable, Mapping

__all__ = [
    "CompositeManifest",
    "PartitionBackfill",
    "PartitionBackfillResult",
    "PartitionFailure",
    "PartitionReceipt",
    "group_failures",
]

Partition = t.Any
SourceVersion = t.Any

#: Attribute used to tag an exception, a group or a receipt with its partition.
PARTITION_ATTR = "partition"
#: Attribute used to tag an exception, a group or a receipt with its source version.
SOURCE_VERSION_ATTR = "source_version"

_UNSET = object()

# Exception groups only exist on Python 3.11+.  Looking the type up on
# ``builtins`` keeps this module importable (and type-checkable) on 3.10 while
# still working at runtime on newer interpreters.
_BaseExceptionGroup: t.Any = getattr(builtins, "BaseExceptionGroup", ())


def _is_group(exc: BaseException) -> bool:
    return isinstance(exc, _BaseExceptionGroup)


def _field(obj: object, name: str) -> t.Any:
    """Read *name* from a mapping or an object, returning ``None`` if absent."""
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _partition_of(obj: object) -> Partition | object:
    if isinstance(obj, Mapping):
        value = obj.get(PARTITION_ATTR, obj.get("partition_id", _UNSET))
    else:
        value = getattr(obj, PARTITION_ATTR, getattr(obj, "partition_id", _UNSET))
    if value is None:
        # ``partition=None`` is never a meaningful tag; treat it as absent so
        # that the enclosing group's default ownership applies.
        return _UNSET
    return value


def _version_of(obj: object) -> SourceVersion | object:
    if isinstance(obj, Mapping):
        value = obj.get(
            SOURCE_VERSION_ATTR, obj.get("sourceVersion", obj.get("version", _UNSET))
        )
    else:
        value = getattr(
            obj,
            SOURCE_VERSION_ATTR,
            getattr(obj, "sourceVersion", getattr(obj, "version", _UNSET)),
        )
    return value


def _is_older(candidate: SourceVersion, current: SourceVersion) -> bool:
    """Whether *candidate* is an older version than *current*.

    Versions are usually integers, but any ordered value is accepted.  When two
    versions cannot be compared they are treated as different rather than
    older, so a freshly delivered receipt is never silently discarded.
    """
    try:
        return bool(candidate < current)
    except (TypeError, ValueError):
        return False


@dataclasses.dataclass(frozen=True)
class CompositeManifest:
    """A manifest made of several partitions that must share a version.

    ``partitions`` lists the partitions that make up the manifest.  All of them
    for the same source version must be available before any of them is usable.
    """

    name: str
    partitions: tuple[Partition, ...]

    def __post_init__(self) -> None:
        if len(self.partitions) < 1:
            raise ValueError("a composite manifest needs at least one partition")
        if len(set(self.partitions)) != len(self.partitions):
            raise ValueError("a composite manifest cannot repeat a partition")

    def contains(self, partition: Partition) -> bool:
        return partition in self.partitions

    @classmethod
    def halves(
        cls, name: str, left: Partition, right: Partition
    ) -> "CompositeManifest":
        """Convenience constructor for the common two-part case."""
        return cls(name=name, partitions=(left, right))

    def __or__(self, other: "CompositeManifest") -> "CompositeManifest":
        return CompositeManifest(
            name=f"{self.name}|{other.name}",
            partitions=self.partitions + other.partitions,
        )


@dataclasses.dataclass(frozen=True)
class PartitionReceipt:
    """A successful read of one partition at a given source version."""

    partition: Partition
    version: SourceVersion
    data: t.Any = None
    raw: t.Any = None

    @classmethod
    def from_value(
        cls, value: t.Any, default_partition: Partition | None = None
    ) -> "PartitionReceipt":
        """Build a receipt from a mapping/object or return an existing receipt."""
        if isinstance(value, PartitionReceipt):
            return value
        partition = _partition_of(value)
        if partition is _UNSET:
            partition = default_partition
        version = _version_of(value)
        if version is _UNSET:
            raise ValueError(
                "a partition receipt must carry a source version "
                f"({SOURCE_VERSION_ATTR!r})"
            )
        return cls(
            partition=partition,
            version=version,
            data=_field(value, "data"),
            raw=value,
        )


@dataclasses.dataclass
class PartitionFailure:
    """One failure occurrence, attributed to the partition where it appeared.

    ``path`` records the position of the occurrence in the exception tree and
    ``duplicate`` distinguishes the same exception object appearing more than
    once.  ``transient`` is filled in by the retry predicate for that single
    occurrence.
    """

    exception: BaseException
    partition: Partition
    version: SourceVersion | None
    path: tuple[int, ...] = ()
    explicit_partition: bool = False
    explicit_version: bool = False
    duplicate: int = 0
    transient: bool = False


def _recursive_children(exc: BaseException) -> tuple[BaseException, ...]:
    """Children of an exception group, or an empty tuple for a leaf."""
    if not _is_group(exc):
        return ()
    return tuple(t.cast("t.Any", exc).exceptions)


def _walk(
    exc: BaseException,
    *,
    inherited_partition: Partition | object = _UNSET,
    inherited_version: SourceVersion | object = _UNSET,
    path: tuple[int, ...] = (),
    occurrences: dict[int, int],
) -> t.Iterator[PartitionFailure]:
    own_partition = _partition_of(exc)
    explicit_partition = own_partition is not _UNSET
    partition = own_partition if explicit_partition else inherited_partition
    own_version = _version_of(exc)
    explicit_version = own_version is not _UNSET
    version = own_version if explicit_version else inherited_version

    is_group = _is_group(exc)
    if not is_group:
        if partition is _UNSET:
            raise ValueError(
                "cannot attribute a failure to a partition: no partition on the "
                f"exception and no enclosing group ({PARTITION_ATTR!r})"
            )
        seen = occurrences.get(id(exc), 0)
        occurrences[id(exc)] = seen + 1
        yield PartitionFailure(
            exception=exc,
            partition=partition,
            version=None if version is _UNSET else version,
            path=path,
            explicit_partition=explicit_partition,
            explicit_version=explicit_version,
            duplicate=seen,
        )
        return

    for index, child in enumerate(_recursive_children(exc)):
        if child is exc:
            # A self-referential group cannot be descended into safely.
            continue
        yield from _walk(
            child,
            inherited_partition=partition,
            inherited_version=version,
            path=(*path, index),
            occurrences=occurrences,
        )


def group_failures(
    group: BaseException,
    *,
    partition: Partition | object = _UNSET,
    version: SourceVersion | object = _UNSET,
) -> list[PartitionFailure]:
    """Attribute every failure in *group* to a partition and a version.

    Explicit tags on inner groups or leaves take precedence over inherited
    tags.  Each position in the tree yields one :class:`PartitionFailure`, so
    the same exception object appearing twice is reported twice.
    """

    occurrences: dict[int, int] = {}
    return list(
        _walk(
            group,
            inherited_partition=partition,
            inherited_version=version,
            occurrences=occurrences,
        )
    )


def _failure_sort_key(failure: PartitionFailure) -> tuple[int, ...]:
    return (len(failure.path), *failure.path)


class PartitionBackfill:
    """Bookkeeping for partition-aware manifest backfill runs.

    Create one instance per logical manifest and pass it to
    :meth:`AsyncRetrying.backfill`.  The object carries state across rounds so
    that a reader is only asked for the partitions that are still needed.

    Partitions registered through ``partitions`` stand on their own and are
    ingested as soon as a receipt is accepted.  Partitions in a
    :class:`CompositeManifest` are only ingestible once every half of the same
    source version has been received.
    """

    def __init__(
        self,
        *,
        partitions: Iterable[Partition] = (),
        manifests: Iterable[CompositeManifest] = (),
    ) -> None:
        self._manifest_by_partition: dict[Partition, CompositeManifest | None] = {}
        self._groups_order: list[tuple[Partition, ...]] = []
        self._version: dict[Partition, SourceVersion] = {}
        self._pending: dict[Partition, PartitionReceipt] = {}
        self._ingestible: dict[Partition, PartitionReceipt] = {}
        self._failures: dict[SourceVersion, list[PartitionFailure]] = {}
        # Versions that have been settled (ingested or sealed by a hard
        # failure).  They are not read again even if a stale receipt persists.
        self._settled: set[tuple[Partition, SourceVersion]] = set()
        self._sealed: set[tuple[Partition, SourceVersion]] = set()
        self._rounds = 0
        for partition in partitions:
            self.add_partition(partition)
        for manifest in manifests:
            self.add_manifest(manifest)

    # -- configuration ---------------------------------------------------
    def add_partition(self, partition: Partition) -> None:
        """Register a partition that stands on its own."""
        if partition in self._manifest_by_partition:
            return
        self._manifest_by_partition[partition] = None
        self._groups_order.append((partition,))

    def add_manifest(self, manifest: CompositeManifest) -> None:
        """Register a manifest whose partitions must be read at one version."""
        if any(p in self._manifest_by_partition for p in manifest.partitions):
            raise ValueError(
                "partition already registered: "
                f"{next(p for p in manifest.partitions if p in self._manifest_by_partition)!r}"
            )
        for partition in manifest.partitions:
            self._manifest_by_partition[partition] = manifest
        self._groups_order.append(manifest.partitions)

    @property
    def partitions(self) -> tuple[Partition, ...]:
        return tuple(self._manifest_by_partition)

    @property
    def rounds(self) -> int:
        return self._rounds

    @property
    def pending(self) -> dict[Partition, PartitionReceipt]:
        return dict(self._pending)

    @property
    def ingestible(self) -> dict[Partition, PartitionReceipt]:
        return dict(self._ingestible)

    @property
    def failures(self) -> dict[SourceVersion, list[PartitionFailure]]:
        return {version: list(values) for version, values in self._failures.items()}

    def version(self, partition: Partition) -> SourceVersion | None:
        return self._version.get(partition)

    def _manifest(self, partition: Partition) -> CompositeManifest | None:
        return self._manifest_by_partition.get(partition)

    def _groups(self) -> list[tuple[Partition, ...]]:
        return list(self._groups_order)

    def _group_of(self, partition: Partition) -> tuple[Partition, ...]:
        manifest = self._manifest(partition)
        return manifest.partitions if manifest is not None else (partition,)

    # -- round bookkeeping ----------------------------------------------
    def _paired(self, partition: Partition) -> bool:
        """Whether *partition* has all same-version partners for a manifest."""
        manifest = self._manifest(partition)
        if manifest is None:
            return False
        receipt = self._pending.get(partition)
        if receipt is None:
            return False
        for other in manifest.partitions:
            if other == partition:
                continue
            peer = self._pending.get(other)
            if peer is None or peer.version != receipt.version:
                return False
        return True

    def _required(self) -> tuple[Partition, ...]:
        """Partitions that still need a read for the current version."""
        required: list[Partition] = []
        for group in self._groups():
            for partition in group:
                if partition in self._ingestible or self._paired(partition):
                    continue
                receipt = self._pending.get(partition)
                if receipt is not None and receipt.version == self._version.get(
                    partition
                ):
                    # Obtained for the required version; only its half is
                    # missing, so do not ask for this partition again.
                    continue
                required.append(partition)
        return tuple(required)

    def _failures_for(
        self, partition: Partition, version: SourceVersion | None
    ) -> list[PartitionFailure]:
        if version is None:
            return []
        return [
            failure
            for failure in self._failures.get(version, ())
            if failure.partition == partition
        ]

    def _eligible(self, partition: Partition) -> bool:
        version = self._version.get(partition)
        failures = self._failures_for(partition, version)
        if not failures:
            return True
        return all(failure.transient for failure in failures)

    def next_partitions(self) -> tuple[Partition, ...]:
        """Partitions that should be read in the next round.

        A partition with a hard failure for the required version is left out:
        re-reading it could not change the outcome and it must not block other
        partitions.  It still appears in :attr:`PartitionBackfillResult.missing`
        so that the caller can report it.
        """
        return tuple(
            partition for partition in self._required() if self._eligible(partition)
        )

    def is_blocked(self, partition: Partition) -> bool:
        """Whether *partition* is required but has a non-temporary failure."""
        return partition in self._required() and not self._eligible(partition)

    # -- result handling -------------------------------------------------
    def _record_success(self, receipt: PartitionReceipt) -> None:
        manifest = self._manifest(receipt.partition)
        version = receipt.version
        current = self._version.get(receipt.partition)

        if manifest is None:
            if current is not None and _is_older(version, current):
                return  # Stale cache entry: history only.
            if version == current and receipt.partition in self._ingestible:
                return  # Already ingested.
            self._version[receipt.partition] = version
            self._pending[receipt.partition] = receipt
            self._promote()
            return

        if current is not None and version != current:
            if _is_older(version, current):
                # A cached older receipt must not replace the version the group
                # is currently assembling.
                return
            # The group confirmed a newer version.  Earlier successes and
            # failures stay as history only.
            for partition in manifest.partitions:
                self._version[partition] = version
                self._pending.pop(partition, None)
                self._ingestible.pop(partition, None)
        else:
            for partition in manifest.partitions:
                self._version.setdefault(partition, version)

        self._pending[receipt.partition] = receipt
        self._promote()

    def _promote(self) -> None:
        # A complete group whose every receipt carries the same version may be
        # ingested as a unit.  Older receipts for a half stay pending as
        # history; they never pair with a half of a different version.
        for group in self._groups():
            versions: dict[SourceVersion, list[PartitionReceipt]] = {}
            for partition in group:
                receipt = self._pending.get(partition)
                if receipt is None:
                    continue
                versions.setdefault(receipt.version, []).append(receipt)
            for version, receipts in versions.items():
                if len(receipts) != len(group):
                    continue
                if (group[0], version) in self._sealed:
                    # A hard failure for this exact version seals it even if a
                    # stale receipt for the same version is still cached.
                    continue
                current = self._version.get(group[0])
                if current is None or version != current:
                    continue
                for receipt in receipts:
                    self._ingestible[receipt.partition] = receipt
                    self._pending.pop(receipt.partition, None)
                    self._settled.add((receipt.partition, version))

    def _record_failure(self, failure: PartitionFailure) -> None:
        if failure.version is None:
            return
        self._failures.setdefault(failure.version, []).append(failure)
        current = self._version.get(failure.partition)
        group = self._group_of(failure.partition)
        if current is None or failure.version == current:
            for partition in group:
                self._version.setdefault(partition, failure.version)
            # A failure says nothing about a cached receipt for the same
            # version: that receipt still waits for its half.
        elif not _is_older(failure.version, current):
            # A failure at a newer version means the group moved forward.
            for partition in group:
                self._version[partition] = failure.version
                self._pending.pop(partition, None)
                self._ingestible.pop(partition, None)
        if not failure.transient:
            # The version cannot be served again, but only that version.
            self._sealed.add((group[0], failure.version))

    def _missing(self) -> dict[Partition, SourceVersion | None]:
        missing: dict[Partition, SourceVersion | None] = {}
        for group in self._groups():
            for partition in group:
                if partition in self._ingestible or self._paired(partition):
                    continue
                version = self._version.get(partition)
                receipt = self._pending.get(partition)
                if receipt is not None and receipt.version == version:
                    # Obtained for the required version, waiting for a partner.
                    continue
                if version is not None:
                    missing[partition] = version
                    continue
                manifest = self._manifest(partition)
                if manifest is not None:
                    versions = {
                        self._version[p]
                        for p in manifest.partitions
                        if p in self._version
                    }
                    missing[partition] = (
                        next(iter(versions)) if len(versions) == 1 else None
                    )
                else:
                    missing[partition] = None
        return missing

    def result(self, attempts: int | None = None) -> "PartitionBackfillResult":
        """Build the current result without running another round."""
        return PartitionBackfillResult(
            ingestible=dict(self._ingestible),
            pending=dict(self._pending),
            missing=self._missing(),
            versions=dict(self._version),
            failures={
                version: sorted(values, key=_failure_sort_key)
                for version, values in self._failures.items()
            },
            attempts=self._rounds if attempts is None else attempts,
        )

    def apply(self, outcome: t.Any) -> list[PartitionFailure]:
        """Record one round's outcome and return the new failure occurrences.

        The caller is responsible for marking each returned failure as
        temporary (``failure.transient``) before asking for the next round.
        """
        receipts, groups, explicit = _split_outcome(outcome)
        for value in receipts:
            self._record_success(_as_receipt(value))
        new_failures: list[PartitionFailure] = []
        for group in groups:
            for failure in group_failures(group):
                self._record_failure(failure)
                new_failures.append(failure)
        for failure in explicit:
            if failure.version is None:
                failure.version = self._version.get(failure.partition)
            self._record_failure(failure)
            new_failures.append(failure)
        return new_failures

    def finish(self) -> "PartitionBackfillResult":
        """Build the final result, leaving unsettled versions missing."""
        return self.result()

    # -- entry point -----------------------------------------------------
    def begin_round(self) -> None:
        self._rounds += 1


def _split_outcome(
    outcome: t.Any,
) -> tuple[list[t.Any], list[BaseException], list[PartitionFailure]]:
    """Split a reader's return value into receipts, groups and failures."""
    receipts: list[t.Any] = []
    groups: list[BaseException] = []
    failures: list[PartitionFailure] = []

    def add_group(value: t.Any) -> None:
        if isinstance(value, BaseException):
            groups.append(value)

    if outcome is None:
        return receipts, groups, failures
    if isinstance(outcome, BaseException):
        add_group(outcome)
        return receipts, groups, failures
    if isinstance(outcome, PartitionFailure):
        failures.append(outcome)
        return receipts, groups, failures
    if isinstance(outcome, PartitionReceipt):
        receipts.append(outcome)
        return receipts, groups, failures
    if isinstance(outcome, Mapping):
        for key in ("receipts", "successes", "results", "read"):
            value = outcome.get(key)
            if value is not None:
                receipts.extend(value if _is_iterable(value) else [value])
        for key in ("failures", "errors", "exception_group", "error", "group"):
            value = outcome.get(key)
            if value is None:
                continue
            if isinstance(value, Mapping):
                # Failures grouped by partition or version.
                for nested in value.values():
                    if _is_iterable(nested) and not isinstance(nested, BaseException):
                        for item in nested:
                            if isinstance(item, PartitionFailure):
                                failures.append(item)
                            else:
                                add_group(item)
                    elif isinstance(nested, PartitionFailure):
                        failures.append(nested)
                    else:
                        add_group(nested)
            elif _is_iterable(value) and not isinstance(value, BaseException):
                for item in value:
                    if isinstance(item, PartitionFailure):
                        failures.append(item)
                    else:
                        add_group(item)
            elif isinstance(value, PartitionFailure):
                failures.append(value)
            else:
                add_group(value)
        if not receipts and (
            _partition_of(outcome) is not _UNSET or _version_of(outcome) is not _UNSET
        ):
            # A plain mapping may itself describe one receipt.
            receipts.append(outcome)
        return receipts, groups, failures
    if isinstance(outcome, tuple) and len(outcome) == 2:
        left, right = outcome
        if isinstance(left, Mapping) and not isinstance(left, PartitionReceipt):
            receipts.extend(left.values())
        else:
            receipts.extend(left if _is_iterable(left) else [left])
        if isinstance(right, Mapping):
            for nested in right.values():
                if _is_iterable(nested) and not isinstance(nested, BaseException):
                    for item in nested:
                        if isinstance(item, PartitionFailure):
                            failures.append(item)
                        else:
                            add_group(item)
                elif isinstance(nested, PartitionFailure):
                    failures.append(nested)
                else:
                    add_group(nested)
        elif isinstance(right, PartitionFailure):
            failures.append(right)
        elif _is_iterable(right) and not isinstance(right, BaseException):
            for item in right:
                if isinstance(item, PartitionFailure):
                    failures.append(item)
                else:
                    add_group(item)
        else:
            add_group(right)
        return receipts, groups, failures
    if _is_iterable(outcome):
        for item in outcome:
            if isinstance(item, PartitionFailure):
                failures.append(item)
            elif isinstance(item, BaseException):
                add_group(item)
            else:
                receipts.append(item)
        return receipts, groups, failures
    raise TypeError(f"cannot interpret backfill reader outcome: {outcome!r}")


def _as_receipt(value: t.Any) -> PartitionReceipt:
    receipt = PartitionReceipt.from_value(value)
    if receipt.partition is None:
        raise ValueError("a receipt must identify its partition")
    return receipt


def _is_iterable(value: t.Any) -> bool:
    return isinstance(value, Iterable) and not isinstance(
        value, (str, bytes, bytearray, Mapping, BaseException)
    )


@dataclasses.dataclass(frozen=True)
class PartitionBackfillResult:
    """The outcome of one partition-aware backfill run.

    ``ingestible`` maps partitions whose data may be stored now to the receipts
    that were accepted.  ``pending`` holds receipts that were obtained but
    cannot be used yet because a counterpart of the same version is missing.
    ``missing`` maps every partition that still needs a read to the source
    version required for its manifest (or ``None`` when no version is known
    yet).  ``failures`` keeps every failure, grouped by source version, as
    history.
    """

    ingestible: dict[Partition, PartitionReceipt]
    pending: dict[Partition, PartitionReceipt]
    missing: dict[Partition, SourceVersion | None]
    versions: dict[Partition, SourceVersion]
    failures: dict[SourceVersion, list[PartitionFailure]]
    attempts: int

    @property
    def next_partitions(self) -> tuple[Partition, ...]:
        """The partitions that should be read in the next round."""
        return tuple(self.missing)

    @property
    def queued(self) -> dict[Partition, PartitionReceipt]:
        """Alias for :attr:`pending`: obtained but not usable yet."""
        return dict(self.pending)

    @property
    def blocked(self) -> dict[Partition, list[PartitionFailure]]:
        """Partitions missing at a version with a non-temporary failure.

        Failures are version-specific: a column-contract error on version 7
        prevents that version from being served again, but it does not claim
        that the newer version 8 is unavailable.
        """
        blocked: dict[Partition, list[PartitionFailure]] = {}
        for partition, version in self.missing.items():
            failures = [
                failure
                for failure in self.failures.get(version, ())
                if failure.partition == partition and not failure.transient
            ]
            if failures:
                blocked[partition] = failures
        return blocked

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def exhausted(self) -> bool:
        """Whether partitions are still missing after the run ended."""
        return bool(self.missing)

    def receipts(self) -> list[PartitionReceipt]:
        """All receipts accepted during the run, usable or not."""
        return [*self.ingestible.values(), *self.pending.values()]

    def failed(self, version: SourceVersion) -> list[PartitionFailure]:
        return list(self.failures.get(version, ()))

    def failure_evidence(
        self, version: SourceVersion
    ) -> dict[Partition, list[PartitionFailure]]:
        """Failures for *version*, grouped by their attributed partition."""
        evidence: dict[Partition, list[PartitionFailure]] = {}
        for failure in self.failures.get(version, ()):
            evidence.setdefault(failure.partition, []).append(failure)
        return evidence

    def summary(self) -> str:
        if self.complete:
            return "complete"
        parts = []
        if self.ingestible:
            parts.append("ingestible=" + ",".join(str(p) for p in self.ingestible))
        if self.pending:
            parts.append("pending=" + ",".join(str(p) for p in self.pending))
        if self.missing:
            parts.append("missing=" + ",".join(str(p) for p in self.missing))
        return "; ".join(parts)
