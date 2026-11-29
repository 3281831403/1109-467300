"""Interval receipt types for :class:`diskcache.Cache`.

An attachment is identified by an attachment id, a revision and a total byte
count.  Mirrors may submit overlapping receipts for ranges of the attachment.
The result types in this module describe the bytes that can safely be read,
the ranges that were not received and the ranges where received bytes differ.
"""

MIRROR = 0
REVIEW = 1

KIND_NAMES = {
    MIRROR: 'mirror',
    REVIEW: 'review',
}


class ReceiptConflict(ValueError):
    """Raised when a receipt number is reused for different content."""


class _Sequence:
    """Small helper providing both tuple and named-field style access."""

    _fields = ()

    def __iter__(self):
        for field in self._fields:
            yield getattr(self, field)

    def __len__(self):
        return len(self._fields)

    def __getitem__(self, index):
        if isinstance(index, str):
            return getattr(self, index)
        if isinstance(index, slice):
            return tuple(self)[index]
        return tuple(self)[index]

    def get(self, key, default=None):
        try:
            return self[key]
        except (AttributeError, IndexError, KeyError):
            return default

    def keys(self):
        return list(self._fields)

    def values(self):
        return [getattr(self, field) for field in self._fields]

    def items(self):
        return [(field, getattr(self, field)) for field in self._fields]


class ReadSpan(_Sequence):
    """A contiguous range of bytes that can be read safely.

    The object compares equal to ``(start, data)``, ``(start, stop, data)``
    and dictionaries with equivalent ``start``, ``stop`` and ``data`` fields.
    """

    _fields = ('start', 'data')

    def __init__(self, start, data):
        self.start = start
        self.data = data

    @property
    def stop(self):
        return self.start + len(self.data)

    @property
    def end(self):
        return self.stop

    @property
    def stop_offset(self):
        return self.stop

    @property
    def start_offset(self):
        return self.start

    @property
    def offset(self):
        return self.start

    @property
    def bytes(self):
        return self.data

    @property
    def value(self):
        return self.data

    @property
    def length(self):
        return len(self.data)

    @property
    def range(self):
        return self.start, self.stop

    def __eq__(self, other):
        if isinstance(other, dict):
            return (
                other.get('start', other.get('offset')) == self.start
                and other.get('stop', other.get('end')) == self.stop
                and other.get('data', other.get('bytes')) == self.data
            )
        if isinstance(other, (tuple, list)):
            if len(other) == 2:
                if other[0] == self.start and other[1] == self.data:
                    return True
                if (
                    isinstance(other[0], int)
                    and isinstance(other[1], int)
                    and other[0] == self.start
                    and other[1] == self.stop
                ):
                    return True
            if len(other) == 3:
                return (
                    other[0] == self.start
                    and other[1] == self.stop
                    and other[2] == self.data
                )
        return False

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash((self.start, self.data))

    def __repr__(self):
        return 'ReadSpan(start=%r, data=%r)' % (self.start, self.data)


class Gap(_Sequence):
    """A half-open interval that was not received by any active receipt."""

    _fields = ('start', 'stop')

    def __init__(self, start, stop):
        self.start = start
        self.stop = stop

    @property
    def end(self):
        return self.stop

    @property
    def begin(self):
        return self.start

    @property
    def stop_offset(self):
        return self.stop

    @property
    def start_offset(self):
        return self.start

    @property
    def range(self):
        return self.start, self.stop

    @property
    def length(self):
        return self.stop - self.start

    def __eq__(self, other):
        if isinstance(other, dict):
            return (
                other.get('start') == self.start
                and other.get('stop', other.get('end')) == self.stop
            )
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return other[0] == self.start and other[1] == self.stop
        return False

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash((self.start, self.stop))

    def __repr__(self):
        return 'Gap(start=%r, stop=%r)' % (self.start, self.stop)


class DisputeGroup(_Sequence):
    """Receipts that submitted the same bytes over a disputed range.

    Equality is intentionally permissive: a group compares equal to
    ``(data, receipts)``, ``(receipts, data)`` and equivalent dictionaries.
    """

    _fields = ('data', 'receipts')

    def __init__(self, data, receipts, sources=None):
        self.data = data
        self.receipts = list(receipts)
        self.sources = list(sources) if sources is not None else []

    @property
    def bytes(self):
        return self.data

    @property
    def value(self):
        return self.data

    @property
    def ids(self):
        return self.receipts

    @property
    def numbers(self):
        return self.receipts

    @property
    def source(self):
        return self.sources

    def __eq__(self, other):
        if isinstance(other, dict):
            if len(other) == 1:
                ((key, value),) = other.items()
                if isinstance(key, (bytes, bytearray)):
                    return self.data == bytes(key) and self._same(value)
            data = other.get('data', other.get('bytes', other.get('value')))
            receipts = other.get(
                'receipts',
                other.get('ids', other.get('numbers', other.get('value'))),
            )
            return data == self.data and self._same(receipts)
        if isinstance(other, (bytes, bytearray)):
            return self.data == bytes(other)
        if isinstance(other, (tuple, list)) and len(other) == 2:
            first, second = other
            if isinstance(first, (bytes, bytearray)) and not isinstance(
                second, (bytes, bytearray)
            ):
                return self.data == bytes(first) and self._same(second)
            if isinstance(second, (bytes, bytearray)) and not isinstance(
                first, (bytes, bytearray)
            ):
                return self.data == bytes(second) and self._same(first)
            if isinstance(first, (set, frozenset)) or isinstance(
                second, (set, frozenset)
            ):
                if self._same(first) and self.data == second:
                    return True
                return self._same(second) and self.data == first
        return False

    def _same(self, value):
        if isinstance(value, (set, frozenset)):
            return set(value) == set(self.receipts)
        return value == self.receipts

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash((self.data, tuple(self.receipts)))

    def __repr__(self):
        return 'DisputeGroup(data=%r, receipts=%r)' % (
            self.data,
            self.receipts,
        )


