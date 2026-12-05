"""Tests for resumable BulkFactTable deliveries."""

import tempfile
import unittest

import pygrametl
import pygrametl.drawntabletesting  # noqa: F401  (registers the module)
from pygrametl.tables import BulkFactTable
from tests import utilities


def readall(handle):
    if isinstance(handle, str):
        with open(handle, "rb") as f:
            return f.read()
    return handle.read()


def rowof(row):
    return "%s\t%s\t%s\t%s\t%s" % (
        row["bib"],
        row["cid"],
        row["did"],
        row["count"],
        row["profit"],
    )


class FakeReceiver(object):
    """A receiving system with configurable landing behavior.

    Every call is recorded, including the batch metadata carried by the file
    object (or filename) handed to the bulkloader.
    """

    def __init__(self):
        self.deliveries = []
        self.landed = {}
        self.on_delivery = None

    def __call__(self, name, attributes, fieldsep, rowsep, nullval, handle):
        data = readall(handle)
        batchid = getattr(handle, "batchid", None)
        rows = [line for line in data.decode("utf-8").split(rowsep) if line]
        index = len(self.deliveries)
        self.deliveries.append(
            {
                "batchid": batchid,
                "rownumbers": list(getattr(handle, "rownumbers", [])),
                "loadorder": list(getattr(handle, "loadorder", [])),
                "rows": rows,
                "handle": handle,
            }
        )
        self.landed[batchid] = self.land(index)
        if self.on_delivery is not None:
            self.on_delivery(index)
        return None

    def land(self, index):
        return 1


