# -*- coding: utf-8 -*-
"""Tests for the sparse gather entry point (segyio.sparse).

These tests drive the feature with an independent, countable sample-reading
double (:class:`CountingSampleReader`) backed by small in-memory revision
volumes. The scenario mirrors the supplementary-survey workflow:

* batch positions are real INLINE/CROSSLINE labels and offsets are exact ints;
* position A has offsets 0 and 10, position B only has offset 10;
* A x offset 0 is a *measured all-zero* trace (true zeros, not missing);
* B x offset 10 exists on both the original volume and a supplement volume,
  and the replacement is signed only in the new revision checklist;
* old/new checklist versions route B x 10 to different physical traces;
* reordered calls sharing sample intervals reuse the cached physical windows;
* a revoked-supplement checklist restores the original trace on the next batch
  while arrays already handed out stay readable;
* the same physical sample range is read from a volume at most once.

A second group exercises the real segyio reader/adapter path on freshly
created irregular SEG-Y revision files, and the legacy regular-cube
``f.gather`` interface is regression-checked.
"""

from __future__ import absolute_import

import numpy as np
import numpy.testing as npt
import pytest

import segyio
from segyio.sparse import (
    SparseGather,
    SparseRequest,
    RevisionManifest,
    RevisionVolume,
    PhysicalTrace,
    WindowCache,
    SegySparseSource,
    sparse_gather,
)

from . import testdata


# ---------------------------------------------------------------------------
# Small scenario geometry
# ---------------------------------------------------------------------------

N = 8
A_INLINE, A_CROSSLINE = 1001, 2001
B_INLINE, B_CROSSLINE = 1002, 2002
C_INLINE, C_CROSSLINE = 1003, 2003

A_ZERO = np.zeros(N, dtype=np.float64)
A_OFFSET_10 = np.arange(1.0, N + 1.0)                 # [1..8]
B_ORIGINAL = np.arange(10.0, 10.0 + N)               # [10..17]
B_SUPPLEMENT = np.arange(90.0, 90.0 + N)            # [90..97]
C_DECOY = np.arange(700.0, 700.0 + N)                 # never requested

#: Physical sample store keyed by (volume name, zero-based trace index).
STORE = {
    ("orig", 0): A_ZERO,
    ("orig", 1): A_OFFSET_10,
    ("orig", 2): B_ORIGINAL,
    ("supp", 0): B_SUPPLEMENT,
    ("supp", 1): C_DECOY,
}

B_COORD = (B_INLINE, B_CROSSLINE, 10)
A0_COORD = (A_INLINE, A_CROSSLINE, 0)
A10_COORD = (A_INLINE, A_CROSSLINE, 10)


class CountingSampleReader(object):
    """Independent countable sample-reading double.

    It implements only the minimal reader boundary used by
    :class:`~segyio.sparse.WindowCache` (``read(source, trace, start, stop)``)
    and records every physical read as a ``(source, trace_index, start, stop)``
    tuple. It knows nothing about manifests or logical coordinates, so call
    accounting proves which physical ranges actually touched a volume.
    """

    def __init__(self, store):
        self.store = dict(store)
        self.calls = []

    def read(self, source, trace_index, start, stop):
        call = (str(source), int(trace_index), int(start), int(stop))
        self.calls.append(call)
        data = self.store[(call[0], call[1])]
        # The double returns an independent array, like a real disk read.
        return np.array(data[call[2]:call[3]], dtype=np.float64, copy=True)

    def calls_for(self, source, trace_index):
        return [
            call for call in self.calls
            if call[0] == str(source) and call[1] == int(trace_index)
        ]

    @property
    def read_count(self):
        return len(self.calls)


def build_volumes():
    original = RevisionVolume(
        "orig",
        [
            PhysicalTrace("orig", 0, A_INLINE, A_CROSSLINE, 0, kind="original"),
            PhysicalTrace("orig", 1, A_INLINE, A_CROSSLINE, 10, kind="original"),
            PhysicalTrace("orig", 2, B_INLINE, B_CROSSLINE, 10, kind="original"),
        ],
        kind="original",
        sample_count=N,
    )
    supplement = RevisionVolume(
        "supp",
        [
            PhysicalTrace("supp", 0, B_INLINE, B_CROSSLINE, 10, kind="supplement"),
            PhysicalTrace("supp", 1, C_INLINE, C_CROSSLINE, 30, kind="supplement"),
        ],
        kind="supplement",
        sample_count=N,
    )
    return original, supplement


def build_manifests():
    """Three checklist versions of the revision list.

    v1 (old): only the original revision volume is on the checklist; B x 10
              resolves to the original physical trace.
    v2 (new): the supplement volume is listed and the B x 10 replacement is
              signed off in this manifest version.
    v3 (revoked): the supplement is withdrawn; default resolution sees the
              restored original trace again.
    """
    original, supplement = build_volumes()

    old = RevisionManifest(
        [original], name="revision-checklist-v1-old"
    )
    new = RevisionManifest(
        [original, supplement],
        replacements={B_COORD: "supp"},
        name="revision-checklist-v2-signed-replacement",
    )

    revoked_supplement = RevisionVolume(
        "supp",
        supplement.traces,
        kind="supplement",
        revoked=True,
        sample_count=N,
    )
    revoked = RevisionManifest(
        [original, revoked_supplement],
        name="revision-checklist-v3-supplement-revoked",
    )
    return old, new, revoked


def make_gather(manifest, reader=None, cache=None):
    if reader is None:
        reader = CountingSampleReader(STORE)
    return SparseGather(manifest, reader=reader, cache=cache), reader


# ---------------------------------------------------------------------------
# Core small-batch verification
# ---------------------------------------------------------------------------

