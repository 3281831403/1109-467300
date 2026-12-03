"""Batch-order import with ambiguous layouts and signature confirmation.

The filling line changed firmware, but old and new batch orders share one
file shape.  The first line of a batch is a header giving the total byte
count of the body data and the number of records; both counts exclude the
header line itself and the line endings of every record line.  Each body
record has one fixed byte length.

The factory supplies several acceptable layouts.  Every layout declares its
own column ranges, character encoding, padding handling and raw skip
segments.  All rows of one batch must be read with the *same* layout: a
formal report is never assembled column by column from different candidates.

The import is a two-phase, reviewable workflow:

1. :func:`stage_batch` reads the forward-only source exactly once and keeps
   the raw records locally.  :func:`preview_batch` evaluates every candidate
   layout against the staged bytes and reports the values that are common to
   all currently feasible layouts.
2. After a later signature (stamp/approval sheet) is observed,
   :func:`confirm_batch` applies its column verdicts.  A signature only
   eliminates whole candidate layouts; it never rewrites a layout's ranges.
   One surviving layout produces the formal rows; several survivors with
   different formal values are returned as reviewable candidates instead of
   choosing one; no survivor produces per-candidate failure evidence.

The legacy single-layout entry points (:func:`fixwidth.parse_file`,
:func:`fixwidth.parse_lines`, :class:`fixwidth.DictReader`) are unchanged.
"""

import io
import json
import logging
import os
import re
import tempfile
from collections import OrderedDict, namedtuple
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from .converters import CONVERTERS

logger = logging.getLogger('fixwidth.batch')

__all__ = [
    'BatchError',
    'BatchFormatError',
    'BatchHeader',
    'Column',
    'SkipSegment',
    'CandidateLayout',
    'LayoutCandidate',
    'BatchLayout',
    'Signature',
    'StampSheet',
    'VerificationSheet',
    'StagedBatch',
    'Failure',
    'FieldResult',
    'RecordResult',
    'CandidateReport',
    'CandidateResult',
    'Preview',
    'BatchPreview',
    'Resolution',
    'ImportResult',
    'BatchImporter',
    'BatchReader',
    'BatchImport',
    'stage_batch',
    'stage_records',
    'parse_batch_header',
    'evaluate_candidate',
    'evaluate_layout',
    'adjudicate',
    'preview_batch',
    'preview_layouts',
    'confirm_batch',
    'import_batch',
    'parse_batch',
    'read_batch',
    'load_batch',
    'load_candidate_layout',
    'load_signature',
]


class BatchError(Exception):
    """Base class for batch import errors."""


class BatchFormatError(BatchError):
    """Raised when the batch header or staged body violates the fixed shape."""


BatchHeader = namedtuple('BatchHeader', ['body_bytes', 'record_count',
                                         'record_length', 'raw'])

_INTEGER_RE = re.compile(r'\d+')

_KEYED_PATTERNS = (
    ('body_bytes', re.compile(
        r'(?:body[_\s-]*(?:data)?[_\s-]*bytes?|body[_\s-]*size|'
        r'total[_\s-]*bytes?|data[_\s-]*bytes?|bytes?|'
        r'正文(?:数据)?(?:字节)?(?:总数)?|字节总数|正文字节)\s*[=:：]?\s*(\d+)',
        re.IGNORECASE)),
    ('record_count', re.compile(
        r'(?:record[_\s-]*(?:count|number|no\.?)?|records?|rows?[_\s-]*count|'
        r'row[_\s-]*count|count|entries|'
        r'记录(?:数|条数)?|条数|记录总数)\s*[=:：]?\s*(\d+)',
        re.IGNORECASE)),
)


def parse_batch_header(line: Union[bytes, str]) -> BatchHeader:
    """Parse the first line of a batch order.

    The header is expected to state the body byte total first and the record
    count second.  Keyed forms such as ``body_bytes=120 records=3`` or
    ``正文字节 120 记录数 3`` are recognised, as are plain forms such as
    ``120 3``, ``120,3`` or ``120\\t3``.

    Args:
        line: The raw header line (bytes or text); its trailing newline is
            ignored.

    Returns:
        BatchHeader: The parsed totals and the derived fixed record length
        (``body_bytes // record_count``).

    Raises:
        BatchFormatError: If two non-negative integers cannot be found or
            the byte total is not an exact multiple of the record count.
    """

    if isinstance(line, bytes):
        text = line.decode('utf-8', errors='replace')
    else:
        text = str(line)
    text = text.strip()

    values: Dict[str, int] = {}
    for key, pattern in _KEYED_PATTERNS:
        match = pattern.search(text)
        if match is not None and key not in values:
            values[key] = int(match.group(1))

    if 'body_bytes' in values and 'record_count' in values:
        body_bytes = values['body_bytes']
        record_count = values['record_count']
    else:
        numbers = [int(match) for match in _INTEGER_RE.findall(text)]
        if len(numbers) < 2:
            raise BatchFormatError(
                'Batch header must contain the body byte total and record '
                'count, got: {!r}'.format(text))
        body_bytes, record_count = numbers[0], numbers[1]

    if record_count <= 0:
        raise BatchFormatError('Record count must be positive, got {}'.format(
            record_count))
    if body_bytes <= 0:
        raise BatchFormatError('Body byte total must be positive, got {}'.format(
            body_bytes))
    if body_bytes % record_count != 0:
        raise BatchFormatError(
            'Body byte total {} is not divisible by record count {}; '
            'records are supposed to be fixed length'.format(
                body_bytes, record_count))

    return BatchHeader(
        body_bytes=body_bytes,
        record_count=record_count,
        record_length=body_bytes // record_count,
        raw=text,
    )


def _strip_line_ending(line: bytes) -> bytes:
    if line.endswith(b'\n'):
        line = line[:-1]
    if line.endswith(b'\r'):
        line = line[:-1]
    return line


class StagedBatch:
    """Raw batch records kept locally after a single forward source read.

    Attributes:
        header (BatchHeader): Parsed batch header.
        records (list[bytes]): One fixed-length raw record per batch record,
            with line endings removed.
        source_name (str | None): Original source path or label.
        staging_dir (str | None): Directory used for an optional on-disk
            spool copy.
    """

    def __init__(self, header: BatchHeader, records: Sequence[bytes],
                 source_name: Optional[str] = None,
                 staging_dir: Optional[str] = None):
        self.header = header
        self.records = [bytes(record) for record in records]
        self.source_name = source_name
        self.staging_dir = staging_dir

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, index: int) -> bytes:
        return self.records[index]

    def raw_record(self, index: int) -> bytes:
        """Return the raw bytes of record ``index`` (0-based)."""
        return self.records[index]

    def spool(self, directory: Optional[str] = None) -> str:
        """Write the header and every raw record to disk for review.

        Args:
            directory: Target directory.  A temporary directory under the
                system temp directory is created when omitted.

        Returns:
            str: The spool directory path.
        """

        directory = directory or tempfile.mkdtemp(prefix='pyfixwidth-batch-')
        records_dir = os.path.join(directory, 'records')
        os.makedirs(records_dir, exist_ok=True)

        header_path = os.path.join(directory, 'batch-header.txt')
        with open(header_path, 'wb') as handle:
            handle.write('{} {}\n'.format(
                self.header.body_bytes, self.header.record_count).encode('ascii'))

        for index, record in enumerate(self.records):
            record_path = os.path.join(records_dir, 'record-{:05d}.bin'.format(index))
            with open(record_path, 'wb') as handle:
                handle.write(record)

        self.staging_dir = directory
        logger.info('Staged %s records to %s', len(self.records), directory)
        return directory


