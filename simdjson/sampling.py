"""Lazy JSON Lines sampling with per-record projections.

Two projection kinds are supported for NDJSON streams:

* :class:`Occurrence` selects the nth occurrence of a field name. Keys are
  compared after JSON decoding, so a literal ``"desc"`` and an escaped
  ``"\\u0064esc"`` are recognized as the same name. Duplicate keys keep their
  document order and are never collapsed into a dict first.
* :class:`ArraySlice` selects a subfield from an inclusive-start,
  exclusive-stop index range of an array.

Every input line is parsed in full by a :class:`Parser`, so a syntactically
invalid line is rejected before any of its fields can be published. Only the
requested fragments are handed back to the parser to become Python objects;
when two projections refer to the same original position, that node is
materialized once and every destination is recorded on the receipt.
"""
import json as _json
import os
from dataclasses import dataclass, field
from io import TextIOBase

from . import MAXSIZE_BYTES, Parser

INT32_MIN = -(1 << 31)
INT32_MAX = (1 << 31) - 1
_POINTER_ESCAPE = str.maketrans({'~': '~0', '/': '~1'})

__all__ = [
    'ArraySlice',
    'Occurrence',
    'ProjectionError',
    'Sample',
    'SampleRecord',
    'SampleReceipt',
    'Materialization',
    'Destination',
    'SampleStream',
    'load_sample',
    'parse_sample',
    'INT32_MIN',
    'INT32_MAX',
]


class ProjectionError(ValueError):
    """A projection could not be satisfied by a record.

    :param line: 1-based physical line number in the NDJSON source, or None
        when no line is associated with the failure.
    :param path: concrete JSON pointer of the offending position, or None
        when the failure is not tied to one position.
    """

    def __init__(self, message, *, line=None, path=None):
        location = []
        if line is not None:
            location.append(f'line {line}')
        if path is not None:
            location.append(f'path {path}')
        text = message if not location else f'{message} ({", ".join(location)})'
        super().__init__(text)
        self.line = line
        self.path = path


def _as_text(value, name):
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError(f'{name} must be valid UTF-8') from exc
    if not isinstance(value, str):
        raise TypeError(f'{name} must be a string')
    return value


def _as_count(value, name):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{name} must be an integer')
    if not 0 <= value <= INT32_MAX:
        raise ValueError(
            f'{name} must be between 0 and {INT32_MAX} (the signed 32-bit limit)'
        )
    return value


def _check_int32(value, line, path):
    if isinstance(value, bool):
        return
    if isinstance(value, int) and not INT32_MIN <= value <= INT32_MAX:
        raise ProjectionError(
            f'selected integer {value} is outside the signed 32-bit range',
            line=line,
            path=path,
        )
    if isinstance(value, list):
        for item in value:
            _check_int32(item, line, path)
    elif isinstance(value, dict):
        for item in value.values():
            _check_int32(item, line, path)


@dataclass(frozen=True)
class Occurrence:
    """Select the ``occurrence``-th value (1-based) of field ``name``.

    ``path`` is a JSON pointer to the containing object (``''`` for the root
    object). Matching uses the decoded key name and counts every duplicate key
    in document order.
    """

    name: str
    occurrence: int
    projection: str = 'default'
    path: str = ''

    def __post_init__(self):
        name = _as_text(self.name, 'name')
        if not name:
            raise ValueError('name must not be empty')
        if isinstance(self.occurrence, bool) or not isinstance(self.occurrence, int):
            raise TypeError('occurrence must be an integer')
        if not 1 <= self.occurrence <= INT32_MAX:
            raise ValueError(
                f'occurrence must be between 1 and {INT32_MAX} '
                '(the signed 32-bit limit)'
            )
        path = _as_text(self.path, 'path')
        if path and not path.startswith('/'):
            raise ValueError("path must be '' or start with '/'")
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'projection', _as_text(self.projection, 'projection'))
        object.__setattr__(self, 'path', path)


@dataclass(frozen=True)
class ArraySlice:
    """Select ``field`` from array indices ``start`` <= i < ``stop``.

    ``path`` is a JSON pointer to the array (``''`` for a root array). An
    empty ``field`` selects each element itself; otherwise each element must
    be an object carrying that key.
    """

    path: str
    start: int
    stop: int
    field: str = ''
    projection: str = 'default'

    def __post_init__(self):
        path = _as_text(self.path, 'path')
        if path and not path.startswith('/'):
            raise ValueError("path must be '' or start with '/'")
        start = _as_count(self.start, 'start')
        stop = _as_count(self.stop, 'stop')
        if start > stop:
            raise ValueError('start must not be greater than stop')
        object.__setattr__(self, 'path', path)
        object.__setattr__(self, 'start', start)
        object.__setattr__(self, 'stop', stop)
        object.__setattr__(self, 'field', _as_text(self.field, 'field'))
        object.__setattr__(self, 'projection', _as_text(self.projection, 'projection'))