def test_batch_preserves_order_and_distinguishes_missing_from_true_zero():
    _, new, _ = build_manifests()
    gather, reader = make_gather(new)

    requests = [
        SparseRequest(*A0_COORD, window=slice(0, N), tag="A0-measured-zero"),
        SparseRequest(*A10_COORD, window=slice(0, 4), tag="A10-head"),
        SparseRequest(*B_COORD, window=slice(0, 4), tag="B10-new-head"),
        SparseRequest(*B_COORD, window=slice(0, 4), tag="B10-new-duplicate"),
        SparseRequest(*A10_COORD, window=(2, 6), tag="A10-middle-overlap"),
        SparseRequest(*B_COORD, window=slice(4, 8), tag="B10-new-tail"),
        SparseRequest(*(B_INLINE, B_CROSSLINE, 0), window=slice(0, N),
                      tag="B0-never-measured"),
        SparseRequest(9999, 9999, 99, window=None, tag="unknown-coordinate"),
    ]

    results = gather.batch(requests)

    # Final result order is exactly the request order, indices and tags echo.
    assert len(results) == len(requests)
    assert [result.index for result in results] == list(range(len(requests)))
    assert [result.request.tag for result in results] == [
        "A0-measured-zero",
        "A10-head",
        "B10-new-head",
        "B10-new-duplicate",
        "A10-middle-overlap",
        "B10-new-tail",
        "B0-never-measured",
        "unknown-coordinate",
    ]

    a0, a10_head, b_head, b_dup, a10_mid, b_tail, b0_missing, unknown = results

    # A x offset 0 is a real selected trace whose samples are all exactly 0:
    # true-zero accounting must not collapse into a missing measurement.
    assert a0.missing is False
    assert a0.selected == (
        PhysicalTrace("orig", 0, A_INLINE, A_CROSSLINE, 0, kind="original"),
    )
    assert a0.reason == "manifest-latest"
    npt.assert_array_equal(a0.samples, A_ZERO)
    assert a0.zero_count == N
    assert a0.zero_mask is not None and a0.zero_mask.dtype == bool
    assert a0.zero_mask.tolist() == [True] * N
    assert a0.readings[0].zero_indices.tolist() == list(range(N))

    # A x offset 10 windows.
    assert a10_head.selected == (
        PhysicalTrace("orig", 1, A_INLINE, A_CROSSLINE, 10, kind="original"),
    )
    npt.assert_array_equal(a10_head.samples, A_OFFSET_10[0:4])
    assert a10_head.zero_count == 0
    npt.assert_array_equal(a10_mid.samples, A_OFFSET_10[2:6])
    assert (a10_mid.readings[0].start, a10_mid.readings[0].stop) == (2, 6)

    # B x 10 under the signed new checklist selects the supplement physical
    # trace (same header coordinate as the original, different bytes).
    for result in (b_head, b_dup):
        assert result.missing is False
        assert result.selected == (
            PhysicalTrace("supp", 0, B_INLINE, B_CROSSLINE, 10,
                          kind="supplement"),
        )
        assert result.reason == "endorsed-replacement"
        npt.assert_array_equal(result.samples, B_SUPPLEMENT[0:4])
        assert result.zero_count == 0
    npt.assert_array_equal(b_tail.samples, B_SUPPLEMENT[4:8])

    # B has no offset 0 at all, and an unknown coordinate is missing. These are
    # absent measurements: no reading, no samples, zero zero-count.
    assert b0_missing.missing is True
    assert b0_missing.readings == []
    assert b0_missing.samples is None
    assert b0_missing.zero_mask is None
    assert b0_missing.zero_count == 0
    assert b0_missing.reason == "coordinate-not-in-manifest"

    assert unknown.missing is True
    assert unknown.samples is None
    assert unknown.reason == "coordinate-not-in-manifest"

    # Physical read accounting: coalesced gap reads only, every exact range
    # unique, repeated identical window read once, decoy trace never pulled.
    expected_calls = [
        ("orig", 0, 0, 8),    # A x 0 full measured-zero trace
        ("orig", 1, 0, 4),    # A x 10 head
        ("supp", 0, 0, 4),    # B x 10 supplement head (first occurrence)
        ("orig", 1, 4, 6),    # A x 10 overlap only fetched the missing gap
        ("supp", 0, 4, 8),    # B x 10 supplement tail gap
    ]
    assert reader.calls == expected_calls
    assert len(set(reader.calls)) == len(reader.calls)
    assert reader.calls_for("supp", 0).count(("supp", 0, 0, 4)) == 1
    assert reader.calls_for("supp", 1) == []  # unrequested decoy volume trace
    assert reader.read_count == 5


def test_old_and_new_checklists_route_b10_to_different_physical_traces():
    old, new, _ = build_manifests()
    reader = CountingSampleReader(STORE)
    cache = WindowCache(reader)
    gather_old = SparseGather(old, cache=cache)
    gather_new = SparseGather(new, cache=cache)

    # Query the old and new checklist versions' B x 10 separately, sharing the
    # same physical read cache and counting double.
    old_result = gather_old.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0]
    new_result = gather_new.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0]

    assert old_result.selected == (
        PhysicalTrace("orig", 2, B_INLINE, B_CROSSLINE, 10, kind="original"),
    )
    assert old_result.reason == "manifest-latest"
    npt.assert_array_equal(old_result.samples, B_ORIGINAL)

    assert new_result.selected == (
        PhysicalTrace("supp", 0, B_INLINE, B_CROSSLINE, 10,
                      kind="supplement"),
    )
    assert new_result.reason == "endorsed-replacement"
    npt.assert_array_equal(new_result.samples, B_SUPPLEMENT)

    # Same header position, different physical traces -> each range read from
    # its own volume exactly once; the shared cache keys physically.
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]
    assert reader.calls_for("supp", 0) == [("supp", 0, 0, 8)]

    # Re-querying the old version (full window, open-ended) is served from the
    # shared cache and issues no new physical read.
    old_again = gather_old.batch([SparseRequest(B_INLINE, B_CROSSLINE, 10)])[0]
    npt.assert_array_equal(old_again.samples, B_ORIGINAL)
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]

    # B x 0 does not exist in either version: missing results must not trigger
    # any sample pull (no speculative/eager reads).
    reads_before = reader.read_count
    for gather in (gather_old, gather_new):
        result = gather.batch([(B_INLINE, B_CROSSLINE, 0)])[0]
        assert result.missing is True
        assert result.samples is None
    assert reader.read_count == reads_before