def stage_batch(source: Union[str, bytes, os.PathLike, Any, Sequence[bytes]],
                *, source_name: Optional[str] = None,
                spool_dir: Optional[str] = None) -> StagedBatch:
    """Read a batch source once and stage its raw records locally.

    The source may be a path, a binary file object, or any forward-only
    iterable of binary lines whose first line is the batch header.  The
    source is consumed exactly once; all later preview/confirmation work
    runs against the returned :class:`StagedBatch`.

    The header totals are verified against the staged bytes: the number of
    record lines must equal ``record_count`` and the sum of their lengths
    (line endings excluded) must equal ``body_bytes`` with every record of
    length ``record_length``.

    Args:
        source: Batch file path, binary stream, or iterable of binary lines.
        source_name: Label used in evidence messages (defaults to the path).
        spool_dir: Optional directory; when given, raw records are also
            written there as reviewable ``record-NNNNN.bin`` files.

    Returns:
        StagedBatch: The staged header and raw records.

    Raises:
        BatchFormatError: If the source is empty or the header/count/length
            contract does not hold.
    """

    own_handle = False
    handle = None
    if isinstance(source, (str, os.PathLike)):
        path = os.fspath(source)
        handle = open(path, 'rb')
        own_handle = True
        line_source: Any = handle
        source_name = source_name or path
    elif isinstance(source, (bytes, bytearray)):
        handle = io.BytesIO(bytes(source))
        own_handle = True
        line_source = handle
    else:
        line_source = source

    try:
        if hasattr(line_source, 'readline'):
            header_line = line_source.readline()
            body_lines = list(line_source)
        else:
            iterator = iter(line_source)
            try:
                header_line = next(iterator)
            except StopIteration:
                raise BatchFormatError('Batch source is empty; header line missing')
            body_lines = list(iterator)

        if isinstance(header_line, str):
            header_line = header_line.encode('utf-8')
        if not isinstance(header_line, (bytes, bytearray)):
            raise BatchFormatError('Batch header must be bytes or text')

        header = parse_batch_header(bytes(header_line))
        records = [_strip_line_ending(bytes(line)) for line in body_lines]
    finally:
        if own_handle and handle is not None:
            handle.close()

    if len(records) != header.record_count:
        raise BatchFormatError(
            'Header declares {} records but {} record line(s) were read '
            'from {}'.format(header.record_count, len(records),
                              source_name or '<stream>'))

    total_bytes = sum(len(record) for record in records)
    if total_bytes != header.body_bytes:
        raise BatchFormatError(
            'Header declares {} body bytes but staged records total {} '
            'bytes (line endings excluded) from {}'.format(
                header.body_bytes, total_bytes, source_name or '<stream>'))

    for index, record in enumerate(records):
        if len(record) != header.record_length:
            raise BatchFormatError(
                'Record {} has {} bytes but the fixed record length is {} '
                'from {}'.format(index + 1, len(record),
                                  header.record_length,
                                  source_name or '<stream>'))

    staged = StagedBatch(header, records, source_name=source_name)
    if spool_dir is not None:
        staged.spool(spool_dir)
    return staged


def stage_records(records: Sequence[bytes], *,
                 body_bytes: Optional[int] = None,
                 record_count: Optional[int] = None,
                 record_length: Optional[int] = None,
                 source_name: Optional[str] = None) -> StagedBatch:
    """Build a :class:`StagedBatch` from raw fixed-length record bytes.

    This is the in-memory staging entry point used when records are already
    available (for example from a one-shot network reader or tests).  When
    the header totals are omitted they are inferred from the records.

    Args:
        records: Raw record bytes without line endings.
        body_bytes: Declared body byte total; inferred when omitted.
        record_count: Declared record count; defaults to ``len(records)``.
        record_length: Declared fixed length; inferred from the first record.
        source_name: Optional source label for evidence.

    Returns:
        StagedBatch: The staged batch.
    """

    records = [bytes(record) for record in records]
    count = record_count if record_count is not None else len(records)
    if count != len(records):
        raise BatchFormatError(
            'record_count={} does not match {} supplied records'.format(
                count, len(records)))
    if not records:
        if body_bytes is not None and body_bytes != 0:
            raise BatchFormatError('No records but body_bytes={}'.format(body_bytes))
        header = BatchHeader(0, 0, 0, '0 0')
        return StagedBatch(header, [], source_name=source_name)

    inferred_length = len(records[0])
    length = record_length if record_length is not None else inferred_length
    for index, record in enumerate(records):
        if len(record) != length:
            raise BatchFormatError(
                'Record {} has {} bytes but fixed length is {}'.format(
                    index + 1, len(record), length))

    total = body_bytes if body_bytes is not None else sum(len(r) for r in records)
    if total != sum(len(r) for r in records):
        raise BatchFormatError(
            'body_bytes={} does not match record total {}'.format(
                total, sum(len(r) for r in records)))
    if total % count != 0 or total // count != length:
        raise BatchFormatError(
            'Body total {} / count {} does not yield record length {}'.format(
                total, count, length))

    header = BatchHeader(total, count, length, '{} {}'.format(total, count))
    return StagedBatch(header, records, source_name=source_name)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_column_positional(args: Sequence[Any]
                             ) -> Tuple[Any, Any, Any, Optional[str]]:
    """Normalize flexible positional Column arguments.

    Supports ``(name, start, end[, datatype])`` and the range-first
    ``(start, end, datatype, name)`` / ``(start, end, name)`` orders.
    """

    values = tuple(args)
    first = values[0] if values else None

    if isinstance(first, str):
        name = values[0]
        start = values[1] if len(values) > 1 else None
        end = values[2] if len(values) > 2 else None
        datatype = values[3] if len(values) > 3 else None
        return name, start, end, datatype

    if _is_int(first) and len(values) >= 2 and _is_int(values[1]):
        start, end = values[0], values[1]
        third = values[2] if len(values) > 2 else None
        if isinstance(third, str):
            if len(values) >= 4 and isinstance(values[3], str):
                return values[3], start, end, third
            return third, start, end, None
        return None, start, end, None

    return first, None, None, None


class Column:
    """One declared column range within a fixed-length record.

    Args:
        name: Column (business) name used in output rows and signature keys.
        start: Zero-based inclusive start byte offset.
        end: Zero-based exclusive end byte offset.
        width: Alternative to ``end``; ``end = start + width``.
        datatype: Converter name from :data:`fixwidth.converters.CONVERTERS`.
        encoding: Per-column encoding; falls back to the layout encoding.
        pad: Characters stripped as padding after decoding.  When omitted
            the layout padding or plain whitespace stripping is used.
        strip: Whether to strip padding/whitespace from decoded text.
    """

    __slots__ = ('name', 'start', 'end', 'datatype', 'encoding', 'pad', 'strip')

    def __init__(self, *args: Any, name: Optional[str] = None,
                 start: Optional[int] = None, end: Optional[int] = None,
                 datatype: str = 'str', width: Optional[int] = None,
                 encoding: Optional[str] = None, pad: Optional[str] = None,
                 strip: bool = True, type: Optional[str] = None,
                 **kwargs: Any):
        if type is not None:
            datatype = type
        if args:
            pos_name, pos_start, pos_end, pos_dtype = _parse_column_positional(args)
            if name is None:
                name = pos_name
            if start is None:
                start = pos_start
            if end is None:
                end = pos_end
            if pos_dtype is not None and datatype == 'str':
                datatype = pos_dtype
        if name is None:
            name = kwargs.get('field') or kwargs.get('column') or kwargs.get('key')
        if name is None:
            raise ValueError('Column requires a name')

        if start is None and end is not None and width is not None:
            start = end - width
        if end is None and start is not None and width is not None:
            end = start + width
        if start is None or end is None:
            raise ValueError(
                'Column {!r} requires start/end or start/width'.format(name))
        start = int(start)
        end = int(end)
        if end < start:
            raise ValueError(
                'Column {!r} has end {} before start {}'.format(name, end, start))

        self.name = str(name)
        self.start = start
        self.end = end
        self.datatype = str(datatype)
        self.encoding = encoding
        self.pad = pad
        self.strip = bool(strip)

    @property
    def width(self) -> int:
        return self.end - self.start

    @property
    def range(self) -> Tuple[int, int]:
        return (self.start, self.end)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'start': self.start,
            'end': self.end,
            'width': self.width,
            'datatype': self.datatype,
            'encoding': self.encoding,
            'pad': self.pad,
            'strip': self.strip,
        }

    def __repr__(self) -> str:
        return 'Column({!r}, [{}, {}), {!r})'.format(
            self.name, self.start, self.end, self.datatype)

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, Column):
            return NotImplemented
        return self.to_dict() == other.to_dict()


