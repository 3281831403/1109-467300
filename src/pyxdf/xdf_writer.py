"""Write XDF files and cut self-contained slices out of existing recordings.

A plain byte copy of an XDF fragment is not a valid slice
-----------------------------------------------------------
:func:`pyxdf.load_xdf` does not return the bytes stored in the file.  It

1. delta-decodes every sample whose time-stamp flag is clear, starting from
   ``last_timestamp = 0`` at the beginning of a stream,
2. maps the stream clock onto the recording clock with affine fits derived
   from the ``[ClockOffset]`` chunks, and
3. replaces the time stamps of every regularly sampled segment with the least
   squares line fitted over that segment (jitter removal).

A fragment cut out of the middle of a recording loses the samples before its
start, so step 1 restarts at zero and shifts the beginning.  If the fragment
keeps the original ``[ClockOffset]`` chunks, step 2 applies the full recording's
correction a second time; if it stores the final time stamps of every sample,
step 3 re-fits them, and storing them also spends one explicit marker per
sample.  This module writes a file that is a fixed point of steps 1-3 under the
same options.

How the slice is encoded
------------------------
``slice_xdf`` loads the source once with the requested clock options.  For each
stream it keeps the requested original sample ranges and uses the loaded time
stamps as the *reference* (already synchronized and dejittered on the full
recording).  The written file

* contains no ``[ClockOffset]`` chunks, so downstream synchronization is the
  identity (the original clock measurements are carried as footer metadata,
  where the reader never applies them),
* carries an explicit time stamp on the first sample of every segment, so delta
  decoding never restarts from an implicit zero,
* for a regularly sampled segment stores a handful of explicit *anchor*
  samples.  Their values are computed so that the loader's least squares fit
  over the reconstructed stamps has exactly the reference segment's moments;
  the fit therefore reproduces every reference time stamp in that segment while
  inner samples stay delta-encoded.  Two anchors per segment usually suffice;
  more are used only where the reference changes slope faster than the nominal
  interval (for example a stream that was not dejittered upstream), and the
  reported ``required`` is the exact minimum for the supplied times,
* for an irregularly sampled stream (``nominal_srate == 0``), a stream that
  opted out of jitter removal (``can_drop_samples``) or slicing with
  ``dejitter_timestamps=False``, there is no downstream fit to lean on, so the
  file stores a marker only where the delta rule cannot reproduce the value.
  Such streams normally need one marker per emitted sample; that count is the
  reported ``required``.

Constraints that cannot be satisfied are reported, never hidden
---------------------------------------------------------------
``explicit_timestamp_budget`` caps the explicit markers per stream.
:class:`TimestampBudgetError` reports the exact shortfall.  A removed middle
piece shorter than the downstream break threshold makes the reader fit the two
sides as one segment, which no marker budget can undo while keeping both
sides' original values; :class:`SliceConflictError` says so and names the gap.
:func:`verify_slice` reopens the result and checks every time stamp and
segment boundary.

Public entry points: :func:`save_xdf`, :func:`slice_xdf`, :func:`verify_slice`.
"""

from __future__ import annotations

import struct
from xml.sax.saxutils import escape

import numpy as np

__all__ = [
    "SliceConflictError",
    "SliceVerificationError",
    "TimestampBudgetError",
    "save_xdf",
    "slice_xdf",
    "verify_slice",
]

XDF_MAGIC = b"XDF:"
BOUNDARY_MAGIC = bytes(
    [
        0x43, 0xA5, 0x46, 0xDC, 0xCB, 0xF5, 0x41, 0x0F,
        0xB3, 0x0E, 0xD5, 0x46, 0x73, 0x83, 0xCB, 0xE4,
    ]
)  # fmt: skip

# chunk tags as read by this package (StreamFooter=6, Boundary=5)
TAG_FILE_HEADER = 1
TAG_STREAM_HEADER = 2
TAG_SAMPLES = 3
TAG_BOUNDARY = 5
TAG_STREAM_FOOTER = 6  # clock offsets are written only as footer metadata

_FORMAT_DTYPES = {
    "double64": np.float64,
    "float32": np.float32,
    "int32": np.int32,
    "int16": np.int16,
    "int8": np.int8,
    "int64": np.int64,
}

_LOADER_KEYS = {"stream_id", "effective_srate", "segments", "clock_segments"}


class TimestampBudgetError(ValueError):
    """A stream needs more explicit time stamps than its budget allows.

    Attributes:
        stream_id : the affected stream.
        required : the minimum number of explicit markers that reproduces the
          reference timing under the same loader options.
        budget : the configured allowance.
        shortfall : ``required - budget``, the minimum budget increase.
        segments : per-segment marker counts that add up to ``required``.
    """

    def __init__(self, stream_id, required, budget, segments=None):
        self.stream_id = stream_id
        self.required = int(required)
        self.budget = int(budget)
        self.shortfall = max(0, self.required - self.budget)
        self.segments = segments or []
        super().__init__(
            f"Stream {stream_id}: {self.required} explicit time stamps are required "
            f"to reproduce the reference timing, but the budget allows {self.budget}; "
            f"relax the budget by at least {self.shortfall}."
        )