def test_reordered_cross_interval_calls_reuse_same_physical_trace():
    _, new, _ = build_manifests()
    gather, reader = make_gather(new)

    # First batch order: B head, A zero trace, B overlapping middle.
    first = gather.batch([
        (B_INLINE, B_CROSSLINE, 10, slice(0, 4)),
        SparseRequest(*A0_COORD, window=slice(0, N)),
        (B_INLINE, B_CROSSLINE, 10, (2, 6)),
    ])

    # Second batch uses a different order and crosses the same physical B
    # trace with further sample intervals, including the repeated head.
    second = gather.batch([
        (B_INLINE, B_CROSSLINE, 10, slice(4, 8)),
        (B_INLINE, B_CROSSLINE, 10, slice(0, 4)),
    ])

    npt.assert_array_equal(first[0].samples, B_SUPPLEMENT[0:4])
    npt.assert_array_equal(first[1].samples, A_ZERO)
    assert first[1].zero_count == N
    npt.assert_array_equal(first[2].samples, B_SUPPLEMENT[2:6])
    npt.assert_array_equal(second[0].samples, B_SUPPLEMENT[4:8])
    npt.assert_array_equal(second[1].samples, B_SUPPLEMENT[0:4])

    # Only the uncovered spans are ever read for the supplement physical
    # trace; the repeated [0, 4) window is served from cache.
    assert reader.calls_for("supp", 0) == [
        ("supp", 0, 0, 4),
        ("supp", 0, 4, 6),
        ("supp", 0, 6, 8),
    ]
    assert reader.calls_for("orig", 0) == [("orig", 0, 0, 8)]
    assert len(set(reader.calls)) == len(reader.calls)

    # The coalescing cache ends with one contiguous covered segment.
    supp_trace = PhysicalTrace("supp", 0, B_INLINE, B_CROSSLINE, 10)
    assert gather.cache.cached_spans(supp_trace) == ((0, N),)


def test_read_all_same_coordinate_supplements_and_pin_revision():
    _, new, _ = build_manifests()
    gather, reader = make_gather(new)

    # Explicitly ask for every physical trace at the B x 10 coordinate.
    all_result = gather.batch([
        SparseRequest(B_INLINE, B_CROSSLINE, 10,
                       window=slice(0, N), all_matches=True, tag="all-b10")
    ])[0]

    assert all_result.missing is False
    assert [trace.source for trace in all_result.selected] == ["orig", "supp"]
    assert [reading.reason for reading in all_result.readings] == [
        "all-coordinates", "all-coordinates"
    ]
    npt.assert_array_equal(all_result.readings[0].samples, B_ORIGINAL)
    npt.assert_array_equal(all_result.readings[1].samples, B_SUPPLEMENT)
    assert all_result.zero_count == 0
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]
    assert reader.calls_for("supp", 0) == [("supp", 0, 0, 8)]

    # A caller may pin the original revision even though the new checklist has
    # signed the supplement replacement.
    pinned = gather.batch([
        SparseRequest(B_INLINE, B_CROSSLINE, 10,
                       window=slice(0, N), revision="orig")
    ])[0]
    assert pinned.reason == "pinned-revision"
    assert pinned.selected == (
        PhysicalTrace("orig", 2, B_INLINE, B_CROSSLINE, 10, kind="original"),
    )
    npt.assert_array_equal(pinned.samples, B_ORIGINAL)
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]

    # Mapping specs accept string keys and raw TraceField word keys.
    mapped = gather.batch([
        {"inline": B_INLINE, "crossline": B_CROSSLINE, "offset": 10,
         "window": slice(0, 2)},
        {segyio.TraceField.INLINE_3D: B_INLINE,
         segyio.TraceField.CROSSLINE_3D: B_CROSSLINE,
         segyio.TraceField.offset: 10,
         "start": 6, "stop": 8},
    ])
    npt.assert_array_equal(mapped[0].samples, B_SUPPLEMENT[0:2])
    npt.assert_array_equal(mapped[1].samples, B_SUPPLEMENT[6:8])

    unknown_revision = gather.batch([
        SparseRequest(B_INLINE, B_CROSSLINE, 10, revision="ghost")
    ])[0]
    assert unknown_revision.missing is True
    assert unknown_revision.reason == "unknown-revision:'ghost'"