class SkipSegment:
    """A byte range that is skipped structurally and preserved as raw bytes."""

    __slots__ = ('name', 'start', 'end')

    def __init__(self, *args: Any, name: Optional[str] = None,
                 start: Optional[int] = None, end: Optional[int] = None,
                 width: Optional[int] = None, **kwargs: Any):
        if args:
            if isinstance(args[0], str):
                name = name or args[0]
                start = start if start is not None else (args[1] if len(args) > 1 else None)
                end = end if end is not None else (args[2] if len(args) > 2 else None)
            elif _is_int(args[0]) and len(args) > 1 and _is_int(args[1]):
                start = start if start is not None else args[0]
                end = end if end is not None else args[1]
                if len(args) > 2 and isinstance(args[2], str):
                    name = name or args[2]
        if name is None:
            name = kwargs.get('field') or kwargs.get('label')
        if start is None and end is not None and width is not None:
            start = end - width
        if end is None and start is not None and width is not None:
            end = start + width
        if start is None or end is None:
            raise ValueError('SkipSegment requires start/end or start/width')
        self.start = int(start)
        self.end = int(end)
        self.name = str(name if name is not None else
                        'skip_{}_{}'.format(self.start, self.end))

    @property
    def width(self) -> int:
        return self.end - self.start

    @property
    def range(self) -> Tuple[int, int]:
        return (self.start, self.end)

    def to_dict(self) -> Dict[str, Any]:
        return {'name': self.name, 'start': self.start, 'end': self.end}

    def __repr__(self) -> str:
        return 'SkipSegment({!r}, [{}, {}))'.format(self.name, self.start, self.end)


def _column_from_sequence(seq: Sequence[Any]) -> Column:
    """Coerce a positional column tuple into :class:`Column`.

    Accepted shapes:

    * ``(name, start, end)``
    * ``(start, end, datatype, name)`` (optionally plus encoding and pad)
    * ``(start, end, name)``
    * legacy ``(width, datatype, name)`` triples are handled by
      :class:`CandidateLayout` because their offsets are sequential.
    """

    items = tuple(seq)
    if len(items) == 3 and isinstance(items[0], str) and \
            isinstance(items[1], int) and isinstance(items[2], int):
        name, start, end = items
        return Column(name, start=start, end=end)
    if len(items) == 3 and isinstance(items[0], int) and \
            isinstance(items[1], int) and isinstance(items[2], str):
        start, end, name = items
        return Column(name, start=start, end=end)
    if len(items) >= 4 and isinstance(items[0], int) and isinstance(items[1], int):
        start, end = items[0], items[1]
        if not (isinstance(items[2], str) and isinstance(items[3], str)):
            raise ValueError('Cannot interpret column tuple {!r}'.format(seq))
        datatype, name = items[2], items[3]
        encoding = items[4] if len(items) > 4 else None
        pad = items[5] if len(items) > 5 else None
        return Column(name, start=start, end=end, datatype=datatype,
                      encoding=encoding, pad=pad)
    if len(items) == 3 and isinstance(items[0], int) and isinstance(items[1], str) \
            and isinstance(items[2], str):
        width, datatype, name = items
        return Column(name, start=0, end=abs(int(width)), datatype=datatype)
    raise ValueError('Cannot interpret column specification {!r}'.format(seq))


def coerce_column(obj: Any) -> Column:
    """Coerce a :class:`Column`, mapping or positional sequence to Column."""
    if isinstance(obj, Column):
        return obj
    if isinstance(obj, dict):
        data = dict(obj)
        if 'range' in data and isinstance(data['range'], (tuple, list)):
            data['start'], data['end'] = data['range']
        return Column(**data)
    if isinstance(obj, (tuple, list)):
        return _column_from_sequence(obj)
    raise TypeError('Expected Column, dict or sequence, got {!r}'.format(type(obj)))


def coerce_skip(obj: Any) -> SkipSegment:
    """Coerce a :class:`SkipSegment`, mapping or sequence to SkipSegment."""
    if isinstance(obj, SkipSegment):
        return obj
    if isinstance(obj, dict):
        data = dict(obj)
        if 'range' in data and isinstance(data['range'], (tuple, list)):
            data['start'], data['end'] = data['range']
        return SkipSegment(**data)
    if isinstance(obj, (tuple, list)):
        items = tuple(obj)
        if len(items) == 3 and isinstance(items[0], str):
            return SkipSegment(name=items[0], start=items[1], end=items[2])
        if len(items) == 3 and isinstance(items[2], str):
            return SkipSegment(name=items[2], start=items[0], end=items[1])
        if len(items) == 2:
            return SkipSegment(start=items[0], end=items[1])
    raise TypeError('Expected SkipSegment, dict or sequence, got {!r}'.format(type(obj)))


def _materialize_columns(columns: Sequence[Any], skips: Sequence[Any]
                         ) -> Tuple[List[Column], List[SkipSegment]]:
    materialized_columns: List[Column] = []
    materialized_skips: List[SkipSegment] = []
    cursor = 0

    for item in columns:
        if isinstance(item, Column):
            materialized_columns.append(item)
            continue
        if isinstance(item, dict):
            materialized_columns.append(coerce_column(item))
            continue
        if isinstance(item, (tuple, list)) and len(item) == 3 and \
                isinstance(item[0], int) and isinstance(item[1], str) and \
                isinstance(item[2], str):
            width, datatype, name = item
            span = abs(int(width))
            if width < 0:
                materialized_skips.append(SkipSegment(
                    name=name, start=cursor, end=cursor + span))
            else:
                materialized_columns.append(Column(
                    name, start=cursor, end=cursor + span, datatype=datatype))
            cursor += span
            continue
        materialized_columns.append(coerce_column(item))

    for item in skips:
        materialized_skips.append(coerce_skip(item))

    return materialized_columns, materialized_skips


class CandidateLayout:
    """One acceptable whole-batch layout candidate.

    A candidate pairs a name with an ordered set of :class:`Column` ranges,
    optional raw :class:`SkipSegment` ranges and a default encoding/padding
    policy.  The same candidate is applied to every record of a batch.

    Args:
        name: Candidate label (for example ``'layout-a'``).
        columns: :class:`Column` objects, mappings, or positional specs.
        skips: :class:`SkipSegment` objects or positional specs.
        encoding: Default character encoding for columns (``'utf-8'``).
        pad: Default padding characters stripped after decoding.
        description: Optional human-readable note.
    """

    def __init__(self, name: str = 'candidate', columns: Sequence[Any] = (),
                 skips: Sequence[Any] = (), encoding: str = 'utf-8',
                 pad: Optional[str] = None, description: Optional[str] = None):
        self.name = str(name)
        self.encoding = encoding
        self.pad = pad
        self.description = description
        self.columns, self.skips = _materialize_columns(columns, skips)

    @classmethod
    def from_spec(cls, spec: Sequence[Any], name: str = 'layout',
                  encoding: str = 'utf-8', pad: Optional[str] = None
                  ) -> 'CandidateLayout':
        """Build a candidate from the legacy ``(width, datatype, name)`` spec.

        Sequential widths are placed from offset zero; negative widths
        become raw skip segments, matching :func:`fixwidth.read_file_format`
        semantics.
        """
        return cls(name=name, columns=list(spec), encoding=encoding, pad=pad)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'CandidateLayout':
        """Build a candidate from a mapping (JSON layout descriptions)."""
        return cls(
            name=data.get('name', data.get('title', 'candidate')),
            columns=data.get('columns', ()),
            skips=data.get('skips', data.get('skip_segments', ())),
            encoding=data.get('encoding', 'utf-8'),
            pad=data.get('pad'),
            description=data.get('description'),
        )

    def get_column(self, key: Union[str, int]) -> Optional[Column]:
        """Find a column by name or by zero-based positional index."""
        if isinstance(key, int):
            if 0 <= key < len(self.columns):
                return self.columns[key]
            return None
        for column in self.columns:
            if column.name == key:
                return column
        return None

    def column_names(self) -> List[str]:
        return [column.name for column in self.columns]

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'encoding': self.encoding,
            'pad': self.pad,
            'description': self.description,
            'columns': [column.to_dict() for column in self.columns],
            'skips': [skip.to_dict() for skip in self.skips],
        }

    def __repr__(self) -> str:
        return 'CandidateLayout({!r}, {} columns, {} skips)'.format(
            self.name, len(self.columns), len(self.skips))


