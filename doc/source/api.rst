===============
 API Reference
===============

Retry Main API
--------------

.. autofunction:: tenacity.retry
   :noindex:

.. autoclass:: tenacity.Retrying
   :members:

.. autoclass:: tenacity.AsyncRetrying
   :members:

.. autoclass:: tenacity.tornadoweb.TornadoRetrying
   :members:

.. autoclass:: tenacity.RetryCallState
   :members:

After Functions
---------------

Those functions can be used as the `after` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.after
   :members:

Before Functions
----------------

Those functions can be used as the `before` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.before
   :members:

Before Sleep Functions
----------------------

Those functions can be used as the `before_sleep` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.before_sleep
   :members:

Nap Functions
-------------

Those functions can be used as the `sleep` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.nap
   :members:

Retry Functions
---------------

Those functions can be used as the `retry` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.retry
   :members:

Stop Functions
--------------

Those functions can be used as the `stop` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.stop
   :members:

Wait Functions
--------------

Those functions can be used as the `wait` keyword argument of
:py:func:`tenacity.retry`.

.. automodule:: tenacity.wait
   :members:

Cross-process Handover
----------------------

A collection run can be handed from one process to the next while a confirmed
failure is being waited on and before the next read is issued. Build a
:class:`~tenacity.HandoverEngine` (or
:class:`~tenacity.AsyncHandoverEngine`) around a ``Retrying`` /
``AsyncRetrying`` controller and a source-side read registry. The new process
takes over with the :class:`~tenacity.Handover` record, the scheduler's
:class:`~tenacity.SchedulePlan` credentials and the confirmed downtime, then
continues the same read sequence. A wait credential that belongs to another
run raises :class:`~tenacity.PlanMismatch` before any waiting, lookup or
request.

.. automodule:: tenacity.handover
   :members:
