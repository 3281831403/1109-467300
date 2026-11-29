``cacheutils`` - Caches and caching
===================================

.. automodule:: boltons.cacheutils


Least-Recently Inserted (LRI)
-----------------------------

The :class:`LRI` is the simpler cache, implementing a very simple first-in,
first-out (FIFO) approach to cache eviction. If the use case calls for
simple, very-low overhead caching, such as somewhat expensive local
operations (e.g., string operations), then the LRI is likely the right
choice.

.. autoclass:: boltons.cacheutils.LRI
   :members:

Least-Recently Used (LRU)
-------------------------

The :class:`LRU` is the more advanced cache, but it's still quite
simple. When it reaches capacity, a new insertion replaces the
least-recently used item. This strategy makes the LRU a more effective
cache than the LRI for a wide variety of applications, but also
entails more operations for all of its APIs, especially reads. Unlike
the :class:`LRI`, the LRU has threadsafety built in.

.. autoclass:: boltons.cacheutils.LRU
   :members:

Automatic function caching
--------------------------

Continuing in the theme of cache tunability and experimentation,
``cacheutils`` also offers a pluggable way to cache function return
values: the :func:`cached` function decorator and the
:func:`cachedmethod` method decorator.

.. autofunction:: boltons.cacheutils.cached
.. autofunction:: boltons.cacheutils.cachedmethod

Replaying in-place mutations
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

By default, cached functions may only accept hashable arguments and
the cached return value is handed back as-is. Many cleaning and
normalization routines instead take unhashable containers, mutate
them in place, and return shared objects. Pass ``replay=True`` to
cache those calls: on a hit, the result and every recorded mutation
from the original call are rebuilt into the objects passed by the
current caller, preserving aliasing between arguments and results.
Each call still gets its own new result objects.

Only acyclic arguments built from dicts, lists, tuples, sets,
frozensets, and plain scalars can be replayed. Any other object
bypasses the cache and calls the function normally. To treat
read-only options as equivalent without structural identity, pass
``equivalence``, mapping argument names or types to two-argument
equality callables (or supply a single fallback callable).

.. code-block:: python

    @cachedmethod('cache', replay=True)
    def clean(self, rows, mode='append', **extras):
        ...

Defaults to ``replay=None``, which preserves the original caching
behavior exactly.

Similar functionality can be found in Python 3.4's
:func:`functools.lru_cache` decorator, but the functools approach does
not support the same cache strategy modification, nor does it support
sharing the cache object across multiple functions.

.. autofunction:: boltons.cacheutils.cachedproperty

Threshold-bounded Counting
--------------------------

.. autoclass:: boltons.cacheutils.ThresholdCounter
   :members:
