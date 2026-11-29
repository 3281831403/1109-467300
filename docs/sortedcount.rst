.. automodule:: sortedcontainers.sortedcount


SortedCount
...........

.. autoclass:: sortedcontainers.SortedCount
   :show-inheritance:

   .. automethod:: __init__
   .. autoattribute:: limit
   .. automethod:: add
   .. automethod:: update
   .. automethod:: subtract
   .. automethod:: try_subtract
   .. automethod:: can_subtract
   .. automethod:: overwrite
   .. automethod:: view
   .. automethod:: kth
   .. automethod:: rank_interval
   .. automethod:: count
   .. automethod:: runs
   .. automethod:: __len__
   .. automethod:: __getitem__
   .. automethod:: __iter__
   .. automethod:: __repr__
   .. automethod:: _check


SortedCountView
...............

.. autoclass:: sortedcontainers.SortedCountView
   :show-inheritance:

   .. autoattribute:: limit
   .. automethod:: kth
   .. automethod:: rank_interval
   .. automethod:: count
   .. automethod:: runs
   .. automethod:: view
   .. automethod:: __len__
   .. automethod:: __getitem__
   .. automethod:: __iter__
   .. automethod:: __repr__
   .. automethod:: _check


CountUnderflow
..............

.. autoclass:: sortedcontainers.CountUnderflow
   :show-inheritance:

   .. autoattribute:: index


RankInterval
............

.. autoclass:: sortedcontainers.RankInterval
   :show-inheritance:

   .. autoattribute:: start
   .. autoattribute:: stop
   .. autoattribute:: length
