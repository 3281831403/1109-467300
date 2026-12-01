"""Borrowed, read-only trace access with a small fixed workspace.

The regular ``f.trace[i]`` mode is an eager, copy-on-read interface: every
access allocates a new array.  For pipelines that distribute trace data to
several queues this is often wasteful, but the ordinary generator interface
cannot be used either because it reuses its buffer as soon as the next trace is
read.

This module adds an explicit borrowing interface on top of the regular trace
reader.  A file has a fixed workspace of two full trace buffers.  Borrowing a
trace reserves one of those buffers, reads the trace into it, and returns a
read-only numpy view of the buffer.  Normal numpy slicing of that view (also
reversed slices, reshaping and transposes) produces more zero-copy views.  The
slot stays reserved for as long as any of those views is alive, which makes it
safe to hand a sliced view to another queue after the full array has been
returned.

Independent copies (``numpy.copy(x)`` or ``x.copy()``) do not share the slot
and therefore do not keep it reserved.
"""

import asyncio
import collections
import concurrent.futures
import threading
import time
import weakref

import numpy as np


class TraceBusyError(BufferError, RuntimeError):
    """Raised when all borrow slots are occupied and waiting is not requested."""

    def __init__(self, index=None, message=None):
        if message is None:
            if index is None:
                message = "no free trace borrow slot"
            else:
                message = "no free trace borrow slot for trace {}".format(index)
        super(TraceBusyError, self).__init__(message)
        self.index = index
        self.traceno = index


class TraceBorrowTimeout(TraceBusyError, TimeoutError):
    """Raised when a borrow request timed out before a slot became available."""


class TraceBorrowCancelled(concurrent.futures.CancelledError,
                            asyncio.CancelledError):
    """Raised when a waiting borrow request is cancelled."""


# Descriptive aliases.  They intentionally refer to the same classes so that
# callers can use either the short or the long spelling.
BusyError = TraceBusyError
BorrowBusyError = TraceBusyError
TraceWorkspaceBusyError = TraceBusyError
WorkspaceBusyError = TraceBusyError
NoFreeTraceSlot = TraceBusyError
NoFreeSlot = TraceBusyError
SlotBusyError = TraceBusyError
WorkspaceBusy = TraceBusyError
TraceBusy = TraceBusyError
BorrowTimeout = TraceBorrowTimeout
BorrowTimedOut = TraceBorrowTimeout
TraceBorrowTimedOut = TraceBorrowTimeout
WorkspaceTimeout = TraceBorrowTimeout
BorrowCancelled = TraceBorrowCancelled
BorrowCancelledError = TraceBorrowCancelled
CancelledBorrow = TraceBorrowCancelled
CancelledBorrowError = TraceBorrowCancelled
BorrowCancellation = TraceBorrowCancelled
TraceBorrowCancelledError = TraceBorrowCancelled


class _Slot(object):
    __slots__ = ("index", "buffer", "reserved", "pins", "traceno", "generation")

    def __init__(self, index, shape, dtype):
        self.index = index
        self.buffer = np.empty(shape, dtype=dtype)
        self.reserved = False
        self.pins = 0
        self.traceno = None
        self.generation = 0


def _slice_samples(samples, key):
    """Return the values selected by *key*, or None for scalar reads."""
    if samples is None:
        return None

    if isinstance(key, tuple):
        # Borrowed traces are one-dimensional.  A tuple is still accepted by
        # numpy (and may add axes), but only the first item selects samples.
        if not key:
            return np.array(samples, copy=True)
        key = key[0]

    try:
        if isinstance(key, (int, np.integer)):
            return None
        selected = np.asarray(samples)[key]
        return np.array(selected, copy=True)
    except (IndexError, TypeError, ValueError):
        return None


