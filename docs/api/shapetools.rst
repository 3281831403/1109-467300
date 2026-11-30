Shape Tools
===========

ndindex contains several helper functions for working with and manipulating
array shapes.

Functions
---------

.. autofunction:: ndindex.iter_indices

.. autofunction:: ndindex.broadcast_shapes

Named-Axis Auditing
-------------------

These functions broadcast shapes by axis name instead of by dimension. They
are useful when several reports use the same physical arrays with different
output axis orders, and when the interpretation of a physical axis is not yet
fixed.

.. autofunction:: ndindex.audit_shapes

.. autofunction:: ndindex.broadcast_axis_names

.. autoclass:: ndindex.NamedShape

.. autoclass:: ndindex.Source

.. autoclass:: ndindex.Report

.. autoclass:: ndindex.ShapeAuditResult

.. autoexception:: ndindex.NamedShapeError

Exceptions
----------

These are some custom exceptions that are raised by the above functions. Note
that most of the other functions in ndindex will raise `IndexError` (if the
index would be invalid), or `TypeError` or `ValueError` (if the input types or
values are incorrect).

.. autoexception:: ndindex.BroadcastError

.. autoexception:: ndindex.AxisError
