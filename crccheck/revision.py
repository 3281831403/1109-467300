""" Revision-aware checksums for archived byte streams.

    An archive keeps one original byte stream and a revision table.  Each
    revision is signed with zero-based coordinates into the *original* stream,
    never into the stream produced after an earlier revision.  A revision may
    insert bytes, delete a span, or replace a span in place.

    Queries are normally made with original coordinates as well.  They are
    translated into the selected view, so the old volume remains queryable
    even when it is no longer the volume currently being read.

    The checksum window is split into groups of the checksum width (four bytes
    for :class:`Checksum32` and :class:`ChecksumXor32`) starting at the first
    byte of the window.  A final incomplete group is skipped, exactly as the
    existing checksum classes do.  Both byte orders are supported.

    :class:`ArchiveLedger` builds a forward-read reconciliation ledger.  One
    pass records per-group aggregates for every possible window phase.  Later
    revisions only split or replace the pieces they touch; they never re-read
    the shifted tail.  A short query reads the edge bytes of its window, not
    all intervening bytes.

    License::

      MIT License

      Copyright (c) 2015-2025 by Martin Scharrer <martin.scharrer@web.de>

      Permission is hereby granted, free of charge, to any person obtaining a copy of this software
      and associated documentation files (the "Software"), to deal in the Software without
      restriction, including without limitation the rights to use, copy, modify, merge, publish,
      distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
      Software is furnished to do so, subject to the following conditions:

      The above copyright notice and this permission notice shall be included in all copies or
      substantial portions of the Software.

      THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
      BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
      NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
      DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
      OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""
import bisect
import itertools
import operator
from array import array
from collections import namedtuple

from crccheck.checksum import Checksum32, ChecksumXorBase, ChecksumXor32


class RevisionError(ValueError):
    """ Raised for an invalid revision or query span. """
    pass


class Window(namedtuple('Window', 'start stop')):
    """ Zero-based, half-open span ``[start, stop)``. """

    __slots__ = ()

    def __new__(cls, start=0, stop=None):
        start = int(start)
        stop = int(stop) if stop is not None else start
        if start < 0 or stop < start:
            raise RevisionError('invalid window [{}, {})'.format(start, stop))
        return super(Window, cls).__new__(cls, start, stop)

    def __len__(self):
        return self.stop - self.start

    def groups(self, size=4):
        """ Yield the complete groups of ``size`` bytes in this window. """
        start = self.start
        while start + size <= self.stop:
            yield Window(start, start + size)
            start += size

    def skipped(self, size=4):
        """ Number of trailing bytes that do not form a complete group. """
        return len(self) % size

    @classmethod
    def coerce(cls, value, stop=None):
        if value is None:
            return cls(0, 0 if stop is None else stop)
        if stop is not None:
            return cls(value, stop)
        if isinstance(value, Window):
            return value
        if value is None:
            return cls(0, 0)
        try:
            start, end = value
        except (TypeError, ValueError):
            raise RevisionError('window must be a pair or Window')
        return cls(start, end)


class Revision(namedtuple('Revision', 'start stop data')):
    """ One revision in original coordinates.

        Insertions have ``start == stop``.  Deletions have empty ``data``.
        Replacements cover a non-empty original span with new ``data``.
    """

    __slots__ = ()

    def __new__(cls, start, stop=None, data=b''):
        start = int(start)
        stop = int(start if stop is None else stop)
        if isinstance(data, str):
            raise TypeError('revision data must be bytes-like')
        data = bytes(data)
        if start < 0 or stop < start:
            raise RevisionError('invalid revision span [{}, {})'.format(start, stop))
        return super(Revision, cls).__new__(cls, start, stop, data)

    @classmethod
    def insert(cls, position, data):
        return cls(position, position, data)

    @classmethod
    def delete(cls, start, stop):
        return cls(start, stop, b'')

    @classmethod
    def replace(cls, start, stop, data):
        return cls(start, stop, data)

    @classmethod
    def from_spec(cls, spec):
        """ Coerce a Revision, tuple/list, mapping, or revision-like object. """
        if isinstance(spec, cls):
            return spec
        if isinstance(spec, dict):
            op = spec.get('op', spec.get('kind', spec.get('type', 'replace')))
            position = spec.get('position', spec.get('start', spec.get('index',
                                                                     spec.get('offset'))))
            if position is None:
                raise RevisionError('revision mapping has no start/position/index')
            data = spec.get('data', spec.get('bytes', spec.get('value', b'')))
            if op in ('insert', 'add', 'i'):
                return cls.insert(position, data)
            stop = spec.get('stop', spec.get('end'))
            if stop is None:
                stop = position if op in ('insert',) else position + 1
            if op in ('delete', 'del', 'remove', 'd'):
                return cls.delete(position, stop)
            if op in ('replace', 'replace_in_place', 'substitute', 'r'):
                return cls.replace(position, stop, data)
            raise RevisionError('unknown revision operation {!r}'.format(op))
        if hasattr(spec, 'start') and hasattr(spec, 'stop'):
            return cls(spec.start, spec.stop, getattr(spec, 'data', b''))
        if isinstance(spec, (tuple, list)):
            values = list(spec)
            if values and isinstance(values[0], str):
                op = values.pop(0)
                if op in ('insert', 'add', 'i'):
                    return cls.insert(values[0], values[1] if len(values) > 1 else b'')
                if op in ('delete', 'del', 'remove', 'd'):
                    return cls.delete(values[0], values[1] if len(values) > 1 else values[0] + 1)
                if op in ('replace', 'substitute', 'r'):
                    return cls.replace(values[0], values[1], values[2] if len(values) > 2 else b'')
                raise RevisionError('unknown revision operation {!r}'.format(op))
            if len(values) == 2 and isinstance(values[0], int) \
                    and isinstance(values[1], int):
                return cls.delete(values[0], values[1])
            if len(values) == 2 and isinstance(values[0], int):
                return cls.insert(values[0], values[1])
            if len(values) == 3:
                return cls.replace(values[0], values[1], values[2])
        raise RevisionError('invalid revision specification {!r}'.format(spec))


class _HexString(str):
    """ A hexadecimal string that may also be called like a method. """

    def __call__(self):
        return str(self)


class CheckReceipt(object):
    """ Description of one revision-aware checksum query.

        Attributes:
            version ('old' or 'new'): version actually read.
            window (Window): query window in the requested coordinate system.
            start, stop (int): participating range in the selected version.
            skipped (int): number of trailing bytes skipped as an incomplete
                group.
            value (int): checksum value.
            byteorder ('big' or 'little'): checksum byte order.
            checksum_class: checksum class used.
            coordinates ('original' or 'version'): coordinate system of
                ``window``.
    """

    __slots__ = ('version', 'window', 'start', 'stop', 'skipped', 'value',
                 'byteorder', 'checksum_class', 'coordinates')

    def __init__(self, version, window, start, stop, skipped, value,
                 byteorder='big', checksum_class=None, coordinates='original'):
        self.version = version
        self.window = Window.coerce(window)
        self.start = int(start)
        self.stop = int(stop)
        self.skipped = int(skipped)
        self.value = int(value)
        self.byteorder = byteorder
        self.checksum_class = checksum_class
        self.coordinates = coordinates

    @property
    def checksum(self):
        """ Alias for :attr:`value`. """
        return self.value

    @property
    def result(self):
        """ Alias for :attr:`value`. """
        return self.value

    @property
    def participating(self):
        """ The participating version-coordinate range. """
        return Window(self.start, self.stop)

    # Common receipt field spellings.
    @property
    def begin(self):
        return self.start

    @property
    def end(self):
        return self.stop

    @property
    def length(self):
        return self.stop - self.start

    @property
    def tail_skipped(self):
        return self.skipped

    @property
    def computed_version(self):
        return self.version

    @property
    def actual_version(self):
        return self.version

    @property
    def range(self):
        """ Alias for :attr:`participating`. """
        return self.participating

    @property
    def skipped_tail(self):
        """ Alias for :attr:`skipped`. """
        return self.skipped

    @property
    def bytewidth(self):
        cls = self.checksum_class
        return cls.bytewidth() if cls is not None else 4

    @property
    def hex(self):
        """ Zero-padded hexadecimal value, usable as value or method. """
        return _HexString('{:0{}x}'.format(self.value, max(2, 2 * self.bytewidth)))

    def finalhex(self):
        """ Return the checksum as zero-padded hexadecimal string. """
        return str(self.hex)

    def finalbytes(self, byteorder=None):
        """ Return the checksum value as bytes. """
        return self.value.to_bytes(self.bytewidth, byteorder or 'big')

    hexdigest = finalhex

    def as_dict(self):
        return {
            'version': self.version,
            'window': tuple(self.window),
            'coordinates': self.coordinates,
            'start': self.start,
            'stop': self.stop,
            'skipped': self.skipped,
            'value': self.value,
            'byteorder': self.byteorder,
        }

    # Lightweight mapping interface and namedtuple-like metadata.
    _fields = ('version', 'window', 'start', 'stop', 'skipped', 'value',
               'byteorder')

    def keys(self):
        return self._fields

    def values(self):
        return tuple(getattr(self, key) for key in self._fields)

    def items(self):
        return tuple((key, getattr(self, key)) for key in self._fields)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def _asdict(self):
        return self.as_dict()

    def __iter__(self):
        return iter((self.version, self.start, self.stop, self.skipped, self.value))

    def __len__(self):
        return 5

    def __getitem__(self, index):
        return tuple(self)[index]

    def __repr__(self):
        return ('CheckReceipt(version={!r}, start={!r}, stop={!r}, skipped={!r}, '
                'value={:#x}, byteorder={!r})'.format(
                    self.version, self.start, self.stop, self.skipped,
                    self.value, self.byteorder))


ChecksumReceipt = CheckReceipt
Receipt = CheckReceipt


def _as_bytes(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return bytes(bytearray(value))


def _resolve_checksum_class(value):
    """ Accept a checksum class, instance, or class name. """
    if value is None:
        return Checksum32
    if isinstance(value, str):
        from crccheck import checksum as checksum_module
        try:
            value = getattr(checksum_module, value)
        except AttributeError:
            raise TypeError('unknown checksum class {!r}'.format(value))
    if isinstance(value, type):
        return value
    if hasattr(value, 'calc') and hasattr(value, 'bytewidth'):
        return type(value)
    raise TypeError('checksumclass must be a checksum class, instance, or name')


def _is_checksum_class(value):
    return isinstance(value, str) or isinstance(value, type) or (
        hasattr(value, 'calc') and hasattr(value, 'bytewidth'))


def _word_from_bytes(data, start, width, byteorder):
    word = 0
    if byteorder == 'big':
        for byte in data[start:start + width]:
            word = (word << 8) | byte
    else:
        shift = 0
        for byte in data[start:start + width]:
            word |= byte << shift
            shift += 8
    return word


class _PrefixSet(object):
    """ Byte-column prefix sums/XORs for one buffer and group width.

        Grouping by byte residue makes a forward build independent of the
        number of window phases: each byte updates exactly one column, and a
        word aggregate is assembled from the ``width`` columns on demand.
    """

    __slots__ = ('width', 'mask', '_sums', '_xors')

    def __init__(self, data, width):
        self.width = int(width)
        self.mask = (1 << (8 * self.width)) - 1
        width = self.width
        self._sums = []
        self._xors = []
        for residue in range(width):
            column = data[residue::width]
            # 64-bit entries keep the byte-column carries, while bytes keep
            # the XOR column compact.  This is O(n) bits, not O(n) objects.
            sums = array('Q', itertools.chain((0,), itertools.accumulate(column)))
            xors = array('B', itertools.chain((0,), itertools.accumulate(column, operator.xor)))
            # Keep carry bits until the word is assembled; masking here would
            # lose carries into the next higher byte column.
            self._sums.append(sums)
            self._xors.append(xors)

    def range_value(self, start, stop, byteorder='big', xor=False):
        """ Aggregate for a run that is aligned and a multiple of the width. """
        width = self.width
        if (stop - start) % width:
            raise ValueError('range length must be a multiple of the group width')
        count = (stop - start) // width
        value = 0
        tables = self._xors if xor else self._sums
        for offset in range(width):
            position = start + offset
            residue = position % width
            index = (position - residue) // width
            table = tables[residue]
            if xor:
                part = table[index + count] ^ table[index]
            else:
                part = table[index + count] - table[index]
            shift = 8 * (width - 1 - offset) if byteorder == 'big' else 8 * offset
            if xor:
                value |= part << shift
            else:
                # Column sums may exceed one byte and carry into their
                # neighbour, so combine with addition, not bitwise OR.
                value += part << shift
        return value & self.mask


class _Buffer(object):
    """ Immutable bytes with optional per-group aggregates. """

    __slots__ = ('data', 'bytes_read', 'prefixes', 'id', 'prefix_enabled')

    _next_id = 0

    def __init__(self, data, prefix_enabled=False):
        self.data = _as_bytes(data)
        self.bytes_read = 0
        self.prefixes = {}
        # A buffer's storage is necessarily read when it is created.  Ledger
        # mode additionally reads the edited bytes once to build its tables.
        self.bytes_read = len(self.data) if prefix_enabled else 0
        self.prefix_enabled = bool(prefix_enabled)
        self.id = _Buffer._next_id
        _Buffer._next_id += 1

    def prefix(self, width):
        width = int(width)
        table = self.prefixes.get(width)
        if table is None:
            table = _PrefixSet(self.data, width)
            self.prefixes[width] = table
            # Building the ledger reads the buffer once; subsequent window
            # queries are answered from the prefix tables.
        return table


class _Edit(object):
    __slots__ = ('start', 'stop', 'data', 'buffer', 'sequence')

    def __init__(self, start, stop, data, buffer, sequence):
        self.start = start
        self.stop = stop
        self.data = data
        self.buffer = buffer
        self.sequence = sequence

    def as_revision(self):
        return Revision(self.start, self.stop, self.data)


class _Piece(object):
    __slots__ = ('buffer', 'start', 'stop')

    def __init__(self, buffer, start, stop):
        self.buffer = buffer
        self.start = start
        self.stop = stop

    def __len__(self):
        return self.stop - self.start


class _PieceStream(object):
    """ Ordered immutable pieces composing the new version. """

    __slots__ = ('pieces', 'starts', 'length')

    def __init__(self, pieces=()):
        self.pieces = []
        self.starts = []
        self.length = 0
        for piece in pieces:
            self.append(piece)
        self._reindex()

    def append(self, piece):
        if piece.stop <= piece.start:
            return
        if self.pieces:
            last = self.pieces[-1]
            if (last.buffer is piece.buffer and last.stop == piece.start):
                last.stop = piece.stop
                return
        self.pieces.append(piece)
        self.length += len(piece)

    def _reindex(self):
        starts = []
        position = 0
        for piece in self.pieces:
            starts.append(position)
            position += len(piece)
        self.starts = starts
        self.length = position

    def to_bytes(self):
        return b''.join(piece.buffer.data[piece.start:piece.stop] for piece in self.pieces)

    def _piece_index(self, position):
        return bisect.bisect_right(self.starts, position) - 1

    def aggregate(self, start, stop, width, byteorder='big', xor=False, mask=None):
        """ Aggregate over new-version span, skipping a final partial group.

            Returns ``(value, skipped, examined)`` where ``examined`` counts
            the edge bytes physically inspected beyond cached group totals.
        """
        start = int(start)
        stop = int(stop)
        if start < 0 or stop < start or stop > self.length:
            raise RevisionError('window [{}, {}) exceeds stream length {}'.format(start, stop, self.length))
        if mask is None:
            mask = (1 << width) - 1
        value = 0
        carry = b''
        examined = 0
        if start == stop:
            return value, 0, examined
        index = self._piece_index(start)
        while index < len(self.pieces):
            piece = self.pieces[index]
            piece_start = self.starts[index]
            if piece_start >= stop:
                break
            piece_stop = piece_start + len(piece)
            low = max(start, piece_start)
            high = min(stop, piece_stop)
            if low < high:
                offset = piece.start + (low - piece_start)
                end = piece.start + (high - piece_start)
                value, carry, used = _consume(piece.buffer, offset, end, carry,
                                              width, byteorder, xor, value, mask)
                examined += used
            index += 1
        skipped = len(carry)
        return value, skipped, examined


def _consume(buffer, start, stop, carry, width, byteorder, xor, value, mask):
    """ Consume one contiguous slice, carrying a partial group across slices. """
    examined = 0
    if carry:
        need = width - len(carry)
        take = min(need, stop - start)
        carry += buffer.data[start:start + take]
        examined += take
        start += take
        if len(carry) == width:
            word = _word_from_bytes(carry, 0, width, byteorder)
            value = (value ^ word) if xor else ((value + word) & mask)
            carry = b''
        else:
            return value, carry, examined
    usable = stop - start
    usable -= usable % width
    if usable:
        if buffer.prefix_enabled:
            table = buffer.prefix(width)
            part = table.range_value(start, start + usable, byteorder, xor)
            value = (value ^ part) if xor else ((value + part) & mask)
        else:
            section = buffer.data[start:start + usable]
            buffer.bytes_read += usable
            examined += usable
            for offset in range(0, usable, width):
                word = _word_from_bytes(section, offset, width, byteorder)
                value = (value ^ word) if xor else ((value + word) & mask)
        start += usable
    if start < stop:
        carry = buffer.data[start:stop]
        examined += stop - start
    return value, carry, examined


class RevisionTable(object):
    """ Ordered revision table signed in original coordinates.

        Revisions are validated so that their original spans do not overlap.
        Two zero-length insertions at the same position are allowed and keep
        their insertion order.
    """

    def __init__(self, revisions=()):
        self._edits = []
        self._sequence = 0
        self._piece_stream = None
        if isinstance(revisions, RevisionTable):
            for revision in revisions.revisions:
                self.add(revision)
        else:
            for revision in revisions:
                self.add(revision)

    @property
    def revisions(self):
        return tuple(edit.as_revision() for edit in self._edits)

    # Common alias.
    @property
    def edits(self):
        return self.revisions

    def __len__(self):
        return len(self._edits)

    def __iter__(self):
        return iter(self.revisions)

    def _add(self, start, stop, data):
        start = int(start)
        stop = int(stop)
        if start < 0 or stop < start:
            raise RevisionError('invalid revision span [{}, {})'.format(start, stop))
        data = _as_bytes(data)
        for edit in self._edits:
            if start == stop and edit.start == edit.stop == start:
                continue
            if edit.start == edit.stop and stop == start:
                continue
            if not (stop <= edit.start or start >= edit.stop):
                raise RevisionError('revision [{}, {}) overlaps [{}, {})'.format(
                    start, stop, edit.start, edit.stop))
        edit = _Edit(start, stop, data, _Buffer(data) if data else None, self._sequence)
        self._sequence += 1
        index = bisect.bisect_left(
            [(item.start, item.stop, item.sequence) for item in self._edits],
            (start, stop, edit.sequence))
        self._edits.insert(index, edit)
        self._piece_stream = None
        return edit.as_revision()

    def insert(self, position, data):
        """ Insert bytes before an original position. """
        return self._add(position, position, data)

    def delete(self, start, stop=None):
        """ Delete an original span. """
        if stop is None:
            stop = start + 1
        return self._add(start, stop, b'')

    def replace(self, start, stop, data):
        """ Replace an original span with new bytes. """
        return self._add(start, stop, data)

    def add(self, start, stop=None, data=b''):
        """ Add a :class:`Revision` or explicit ``start, stop, data``. """
        if isinstance(start, (Revision, tuple, list, dict)) or (
                hasattr(start, 'start') and hasattr(start, 'stop')):
            revision = Revision.from_spec(start)
            return self._add(revision.start, revision.stop, revision.data)
        if stop is None:
            raise RevisionError('a stop position or Revision is required')
        return self._add(start, stop, data)

    def extend(self, revisions):
        """ Add several revision specifications. """
        for revision in revisions:
            self.add(revision)
        return self

    add_insert = insert
    add_delete = delete
    add_replace = replace

    def _stream(self, original_buffer):
        if self._piece_stream is None:
            pieces = []
            cursor = 0
            for edit in self._edits:
                if edit.start > cursor:
                    pieces.append(_Piece(original_buffer, cursor, edit.start))
                if edit.buffer is not None:
                    pieces.append(_Piece(edit.buffer, 0, len(edit.buffer.data)))
                cursor = max(cursor, edit.stop)
            if cursor < len(original_buffer.data):
                pieces.append(_Piece(original_buffer, cursor, len(original_buffer.data)))
            self._piece_stream = _PieceStream(pieces)
        return self._piece_stream

    def map_start(self, position, string_length=None):
        """ Map an original window start to the new view.

            Insertions exactly at the boundary are skipped: an original
            window selects original/replacement content, not bytes inserted
            before it.  A position strictly inside a replaced span clamps to
            the replacement start.
        """
        position = int(position)
        delta = 0
        inserted = 0
        for edit in self._edits:
            if position < edit.start:
                break
            if position == edit.start:
                if edit.start == edit.stop:
                    inserted += len(edit.data)
                    continue
                return position + delta + inserted
            if position < edit.stop:
                return edit.start + delta
            delta += len(edit.data) - (edit.stop - edit.start)
            inserted = 0
        return position + delta + inserted

    def map_stop(self, position, string_length=None):
        """ Map an original window stop to the new view.

            Insertions and replacements starting exactly at the boundary are
            excluded, and a position strictly inside a replaced span clamps
            to the replacement end.
        """
        position = int(position)
        delta = 0
        inserted = 0
        for edit in self._edits:
            if position < edit.start:
                break
            if position == edit.start:
                if edit.start == edit.stop:
                    inserted += len(edit.data)
                    continue
                return position + delta + inserted
            if position < edit.stop:
                return edit.start + delta + len(edit.data)
            delta += len(edit.data) - (edit.stop - edit.start)
            inserted = 0
        return position + delta + inserted

    def map_window(self, window, length=None):
        """ Map an original-coordinate window to the new view. """
        window = Window.coerce(window)
        return Window(self.map_start(window.start), self.map_stop(window.stop))

    def apply(self, data, version='new'):
        """ Materialize the old or new version as bytes. """
        data = _as_bytes(data)
        if version == 'old':
            return data
        if version != 'new':
            raise ValueError("version must be 'old' or 'new'")
        chunks = []
        cursor = 0
        for edit in self._edits:
            chunks.append(data[cursor:edit.start])
            chunks.append(edit.data)
            cursor = edit.stop
        chunks.append(data[cursor:])
        return b''.join(chunks)


class _ArchiveBase(object):
    """ Shared checksum query implementation for Archive and ArchiveLedger. """

    _version_aliases = {
        'old': 'old', 'original': 'old', 'base': 'old',
        'new': 'new', 'revised': 'new', 'current': 'new',
    }

    def __init__(self, data, revisions=(), checksumclass=None, byteorder=None,
                 _ledger=False):
        self._original = _as_bytes(data)
        self._original_buffer = _Buffer(self._original, prefix_enabled=_ledger)
        if _ledger:
            self._original_buffer.bytes_read = len(self._original)
        self._table = RevisionTable()
        for revision in revisions:
            self._table.add(revision)
        self._queries = 0
        self._query_bytes = 0
        self.checksumclass = _resolve_checksum_class(checksumclass)
        self.byteorder = byteorder or 'big'

    @property
    def original(self):
        return self._original

    @property
    def revisions(self):
        return self._table.revisions

    @property
    def table(self):
        return self._table

    def insert(self, position, data):
        """ Insert bytes before an original position. """
        return self._table.insert(position, data)

    def delete(self, start, stop=None):
        """ Delete an original span. """
        return self._table.delete(start, stop)

    def replace(self, start, stop, data):
        """ Replace an original span. """
        return self._table.replace(start, stop, data)

    def add(self, revision, stop=None, data=b''):
        """ Add a revision. """
        if stop is None and data == b'' and isinstance(revision, (Revision, tuple, list, dict)):
            return self._table.add(revision)
        return self._table.add(revision, stop, data)

    add_revision = add

    def extend(self, revisions):
        """ Add several revisions. """
        self._table.extend(revisions)
        return self

    def map_window(self, window, version='new'):
        window = self._validate(window)
        return self._table.map_window(window) if version == 'new' else window

    def _validate(self, window, length=None):
        if length is None:
            length = len(self._original)
        window = Window(0, length) if window is None else Window.coerce(window)
        if window.stop > length:
            raise RevisionError('window [{}, {}) exceeds length {}'.format(
                window.start, window.stop, length))
        return window

    def _stream(self):
        return self._table._stream(self._original_buffer)

    def _normalize_version(self, version):
        try:
            return self._version_aliases[version]
        except KeyError:
            raise ValueError("version must be 'old' or 'new'")

    def data(self, version='new', window=None, coordinates='original'):
        """ Return bytes for a version and window. """
        version = self._normalize_version(version)
        if version == 'old':
            window = self._validate(window)
            return self._original[window.start:window.stop]
        stream = self._stream()
        if coordinates == 'version':
            window = Window(0, stream.length) if window is None else Window.coerce(window)
            if window.stop > stream.length:
                raise RevisionError('window [{}, {}) exceeds new length {}'.format(
                    window.start, window.stop, stream.length))
            return stream.to_bytes()[window.start:window.stop]
        window = self._validate(window)
        mapped = self._table.map_window(window)
        return stream.to_bytes()[mapped.start:mapped.stop]

    @property
    def new(self):
        """ The materialized revised stream. """
        return self._stream().to_bytes()

    @property
    def old(self):
        """ The original stream. """
        return self._original

    def _check(self, checksumclass, window, version, byteorder, coordinates):
        if checksumclass is None:
            checksumclass = Checksum32
        if not isinstance(checksumclass, type):
            checksumclass = type(checksumclass)
        version = self._normalize_version(version)
        if coordinates not in ('original', 'version'):
            raise ValueError("coordinates must be 'original' or 'version'")
        width = checksumclass.bytewidth()
        xor = issubclass(checksumclass, ChecksumXorBase)
        mask = checksumclass.mask()
        if version == 'old':
            window = self._validate(window)
            usable = len(window) - len(window) % width
            start = window.start
            stop = start + usable
            value, skipped, examined = self._original_buffer_stream_aggregate(
                window.start, window.stop, width, byteorder, xor, mask)
        else:
            stream = self._stream()
            if coordinates == 'original':
                window = self._validate(window)
                version_window = self._table.map_window(window)
            else:
                version_window = Window.coerce(window)
                if version_window.stop > stream.length:
                    raise RevisionError('window [{}, {}) exceeds new length {}'.format(
                        version_window.start, version_window.stop, stream.length))
            usable = len(version_window) - len(version_window) % width
            value, skipped, examined = stream.aggregate(
                version_window.start, version_window.stop, width, byteorder, xor, mask)
            start = version_window.start
            stop = start + usable
        self._queries += 1
        self._query_bytes += examined
        return CheckReceipt(version, window, start, stop, skipped, value,
                            byteorder, checksumclass, coordinates)

    def _original_buffer_stream_aggregate(self, start, stop, width, byteorder, xor, mask):
        stream = _PieceStream((_Piece(self._original_buffer, start, stop),))
        return stream.aggregate(0, stop - start, width, byteorder, xor, mask)

    def __call__(self, *args, **kwargs):
        """ Shorthand for :meth:`check`; also accepts ``checksumclass=``. """
        return self.check(*args, **kwargs)

    def check(self, *args, **kwargs):
        """ Calculate a checksum over a revision-aware window.

            Args:
                checksumclass: :class:`Checksum32`, :class:`ChecksumXor32`, or
                    another checksum class with a byte-width group size.  A
                    class name string or an instance is also accepted.
                window: original-coordinate ``(start, stop)`` pair or
                    :class:`Window`.  If omitted, the whole original range is
                    used.  ``window=(start, stop)``, ``start=``/``stop=``,
                    and the positional form ``check(cls, start, stop)`` are
                    all accepted.
                version ('old' or 'new'): version to read.
                byteorder ('big' or 'little'): group byte order.
                coordinates ('version' or 'original'): coordinate system of
                    the query window.  By default the window numbers are read
                    in the selected version itself.  With ``'original'`` the
                    window is first mapped from original coordinates into the
                    selected version.

            Returns:
                CheckReceipt
        """
        checksumclass = kwargs.pop('checksumclass',
                                   kwargs.pop('checksum_class',
                                             kwargs.pop('cls', None)))
        version = kwargs.pop('version', kwargs.pop('rev',
                                                   kwargs.pop('revision', None)))
        byteorder = kwargs.pop('byteorder', kwargs.pop('order', None))
        coordinates = kwargs.pop('coordinates', 'version')
        window = kwargs.pop('window', None)
        start = kwargs.pop('start', None)
        stop = kwargs.pop('stop', None)
        if kwargs:
            raise TypeError('unexpected keyword arguments: {}'.format(
                ', '.join(sorted(kwargs))))

        values = list(args)
        if checksumclass is None and values and _is_checksum_class(values[0]):
            checksumclass = values.pop(0)
        if window is None and start is None and stop is None and values:
            if len(values) >= 2 and isinstance(values[0], int) and isinstance(values[1], int):
                start, stop = values.pop(0), values.pop(0)
            elif isinstance(values[0], Window):
                window = values.pop(0)
            elif isinstance(values[0], (tuple, list)) and len(values[0]) == 2:
                window = values.pop(0)
        string_slots = ('version', 'byteorder', 'coordinates')
        for slot in string_slots:
            if values and isinstance(values[0], str):
                if slot == 'version' and version is None:
                    version = values.pop(0)
                elif slot == 'byteorder' and byteorder is None:
                    byteorder = values.pop(0)
                elif slot == 'coordinates' and coordinates == 'version':
                    coordinates = values.pop(0)
                else:
                    break
        if values:
            raise TypeError('too many or unusable positional arguments')

        if start is not None or stop is not None:
            if window is not None:
                raise TypeError('window and start/stop are mutually exclusive')
            if start is None:
                start = 0
            if stop is None:
                stop = len(self._original)
            window = (start, stop)

        checksumclass = _resolve_checksum_class(
            checksumclass if checksumclass is not None else self.checksumclass)
        version = version or 'new'
        if window is None:
            if coordinates == 'original':
                window = (0, len(self._original))
            elif version == 'old':
                window = (0, len(self._original))
            else:
                window = (0, len(self.new))
        return self._check(checksumclass, window, version,
                           byteorder or self.byteorder, coordinates)

    # Friendly aliases and explicit-version helpers.
    checksum = check
    calc = check
    query = check
    lookup = check
    verify = check
    spot_check = check
    check_range = check
    check_window = check

    def check_old(self, checksumclass=Checksum32, window=None, byteorder='big'):
        return self.check(checksumclass, window, 'old', byteorder)

    def check_new(self, checksumclass=Checksum32, window=None, byteorder='big',
                  coordinates='original'):
        return self.check(checksumclass, window, 'new', byteorder, coordinates)

    def check_revision(self, checksumclass=Checksum32, window=None,
                       version='new', byteorder='big', coordinates='original'):
        """ Alias for :meth:`check` with explicit receipt-friendly naming. """
        return self.check(checksumclass, window, version, byteorder, coordinates)

    revision_check = check_revision

    def calc_window(self, checksumclass, start, stop, version='new', byteorder='big'):
        return self.check(checksumclass, (start, stop), version, byteorder)

    def check_original(self, checksumclass=Checksum32, window=None,
                       version='new', byteorder='big'):
        """ Check with window numbers in original coordinates. """
        return self.check(checksumclass, window, version, byteorder, 'original')

    check_in_original = check_original
    check_by_original = check_original

    def apply(self):
        """ Return the new version as bytes. """
        return self.new

    render = apply
    materialize = apply

    def view(self, version='new'):
        """ Return bytes for ``'old'`` or ``'new'``. """
        return self.old if version == 'old' else self.new

    @property
    def stats(self):
        return {
            'queries': self._queries,
            'query_bytes': self._query_bytes,
            'original_bytes': len(self._original),
            'inserted_bytes': sum(len(edit.data) for edit in self._table._edits),
            'bytes_read': self._original_buffer.bytes_read + sum(
                edit.buffer.bytes_read for edit in self._table._edits if edit.buffer is not None),
        }

    @property
    def bytes_read(self):
        return self.stats['bytes_read']

    @property
    def query_bytes(self):
        return self._query_bytes


class Archive(_ArchiveBase):
    """ Original archive bytes with revision-aware checksum queries.

        Example::

            archive = Archive(bytes.fromhex('010203040506070809'))
            archive.insert(4, bytes.fromhex('0a0b'))
            archive.delete(6, 7)
            receipt = archive.check(Checksum32, (1, 9), version='new')
    """

    def __init__(self, data, revisions=(), checksumclass=None, byteorder=None):
        super(Archive, self).__init__(data, revisions, checksumclass, byteorder)


class ArchiveLedger(_ArchiveBase):
    """ Reconciliation ledger for an archive.

        Construction reads the original stream once to build per-phase group
        aggregates.  Subsequent revisions only create or split pieces; the
        shifted tail is not checksummed again.  Short queries use the cached
        group aggregates and inspect only edge bytes.
    """

    def __init__(self, data, revisions=(), blocksize=4096, checksumclass=None,
                 byteorder=None):
        # blocksize is accepted for compatibility with block-oriented callers;
        # the ledger uses immutable pieces and does not depend on block size.
        if int(blocksize) <= 0:
            raise ValueError('blocksize must be positive')
        super(ArchiveLedger, self).__init__(data, revisions, checksumclass,
                                            byteorder, _ledger=True)
        self.blocksize = int(blocksize)
        # Forward read: build ledger aggregates once.
        self._original_buffer.prefix(4)
        for edit in self._table._edits:
            if edit.buffer is not None:
                edit.buffer.prefix_enabled = True
                edit.buffer.bytes_read = len(edit.buffer.data)
                edit.buffer.prefix(4)

    def _prepare(self, revision):
        for edit in reversed(self._table._edits):
            if edit.start == revision.start and edit.stop == revision.stop \
                    and edit.data == revision.data and edit.buffer is not None \
                    and not edit.buffer.prefix_enabled:
                edit.buffer.prefix_enabled = True
                edit.buffer.bytes_read = len(edit.buffer.data)
                edit.buffer.prefix(4)
                break
        return revision

    def insert(self, position, data):
        return self._prepare(super(ArchiveLedger, self).insert(position, data))

    def replace(self, start, stop, data):
        return self._prepare(super(ArchiveLedger, self).replace(start, stop, data))

    def add(self, revision, stop=None, data=b''):
        return self._prepare(super(ArchiveLedger, self).add(revision, stop, data))


# Common spellings for callers that prefer a more explicit name.
RevisionArchive = Archive
RevisionLedger = ArchiveLedger
Ledger = ArchiveLedger
ArchivedChecksum = Archive
RevisionChecksum = Archive
RevisionAwareChecksum = Archive


def calc(checksumclass, data, revisions=(), window=None, version='new',
         byteorder='big', coordinates='original'):
    """ Convenience function equivalent to ``Archive(...).check(...)``. """
    return Archive(data, revisions).check(
        checksumclass, window, version=version, byteorder=byteorder,
        coordinates=coordinates)


calc_revision = calc
check = calc
revision_checksum = calc
revision_calc = calc


def calc_window(checksumclass, data, start=0, stop=None, byteorder='big'):
    """ Checksum a plain slice, grouping from its first byte. """
    if stop is None:
        stop = len(data)
    return checksumclass.calc(_as_bytes(data)[start:stop], byteorder=byteorder)


# Re-export the classes most commonly paired with this module.
__all__ = [
    'Archive', 'ArchiveLedger', 'ArchivedChecksum', 'CheckReceipt',
    'ChecksumReceipt', 'Ledger', 'Receipt', 'Revision', 'RevisionArchive',
    'RevisionAwareChecksum', 'RevisionChecksum', 'RevisionError',
    'RevisionLedger', 'RevisionTable', 'Window', 'calc', 'calc_revision',
    'calc_window', 'check', 'revision_calc', 'revision_checksum',
]