class SliceConflictError(ValueError):
    """The constraints conflict structurally; no marker budget can resolve it.

    Attributes:
        stream_id : the affected stream.
        segment : where the conflict occurs (``None`` for a whole stream).
        gap : the join gap in seconds when the conflict is a too-small cut.
        threshold : the downstream break threshold in seconds.
        reason : a human readable explanation.
    """

    def __init__(self, stream_id, reason, segment=None, gap=None, threshold=None):
        self.stream_id = stream_id
        self.segment = segment
        self.gap = gap
        self.threshold = threshold
        self.reason = reason
        super().__init__(f"Stream {stream_id}: {reason}")


class SliceVerificationError(AssertionError):
    """The written slice does not reopen to the reference time stamps/segments."""

    def __init__(self, stream_id, details):
        self.stream_id = stream_id
        self.details = details
        super().__init__(f"Stream {stream_id}: slice verification failed: {details}")


def _varlen(value):
    """Encode a non-negative integer as an XDF variable-length integer."""
    if value < 0:
        raise ValueError("variable-length integers cannot be negative")
    if value < 256:
        return b"\x01" + struct.pack("<B", value)
    if value < 2**32:
        return b"\x04" + struct.pack("<I", value)
    return b"\x08" + struct.pack("<Q", value)


def _chunk(tag, content, stream_id=None):
    body = struct.pack("<H", tag)
    if stream_id is not None:
        body += struct.pack("<I", stream_id)
    body += content
    return _varlen(len(body)) + body


def _file_header_xml():
    return b"<?xml version='1.0'?><info><version>1.0</version></info>"


def _write_boundary(f):
    payload = struct.pack("<H", TAG_BOUNDARY) + BOUNDARY_MAGIC
    f.write(_varlen(len(payload)) + payload)


def _xml_dict_to_string(tree):
    """Serialize the ``_xml2dict`` layout back to XML text, including ``desc``."""
    out = []
    for tag, entries in tree.items():
        if not isinstance(entries, list):
            entries = [entries]
        for entry in entries:
            if entry is None:
                out.append(f"<{tag}/>")
            elif isinstance(entry, dict):
                out.append(f"<{tag}>")
                out.append(_xml_dict_to_string(entry))
                out.append(f"</{tag}>")
            else:
                out.append(f"<{tag}>{escape(str(entry))}</{tag}>")
    return "".join(out)


def _header_xml(stream):
    tree = {
        key: value for key, value in stream["info"].items() if key not in _LOADER_KEYS
    }
    return f"<?xml version='1.0'?><info>{_xml_dict_to_string(tree)}</info>".encode()


def _footer_xml(stamps, clock_times, clock_values, explicit_count):
    first = float(stamps[0]) if len(stamps) else 0.0
    last = float(stamps[-1]) if len(stamps) else 0.0
    offsets = ""
    if len(clock_times):
        entries = "".join(
            f"<offset><time>{float(t)!r}</time><value>{float(v)!r}</value></offset>"
            for t, v in zip(clock_times, clock_values)
        )
        offsets = f"<clock_offsets>{entries}</clock_offsets>"
    text = (
        "<?xml version='1.0'?><info>"
        f"<first_timestamp>{first!r}</first_timestamp>"
        f"<last_timestamp>{last!r}</last_timestamp>"
        f"<sample_count>{len(stamps)}</sample_count>"
        f"{offsets}"
        f"<explicit_timestamps>{explicit_count}</explicit_timestamps>"
        "</info>"
    )
    return text.encode()


def _break_positions(times, srate, threshold_seconds, threshold_samples):
    """Break flags using the same rule as ``pyxdf.pyxdf._detect_breaks``."""
    times = np.asarray(times, dtype=np.float64)
    if len(times) < 2:
        return np.zeros(max(0, len(times) - 1), dtype=bool)
    tdiff = 1.0 / srate if srate > 0 else 0.0
    limit = max(threshold_seconds, threshold_samples * tdiff)
    return np.abs(np.diff(times)) > limit


def _segment_ranges(times, srate, threshold_seconds, threshold_samples):
    """Inclusive ``(start, stop)`` ranges exactly as pyxdf segments ``times``."""
    times = np.asarray(times)
    if len(times) == 0:
        return []
    breaks = _break_positions(times, srate, threshold_seconds, threshold_samples)
    starts = np.hstack(([0], np.where(breaks)[0] + 1))
    stops = np.hstack((np.where(breaks)[0], [len(times) - 1]))
    return [(int(a), int(b)) for a, b in zip(starts, stops)]


def _moments(y):
    """The two sums that determine pyxdf's linear jitter fit."""
    y = np.asarray(y, dtype=np.float64)
    idx = np.arange(len(y)) - (len(y) - 1) / 2
    return float(y.sum()), float(np.dot(idx, y))


