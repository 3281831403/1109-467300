"""Tests for the slice writer in ``pyxdf.xdf_writer``.

The recordings are generated here so every byte, clock offset, and sample
number is known: a regularly sampled stream across one monotonic clock reset
and an irregular marker stream.  Slice tests then compare the reopened slice
with the reference samples *and* reference time stamps of the source.
"""

import struct

import numpy as np
import pytest

from pyxdf import load_xdf, save_xdf, slice_xdf, verify_slice
from pyxdf.xdf_writer import (
    SliceConflictError,
    SliceVerificationError,
    TimestampBudgetError,
    _chunk,
    _varlen,
)

BOUNDARY = bytes(
    [
        0x43, 0xA5, 0x46, 0xDC, 0xCB, 0xF5, 0x41, 0x0F,
        0xB3, 0x0E, 0xD5, 0x46, 0x73, 0x83, 0xCB, 0xE4,
    ]
)  # fmt: skip

SRATE = 100.0
TD = 1.0 / SRATE
RESET_INDEX = 500
RESET_JUMP = 20.0  # local clock jumps forward by this much at the reset
CLOCK_A = 0.1
CLOCK_B = -19.9  # offset after the reset, so corrected time stays continuous


def _header(name, type_, channels, srate, stream_id, channel_format="double64"):
    return {
        "info": {
            "name": [name],
            "type": [type_],
            "channel_count": [str(channels)],
            "nominal_srate": [str(srate)],
            "channel_format": [channel_format],
            "stream_id": stream_id,
        }
    }


def _samples_bytes(values, stamps, numeric, dtype=np.float64):
    parts = [_varlen(len(stamps))]
    for k, stamp in enumerate(stamps):
        parts.append(b"\x08" + struct.pack("<d", float(stamp)))
        if numeric:
            parts.append(
                np.asarray(values[k], dtype=dtype)
                .astype(np.dtype(dtype).newbyteorder("<"))
                .tobytes()
            )
        else:
            raw = str(values[k]).encode()
            parts.append(_varlen(len(raw)) + raw)
    return b"".join(parts)


def _write_recording(path, streams, clock_times, clock_values):
    """Write a full recording including [ClockOffset] chunks."""
    with open(path, "wb") as f:
        f.write(b"XDF:")
        f.write(
            _chunk(
                1,
                b"<?xml version='1.0'?><info><version>1.0</version></info>",
            )
        )
        for stream_id, (header, values, stamps) in sorted(streams.items()):
            numeric = header["info"]["channel_format"][0] != "string"
            f.write(_chunk(2, _stream_header_xml(header), stream_id))
            f.write(
                _chunk(
                    3,
                    _samples_bytes(values, stamps, numeric),
                    stream_id,
                )
            )
            for t, v in zip(clock_times, clock_values):
                f.write(_chunk(4, struct.pack("<dd", float(t), float(v)), stream_id))
            f.write(
                _chunk(
                    6,
                    f"<?xml version='1.0'?><info><sample_count>{len(stamps)}"
                    "</sample_count></info>".encode(),
                    stream_id,
                )
            )
        f.write(_varlen(len(BOUNDARY) + 2) + struct.pack("<H", 5) + BOUNDARY)


def _stream_header_xml(header):
    info = header["info"]
    body = "".join(f"<{k}>{v[0]}</{k}>" for k, v in info.items() if k != "stream_id")
    return f"<?xml version='1.0'?><info>{body}</info>".encode()


def _clock_series(n_offsets=10, span=4.99, start=0.0):
    return start + np.linspace(0, span, n_offsets)


