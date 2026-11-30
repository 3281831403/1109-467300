
API Reference
=============

.. module:: aiosqlite

Connection
----------

.. autofunction:: connect

.. autoclass:: Connection
    :special-members: __aenter__, __aexit__, __await__

Cursors
-------

.. autoclass:: aiosqlite.cursor.Cursor
    :special-members: __aiter__, __anext__, __aenter__, __aexit__

Step Budgets
------------

Long-running reads can claim a cumulative cap on the number of SQLite
virtual-machine steps they take.  Budgets are created on a connection and
passed to ``execute`` and the ``fetch*`` methods through the ``budget``
parameter; the same connection can host several independent budgets at once.

.. autoclass:: aiosqlite.StepBudget
    :members:

.. autoclass:: aiosqlite.StopReason
    :members:

.. autoexception:: aiosqlite.StepBudgetError
    :members:

.. autoexception:: aiosqlite.StepBudgetExceeded
    :members:

.. autoexception:: aiosqlite.StepBudgetCancelled
    :members:

Errors
------

.. autoexception:: Warning
    :members:

.. autoexception:: Error
    :members:

.. autoexception:: DatabaseError
    :members:

.. autoexception:: IntegrityError
    :members:

.. autoexception:: ProgrammingError
    :members:

.. autoexception:: OperationalError
    :members:

.. autoexception:: NotSupportedError
    :members:

Advanced
--------

.. autofunction:: register_adapter

.. autofunction:: register_converter