def _reconstruct(values, positions, n, tdiff):
    """Time stamps the reader reconstructs from explicit anchors and deltas."""
    out = np.empty(n, dtype=np.float64)
    bounds = np.append(positions, n)
    for j, pos in enumerate(positions):
        stop = bounds[j + 1]
        out[pos:stop] = values[j] + tdiff * np.arange(stop - pos)
    return out


def _anchor_design(positions, n, tdiff):
    """Moments of the reconstruction as a linear function of anchor values."""
    m = len(positions)
    bounds = np.append(positions, n)
    idx = np.arange(n) - (n - 1) / 2
    counts = np.empty(m)
    idx_sums = np.empty(m)
    const0 = 0.0
    const1 = 0.0
    for j, pos in enumerate(positions):
        stop = bounds[j + 1]
        r = np.arange(stop - pos)
        counts[j] = stop - pos
        idx_sums[j] = idx[pos:stop].sum()
        const0 += tdiff * r.sum()
        const1 += tdiff * float(np.dot(idx[pos:stop], r))
    return np.vstack([counts, idx_sums]), np.array([const0, const1])


def _encode_segment(target, tdiff, max_step):
    """Encode a segment that the downstream fit must reproduce.

    Returns ``(positions, values, local)`` or ``None`` when the target is not
    a straight line (the fit could not return it) or when no layout keeps every
    reconstructed step in ``(0, max_step]``.
    """
    target = np.asarray(target, dtype=np.float64)
    n = len(target)
    if n == 0:
        return np.zeros(0, dtype=int), np.zeros(0), np.zeros(0)
    if n == 1:
        return np.array([0]), target.copy(), target.copy()

    wanted = np.array(_moments(target))
    scale = max(1.0, float(np.max(np.abs(wanted))))

    def attempt(m):
        positions = np.unique(np.linspace(0, n - 1, m, dtype=int))
        if len(positions) != m:
            return None
        A, const = _anchor_design(positions, n, tdiff)
        values, *_ = np.linalg.lstsq(A, wanted - const, rcond=None)
        if not np.all(np.isfinite(values)):
            return None
        if (
            np.max(np.abs(A @ values + const - wanted))
            > 128 * np.finfo(float).eps * scale
        ):
            return None
        local = _reconstruct(values, positions, n, tdiff)
        steps = np.diff(local)
        if np.any(steps <= 0) or np.any(steps > max_step):
            return None
        # The reconstruction is only a valid fixed point if it already
        # equals the target: a fit line through the moments is not enough.
        if np.max(np.abs(local - target)) > 1e-12 * max(
            1.0, float(np.max(np.abs(target)))
        ):
            return None
        return positions, values, local

    for m in range(2, n + 1):
        result = attempt(m)
        if result is not None:
            return result
    # The downstream fit would return a line through the moments, which is not
    # ``target``: this segment cannot be reproduced, no matter how many
    # explicit markers are written.  Mark one anchor per sample so the caller
    # reports the conflict rather than a shifted file.
    return None


def _delta_layout(target, tdiff):
    """Explicit markers needed where a delta rule cannot reproduce the value."""
    target = np.asarray(target, dtype=np.float64)
    n = len(target)
    positions = [0] if n else []
    for k in range(1, n):
        if target[k] != target[k - 1] + tdiff:
            positions.append(k)
    return np.array(sorted(set(positions)), dtype=int)


def _can_drop_samples(stream):
    info = stream.get("info", {})
    desc = info.get("desc")
    if not isinstance(desc, list) or not desc or not isinstance(desc[0], dict):
        return False
    sync = desc[0].get("synchronization")
    if not isinstance(sync, list) or not sync or not isinstance(sync[0], dict):
        return False
    can_drop = sync[0].get("can_drop_samples")
    if not isinstance(can_drop, list) or not can_drop:
        return False
    return str(can_drop[0]).lower() == "true"


def _nominal_srate(info):
    """Nominal sampling rate; accepts omitted or empty values as irregular."""
    value = info.get("nominal_srate")
    if not value or value[0] is None:
        return 0.0
    try:
        return float(value[0])
    except (TypeError, ValueError):
        return 0.0


def _format_stream(stream, stream_id):
    info = stream["info"]
    fmt = info["channel_format"][0]
    nchns = int(info["channel_count"][0])
    srate = _nominal_srate(info)
    times = np.asarray(stream["time_stamps"], dtype=np.float64)
    values = stream["time_series"]
    if fmt == "string":
        dtype = None
        if isinstance(values, list):
            strings = [[str(v) for v in sample] for sample in values]
        else:
            arr = np.asarray(values)
            if arr.ndim == 1:
                arr = arr.reshape(-1, 1)
            strings = [[str(v) for v in sample] for sample in arr]
        if len(strings) != len(times):
            raise ValueError(
                f"Stream {stream_id}: {len(strings)} samples but {len(times)} stamps"
            )
    else:
        dtype = np.dtype(_FORMAT_DTYPES[fmt])
        values = np.asarray(values, dtype=dtype)
        if values.shape != (len(times), nchns):
            raise ValueError(
                f"Stream {stream_id}: time_series shape {values.shape} does not match "
                f"{len(times)} samples with {nchns} channels"
            )
        strings = None
    if len(times) and not np.all(np.isfinite(times)):
        raise ValueError(f"Stream {stream_id}: time stamps must be finite")
    if len(times) > 1 and np.any(np.diff(times) < 0):
        raise ValueError(
            f"Stream {stream_id}: reference time stamps must be non-decreasing"
        )
    return {
        "fmt": fmt,
        "nchns": nchns,
        "srate": srate,
        "times": times,
        "values": values,
        "dtype": dtype,
        "strings": strings,
    }


