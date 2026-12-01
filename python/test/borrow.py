import gc
import threading
import time

import numpy as np
import pytest

from . import tmpfiles, testdata

import segyio


def open_small(**kwargs):
    return segyio.open(testdata / "small.sgy", **kwargs)


def borrow(workspace, index, **kwargs):
    return workspace(index, **kwargs)


def ref_counts(workspace):
    with workspace._condition:
        return [slot.pins for slot in workspace._slots]


def test_borrow_returns_readonly_view_of_fixed_buffers():
    with open_small() as f:
        b = f.trace.borrow
        assert b.capacity == 2
        assert b.free == 2

        tr = b(2)
        try:
            assert np.array_equal(tr, f.trace[2])
            assert not tr.flags.writeable
            with pytest.raises(ValueError):
                tr[0] = 0

            assert tr.traceno == 2
            assert tr.index == 2
            assert np.array_equal(tr.samples, f.samples)
        finally:
            tr.release()

        assert b.free == 2


def test_borrow_by_subscript_and_context_manager():
    with open_small() as f:
        b = f.trace.borrow
        tr = b[2]
        assert tr.traceno == 2
        tr.release()

        with f.trace.borrow as borrowed:
            a = borrowed(2)
            c = borrowed(3)
            assert a.traceno == 2
            assert c.traceno == 3
        assert b.free == 2


def test_borrow_two_traces_and_sliced_view_pins_slot():
    with open_small() as f:
        b = f.trace.borrow
        a = b(2)
        c = b(3)

        # Hand a zero-copy slice of trace 2 to another consumer, then return
        # both full arrays. The slice must keep its slot reserved.
        odd = a[1::2]
        reversed_view = a[::-1]
        a.release()
        c.release()

        assert b.free == 1
        assert np.array_equal(odd, f.trace[2][1::2])
        assert np.array_equal(reversed_view, f.trace[2][::-1])
        assert odd.base is a
        assert odd.traceno == 2
        assert np.array_equal(odd.samples, f.samples[1::2])

        # The slot holding trace 2 is still busy; trace 0 can use the other.
        d = b(0)
        assert d.traceno == 0
        d.release()

        del odd
        del reversed_view
        gc.collect()
        assert b.free == 2


def test_borrow_full_arrays_returned_but_view_keeps_slot():
    with open_small() as f:
        b = f.trace.borrow
        a = b(2)
        c = b(3)
        pinned = a[::2]
        a.release()
        c.release()

        assert b.free == 1

        # Only one slot is pinned, so a single new borrow is still possible;
        # the next one must report busy.
        d = b(4)
        assert d.traceno == 4
        with pytest.raises(segyio.TraceBusyError):
            b(5, wait=False)

        del pinned
        gc.collect()
        assert b.free == 1

        d.release()
        assert b.free == 2

        e = b(4)
        assert e.traceno == 4
        e.release()


def test_independent_copy_releases_slot():
    with open_small() as f:
        b = f.trace.borrow
        a = b(2)
        c = b(3)
        copy = a.copy()
        ncopy = np.copy(a)
        assert not np.shares_memory(copy, a)
        assert copy.flags.writeable

        a.release()
        c.release()
        assert b.free == 2

        d = b(0)
        assert d.traceno == 0
        d.release()

        assert np.array_equal(copy, ncopy)
        assert np.array_equal(copy, f.trace[2])


def test_cancelled_waiter_does_not_consume_slot():
    with open_small() as f:
        b = f.trace.borrow
        a = b(2)
        c = b(3)

        request = b.request(0)
        result = {}

        def wait():
            try:
                result["trace"] = request.wait()
            except segyio.TraceBorrowCancelled as exc:
                result["cancelled"] = exc

        thread = threading.Thread(target=wait)
        thread.start()
        for _ in range(100):
            if b.waiters:
                break
            time.sleep(0.01)
        assert b.waiters == (0,)

        assert request.cancel()
        thread.join(5)
        assert not thread.is_alive()
        assert isinstance(result["cancelled"], segyio.TraceBorrowCancelled)

        # Cancel must not hand any slot to the cancelled request.
        a.release()
        assert b.free == 1

        # A later request gets the genuinely freed slot, while trace 1 from
        # an unrelated borrower is untouched.
        other = b(1)
        assert other.traceno == 1
        pending = b.request(0)
        pending_thread = threading.Thread(target=lambda: result.update(
            second=pending.wait()))
        pending_thread.start()
        for _ in range(100):
            if b.waiters:
                break
            time.sleep(0.01)
        c.release()
        pending_thread.join(5)
        assert not pending_thread.is_alive()
        assert result["second"].traceno == 0
        assert other.traceno == 1

        result["second"].release()
        other.release()


def test_cancel_pending_request_then_real_slot_reuse():
    with open_small() as f:
        b = f.trace.borrow
        held = [b(2), b(3)]

        request = b.request(0)
        request.cancel()
        with pytest.raises(segyio.TraceBorrowCancelled):
            request.wait()

        held[1].release()
        got = b.request(0).wait()
        assert got.traceno == 0
        got.release()
        held[0].release()
        assert b.free == 2


def test_borrow_after_cancelled_consumer_and_finished_iteration():
    with open_small() as f:
        b = f.trace.borrow

        a = b(2)
        c = b(3)
        odd = a[1::2]
        a.release()
        c.release()

        # An ordinary trace iteration (with its own double buffer) must not
        # disturb borrowed data.
        _ = list(f.trace[0:5])

        request = b.request(0)
        request.cancel()

        assert np.array_equal(odd, f.trace[2][1::2])
        assert odd.traceno == 2

        del odd
        gc.collect()
        assert b.free == 2

        fresh = b(0)
        assert fresh.traceno == 0
        fresh.release()
        assert b.free == 2


def test_borrow_busy_and_timeout():
    with open_small() as f:
        b = f.trace.borrow
        a = b(0)
        c = b(1)

        with pytest.raises(segyio.TraceBusyError):
            b(2, wait=False)

        assert b.try_borrow(2) is None
        with pytest.raises(segyio.TraceBorrowTimeout):
            b(2, timeout=0.01)

        a.release()
        c.release()
        assert b.free == 2


def test_borrow_negative_index():
    with open_small() as f:
        b = f.trace.borrow
        tr = b(-1)
        try:
            assert tr.traceno == len(f.trace) - 1
            assert np.array_equal(tr, f.trace[-1])
        finally:
            tr.release()

        with pytest.raises(IndexError):
            b(len(f.trace), wait=False)


def test_borrow_state_after_release_keeps_view_content():
    with open_small() as f:
        b = f.trace.borrow
        expected = np.copy(f.trace[2])

        a = b(2)
        view = a[::-1][:10]
        a.release()
        del a
        gc.collect()

        # Re-reading another trace must not overwrite the pinned slot.
        other = b(3)
        other.release()
        gc.collect()

        assert view.traceno == 2
        assert np.array_equal(view, expected[::-1][:10])
        assert view.flags.writeable is False

        del view
        gc.collect()
        assert b.free == 2


def test_context_manager_release():
    with open_small() as f:
        b = f.trace.borrow
        with b(0) as tr:
            assert tr.traceno == 0
        assert b.free == 2


def test_regular_trace_interface_unchanged():
    with open_small() as f:
        first = f.trace[0]
        second = f.trace[0]
        assert first is not second
        assert np.array_equal(first, second)
        assert first.flags.writeable
