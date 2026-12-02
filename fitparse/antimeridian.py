"""Anti-meridian (180th meridian) crossing analysis for FIT ``record`` messages.

Longitude in FIT files is stored as a signed 32-bit integer in semicircles
(``position_long``, base type ``sint32``). The meridian itself is encoded as
``-2**31`` and renders as either ``+180`` or ``-180`` degrees depending on the
export tool, so a display sign change alone must never be treated as a
crossing. All decisions here are made on the original semicircle values;
display degrees are only attached for verification against the standard unit
processor (``raw * 180 / 2**31``).

Only segments the manufacturer considers continuously tracked are audited:
consecutive records with both latitude and longitude present and no explicit
collection gap. Missing coordinates and timestamp gaps break segments. No
positions are interpolated and unknown rows are kept in the output table.

Within a valid segment the shortest signed longitude turn between adjacent
records is used. A turn of exactly half a circle (two antipodal longitudes)
with no intermediate navigation evidence cannot be assigned a direction and
is flagged for manual review instead of being reported as a crossing.
"""

from dataclasses import dataclass, field

from fitparse import FitFile


#: One semicircle circle is 2**32 units, half a circle is 2**31 units.
SEMI = 1 << 31
FULL_CIRCLE = 1 << 32

#: Raw ``sint32`` value written for a point sitting exactly on the meridian.
MERIDIAN_RAW = -SEMI

#: Invalid ``sint32`` sentinel; fitparse decodes it to ``None``.
INVALID_SINT32 = 0x7FFFFFFF

EAST = "east"
WEST = "west"

CROSSING = "crossing"
CONTACT = "contact"
REVIEW = "review"

#: Default maximum spacing (seconds) between two records inside one segment.
DEFAULT_MAX_GAP_S = 5.0


def semicircles_to_degrees(raw):
    """Convert a raw semicircle value to display degrees.

    Mirrors :class:`fitparse.processors.StandardUnitsDataProcessor`
    (``value * 180.0 / 2**31``) so the result can be cross-checked against the
    conventional library output. ``MERIDIAN_RAW`` renders as ``-180.0``; the
    same physical point may appear as ``+180.0`` in older export tables.
    """
    if raw is None:
        return None
    return raw * 180.0 / SEMI


def signed_longitude_turn(raw_a, raw_b):
    """Smallest signed turn from ``raw_a`` to ``raw_b`` on the raw circle.

    Result is in ``[-2**31, 2**31)`` semicircle units. Positive means an
    eastward turn, negative a westward one. A result of exactly ``-2**31``
    means the longitudes are antipodal and the direction is undecidable.
    """
    return (raw_b - raw_a + SEMI) % FULL_CIRCLE - SEMI


def _rank(raw):
    """Circular rank with the meridian (raw ``-2**31``) cut at rank zero."""
    return (raw + SEMI) % FULL_CIRCLE


def _crosses_meridian(raw_a, raw_b, turn):
    """Whether the short directed arc between two points passes the meridian."""
    rank_a, rank_b = _rank(raw_a), _rank(raw_b)
    if turn > 0:
        return rank_a > rank_b
    return rank_a < rank_b


@dataclass
class PositionRow:
    """One row per original ``record`` message, indexed by its record order."""

    record_index: int
    timestamp: object
    position_lat_raw: object
    position_long_raw: object
    position_lat_deg: object
    position_long_deg: object
    position_known: bool
    segment_id: object = None

    @property
    def on_meridian(self):
        return self.position_long_raw == MERIDIAN_RAW


@dataclass
class SegmentInfo:
    segment_id: int
    record_indexes: list = field(default_factory=list)


@dataclass
class CrossingEvent:
    """A single confirmed anti-meridian crossing inside one segment."""

    event_id: int
    segment_id: int
    kind: str
    direction: object
    entry_record_index: object
    entry_long_raw: object
    entry_long_deg: object
    exit_record_index: object
    exit_long_raw: object
    exit_long_deg: object
    meridian_record_indexes: list = field(default_factory=list)
    reason: object = None


