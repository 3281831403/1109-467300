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

import asyncio
import builtins
import typing

import pytest

from tenacity import RetryError, retry_if_exception_cause_type, stop_after_attempt
from tenacity.asyncio import (
    AsyncRetrying,
    CompositeManifest,
    PartitionBackfill,
    PartitionReceipt,
    group_failures,
)

_ExceptionGroup: typing.Any = getattr(builtins, "ExceptionGroup", None)


class Wrapped(Exception):
    partition: typing.Any
    source_version: typing.Any

    def __init__(self, cause: BaseException) -> None:
        super().__init__("wrapped")
        self.__cause__ = cause


class ColumnContractError(Exception):
    partition: typing.Any
    source_version: typing.Any


def _group_v7() -> typing.Any:
    """The failure group from the contract: default B, one leaf explicitly C."""
    wrapper_b = Wrapped(OSError("io"))
    wrapper_c = Wrapped(OSError("io"))
    wrapper_c.partition = "C"
    column = ColumnContractError("bad column")
    column.partition = "C"
    group = _ExceptionGroup("v7", [wrapper_b, wrapper_c, column])
    group.partition = "B"
    group.source_version = 7
    return group


class _Reader:
    def __init__(self, script: list[typing.Any]) -> None:
        self.script = script
        self.seen: list[tuple[typing.Any, ...]] = []

    async def __call__(self, partitions: tuple[typing.Any, ...]) -> typing.Any:
        self.seen.append(partitions)
        return self.script.pop(0)


def _run(
    script: list[typing.Any],
    *,
    stop: typing.Callable[[typing.Any], bool] | None = None,
    retry: typing.Any = retry_if_exception_cause_type(OSError),
) -> tuple[_Reader, typing.Any]:
    book = PartitionBackfill(
        partitions=("A",),
        manifests=(CompositeManifest.halves("manifest", "B", "C"),),
    )
    reader = _Reader(script)
    retrying = AsyncRetrying(
        stop=stop or (lambda retry_state: False),
        retry=retry,
    )
    result = asyncio.run(retrying.backfill(reader, state=book))
    return reader, result


def test_group_failures_attributes_each_position() -> None:
    failures = group_failures(_group_v7())

    assert [(f.partition, f.path, f.duplicate) for f in failures] == [
        ("B", (0,), 0),
        ("C", (1,), 0),
        ("C", (2,), 0),
    ]
    assert failures[0].explicit_partition is False
    assert failures[1].explicit_partition is True
    # The default ownership comes from the enclosing group.
    assert all(f.version == 7 for f in failures)


def test_same_exception_twice_counts_twice() -> None:
    wrapped = Wrapped(OSError("io"))
    wrapped.partition = "C"
    group = _ExceptionGroup("g", [wrapped, wrapped])
    group.partition = "B"
    group.source_version = 1

    failures = group_failures(group)

    assert len(failures) == 2
    assert [f.duplicate for f in failures] == [0, 1]
    assert [f.path for f in failures] == [(0,), (1,)]


def test_inner_group_partition_overrides_default() -> None:
    leaf = ValueError("x")
    inner = _ExceptionGroup("inner", [leaf])
    inner.partition = "C"
    outer = _ExceptionGroup("outer", [inner])
    outer.partition = "B"
    outer.source_version = 3

    failures = group_failures(outer)

    assert len(failures) == 1
    assert failures[0].partition == "C"
    assert failures[0].path == (0, 0)


def test_explicit_partition_beats_inherited_for_leaf() -> None:
    leaf: typing.Any = ValueError("x")
    leaf.partition = "C"
    group = _ExceptionGroup("g", [leaf])
    group.partition = "B"
    group.source_version = 1

    (failure,) = group_failures(group)

    assert failure.partition == "C"
    assert failure.explicit_partition is True


def test_only_b_read_next_when_column_error_seals_c() -> None:
    reader, result = _run(
        [
            [PartitionReceipt("A", 5, "a"), _group_v7()],
            [PartitionReceipt("B", 8, "b8")],
            [PartitionReceipt("C", 6, "c6")],
            [PartitionReceipt("C", 8, "c8")],
        ]
    )

    # A succeeded on the first round; B's retryable failure is re-read while
    # C's hard column-contract failure is not.
    assert reader.seen[1] == ("B",)
    assert set(result.ingestible) == {"A", "B", "C"}
    assert result.missing == {}

    # The v7 failure evidence is still queryable by its original owner.
    evidence = result.failure_evidence(7)
    assert set(evidence) == {"B", "C"}
    assert len(evidence["C"]) == 2
    assert [f.transient for f in evidence["C"]] == [True, False]