LayoutCandidate = CandidateLayout
BatchLayout = CandidateLayout


@dataclass
class Failure:
    """Structured evidence explaining why a candidate cannot be accepted."""

    kind: str
    message: str
    candidate: Optional[str] = None
    record_index: Optional[int] = None
    line_number: Optional[int] = None
    column: Optional[str] = None
    start: Optional[int] = None
    end: Optional[int] = None
    encoding: Optional[str] = None
    raw_hex: Optional[str] = None
    expected: Optional[str] = None
    actual: Optional[str] = None
    declaration: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {key: value for key, value in self.__dict__.items()
                if value is not None}

    def __str__(self) -> str:
        location = []
        if self.candidate:
            location.append('candidate={}'.format(self.candidate))
        if self.line_number is not None:
            location.append('record={}'.format(self.line_number))
        if self.column:
            location.append('column={}'.format(self.column))
        if self.start is not None and self.end is not None:
            location.append('range=[{}, {})'.format(self.start, self.end))
        prefix = '[' + ' '.join(location) + '] ' if location else ''
        return '{}: {}{}'.format(self.kind, prefix, self.message)


@dataclass
class FieldResult:
    """Per-column outcome for one record."""

    name: str
    raw: bytes
    text: Optional[str]
    value: Any
    error: Optional[Failure] = None


@dataclass
class RecordResult:
    """Per-record evaluation detail."""

    index: int
    raw: bytes
    fields: 'OrderedDict[str, FieldResult]'
    skips: Dict[str, bytes] = field(default_factory=dict)
    failures: List[Failure] = field(default_factory=list)


class CandidateReport:
    """Evaluation result for one :class:`CandidateLayout`."""

    def __init__(self, layout: CandidateLayout,
                 records: Sequence[RecordResult],
                 failures: Sequence[Failure],
                 rows: Optional[List[OrderedDict]]):
        self.layout = layout
        self.records = list(records)
        self.failures = list(failures)
        self.rows = rows

    @property
    def name(self) -> str:
        return self.layout.name

    @property
    def feasible(self) -> bool:
        """True when every record passed range, decoding and conversion."""
        return not self.failures

    def values_for(self, column_name: str) -> List[Any]:
        """Converted values of one column across all records."""
        return [record.fields[column_name].value
                for record in self.records if column_name in record.fields]

    def failure_texts(self) -> List[str]:
        return [str(failure) for failure in self.failures]

    def evidence(self) -> str:
        """Human-readable per-candidate failure evidence."""
        if self.feasible:
            return 'Candidate {!r} is feasible ({} records).'.format(
                self.layout.name, len(self.records))
        lines = ['Candidate {!r} rejected with {} failure(s):'.format(
            self.layout.name, len(self.failures))]
        lines.extend('  - {}'.format(failure) for failure in self.failures)
        return '\n'.join(lines)

    def to_dict(self, include_rows: bool = True) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            'layout': self.layout.to_dict(),
            'feasible': self.feasible,
            'failures': [failure.to_dict() for failure in self.failures],
        }
        if include_rows and self.rows is not None:
            data['rows'] = [dict(row) for row in self.rows]
        return data

    def __repr__(self) -> str:
        status = 'feasible' if self.feasible else '{} failures'.format(
            len(self.failures))
        return 'CandidateReport({!r}, {})'.format(self.layout.name, status)


CandidateResult = CandidateReport
LayoutReport = CandidateReport
Evaluation = CandidateReport


def _evaluate_column(column: Column, layout: CandidateLayout, raw: bytes,
                     record_index: int, failures: List[Failure]) -> FieldResult:
    common = dict(candidate=layout.name, record_index=record_index,
                  line_number=record_index + 1, column=column.name,
                  start=column.start, end=column.end)

    if column.start < 0 or column.end <= column.start:
        error = Failure(
            'layout',
            'Column {!r} has an invalid range [{}, {})'.format(
                column.name, column.start, column.end),
            **common)
        failures.append(error)
        return FieldResult(column.name, b'', None, None, error)

    if column.end > len(raw):
        error = Failure(
            'range',
            'Column {!r} range [{}, {}) exceeds the {} byte record'.format(
                column.name, column.start, column.end, len(raw)),
            expected='record length {}'.format(len(raw)),
            actual='[{}, {})'.format(column.start, column.end),
            **common)
        failures.append(error)
        return FieldResult(column.name, raw[column.start:column.end], None, None, error)

    piece = raw[column.start:column.end]
    encoding = column.encoding or layout.encoding or 'utf-8'
    try:
        text = piece.decode(encoding)
    except UnicodeDecodeError as exc:
        error = Failure(
            'decode',
            'Column {!r} cannot decode bytes {} as {}: {} (byte offset {} '
            'inside the column)'.format(
                column.name, piece.hex(), encoding, exc.reason, exc.start),
            encoding=encoding, raw_hex=piece.hex(),
            expected='valid {} text'.format(encoding),
            actual=piece.hex(),
            **common)
        failures.append(error)
        return FieldResult(column.name, piece, None, None, error)

    if column.strip:
        pad = column.pad if column.pad is not None else layout.pad
        text = text.strip(pad) if pad is not None else text.strip()

    if text == '':
        return FieldResult(column.name, piece, text, None)

    converter = CONVERTERS.get(column.datatype)
    if converter is None:
        error = Failure(
            'unknown-type',
            'Column {!r} references unknown converter {!r}'.format(
                column.name, column.datatype),
            **common)
        failures.append(error)
        return FieldResult(column.name, piece, text, None, error)

    try:
        value = converter(text)
    except (ValueError, TypeError) as exc:
        error = Failure(
            'convert',
            'Column {!r} value {!r} cannot be converted with {!r}: {}'.format(
                column.name, text, column.datatype, exc),
            expected=column.datatype, actual=text,
            **common)
        failures.append(error)
        return FieldResult(column.name, piece, text, None, error)

    return FieldResult(column.name, piece, text, value)