@dataclass
class ContactEvent:
    """Meridian touch that did not end on the opposite side.

    ``at_segment_edge`` is true when the meridian run sits at the start of a
    segment with no anchor side on record, so a crossing cannot be asserted.
    A run ending a segment after approaching from a known side keeps the
    anchor and reports ``exit_record_index=None``.
    """

    event_id: int
    segment_id: int
    kind: str
    meridian_record_indexes: list
    anchor_record_index: object = None
    exit_record_index: object = None
    at_segment_edge: bool = False


@dataclass
class ReviewEvent:
    """Half-circle turn without navigation evidence, awaiting manual review."""

    event_id: int
    segment_id: int
    kind: str
    reason: str
    entry_record_index: object
    entry_long_raw: object
    entry_long_deg: object
    exit_record_index: object
    exit_long_raw: object
    exit_long_deg: object
    meridian_record_indexes: list = field(default_factory=list)


@dataclass
class AntimeridianReport:
    rows: list
    segments: list
    events: list

    def row(self, record_index):
        """Look up the original-position table row for a record index."""
        return self.rows[record_index]

    @property
    def crossings(self):
        return [event for event in self.events if event.kind == CROSSING]

    @property
    def contacts(self):
        return [event for event in self.events if event.kind == CONTACT]

    @property
    def reviews(self):
        return [event for event in self.events if event.kind == REVIEW]

    @property
    def unknown_record_indexes(self):
        return [row.record_index for row in self.rows if not row.position_known]


class _SegmentBuilder:
    def __init__(self, max_gap_s):
        self.max_gap_s = max_gap_s
        self.rows = []
        self.segments = []
        self._segment_id = -1
        self._current = None
        self._previous_timestamp = None

    def add_unknown(self, record_index, timestamp, lat_raw, long_raw):
        self.rows.append(PositionRow(
            record_index=record_index,
            timestamp=timestamp,
            position_lat_raw=lat_raw,
            position_long_raw=long_raw,
            position_lat_deg=semicircles_to_degrees(lat_raw),
            position_long_deg=semicircles_to_degrees(long_raw),
            position_known=False,
        ))
        self._current = None
        self._previous_timestamp = timestamp

    def add_known(self, record_index, timestamp, lat_raw, long_raw):
        if self._current is None or self._gap_exceeds_limit(timestamp):
            self._segment_id += 1
            self._current = SegmentInfo(self._segment_id)
            self.segments.append(self._current)
        self._current.record_indexes.append(record_index)
        self.rows.append(PositionRow(
            record_index=record_index,
            timestamp=timestamp,
            position_lat_raw=lat_raw,
            position_long_raw=long_raw,
            position_lat_deg=semicircles_to_degrees(lat_raw),
            position_long_deg=semicircles_to_degrees(long_raw),
            position_known=True,
            segment_id=self._current.segment_id,
        ))
        self._previous_timestamp = timestamp

    def _gap_exceeds_limit(self, timestamp):
        if timestamp is None or self._previous_timestamp is None:
            return False
        return timestamp - self._previous_timestamp > self.max_gap_s


