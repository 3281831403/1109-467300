import os
import sqlite3
import tempfile
import unittest

import sqlitedict
from sqlitedict import (
    CorrectionCredentials,
    MissingReferenceDatabase,
    MissingReferenceTable,
    OverrideHit,
    ReleaseMismatch,
    RowCorrectionError,
    SqliteDict,
)


GUANGDONG = '广东'
ZHEJIANG = '浙江'
JIANGSU = '江苏'


class Job(object):
    """A backfill job whose declared codec maps P001 and P1 to key '1'."""

    def encode_key(self, product):
        if product in ('P001', 'P1'):
            return '1'
        return product

    def supplier_encode_key(self, supplier):
        return supplier

    def decode(self, value):
        if value is None:
            return GUANGDONG
        if value == 1:
            return GUANGDONG
        return value


def backfill(row, ref):
    return ref.resolve(row['product'], row['supplier'])


class ReferenceCorrectionTest(unittest.TestCase):

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.sqlite')
        os.close(fd)
        self.writer = sqlite3.connect(self.path)
        self.writer.execute('PRAGMA journal_mode=WAL')
        self.writer.execute(
            'CREATE TABLE release (key TEXT PRIMARY KEY, value BLOB)')
        self.writer.execute(
            'CREATE TABLE regions (key TEXT PRIMARY KEY, value BLOB)')
        self.writer.execute(
            'CREATE TABLE suppliers (key TEXT PRIMARY KEY, value BLOB)')
        self.publish(51, {'1': 1}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                     {'X': '广东'})

    def tearDown(self):
        try:
            self.writer.close()
        except Exception:
            pass
        for suffix in ('', '-wal', '-shm'):
            try:
                os.remove(self.path + suffix)
            except OSError:
                pass

    def publish(self, release, regions, suppliers, extra=None):
        self.writer.execute('DELETE FROM regions')
        self.writer.execute('DELETE FROM suppliers')
        for key, value in regions.items():
            self.writer.execute(
                'INSERT INTO regions (key, value) VALUES (?, ?)', (key, value))
        for key, value in suppliers.items():
            self.writer.execute(
                'INSERT INTO suppliers (key, value) VALUES (?, ?)', (key, value))
        self.writer.execute(
            'INSERT OR REPLACE INTO release (key, value) VALUES (?, ?)',
            ('release', release))
        self.writer.commit()

    def rows(self):
        return [
            {'line': 7, 'product': 'P001', 'supplier': 'A'},
            {'line': 9, 'product': 'P1', 'supplier': 'B'},
            {'line': 11, 'product': 'P9', 'supplier': 'X'},
        ]

    def run_release(self, release, credentials, counters=None, rows=None):
        snapshot = SqliteDict.open_reference(
            self.path, release=release,
            reference_table='regions', supplier_table='suppliers',
            release_table='release')
        try:
            return snapshot.correct(
                self.rows() if rows is None else rows, backfill,
                credentials=credentials,
                encode_key=Job().encode_key,
                supplier_encode_key=Job().supplier_encode_key,
                decode=Job().decode)
        finally:
            snapshot.close()

    def test_release_sequence_reissues_credentials_and_corrections(self):
        first = self.run_release(51, None)
        self.assertEqual(first.release, 51)
        self.assertEqual(first.region_changes(), {})
        self.assertEqual([o.new_region for o in first],
                         [GUANGDONG, GUANGDONG, GUANGDONG])
        self.assertEqual(first.rerun_rows, (7, 9, 11))

        for release, value in ((52, 1.0), (53, None)):
            if release == 52:
                self.publish(52, {'1': 1.0}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                             {'X': '广东'})
            else:
                self.publish(53, {'1': None}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                             {'X': '广东'})
            current = self.run_release(release, first.credentials)
            self.assertEqual(current.release, release)
            self.assertEqual(current.region_changes(), {})
            self.assertEqual(current.reissued_rows, (7, 9))
            self.assertEqual(current.reused_rows, (11,))
            self.assertEqual(
                current[7].credential.facts[0].storage_type,
                'real' if release == 52 else 'null')
            first = current

        self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
        fourth = self.run_release(54, first.credentials)
        self.assertEqual(fourth.region_changes(), {9: (GUANGDONG, ZHEJIANG)})
        self.assertEqual(fourth.reissued_rows, (7, 9))
        self.assertEqual(fourth.reused_rows, (11,))
        self.assertEqual(len(fourth[7].credential.facts), 2)
        self.assertEqual(fourth[7].credential.facts[0].found, False)
        self.assertEqual(fourth[7].credential.facts[1].role, 'supplier')

    def test_pinned_snapshot_survives_concurrent_release(self):
        first = self.run_release(51, None)
        self.publish(52, {'1': 1.0}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                     {'X': '广东'})
        second = self.run_release(52, first.credentials)
        self.publish(53, {'1': None}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                     {'X': '广东'})
        third = self.run_release(53, second.credentials)
        self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
        fourth = self.run_release(54, third.credentials)
        self.assertEqual(fourth.region_changes(), {9: (GUANGDONG, ZHEJIANG)})

        snapshot = SqliteDict.open_reference(
            self.path, release=54,
            reference_table='regions', supplier_table='suppliers')
        try:
            self.publish(55, {}, {'A': '江苏', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
            result = snapshot.correct(
                self.rows(), backfill, credentials=third.credentials,
                encode_key=Job().encode_key,
                supplier_encode_key=Job().supplier_encode_key,
                decode=Job().decode)
            self.assertEqual(result.release, 54)
            self.assertEqual(result.region_changes(),
                             {9: (GUANGDONG, ZHEJIANG)})
            self.assertEqual(result[7].new_region, GUANGDONG)
        finally:
            snapshot.close()

        fifth = self.run_release(55, result.credentials)
        self.assertEqual(fifth.region_changes(), {7: (GUANGDONG, JIANGSU)})
        self.assertEqual(fifth.reissued_rows, (7,))
        self.assertEqual(fifth.reused_rows, (9, 11))
        self.assertEqual(fifth[9].new_region, ZHEJIANG)

    def test_same_encoded_key_requires_distinct_supplier_lookups(self):
        first = self.run_release(51, None)
        self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
        fourth = self.run_release(54, first.credentials)
        facts_7 = fourth[7].credential.facts
        facts_9 = fourth[9].credential.facts
        self.assertEqual(facts_7[0].query_key, facts_9[0].query_key)
        self.assertEqual(facts_7[0].row_number, 7)
        self.assertEqual(facts_9[0].row_number, 9)
        self.assertEqual(facts_7[1].query_key, 'A')
        self.assertEqual(facts_9[1].query_key, 'B')
        self.assertNotEqual(facts_7[1], facts_9[1])

    def test_reused_rows_do_not_call_backfill_or_decode(self):
        calls = {'backfill': 0, 'decode': 0}

        def counting_backfill(row, ref):
            calls['backfill'] += 1
            return backfill(row, ref)

        class CountingJob(Job):
            def decode(job_self, value):
                calls['decode'] += 1
                return Job.decode(job_self, value)

        snapshot = SqliteDict.open_reference(
            self.path, release=51,
            reference_table='regions', supplier_table='suppliers')
        try:
            first = snapshot.correct(
                self.rows(), counting_backfill,
                encode_key=CountingJob().encode_key,
                supplier_encode_key=CountingJob().supplier_encode_key,
                decode=CountingJob().decode)
            calls['backfill'] = 0
            calls['decode'] = 0
            second = snapshot.correct(
                self.rows(), counting_backfill, credentials=first.credentials,
                encode_key=CountingJob().encode_key,
                supplier_encode_key=CountingJob().supplier_encode_key,
                decode=CountingJob().decode)
            self.assertEqual(second.rerun_rows, ())
            self.assertEqual(calls, {'backfill': 0, 'decode': 0})
        finally:
            snapshot.close()

    def test_null_hit_is_not_a_miss(self):
        self.publish(53, {'1': None}, {'A': '广东', 'X': '广东'}, {'X': '广东'})
        snapshot = SqliteDict.open_reference(
            self.path, release=53,
            reference_table='regions', supplier_table='suppliers')
        try:
            seen = {}

            def inspect(row, ref):
                hit = ref.override(row['product'])
                seen[row['line']] = hit
                return ref.resolve(row['product'], row['supplier'])

            result = snapshot.correct(self.rows(), inspect,
                                      encode_key=Job().encode_key,
                                      decode=Job().decode)
        finally:
            snapshot.close()
        self.assertIsInstance(seen[7], OverrideHit)
        self.assertIsNone(seen[7].value)
        self.assertEqual(seen[7].storage_type, 'null')
        self.assertEqual(result[7].new_region, GUANGDONG)
        self.assertEqual(result[11].new_region, GUANGDONG)

    def test_failed_row_returns_no_partial_result(self):
        first = self.run_release(51, None)
        self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
        calls = []

        def flaky(row, ref):
            calls.append(row['line'])
            if row['line'] == 9:
                raise ValueError('boom')
            return backfill(row, ref)

        snapshot = SqliteDict.open_reference(
            self.path, release=54,
            reference_table='regions', supplier_table='suppliers')
        try:
            with self.assertRaises(RowCorrectionError) as caught:
                snapshot.correct(self.rows(), flaky,
                                 credentials=first.credentials,
                                 encode_key=Job().encode_key,
                                 supplier_encode_key=Job().supplier_encode_key,
                                 decode=Job().decode)
            self.assertEqual(caught.exception.row_number, 9)
            self.assertEqual(calls, [7, 9])
        finally:
            snapshot.close()

    def test_errors_are_explicit(self):
        with self.assertRaises(MissingReferenceDatabase):
            SqliteDict.open_reference(self.path + '.absent', release=51)
        with self.assertRaises(ReleaseMismatch):
            SqliteDict.open_reference(self.path, release=52)
        with self.assertRaises(MissingReferenceTable):
            SqliteDict.open_reference(
                self.path, release=51, reference_table='absent')
        with self.assertRaises(TypeError):
            CorrectionCredentials.load(self.path)

    def test_snapshot_is_strictly_read_only(self):
        snapshot = SqliteDict.open_reference(
            self.path, release=51,
            reference_table='regions', supplier_table='suppliers')
        try:
            table = snapshot.table('regions')
            with self.assertRaises(sqlite3.OperationalError):
                snapshot._conn.execute('DELETE FROM regions')
            with self.assertRaises(RuntimeError):
                table['1'] = 'x'
            with self.assertRaises(RuntimeError):
                del table['1']
            self.assertEqual(
                snapshot._conn.execute('SELECT value FROM regions').fetchall(),
                [(1,)])
        finally:
            snapshot.close()

    def test_credentials_round_trip(self):
        first = self.run_release(51, None)
        path = self.path + '.credentials'
        first.credentials.save(path)
        try:
            loaded = CorrectionCredentials.load(path)
            self.assertEqual(loaded, first.credentials)
            self.assertEqual(loaded[7].facts, first.credentials[7].facts)
        finally:
            os.remove(path)

    def test_credentials_survive_a_new_process(self):
        import subprocess
        import sys

        first = self.run_release(51, None)
        path = self.path + '.credentials'
        first.credentials.save(path)
        self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'}, {'X': '广东'})
        script = '''
import json, sys
from sqlitedict import CorrectionCredentials, SqliteDict
GUANGDONG = "广东"
def encode_key(product):
    return "1" if product in ("P001", "P1") else product
def decode(value):
    if value is None or value == 1:
        return GUANGDONG
    return value
def backfill(row, ref):
    return ref.resolve(row["product"], row["supplier"])
path, credentials_path = sys.argv[1:3]
rows = [{"line": 7, "product": "P001", "supplier": "A"},
        {"line": 9, "product": "P1", "supplier": "B"},
        {"line": 11, "product": "P9", "supplier": "X"}]
with SqliteDict.open_reference(path, release=54,
                               reference_table="regions",
                               supplier_table="suppliers") as snapshot:
    result = snapshot.correct(
        rows, backfill, credentials=CorrectionCredentials.load(credentials_path),
        encode_key=encode_key, decode=decode)
print(json.dumps({"changes": result.region_changes(),
                  "reused": result.reused_rows,
                  "reissued": result.reissued_rows}, ensure_ascii=False))
'''
        output = subprocess.check_output(
            [sys.executable, '-c', script, self.path, path],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        os.remove(path)
        payload = __import__('json').loads(output.decode('utf-8'))
        self.assertEqual(payload['changes'], {'9': [GUANGDONG, ZHEJIANG]})
        self.assertEqual(payload['reused'], [11])
        self.assertEqual(payload['reissued'], [7, 9])

    def test_readonly_sqlitedict_entry_point(self):
        first = self.run_release(51, None)
        db = SqliteDict(self.path, tablename='regions', flag='r',
                        encode_key=Job().encode_key, decode=Job().decode)
        try:
            result = db.correct_reference(
                self.rows(), backfill, release=51,
                supplier_table='suppliers', credentials=first.credentials,
                encode_key=Job().encode_key,
                supplier_encode_key=Job().supplier_encode_key,
                decode=Job().decode)
            self.assertEqual(result.rerun_rows, ())
        finally:
            db.close()

    def test_single_argument_backfill_uses_current_lookup(self):
        def one_argument(row):
            return sqlitedict.current_lookup().resolve(
                row['product'], row['supplier'])

        snapshot = SqliteDict.open_reference(
            self.path, release=51,
            reference_table='regions', supplier_table='suppliers')
        try:
            result = snapshot.correct(
                self.rows(), one_argument, encode_key=Job().encode_key,
                decode=Job().decode)
        finally:
            snapshot.close()
        self.assertEqual([o.new_region for o in result],
                         [GUANGDONG, GUANGDONG, GUANGDONG])
        self.assertEqual(result[7].credential.facts[0].found, True)

    def test_later_opened_table_uses_the_same_commit(self):
        first = self.run_release(51, None)
        snapshot = SqliteDict.open_reference(
            self.path, release=51,
            reference_table='regions', supplier_table='suppliers')
        try:
            self.publish(54, {}, {'A': '广东', 'B': '浙江', 'X': '广东'},
                         {'X': '广东'})
            # The 'late' table first appears in release 54, after the pin.
            self.writer.execute(
                'CREATE TABLE late (key TEXT PRIMARY KEY, value BLOB)')
            self.writer.execute("INSERT INTO late VALUES ('x', 'y')")
            self.writer.commit()
            with self.assertRaises(MissingReferenceTable):
                snapshot.table('late')
            self.assertEqual(snapshot.release, 51)
            self.assertEqual(snapshot.table('regions').get('1'), 1)
        finally:
            snapshot.close()


if __name__ == '__main__':
    unittest.main()
