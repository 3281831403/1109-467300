# Copyright (c) 2026, Ilan Schnell; All Rights Reserved
# bitarray is published under the PSF license.
#
# Author: Ilan Schnell
"""
Queries over a batch of paged inspection bitmaps.

https://github.com/ilanschnell/bitarray/blob/master/doc/inspection.rst

A batch is stored as a sequence of :class:`Page` objects.  Each page covers a
contiguous range of device numbers and holds two bitmaps of the same length as
the page's coverage:

* the **inspected** bitmap marks devices that have been examined,
* the **value** bitmap marks the outcome of the examination (1 = passed,
  0 = failed).

For every covered device the two bits combine as follows:

===========  ========  ==========================================
inspected    value     status
===========  ========  ==========================================
1            1         passed
1            0         failed
0            either    pending
===========  ========  ==========================================

So a value bit of 1 with a cleared inspected bit is still pending.  Bits
outside a page's coverage are never devices, even when the page's trailing
byte contains stale bits set by an earlier machine; pages built from bytes
therefore take an explicit coverage length.

The stored bit order is chosen per page (``'big'`` or ``'little'``); the
bitmaps are normalized internally, so a page's storage order never affects a
query.

Pages and batches are immutable.  A new batch version stores only the pages
that changed; every other page, including pages added by :meth:`Batch.alias`,
is shared with the parent.  Building a new version of a large batch with a
handful of corrections therefore neither decodes nor copies the unchanged
pages.

A page introduced by a newer version overlays an older page for the devices
it covers; within one version a later page overlays an earlier one.  Overlay
is per device: a later inspected result replaces an earlier one, while an
uninspected device falls back to the most recent earlier page that inspected
it.  This is why a device that passed on one page remains passed when a later
page records only its value bit.

An *explicit revocation* is a device number supplied in the ``revoked``
argument of a version.  It forces the device to pending for that version and
its descendants, without pretending the device was inspected; old versions
are unaffected.  Unlike a page, a revocation never adds coverage, so
revoking an uncovered number does not fabricate a device.
"""

from bisect import bisect_left

from bitarray import bitarray, frozenbitarray


__all__ = [
    'PASSED', 'FAILED', 'PENDING',
    'Page', 'Batch', 'Report',
]


PASSED = 'passed'
FAILED = 'failed'
PENDING = 'pending'



def _check_int(name, value, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("%s must be an int, not '%s'"
                        % (name, type(value).__name__))
    if minimum is not None and value < minimum:
        raise ValueError("%s must be >= %d, got %d" % (name, minimum, value))
    return value


def _as_frozen(a, name):
    if not isinstance(a, bitarray):
        raise TypeError("%s must be a bitarray, not '%s'"
                        % (name, type(a).__name__))
    # normalize to big-endian so a page's storage order is irrelevant
    return frozenbitarray(a, 'big')


class Page:
    """Page(start, inspected, value, /)

A single immutable page covering ``start`` through
``start + len(inspected) - 1``.  ``inspected`` and ``value`` are the two
bitmaps and must have the same length; that length *is* the page's coverage,
so trailing pad bits of an underlying buffer are never devices.

Use :meth:`frombytes` to build a page from raw bytes together with an
explicit ``nbits`` coverage length and the page's stored bit order.
"""

    __slots__ = ('start', '_inspected', '_value', '_nbits')

    def __init__(self, start, inspected, value):
        _check_int('start', start)
        inspected = _as_frozen(inspected, 'inspected')
        value = _as_frozen(value, 'value')
        if len(inspected) != len(value):
            raise ValueError("inspected and value bitmaps must have the "
                             "same length, got %d and %d"
                             % (len(inspected), len(value)))
        if len(inspected) == 0:
            raise ValueError("a page must cover at least one device")
        object.__setattr__(self, 'start', start)
        object.__setattr__(self, '_inspected', inspected)
        object.__setattr__(self, '_value', value)
        object.__setattr__(self, '_nbits', len(inspected))

    def __setattr__(self, name, value):
        raise AttributeError("Page is immutable")

    def __repr__(self):
        return "Page(%d, %r, %r)" % (self.start,
                                     self._inspected, self._value)

    def __eq__(self, other):
        if not isinstance(other, Page):
            return NotImplemented
        return (self.start == other.start and
                self._inspected == other._inspected and
                self._value == other._value)

    def __hash__(self):
        return hash((self.start, self._inspected, self._value))

    def __reduce__(self):
        return (Page, (self.start, self._inspected, self._value))

    @property
    def stop(self):
        "One past the last device number covered by the page."
        return self.start + self._nbits

    @property
    def nbits(self):
        "Number of devices covered by the page."
        return self._nbits

    @property
    def length(self):
        "Number of devices covered by the page (alias of ``nbits``)."
        return self._nbits

    @property
    def coverage(self):
        "The half-open device range ``(start, stop)`` covered by the page."
        return self.start, self.stop

    @property
    def inspected(self):
        "The inspected bitmap, normalized to big-endian."
        return self._inspected

    @property
    def value(self):
        "The value bitmap, normalized to big-endian."
        return self._value

    def contains(self, device):
        "Return whether `device` is covered by this page."
        return self.start <= device < self.stop

    def status(self, device):
        """Return the status of `device` on this page alone, or None when the
device is not covered.  A value bit of 1 with a cleared inspected bit
reports ``PENDING``.
"""
        i = device - self.start
        if not 0 <= i < self._nbits:
            return None
        if not self._inspected[i]:
            return PENDING
        return PASSED if self._value[i] else FAILED

    def devices(self):
        "Iterate over the covered device numbers in ascending order."
        return range(self.start, self.stop)

    def tobytes(self):
        """Return ``(inspected, value)`` as big-endian bytes, each padded to a
whole number of bytes.
"""
        return bytes(self._inspected), bytes(self._value)

    def rebase(self, start):
        """Return a copy of this page whose coverage begins at `start`.

The bitmaps are unchanged; only the device numbers shift.
"""
        _check_int('start', start)
        return Page(start, self._inspected, self._value)

    @staticmethod
    def frombytes(start, inspected, value, /, *, nbits=None, endian='big'):
        """Page.frombytes(start, inspected, value, /, *, nbits=None,
endian='big')

Build a page from raw ``bytes``/``bytearray`` buffers.

``endian`` is the stored bit order, ``'big'`` (the default) or ``'little'``.
``nbits`` is the coverage length; when omitted the whole buffers are used.
Supplying ``nbits`` shorter than the buffers trims trailing pad bits, which
is how stale bits in a page's last byte are kept out of the coverage.
"""
        if endian not in ('big', 'little'):
            raise ValueError("endian must be 'big' or 'little', not %r"
                             % (endian,))
        for name, b in (('inspected', inspected), ('value', value)):
            if not isinstance(b, (bytes, bytearray, memoryview)):
                raise TypeError("%s must be bytes-like, not '%s'"
                                % (name, type(b).__name__))
        inspected = bitarray(bytes(inspected), endian)
        value = bitarray(bytes(value), endian)
        if nbits is not None:
            _check_int('nbits', nbits, minimum=1)
            if nbits > len(inspected) or nbits > len(value):
                raise ValueError("nbits cannot exceed the buffers "
                                 "(%d and %d bits)"
                                 % (len(inspected), len(value)))
            del inspected[nbits:]
            del value[nbits:]
        return Page(start, inspected, value)


def _coerce_pages(pages):
    res = []
    for p in pages:
        if not isinstance(p, Page):
            raise TypeError("pages must be Page objects, not '%s'"
                            % type(p).__name__)
        res.append(p)
    return res


def _coerce_devices(devices):
    res = set()
    for d in devices:
        _check_int('revoked device', d)
        res.add(d)
    return frozenset(res)


class Batch:
    """Batch(pages=(), /, *, parent=None, name=None, revoked=())

An immutable batch of inspection pages at one version.

``pages`` are the pages added by this version; when ``parent`` is given,
pages the parent already holds are inherited by reference.  ``revoked`` is a
collection of device numbers explicitly revoked by this version; revocations
are inherited by descendants and never add coverage.

Pages may be supplied in any order.  Within one version a later page overlays
an earlier page covering the same device; pages introduced by a newer version
overlay all pages of older versions.
"""

    __slots__ = ('_entries', '_by_start', '_pages', '_parent', '_name',
                 '_revoked', '_cache', '_depth', '_next_order')

    def __init__(self, pages=(), /, *, parent=None, name=None, revoked=()):
        if parent is not None and not isinstance(parent, Batch):
            raise TypeError("parent must be a Batch, not '%s'"
                            % type(parent).__name__)
        new = _coerce_pages(pages)
        if parent is None:
            if not new:
                raise ValueError("a batch must have at least one page")
            inherited = ()
            depth = 0
            base_order = 0
            inherited_revoked = frozenset()
        else:
            inherited = parent._entries
            depth = parent._depth + 1
            base_order = parent._next_order
            inherited_revoked = parent._revoked

        entries = tuple(inherited) + tuple(
            (base_order + k, p) for k, p in enumerate(new))

        # Introduction order defines precedence: later entries are newer.
        # Coverage order (by start, then introduction order) is only used for
        # range scans; it must not decide per-device precedence, since a newer
        # page may start before an older one it overlays.
        coverage = tuple(sorted(entries, key=lambda e: (e[1].start, e[0])))

        object.__setattr__(self, '_entries', entries)
        object.__setattr__(self, '_by_start', coverage)
        object.__setattr__(self, '_pages', tuple(p for _, p in coverage))
        object.__setattr__(self, '_parent', parent)
        object.__setattr__(self, '_name', name)
        object.__setattr__(self, '_revoked',
                           inherited_revoked | _coerce_devices(revoked))
        object.__setattr__(self, '_cache', {})
        object.__setattr__(self, '_depth', depth)
        object.__setattr__(self, '_next_order', base_order + len(new))

    def __setattr__(self, name, value):
        raise AttributeError("Batch is immutable")

    def __repr__(self):
        return "Batch(%d pages, version=%d%s)" % (
            len(self._pages), self._depth,
            "" if self._name is None else ", name=%r" % (self._name,))

    def __reduce__(self):
        # Only pages added by this version are pickled; inherited pages are
        # rebuilt from the parent, preserving the shared-page structure.
        base = 0 if self._parent is None else self._parent._next_order
        own = tuple(p for order, p in self._entries if order >= base)
        own_revoked = self._revoked if self._parent is None else \
            self._revoked - self._parent._revoked
        return (_rebuild_batch,
                (own, self._parent, self._name, tuple(sorted(own_revoked))))

    # -- version information ------------------------------------------------

    @property
    def name(self):
        "Optional name of this version, or None."
        return self._name

    @property
    def version(self):
        "Depth of this version in its parent chain (0 for the first)."
        return self._depth

    @property
    def parent(self):
        "The parent version, or None."
        return self._parent

    @property
    def pages(self):
        "All physical pages of this version, ordered by coverage start."
        return self._pages

    @property
    def revoked(self):
        "The frozenset of device numbers revoked in this version."
        return self._revoked

    def history(self):
        "Iterate over this version and its ancestors, newest first."
        b = self
        while b is not None:
            yield b
            b = b._parent

    def derive(self, pages=(), /, *, name=None, revoked=()):
        """Return a new version applying `pages` and `revoked` on top of this
one.  Only the supplied pages are added; all other pages are shared.
"""
        return Batch(pages, parent=self, name=name, revoked=revoked)

    def alias(self, name=None):
        """Return a new version that shares every page and revocation of this
one.  The alias behaves identically and is useful for handing a snapshot to
another team.
"""
        return Batch((), parent=self, name=name)

    # -- per-device resolution ---------------------------------------------

    def _covering(self, device):
        "Return covering entries, oldest first (introduction order)."
        # Scan in coverage order so pages which start past the device can
        # stop the scan, then restore introduction order for precedence.
        res = []
        for entry in self._by_start:
            page = entry[1]
            if page.start > device:
                break
            if page.contains(device):
                res.append(entry)
        res.sort()
        return res

    def _resolve(self, device):
        """Return ``(status, entry)`` for `device`, or ``(None, None)`` when
uncovered.  Newest inspected result wins; an uninspected page does not hide
an older inspected result.  A revocation forces pending.
"""
        covering = self._covering(device)
        if not covering:
            return None, None
        if device in self._revoked:
            return PENDING, covering[-1]
        for order, page in reversed(covering):
            i = device - page.start
            if page._inspected[i]:
                return (PASSED if page._value[i] else FAILED), (order, page)
        return PENDING, covering[-1]

    def covered(self, device):
        "Return whether `device` is covered by any page of this version."
        _check_int('device', device)
        return bool(self._covering(device))

    def status(self, device):
        """Return the status of `device` at this version.

Returns ``PASSED``, ``FAILED`` or ``PENDING``.  Raises ``KeyError`` when the
device is not covered.  A value bit of 1 with a cleared inspected bit is
``PENDING``; an explicit revocation is also ``PENDING``.
"""
        _check_int('device', device)
        status, _ = self._resolve(device)
        if status is None:
            raise KeyError("device %d is not covered" % device)
        return status

    def is_passed(self, device):
        "Return whether `device` is passed at this version."
        return self.status(device) == PASSED

    passed_device = is_passed

    def page_of(self, device):
        "Return the page that determines the status of `device`."
        _check_int('device', device)
        status, entry = self._resolve(device)
        if status is None:
            raise KeyError("device %d is not covered" % device)
        return entry[1]

    # -- effective status map ----------------------------------------------

    def _status_map(self):
        "Return a cached dict of covered device -> status."
        cached = self._cache.get('status')
        if cached is None:
            cached = self._range_map(self._range(None, None))
            self._cache['status'] = cached
        return cached

    def _range_map(self, bounds):
        """Return device -> status for the inclusive ``(first, last)`` bounds,
considering only pages that intersect the bounds.  Uncovered numbers are
omitted.
"""
        first, last = bounds
        if first > last:
            return {}
        res = {}
        # Introduction order: a newer inspected page overwrites, while a
        # newer uninspected page leaves an older inspected result intact.
        for _, page in self._entries:
            lo = max(page.start, first)
            hi = min(page.stop - 1, last)
            if lo > hi:
                continue
            insp = page._inspected
            val = page._value
            for d in range(lo, hi + 1):
                i = d - page.start
                if insp[i]:
                    res[d] = PASSED if val[i] else FAILED
                elif d not in res:
                    res[d] = PENDING
        for d in self._revoked:
            if first <= d <= last and d in res:
                res[d] = PENDING
        return res

    def _passed_list(self):
        "Return a cached sorted list of passed device numbers."
        cached = self._cache.get('passed')
        if cached is None:
            cached = sorted(d for d, s in self._status_map().items()
                            if s == PASSED)
            self._cache['passed'] = cached
        return cached

    # -- rank / select ------------------------------------------------------

    def index(self, device):
        """Return the 1-based rank of `device` among the passed devices, or
None when the device is not passed at this version.  Uncovered devices
therefore also yield None rather than an ordinal.
"""
        _check_int('device', device)
        if self._status_map().get(device) != PASSED:
            return None
        return bisect_left(self._passed_list(), device) + 1

    rank = index
    ordinal = index
    passed_index = index
    pass_index = index

    def passed_count(self):
        "Return the number of passed devices at this version."
        return len(self._passed_list())

    def device_at(self, index):
        """Return the device number of the `index`-th passed device (1-based).

Raises ``IndexError`` when there is no such passed device.
"""
        _check_int('index', index, minimum=1)
        passed = self._passed_list()
        if index > len(passed):
            raise IndexError("no passed device with index %d "
                             "(only %d passed)" % (index, len(passed)))
        return passed[index - 1]

    select = device_at
    kth_passed = device_at
    passed_device_at = device_at

    # -- range reports ------------------------------------------------------

    def _range(self, first, last):
        if first is None:
            first = min(p.start for p in self._pages)
        else:
            _check_int('first', first)
        if last is None:
            last = max(p.stop for p in self._pages) - 1
        else:
            _check_int('last', last)
        return first, last

    def status_map(self, first=None, last=None):
        """Return a dict mapping each covered device in the inclusive range
``[first, last]`` to its status.  Uncovered numbers are skipped.

With neither bound the range spans all covered pages.
"""
        bounds = self._range(first, last)
        if bounds == self._range(None, None):
            return dict(self._status_map())
        return self._range_map(bounds)

    def counts(self, first=None, last=None):
        """Return ``(passed, failed, pending)`` counts over an inclusive device
range.  Only covered devices are counted; uncovered numbers between pages
are skipped rather than invented.
"""
        first, last = self._range(first, last)
        passed = failed = pending = 0
        for s in self.status_map(first, last).values():
            if s == PASSED:
                passed += 1
            elif s == FAILED:
                failed += 1
            else:
                pending += 1
        return passed, failed, pending

    def count_passed(self, first=None, last=None):
        "Return the number of passed devices in the inclusive range."
        return self.counts(first, last)[0]

    def count_failed(self, first=None, last=None):
        "Return the number of failed devices in the inclusive range."
        return self.counts(first, last)[1]

    def count_pending(self, first=None, last=None):
        "Return the number of pending devices in the inclusive range."
        return self.counts(first, last)[2]

    def report(self, first=None, last=None):
        "Return a :class:`Report` snapshot for an inclusive device range."
        return Report(self, first, last)


class Report:
    """Report(batch, first=None, last=None, /)

An immutable snapshot of the statuses of a batch version over an inclusive
device range, with counts and lookups in both directions between a device
number and its rank among the passed devices of the range.
"""

    __slots__ = ('batch', 'first', 'last', '_status', '_passed')

    def __init__(self, batch, first=None, last=None):
        if not isinstance(batch, Batch):
            raise TypeError("batch must be a Batch, not '%s'"
                            % type(batch).__name__)
        first, last = batch._range(first, last)
        status = batch.status_map(first, last) if first <= last else {}
        passed = sorted(d for d, s in status.items() if s == PASSED)
        object.__setattr__(self, 'batch', batch)
        object.__setattr__(self, 'first', first)
        object.__setattr__(self, 'last', last)
        object.__setattr__(self, '_status', status)
        object.__setattr__(self, '_passed', passed)

    def __setattr__(self, name, value):
        raise AttributeError("Report is immutable")

    def __repr__(self):
        return "Report(devices %d..%d, %d passed)" % (
            self.first, self.last, len(self._passed))

    def counts(self):
        "Return ``(passed, failed, pending)`` counts for the report range."
        passed = failed = pending = 0
        for s in self._status.values():
            if s == PASSED:
                passed += 1
            elif s == FAILED:
                failed += 1
            else:
                pending += 1
        return passed, failed, pending

    @property
    def passed(self):
        "Number of passed devices in the range."
        return len(self._passed)

    @property
    def failed(self):
        "Number of failed devices in the range."
        return self.counts()[1]

    @property
    def pending(self):
        "Number of pending devices in the range."
        return self.counts()[2]

    def status(self, device):
        "Return the status of `device`, or None when it is not covered."
        _check_int('device', device)
        return self._status.get(device)

    def is_passed(self, device):
        "Return whether `device` is passed in the range."
        return self._status.get(device) == PASSED

    def index(self, device):
        """Return the 1-based rank of `device` among the passed devices of
this report, or None when it is not passed in the range.
"""
        _check_int('device', device)
        if self._status.get(device) != PASSED:
            return None
        return bisect_left(self._passed, device) + 1

    rank = index
    ordinal = index
    passed_index = index
    pass_index = index

    def device_at(self, index):
        "Return the device number of the `index`-th passed device (1-based)."
        _check_int('index', index, minimum=1)
        if index > len(self._passed):
            raise IndexError("no passed device with index %d in range "
                             "[%d, %d]" % (index, self.first, self.last))
        return self._passed[index - 1]

    select = device_at
    kth_passed = device_at
    passed_device_at = device_at

    def devices(self):
        "Iterate over the covered device numbers in the range, ascending."
        return iter(sorted(self._status))

    def passed_devices(self):
        "Return the sorted list of passed device numbers in the range."
        return list(self._passed)

    def status_map(self):
        "Return a copy of the device-to-status mapping."
        return dict(self._status)


def page(start, inspected, value, /, *, nbits=None, endian='big'):
    """page(start, inspected, value, /, *, nbits=None, endian='big') -> Page

Convenience wrapper around :meth:`Page.frombytes`.
"""
    return Page.frombytes(start, inspected, value, nbits=nbits,
                          endian=endian)


def _rebuild_batch(pages, parent, name, revoked):
    return Batch(pages, parent=parent, name=name, revoked=revoked)