@dataclass(frozen=True)
class Destination:
    """One output slot (projection label, position) using a materialized node."""

    projection: str
    position: int


@dataclass
class Materialization:
    """A node materialized exactly once, with every destination using it."""

    order: int
    path: str
    destinations: list = field(default_factory=list)
    occurrence: int = None
    value: object = None


@dataclass
class SampleReceipt:
    """Materialization ledger for one record, in document walk order."""

    entries: list = field(default_factory=list)

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)


@dataclass
class SampleRecord:
    """The selected output of one NDJSON record.

    :param line: physical 1-based line number in the source.
    :param values: selected values per projection label, in occurrence order.
    :param receipt: ledger of materialized nodes and their destinations.
    """

    line: int
    values: dict
    receipt: SampleReceipt

    @property
    def materialized(self):
        return len(self.receipt)


class _Plan:
    """All projections, approved together before any record is emitted."""

    def __init__(self, selections):
        selections = list(selections)
        if not selections:
            raise ValueError('at least one projection selection is required')
        labels = []
        # object path -> decoded key -> occurrence -> member selections
        occurrences = {}
        # array path -> member selections
        slices = {}
        for selection in selections:
            if not isinstance(selection, (Occurrence, ArraySlice)):
                raise TypeError('selections must be Occurrence or ArraySlice objects')
            if selection.projection not in labels:
                labels.append(selection.projection)
            if isinstance(selection, Occurrence):
                by_key = occurrences.setdefault(selection.path, {})
                by_occ = by_key.setdefault(selection.name, {})
                by_occ.setdefault(selection.occurrence, []).append(selection)
            else:
                slices.setdefault(selection.path, []).append(selection)

        descents = {}
        for target in tuple(occurrences) + tuple(slices):
            frame = descents.setdefault('', set())
            built = ''
            for segment in _pointer_segments(target):
                built = _pointer(built, segment)
                frame.add(segment)
                frame = descents.setdefault(built, set())

        self.labels = tuple(labels)
        self.occurrences = occurrences
        self.slices = slices
        self.descents = descents


class Sample:
    """An approved sampling plan: projections fixed together up front.

    The same plan is applied to every record, in a single structural walk per
    line. A source that can only be consumed once is therefore read exactly
    once while satisfying every projection.
    """

    def __init__(self, selections):
        self._plan = _Plan(selections)

    @property
    def labels(self):
        return self._plan.labels


def _skip_ws(raw, index):
    while index < len(raw) and raw[index] in b' \t\r\n':
        index += 1
    return index


def _skip_string(raw, index):
    # index points at the opening quote
    index += 1
    length = len(raw)
    while index < length:
        char = raw[index]
        if char == 0x5C:  # backslash: the next byte is always escaped
            index += 2
            continue
        if char == 0x22:  # quote
            return index + 1
        index += 1
    raise ValueError('unterminated string')


def _skip_value(raw, index):
    char = raw[index]
    if char == 0x22:
        return _skip_string(raw, index)
    if char in (0x7B, 0x5B):  # '{' or '['
        open_char, close_char = char, 0x7D if char == 0x7B else 0x5D
        depth = 0
        while True:
            char = raw[index]
            if char == 0x22:
                index = _skip_string(raw, index)
                continue
            if char == open_char:
                depth += 1
            elif char == close_char:
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
    end = len(raw)
    while index < end and raw[index] not in b' \t\r\n,]}':
        index += 1
    return index


def _pointer(path, token):
    return f'{path}/{token.translate(_POINTER_ESCAPE)}'


def _pointer_segments(path):
    if not path:
        return ()
    return tuple(
        token.replace('~1', '/').replace('~0', '~') for token in path.split('/')[1:]
    )


