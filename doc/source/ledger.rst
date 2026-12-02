Bounded Adjustment Ledgers
==========================

Many streams describe independent quantities that move up and down over time
but cannot leave their physical range.  A tank can hold zero to ten units, a
bin cannot go below its reserved minimum, and so on.  After each adjustment
the quantity is clamped into its bounds; the clipped remainder is spilled
and is not carried forward.

``build_ledger`` preprocesses such a stream once, keeping the original
arrival order for every key.  The returned ledger answers queries for any
window of stream positions and any batch of candidate opening quantities
without replaying the window.

.. code::

   >>> from toolz import build_ledger, query_ledger, safe_openings

   >>> adjustments = [('a', 5), ('b', -9), ('a', -5)]
   >>> ledger = build_ledger(adjustments, capacity=(0, 10))

   >>> query_ledger(ledger, 'a', [5, 8])
   {5: Outcome(final=5, first_position=None, first_bound=None, first_clipped=0, total_upper=0, total_lower=0), 8: Outcome(final=5, first_position=0, first_bound='upper', first_clipped=3, total_upper=3, total_lower=0)}

   >>> safe_openings(ledger, 'a')
   (0, 5)

The ``b`` adjustment never touches ``a``: each key is folded only over its
own items, in the order they arrived.  Positions in ``first_position`` are
positions in the original stream, so a first breach is easy to trace back to
the exact adjustment.

An ``Outcome`` reports the final quantity, the first bound crossed (if any),
the amount clipped there, and the total clipped at each bound over the
window.  ``safe_openings`` returns the inclusive range of openings that
traverse the window without crossing either bound.

Windows and capacity
--------------------

Pass ``start`` and ``end`` as half-open stream positions to :meth:`Ledger.query`
or :func:`query_ledger`.  ``capacity`` may be one ``(lower, upper)`` pair for
all keys, a mapping from key to pair, or a callable from key to pair.  The
default is ``(0, infinity)``.

Building the ledger is a single pass over the stream.  Items are grouped by
key, and each key's deltas are summarized into a balanced tree of fixed-size
blocks.  A range query combines the summaries of the blocks it touches and
walks down the tree to find the first breach, so temporary queries do not
replay the whole window.  The sequential reference implementation is
:func:`replay_bin`; compare against it on a small stream whenever the
semantics are in doubt.
