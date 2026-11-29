"""Recoverable paged delivery on top of an ordered merge.

:func:`toolz.merge_sorted` turns several sorted shards into one sorted
iterator.  This module adds the machinery needed to feed the merged stream
into a warehouse one fixed-size page at a time, with several pages handled
in flight and pages redelivered after a process restart.

The merge keeps every copy of a duplicated key: a :class:`MergedRecord`
carries the content once together with the ``(shard name, row number)`` of
every copy.  Recovery information contains positions and page numbers only,
never record contents, so its size is bounded by the in-flight window
instead of the total number of records.

Typical use::

    delivery = PageDelivery(sources, page_size=100, max_in_flight=3,
                            key=lambda row: (row[0], row[1]))
    while True:
        page = delivery.next_page()
        if page is None:
            if delivery.is_exhausted:
                break
            wait_for_an_acknowledgement()
            continue
        persist(delivery.get_state())       # before handing the page out
        submit(page)                         # content plus its receipt

After a restart, rebuild the delivery with the persisted state and the
receipts that actually landed; unacknowledged pages are redelivered first,
under their original page numbers, before any new page is produced.
"""
import heapq
from itertools import islice


__all__ = ('Source', 'MergedRecord', 'Checkpoint', 'DeliveryState',
           'Page', 'PageDelivery')


class Source:
    """A sorted shard that can be reopened at a stored position.

    Parameters
    ----------
    name : str
        Label of the shard; it is attached to every copy coming from it.
    rows : iterable
        Records sorted by the merge key.  Rows are numbered from zero in
        iteration order; row numbers stay fixed for the life of the shard.
    open_at : callable, optional
        ``open_at(position)`` returns an iterator over the rows at and
        after ``position`` without touching earlier rows.  It is used after
        a restart, where rows belonging to acknowledged pages may have
        been cleaned and must not be read.  It defaults to skipping
        ``position`` rows of a re-iterable ``rows`` object.
    """

    __slots__ = ('name', 'rows', 'open_at')

    def __init__(self, name, rows, open_at=None):
        self.name = name
        self.rows = rows
        self.open_at = open_at

    def reopen(self, position):
        if self.open_at is not None:
            return iter(self.open_at(position))
        if position <= 0:
            return iter(self.rows)
        return islice(self.rows, position, None)


class MergedRecord:
    """A unique record of the merged stream with all of its copies.

    Attributes
    ----------
    key : object
        Sort key of the record.
    value : object
        Content of the record.  Copies of the same key are assumed equal.
    copies : tuple of (str, int)
        ``(shard name, original row number)`` of every copy, sorted by
        shard name.  Row numbers are 0-based and fixed.
    """

    __slots__ = ('key', 'value', 'copies')

    def __init__(self, key, value, copies):
        self.key = key
        self.value = value
        self.copies = tuple(copies)

    def __eq__(self, other):
        if not isinstance(other, MergedRecord):
            return NotImplemented
        return (self.key == other.key and self.value == other.value
                and self.copies == other.copies)

    def __repr__(self):
        return ('MergedRecord(key={!r}, value={!r}, copies={!r})'
                .format(self.key, self.value, self.copies))


class Checkpoint:
    """Position information needed to rebuild one page.

    Attributes
    ----------
    number : int
        1-based page number inside the batch.
    start : dict
        ``shard name -> row count`` immediately before the page.
    end : dict
        ``shard name -> row count`` immediately after the page.
    """

    __slots__ = ('number', 'start', 'end')

    def __init__(self, number, start, end):
        self.number = number
        self.start = dict(start)
        self.end = dict(end)

    def to_dict(self):
        return {'number': self.number,
                'start': dict(self.start),
                'end': dict(self.end)}

    @classmethod
    def from_dict(cls, data):
        return cls(data['number'], data['start'], data['end'])

    def __eq__(self, other):
        if not isinstance(other, Checkpoint):
            return NotImplemented
        return (self.number == other.number
                and self.start == other.start
                and self.end == other.end)

    def __repr__(self):
        return ('Checkpoint(number={!r}, start={!r}, end={!r})'
                .format(self.number, self.start, self.end))


class DeliveryState:
    """Serializable recovery information of a :class:`PageDelivery`.

    The state holds page numbers, per-shard positions and acknowledgement
    status only.  It never contains record contents and does not grow with
    the size of the merged stream.

    Attributes
    ----------
    next_number : int
        Number of the next page to deliver for the first time.
    high_water : dict
        Furthest ``shard name -> row count`` reached so far.
    checkpoints : dict
        ``page number -> Checkpoint`` of every page not acknowledged yet.
    acknowledged : tuple
        Page numbers confirmed but still inside the in-flight window.
    """

    __slots__ = ('next_number', 'high_water', 'checkpoints',
                 'acknowledged')

    def __init__(self, next_number, high_water, checkpoints,
                 acknowledged):
        self.next_number = next_number
        self.high_water = dict(high_water)
        self.checkpoints = dict(checkpoints)
        self.acknowledged = tuple(sorted(acknowledged))

    def __eq__(self, other):
        if not isinstance(other, DeliveryState):
            return NotImplemented
        return (self.next_number == other.next_number
                and self.high_water == other.high_water
                and self.checkpoints == other.checkpoints
                and self.acknowledged == other.acknowledged)

    def to_dict(self):
        return {
            'next_number': self.next_number,
            'high_water': dict(self.high_water),
            'checkpoints': [checkpoint.to_dict() for checkpoint
                            in self.checkpoints.values()],
            'acknowledged': list(self.acknowledged),
        }

    @classmethod
    def from_dict(cls, data):
        checkpoints = {item['number']: Checkpoint.from_dict(item)
                       for item in data['checkpoints']}
        return cls(data['next_number'], data['high_water'],
                   checkpoints, data['acknowledged'])