class _EventScanner:
    def __init__(self, report_rows):
        self.rows = report_rows
        self.events = []
        self._event_id = 0

    def scan(self, segment):
        indexes = segment.record_indexes
        meridian_run = []
        anchor_index = None

        if indexes and self.rows[indexes[0]].on_meridian:
            meridian_run = [indexes[0]]

        for previous, current in zip(indexes, indexes[1:]):
            current_raw = self.rows[current].position_long_raw
            if current_raw == MERIDIAN_RAW:
                if not meridian_run:
                    meridian_run = [current]
                    previous_raw = self.rows[previous].position_long_raw
                    if previous_raw != MERIDIAN_RAW:
                        anchor_index = previous
                else:
                    meridian_run.append(current)
                continue

            if meridian_run:
                self._close_meridian_run(
                    segment.segment_id, anchor_index, meridian_run, current)
                meridian_run = []
                anchor_index = None
            else:
                self._evaluate_pair(segment.segment_id, previous, current)

        if meridian_run:
            self._add_contact(
                segment.segment_id, meridian_run, anchor_index, None,
                at_segment_edge=anchor_index is None)

    def _evaluate_pair(self, segment_id, entry_index, exit_index):
        entry = self.rows[entry_index]
        exit_row = self.rows[exit_index]
        turn = signed_longitude_turn(
            entry.position_long_raw, exit_row.position_long_raw)
        if abs(turn) == SEMI:
            self._add_review(
                segment_id, entry_index, exit_index, [],
                reason="antipodal_longitude_half_turn")
        elif _crosses_meridian(
                entry.position_long_raw, exit_row.position_long_raw, turn):
            self._add_crossing(
                segment_id, entry_index, exit_index, [], turn)

    def _close_meridian_run(self, segment_id, anchor_index,
                            meridian_run, exit_index):
        if anchor_index is None:
            # The segment starts on the meridian: no anchor side is known,
            # so a crossing cannot be asserted, only the contact.
            self._add_contact(
                segment_id, meridian_run, None, exit_index,
                at_segment_edge=True)
            return

        anchor = self.rows[anchor_index]
        exit_row = self.rows[exit_index]
        anchor_side = _rank(anchor.position_long_raw) > SEMI
        exit_side = _rank(exit_row.position_long_raw) > SEMI
        if anchor_side == exit_side:
            self._add_contact(
                segment_id, meridian_run, anchor_index, exit_index,
                at_segment_edge=False)
            return

        # The recorded meridian points are navigation evidence: even an
        # antipodal anchor/exit pair can be assigned a direction through them.
        turn = signed_longitude_turn(
            anchor.position_long_raw, exit_row.position_long_raw)
        if abs(turn) != SEMI:
            direction = EAST if turn > 0 else WEST
        else:
            direction = EAST if anchor_side else WEST
        self._add_directed_crossing(
            segment_id, anchor_index, exit_index, meridian_run, direction)

    def _add_directed_crossing(self, segment_id, entry_index, exit_index,
                               meridian_indexes, direction):
        entry = self.rows[entry_index]
        exit_row = self.rows[exit_index]
        self._event_id += 1
        self.events.append(CrossingEvent(
            event_id=self._event_id,
            segment_id=segment_id,
            kind=CROSSING,
            direction=direction,
            entry_record_index=entry_index,
            entry_long_raw=entry.position_long_raw,
            entry_long_deg=entry.position_long_deg,
            exit_record_index=exit_index,
            exit_long_raw=exit_row.position_long_raw,
            exit_long_deg=exit_row.position_long_deg,
            meridian_record_indexes=list(meridian_indexes),
        ))

    def _add_crossing(self, segment_id, entry_index, exit_index,
                      meridian_indexes, turn):
        self._add_directed_crossing(
            segment_id, entry_index, exit_index, meridian_indexes,
            EAST if turn > 0 else WEST)

    def _add_contact(self, segment_id, meridian_indexes,
                     anchor_index, exit_index, at_segment_edge):
        self._event_id += 1
        self.events.append(ContactEvent(
            event_id=self._event_id,
            segment_id=segment_id,
            kind=CONTACT,
            meridian_record_indexes=list(meridian_indexes),
            anchor_record_index=anchor_index,
            exit_record_index=exit_index,
            at_segment_edge=at_segment_edge,
        ))

    def _add_review(self, segment_id, entry_index, exit_index,
                    meridian_indexes, reason):
        entry = self.rows[entry_index]
        exit_row = self.rows[exit_index]
        self._event_id += 1
        self.events.append(ReviewEvent(
            event_id=self._event_id,
            segment_id=segment_id,
            kind=REVIEW,
            reason=reason,
            entry_record_index=entry_index,
            entry_long_raw=entry.position_long_raw,
            entry_long_deg=entry.position_long_deg,
            exit_record_index=exit_index,
            exit_long_raw=exit_row.position_long_raw,
            exit_long_deg=exit_row.position_long_deg,
            meridian_record_indexes=list(meridian_indexes),
        ))