class _Walker:
    """Single-pass structural selector over the raw bytes of one valid line."""

    def __init__(self, plan, line, parser):
        self.plan = plan
        self.line = line
        self.parser = parser
        self.outputs = {label: [] for label in plan.labels}
        self.receipt = SampleReceipt()
        self._cache = {}
        self._order = 0
        self._arrays_seen = set()

    def run(self, raw):
        index = _skip_ws(raw, 0)
        self._walk_value(raw, index, '')
        for array_path in self.plan.slices:
            if array_path not in self._arrays_seen:
                raise ProjectionError(
                    f'missing array at {array_path or "/"}',
                    line=self.line,
                    path=array_path,
                )
        return SampleRecord(
            line=self.line,
            values=self.outputs,
            receipt=self.receipt,
        )

    def _materialize(self, raw, start, end, node_key, path, members, occurrence=None):
        materialization = self._cache.get(node_key)
        if materialization is None:
            value = self.parser.parse(raw[start:end], recursive=True)
            _check_int32(value, self.line, path)
            materialization = Materialization(
                order=self._order,
                path=path,
                occurrence=occurrence,
                value=value,
            )
            self._order += 1
            self._cache[node_key] = materialization
            self.receipt.entries.append(materialization)
        for selection in members:
            position = len(self.outputs[selection.projection])
            self.outputs[selection.projection].append(materialization.value)
            materialization.destinations.append(
                Destination(selection.projection, position)
            )

    def _walk_value(self, raw, index, path):
        index = _skip_ws(raw, index)
        char = raw[index]
        if char == 0x7B:
            self._walk_object(raw, index, path)
        elif char == 0x5B:
            self._walk_array(raw, index, path)
        else:
            _skip_value(raw, index)

    def _walk_object(self, raw, index, path):
        occ_demands = self.plan.occurrences.get(path, {})
        wanted_children = self.plan.descents.get(path, set())
        index += 1  # '{'
        counts = {}
        while True:
            index = _skip_ws(raw, index)
            if raw[index] == 0x7D:
                return
            key_start = index
            index = _skip_string(raw, index)
            key_name = _json.loads(raw[key_start:index].decode('utf-8'))
            index = _skip_ws(raw, index)
            if raw[index] != 0x3A:  # ':'
                raise ValueError('expected colon after object key')
            index = _skip_ws(raw, index + 1)
            value_start = index
            value_end = _skip_value(raw, index)
            value_path = _pointer(path, key_name)

            occurrence_groups = occ_demands.get(key_name)
            if occurrence_groups is not None:
                occurrence = counts.get(key_name, 0) + 1
                counts[key_name] = occurrence
                members = occurrence_groups.get(occurrence)
                if members is not None:
                    node_key = ('occ', path, key_name, occurrence)
                    self._materialize(
                        raw, value_start, value_end, node_key, value_path,
                        tuple(members), occurrence=occurrence,
                    )

            if key_name in wanted_children:
                self._walk_value(raw, value_start, value_path)

            index = _skip_ws(raw, value_end)
            if raw[index] == 0x2C:  # ','
                index += 1
                continue
            if raw[index] == 0x7D:  # '}'
                return index + 1
            raise ValueError('expected comma or closing brace in object')

    def _walk_array(self, raw, index, path):
        selections = self.plan.slices.get(path)
        if selections is None:
            return _skip_value(raw, index)
        self._arrays_seen.add(path)
        index_map = {}
        for selection in selections:
            for element_index in range(selection.start, selection.stop):
                index_map.setdefault(element_index, []).append(selection)
        index += 1  # '['
        element_count = 0
        while True:
            index = _skip_ws(raw, index)
            if raw[index] == 0x5D:
                break
            element_start = index
            element_end = _skip_value(raw, index)
            chosen = index_map.get(element_count)
            if chosen is not None:
                self._select_array_element(
                    raw, element_start, element_end, path, element_count, chosen
                )
            element_count += 1
            index = _skip_ws(raw, element_end)
            if raw[index] == 0x2C:
                index += 1
                continue
            if raw[index] == 0x5D:
                break
            raise ValueError('expected comma or closing bracket in array')
        for selection in selections:
            if selection.stop > element_count:
                raise ProjectionError(
                    f'array range [{selection.start}:{selection.stop}] exceeds '
                    f'{element_count} element(s)',
                    line=self.line,
                    path=path,
                )

    def _select_array_element(self, raw, start, end, array_path, element_index, chosen):
        element_path = f'{array_path}/{element_index}'
        by_field = {}
        for selection in chosen:
            by_field.setdefault(selection.field, []).append(selection)
        for field_name, members in by_field.items():
            if not field_name:
                node_key = ('arr', array_path, element_index, '')
                self._materialize(
                    raw, start, end, node_key, element_path, tuple(members)
                )
                continue
            field_start, field_end, field_path = self._find_field(
                raw, start, end, element_path, field_name
            )
            node_key = ('arr', array_path, element_index, field_name)
            self._materialize(
                raw, field_start, field_end, node_key, field_path, tuple(members)
            )

    def _find_field(self, raw, start, end, element_path, field_name):
        index = _skip_ws(raw, start)
        if raw[index] != 0x7B:
            raise ProjectionError(
                'array element is not an object',
                line=self.line,
                path=element_path,
            )
        index += 1
        field_path = _pointer(element_path, field_name)
        while True:
            index = _skip_ws(raw, index)
            if index >= end or raw[index] == 0x7D:
                raise ProjectionError(
                    f'missing field {field_name!r}',
                    line=self.line,
                    path=element_path,
                )
            key_start = index
            index = _skip_string(raw, index)
            key_name = _json.loads(raw[key_start:index].decode('utf-8'))
            index = _skip_ws(raw, index)
            index += 1  # ':'
            index = _skip_ws(raw, index)
            value_start = index
            value_end = _skip_value(raw, index)
            if key_name == field_name:
                return value_start, value_end, field_path
            index = _skip_ws(raw, value_end)
            if raw[index] == 0x2C:
                index += 1