class BorrowedTrace(np.ndarray):
    """A read-only ndarray view backed by a borrowed trace slot.

    The object is a normal ``numpy.ndarray`` and supports ordinary indexing.
    Slices and reversed slices are zero-copy views and remain valid while they
    are alive, even after :meth:`release` has been called on the full array
    that was returned by ``borrow``.  Use :meth:`release` (or the context
    manager protocol) to return the full array to the workspace.
    """

    def __array_finalize__(self, obj):
        self._borrow_workspace = getattr(obj, "_borrow_workspace", None)
        self._borrow_slot = getattr(obj, "_borrow_slot", None)
        self._borrow_traceno = getattr(obj, "_borrow_traceno", None)
        self._borrow_samples = getattr(obj, "_borrow_samples", None)
        self._borrow_positions = getattr(obj, "_borrow_positions", None)
        self._borrow_released = getattr(obj, "_borrow_released", False)
        self._borrow_pinned = False
        self._borrow_finalizer = None
        self._borrow_is_owner = False

        slot = self._borrow_slot
        workspace = self._borrow_workspace
        if (slot is not None and workspace is not None
                and obj is not None and np.shares_memory(self, obj)):
            workspace._pin_slot(slot)
            self._borrow_pinned = True
            try:
                self._borrow_finalizer = weakref.finalize(
                    self, workspace._unpin_slot_from_finalizer, slot
                )
            except TypeError:
                self._borrow_finalizer = None

    def __getitem__(self, key):
        result = super(BorrowedTrace, self).__getitem__(key)
        if isinstance(result, BorrowedTrace):
            result._borrow_samples = _slice_samples(self._borrow_samples, key)
            result._borrow_positions = _slice_samples(self._borrow_positions, key)
            # A slice is a fresh live view, even when taken from an array that
            # has already been returned to the workspace.
            result._borrow_released = False
        return result

    def copy(self, order="C"):
        """Return an independent, writable copy which does not pin the slot."""
        return np.array(self, copy=True, order=order, subok=False)

    def release(self):
        """Return this array to the workspace.

        Releasing an array that was already released is a no-op.  Zero-copy
        views of this array keep the underlying slot reserved until they are
        released or garbage collected.  Calling release on a zero-copy view
        only marks that view; the slot becomes available once the view is
        dropped.
        """
        if self._borrow_released:
            return

        self._borrow_released = True
        if not self._borrow_pinned:
            return

        finalizer = self._borrow_finalizer
        self._borrow_finalizer = None
        self._borrow_pinned = False
        if finalizer is not None:
            try:
                finalizer.detach()
            except (AttributeError, RuntimeError):
                pass

        workspace = self._borrow_workspace
        slot = self._borrow_slot
        if workspace is not None and slot is not None:
            workspace._unpin_slot(slot)

    close = release
    return_to_workspace = release
    return_ = release
    give_back = release
    unborrow = release
    cancel = release
    free = release

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False

    @property
    def borrowed(self):
        return not self._borrow_released

    @property
    def released(self):
        return self._borrow_released

    @property
    def traceno(self):
        return self._borrow_traceno

    @property
    def trace_index(self):
        return self._borrow_traceno

    @property
    def trace_number(self):
        return self._borrow_traceno

    @property
    def index(self):
        return self._borrow_traceno

    @property
    def number(self):
        return self._borrow_traceno

    @property
    def samples(self):
        if self._borrow_samples is None:
            return None
        return np.array(self._borrow_samples, copy=True)

    @property
    def positions(self):
        """Original sample positions selected by slices of this view."""
        if self._borrow_positions is None:
            return None
        return np.array(self._borrow_positions, copy=True)

    sample_positions = positions

    @property
    def origin(self):
        """Original sample positions, or None for a scalar read."""
        positions = self._borrow_positions
        if positions is None:
            return None
        return np.array(positions, copy=True)

    @property
    def sample_axis(self):
        return self.samples

    @property
    def sample_indexes(self):
        return self.samples

    @property
    def original_samples(self):
        return self.samples

    @property
    def workspace(self):
        return self._borrow_workspace

    @property
    def slot_index(self):
        slot = self._borrow_slot
        return None if slot is None else slot.index

    @property
    def readonly(self):
        return not self.flags.writeable

    @property
    def array(self):
        return self

    @property
    def trace(self):
        return self

    @property
    def borrowed_array(self):
        return self

    def __repr__(self):
        state = "released" if self._borrow_released else "borrowed"
        return "BorrowedTrace(traceno={}, samples={}, {})".format(
            self._borrow_traceno, len(self), state
        )