def evaluate_candidate(layout: CandidateLayout,
                       staged: StagedBatch) -> CandidateReport:
    """Evaluate one candidate layout against all staged records.

    Every column of every record is checked with the layout's own ranges,
    encoding and converter.  The candidate is feasible only when all checks
    pass; all failures are collected as evidence instead of stopping at the
    first problem.

    Args:
        layout: Candidate layout to evaluate.
        staged: Locally staged batch records.

    Returns:
        CandidateReport: Feasibility, converted rows (when feasible) and
        structured per-candidate failure evidence.
    """

    failures: List[Failure] = []
    record_results: List[RecordResult] = []
    fixed_length = staged.header.record_length

    for index, raw in enumerate(staged.records):
        record_failures: List[Failure] = []
        fields: 'OrderedDict[str, FieldResult]' = OrderedDict()
        skip_values: Dict[str, bytes] = {}

        if fixed_length and len(raw) != fixed_length:
            error = Failure(
                'record-length',
                'Record {} is {} bytes but the header fixes the record '
                'length at {}'.format(index + 1, len(raw), fixed_length),
                candidate=layout.name, record_index=index, line_number=index + 1,
                expected=str(fixed_length), actual=str(len(raw)))
            failures.append(error)
            record_failures.append(error)

        for skip in layout.skips:
            if skip.start < 0 or skip.end <= skip.start or skip.end > len(raw):
                error = Failure(
                    'range',
                    'Skip segment {!r} range [{}, {}) is outside the {} byte '
                    'record'.format(skip.name, skip.start, skip.end, len(raw)),
                    candidate=layout.name, record_index=index,
                    line_number=index + 1, column=skip.name,
                    start=skip.start, end=skip.end)
                failures.append(error)
                record_failures.append(error)
            else:
                skip_values[skip.name] = raw[skip.start:skip.end]

        for column in layout.columns:
            result = _evaluate_column(column, layout, raw, index, failures)
            fields[column.name] = result
            if result.error is not None:
                record_failures.append(result.error)

        record_results.append(RecordResult(
            index=index, raw=raw, fields=fields,
            skips=skip_values, failures=record_failures))

    feasible = not failures
    rows: Optional[List[OrderedDict]] = None
    if feasible:
        rows = [
            OrderedDict((column.name, record.fields[column.name].value)
                        for column in layout.columns)
            for record in record_results
        ]

    return CandidateReport(layout, record_results, failures, rows)


evaluate_layout = evaluate_candidate


def normalize_range(value: Any) -> Tuple[int, int]:
    """Normalize a range declaration to a half-open ``(start, end)`` tuple."""
    if isinstance(value, Column):
        return value.range
    if isinstance(value, SkipSegment):
        return value.range
    if isinstance(value, dict):
        if 'range' in value:
            return normalize_range(value['range'])
        return int(value['start']), int(value['end'])
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return int(value[0]), int(value[1])
    raise ValueError('Cannot normalize column range from {!r}'.format(value))


class Signature:
    """A later verification/stamp/approval sheet adjudicating columns.

    A signature never supplies replacement ranges that get merged into a
    layout.  Its declarations only eliminate whole candidate layouts:

    * ``reject_columns`` names (or zero-based positions of) columns declared
      erroneous or deprecated (a factory "淘汰列"); any candidate defining
      that column is eliminated.
    * ``correct_ranges`` maps a column key to the authoritative half-open
      ``(start, end)`` range; a candidate whose column range differs (or which
      lacks the column) is eliminated.

    Multiple sheets may be passed to :func:`confirm_batch`; their verdicts
    are combined.

    Args:
        name: Sheet label used in evidence (for example ``'approval'``).
        reject_columns: Column names/positions declared wrong or retired.
        correct_ranges: Mapping of column key to authoritative range.
        correct_columns: Full authoritative :class:`Column` specs whose
            ranges must match.
        notes: Optional free-text note carried into evidence.
    """

    def __init__(self, name: str = 'signature',
                 reject_columns: Sequence[Union[str, int]] = (),
                 correct_ranges: Optional[Dict[Union[str, int], Any]] = None,
                 correct_columns: Sequence[Any] = (),
                 notes: Optional[str] = None):
        self.name = str(name)
        self.reject_columns = tuple(reject_columns)
        self.correct_ranges = dict(correct_ranges or {})
        self.correct_columns = [coerce_column(item) for item in correct_columns]
        self.notes = notes

    @classmethod
    def from_mapping(cls, data: Dict[str, Any]) -> 'Signature':
        """Build a signature from a mapping (JSON or parsed sheet)."""
        correct_ranges = {}
        for key, value in (data.get('correct_ranges') or {}).items():
            correct_ranges[_coerce_key(key)] = normalize_range(value)
        return cls(
            name=data.get('name', data.get('title', 'signature')),
            reject_columns=data.get('reject_columns',
                                    data.get('rejected_columns',
                                             data.get('deprecated_columns', ()))),
            correct_ranges=correct_ranges,
            correct_columns=data.get('correct_columns', ()),
            notes=data.get('notes'),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'reject_columns': list(self.reject_columns),
            'correct_ranges': {str(key): normalize_range(value)
                               for key, value in self.correct_ranges.items()},
            'correct_columns': [column.to_dict() for column in self.correct_columns],
            'notes': self.notes,
        }

    def __repr__(self) -> str:
        return 'Signature({!r}, reject={}, ranges={})'.format(
            self.name, list(self.reject_columns),
            {str(k): normalize_range(v) for k, v in self.correct_ranges.items()})


StampSheet = Signature
VerificationSheet = Signature
Seal = Signature


def _coerce_key(key: Any) -> Union[str, int]:
    if isinstance(key, int):
        return key
    text = str(key)
    if re.fullmatch(r'\d+', text):
        return int(text)
    return text


def _as_signature_list(signatures: Any) -> List[Signature]:
    if signatures is None:
        return []
    if isinstance(signatures, Signature):
        return [signatures]
    if isinstance(signatures, dict):
        return [Signature.from_mapping(signatures)]
    result = []
    for item in signatures:
        if isinstance(item, Signature):
            result.append(item)
        elif isinstance(item, dict):
            result.append(Signature.from_mapping(item))
        else:
            raise TypeError('Unsupported signature declaration {!r}'.format(item))
    return result


def adjudicate(report: CandidateReport,
               signatures: Union[Signature, Sequence[Signature], Dict[str, Any], None]
               ) -> List[Failure]:
    """Apply signature verdicts to one candidate report.

    Returns the list of signature-driven elimination evidence.  A candidate
    survives adjudication when every declared rejection/range constraint is
    satisfied; columns not mentioned by any sheet are left exactly as
    evaluated against their original byte ranges.
    """

    reasons: List[Failure] = []
    layout = report.layout

    for signature in _as_signature_list(signatures):
        for key in signature.reject_columns:
            column = layout.get_column(_coerce_key(key))
            if column is None:
                # The sheet condemns a column identity this candidate does
                # not define; the declaration simply does not apply to it.
                logger.debug(
                    'Signature %r rejects column key %r which candidate %r '
                    'does not define', signature.name, key, layout.name)
                continue
            reasons.append(Failure(
                kind='signature',
                message=(
                    'Signature {!r} declares column {!r} (layout {!r} '
                    'reads it at [{}, {})) erroneous or deprecated; '
                    'candidate {!r} is eliminated as a whole'.format(
                        signature.name, column.name, layout.name,
                        column.start, column.end, layout.name)),
                candidate=layout.name, column=column.name,
                start=column.start, end=column.end,
                declaration=signature.name))

        for key, expected_value in signature.correct_ranges.items():
            key = _coerce_key(key)
            try:
                expected = normalize_range(expected_value)
            except ValueError as exc:
                reasons.append(Failure(
                    kind='signature',
                    message='Signature {!r} has an invalid correct range for '
                            'column {!r}: {}'.format(signature.name, key, exc),
                    candidate=layout.name, column=str(key),
                    declaration=signature.name))
                continue
            column = layout.get_column(key)
            if column is None:
                reasons.append(Failure(
                    kind='signature',
                    message=(
                        'Signature {!r} gives the correct range {} for column '
                        '{!r}; candidate {!r} has no such column and is '
                        'eliminated'.format(signature.name, expected, key,
                                            layout.name)),
                    candidate=layout.name, column=str(key),
                    expected='[{}, {})'.format(*expected),
                    declaration=signature.name))
            elif column.range != expected:
                reasons.append(Failure(
                    kind='signature',
                    message=(
                        'Signature {!r} fixes column {!r} to range [{}, {}); '
                        'candidate {!r} reads [{}, {}); candidate is '
                        'eliminated'.format(
                            signature.name,
                            column.name if isinstance(key, str) else key,
                            expected[0], expected[1], layout.name,
                            column.start, column.end)),
                    candidate=layout.name, column=column.name,
                    start=column.start, end=column.end,
                    expected='[{}, {})'.format(*expected),
                    actual='[{}, {})'.format(column.start, column.end),
                    declaration=signature.name))

        for authoritative in signature.correct_columns:
            column = layout.get_column(authoritative.name)
            if column is None:
                reasons.append(Failure(
                    kind='signature',
                    message='Signature {!r} requires column {!r} which '
                            'candidate {!r} lacks'.format(
                                signature.name, authoritative.name, layout.name),
                    candidate=layout.name, column=authoritative.name,
                    declaration=signature.name))
            elif column.range != authoritative.range:
                reasons.append(Failure(
                    kind='signature',
                    message='Signature {!r} fixes column {!r} to [{}, {}); '
                            'candidate {!r} reads [{}, {})'.format(
                                signature.name, authoritative.name,
                                authoritative.start, authoritative.end,
                                layout.name, column.start, column.end),
                    candidate=layout.name, column=column.name,
                    expected=authoritative.range, actual=column.range,
                    declaration=signature.name))

    return reasons