class SampleStream:
    """Iterator and context manager yielding :class:`SampleRecord` objects.

    Record-level errors (invalid syntax or unmet projections) are raised but do
    not close the stream: the source can only be consumed once, so the next
    :meth:`__next__` call resumes with the following line under the same plan.
    """

    def __init__(self, line_iterator, plan, parser, batch_size):
        self._lines = line_iterator
        self._plan = plan
        self._parser = parser
        self._batch_size = batch_size
        self._closed = False
        self._running = False
        self.bytes_read = getattr(line_iterator, 'bytes_read', 0)
        self.lines_seen = 0
        self.records_emitted = 0
        self.materialized_total = 0

    def __iter__(self):
        return self

    def __enter__(self):
        if self._closed:
            raise ValueError('SampleStream is closed')
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    @property
    def closed(self):
        return self._closed

    def __next__(self):
        if self._running:
            raise RuntimeError('SampleStream is already executing')
        if self._closed:
            raise StopIteration
        self._running = True
        try:
            try:
                line_number, line = next(self._lines)
            except StopIteration:
                self._running = False
                self.close()
                raise
            self.lines_seen += 1
            self.bytes_read = getattr(self._lines, 'bytes_read', self.bytes_read)
            if len(line) >= self._batch_size:
                raise ProjectionError(
                    'NDJSON record must be smaller than batch_size',
                    line=line_number,
                )
            try:
                # Full syntax check for the whole line before anything is read.
                self._parser.parse(line)
            except ValueError as exc:
                raise ProjectionError(
                    f'invalid JSON record: {exc}', line=line_number
                ) from exc
            walker = _Walker(self._plan, line_number, self._parser)
            record = walker.run(line)
            self.records_emitted += 1
            self.materialized_total += record.materialized
            return record
        finally:
            self._running = False

    def close(self):
        if self._running:
            raise RuntimeError('Cannot close a SampleStream while it is executing')
        if self._closed:
            return
        self._closed = True
        close = getattr(self._lines, 'close', None)
        if close is not None:
            close()


def _iter_memory_lines(data):
    if isinstance(data, str):
        data = data.encode('utf-8')
    elif isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    elif not isinstance(data, bytes):
        raise TypeError(
            'parse_sample() expects str, bytes, bytearray or memoryview'
        )
    line_number = 0
    start = 3 if data.startswith(b'\xef\xbb\xbf') else 0
    length = len(data)
    while start <= length:
        newline = data.find(b'\n', start)
        if newline < 0:
            line_number += 1
            line = data[start:]
            if line.strip(b' \t\r'):
                yield line_number, line
            return
        line_number += 1
        line = data[start:newline]
        if line.endswith(b'\r'):
            line = line[:-1]
        if line.strip(b' \t\r'):
            yield line_number, line
        start = newline + 1


