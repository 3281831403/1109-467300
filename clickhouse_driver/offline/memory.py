from ..varint import read_varint


class MemoryReader(object):
    """
    Bounded reader over an in-memory bytes blob.

    Mirrors the surface of :class:`~clickhouse_driver.bufferedreader.
    BufferedReader` used by the native block readers (``read``,
    ``read_one``, ``read_strings`` and ``read_fixed_strings``), but every
    read is hard-limited to a single verified outer packet range. A read
    past the range end raises :class:`EOFError`, so a corrupted inner
    packet can never consume bytes belonging to the next packet.
    """

    __slots__ = ('_data', '_start', '_end', 'position')

    def __init__(self, data, start=0, end=None):
        self._data = data
        self._start = start
        self._end = len(data) if end is None else end
        self.position = start

    def read(self, n):
        new_position = self.position + n
        if new_position > self._end:
            raise EOFError('Unexpected EOF while reading bytes')

        result = self._data[self.position:new_position]
        self.position = new_position
        return result

    def read_one(self):
        if self.position >= self._end:
            raise EOFError('Unexpected EOF while reading bytes')

        result = self._data[self.position]
        self.position += 1
        return result

    def read_strings(self, n_items, encoding=None):
        items = []
        for _ in range(n_items):
            length = read_varint(self)
            item = self.read(length)
            if encoding is not None:
                item = item.decode(encoding)
            items.append(item)
        return tuple(items)

    def read_fixed_strings(self, n_items, length, encoding=None):
        raw = self.read(length * n_items)
        items = tuple(
            raw[i * length:(i + 1) * length] for i in range(n_items)
        )
        if encoding is None:
            return items
        return tuple(item.decode(encoding) for item in items)

    @property
    def consumed(self):
        return self.position - self._start

    @property
    def remaining(self):
        return self._end - self.position
