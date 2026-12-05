# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Tests for the intake schema and lifecycle ledger."""

import pathlib

import pytest

from audit.lifecycle import INSTANT
from audit.lifecycle import STABLE
from audit.lifecycle import LifecycleLedger
from audit.schema import AuditInput
from audit.schema import MappingRecord
from audit.schema import ProcessRecord
from audit.schema import Reading
from audit.schema import Sample
from audit.schema import SchemaError
from audit.schema import Window
from audit.schema import load_input


EXAMPLE = (
    pathlib.Path(__file__).resolve().parents[1]
    / "examples"
    / "worked_example.json"
)


def make_process(pid=100, create_time=0.0, exit_time=None):
    return ProcessRecord(pid, create_time, exit_time=exit_time)


def make_sample(sample_id="s1", window=None, stable=False, readings=(),
                events=()):
    return Sample(
        sample_id=sample_id,
        window=window or Window(0, 10),
        signed_stable=stable,
        stable_window=Window(1, 9) if stable else None,
        readings=tuple(readings),
        events=tuple(events),
    )


def base_archive(**overrides):
    values = dict(
        page_size=4096,
        share_rounding="floor",
        external_sharers_min=1,
        external_sharers_max=2,
        group=("100@0.0",),
        processes=(ProcessRecord(100, 0.0),),
        mappings=(MappingRecord("sh1", "shared"),),
        samples=(),
    )
    values.update(overrides)
    return AuditInput(**values)


def test_window_rejects_inverted_interval():
    with pytest.raises(SchemaError):
        Window(10, 5)


def test_pid_plus_create_time_is_the_identity():
    archive = base_archive(
        group=("300@0.0", "300@48.0"),
        processes=(
            ProcessRecord(300, 0.0, exit_time=45.0),
            ProcessRecord(300, 48.0),
        ),
    )
    assert {proc.key for proc in archive.processes} == {
        "300@0.0",
        "300@48.0",
    }


def test_duplicate_identity_rejected():
    with pytest.raises(SchemaError):
        base_archive(processes=(ProcessRecord(100, 0.0),
                                ProcessRecord(100, 0.0)))


def test_group_must_name_known_process():
    with pytest.raises(SchemaError):
        base_archive(group=("999@1.0",))


def test_signed_stable_requires_stable_window():
    with pytest.raises(SchemaError):
        Sample("s", Window(0, 10), True, None, ())


def test_reading_outside_sample_window_rejected():
    reading = Reading(
        "100@0.0", "sh1", pss_pages=0.5,
        read_window=Window(20, 25),
    )
    with pytest.raises(SchemaError):
        base_archive(
            samples=(make_sample(readings=(reading,)),)
        )


def test_stable_reading_attested_on_whole_interval():
    reading = Reading("100@0.0", "sh1", pss_pages=0.5)
    archive = base_archive(
        samples=(make_sample(stable=True, readings=(reading,)),)
    )
    ledger = LifecycleLedger.build(archive)
    (att,) = ledger.attestations
    assert att.strength == STABLE
    assert att.window == Window(1, 9)
    assert att.covers(5)
    assert not ledger.quarantined


def test_disjoint_read_windows_are_separate_instant_attestations():
    archive = base_archive(
        group=("100@0.0", "200@0.0"),
        processes=(ProcessRecord(100, 0.0), ProcessRecord(200, 0.0)),
        samples=(
            make_sample(
                window=Window(70, 80),
                readings=(
                    Reading("100@0.0", "sh1", pss_pages=0.5,
                            read_window=Window(71, 73)),
                    Reading("200@0.0", "sh1", pss_pages=0.5,
                            read_window=Window(76, 78)),
                ),
            ),
        ),
    )
    ledger = LifecycleLedger.build(archive)
    windows = {att.process: att.window for att in ledger.attestations}
    assert windows == {"100@0.0": Window(71, 73),
                       "200@0.0": Window(76, 78)}
    assert all(att.strength == INSTANT for att in ledger.attestations)
    # No single instant is covered by both readings: they cannot be merged.
    coverage = [
        instant
        for instant in (72, 77)
        if len(ledger.attestations_at(instant)) == 2
    ]
    assert coverage == []


def test_straddling_reclaim_without_read_window_is_quarantined():
    archive = base_archive(
        samples=(
            make_sample(
                window=Window(40, 60),
                events=({"process": "100@0.0", "event": "reclaim",
                         "at": 50, "mapping": "sh1"},),
                readings=(Reading("100@0.0", "sh1", pss_pages=0.5),),
            ),
        ),
    )
    ledger = LifecycleLedger.build(archive)
    assert not ledger.attestations
    (item,) = ledger.quarantined
    assert item.reason.startswith("sample spans exit")


def test_same_event_is_kept_when_item_has_read_window():
    archive = base_archive(
        samples=(
            make_sample(
                window=Window(40, 60),
                events=({"process": "100@0.0", "event": "reclaim",
                         "at": 50, "mapping": "sh1"},),
                readings=(
                    Reading("100@0.0", "sh1", pss_pages=0.5,
                            read_window=Window(41, 49)),
                ),
            ),
        ),
    )
    ledger = LifecycleLedger.build(archive)
    assert len(ledger.attestations) == 1
    assert not ledger.quarantined


def test_reading_after_process_exit_is_dropped():
    archive = base_archive(
        processes=(ProcessRecord(100, 0.0, exit_time=5.0),),
        samples=(
            make_sample(
                window=Window(10, 20),
                readings=(Reading("100@0.0", "sh1", pss_pages=0.5),),
            ),
        ),
    )
    ledger = LifecycleLedger.build(archive)
    assert not ledger.attestations
    assert ledger.quarantined


def test_example_archive_loads():
    archive = load_input(EXAMPLE)
    assert archive.page_size == 4096
    assert len(archive.samples) == 5