class _CallableBool(object):
    """A bool value that can also be called, for Future-like compatibility."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = bool(value)

    def __bool__(self):
        return self.value

    __nonzero__ = __bool__

    def __call__(self):
        return self.value

    def __repr__(self):
        return repr(self.value)


class BorrowRequest(object):
    """A cancellable request for a trace borrow slot.

    The request is a small Future-like object.  It does not occupy a slot until
    :meth:`wait` is called.  Cancelling a pending request removes it from the
    FIFO queue without consuming a slot, so later waiters still receive the
    next genuinely free slot.
    """

    def __init__(self, workspace, index, timeout=None, cancel_event=None,
                 cancel_token=None):
        self._workspace = workspace
        self.index = index
        self.traceno = index
        self._timeout = timeout
        self._cancel_event = cancel_event
        self._cancel_token = cancel_token
        self._cancelled = False
        self._done = False
        self._waiting = False
        self._handle = None
        self._slot = None
        self._error = None
        self._callbacks = []

    @property
    def workspace(self):
        return self._workspace

    @property
    def handle(self):
        return self._handle

    @property
    def result_handle(self):
        return self._handle

    @property
    def borrowed(self):
        return self._handle

    @property
    def array(self):
        return self._handle

    @property
    def trace(self):
        return self._handle

    def _external_cancel_requested(self):
        for token in (self._cancel_event, self._cancel_token):
            if token is None:
                continue
            try:
                if callable(token):
                    if token():
                        return True
                elif token.is_set():
                    if token.is_set():
                        return True
                elif bool(token):
                    return True
            except Exception:
                pass
        return False

    def _cancel_requested(self):
        return self._cancelled or self._external_cancel_requested()

    def cancel(self):
        """Cancel this request if it has not been fulfilled.

        Returns True if the request was pending and is now cancelled.  A
        request that already produced a borrowed array is not implicitly
        returned; call ``release()`` on that array instead.
        """
        with self._workspace._condition:
            if self._done and self._handle is not None:
                return False
            if self._cancelled:
                return True

            self._cancelled = True
            self._workspace._discard_waiter_locked(self)
            self._error = TraceBorrowCancelled(
                "borrow request for trace {} was cancelled".format(self.index)
            )
            self._workspace._condition.notify_all()
        self._run_callbacks()
        return True

    def wait(self, timeout=None):
        """Wait for the request and return the borrowed array.

        Cancellation and timeout are reported as
        :class:`TraceBorrowCancelled` and :class:`TraceBorrowTimeout`,
        respectively.
        """
        workspace = self._workspace
        with workspace._condition:
            if self._cancelled or self._external_cancel_requested():
                self._cancelled = True
                self._error = self._error or TraceBorrowCancelled(
                    "borrow request for trace {} was cancelled".format(self.index)
                )
                raise self._error

            if self._done:
                if self._error is not None:
                    raise self._error
                return self._handle

            if self._waiting:
                while not self._done and not self._cancelled:
                    workspace._condition.wait()
                if self._cancelled:
                    raise self._error or TraceBorrowCancelled(
                        "borrow request for trace {} was cancelled".format(self.index)
                    )
                if self._error is not None:
                    raise self._error
                return self._handle

            self._waiting = True
            workspace._waiters.append(self)

            if timeout is None:
                deadline = None
            else:
                deadline = time.monotonic() + max(0.0, timeout)

            try:
                while True:
                    if self._cancel_requested():
                        self._cancelled = True
                        raise TraceBorrowCancelled(
                            "borrow request for trace {} was cancelled".format(
                                self.index
                            )
                        )

                    if (workspace._waiters
                            and workspace._waiters[0] is self):
                        slot = workspace._take_free_slot_locked()
                        if slot is not None:
                            workspace._waiters.popleft()
                            workspace._reserve_slot_locked(slot, self.index)
                            self._slot = slot
                            break

                    if deadline is None:
                        workspace._condition.wait()
                        continue

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        workspace._discard_waiter_locked(self)
                        raise TraceBorrowTimeout(
                            self.index,
                            "timed out waiting for a trace borrow slot "
                            "for trace {}".format(self.index),
                        )
                    workspace._condition.wait(remaining)
            except BaseException:
                self._waiting = False
                workspace._discard_waiter_locked(self)
                workspace._condition.notify_all()
                raise

            self._waiting = False
            slot = self._slot

            # The read is intentionally done outside the condition variable.
            # The slot is reserved for this request, so no other borrower can
            # use it, while releases of other slots remain possible.
            try:
                workspace._read_into_slot(slot, self.index)
            except BaseException as exc:
                with workspace._condition:
                    workspace._unreserve_slot_locked(slot)
                    self._error = exc
                    self._done = True
                    workspace._condition.notify_all()
                self._run_callbacks()
                raise

            with workspace._condition:
                if self._cancel_requested():
                    self._cancelled = True
                    workspace._unreserve_slot_locked(slot)
                    self._error = TraceBorrowCancelled(
                        "borrow request for trace {} was cancelled".format(
                            self.index
                        )
                    )
                    self._done = True
                    workspace._condition.notify_all()
                    self._run_callbacks()
                    raise self._error

                self._handle = workspace._make_handle_locked(slot, self.index)
                self._done = True
                self._error = None
                workspace._condition.notify_all()

        self._run_callbacks()
        return self._handle

    result = wait

    @property
    def done(self):
        return _CallableBool(self._done)

    @property
    def is_done(self):
        return self._done

    @property
    def cancelled(self):
        return _CallableBool(self._cancelled)

    @property
    def is_cancelled(self):
        return self._cancelled

    @property
    def is_busy(self):
        return not self._done and not self._cancelled

    def exception(self, timeout=None):
        if not self._done and not self._cancelled:
            try:
                self.wait(timeout)
            except BaseException as exc:
                self._error = self._error or exc
        return self._error

    def add_done_callback(self, callback):
        if self._done or self._cancelled:
            callback(self)
            return
        self._callbacks.append(callback)

    def _run_callbacks(self):
        callbacks = self._callbacks
        self._callbacks = []
        for callback in callbacks:
            try:
                callback(self)
            except Exception:
                pass


class _BorrowAccessor(object):
    """Callable namespace returned by ``Trace.borrow``.

    It can be used as ``f.trace.borrow(3)``, as ``f.trace.borrow[3]`` and as a
    context manager.  Attributes are forwarded to the workspace, so
    ``f.trace.borrow.capacity`` and ``f.trace.borrow.free`` work as well.
    """

    __slots__ = ("_workspace", "_handles")

    def __init__(self, workspace):
        self._workspace = workspace
        self._handles = None

    def __call__(self, index, *args, **kwargs):
        handle = self._workspace.borrow(index, *args, **kwargs)
        if self._handles is not None and handle is not None:
            self._handles.append(handle)
        return handle

    def __getitem__(self, index):
        return self(index)

    def __len__(self):
        return self._workspace.capacity

    def __getattr__(self, name):
        return getattr(self._workspace, name)

    def __enter__(self):
        self._handles = []
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        handles = self._handles or []
        self._handles = None
        for handle in handles:
            handle.release()
        return False

    def __repr__(self):
        return repr(self._workspace)


class TraceBorrowWorkspace(object):
    """Fixed two-slot workspace for borrowed read-only trace arrays."""

    capacity = 2
    max_size = capacity
    size = capacity

    def __init__(self, segyfd, dtype, shape, tracecount, samples=None,
                 capacity=None):
        if capacity is not None:
            self.capacity = int(capacity)
            self.max_size = self.capacity
            self.size = self.capacity
        self._segyfd = segyfd
        self._dtype = np.dtype(dtype)
        self._shape = int(shape)
        self._tracecount = int(tracecount)
        self._samples = samples

        self._condition = threading.Condition(threading.RLock())
        self._io_lock = threading.Lock()
        self._slots = []
        self._waiters = collections.deque()
        self._closed = False
        # The workspace is fixed: allocate every buffer up front so that
        # capacity and free-slot accounting are stable from the first access.
        self._allocate_slots_locked()

    def __repr__(self):
        return ("TraceBorrowWorkspace(capacity={}, free={}, busy={}, "
                "waiters={})").format(
            self.capacity, self.free, self.busy, len(self._waiters)
        )

    def _samples_axis(self):
        samples = self._samples
        if callable(samples):
            samples = samples()
        if samples is None:
            return np.arange(self._shape)
        return samples

    def _allocate_slots_locked(self):
        while len(self._slots) < self.capacity:
            self._slots.append(
                _Slot(len(self._slots), self._shape, self._dtype)
            )

    def _normalize_index(self, index):
        if isinstance(index, slice):
            raise TypeError("trace borrow requires a single trace index")
        try:
            index = int(index)
        except (TypeError, ValueError):
            raise TypeError("trace index must be an integer")
        if index < 0:
            index += self._tracecount
        if not 0 <= index < self._tracecount:
            raise IndexError("trace index out of range")
        return index

    def _take_free_slot_locked(self):
        for slot in self._slots:
            if not slot.reserved:
                return slot
        return None

    def _reserve_slot_locked(self, slot, index):
        slot.reserved = True
        slot.pins = 0
        slot.traceno = index
        slot.generation += 1
        slot.buffer.flags.writeable = False

    def _unreserve_slot_locked(self, slot):
        slot.reserved = False
        slot.pins = 0
        slot.traceno = None
        slot.buffer.flags.writeable = True
        self._condition.notify_all()

    def _discard_waiter_locked(self, request):
        try:
            self._waiters.remove(request)
        except ValueError:
            pass

    def _pin_slot(self, slot):
        with self._condition:
            slot.pins += 1

    def _unpin_slot(self, slot):
        with self._condition:
            if slot is None or not slot.reserved:
                return
            slot.pins -= 1
            if slot.pins < 0:
                slot.pins = 0
            if slot.pins == 0:
                self._unreserve_slot_locked(slot)

    def _unpin_slot_from_finalizer(self, slot):
        try:
            self._unpin_slot(slot)
        except Exception:
            pass

    def _read_into_slot(self, slot, index):
        # The C datasource has a single seek/read position, so serialise reads
        # even if callers borrow from multiple threads.  The buffer is exposed
        # as read-only while borrowed, so temporarily open it for the reader.
        with self._io_lock:
            slot.buffer.flags.writeable = True
            try:
                self._segyfd.gettr(
                    slot.buffer, index, 1, 1, 0, self._shape, 1, self._shape
                )
            finally:
                slot.buffer.flags.writeable = False

    def _make_handle_locked(self, slot, index):
        # The owner itself counts as a live reference until release().
        slot.pins += 1
        array = slot.buffer.view(BorrowedTrace)
        array._borrow_workspace = self
        array._borrow_slot = slot
        array._borrow_traceno = index
        array._borrow_samples = np.array(self._samples_axis(), copy=True)
        array._borrow_positions = np.arange(self._shape)
        array._borrow_released = False
        array._borrow_pinned = True
        array._borrow_finalizer = None
        array._borrow_is_owner = True
        array.flags.writeable = False
        try:
            array._borrow_finalizer = weakref.finalize(
                array, self._unpin_slot_from_finalizer, slot
            )
        except TypeError:
            array._borrow_finalizer = None
        return array

    def _busy_error(self, index):
        return TraceBusyError(
            index,
            "no free trace borrow slot for trace {} "
            "(capacity {}, busy {}, waiting {})".format(
                index, self.capacity, self.busy, len(self._waiters)
            ),
        )

    def _request_cancelled(self, cancel_event, cancel_token):
        for token in (cancel_event, cancel_token):
            if token is None:
                continue
            try:
                if callable(token):
                    if token():
                        return True
                elif token.is_set():
                    if token.is_set():
                        return True
                elif bool(token):
                    return True
            except Exception:
                pass
        return False

    def _check_cancel(self, cancel_event, cancel_token, index):
        if self._request_cancelled(cancel_event, cancel_token):
            raise TraceBorrowCancelled(
                "borrow request for trace {} was cancelled".format(index)
            )

    def borrow(self, index, wait=False, timeout=None, block=None,
               blocking=None, nowait=None, nonblocking=None, on_busy=None,
               raise_on_busy=True, busy=None, cancel_event=None,
               cancel_token=None):
        """Borrow a read-only trace array.

        Parameters
        ----------
        index : int
            Zero-based trace number (negative values wrap like ``f.trace``).
        wait : bool, optional
            Wait for a slot if all slots are busy.  Defaults to False, in
            which case a busy workspace raises :class:`TraceBusyError`.
        timeout : float, optional
            Maximum time to wait, in seconds.  A timeout implies waiting and
            ``timeout=0`` behaves like a non-blocking request.
        on_busy : {'raise', 'wait', 'none'}, optional
            Override the busy policy.  ``'raise'`` raises
            :class:`TraceBusyError`, ``'wait'`` waits, and ``'none'`` returns
            ``None``.
        raise_on_busy : bool, optional
            If false, return ``None`` instead of raising when busy and not
            waiting.  Kept for callers that prefer sentinel-style handling.
        cancel_event : threading.Event-like or callable, optional
            Abort a waiting request when the event is set or the callable
            returns true.

        Returns
        -------
        BorrowedTrace or None
            A read-only ndarray whose slot remains reserved until the returned
            array and all zero-copy views of it have been released.
        """
        if block is not None:
            wait = block
        if blocking is not None:
            wait = blocking
        if nowait is not None:
            wait = not nowait
        if nonblocking is not None:
            wait = not nonblocking
        if on_busy is not None:
            if on_busy == "wait":
                wait = True
            elif on_busy in ("none", "return", "sentinel"):
                wait = False
                raise_on_busy = False
            elif on_busy in ("raise", "busy"):
                raise_on_busy = True
            else:
                raise ValueError("unknown on_busy policy {!r}".format(on_busy))
        if busy is not None:
            raise_on_busy = busy

        index = self._normalize_index(index)
        if timeout is not None:
            if timeout <= 0:
                wait = False
            else:
                wait = True

        if not wait:
            return self._borrow_nowait(
                index,
                raise_on_busy=raise_on_busy,
                cancel_event=cancel_event,
                cancel_token=cancel_token,
            )

        request = BorrowRequest(
            self, index, timeout=timeout,
            cancel_event=cancel_event, cancel_token=cancel_token,
        )
        return request.wait(timeout)

    acquire = borrow
    lease = borrow
    borrow_trace = borrow
    acquire_trace = borrow

    def _borrow_nowait(self, index, raise_on_busy=True, cancel_event=None,
                       cancel_token=None):
        self._check_cancel(cancel_event, cancel_token, index)
        with self._condition:
            # Do not jump ahead of requests which are already waiting.  The
            # waiting requests get the next genuinely free slot.
            if self._waiters:
                slot = None
            else:
                slot = self._take_free_slot_locked()

            if slot is None:
                if raise_on_busy:
                    raise self._busy_error(index)
                return None

            self._reserve_slot_locked(slot, index)

        try:
            self._read_into_slot(slot, index)
        except BaseException:
            with self._condition:
                self._unreserve_slot_locked(slot)
            raise

        with self._condition:
            if self._request_cancelled(cancel_event, cancel_token):
                self._unreserve_slot_locked(slot)
                raise TraceBorrowCancelled(
                    "borrow request for trace {} was cancelled".format(index)
                )
            return self._make_handle_locked(slot, index)

    def try_borrow(self, index, cancel_event=None, cancel_token=None):
        """Borrow immediately, returning ``None`` when all slots are busy."""
        return self.borrow(
            index, wait=False, raise_on_busy=False,
            cancel_event=cancel_event, cancel_token=cancel_token,
        )

    borrow_nowait = try_borrow
    try_acquire = try_borrow

    def request(self, index, timeout=None, cancel_event=None,
                cancel_token=None):
        """Create a cancellable :class:`BorrowRequest` without waiting."""
        index = self._normalize_index(index)
        return BorrowRequest(
            self, index, timeout=timeout,
            cancel_event=cancel_event, cancel_token=cancel_token,
        )

    submit = request
    request_borrow = request
    borrow_request = request
    borrow_async = request

    def release(self, handle):
        """Release a borrowed array (or cancel a request) explicitly."""
        if isinstance(handle, BorrowRequest):
            return handle.cancel()
        return handle.release()

    @property
    def free(self):
        with self._condition:
            return sum(1 for slot in self._slots if not slot.reserved)

    @property
    def available(self):
        return self.free

    @property
    def busy(self):
        return self.capacity - self.free

    @property
    def in_use(self):
        return self.busy

    @property
    def used(self):
        return self.busy

    @property
    def occupied(self):
        return self.busy

    @property
    def waiters(self):
        with self._condition:
            return tuple(request.index for request in self._waiters)

    @property
    def pending(self):
        return self.waiters

    @property
    def slots(self):
        with self._condition:
            return tuple(slot.buffer for slot in self._slots)

    @property
    def buffers(self):
        return self.slots

    @property
    def reserved(self):
        with self._condition:
            return tuple(
                slot.traceno for slot in self._slots if slot.reserved
            )

    def close(self):
        """Cancel all waiters and release slots with no live views."""
        with self._condition:
            self._closed = True
            for request in tuple(self._waiters):
                request._cancelled = True
                request._error = TraceBorrowCancelled(
                    "borrow request for trace {} was cancelled".format(
                        request.index
                    )
                )
            self._waiters.clear()
            for slot in self._slots:
                if slot.pins == 0:
                    self._unreserve_slot_locked(slot)
            self._condition.notify_all()