@dataclass
class CommonColumn:
    """A column slot whose converted values agree across feasible layouts."""

    position: int
    name: str
    names: List[str]
    values: List[Any]
    aligned_by: str


@dataclass
class DivergentColumn:
    """A column slot whose values differ between feasible layouts."""

    position: int
    names: List[str]
    values_by_layout: Dict[str, List[Any]]


class Preview:
    """Result of the preview phase: staged bytes, all reports and common values.

    Attributes:
        staged (StagedBatch): The local staging copy used for confirmation.
        reports (list[CandidateReport]): Evaluation of every candidate.
        common_columns (list[CommonColumn]): Agreed column slots.
        common_rows (list[OrderedDict]): Rows containing only common values.
        divergent_columns (list[DivergentColumn]): Disagreed slots.
        feasible_names (list[str]): Names of layouts feasible before signatures.
    """

    def __init__(self, staged: StagedBatch,
                 reports: Sequence[CandidateReport]):
        self.staged = staged
        self.reports = list(reports)
        feasible = [report for report in self.reports if report.feasible]
        self.feasible_reports = feasible
        self.feasible_names = [report.layout.name for report in feasible]
        self.common_columns, self.divergent_columns = _align_columns(feasible)
        self.common_rows = _build_common_rows(self.common_columns,
                                              len(staged.records))

    @property
    def common_values(self) -> List[OrderedDict]:
        """Alias for :attr:`common_rows`."""
        return self.common_rows

    def report_for(self, name: str) -> Optional[CandidateReport]:
        for report in self.reports:
            if report.layout.name == name:
                return report
        return None

    def confirm(self, signatures: Any = None) -> 'Resolution':
        """Apply observed signature sheet(s) and resolve the batch."""
        return confirm_batch(self, signatures)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'header': self.staged.header._asdict(),
            'source_name': self.staged.source_name,
            'feasible_layouts': self.feasible_names,
            'common_rows': [dict(row) for row in self.common_rows],
            'common_columns': [
                {'position': col.position, 'name': col.name,
                 'names': col.names, 'values': col.values,
                 'aligned_by': col.aligned_by}
                for col in self.common_columns],
            'divergent_columns': [
                {'position': col.position, 'names': col.names,
                 'values_by_layout': col.values_by_layout}
                for col in self.divergent_columns],
            'candidates': [report.to_dict() for report in self.reports],
        }

    def __repr__(self) -> str:
        return 'Preview(records={}, feasible={}, common_columns={})'.format(
            len(self.staged), self.feasible_names, len(self.common_columns))


BatchPreview = Preview
PreviewResult = Preview


def _align_columns(feasible_reports: Sequence[CandidateReport]
                   ) -> Tuple[List[CommonColumn], List[DivergentColumn]]:
    common: List[CommonColumn] = []
    divergent: List[DivergentColumn] = []
    if not feasible_reports:
        return common, divergent

    slot_count = max(len(report.layout.columns) for report in feasible_reports)

    for position in range(slot_count):
        slot_columns = []
        for report in feasible_reports:
            if position < len(report.layout.columns):
                slot_columns.append((report, report.layout.columns[position]))
        if len(slot_columns) != len(feasible_reports):
            divergent.append(DivergentColumn(
                position=position,
                names=[column.name for _, column in slot_columns],
                values_by_layout={
                    report.layout.name: report.values_for(column.name)
                    for report, column in slot_columns}))
            continue

        names = [column.name for _, column in slot_columns]
        values_by_layout: Dict[str, List[Any]] = {}
        for report, column in slot_columns:
            values_by_layout[report.layout.name] = report.values_for(column.name)

        reference_values = values_by_layout[feasible_reports[0].layout.name]
        all_equal = all(
            values == reference_values
            for values in values_by_layout.values())

        shared_name = names[0] if len(set(names)) == 1 else None
        if all_equal:
            common.append(CommonColumn(
                position=position,
                name=shared_name or 'column_{}'.format(position),
                names=names,
                values=list(reference_values),
                aligned_by='name' if shared_name is not None else 'position'))
        else:
            divergent.append(DivergentColumn(
                position=position, names=names,
                values_by_layout=values_by_layout))

    return common, divergent


def _build_common_rows(common_columns: Sequence[CommonColumn],
                      record_count: int) -> List[OrderedDict]:
    rows: List[OrderedDict] = []
    for index in range(record_count):
        row = OrderedDict()
        for column in common_columns:
            row[column.name] = column.values[index] if index < len(column.values) else None
        rows.append(row)
    return rows


@dataclass
class Resolution:
    """Outcome of signature confirmation.

    Status is one of:

    * ``'confirmed'`` -- exactly one surviving whole layout, or several
      survivors producing identical formal values; :attr:`rows` holds the
      formal report and :attr:`selected` the chosen candidate report.
    * ``'ambiguous'`` -- several survivors with differing formal values;
      :attr:`candidates` holds reviewable reports and no formal rows are
      emitted.
    * ``'no_solution'`` -- no candidate survives;
      :attr:`evidence_by_candidate` holds every candidate's failure evidence.
    """

    status: str
    preview: Preview
    signatures: List[Signature] = field(default_factory=list)
    selected: Optional[CandidateReport] = None
    rows: Optional[List[OrderedDict]] = None
    candidates: List[CandidateReport] = field(default_factory=list)
    eliminated: Dict[str, List[Failure]] = field(default_factory=dict)
    evidence_by_candidate: Dict[str, List[Failure]] = field(default_factory=dict)
    equivalent: bool = False

    @property
    def confirmed(self) -> bool:
        return self.status == 'confirmed'

    @property
    def ambiguous(self) -> bool:
        return self.status == 'ambiguous'

    @property
    def no_solution(self) -> bool:
        return self.status == 'no_solution'

    def raise_if_unresolved(self) -> 'Resolution':
        """Raise :class:`BatchError` for ambiguous or unsolved outcomes."""
        if self.status == 'no_solution':
            details = []
            for name, failures in self.evidence_by_candidate.items():
                details.append('Candidate {!r}: {}'.format(
                    name, '; '.join(str(f) for f in failures)))
            raise BatchError('No layout candidate survives confirmation:\n'
                             + '\n'.join(details))
        if self.status == 'ambiguous':
            names = [report.layout.name for report in self.candidates]
            raise BatchError(
                'Multiple layout candidates yield different formal values: '
                '{}; review the candidates instead of choosing one'.format(names))
        return self

    def to_dict(self, include_rows: bool = True) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            'status': self.status,
            'signatures': [signature.to_dict() for signature in self.signatures],
            'selected': self.selected.to_dict(include_rows=include_rows)
            if self.selected is not None else None,
            'candidates': [report.to_dict(include_rows=include_rows)
                           for report in self.candidates],
            'eliminated': {name: [f.to_dict() for f in failures]
                           for name, failures in self.eliminated.items()},
            'evidence_by_candidate': {
                name: [f.to_dict() for f in failures]
                for name, failures in self.evidence_by_candidate.items()},
            'equivalent': self.equivalent,
        }
        if include_rows and self.rows is not None:
            data['rows'] = [dict(row) for row in self.rows]
        return data

    def __repr__(self) -> str:
        if self.status == 'confirmed':
            return 'Resolution(confirmed via {!r})'.format(self.selected.name)
        if self.status == 'ambiguous':
            return 'Resolution(ambiguous: {})'.format(
                [report.layout.name for report in self.candidates])
        return 'Resolution(no_solution: {})'.format(
            list(self.evidence_by_candidate))