class BulkFactTableResumeTest(unittest.TestCase):
    def setUp(self):
        utilities.ensure_default_connection_wrapper()
        self.receiver = FakeReceiver()

    def tearDown(self):
        utilities.ensure_default_connection_wrapper()

    def table(self, bulksize=2, **kwargs):
        return BulkFactTable(
            name="facts",
            keyrefs=["bib", "cid", "did"],
            measures=["count", "profit"],
            bulkloader=self.receiver,
            bulksize=bulksize,
            receipts=self.receiver.landed.get,
            **kwargs
        )

    def test_lost_result_resumes_from_second_row_only(self):
        receiver = self.receiver
        table = self.table()
        receiver.land = lambda index: (
            [1]
            if index == 0
            else range(1, len(receiver.deliveries[index]["rows"]) + 1)
        )
        first = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        second = {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20}
        table.insert(first)
        table.insert(second)

        self.assertEqual(2, len(receiver.deliveries))
        self.assertEqual([1, 2], receiver.deliveries[0]["rownumbers"])
        self.assertEqual([1, 2], receiver.deliveries[0]["loadorder"])
        self.assertEqual([2], receiver.deliveries[1]["rownumbers"])
        self.assertEqual([2], receiver.deliveries[1]["loadorder"])
        self.assertEqual([rowof(second)], receiver.deliveries[1]["rows"])
        self.assertNotEqual(
            receiver.deliveries[0]["batchid"], receiver.deliveries[1]["batchid"]
        )
        self.assertEqual(0, table.awaitingrows)

    def test_reentrant_rows_a_c_and_d_are_separate_deliveries(self):
        receiver = self.receiver
        table = self.table(bulksize=1)
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        c = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        d = {"bib": 1, "cid": 1, "did": 5, "count": 5, "profit": 50}

        receiver.land = lambda index: [1]
        table.insert(a)
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual([rowof(a)], receiver.deliveries[0]["rows"])
        self.assertEqual([1], receiver.deliveries[0]["rownumbers"])
        self.assertEqual([1], receiver.deliveries[0]["loadorder"])

        # C has identical bytes to A but must be its own delivery.
        table.insert(c)
        table.insert(d)
        self.assertEqual(3, len(receiver.deliveries))
        self.assertEqual([rowof(c)], receiver.deliveries[1]["rows"])
        self.assertEqual([rowof(d)], receiver.deliveries[2]["rows"])
        batchids = [delivery["batchid"] for delivery in receiver.deliveries]
        self.assertEqual(3, len(set(batchids)))

    def test_reentrant_rows_below_bulksize_form_later_batch(self):
        receiver = self.receiver
        table = self.table(bulksize=3)
        receiver.land = lambda index: range(1, 20)

        def on_delivery(index):
            if index == 0:
                # One extra row does not fill a new batch, so it is kept until
                # a later load.
                table.insert({"bib": 1, "cid": 1, "did": 9, "count": 9, "profit": 90})

        receiver.on_delivery = on_delivery
        for did in range(1, 4):
            table.insert(
                {"bib": 1, "cid": 1, "did": did, "count": did, "profit": did * 10}
            )
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual(1, table.awaitingrows)
        table.endload()
        self.assertEqual(2, len(receiver.deliveries))
        self.assertEqual(
            [rowof({"bib": 1, "cid": 1, "did": 9, "count": 9, "profit": 90})],
            receiver.deliveries[1]["rows"],
        )
        self.assertEqual([1], receiver.deliveries[1]["rownumbers"])
        self.assertEqual(0, table.awaitingrows)

    def test_filename_loader_sees_metadata(self):
        receiver = self.receiver
        receiver.land = lambda index: [1]
        filehandle = tempfile.NamedTemporaryFile()
        self.addCleanup(filehandle.close)
        table = self.table(bulksize=1, usefilename=True, tempdest=filehandle)
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        table.insert(a)
        delivery = receiver.deliveries[0]
        self.assertIsInstance(delivery["handle"], str)
        self.assertEqual([1], delivery["rownumbers"])
        self.assertEqual([1], delivery["loadorder"])
        self.assertEqual(rowof(a), delivery["rows"][0])

    def test_no_confirmation_stops_without_resending(self):
        receiver = self.receiver
        table = self.table()
        receiver.land = lambda index: None
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        b = {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20}
        table.insert(a)
        table.insert(b)
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual(2, table.awaitingrows)
        table.endload()
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual(2, table.awaitingrows)

    def test_full_scenario_a_b_c_d(self):
        receiver = self.receiver
        table = self.table()
        a = [
            {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10},
            {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20},
        ]
        b = [
            {"bib": 1, "cid": 1, "did": 3, "count": 3, "profit": 30},
            {"bib": 1, "cid": 1, "did": 4, "count": 4, "profit": 40},
        ]
        c = [
            {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10},
            {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20},
        ]
        d = [
            {"bib": 1, "cid": 1, "did": 5, "count": 5, "profit": 50},
            {"bib": 1, "cid": 1, "did": 6, "count": 6, "profit": 60},
        ]

        # The first receipt is not available when the callback returns. It
        # becomes visible when the next load asks for it.
        transitions = iter([None, [1]])

        def receipts(deliveryid):
            if deliveryid == 2:
                return next(transitions)
            return receiver.landed.get(deliveryid)

        table.receipts = receipts
        receiver.land = lambda index: range(1, 20) if index else [1]

        def on_delivery(index):
            if index == 0:
                # The callback for A submits C and D for the next round.
                for row in c + d:
                    table.insert(row)

        receiver.on_delivery = on_delivery

        for row in a + b:
            table.insert(row)

        self.assertEqual([rowof(r) for r in a], receiver.deliveries[0]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[0]["rownumbers"])
        # Only A's second row was sent to B's entry point.
        self.assertEqual([rowof(a[1])], receiver.deliveries[1]["rows"])
        self.assertEqual([2], receiver.deliveries[1]["rownumbers"])
        # B is then delivered in its original row order.
        self.assertEqual([rowof(r) for r in b], receiver.deliveries[2]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[2]["rownumbers"])
        # C and D are then delivered, in load order.
        self.assertEqual([rowof(r) for r in c], receiver.deliveries[3]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[3]["rownumbers"])
        self.assertEqual([rowof(r) for r in d], receiver.deliveries[4]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[4]["rownumbers"])
        batchids = [delivery["batchid"] for delivery in receiver.deliveries]
        self.assertEqual(5, len(set(batchids)))
        self.assertEqual(0, table.awaitingrows)

    def test_confirmed_empty_result_resends_from_first_row(self):
        receiver = self.receiver
        table = self.table()
        receiver.land = lambda index: [] if index == 0 else range(1, 20)
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        b = {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20}
        table.insert(a)
        table.insert(b)
        self.assertEqual(2, len(receiver.deliveries))
        self.assertEqual([rowof(a), rowof(b)], receiver.deliveries[1]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[1]["rownumbers"])

    def test_receipt_as_int_is_accepted(self):
        receiver = self.receiver
        table = self.table()
        receiver.land = lambda index: 1 if index == 0 else 2
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        b = {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20}
        table.insert(a)
        table.insert(b)
        self.assertEqual(2, len(receiver.deliveries))
        self.assertEqual([2], receiver.deliveries[1]["rownumbers"])
        self.assertEqual([rowof(b)], receiver.deliveries[1]["rows"])
        self.assertEqual(0, table.awaitingrows)

    def test_receipt_becoming_available_later_resumes(self):
        receiver = self.receiver
        table = self.table()
        # Land only row 1 the first time, but no receipt is visible in the
        # callback. The receipt becomes visible later.
        receiver.land = lambda index: [1]
        table.receipts = lambda deliveryid: None
        a = {"bib": 1, "cid": 1, "did": 1, "count": 1, "profit": 10}
        b = {"bib": 1, "cid": 1, "did": 2, "count": 2, "profit": 20}
        table.insert(a)
        table.insert(b)
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual(2, table.awaitingrows)

        # The receipt is now available. Resuming sends only row 2.
        table.receipts = receiver.landed.get
        table.endload()
        self.assertEqual(2, len(receiver.deliveries))
        self.assertEqual([2], receiver.deliveries[1]["rownumbers"])
        self.assertEqual([rowof(b)], receiver.deliveries[1]["rows"])
        self.assertEqual(0, table.awaitingrows)

    def test_locally_half_written_batch_is_not_delivered(self):
        receiver = self.receiver
        table = self.table()
        receiver.land = lambda index: range(1, 20)
        b1 = {"bib": 1, "cid": 1, "did": 3, "count": 3, "profit": 30}
        b2 = {"bib": 1, "cid": 1, "did": 4, "count": 4, "profit": 40}

        class HalfWrite:
            def __init__(self, handle):
                self.handle = handle

            def write(self, data):
                return self.handle.write(data[: len(data) // 2])

            def __getattr__(self, name):
                return getattr(self.handle, name)

        table.insert(b1)
        table.tempdest = HalfWrite(table.tempdest)
        try:
            table.insert(b2)
        except IOError:
            pass
        table.tempdest = table.tempdest.handle

        # B was never submitted because its batch was only half written.
        self.assertEqual(0, len(receiver.deliveries))
        self.assertEqual(0, table.awaitingrows)
        # B can still be submitted in full.
        table.insert(b1)
        table.insert(b2)
        self.assertEqual(1, len(receiver.deliveries))
        self.assertEqual([rowof(b1), rowof(b2)], receiver.deliveries[0]["rows"])
        self.assertEqual([1, 2], receiver.deliveries[0]["rownumbers"])


if __name__ == "__main__":
    unittest.main()