def _plan_stream(
    times,
    srate,
    can_drop,
    dejitter,
    threshold_seconds,
    threshold_samples,
    boundaries=(),
):
    """Plan explicit markers and segments for one stream."""
    times = np.asarray(times, dtype=np.float64)
    n = len(times)
    if n == 0:
        return {
            "local_times": times.copy(),
            "explicit": np.zeros(0, dtype=bool),
            "segments": [],
            "required": 0,
            "per_segment": [],
            "fit": False,
        }

    tdiff = 1.0 / srate if srate > 0 else 0.0
    max_step = (
        max(threshold_seconds, threshold_samples * tdiff) if srate > 0 else np.inf
    )
    fit = bool(dejitter and srate > 0 and not can_drop)

    segments = _segment_ranges(times, srate, threshold_seconds, threshold_samples)
    if boundaries:
        split = []
        for start, stop in segments:
            cuts = sorted(int(c) for c in boundaries if start < int(c) <= stop)
            previous = start
            for cut in cuts:
                split.append((previous, cut - 1))
                previous = cut
            split.append((previous, stop))
        segments = [seg for seg in split if seg[1] >= seg[0]]

    if not fit:
        # pyxdf reports a single segment for irregular streams, for streams that
        # skip jitter removal, and for ``can_drop_samples`` streams: none of them
        # run the break detection that would split the data.
        positions = _delta_layout(times, tdiff)
        explicit = np.zeros(n, dtype=bool)
        explicit[positions] = True
        return {
            "local_times": times.copy(),
            "explicit": explicit,
            "segments": [(0, n - 1)],
            "required": int(explicit.sum()),
            "per_segment": [
                {
                    "start": 0,
                    "stop": n - 1,
                    "explicit": int(explicit.sum()),
                }
            ],
            "fit": False,
            "not_line": [],
        }

    local = np.empty(n, dtype=np.float64)
    explicit = np.zeros(n, dtype=bool)
    per_segment = []
    not_line = []
    for start, stop in segments:
        encoded = _encode_segment(times[start : stop + 1], tdiff, max_step)
        if encoded is None:
            # The downstream fit cannot reproduce this segment even with a marker
            # per sample; the caller has to resolve the conflict.  The layout
            # below is only a placeholder for reporting; ``required`` is not
            # meaningful for such a stream.
            not_line.append((start, stop))
            encoded = (
                np.arange(stop - start + 1),
                times[start : stop + 1].copy(),
                times[start : stop + 1].copy(),
            )
        positions, values, segment_local = encoded
        local[start : stop + 1] = segment_local
        explicit[start + positions] = True
        per_segment.append(
            {"start": start, "stop": stop, "explicit": int(len(positions))}
        )

    return {
        "local_times": local,
        "explicit": explicit,
        "segments": segments,
        "required": int(explicit.sum()),
        "per_segment": per_segment,
        "fit": True,
        "not_line": not_line,
    }


def _write_file(filename, streams, stream_ids, plans, chunk_samples):
    if str(filename).endswith(".xdfz"):
        import gzip

        handle = gzip.open(filename, "wb")
    else:
        handle = open(filename, "wb")
    with handle as f:
        f.write(XDF_MAGIC)
        f.write(_chunk(TAG_FILE_HEADER, _file_header_xml()))
        for stream_id, stream, plan in zip(stream_ids, streams, plans):
            info = _format_stream(stream, stream_id)
            n = len(info["times"])
            local = np.asarray(plan["local_times"], dtype=np.float64)
            explicit = np.asarray(plan["explicit"], dtype=bool)
            if len(local) != n or len(explicit) != n:
                raise ValueError(f"Stream {stream_id}: plan does not cover all samples")

            f.write(_chunk(TAG_STREAM_HEADER, _header_xml(stream), stream_id))
            for start in range(0, n, chunk_samples):
                stop = min(start + chunk_samples, n)
                parts = [_varlen(stop - start)]
                for k in range(start, stop):
                    parts.append(
                        b"\x08" + struct.pack("<d", float(local[k]))
                        if explicit[k]
                        else b"\x00"
                    )
                    if info["fmt"] == "string":
                        for value in info["strings"][k]:
                            raw = value.encode()
                            parts.append(_varlen(len(raw)) + raw)
                    else:
                        payload = np.asarray(
                            info["values"][k], dtype=info["dtype"]
                        ).astype(info["dtype"].newbyteorder("<"))
                        parts.append(payload.tobytes())
                f.write(_chunk(TAG_SAMPLES, b"".join(parts), stream_id))

            clock_times = stream.get("clock_times") or []
            clock_values = stream.get("clock_values") or []
            f.write(
                _chunk(
                    TAG_STREAM_FOOTER,
                    _footer_xml(
                        info["times"], clock_times, clock_values, int(explicit.sum())
                    ),
                    stream_id,
                )
            )
        _write_boundary(f)