def test_revoked_supplement_restores_original_next_batch():
    old, new, revoked = build_manifests()
    reader = CountingSampleReader(STORE)
    cache = WindowCache(reader)
    gather_old = SparseGather(old, cache=cache)
    gather_new = SparseGather(new, cache=cache)
    gather_revoked = SparseGather(revoked, cache=cache)

    # An early call against the old checklist already claimed the original
    # B x 10 array; keep that array reference like a caller would.
    held_original = gather_old.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0].samples
    npt.assert_array_equal(held_original, B_ORIGINAL)

    # The signed new version serves the supplement.
    signed = gather_new.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0]
    assert signed.selected[0].source == "supp"
    npt.assert_array_equal(signed.samples, B_SUPPLEMENT)

    # The revocation checklist's next batch sees the restored original trace.
    restored = gather_revoked.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0]
    assert restored.missing is False
    assert restored.selected == (
        PhysicalTrace("orig", 2, B_INLINE, B_CROSSLINE, 10, kind="original"),
    )
    assert restored.reason == "manifest-latest"
    npt.assert_array_equal(restored.samples, B_ORIGINAL)

    # The array already handed to the old caller remains readable and intact;
    # mutating the caller's copy does not affect later results.
    held_original[0] = -12345.0
    assert held_original[0] == -12345.0
    npt.assert_array_equal(restored.samples, B_ORIGINAL)

    # Result arrays are independent copies: mutating one result cannot poison
    # the shared cache, so the following batch still reads intact data.
    restored.samples[0] = 777.0
    restored_again = gather_revoked.batch(
        [(B_INLINE, B_CROSSLINE, 10, slice(0, N))]
    )[0]
    npt.assert_array_equal(restored_again.samples, B_ORIGINAL)
    assert restored_again.samples[0] == B_ORIGINAL[0]

    # Across all three checklist versions each physical full range was read
    # from its own volume exactly once.
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]
    assert reader.calls_for("supp", 0) == [("supp", 0, 0, 8)]


def test_manifest_swap_takes_effect_on_next_batch_only():
    _, new, revoked = build_manifests()
    gather, reader = make_gather(new)

    first = gather.batch([
        (B_INLINE, B_CROSSLINE, 10, slice(0, N))
    ])[0]
    assert first.selected[0].source == "supp"
    assert first.samples[0] == B_SUPPLEMENT[0]

    # Swapping the checklist between batches changes only the next query.
    gather.manifest = revoked
    second = gather.batch([
        (B_INLINE, B_CROSSLINE, 10, slice(0, N))
    ])[0]
    assert second.selected == (
        PhysicalTrace("orig", 2, B_INLINE, B_CROSSLINE, 10, kind="original"),
    )
    assert second.samples[0] == B_ORIGINAL[0]

    # The previously returned array remains the supplement data it was handed.
    assert first.samples[0] == B_SUPPLEMENT[0]
    assert reader.calls_for("supp", 0) == [("supp", 0, 0, 8)]
    assert reader.calls_for("orig", 2) == [("orig", 2, 0, 8)]