ImportResult = Resolution
Confirmation = Resolution


def _reports_equivalent(first: CandidateReport,
                        second: CandidateReport) -> bool:
    if first.rows is None or second.rows is None:
        return False
    if len(first.rows) != len(second.rows):
        return False
    first_names = tuple(first.layout.column_names())
    second_names = tuple(second.layout.column_names())
    for first_row, second_row in zip(first.rows, second.rows):
        if tuple(first_row.values()) != tuple(second_row.values()):
            return False
    if first_names == second_names:
        return True
    return False


def preview_batch(source: Union[Any, StagedBatch],
                  layouts: Sequence[Union[CandidateLayout, Dict[str, Any], Any]],
                  *, source_name: Optional[str] = None,
                  spool_dir: Optional[str] = None) -> Preview:
    """Stage the source once and preview common values across candidates.

    Args:
        source: Batch path, binary stream, line iterable, or an existing
            :class:`StagedBatch` (reused without another source read).
        layouts: Candidate :class:`CandidateLayout` objects (or mappings /
            legacy specs via :func:`CandidateLayout.from_spec`).
        source_name: Source label for evidence.
        spool_dir: Optional on-disk staging directory.

    Returns:
        Preview: Feasibility reports plus values shared by all feasible
        layouts.  Pass it to :meth:`Preview.confirm` once a signature sheet
        is available.
    """

    staged = _as_staged(source, source_name=source_name, spool_dir=spool_dir)
    candidates = _as_layout_list(layouts)
    reports = [evaluate_candidate(layout, staged) for layout in candidates]
    return Preview(staged, reports)


preview_layouts = preview_batch


def _as_staged(source: Any, *, source_name: Optional[str] = None,
               spool_dir: Optional[str] = None) -> StagedBatch:
    if isinstance(source, StagedBatch):
        return source
    return stage_batch(source, source_name=source_name, spool_dir=spool_dir)


def _is_column_shape(item: Any) -> bool:
    if isinstance(item, (Column, SkipSegment)):
        return True
    if isinstance(item, dict):
        return any(key in item for key in ('start', 'end', 'width', 'range')) \
            and 'name' in item
    if isinstance(item, (tuple, list)):
        values = tuple(item)
        if not values:
            return False
        if len(values) == 3 and isinstance(values[0], str) and \
                _is_int(values[1]) and _is_int(values[2]):
            return True
        if len(values) == 3 and _is_int(values[0]) and \
                isinstance(values[1], str) and isinstance(values[2], str):
            return True
        if len(values) == 3 and _is_int(values[0]) and _is_int(values[1]) and \
                isinstance(values[2], str):
            return True
        if len(values) >= 4 and _is_int(values[0]) and _is_int(values[1]) and \
                isinstance(values[2], str) and isinstance(values[3], str):
            return True
    return False


def _looks_like_column_spec(layouts: Sequence[Any]) -> bool:
    return len(layouts) > 0 and all(_is_column_shape(item) for item in layouts)


def _as_layout_list(layouts: Sequence[Any]) -> List[CandidateLayout]:
    if isinstance(layouts, CandidateLayout):
        return [layouts]
    if isinstance(layouts, dict):
        return [CandidateLayout.from_dict(layouts)]
    if isinstance(layouts, (tuple, list)):
        if _looks_like_column_spec(layouts):
            return [CandidateLayout(name='layout', columns=list(layouts))]
        result: List[CandidateLayout] = []
        for item in layouts:
            if isinstance(item, CandidateLayout):
                result.append(item)
            elif isinstance(item, dict):
                result.append(CandidateLayout.from_dict(item))
            elif isinstance(item, (tuple, list)) and item and \
                    isinstance(item[0], (tuple, list)):
                result.append(CandidateLayout.from_spec(item))
            elif isinstance(item, (tuple, list)):
                result.append(CandidateLayout.from_spec(item))
            else:
                raise TypeError('Unsupported layout candidate {!r}'.format(item))
        if not result:
            raise BatchError('At least one candidate layout is required')
        return result
    raise TypeError('Unsupported layouts argument {!r}'.format(layouts))


def confirm_batch(preview: Union[Preview, StagedBatch],
                  signatures: Any = None,
                  layouts: Optional[Sequence[Any]] = None) -> Resolution:
    """Confirm column semantics using observed signature sheet(s).

    Args:
        preview: A :class:`Preview` from :func:`preview_batch`, or a
            :class:`StagedBatch` together with ``layouts``.
        signatures: A :class:`Signature`, mapping, or sequence of sheets.
        layouts: Required only when ``preview`` is a :class:`StagedBatch`.

    Returns:
        Resolution: ``confirmed`` with formal rows, ``ambiguous`` with
        reviewable candidates, or ``no_solution`` with evidence per
        candidate.
    """

    if isinstance(preview, Preview):
        preview_obj = preview
    else:
        if layouts is None:
            raise BatchError(
                'layouts are required when confirm_batch is given a StagedBatch')
        preview_obj = preview_batch(preview, layouts)

    signature_list = _as_signature_list(signatures)

    eliminated: Dict[str, List[Failure]] = {}
    evidence_by_candidate: Dict[str, List[Failure]] = {}
    survivors: List[CandidateReport] = []

    for report in preview_obj.reports:
        signature_reasons = adjudicate(report, signature_list)
        all_evidence = list(report.failures) + signature_reasons
        evidence_by_candidate[report.layout.name] = all_evidence
        if signature_reasons:
            eliminated[report.layout.name] = signature_reasons
        if report.feasible and not signature_reasons:
            survivors.append(report)

    if len(survivors) == 1:
        selected = survivors[0]
        return Resolution(
            status='confirmed', preview=preview_obj,
            signatures=signature_list, selected=selected, rows=selected.rows,
            candidates=survivors, eliminated=eliminated,
            evidence_by_candidate=evidence_by_candidate)

    if len(survivors) > 1:
        first = survivors[0]
        if all(_reports_equivalent(first, other) for other in survivors[1:]):
            return Resolution(
                status='confirmed', preview=preview_obj,
                signatures=signature_list, selected=first, rows=first.rows,
                candidates=survivors, eliminated=eliminated,
                evidence_by_candidate=evidence_by_candidate, equivalent=True)
        return Resolution(
            status='ambiguous', preview=preview_obj,
            signatures=signature_list, candidates=survivors,
            eliminated=eliminated,
            evidence_by_candidate=evidence_by_candidate)

    return Resolution(
        status='no_solution', preview=preview_obj,
        signatures=signature_list, candidates=[], eliminated=eliminated,
        evidence_by_candidate=evidence_by_candidate)