def _budget_for(explicit_timestamp_budget, stream_id):
    if explicit_timestamp_budget is None:
        return None
    if isinstance(explicit_timestamp_budget, dict):
        return explicit_timestamp_budget.get(stream_id)
    return explicit_timestamp_budget


def _check_budget(stream_id, plan, budget):
    if budget is not None and plan["required"] > budget:
        raise TimestampBudgetError(
            stream_id, plan["required"], budget, plan.get("per_segment")
        )


def _check_reproducible(stream_id, plan, detail=""):
    """Raise if the downstream fit cannot return the supplied values verbatim.

    For a regularly sampled stream read with jitter removal, the values the
    reader returns are the fitted line, not the stored stamps.  The supplied
    values are therefore only a valid promise when every segment already is
    that line.  Otherwise no marker budget helps: writing every sample
    explicitly would still be refitted.  (Only the header can say that the
    stream must not be dejittered, via ``can_drop_samples``.)
    """
    if plan.get("fit") and plan.get("not_line"):
        segments = plan["not_line"]
        first = segments[0]
        raise SliceConflictError(
            stream_id,
            "the supplied time stamps are not a straight line within segment "
            f"({first[0]}, {first[1]}); the downstream jitter fit would return a "
            "different line no matter how many explicit time stamps are written. "
            "Load the source with dejitter_timestamps=False and slice with the same "
            "option, or pass times that are already dejittered."
            + (f" {detail}" if detail else ""),
            segment={"slice_start": first[0], "slice_stop": first[1]},
        )


def save_xdf(
    filename,
    streams,
    *,
    chunk_samples=64,
    stream_ids=None,
    explicit_timestamp_budget=None,
    dejitter_timestamps=True,
    jitter_break_threshold_seconds=1,
    jitter_break_threshold_samples=500,
):
    """Write streams as an XDF file that reopens to the supplied time stamps.

    The supplied ``time_stamps`` are treated as final: already synchronized and
    dejittered.  No ``[ClockOffset]`` chunks are written, so a later load with
    the default time options returns these values instead of applying a second
    correction.

    Args:
        filename : output path (``.xdf``, or ``.xdfz`` for gzip).
        streams : list of dicts in the :func:`pyxdf.load_xdf` layout.
        chunk_samples : maximum samples per ``[Samples]`` chunk.
        stream_ids : 1-based IDs to write; defaults to ``1..len(streams)``.
        explicit_timestamp_budget : int or ``{stream_id: int}``; see
          :class:`TimestampBudgetError`.
        dejitter_timestamps : option the downstream reader will use.  Without
          jitter removal there is no fit to rely on, so values must be stored
          literally where they differ from the delta rule.
        jitter_break_threshold_seconds, jitter_break_threshold_samples : break
          thresholds of the downstream reader.

    Returns:
        ``{stream_id: {'samples', 'explicit_timestamps', 'required',
        'segments', 'per_segment'}}``.
    """
    if stream_ids is None:
        stream_ids = list(range(1, len(streams) + 1))
    if len(stream_ids) != len(streams):
        raise ValueError("stream_ids must have one entry per stream")
    if len(set(stream_ids)) != len(stream_ids) or any(
        not isinstance(sid, int) or isinstance(sid, bool) or sid <= 0
        for sid in stream_ids
    ):
        raise ValueError("stream_ids must be unique positive integers")

    plans = []
    report = {}
    for stream_id, stream in zip(stream_ids, streams):
        info = _format_stream(stream, stream_id)
        plan = _plan_stream(
            info["times"],
            info["srate"],
            _can_drop_samples(stream),
            dejitter_timestamps,
            jitter_break_threshold_seconds,
            jitter_break_threshold_samples,
        )
        _check_reproducible(stream_id, plan)
        _check_budget(
            stream_id, plan, _budget_for(explicit_timestamp_budget, stream_id)
        )
        plans.append(plan)
        report[stream_id] = {
            "samples": int(len(info["times"])),
            "explicit_timestamps": int(plan["explicit"].sum()),
            "required": int(plan["required"]),
            "segments": plan["segments"],
            "per_segment": plan["per_segment"],
        }

    _write_file(filename, streams, stream_ids, plans, chunk_samples)
    return report