def test_functional_entry_and_callable_alias_return_ordered_results():
    _, new, _ = build_manifests()
    reader = CountingSampleReader(STORE)

    results = sparse_gather(
        new,
        [
            {"inline": A_INLINE, "crossline": A_CROSSLINE, "offset": 0},
            (B_INLINE, B_CROSSLINE, 10, slice(0, 4)),
        ],
        reader=reader,
    )
    assert [result.index for result in results] == [0, 1]
    assert results[0].zero_count == N
    npt.assert_array_equal(results[0].samples, A_ZERO)
    npt.assert_array_equal(results[1].samples, B_SUPPLEMENT[0:4])

    gather = SparseGather(new, CountingSampleReader(STORE))
    via_call = gather([SparseRequest(*B_COORD, window=slice(0, 2))])
    assert len(via_call) == 1
    npt.assert_array_equal(via_call[0].samples, B_SUPPLEMENT[0:2])


# ---------------------------------------------------------------------------
# Exact integer offset matching and checklist-order "latest"
# ---------------------------------------------------------------------------

def test_exact_integer_offset_matching_including_negative_labels():
    reader = CountingSampleReader({
        ("v", 0): np.arange(4.0, 12.0),
        ("v", 1): np.arange(20.0, 28.0),
    })
    volume = RevisionVolume(
        "v",
        [
            PhysicalTrace("v", 0, 5, 6, -100, kind="original"),
            PhysicalTrace("v", 1, 5, 6, 100, kind="original"),
        ],
        sample_count=8,
    )
    gather = SparseGather(RevisionManifest([volume]), reader)

    matched = gather.batch([(5, 6, -100, slice(0, 8))])[0]
    assert matched.missing is False
    assert matched.selected[0].offset == -100
    assert matched.selected[0].index == 0
    npt.assert_array_equal(matched.samples, np.arange(4.0, 12.0))

    # The integer 10 is not the same label as -100 or 100: exact matching.
    wrong = gather.batch([(5, 6, 10)])[0]
    assert wrong.missing is True
    assert wrong.reason == "coordinate-not-in-manifest"
    assert reader.calls_for("v", 1) == []


def test_latest_selection_follows_manifest_checklist_order():
    # Names/order are arbitrary; the last checklist entry is authoritative
    # for "latest" (no mtime or version-string heuristics).
    first = RevisionVolume(
        "alpha", [PhysicalTrace("alpha", 0, 1, 1, 1, kind="original")]
    )
    second = RevisionVolume(
        "beta", [PhysicalTrace("beta", 0, 1, 1, 1, kind="supplement")]
    )
    manifest = RevisionManifest([first, second], name="checklist")
    assert manifest.latest.name == "beta"

    reader = CountingSampleReader({("beta", 0): np.array([7.0, 8.0])})
    gather = SparseGather(manifest, reader)

    pinned_latest = gather.batch([
        SparseRequest(1, 1, 1, window=slice(0, 2), revision="latest")
    ])[0]
    assert pinned_latest.selected == (
        PhysicalTrace("beta", 0, 1, 1, 1, kind="supplement"),
    )
    npt.assert_array_equal(pinned_latest.samples, [7.0, 8.0])

    # Default policy with no signed replacement also lands on checklist latest.
    default = gather.batch([(1, 1, 1, slice(0, 1))])[0]
    assert default.reason == "manifest-latest"
    assert default.selected[0].source == "beta"


# ---------------------------------------------------------------------------
# Real segyio integration on freshly created irregular revision files
# ---------------------------------------------------------------------------

REAL_N = 12


def _write_irregular_revision(path, traces):
    spec = segyio.spec()
    spec.format = 5  # IEEE float
    spec.samples = np.arange(REAL_N, dtype=np.float64)
    spec.tracecount = len(traces)

    with segyio.create(str(path), spec) as destination:
        for index, (inline, crossline, offset, data) in enumerate(traces):
            destination.header[index] = {
                segyio.TraceField.INLINE_3D: int(inline),
                segyio.TraceField.CROSSLINE_3D: int(crossline),
                segyio.TraceField.offset: int(offset),
            }
            destination.trace[index] = np.asarray(data, dtype=np.float32)


