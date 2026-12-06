"""Tests for compact_intseq reconciliation, writing, and catalog queries."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import rdata
from rdata.compact_intseq import (
    AmbiguousSequenceError,
    CompactSequence,
    ExplicitGapError,
    ReadbackError,
    ReconciliationResult,
    SampleCell,
    SourceTicket,
    TrueNAError,
    UnsignedCatalog,
    UnsignedCatalogDirectory,
    VersionConflictError,
    Window,
    describe_readback,
    reconcile,
    sign,
    write_compact_intseq_rds,
    write_unsigned_catalog,
)


def ticket(
    column: str,
    origin: int | None,
    step: int,
    position_start: int,
    position_end: int,
    version: int | str = 7,
) -> SourceTicket:
    """Build a source ticket."""
    return SourceTicket(
        column=column,
        origin=origin,
        step=step,
        position_start=position_start,
        position_end=position_end,
        version=version,
    )


def window(
    position: int,
    length: int,
    tickets: tuple[SourceTicket, ...],
    group: int | str = 7,
) -> Window:
    """Build a fixed window."""
    return Window(
        position=position,
        length=length,
        tickets=tickets,
        group=group,
    )


def test_version_conflict_across_signing_group() -> None:
    """Adjacent windows in one group cannot use different versions."""
    windows = (
        window(0, 2, (ticket("A", 101, 2, 0, 1, 7),)),
        window(2, 1, (ticket("A", 101, 2, 2, 2, 8),)),
        window(3, 1, (ticket("A", 101, 2, 3, 3, 8),)),
    )
    result = reconcile(windows)
    assert not result.signable
    assert isinstance(result.error, VersionConflictError)


def test_same_group_version_constrains_non_adjacent_windows() -> None:
    """A far-away window in the same group also fixes the version."""
    windows = (
        window(0, 1, (ticket("A", 101, 2, 0, 0, 7),)),
        window(1, 1, (ticket("A", 103, 2, 0, 0, 8),)),
        window(5, 1, (ticket("A", 111, 2, 5, 5, 7),)),
    )
    result = reconcile(windows)
    assert not result.signable
    assert isinstance(result.error, ExplicitGapError)


def test_ambiguous_middle_provenance_signs_fixed_sequence() -> None:
    """Two sources with equal values leave only the middle provenance open."""
    windows = (
        window(0, 1, (ticket("A", 101, 2, 0, 0),)),
        window(1, 2, (
            ticket("B", 103, 2, 0, 1),
            ticket("C", 101, 2, 1, 2),
        )),
        window(3, 1, (ticket("D", 101, 2, 3, 3),)),
    )
    result = reconcile(windows)
    assert result.signable
    assert result.can_handoff
    assert result.sequence == CompactSequence(length=4, start=101, step=2)
    assert [item.column for item in result.provenance] == ["A", "D"]
    assert [item.start for item in result.ambiguous] == [1]
    alternatives = result.ambiguous[0].alternatives
    assert {item.column for item in alternatives} == {"B", "C"}


def test_divergent_legal_versions_are_refused() -> None:
    """Different arithmetic sequences cannot be signed as one artifact."""
    windows = (
        window(0, 1, (
            ticket("A", 101, 2, 0, 0),
            ticket("B", 101, 4, 0, 0),
        )),
        window(1, 1, (
            ticket("A", 101, 2, 1, 1),
            ticket("B", 101, 4, 1, 1),
        )),
    )
    result = reconcile(windows, verify_readback=False)
    assert not result.signable
    assert isinstance(result.error, AmbiguousSequenceError)


def test_explicit_gap_and_true_na_are_refused() -> None:
    """An uncovered position or a reachable true NA blocks delivery."""
    gap = (
        window(0, 2, (ticket("A", 101, 2, 0, 1),)),
        window(4, 1, (ticket("A", 109, 2, 4, 4),)),
    )
    assert isinstance(reconcile(gap).error, ExplicitGapError)

    na = (
        window(0, 1, (
            ticket("A", 101, 2, 0, 0),
            ticket("N", None, 1, 0, 0),
        )),
    )
    result = reconcile(na)
    assert not result.signable
    assert isinstance(result.error, TrueNAError)


def test_signed_sample_cell_resolves_or_conflicts() -> None:
    """A signed cell restricts actual values and can rule out an NA source."""
    na = (
        window(0, 1, (
            ticket("A", 101, 2, 0, 0),
            ticket("N", None, 1, 0, 0),
        )),
    )
    result = reconcile(na, (SampleCell(0, 101),))
    assert result.signable
    assert result.can_handoff

    wrong = (
        window(0, 1, (ticket("A", 101, 2, 0, 0),)),
    )
    result = reconcile(wrong, (SampleCell(0, 99),))
    assert not result.signable


def test_reverse_ticket_negative_step_readback_error() -> None:
    """Negative steps are judged by the current reader, not by the format."""
    windows = (window(0, 5, (ticket("A", 10, -1, 0, 4),)),)
    result = reconcile(windows)
    assert not result.signable
    assert isinstance(result.error, ReadbackError)
    failure = result.first_readback_error
    assert failure is not None
    first_bad = 3
    assert failure.position == first_bad
    assert failure.expected == 10 - first_bad
    assert failure.observed is None
    assert [
        (item.column, item.original_position)
        for item in failure.source
    ] == [("A", first_bad)]
    description = describe_readback(result)
    assert description is not None
    assert "output position 3" in description
    assert "A[3]" in description


def test_positive_step_is_handoffable_and_written(tmp_path: Path) -> None:
    """A true compact_intseq RDS is written and reads back intact."""
    windows = (
        window(0, 1, (ticket("A", 101, 2, 0, 0),)),
        window(1, 2, (
            ticket("B", 103, 2, 0, 1),
            ticket("C", 101, 2, 1, 2),
        )),
        window(3, 1, (ticket("D", 101, 2, 3, 3),)),
    )
    result = reconcile(windows)
    path = tmp_path / "sequence.rds"
    readback = write_compact_intseq_rds(path, result)
    assert readback.handoffable
    np.testing.assert_equal(rdata.read_rds(path), np.arange(101, 108, 2))


def test_repeated_original_position_keeps_two_occurrences() -> None:
    """The same original position used twice yields two occurrences."""
    windows = (
        window(0, 1, (ticket("A", 101, 2, 0, 0),)),
        window(1, 1, (ticket("A", 103, 2, 0, 0),)),
    )
    result = reconcile(windows)
    occurrences = list(result.iter_occurrences())
    observed = [
        (item.output_position, item.original_position)
        for item in occurrences
    ]
    assert observed == [(0, 0), (1, 0)]


def test_billion_position_windows_are_not_expanded() -> None:
    """Large windows are reconciled with constant-size arithmetic."""
    length = 2_000_000_000
    windows = (
        window(0, length - 1, (ticket("A", -1_000_000_000, 1, 0,
                                    length - 2),)),
        window(length - 1, 1, (
            ticket("A", -1_000_000_000, 1, length - 1, length - 1),
        )),
    )
    result = reconcile(windows)
    assert result.signable
    assert result.can_handoff
    assert result.readback is not None
    assert result.readback.readback_length == length
    expected = length - 2 - 1_000_000_000
    assert result.value_at(length - 2) == expected


def test_unsigned_catalog_answers_on_demand(tmp_path: Path) -> None:
    """Unsignable read-back results are queryable without expansion."""
    start = 10
    length = 5
    windows = (window(0, length, (ticket("A", start, -1, 0, length - 1),)),)
    result = reconcile(windows)
    directory = tmp_path / "new"
    path = write_unsigned_catalog(directory, result, catalog_id="negative")
    assert path.exists()

    catalog = UnsignedCatalog(directory, catalog_id="negative")
    loaded = catalog.load()
    assert not loaded.signable
    assert loaded.value_at(0) == start
    assert loaded.value_at(3) == start - 3
    assert catalog.provenance_at(3)[0].column == "A"

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["format"] == "rdata-compact-intseq-unsigned/v1"
    attempted = payload["attempted_sequence"]
    assert attempted["length"] == length
    assert attempted["start"] == start
    assert attempted["step"] == -1
    assert attempted["first_position"] == 0

    directory_handle = UnsignedCatalogDirectory(directory)
    assert directory_handle.ids() == ("negative",)


def test_sign_raises_typed_error() -> None:
    """The strict helper raises instead of returning an unsigned result."""
    windows = (window(0, 5, (ticket("A", 10, -1, 0, 4),)),)
    with pytest.raises(ReadbackError):
        sign(windows)


def test_handoffable_catalog_is_rejected(tmp_path: Path) -> None:
    """Handoffable results must not be filed as unsigned."""
    windows = (window(0, 2, (ticket("A", 101, 2, 0, 1),)),)
    result: ReconciliationResult = reconcile(windows)
    with pytest.raises(Exception, match="signable"):
        write_unsigned_catalog(tmp_path, result)


def test_deliver_routes_unverified_signable_to_rds(tmp_path: Path) -> None:
    """Delivery verifies before routing, even without a prior read-back."""
    windows = (window(0, 2, (ticket("A", 101, 2, 0, 1),)),)
    result = reconcile(windows, verify_readback=False)
    assert result.signable

    output = rdata.deliver(tmp_path / "x.rds", result)
    assert not isinstance(output, Path)
    assert output.handoffable


def test_deliver_routes_readback_failure_to_catalog(tmp_path: Path) -> None:
    """A negative-step result is routed to the unsigned catalog."""
    windows = (window(0, 5, (ticket("A", 10, -1, 0, 4),)),)
    result = reconcile(windows, verify_readback=False)
    assert result.signable

    output = rdata.deliver(
        tmp_path / "x.rds",
        result,
        unsigned_directory=tmp_path / "unsigned",
        catalog_id="negative",
    )
    assert isinstance(output, Path)
    assert output.exists()
    assert not (tmp_path / "x.rds").exists()


@pytest.mark.parametrize("file_format", ["xdr", "ascii", "binary"])
@pytest.mark.parametrize("compression", [None, "gzip", "bzip2", "xz"])
def test_written_file_verifies_for_any_format(
    tmp_path: Path,
    file_format: str,
    compression: str | None,
) -> None:
    """Verification inspects the file actually written."""
    sequence = CompactSequence(length=4, start=101, step=2)
    path = tmp_path / "sequence.rds"
    readback = write_compact_intseq_rds(
        path,
        sequence,
        file_format=file_format,  # type: ignore[arg-type]
        compression=compression,  # type: ignore[arg-type]
    )
    assert readback.handoffable
    np.testing.assert_equal(rdata.read_rds(path), np.arange(101, 108, 2))