def _normalize_parts(value, stream_id, n):
    """Normalize a per-stream range specification to ordered disjoint parts."""
    if isinstance(value, tuple) and len(value) == 2:
        parts = [value]
    elif isinstance(value, list) and all(
        isinstance(v, tuple) and len(v) == 2 for v in value
    ):
        parts = value
    else:
        raise TypeError(
            f"Stream {stream_id}: ranges must be (start, stop) or a list of such tuples"
        )
    normalized = []
    for start, stop in parts:
        if not isinstance(start, int) or not isinstance(stop, int):
            raise TypeError(f"Stream {stream_id}: sample indices must be integers")
        if not (0 <= start <= stop <= n):
            raise IndexError(
                f"Stream {stream_id}: range ({start}, {stop}) is outside [0, {n}]"
            )
        if stop > start:
            normalized.append((start, stop))
    if any(a[1] > b[0] for a, b in zip(normalized, normalized[1:])):
        raise ValueError(f"Stream {stream_id}: ranges must be ordered and disjoint")
    merged = []
    for start, stop in normalized:
        if merged and merged[-1][1] == start:
            merged[-1] = (merged[-1][0], stop)
        else:
            merged.append((start, stop))
    return merged


def _ranges_for(ranges, stream_id, n):
    if isinstance(ranges, dict):
        if stream_id not in ranges:
            return [(0, n)] if n else []
        return _normalize_parts(ranges[stream_id], stream_id, n)
    return _normalize_parts(ranges, stream_id, n)


def _concat_parts(array, parts):
    if not parts:
        return array[:0]
    return np.concatenate([array[start:stop] for start, stop in parts])


def _load(
    source,
    select_streams,
    synchronize_clocks,
    dejitter,
    load_kwargs,
    **extra,
):
    from .pyxdf import load_xdf

    kwargs = dict(load_kwargs or {})
    for key in ("select_streams", "synchronize_clocks", "dejitter_timestamps"):
        kwargs.pop(key, None)
    kwargs.update(extra)
    return load_xdf(
        source,
        select_streams=select_streams,
        synchronize_clocks=synchronize_clocks,
        dejitter_timestamps=dejitter,
        **kwargs,
    )


def _slice_stream_record(stream, parts):
    """Keep the requested parts and describe them in both index spaces."""
    times = np.asarray(stream["time_stamps"], dtype=np.float64)
    series = stream["time_series"]
    kept_times = _concat_parts(times, parts)
    kept_series = _concat_parts(series, parts)
    if isinstance(series, list):
        kept_series = list(kept_series)

    offsets = np.cumsum([0] + [stop - start for start, stop in parts])
    part_info = []
    for (start, stop), offset in zip(parts, offsets):
        if stop <= start:
            continue
        part_info.append(
            {
                "source_start": int(start),
                "source_stop": int(stop),
                "slice_start": int(offset),
                "slice_stop": int(offset + stop - start),
                "samples": int(stop - start),
                "start": float(times[start]),
                "stop": float(times[stop - 1]),
            }
        )

    boundaries = []
    gaps = {}
    for index in range(1, len(parts)):
        cut = int(offsets[index])
        boundaries.append(cut)
        gaps[cut] = float(times[parts[index][0]] - times[parts[index - 1][1] - 1])

    return kept_times, kept_series, part_info, boundaries, gaps


