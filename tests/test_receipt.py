# std imports
import os
import sqlite3
import tempfile
import unittest

# local
from sqlitedict import SqliteDict, Receipt


class QuotaImportReceiptTest(unittest.TestCase):
    """
    Daily quota import with optional receipts in manual-commit mode.

    The table carries a CHECK constraint that rejects negative quotas, so row
    102 fails on its own.  A second connection holds a read transaction
    (rollback-journal mode), so the writer's rows execute but its non-blocking
    commit hits "database is locked" and must be retried later.
    """

    def setUp(self):
        fd, self.filename = tempfile.mkstemp(prefix='sqlitedict-receipt', suffix='.sqlite')
        os.close(fd)

        seed = sqlite3.connect(self.filename)
        seed.execute('CREATE TABLE quotas (key TEXT PRIMARY KEY, value INTEGER CHECK (value >= 0))')
        seed.execute('INSERT INTO quotas (key, value) VALUES (?, ?)', ('A', 5))
        seed.commit()
        seed.close()

        self.encoded = []
        self.db = SqliteDict(
            self.filename, tablename='quotas', autocommit=False,
            journal_mode='DELETE',  # rollback-journal mode
            encode=self._encode, decode=lambda value: value,
        )

        # another connection holding a read transaction, taken out before any write
        self.reader = sqlite3.connect(self.filename, isolation_level=None)
        self.reader.execute('BEGIN')
        self.assertEqual(
            self.reader.execute('SELECT value FROM quotas WHERE key = ?', ('A',)).fetchall(),
            [(5,)],
        )

    def tearDown(self):
        self.reader.close()
        if self.db.conn is not None:
            self.db.close()
        os.unlink(self.filename)

    def _encode(self, obj):
        self.encoded.append(obj)
        return obj

    def _queue_import(self):
        """Queue rows 101-103, a commit after 102, and a legacy progress write."""
        r101 = self.db.put('A', 7)          # row 101: store A quota 5 -> 7
        r102 = self.db.put('A', -1)         # row 102: negative, rejected by CHECK
        rcommit = self.db.commit(blocking=False, receipt=True)
        r103 = self.db.put('B', 9)          # row 103: store B quota
        self.db['progress'] = 103           # legacy script: plain assignment
        return r101, r102, rcommit, r103

    def _assert_locked_state(self, r101, r102, rcommit, r103):
        """Assertions that must hold before the read lock is released."""
        self.assertEqual(rcommit.status, Receipt.FAILED)
        self.assertTrue(rcommit.retryable)
        self.assertIsInstance(rcommit.error, sqlite3.OperationalError)
        self.assertIn('locked', str(rcommit.error))

        # row 101 executed inside the open transaction, awaiting the commit
        self.assertEqual(r101.status, Receipt.EXECUTED)
        self.assertIsNone(r101.error)

        # row 102 reports its own SQL error and where it came from
        self.assertEqual(r102.status, Receipt.FAILED)
        self.assertIsInstance(r102.error, sqlite3.IntegrityError)
        self.assertFalse(r102.retryable)
        self.assertTrue(r102.outer_stack)

        # the two writes queued behind the blocked commit have not executed
        self.assertEqual(r103.status, Receipt.PENDING)
        self.assertIsNone(r103.error)

    def test_retry_then_close(self):
        r101, r102, rcommit, r103 = self._queue_import()

        # the non-blocking commit hits the reader's lock; wait for its receipt
        self.assertEqual(rcommit.wait(timeout=30), Receipt.FAILED)
        self._assert_locked_state(r101, r102, rcommit, r103)

        # release the read lock, then retry the very same commit
        self.reader.rollback()
        self.assertTrue(rcommit.retry())
        self.assertEqual(rcommit.status, Receipt.COMMITTED)
        self.assertEqual(r101.status, Receipt.COMMITTED)

        # another connection now reads A=7, but not B or the new progress
        other = sqlite3.connect(self.filename)
        rows = dict(other.execute('SELECT key, value FROM quotas').fetchall())
        other.close()
        self.assertEqual(rows, {'A': 7})

        # the queued writes then execute, and the writer can read them
        self.assertEqual(r103.wait(timeout=30), Receipt.EXECUTED)
        self.assertEqual(self.db['B'], 9)
        self.assertEqual(self.db['progress'], 103)

        # closing without another commit discards those two writes
        self.db.close()
        self.assertEqual(r103.status, Receipt.UNSAVED)
        self.assertEqual(r101.status, Receipt.COMMITTED)

        check = sqlite3.connect(self.filename)
        rows = dict(check.execute('SELECT key, value FROM quotas').fetchall())
        check.close()
        self.assertEqual(rows, {'A': 7})

        # every value was encoded exactly once; 102's error stayed with 102
        self.assertEqual(self.encoded, [7, -1, 9, 103])
        self.assertIsNone(r101.error)
        self.assertIsNone(r103.error)

    def test_close_before_retry(self):
        r101, r102, rcommit, r103 = self._queue_import()

        self.assertEqual(rcommit.wait(timeout=30), Receipt.FAILED)
        self._assert_locked_state(r101, r102, rcommit, r103)

        # close before deciding to retry: the open transaction is discarded
        self.db.close()

        self.assertEqual(r101.status, Receipt.UNSAVED)
        self.assertEqual(r103.status, Receipt.DROPPED)
        self.assertEqual(r102.status, Receipt.FAILED)
        self.assertIsInstance(r102.error, sqlite3.IntegrityError)

        self.reader.rollback()
        self.reader.close()

        # reopening shows the original quota: nothing was ever committed
        check = sqlite3.connect(self.filename)
        rows = dict(check.execute('SELECT key, value FROM quotas').fetchall())
        check.close()
        self.assertEqual(rows, {'A': 5})

        # every value was encoded exactly once; 102's error stayed with 102
        self.assertEqual(self.encoded, [7, -1, 9, 103])
        self.assertIsNone(r101.error)
        self.assertIsNone(r103.error)


if __name__ == '__main__':
    unittest.main()