def analyze_records(records, max_gap_s=DEFAULT_MAX_GAP_S):
    """Analyze an iterable of FIT ``record`` data messages.

    ``records`` may be any iterable of
    :class:`fitparse.records.DataMessage` instances named ``record``.
    """
    builder = _SegmentBuilder(max_gap_s)

    for record_index, record in enumerate(records):
        timestamp = record.get_raw_value("timestamp")
        lat_raw = record.get_raw_value("position_lat")
        long_raw = record.get_raw_value("position_long")
        if lat_raw is None or long_raw is None:
            builder.add_unknown(record_index, timestamp, lat_raw, long_raw)
        else:
            builder.add_known(
                record_index, timestamp, lat_raw, long_raw)

    scanner = _EventScanner(builder.rows)
    for segment in builder.segments:
        scanner.scan(segment)

    return AntimeridianReport(
        rows=builder.rows,
        segments=builder.segments,
        events=scanner.events,
    )


def analyze_fit(fileish, max_gap_s=DEFAULT_MAX_GAP_S, check_crc=True):
    """Parse a FIT file and return its anti-meridian report."""
    fit_file = FitFile(fileish, check_crc=check_crc)
    fit_file.parse()
    return analyze_records(
        fit_file.get_messages("record"), max_gap_s=max_gap_s)


ROW_FIELDNAMES = [
    "record_index", "segment_id", "timestamp",
    "position_lat_raw", "position_lat_deg",
    "position_long_raw", "position_long_deg",
    "on_meridian", "position_known",
]

EVENT_FIELDNAMES = [
    "event_id", "kind", "segment_id", "direction", "reason",
    "entry_record_index", "entry_long_raw", "entry_long_deg",
    "exit_record_index", "exit_long_raw", "exit_long_deg",
    "meridian_record_indexes", "anchor_record_index", "at_segment_edge",
]


def row_as_dict(row):
    """Flatten one original-position table row for CSV/JSON export."""
    return {
        "record_index": row.record_index,
        "segment_id": row.segment_id,
        "timestamp": row.timestamp,
        "position_lat_raw": row.position_lat_raw,
        "position_lat_deg": row.position_lat_deg,
        "position_long_raw": row.position_long_raw,
        "position_long_deg": row.position_long_deg,
        "on_meridian": row.on_meridian,
        "position_known": row.position_known,
    }


def event_as_dict(event):
    """Flatten an event; absent attributes are emitted as ``None``."""
    return {
        "event_id": event.event_id,
        "kind": event.kind,
        "segment_id": event.segment_id,
        "direction": getattr(event, "direction", None),
        "reason": getattr(event, "reason", None),
        "entry_record_index": getattr(event, "entry_record_index", None),
        "entry_long_raw": getattr(event, "entry_long_raw", None),
        "entry_long_deg": getattr(event, "entry_long_deg", None),
        "exit_record_index": getattr(event, "exit_record_index", None),
        "exit_long_raw": getattr(event, "exit_long_raw", None),
        "exit_long_deg": getattr(event, "exit_long_deg", None),
        "meridian_record_indexes": ";".join(
            str(index) for index in event.meridian_record_indexes),
        "anchor_record_index": getattr(event, "anchor_record_index", None),
        "at_segment_edge": getattr(event, "at_segment_edge", None),
    }


def write_csv(report, row_fileobj, event_fileobj=None):
    """Write the original-position table (and optionally events) as CSV.

    Unknown records are emitted as ordinary rows with empty coordinate cells;
    no interpolated sample points are added.
    """
    import csv

    row_writer = csv.DictWriter(row_fileobj, fieldnames=ROW_FIELDNAMES)
    row_writer.writeheader()
    for row in report.rows:
        row_writer.writerow(row_as_dict(row))

    if event_fileobj is not None:
        event_writer = csv.DictWriter(
            event_fileobj, fieldnames=EVENT_FIELDNAMES)
        event_writer.writeheader()
        for event in report.events:
            event_writer.writerow(event_as_dict(event))