def slice_xdf(
    source,
    ranges,
    filename=None,
    *,
    synchronize_clocks=True,
    dejitter_timestamps=True,
    select_streams=None,
    explicit_timestamp_budget=None,
    chunk_samples=64,
    load_kwargs=None,
    jitter_break_threshold_seconds=1,
    jitter_break_threshold_samples=500,
    verify=True,
    time_tolerance=1e-9,
):
    """Cut a self-contained XDF slice by original sample number.

    The source is loaded once with the requested options.  For each stream the
    kept samples are the concatenation of the requested half-open ranges
    ``(start, stop)`` in original sample order; nothing outside them is written
    and no sample is invented.  The reference time stamps are the ones the same
    options produce for the full recording, so both sides of a removed middle
    piece keep their original order and precision.

    The written file reopens under the same options to those reference values;
    see the module docstring for the encoding.  Structural conflicts and budget
    shortfalls are raised instead of silently producing a shifted slice.

    Args:
        source : input path.
        ranges : ``{stream_id: (start, stop)}`` or
          ``{stream_id: [(s0, e0), ...]}``, or one such value for all streams.
        filename : output path.  ``None`` plans and reports without writing.
        synchronize_clocks, dejitter_timestamps : options of the input load; the
          downstream reader is assumed to use the same ones.
        select_streams : passed to :func:`pyxdf.load_xdf`.
        explicit_timestamp_budget : int or mapping; see
          :class:`TimestampBudgetError`.
        chunk_samples : maximum samples per output chunk.
        load_kwargs : extra keyword arguments for :func:`pyxdf.load_xdf`.
        jitter_break_threshold_seconds, jitter_break_threshold_samples : break
          thresholds of the downstream reader.
        verify : reopen the written file and check every time stamp and segment.
        time_tolerance : absolute tolerance for verification (seconds).

    Returns:
        ``{stream_id: {'parts', 'samples', 'explicit_timestamps', 'required',
        'budget', 'segments', 'clock_times', 'clock_values'}}``.  Each
        ``segments`` entry is ``{'slice_start', 'slice_stop', 'source_start',
        'source_stop', 'samples', 'start', 'stop', 'explicit_timestamps'}``.
    """
    streams, _ = _load(
        source, select_streams, synchronize_clocks, dejitter_timestamps, load_kwargs
    )
    by_id = {s["info"]["stream_id"]: s for s in streams}
    if isinstance(ranges, dict):
        missing = [sid for sid in ranges if sid not in by_id]
        if missing:
            raise ValueError(f"Requested streams not loaded: {missing}")

    sliced_streams = []
    stream_ids = []
    plans = []
    report = {}

    for stream in streams:
        stream_id = stream["info"]["stream_id"]
        full_times = np.asarray(stream["time_stamps"], dtype=np.float64)
        n = len(full_times)
        parts = _ranges_for(ranges, stream_id, n)
        kept_times, kept_series, part_info, boundaries, gaps = _slice_stream_record(
            stream, parts
        )

        info = _format_stream(stream, stream_id)
        plan = _plan_stream(
            kept_times,
            info["srate"],
            _can_drop_samples(stream),
            dejitter_timestamps,
            jitter_break_threshold_seconds,
            jitter_break_threshold_samples,
            boundaries=boundaries,
        )

        # A cut that is too small for the downstream break rule makes a
        # dejittered reader fit both sides as one segment; no marker budget can
        # undo that.  Irregular streams and streams without jitter removal have
        # no such fit, so the rule does not apply to them.
        jittered = bool(
            dejitter_timestamps and info["srate"] > 0 and not _can_drop_samples(stream)
        )
        if jittered:
            max_step = max(
                jitter_break_threshold_seconds,
                jitter_break_threshold_samples * (1.0 / info["srate"]),
            )
            for cut in boundaries:
                # The reader detects breaks on the values it reconstructs.  The
                # slice must therefore keep the two sides separated in the
                # *stored* layout; the reference gap alone would not suffice.
                difference = float(
                    plan["local_times"][cut] - plan["local_times"][cut - 1]
                )
                if difference <= max_step or gaps[cut] <= max_step:
                    raise SliceConflictError(
                        stream_id,
                        f"the removed middle piece leaves {gaps[cut]:.6g} s between "
                        f"the kept sides at slice index {cut}, but the reader only "
                        f"breaks at intervals above {max_step:.6g} s. It would fit "
                        "both sides as one segment and shift their original values. "
                        "No explicit-marker budget can fix this; lower "
                        "jitter_break_threshold_seconds below "
                        f"{gaps[cut]:.6g} s, keep a longer middle piece, or accept "
                        "the shifted values.",
                        segment={"slice_index": cut},
                        gap=gaps[cut],
                        threshold=max_step,
                    )

        _check_reproducible(
            stream_id,
            plan,
            "Slice with the same time options that produced the reference times.",
        )
        budget = _budget_for(explicit_timestamp_budget, stream_id)
        _check_budget(stream_id, plan, budget)

        segment_records = []
        for seg in plan["per_segment"]:
            a, b = seg["start"], seg["stop"]
            source_start = source_stop = None
            for part in part_info:
                lo, hi = part["slice_start"], part["slice_stop"]
                if lo <= a < hi:
                    source_start = part["source_start"] + (a - lo)
                    source_stop = source_start + (b - a) + 1
                    break
            segment_records.append(
                {
                    "slice_start": int(a),
                    "slice_stop": int(b),
                    "source_start": source_start,
                    "source_stop": source_stop,
                    "samples": int(b - a + 1),
                    # Reference values as reopened (see verify_slice); these are
                    # what the downstream analysis should compare against.
                    "start": float(kept_times[a]),
                    "stop": float(kept_times[b]),
                    "explicit_timestamps": int(seg["explicit"]),
                }
            )

        new_stream = dict(stream)
        new_stream["time_series"] = kept_series
        new_stream["time_stamps"] = kept_times
        sliced_streams.append(new_stream)
        stream_ids.append(stream_id)
        plans.append(plan)

        report[stream_id] = {
            "parts": part_info,
            "samples": int(len(kept_times)),
            "explicit_timestamps": int(plan["explicit"].sum()),
            "required": int(plan["required"]),
            "budget": budget,
            "segments": segment_records,
            "clock_times": [float(t) for t in (stream.get("clock_times") or [])],
            "clock_values": [float(v) for v in (stream.get("clock_values") or [])],
        }

    if filename is None:
        return report

    _write_file(filename, sliced_streams, stream_ids, plans, chunk_samples)
    if verify:
        verify_slice(
            source,
            filename,
            {sid: report[sid]["parts"] for sid in report},
            synchronize_clocks=synchronize_clocks,
            dejitter_timestamps=dejitter_timestamps,
            select_streams=select_streams,
            load_kwargs=load_kwargs,
            jitter_break_threshold_seconds=jitter_break_threshold_seconds,
            jitter_break_threshold_samples=jitter_break_threshold_samples,
            report=report,
            time_tolerance=time_tolerance,
        )
    return report


