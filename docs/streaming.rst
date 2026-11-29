Streaming & Iteration
=====================

.. versionadded:: 19.10.0

.. automodule:: glom.streaming

.. contents:: Contents
   :local:

.. autoclass:: glom.Iter

   .. automethod:: map
   .. automethod:: filter
   .. automethod:: chunked
   .. automethod:: split
   .. automethod:: flatten
   .. automethod:: unique
   .. automethod:: limit
   .. automethod:: slice
   .. automethod:: takewhile
   .. automethod:: dropwhile
   .. automethod:: all
   .. automethod:: first

Reusable Prepared Streams
-------------------------

A long-running process that applies the same :class:`~glom.Iter` rule
again and again can prepare that rule once with
:meth:`~glom.Glommer.prepare`. The prepared object is then handed to
:meth:`~glom.Glommer.stream` (or :meth:`~glom.Glommer.glom`) for every
run.

Each run pins the type registration in effect when it is opened, so
changing a registered handler afterwards never disturbs a stream that
is already open -- even a lazy stream whose first row has not been
pulled yet -- while a stream opened afterwards uses the new handlers.
Snapshots are shared per registration version rather than copied per
stream, and a rule's handler lookups bind once per target type, so
growing a page from a hundred rows to ten thousand does not add any
``Iter`` iteration or path-access handler lookups.

.. code-block:: python

    glommer = Glommer()
    prepared = glommer.prepare(Iter().map('quote'))

    first = glommer.stream(rows, prepared, scope={'tenant': 'east'})

    glommer.register(Row, get=Row.new_quote)  # swap versions safely

    second = glommer.stream(rows, prepared, scope={'tenant': 'west')

