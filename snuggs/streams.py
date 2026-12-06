"""Lazy, forward-only page streams with explicit scroll sharing.

A :class:`Scroll` wraps a forward-only source of pages ("the original
scroll"). Pages can only be read in order, never rewound. A
:class:`Stream` is one consumer's lazy sequence of page requests; the
requested page numbers are fixed in creation order and pages are fetched
only when the stream is advanced, so handing a stream (or a ``map`` over
it) to a caller never materializes the whole sequence.

Several streams may share one scroll only when they are explicitly given
the same :class:`Scroll` instance. In that case each physical page is read
at most once: pages that some stream still needs are kept in the scroll's
staging buffer and handed back from there. Two scrolls never share pages,
even when their values are identical.

The scroll has a staging limit. If serving the next request would have to
retain more old pages (pages already read but still unclaimed by some
stream) than the limit allows, the request fails with :class:`Retryable`:
nothing is read, the scroll does not move forward, and the request is not
recorded as claimed. The caller may retry it later, once another stream
has released buffer space.
"""

from collections import Counter


class Retryable(RuntimeError):
    """The request cannot be served within the staging limit.

    No physical page has been read to serve the request and it has not
    been marked as claimed. Retrying :meth:`Stream.pull` later, after
    other streams have released pages, may succeed.
    """


class Scroll(object):
    """A forward-only source of pages plus a shared staging buffer.

    Parameters
    ----------
    pages : iterable
        The pages of the original scroll, in physical order. Each page is
        physically read at most once and only via ``next()`` on this
        iterable.
    staging_limit : int
        Maximum number of already-read pages that may be retained because
        some open stream still has to claim them. A request that would
        exceed this limit fails with :class:`Retryable` before any page is
        read.

    Notes
    -----
    Scrolls have object identity: two streams share an original scroll
    only when constructed with the same :class:`Scroll` instance. Equal
    values in two scrolls do not imply sharing.
    """

    def __init__(self, pages, staging_limit=1):
        if staging_limit < 0:
            raise ValueError("staging_limit must be non-negative")
        self._pages = iter(pages)
        self.staging_limit = staging_limit
        self.position = 0
        self.read_count = 0
        self._buffer = {}
        self._streams = []
        self.closed = False

    def _register(self, stream):
        if self.closed:
            raise ValueError("cannot attach a stream to a closed scroll")
        self._streams.append(stream)

    def _read_one(self):
        """Physically read the next page and advance the scroll."""
        value = next(self._pages)
        self.position += 1
        self.read_count += 1
        return value

    def _needs(self):
        """Page numbers still unclaimed by at least one open stream."""
        needs = Counter()
        for stream in self._streams:
            if not stream.closed:
                needs.update(stream._remaining)
        return needs

    def _reclaim(self):
        """Drop buffered pages that nobody still has to claim."""
        needs = self._needs()
        for page_no in list(self._buffer):
            if needs[page_no] == 0:
                del self._buffer[page_no]

    def _can_stage(self, target):
        """Return True if reading forward to ``target`` fits the limit."""
        needs = self._needs()
        needs[target] -= 1
        retained = [
            page_no for page_no, count in needs.items()
            if count > 0 and page_no <= target]
        return len(retained) <= self.staging_limit

    def close(self):
        """Close the scroll once every attached stream is closed."""
        if all(stream.closed for stream in self._streams):
            self.closed = True
            self._buffer.clear()


class Stream(object):
    """A lazy sequence of page requests against one scroll.

    Parameters
    ----------
    scroll : Scroll
        The original scroll to read from. Passing the same instance to
        several streams makes them share that scroll explicitly.
    indices : iterable of int
        1-based page numbers in the order in which this stream will ask
        for them. This creation order is fixed; iteration fetches pages
        lazily in exactly this order.
    """

    def __init__(self, scroll, indices):
        self.scroll = scroll
        self._indices = tuple(int(i) for i in indices)
        for page_no in self._indices:
            if page_no < 1:
                raise ValueError("page indices are 1-based")
        self._cursor = 0
        self._remaining = Counter(self._indices)
        self._delivered = {}
        self.closed = False
        scroll._register(self)

    def __iter__(self):
        return self

    def __next__(self):
        return self.pull()

    next = __next__

    def __enter__(self):
        return self

    def __exit__(self, exc_type=None, exc_val=None, exc_tb=None):
        self.close()

    @property
    def pending(self):
        """Page numbers this stream still has to claim, in request order."""
        return self._indices[self._cursor:]

    def pull(self):
        """Claim the next page in creation order.

        Returns
        -------
        object
            The value of the requested page, served from the staging
            buffer when the physical page has already been read.

        Raises
        ------
        Retryable
            If serving the request would retain more old pages than the
            scroll's staging limit. The scroll is not advanced and the
            request stays pending.
        StopIteration
            If every created request has already been claimed.
        """
        if self.closed:
            raise ValueError("stream is closed")
        if self._cursor >= len(self._indices):
            raise StopIteration

        target = self._indices[self._cursor]

        if target in self._delivered:
            value = self._delivered[target]
        elif target in self.scroll._buffer:
            value = self.scroll._buffer[target]
        else:
            value = self._read_forward(target)

        self._acknowledge(target, value)
        return value

    def _read_forward(self, target):
        scroll = self.scroll
        if target <= scroll.position:
            raise Retryable(
                "page %d was discarded before it was claimed" % target)
        if not scroll._can_stage(target):
            raise Retryable(
                "staging limit of %d would be exceeded reading to page %d; "
                "retry after other streams release pages"
                % (scroll.staging_limit, target))

        for page_no in range(scroll.position + 1, target + 1):
            scroll._buffer[page_no] = scroll._read_one()
        return scroll._buffer[target]

    def _acknowledge(self, target, value):
        self._delivered[target] = value
        self._remaining[target] -= 1
        if self._remaining[target] == 0:
            del self._remaining[target]
        self._cursor += 1
        self.scroll._reclaim()

    def close(self):
        """Release this stream's claims.

        Pages another open stream still needs are kept, and a shared
        scroll stays open until its last stream closes.
        """
        if self.closed:
            return
        self.closed = True
        self._remaining.clear()
        self.scroll._reclaim()
        self.scroll.close()