def verify_slice(
    source,
    sliced,
    parts=None,
    *,
    synchronize_clocks=True,
    dejitter_timestamps=True,
    select_streams=None,
    load_kwargs=None,
    jitter_break_threshold_seconds=1,
    jitter_break_threshold_samples=500,
    report=None,
    time_tolerance=1e-9,
    strict=True,
):
    """Reopen a slice and compare per-sample times and segment boundaries.

    Args:
        source : original recording.
        sliced : written slice.
        parts : mapping ``stream_id ->`` part specification used for slicing
          (see :func:`slice_xdf`) or the ``parts`` list of a :func:`slice_xdf`
          report.  If ``None``, the whole recording in order is assumed.
        synchronize_clocks, dejitter_timestamps : same options as for the slice.
        report : the report returned by :func:`slice_xdf`.
        time_tolerance : absolute tolerance in seconds.
        strict : raise :class:`SliceVerificationError` on mismatch (default).

    Returns:
        ``{stream_id: {'samples', 'max_abs_error', 'times_ok', 'segments_ok',
        'reference_segments', 'loaded_segments'}}``.
    """
    full, _ = _load(
        source, select_streams, synchronize_clocks, dejitter_timestamps, load_kwargs
    )
    full_by_id = {s["info"]["stream_id"]: s for s in full}
    sub, _ = _load(
        sliced,
        None,
        synchronize_clocks,
        dejitter_timestamps,
        load_kwargs,
        jitter_break_threshold_seconds=jitter_break_threshold_seconds,
        jitter_break_threshold_samples=jitter_break_threshold_samples,
    )
    sub_by_id = {s["info"]["stream_id"]: s for s in sub}

    results = {}
    failures = []
    for stream_id, stream in sub_by_id.items():
        reference = full_by_id.get(stream_id)
        if reference is None:
            failures.append((stream_id, "stream is not present in the source"))
            results[stream_id] = {"error": "missing_reference"}
            continue

        full_times = np.asarray(reference["time_stamps"], dtype=np.float64)
        n = len(full_times)
        if report is not None and stream_id in report:
            parts_spec = [
                (p["source_start"], p["source_stop"])
                for p in report[stream_id]["parts"]
            ]
        elif parts is not None and stream_id in parts:
            spec = parts[stream_id]
            if isinstance(spec, list) and spec and isinstance(spec[0], dict):
                parts_spec = [(p["source_start"], p["source_stop"]) for p in spec]
            else:
                parts_spec = _normalize_parts(spec, stream_id, n)
        else:
            parts_spec = [(0, n)] if n else []
        expected_times = _concat_parts(full_times, parts_spec)
        expected_values = _concat_parts(reference["time_series"], parts_spec)
        if isinstance(expected_values, list):
            expected_values = list(expected_values)

        got = np.asarray(stream["time_stamps"], dtype=np.float64)
        got_values = stream["time_series"]
        if len(got) != len(expected_times):
            failures.append(
                (stream_id, f"sample count {len(got)} != {len(expected_times)}")
            )
            results[stream_id] = {"error": "sample_count"}
            continue
        if len(got_values) != len(expected_values) or not np.array_equal(
            np.asarray(got_values), np.asarray(expected_values)
        ):
            failures.append((stream_id, "sample values differ from the source"))
            results[stream_id] = {"error": "values"}
            continue

        errors = np.abs(got - expected_times) if len(got) else np.zeros(0)
        max_error = float(errors.max()) if len(errors) else 0.0
        times_ok = bool(np.all(errors <= time_tolerance))

        if report is not None and stream_id in report:
            reference_segments = [
                (s["slice_start"], s["slice_stop"])
                for s in report[stream_id]["segments"]
            ]
        else:
            offsets = np.cumsum([0] + [b - a for a, b in parts_spec])
            reference_segments = []
            for (p_start, p_stop), offset in zip(parts_spec, offsets):
                for seg_start, seg_stop in reference["info"].get("segments", []):
                    lo = max(seg_start, p_start)
                    hi = min(seg_stop + 1, p_stop)
                    if hi > lo:
                        reference_segments.append(
                            (offset + lo - p_start, offset + hi - p_start - 1)
                        )
        loaded_segments = [
            (int(a), int(b)) for a, b in stream["info"].get("segments", [])
        ]
        segments_ok = reference_segments == loaded_segments

        results[stream_id] = {
            "samples": int(len(got)),
            "max_abs_error": max_error,
            "times_ok": times_ok,
            "segments_ok": bool(segments_ok),
            "reference_segments": reference_segments,
            "loaded_segments": loaded_segments,
        }
        if strict and not (times_ok and segments_ok):
            failures.append(
                (
                    stream_id,
                    f"max |dt|={max_error:.3e} (tolerance {time_tolerance:g}), "
                    f"segments {loaded_segments} vs reference {reference_segments}",
                )
            )

    if failures and strict:
        stream_id, details = failures[0]
        raise SliceVerificationError(stream_id, details)
    return results