class Page:
    """One page of the merged stream.

    Attributes
    ----------
    number : int
        Stable 1-based page number; a redelivery keeps the original number.
    records : tuple of MergedRecord
        Page content; a redelivery carries the same records in the same
        order with the same copy sources.
    checkpoint : Checkpoint
        Position information to persist before processing the page.
    """

    __slots__ = ('number', 'records', 'checkpoint')

    def __init__(self, number, records, checkpoint):
        self.number = number
        self.records = tuple(records)
        self.checkpoint = checkpoint

    def __eq__(self, other):
        if not isinstance(other, Page):
            return NotImplemented
        return (self.number == other.number
                and self.records == other.records
                and self.checkpoint == other.checkpoint)

    def __repr__(self):
        return 'Page(number={!r}, records={!r})'.format(
            self.number, self.records)


class _Stream:
    __slots__ = ('iterator', 'position', 'consumed', 'value', 'name')

    def __init__(self, iterator, position, consumed, value, name):
        self.iterator = iterator
        self.position = position
        self.consumed = consumed
        self.value = value
        self.name = name


class PageDelivery:
    """Deliver an ordered merge of sorted shards as recoverable pages.

    Each shard is a :class:`Source` whose rows are strictly increasing by
    ``key`` (the row itself when ``key`` is omitted).  The same key may
    appear in several shards; the merged stream is sorted by the full key,
    contains one :class:`MergedRecord` per key and lists every copy.  Pages
    split on merged record count, so a page may break inside one key value.

    Pages carry stable 1-based numbers.  At most ``max_in_flight`` pages,
    counting redelivered and already confirmed pages alike, may be open at
    any time.  :meth:`next_page` redelivers every unacknowledged page first
    (reopening shards at the page's own start positions, so cleaned rows of
    acknowledged pages are never touched), then produces new pages.

    A receipt may already be on disk while the merge side has not seen it:
    pass the persisted :class:`DeliveryState` together with the receipts
    that actually landed when rebuilding the delivery after a restart.

    Parameters
    ----------
    shards : iterable of Source
        Sorted input shards; shard names must be unique.
    page_size : int
        Maximum number of merged records per page.
    max_in_flight : int
        Maximum number of pages occupying the delivery window.
    key : callable, optional
        Sort key of a row.
    state : DeliveryState or dict, optional
        Persisted recovery information from a previous run.
    receipts : iterable of int, optional
        Page numbers whose receipts actually landed on disk.
    """

    def __init__(self, shards, page_size, max_in_flight, key=None,
                 state=None, receipts=()):
        if page_size < 1:
            raise ValueError('page_size must be at least 1')
        if max_in_flight < 1:
            raise ValueError('max_in_flight must be at least 1')
        self._page_size = page_size
        self._max_in_flight = max_in_flight
        self._key = key
        self._sources = tuple(shards)
        if len({source.name for source in self._sources}) != \
                len(self._sources):
            raise ValueError('shard names must be unique')

        if state is None:
            self._next_number = 1
            self._high_water = {source.name: 0
                                for source in self._sources}
            self._checkpoints = {}
            self._acked = set()
        else:
            if isinstance(state, dict):
                state = DeliveryState.from_dict(state)
            self._next_number = state.next_number
            self._high_water = dict(state.high_water)
            self._checkpoints = dict(state.checkpoints)
            self._acked = set(state.acknowledged)
            self._validate_state_shards()

        for receipt in receipts:
            self._apply_receipt(receipt)
        self._compact_acked()

        self._streams = None
        self._heap = None
        self._replay = sorted(self._checkpoints)

    @property
    def next_page_number(self):
        """Number the next freshly produced page will get."""
        return self._next_number

    @property
    def in_flight(self):
        """Number of pages currently occupying the delivery window."""
        return len(self._checkpoints) + len(self._acked)

    @property
    def is_exhausted(self):
        """``True`` once every shard has been read to its end."""
        if self._replay:
            return False
        return self._streams is not None and not self._heap

    def next_page(self):
        """Return the next page, or ``None`` when blocked or finished.

        Unacknowledged pages are redelivered first under their original
        page numbers, with identical content and copy sources.  New pages
        are only produced while fewer than ``max_in_flight`` pages are in
        flight.  Use :attr:`is_exhausted` to distinguish a full window
        from the end of the batch.
        """
        while self._replay and self._replay[0] not in \
                self._checkpoints:
            self._replay.pop(0)
        if self._replay:
            return self._redeliver(self._replay.pop(0))
        if self.in_flight >= self._max_in_flight:
            return None
        return self._produce_new_page()

    def acknowledge(self, number):
        """Mark a delivered page as durably acknowledged.

        Acknowledging an unknown page from a previous, already compacted
        window is a no-op; acknowledging a page that never existed raises.
        """
        if number in self._acked:
            return
        if number in self._checkpoints:
            del self._checkpoints[number]
            self._acked.add(number)
            self._compact_acked()
        elif number >= self._next_number:
            raise ValueError('unknown page number: %r' % (number,))

    def get_state(self):
        """Return serializable recovery information.

        Persist the returned state before processing each handed-out page.
        It contains positions, numbers and acknowledgement status only.
        """
        return DeliveryState(self._next_number, self._high_water,
                             self._checkpoints, sorted(self._acked))

    def _produce_new_page(self):
        self._open_forward_streams()
        if not self._heap:
            return None
        start = self._current_positions()
        records = []
        while len(records) < self._page_size and self._heap:
            records.append(self._pop_merged_record())
        end = self._current_positions()
        checkpoint = Checkpoint(self._next_number, start, end)
        page = Page(self._next_number, tuple(records), checkpoint)
        self._checkpoints[self._next_number] = checkpoint
        self._high_water = end
        self._next_number += 1
        return page

    def _redeliver(self, number):
        checkpoint = self._checkpoints[number]
        records = self._read_bounded(checkpoint)
        return Page(number, records, checkpoint)

    def _read_bounded(self, checkpoint):
        end = checkpoint.end
        streams = []
        heap = []
        for source in self._sources:
            name = source.name
            start = checkpoint.start[name]
            if start >= end[name]:
                continue
            iterator = source.reopen(start)
            value = next(iterator)
            stream = _Stream(iterator, start + 1, start, value, name)
            index = len(streams)
            streams.append(stream)
            heapq.heappush(heap, (self._key_of(value), name, index))

        records = []
        while heap:
            key = heap[0][0]
            value = None
            copies = []
            while heap and heap[0][0] == key:
                _, name, index = heapq.heappop(heap)
                stream = streams[index]
                copies.append((name, stream.position - 1))
                value = stream.value
                if stream.position < end[name]:
                    nxt = next(stream.iterator)
                    stream.position += 1
                    stream.value = nxt
                    heapq.heappush(heap,
                                   (self._key_of(nxt), name, index))
            records.append(MergedRecord(key, value, copies))
        return tuple(records)

    def _open_forward_streams(self):
        if self._streams is not None:
            return
        self._streams = []
        self._heap = []
        for source in self._sources:
            position = self._high_water[source.name]
            self._open_stream(source, position)

    def _open_stream(self, source, position):
        iterator = source.reopen(position)
        try:
            value = next(iterator)
        except StopIteration:
            return
        stream = _Stream(iterator, position + 1, position, value,
                         source.name)
        index = len(self._streams)
        self._streams.append(stream)
        heapq.heappush(self._heap,
                       (self._key_of(value), source.name, index))

    def _pop_merged_record(self):
        key = self._heap[0][0]
        value = None
        copies = []
        while self._heap and self._heap[0][0] == key:
            _, name, index = heapq.heappop(self._heap)
            stream = self._streams[index]
            copies.append((name, stream.position - 1))
            value = stream.value
            stream.consumed += 1
            self._advance(index)
        return MergedRecord(key, value, copies)

    def _advance(self, index):
        stream = self._streams[index]
        try:
            value = next(stream.iterator)
        except StopIteration:
            return
        stream.position += 1
        stream.value = value
        heapq.heappush(self._heap,
                       (self._key_of(value), stream.name, index))

    def _current_positions(self):
        # Consumed counters, not heap read pointers: a shard's head may be
        # buffered ahead of the page currently being built, and checkpoints
        # must reopen exactly at consumed boundaries.
        positions = dict(self._high_water)
        for stream in self._streams:
            positions[stream.name] = stream.consumed
        return positions

    def _apply_receipt(self, number):
        if number in self._acked:
            return
        if number in self._checkpoints:
            del self._checkpoints[number]
            self._acked.add(number)
        elif number >= self._next_number:
            raise ValueError('receipt for unknown page: %r' % (number,))

    def _compact_acked(self):
        if not self._acked:
            return
        if self._checkpoints:
            floor = min(self._checkpoints)
            self._acked = {number for number in self._acked
                           if number >= floor}
        else:
            self._acked = set()

    def _validate_state_shards(self):
        names = {source.name for source in self._sources}
        if set(self._high_water) != names:
            raise ValueError(
                'state shards do not match the given sources')
        for checkpoint in self._checkpoints.values():
            if not (set(checkpoint.start) == names
                    and set(checkpoint.end) == names):
                raise ValueError(
                    'checkpoint shards do not match the given sources')

    def _key_of(self, value):
        return value if self._key is None else self._key(value)