def make_recording(path, n_markers=40):
    """Create the reference recording used by most tests.

    Stream 1: 1000 samples at 100 Hz across one clock reset at sample 500.
    Stream 2: irregular markers (nominal_srate 0) crossing the same reset.
    """
    rng = np.random.default_rng(7)
    # At the reset the stream's local clock restarts at 0 (as after a
    # recorder restart) while real time continues; the measured offset grows
    # by RESET_JUMP so corrected time stays continuous.  Both halves therefore
    # use local times 0..4.99, which the reader separates by the reset point.
    local = np.concatenate(
        [
            np.arange(RESET_INDEX) * TD,
            RESET_JUMP + np.arange(1000 - RESET_INDEX) * TD,
        ]
    )
    values = np.arange(local.size, dtype=np.float64).reshape(-1, 1)
    header = _header("EEG", "EEG", 1, SRATE, 1, channel_format="double64")

    # Measurement times are in the stream's local clock and restart with it;
    # the measured offset jumps up by RESET_JUMP.  The negative time step at
    # the reset makes the reader segment the clock exactly there.
    clock_times = np.concatenate(
        [
            np.linspace(0.0, RESET_INDEX * TD - TD, 10),
            np.linspace(
                RESET_JUMP,
                RESET_JUMP + (1000 - RESET_INDEX) * TD - TD,
                10,
            ),
        ]
    )
    clock_values = np.concatenate(
        [np.full(10, CLOCK_A), np.full(10, CLOCK_A + RESET_JUMP)]
    )

    before = np.cumsum(rng.uniform(0.02, 0.35, n_markers))
    before = before[before < RESET_INDEX * TD - 0.1]
    after = RESET_JUMP + np.cumsum(rng.uniform(0.02, 0.35, n_markers))
    after = after[after < RESET_JUMP + (1000 - RESET_INDEX) * TD - 0.1]
    markers = np.concatenate([before, after])
    marker_values = [f"m{i}" for i in range(markers.size)]
    marker_header = {
        "info": {
            "name": ["Markers"],
            "type": ["Markers"],
            "channel_count": ["1"],
            "nominal_srate": ["0"],
            "channel_format": ["string"],
            "stream_id": 2,
        }
    }

    _write_recording(
        path,
        {1: (header, values, local), 2: (marker_header, marker_values, markers)},
        clock_times,
        clock_values,
    )
    return path


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    path = tmp_path_factory.mktemp("xdf") / "recording.xdf"
    make_recording(path)
    return path


@pytest.fixture(scope="module")
def full(recording):
    streams, _ = load_xdf(recording)
    return {s["info"]["stream_id"]: s for s in streams}


def _reference(full_stream, parts):
    return np.concatenate(
        [full_stream["time_stamps"][start:stop] for start, stop in parts]
    )


def test_recording_has_clock_reset(full):
    """The generated recording really exercises clock-reset handling."""
    eeg = full[1]
    assert eeg["info"]["clock_segments"] == [(0, RESET_INDEX - 1), (RESET_INDEX, 999)]
    # The reset leaves one real gap at sample RESET_INDEX; every other step is
    # the nominal sampling interval on both sides of the reset.
    steps = np.diff(eeg["time_stamps"])
    np.testing.assert_allclose(np.delete(steps, RESET_INDEX - 1), TD, atol=1e-9)
    # The marker stream's clock resets too; its samples straddle the reset.
    assert len(full[2]["info"]["clock_segments"]) == 2
    assert full[2]["info"]["clock_segments"][0][0] == 0


def test_save_xdf_roundtrip_reopens_to_supplied_times(tmp_path):
    """save_xdf writes final time stamps that a default load returns unchanged."""
    stamps = 10.0 + np.arange(50) * TD
    stream = {
        "info": {
            "name": ["Saved"],
            "type": ["EEG"],
            "channel_count": ["2"],
            "nominal_srate": [str(SRATE)],
            "channel_format": ["float32"],
            "stream_id": 4,
        },
        "time_series": np.arange(100, dtype=np.float32).reshape(50, 2),
        "time_stamps": stamps,
        "clock_times": [1.0, 2.0],
        "clock_values": [0.5, 0.5],
    }
    path = tmp_path / "saved.xdf"
    report = save_xdf(path, [stream], stream_ids=[4])
    assert report[4]["samples"] == 50
    assert report[4]["explicit_timestamps"] == 2  # one regular segment

    streams, _ = load_xdf(path)
    got = streams[0]
    assert got["info"]["stream_id"] == 4
    np.testing.assert_array_equal(got["time_series"], stream["time_series"])
    np.testing.assert_allclose(got["time_stamps"], stamps, rtol=0, atol=1e-9)
    # No ClockOffsets are applied, but the measurements travel in the footer.
    assert len(got["clock_times"]) == 0
    assert got["footer"]["info"]["clock_offsets"][0]["offset"][0]["time"][0] == "1.0"