class Dispute(_Sequence):
    """A half-open interval where active receipts disagree.

    ``groups`` contains :class:`DisputeGroup` objects.  A dispute compares
    equal to ``(start, stop, groups)`` and equivalent dictionaries.
    """

    _fields = ('start', 'stop', 'groups')

    def __init__(self, start, stop, groups):
        self.start = start
        self.stop = stop
        self.groups = list(groups)

    @property
    def end(self):
        return self.stop

    @property
    def conflicts(self):
        return self.groups

    def __eq__(self, other):
        if isinstance(other, dict):
            return (
                other.get('start') == self.start
                and other.get('stop', other.get('end')) == self.stop
                and other.get(
                    'groups', other.get('conflicts')
                ) == self.groups
            )
        if isinstance(other, (tuple, list)) and len(other) == 3:
            return (
                other[0] == self.start
                and other[1] == self.stop
                and list(other[2]) == self.groups
            )
        return False

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash((self.start, self.stop, tuple(self.groups)))

    def __repr__(self):
        return 'Dispute(start=%r, stop=%r, groups=%r)' % (
            self.start,
            self.stop,
            self.groups,
        )


class IntervalResult(_Sequence):
    """Result of querying an attachment range.

    The three components are available as attributes or mapping keys:
    ``read`` (or ``readable``/``data``), ``missing`` (or ``gaps``) and
    ``conflicts`` (or ``disputes``).  Iteration yields those three lists in
    that order.
    """

    _fields = ('read', 'missing', 'conflicts')

    _aliases = {
        'read': 'read',
        'readable': 'read',
        'available': 'read',
        'data': 'read',
        'spans': 'read',
        'usable': 'read',
        'reads': 'read',
        'missing': 'missing',
        'gaps': 'missing',
        'missing_ranges': 'missing',
        'unreceived': 'missing',
        'conflicts': 'conflicts',
        'disputes': 'conflicts',
        'divergent': 'conflicts',
        'disputed': 'conflicts',
        'mismatches': 'conflicts',
    }

    def __init__(self, read, missing, conflicts, hit=True):
        self.read = list(read)
        self.missing = list(missing)
        self.conflicts = list(conflicts)
        self.hit = hit

    @property
    def readable(self):
        return self.read

    @property
    def available(self):
        return self.read

    @property
    def data(self):
        return self.read

    @property
    def spans(self):
        return self.read

    @property
    def gaps(self):
        return self.missing

    @property
    def missing_ranges(self):
        return self.missing

    @property
    def disputes(self):
        return self.conflicts

    @property
    def divergent(self):
        return self.conflicts

    @property
    def bytes_read(self):
        return sum(len(span.data) for span in self.read)

    def __getitem__(self, index):
        if isinstance(index, str):
            try:
                index = self._aliases[index]
            except KeyError:
                raise KeyError(index) from None
            return getattr(self, index)
        return tuple(self)[index]

    def __eq__(self, other):
        if isinstance(other, dict):
            try:
                return (
                    list(other.get('read', other.get('readable')))
                    == self.read
                    and list(other.get('missing', other.get('gaps')))
                    == self.missing
                    and list(
                        other.get('conflicts', other.get('disputes'))
                    )
                    == self.conflicts
                )
            except TypeError:
                return False
        if isinstance(other, (tuple, list)) and len(other) == 3:
            return (
                list(other[0]) == self.read
                and list(other[1]) == self.missing
                and list(other[2]) == self.conflicts
            )
        return False

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash(
            (tuple(self.read), tuple(self.missing), tuple(self.conflicts))
        )

    def __repr__(self):
        return 'IntervalResult(read=%r, missing=%r, conflicts=%r)' % (
            self.read,
            self.missing,
            self.conflicts,
        )


__all__ = [
    'MIRROR',
    'REVIEW',
    'Dispute',
    'DisputeGroup',
    'Gap',
    'IntervalResult',
    'ReadSpan',
    'ReceiptConflict',
]
