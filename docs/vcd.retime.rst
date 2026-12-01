==============
``vcd.retime``
==============

.. automodule:: vcd.retime

Re-time a 1 ns VCD onto a 10 ns grid under signed work orders. Each original
edge keeps its signal, 1 ns timestamp, same-time ordinal, and value; the
original VCD is opened read-only and never rewritten. Tickets are closed
intervals of allowed output times, and signatures require two edges to share
an output tick or stay at least one tick apart. The solver minimizes total
absolute movement, breaking ties in original submission order.

Data model
----------

.. autoclass:: EdgeId
   :members:

.. autoclass:: Ticket
   :members:

.. autoclass:: Edge
   :members:

.. autoclass:: Constraint
   :members:

.. autoclass:: Relation
   :members:

.. autoclass:: WorkOrder
   :members:

.. autoclass:: Placement
   :members:

.. autoclass:: Roll
   :members:

.. autoclass:: InfeasibleWorkOrder
   :members:

Workflow
--------

.. autofunction:: parse_waveform

.. autofunction:: apply_json_work_order

.. autofunction:: solve

.. autofunction:: write_roll

.. autofunction:: verify_roll

.. autofunction:: manifest

.. autofunction:: render_manifest

.. autofunction:: parse_edge_id
