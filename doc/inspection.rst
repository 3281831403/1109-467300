Paged inspection bitmaps
========================

A quality-control batch is stored as a sequence of pages.  Each page covers a
contiguous range of device numbers and records two bitmaps: one marks whether
a device has been inspected, the other whether the inspection passed.  The
``bitarray.inspection`` module answers queries over such a batch, including
lookups in both directions between a device number and its rank among the
passed devices.

.. code-block:: python

    >>> from bitarray import bitarray
    >>> from bitarray.inspection import Page, Batch
    >>> p = Page(100, bitarray('11111'), bitarray('11110'))
    >>> b = Batch([p])
    >>> b.status(100)
    'passed'
    >>> b.status(104)
    'failed'
    >>> b.index(100)
    1
    >>> b.device_at(1)
    100
    >>> b.index(104) is None
    True


Status of a device
------------------

The two bits of a page combine into one of three statuses:

====================  =========  ======================================
inspected             value      status
====================  =========  ======================================
1                     1          ``PASSED``
1                     0          ``FAILED``
0                     either     ``PENDING``
====================  =========  ======================================

A value bit of 1 with a cleared inspected bit is therefore still pending, not
passed.  This lets a page record a value without claiming the device has been
examined.

Bits outside a page's coverage are never devices.  A page's trailing byte may
contain stale bits set by an earlier machine; build the page with
:meth:`Page.frombytes` and pass the exact coverage length as ``nbits`` so
those bits are trimmed away:

.. code-block:: python

    >>> stale = int('11111' + '111', 2).to_bytes(1, 'big')
    >>> p = Page.frombytes(100, stale, stale, nbits=5)
    >>> p.stop
    105
    >>> p.nbits
    5

The stored bit order is a property of each page; ``endian='little'`` reads the
lowest bit of each byte first.  The order is normalized internally, so queries
never expose it:

.. code-block:: python

    >>> p = Page.frombytes(104, b'\x06', b'\x03', nbits=4, endian='little')
    >>> p.inspected.to01()
    '0110'
    >>> p.value.to01()
    '1100'


Pages that overlap
------------------

A batch may contain pages that overlap.  A later page overlays an earlier one
for the devices it covers.  The overlay is applied per device: a newer
inspected result replaces an older one, while a newer page with a cleared
inspected bit falls back to the most recent earlier page that inspected the
device.  This is why a device that passed on one page stays passed when a
later page records only its value bit:

.. code-block:: python

    >>> first = Page.frombytes(100, b'\xff', b'\xff', nbits=5)
    >>> second = Page.frombytes(104, b'\x06', b'\x03', nbits=4,
    ...                         endian='little')
    >>> b = Batch([first, second])
    >>> b.status(104)         # passed on the first page, uninspected later
    'passed'


Versions and corrections
------------------------

Pages and batches are immutable.  A new version stores only the pages that
changed; every other page is shared with the parent, so correcting a couple
of devices in a batch of a hundred pages neither decodes nor copies the rest:

.. code-block:: python

    >>> first = Page(100, bitarray('11111'), bitarray('11111'))
    >>> delivered = Batch([first])
    >>> changed = Page(500, bitarray('101'), bitarray('101'))
    >>> current = delivered.derive([changed], revoked=[101], name='current')
    >>> len(current.pages)
    2
    >>> current.pages[0] is delivered.pages[0]   # unchanged page is shared
    True

An explicit revocation, supplied as the ``revoked`` argument, forces a device
to pending for that version and its descendants.  It never adds coverage, so
revoking a number between pages does not invent a device.  Old versions are
unaffected and keep their own ranks:

.. code-block:: python

    >>> delivered = Batch([first, second], name='delivered')
    >>> delivered.device_at(5)    # the earlier rank resolves 104
    104
    >>> corrected = Page.frombytes(100, b'\xef', b'\xef', nbits=5)
    >>> handed_out = delivered.derive([corrected], name='handed-out')
    >>> handed_out.device_at(5)   # corrections do not change the rank
    104
    >>> current = delivered.derive(revoked=[101], name='current')
    >>> current.status(101)
    'pending'
    >>> current.device_at(4)      # 101 is revoked, so 104 moved up
    104
    >>> delivered.device_at(5)    # the old version keeps its own rank
    104


Reports
-------

:meth:`Batch.report` snapshots a range and answers counts and bidirectional
lookups:

.. code-block:: python

    >>> r = b.report(100, 107)
    >>> r.counts()
    (6, 1, 1)
    >>> r.index(104)
    5
    >>> r.device_at(5)
    104

Only covered devices are counted.  A range that extends past a gap reports
nothing for the uncovered numbers rather than a run of fabricated devices.