def test_real_segyio_revision_volumes_sparse_batch(tmp_path):
    original_path = tmp_path / "orig-revision.sgy"
    supplement_path = tmp_path / "supplement-revision.sgy"

    _write_irregular_revision(original_path, [
        (101, 201, 0, np.zeros(REAL_N, dtype=np.float32)),
        (101, 201, 10, np.arange(1, REAL_N + 1, dtype=np.float32)),
        (102, 202, 10, np.arange(100, 100 + REAL_N, dtype=np.float32)),
    ])
    _write_irregular_revision(supplement_path, [
        (102, 202, 10, np.arange(900, 900 + REAL_N, dtype=np.float32)),
    ])

    with SegySparseSource(
        [
            {"name": "orig", "path": original_path, "kind": "original"},
            {"name": "supp", "path": supplement_path, "kind": "supplement"},
        ],
        replacements={((102, 202, 10)): "supp"},
        name="real-revision-checklist",
    ) as source:
        batch = source.gather().batch([
            (101, 201, 0, slice(0, REAL_N)),
            (101, 201, 10, slice(2, 8)),
            (102, 202, 10, slice(0, 6)),
            (102, 202, 0),
        ])

        a_zero, a10_window, b10_supp, b0_missing = batch

        assert a_zero.missing is False
        assert a_zero.selected[0].cache_key == ("orig", 0)
        assert a_zero.samples.dtype == np.float32
        assert a_zero.zero_count == REAL_N
        npt.assert_array_equal(a_zero.samples, np.zeros(REAL_N, dtype=np.float32))

        assert a10_window.selected[0].cache_key == ("orig", 1)
        npt.assert_allclose(a10_window.samples, [3, 4, 5, 6, 7, 8], rtol=1e-6)

        assert b10_supp.selected[0].cache_key == ("supp", 0)
        assert b10_supp.reason == "endorsed-replacement"
        npt.assert_allclose(
            b10_supp.samples, np.arange(900, 906, dtype=np.float32), rtol=1e-6
        )

        assert b0_missing.missing is True
        assert b0_missing.samples is None

        # Explicit all-coordinate read across the real files returns both the
        # original and the supplement physical traces.
        all_b10 = source.gather().batch([
            SparseRequest(102, 202, 10,
                           window=slice(0, REAL_N), all_matches=True)
        ])[0]
        assert [trace.cache_key for trace in all_b10.selected] == [
            ("orig", 2), ("supp", 0),
        ]
        npt.assert_allclose(
            all_b10.readings[0].samples,
            np.arange(100, 100 + REAL_N, dtype=np.float32),
            rtol=1e-6,
        )
        npt.assert_allclose(
            all_b10.readings[1].samples,
            np.arange(900, 900 + REAL_N, dtype=np.float32),
            rtol=1e-6,
        )


# ---------------------------------------------------------------------------
# Legacy regular-cube Gather must keep working untouched
# ---------------------------------------------------------------------------

def test_legacy_regular_cube_gather_interface_still_works():
    from segyio.gather import Gather

    with segyio.open(testdata / "small-ps.sgy") as f:
        assert isinstance(f.gather, Gather)

        # Exact-label addressing on the complete regular cube is unchanged.
        assert np.array_equal(f.trace[10], f.gather[2, 3, 1])
        assert np.array_equal(f.trace[11], f.gather[2, 3, 2])

        traces = segyio.tools.collect(f.trace[10:12])
        assert np.array_equal(traces, f.gather[2, 3, :])
        assert np.array_equal(traces, f.gather[2, 3])

        # Unknown offset label still raises KeyError through the legacy path.
        with pytest.raises(KeyError):
            f.gather[2, 3, 3]