def test_save_xdf_refuses_times_that_would_be_refit(tmp_path):
    """Jittered final times cannot survive a deafault load and are refused."""
    rng = np.random.default_rng(2)
    stamps = np.arange(500) / 100 + rng.normal(0, 2e-3, 500)
    stream = {
        "info": {
            "name": ["Jittered"],
            "type": ["EEG"],
            "channel_count": ["1"],
            "nominal_srate": [str(SRATE)],
            "channel_format": ["double64"],
        },
        "time_series": np.arange(500, dtype=float).reshape(500, 1),
        "time_stamps": stamps,
    }
    with pytest.raises(SliceConflictError) as excinfo:
        save_xdf(tmp_path / "jitter.xdf", [stream])
    assert "not a straight line" in str(excinfo.value)


def test_save_xdf_irregular_stream_is_verbatim(tmp_path):
    """An irregular stream cannot rely on a fit and keeps its own times exactly."""
    stamps = np.array([1.0, 1.37, 1.9, 3.4, 4.1])
    stream = {
        "info": {
            "name": ["Markers"],
            "type": ["Markers"],
            "channel_count": ["1"],
            "nominal_srate": ["0"],
            "channel_format": ["string"],
        },
        "time_series": [["a"], ["b"], ["c"], ["d"], ["e"]],
        "time_stamps": stamps,
    }
    path = tmp_path / "markers.xdf"
    report = save_xdf(path, [stream])
    assert report[1]["explicit_timestamps"] == 5
    streams, _ = load_xdf(path)
    np.testing.assert_array_equal(streams[0]["time_stamps"], stamps)
    assert streams[0]["time_series"] == [["a"], ["b"], ["c"], ["d"], ["e"]]


def test_slice_regular_stream_middle_cut(recording, full, tmp_path):
    """Cutting a middle piece keeps both sides' original times and boundaries.

    The removed piece (samples 300..900 = about 6 s) is longer than the
    default break threshold, so the two sides are genuinely separate segments
    and both must retain the times they had in the full recording.
    """
    parts = [(0, 300), (900, 1000)]
    path = tmp_path / "slice.xdf"
    report = slice_xdf(recording, {1: parts}, path, explicit_timestamp_budget={1: 4})

    eeg = report[1]
    assert eeg["samples"] == 400
    assert eeg["explicit_timestamps"] == 4  # two per segment
    assert [seg["source_start"] for seg in eeg["segments"]] == [0, 900]
    assert [(s["slice_start"], s["slice_stop"]) for s in eeg["segments"]] == [
        (0, 299),
        (300, 399),
    ]

    streams, _ = load_xdf(path)
    eeg_out = streams[0]
    np.testing.assert_array_equal(
        eeg_out["time_series"][:300], full[1]["time_series"][:300]
    )
    np.testing.assert_array_equal(
        eeg_out["time_series"][300:], full[1]["time_series"][900:1000]
    )
    np.testing.assert_allclose(
        eeg_out["time_stamps"], _reference(full[1], parts), rtol=0, atol=1e-9
    )
    assert eeg_out["info"]["segments"] == [(0, 299), (300, 399)]


def test_slice_irregular_stream(recording, full, tmp_path):
    """An irregular marker stream is cut by sample number and stays exact."""
    parts = [(0, 10), (25, 40)]
    path = tmp_path / "markers.xdf"
    report = slice_xdf(recording, {2: parts}, path)
    assert report[2]["samples"] == 25
    assert report[2]["explicit_timestamps"] == 25

    streams, _ = load_xdf(path)
    marker = [s for s in streams if s["info"]["stream_id"] == 2][0]
    np.testing.assert_array_equal(marker["time_stamps"], _reference(full[2], parts))
    assert marker["time_series"] == (
        full[2]["time_series"][:10] + full[2]["time_series"][25:40]
    )