def import_batch(source: Any,
                 layouts: Sequence[Any],
                 signatures: Any = None,
                 *, source_name: Optional[str] = None,
                 spool_dir: Optional[str] = None) -> Resolution:
    """One-call import: stage, preview, and optionally confirm.

    Without signatures this resolves against the currently feasible
    layouts: a single feasible layout (or several with identical values)
    yields a confirmed formal report; several feasible layouts with
    differing values yield an ambiguous :class:`Resolution` carrying the
    reviewable candidates; none yields ``no_solution`` evidence.

    With signatures the same reconciliation runs after applying the later
    stamp/approval sheets.

    Args:
        source: Batch path, binary stream, line iterable or StagedBatch.
        layouts: Candidate layouts.
        signatures: Optional signature sheet(s) observed after preview.
        source_name: Source label.
        spool_dir: Optional on-disk staging directory.

    Returns:
        Resolution: The reconciliation outcome.
    """

    preview = preview_batch(source, layouts, source_name=source_name,
                            spool_dir=spool_dir)
    return confirm_batch(preview, signatures)


parse_batch = import_batch
read_batch = import_batch
load_batch = import_batch


class BatchImporter:
    """Stateful two-phase import entry point.

    Example::

        importer = BatchImporter([layout_a, layout_b])
        preview = importer.preview(stream)      # source read once, staged
        show_common(preview.common_rows)
        resolution = importer.confirm(signature)  # later signature sheet
        if resolution.confirmed:
            report = resolution.rows
        elif resolution.ambiguous:
            for candidate in resolution.candidates:
                review(candidate.rows)
        else:
            print(resolution.evidence_by_candidate)
    """

    def __init__(self, layouts: Sequence[Any],
                 signatures: Any = None):
        self.layouts = _as_layout_list(layouts)
        self.signatures = _as_signature_list(signatures)
        self._preview: Optional[Preview] = None

    def preview(self, source: Any, *, source_name: Optional[str] = None,
                spool_dir: Optional[str] = None) -> Preview:
        """Stage the source once and build the common-value preview."""
        self._preview = preview_batch(
            source, self.layouts, source_name=source_name, spool_dir=spool_dir)
        return self._preview

    def confirm(self, signatures: Any = None) -> Resolution:
        """Confirm using the stored preview and the given signature(s)."""
        if self._preview is None:
            raise BatchError('Call preview() before confirm()')
        sheets = self.signatures + _as_signature_list(signatures)
        return confirm_batch(self._preview, sheets)

    def import_once(self, source: Any, signatures: Any = None,
                    *, source_name: Optional[str] = None) -> Resolution:
        """Run preview then confirmation in one call."""
        preview = self.preview(source, source_name=source_name)
        sheets = self.signatures + _as_signature_list(signatures)
        return confirm_batch(preview, sheets)


BatchReader = BatchImporter
BatchImport = BatchImporter


def load_candidate_layout(path: str) -> CandidateLayout:
    """Load one candidate layout from a file.

    Two grammars are supported:

    * The legacy tab-delimited layout grammar (title first, then
      ``width<TAB>datatype<TAB>name`` lines; negative widths are skip
      segments), identical to :func:`fixwidth.read_file_format`.
    * A range grammar activated by a ``@ranges`` directive.  Column lines
      are ``start<TAB>end<TAB>datatype<TAB>name[TAB>encoding[TAB>pad`` and
      skip lines start with ``skip`` followed by
      ``start<TAB>end[TAB>name``.  ``@encoding`` and ``@pad`` set defaults.

    Lines beginning with ``#`` are comments.
    """

    title = None
    mode = 'width'
    encoding = 'utf-8'
    pad: Optional[str] = None
    columns: List[Any] = []
    skips: List[Any] = []

    with open(path, 'r', encoding='utf-8') as handle:
        for line_number, raw_line in enumerate(handle):
            line = raw_line.rstrip('\n').rstrip('\r')
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if line_number == 0 and title is None and not stripped.startswith('@'):
                title = stripped
                continue
            if stripped.startswith('@'):
                directive = stripped[1:].split(None, 1)
                name = directive[0].lower()
                value = directive[1].strip() if len(directive) > 1 else ''
                if name in ('ranges', 'range', 'columns'):
                    mode = 'ranges'
                elif name == 'encoding':
                    encoding = value
                elif name == 'pad':
                    pad = value if value not in ('', 'none', 'None') else None
                elif name in ('name', 'title'):
                    title = value
                continue

            fields = [part.strip() for part in line.split('\t')]
            if mode == 'ranges':
                if fields[0].lower() == 'skip':
                    start = int(fields[1])
                    end = int(fields[2])
                    name = fields[3] if len(fields) > 3 else None
                    skips.append(SkipSegment(name=name, start=start, end=end))
                else:
                    start = int(fields[0])
                    end = int(fields[1])
                    datatype = fields[2] if len(fields) > 2 else 'str'
                    name = fields[3] if len(fields) > 3 else 'column_{}_{}'.format(
                        start, end)
                    column_encoding = fields[4] if len(fields) > 4 and fields[4] else None
                    column_pad = fields[5] if len(fields) > 5 and fields[5] else None
                    columns.append(Column(
                        name, start=start, end=end, datatype=datatype,
                        encoding=column_encoding, pad=column_pad))
            else:
                if len(fields) < 3:
                    raise BatchFormatError(
                        'Malformed layout line {} in {}: {!r}'.format(
                            line_number + 1, path, line))
                columns.append((int(fields[0]), fields[1], fields[2]))

    return CandidateLayout(
        name=title or os.path.splitext(os.path.basename(path))[0],
        columns=columns, skips=skips, encoding=encoding, pad=pad)


def load_signature(path: str) -> Signature:
    """Load a signature sheet from a JSON file or the simple tab grammar.

    JSON files (first non-space character ``{``) are parsed with
    :meth:`Signature.from_mapping`.  The tab grammar supports:

    * ``@name <sheet name>``
    * ``reject\t<column name or position>`` (repeatable)
    * ``range\t<column key>\t<start>\t<end>`` (repeatable)
    * ``note\t<text>``
    """

    with open(path, 'r', encoding='utf-8') as handle:
        content = handle.read()

    if content.lstrip().startswith('{'):
        return Signature.from_mapping(json.loads(content))

    name = os.path.splitext(os.path.basename(path))[0]
    reject_columns: List[Union[str, int]] = []
    correct_ranges: Dict[Union[str, int], Tuple[int, int]] = {}
    notes: List[str] = []
    title_seen = False

    for raw_line in content.splitlines():
        line = raw_line.rstrip('\r')
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('@'):
            directive = stripped[1:].split(None, 1)
            directive_name = directive[0].lower()
            directive_value = directive[1].strip() if len(directive) > 1 else ''
            if directive_name == 'name':
                name = directive_value or name
                title_seen = True
            elif directive_name == 'note':
                notes.append(directive_value)
            continue
        fields = [part.strip() for part in line.split('\t')]
        kind = fields[0].lower()
        if kind in ('name', 'title') and len(fields) > 1:
            name = fields[1]
            title_seen = True
        elif kind == 'reject':
            key = fields[1]
            reject_columns.append(int(key) if re.fullmatch(r'\d+', key) else key)
        elif kind == 'range':
            key = _coerce_key(fields[1])
            correct_ranges[key] = (int(fields[2]), int(fields[3]))
        elif kind == 'note':
            notes.append(fields[1] if len(fields) > 1 else '')
        elif len(fields) == 1 and not title_seen:
            name = stripped
            title_seen = True
        elif len(fields) >= 4 and re.fullmatch(r'\d+', fields[2] or '') and \
                re.fullmatch(r'\d+', fields[3] or ''):
            correct_ranges[_coerce_key(fields[0])] = (int(fields[2]), int(fields[3]))
        else:
            raise BatchFormatError(
                'Malformed signature line in {}: {!r}'.format(path, line))

    return Signature(name=name, reject_columns=reject_columns,
                     correct_ranges=correct_ranges,
                     notes='\n'.join(notes) or None)