class _FileLineIterator:
    """Bounded single-pass reader; each physical line is delivered once."""

    def __init__(self, fp, batch_size, owns_file):
        self._fp = fp
        self._batch_size = batch_size
        self._owns_file = owns_file
        self._pending = b''
        self._eof = False
        self._fatal = False
        self._first = True
        self._line_number = 0
        self._buffered = []
        self.bytes_read = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self._fatal:
            raise StopIteration
        while not self._buffered:
            if self._eof:
                raise StopIteration
            chunk = self._fp.read(self._batch_size)
            if not isinstance(chunk, bytes):
                raise TypeError('load_sample() requires a binary file')
            self.bytes_read += len(chunk)
            if not chunk:
                self._eof = True
                data = self._pending
                self._pending = b''
            else:
                data = self._pending + chunk
            boundary = data.rfind(b'\n')
            if boundary < 0:
                self._pending = data
                self._guard_oversized()
                continue
            self._pending = data[boundary + 1:]
            try:
                self._buffer_block(data[:boundary + 1])
                if self._eof:
                    self._buffer_final()
            except ProjectionError:
                self._fatal = True
                self._buffered = []
                raise
        return self._buffered.pop(0)

    def _fatal_error(self, **kwargs):
        self._fatal = True
        self._pending = b''
        self._buffered = []
        return ProjectionError(**kwargs)

    def _guard_oversized(self):
        line = self._pending[3:] if (
            self._first and self._pending.startswith(b'\xef\xbb\xbf')
        ) else self._pending
        if len(line) >= self._batch_size and line.strip(b' \t\r'):
            raise self._fatal_error(
                message='NDJSON record must be smaller than batch_size',
                line=self._line_number + 1,
            )

    def _buffer_block(self, block):
        if self._first:
            if block.startswith(b'\xef\xbb\xbf'):
                block = block[3:]
            self._first = False
        elif block.startswith(b'\xef\xbb\xbf'):
            raise self._fatal_error(
                message='Unexpected UTF-8 BOM inside an NDJSON stream',
                line=self._line_number + 1,
            )
        for raw in block.split(b'\n'):
            if not raw:
                continue
            self._line_number += 1
            line = raw[:-1] if raw.endswith(b'\r') else raw
            if not line.strip(b' \t\r'):
                continue
            if len(line) >= self._batch_size:
                raise self._fatal_error(
                    message='NDJSON record must be smaller than batch_size',
                    line=self._line_number,
                )
            self._buffered.append((self._line_number, line))

    def _buffer_final(self):
        if not self._pending:
            return
        self._line_number += 1
        line = self._pending
        if line.endswith(b'\r'):
            line = line[:-1]
        self._pending = b''
        if not line.strip(b' \t\r'):
            return
        if len(line) >= self._batch_size:
            raise self._fatal_error(
                message='NDJSON record must be smaller than batch_size',
                line=self._line_number,
            )
        self._buffered.append((self._line_number, line))

    def close(self):
        if self._owns_file:
            self._fp.close()


def _validate_batch_size(batch_size):
    if isinstance(batch_size, bool) or not isinstance(batch_size, int):
        raise TypeError('batch_size must be an integer')
    if not 32 <= batch_size <= MAXSIZE_BYTES:
        raise ValueError(f'batch_size must be between 32 and {MAXSIZE_BYTES}')
    return batch_size


def parse_sample(src, sample, *, batch_size=1000000):
    """Sample NDJSON held in memory, yielding :class:`SampleRecord` objects.

    Every line is syntax-checked in full; only projected fragments become
    Python objects.
    """
    if not isinstance(sample, Sample):
        raise TypeError('sample must be a Sample')
    size = _validate_batch_size(batch_size)
    lines = _iter_memory_lines(src)
    stream = SampleStream(lines, sample._plan, Parser(), size)
    if isinstance(src, str):
        stream.bytes_read = len(src.encode('utf-8'))
    else:
        stream.bytes_read = len(src)
    return stream


def load_sample(source, sample, *, batch_size=1000000):
    """Read NDJSON from a path or binary file with bounded single-pass reads.

    A caller-owned binary file is left open when the stream closes; a path is
    opened and closed by the stream itself.
    """
    if not isinstance(sample, Sample):
        raise TypeError('sample must be a Sample')
    size = _validate_batch_size(batch_size)
    owns_file = not hasattr(source, 'read')
    if owns_file:
        fp = open(os.fspath(source), 'rb')
    else:
        if isinstance(source, TextIOBase):
            raise TypeError('load_sample() requires a binary file')
        mode = getattr(source, 'mode', None)
        if isinstance(mode, str) and 'b' not in mode:
            raise TypeError('load_sample() requires a binary file')
        fp = source
    lines = _FileLineIterator(fp, size, owns_file)
    return SampleStream(lines, sample._plan, Parser(), size)
