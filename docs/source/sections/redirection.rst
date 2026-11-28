.. _redirection:

Redirection
===========

sh can redirect the STDOUT and STDERR of a process to many different types of
targets, using the :ref:`_out <out>` and :ref:`_err <err>` special kwargs.

Filename
--------

If a string is used, it is assumed to be a filename.  The filename is opened as
"wb", meaning truncate-write and binary mode.

.. code-block:: python

    import sh
    sh.ifconfig(_out="/tmp/interfaces")

.. seealso:: :ref:`faq_append`

File-like Object
----------------

You may also use any object that supports ``.write(data)``, like
:class:`io.StringIO`:

.. code-block:: python

    import sh
    from io import StringIO

    buf = StringIO()
    sh.ifconfig(_out=buf)
    print(buf.getvalue())

.. _red_func:

Function Callback
-----------------

A callback function may also be used as a target.  The function must conform to
one of three signatures:

.. py:function:: fn(data)
    :noindex:

    The function takes just the chunk of data from the process.

.. py:function:: fn(data, stdin_queue)
    :noindex:

    In addition to the previous signature, the function also takes a
    :class:`queue.Queue`, which may be used to communicate programmatically with
    the process.

.. py:function:: fn(data, stdin_queue, process)
    :noindex:

    In addition to the previous signature, the function takes a
    :class:`weakref.ref` to the :ref:`OProc <oproc_class>` object.

.. seealso:: :ref:`callbacks`

.. seealso:: :ref:`tutorial2`

Byte Interval (Staged Output)
-----------------------------

.. versionadded:: 2.5.0

For schedulers that hand every job a byte interval of a preallocated staging
file, ``_out`` and ``_err`` also accept a :class:`sh.RangeRedirect`.  It names an
existing regular file, either by path or by an already-open, writable,
non-append file handle, plus a half-open interval ``[start, end)``:

.. code-block:: python

    import sh

    with open("diagnostic.bin", "rb+", buffering=0) as diag:
        sh.my_converter(
            _out=sh.RangeRedirect("data.bin", 0, 16),
            _err=sh.RangeRedirect(diag, 16, 32),
        )

Output is written with ``pwrite``, so the interval is filled in place and the
borrowed handle's read/write position is never moved.  Bytes outside the interval
are left exactly as they were.

Before the child process is started, the interval is *reserved*.  Two
reservations on the same file overlap-conflict, and the conflicting caller gets a
:class:`sh.RangeConflictError` *before* any output is written.  Non-overlapping
intervals on the same file may be written at the same time.  Reservations are
keyed by the file's identity rather than its name, so a reservation follows the
bytes even if the file is renamed while the job runs.

An interval that runs out of room keeps the prefix that fit, drops the rest, and
reports the overflow through ``RunningCommand.overflowed`` and
``RunningCommand.overflowed_streams`` (``"out"`` and/or ``"err"``), even when the
converter exits with ``0``.

Sharing one interval between both streams of a single call requires an explicit
merge on both streams:

.. code-block:: python

    sh.my_converter(
        _out=sh.RangeRedirect("data.bin", 0, 16),
        _err=sh.RangeRedirect(diag, 0, 16),
        _out_merge=True,
        _err_merge=True,
    )

When merged, stdout and stderr are streamed through one sink so the bytes land in
the interval in the exact order the child wrote them.  Only exactly-equal
intervals may be merged; partially overlapping intervals in the same call are
rejected even when merge is requested.