def test_slice_budget_conflict_reports_shortfall(recording, tmp_path):
    """A too-small explicit budget reports the exact minimum relaxation."""
    with pytest.raises(TimestampBudgetError) as excinfo:
        slice_xdf(
            recording,
            {2: (0, 10)},
            tmp_path / "budget.xdf",
            explicit_timestamp_budget={2: 3},
        )
    error = excinfo.value
    assert error.stream_id == 2
    assert error.budget == 3
    assert error.required == 10
    assert error.shortfall == 7


def test_slice_regular_budget_conflict(recording, tmp_path):
    """Regular streams need two markers per segment, not one per sample."""
    with pytest.raises(TimestampBudgetError) as excinfo:
        slice_xdf(
            recording,
            {1: [(0, 300), (900, 1000)]},
            tmp_path / "regular.xdf",
            explicit_timestamp_budget={1: 3},
        )
    assert excinfo.value.required == 4
    assert excinfo.value.shortfall == 1


def test_slice_conflict_when_cut_is_shorter_than_break_threshold(recording, tmp_path):
    """A short removed piece cannot keep both sides' values under one fit.

    Removing 40 samples (0.4 s) in the middle of one segment leaves a join
    gap far below the default 5 s break threshold: the reader would refit the
    joined data as one line.
    """
    with pytest.raises(SliceConflictError) as excinfo:
        slice_xdf(recording, {1: [(0, 100), (140, 500)]}, tmp_path / "short.xdf")
    error = excinfo.value
    assert error.gap < error.threshold
    assert error.threshold == 5.0
    assert "jitter_break_threshold_seconds" in error.reason


def test_slice_conflict_is_resolved_by_lower_threshold(recording, full, tmp_path):
    """Lowering the break threshold makes the short cut satisfiable."""
    parts = [(0, 100), (140, 500)]
    path = tmp_path / "short_ok.xdf"
    report = slice_xdf(
        recording,
        {1: parts},
        path,
        jitter_break_threshold_seconds=0.2,
        jitter_break_threshold_samples=0,
    )
    assert report[1]["explicit_timestamps"] == 4
    streams, _ = load_xdf(
        path,
        jitter_break_threshold_seconds=0.2,
        jitter_break_threshold_samples=0,
    )
    np.testing.assert_allclose(
        streams[0]["time_stamps"], _reference(full[1], parts), rtol=0, atol=1e-9
    )
    assert streams[0]["info"]["segments"] == [(0, 99), (100, 459)]


def test_slice_without_dejitter_is_explicit_and_exact(recording, full, tmp_path):
    """Without jitter removal there is no fit; anchors keep every value.

    With no fit to rely on, only samples whose value breaks the delta rule
    need a marker.  On a regular stream that is one per segment boundary;
    the reopened values must still match the reference exactly.
    """
    parts = [(100, 400)]
    path = tmp_path / "raw.xdf"
    report = slice_xdf(recording, {1: parts}, path, dejitter_timestamps=False)
    assert 0 < report[1]["explicit_timestamps"] <= report[1]["samples"]
    streams, _ = load_xdf(path, dejitter_timestamps=False)
    np.testing.assert_allclose(
        streams[0]["time_stamps"], full[1]["time_stamps"][100:400], rtol=0, atol=1e-9
    )
    np.testing.assert_array_equal(
        streams[0]["time_series"], full[1]["time_series"][100:400]
    )


def test_verify_slice_detects_tampering(recording, tmp_path, monkeypatch):
    """verify_slice compares values, times, and segment boundaries."""
    parts = {1: [(0, 300), (900, 1000)]}
    path = tmp_path / "detect.xdf"
    report = slice_xdf(recording, parts, path, verify=False)
    results = verify_slice(recording, path, report={1: report[1]}, strict=False)
    assert results[1]["times_ok"]
    assert results[1]["segments_ok"]

    # Rewriting the same sample range with shifted times must be detected.
    reference = load_xdf(recording)[0][0]
    shifted = dict(reference)
    shifted["time_stamps"] = reference["time_stamps"].copy() + 1.0
    bad = tmp_path / "bad.xdf"
    save_xdf(bad, [shifted], stream_ids=[1])
    with pytest.raises(SliceVerificationError):
        verify_slice(recording, bad, parts={1: [(0, 1000)]})