def test_cached_older_receipt_does_not_replace_b_version() -> None:
    reader, result = _run(
        [
            [PartitionReceipt("A", 5, "a"), _group_v7()],
            [PartitionReceipt("B", 8, "b8")],
            [PartitionReceipt("C", 6, "c6")],
            [PartitionReceipt("C", 8, "c8")],
        ]
    )

    assert reader.seen[-2:] == [("C",), ("C",)]
    assert result.ingestible["B"].version == 8
    assert result.ingestible["C"].version == 8


def test_budget_exhaustion_reports_ingestible_pending_missing() -> None:
    reader, result = _run(
        [
            [PartitionReceipt("A", 5, "a"), _group_v7()],
            [PartitionReceipt("B", 8, "b8")],
        ],
        stop=stop_after_attempt(2),
    )

    assert reader.seen[1] == ("B",)
    assert set(result.ingestible) == {"A"}
    assert result.pending["B"].version == 8
    assert result.missing == {"C": 8}
    # The column error at version 7 is sealed for that version only; version 8
    # is missing rather than blocked.
    assert result.blocked == {}
    assert result.failure_evidence(7)["C"][-1].transient is False

    evidence = result.failure_evidence(7)
    assert set(evidence) == {"B", "C"}
    assert len(evidence["C"]) == 2


def test_hard_failure_alone_ends_call_without_retryerror() -> None:
    reader, result = _run(
        [
            [PartitionReceipt("A", 5, "a"), _group_v7()],
            [PartitionReceipt("B", 8, "b8")],
        ],
        stop=lambda retry_state: retry_state.attempt_number >= 1,
    )

    # The first round consumes the single allowed attempt, so B is not read.
    assert reader.seen == [("A", "B", "C")]
    assert set(result.ingestible) == {"A"}
    assert result.pending == {}
    assert result.missing == {"B": 7, "C": 7}


def test_column_error_seals_only_its_version() -> None:
    # Version 7 cannot be served again, but that must not prevent version 8
    # from being ingested once both halves arrive.
    reader, result = _run(
        [
            [PartitionReceipt("A", 5, "a"), _group_v7()],
            [PartitionReceipt("B", 8, "b8")],
            [PartitionReceipt("C", 8, "c8")],
            [PartitionReceipt("C", 7, "c7")],
        ]
    )

    # C is asked for version 8, not for the sealed version 7.
    assert reader.seen[:3] == [("A", "B", "C"), ("B",), ("C",)]
    assert result.ingestible["B"].version == 8
    assert result.ingestible["C"].version == 8

    # A v7 receipt for C cannot pair with B's v8 receipt.
    assert result.ingestible["B"].version == 8
    assert result.failure_evidence(7)["C"][-1].transient is False


def test_newer_confirmation_history_only() -> None:
    group_v7 = _group_v7()
    _, result = _run(
        [
            [PartitionReceipt("A", 5, "a")],
            [group_v7],
            [PartitionReceipt("B", 8, "b8")],
            [PartitionReceipt("C", 8, "c8")],
        ]
    )

    assert result.ingestible["B"].version == 8
    assert result.ingestible["C"].version == 8
    assert result.missing == {}
    # Failures for the superseded version remain available as history.
    assert 7 in result.failures


def test_disabled_controller_reads_once() -> None:
    book = PartitionBackfill(
        partitions=("A",),
        manifests=(CompositeManifest.halves("m", "B", "C"),),
    )
    reader = _Reader([PartitionReceipt("A", 1, "a")])
    retrying = AsyncRetrying(enabled=False)

    result = asyncio.run(retrying.backfill(reader, state=book))

    assert reader.seen == [("A", "B", "C")]
    assert set(result.ingestible) == {"A"}


def test_retry_error_still_raised_without_backfill() -> None:
    async def always_fails() -> None:
        raise ValueError("no")

    retrying = AsyncRetrying(stop=stop_after_attempt(2))

    with pytest.raises(RetryError):
        asyncio.run(retrying(always_fails))
