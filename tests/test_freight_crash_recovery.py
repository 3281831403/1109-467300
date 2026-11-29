"""Crash-recovery regression tests for a freight correction import.

The scenario mirrors an import thread that consumes a one-shot correction
order through ``SqliteDict.update()`` while a checkpoint thread calls blocking
``SqliteDict.commit()`` on the same dictionary.  The scheduler (this test)
only knows which commit calls returned to the child; crashes can happen after
SQLite committed but before that return arrived.

Everything runs against a real SQLite file with real worker threads.  The
import child process is the one that gets killed.  Ordering is established by
events emitted from the child at the exact encoding, handoff, and SQLite
commit points; no sleeps are used to guess which thread ran first.
"""
import base64
import json
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import sqlitedict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHILD = os.path.join(HERE, 'freight_crash_child.py')
TABLE = 'freight'
OLD_FREIGHT = 12
NEW_FREIGHT = 15
EVENT_TIMEOUT = 15.0


class ChildProcess(object):
    """A scheduler-side handle that records every notification it receives."""

    def __init__(self, config):
        self.config = config
        self.events = []
        self._events = queue.Queue()
        self._stderr_lines = []
        self.process = subprocess.Popen(
            [sys.executable, CHILD, config['config_path']],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_reader.start()

    def _read_stdout(self):
        for line in self.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                record = {'event': 'malformed', 'line': line}
            self._events.put(record)
        self._events.put({'event': '__eof__'})

    def _read_stderr(self):
        for line in self.process.stderr:
            self._stderr_lines.append(line.rstrip())

    def send(self, **command):
        payload = json.dumps(command) + '\n'
        self.process.stdin.write(payload)
        self.process.stdin.flush()

    def wait_for(self, event, predicate=None, timeout=EVENT_TIMEOUT):
        deadline = time.monotonic() + timeout
        for record in self.events:
            if record['event'] == event and (predicate is None or predicate(record)):
                return record
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    'timed out waiting for %r; received %r; stderr:\n%s' % (
                        event, self.events, '\n'.join(self._stderr_lines[-40:]),
                    )
                )
            try:
                record = self._events.get(timeout=remaining)
            except queue.Empty:
                continue
            self.events.append(record)
            if record['event'] == '__eof__':
                raise AssertionError(
                    'child exited before %r; received %r; stderr:\n%s' % (
                        event, self.events, '\n'.join(self._stderr_lines[-40:]),
                    )
                )
            if record['event'] == 'error':
                raise AssertionError(
                    'child reported an error before %r:\n%s' % (
                        event, record.get('traceback'),
                    )
                )
            if record['event'] == 'unexpected_continue':
                raise AssertionError('child continued past the crash checkpoint')
            if record['event'] == event and (predicate is None or predicate(record)):
                return record

    def notifications(self, event):
        return [record for record in self.events if record['event'] == event]

    def _close_streams(self):
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def kill(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=EVENT_TIMEOUT)
        self._close_streams()

    def close_gracefully(self):
        try:
            if self.process.poll() is None:
                self.send(cmd='exit')
                self.process.wait(timeout=EVENT_TIMEOUT)
        except (BrokenPipeError, ValueError):
            pass
        finally:
            if self.process.poll() is None:
                self.kill()
            self._close_streams()


class FreightCase(object):
    def __init__(self, name, rows, commit_position, hold_after_encodes=None,
                 pre_commit=False, post_commit=False, continue_after=False):
        self.name = name
        self.rows = rows
        self.commit_position = commit_position
        self.hold_after_encodes = hold_after_encodes
        self.pre_commit = pre_commit
        self.post_commit = post_commit
        self.continue_after = continue_after


def make_rows(length, alias_indices, primary_index=0):
    """Build a correction order with one primary A row plus aliases.

    Every A row encodes to the key ``line:A`` and decodes to the same freight,
    but its raw value carries a distinct source line.  All other rows use
    unique keys so that one commit can cover more than the colliding key.
    """
    assert primary_index not in alias_indices
    rows = []
    for index in range(length):
        if index in alias_indices:
            logical_key = 'line:A@alias-%d' % index
            freight = NEW_FREIGHT
            source = 'alias-%d' % index
        elif index == primary_index:
            logical_key = 'line:A@primary'
            freight = NEW_FREIGHT
            source = 'primary'
        else:
            logical_key = 'line:B%d@%d' % (index, index)
            freight = 30 + index
            source = 'other-%d' % index
        rows.append({
            'logical_key': logical_key,
            'encoded_key': logical_key.split('@', 1)[0],
            'freight': freight,
            'source': source,
        })
    colliding = [row for row in rows if row['encoded_key'] == 'line:A']
    assert len({row['freight'] for row in colliding}) == 1
    assert len({row['source'] for row in colliding}) == len(colliding)
    return rows


def expected_encode_log(rows):
    return [{
        'logical_key': row['logical_key'],
        'encoded_key': row['encoded_key'],
        'freight': row['freight'],
        'source': row['source'],
    } for row in rows]


def last_row_by_key(rows):
    result = {}
    for row in rows:
        result[row['encoded_key']] = row
    return result


def expected_prefix(rows, committed_count):
    """The last order row per key among the writes handed off before commit."""
    return last_row_by_key(rows[:committed_count])


def raw_by_logical_row(encoded_records):
    return {
        (record['encoded_key'], record['source']): record['raw_b64']
        for record in encoded_records
    }


def pending_from_prefix(rows, committed_count):
    """Rows whose correction is not represented by the writes before commit."""
    last = {}
    for index, row in enumerate(rows[:committed_count]):
        last[row['encoded_key']] = index
    return [
        index for index, row in enumerate(rows)
        if last.get(row['encoded_key'], -1) < index
    ]


def pending_rows(rows, persisted, raw_by_pair):
    """Rows whose correction is not represented in the reopened database.

    For a colliding key, the persisted raw value identifies the last applied
    source line; every later order row for that key still needs resending.
    A key that never reached disk keeps all of its rows pending.
    """
    last_index = {}
    for index, row in enumerate(rows):
        persisted_row = persisted.get(row['encoded_key'])
        expected_raw = raw_by_pair.get((row['encoded_key'], row['source']))
        if (
            persisted_row is not None
            and expected_raw is not None
            and persisted_row['raw_b64'] == expected_raw
        ):
            last_index[row['encoded_key']] = index
    return [
        index for index, row in enumerate(rows)
        if last_index.get(row['encoded_key'], -1) < index
    ]


class FreightCrashRecoveryTest(unittest.TestCase):

    def setUp(self):
        self.new_workspace()

    def tearDown(self):
        self.cleanup_workspace()

    def new_workspace(self):
        self.tmpdir = tempfile.mkdtemp(prefix='sqlitedict-freight-')
        self.db_path = os.path.join(self.tmpdir, 'freight.sqlite')
        self.base_entry = None

    def cleanup_workspace(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def seed_old_freight(self):
        seeded = sqlitedict.SqliteDict(
            self.db_path, tablename=TABLE, autocommit=False,
        )
        seeded['line:A'] = {'freight': OLD_FREIGHT, 'source': 'base'}
        seeded.commit()
        seeded.close()
        disk = self.read_disk()['line:A']
        self.base_entry = {
            'freight': disk['value']['freight'],
            'source': disk['value']['source'],
            'raw_b64': disk['raw_b64'],
        }

    def start_child(self, case):
        config = {
            'db_path': self.db_path,
            'tablename': TABLE,
            'rows': case.rows,
            'commit_position': case.commit_position,
            'hold_after_encodes': case.hold_after_encodes,
            'pause_pre_commit': case.pre_commit,
            'pause_post_commit': case.post_commit,
            'continue_after_checkpoint': case.continue_after,
            'config_path': os.path.join(self.tmpdir, 'config.json'),
        }
        with open(config['config_path'], 'w') as config_file:
            json.dump(config, config_file)
        child = ChildProcess(config)
        self.addCleanup(child.kill)
        child.wait_for('ready')
        return child

    def read_disk(self):
        """Read committed rows through a brand-new independent connection."""
        conn = sqlite3.connect(self.db_path, timeout=EVENT_TIMEOUT)
        try:
            rows = conn.execute(
                'SELECT key, value FROM "%s" ORDER BY rowid' % TABLE
            ).fetchall()
        finally:
            conn.close()
        return {
            key: {
                'value': sqlitedict.decode(value),
                'raw_b64': base64.b64encode(bytes(value)).decode('ascii'),
            }
            for key, value in rows
        }

    def expected_disk(self, prefix_rows, encoded_raw):
        full = {'line:A': self.base_entry}
        for key, row in prefix_rows.items():
            full[key] = {
                'freight': row['freight'],
                'source': row['source'],
                'raw_b64': encoded_raw[(key, row['source'])],
            }
        return full

    def assert_disk(self, prefix_rows, encoded_raw):
        expected = self.expected_disk(prefix_rows, encoded_raw)
        disk = self.read_disk()
        self.assertEqual(set(disk), set(expected))
        for key, row in expected.items():
            self.assertEqual(disk[key]['value']['freight'], row['freight'])
            self.assertEqual(disk[key]['value']['source'], row['source'])
            self.assertEqual(disk[key]['raw_b64'], row['raw_b64'])
        return disk

    def encoded_raw(self, child):
        return raw_by_logical_row(child.notifications('encoded_row'))

    def assert_encode_log(self, child, rows):
        actual = [{
            'logical_key': record['logical_key'],
            'encoded_key': record['encoded_key'],
            'freight': record['freight'],
            'source': record['source'],
        } for record in child.notifications('encoded_row')]
        self.assertEqual(actual, expected_encode_log(rows))
        self.assertEqual(
            [record['traversals'] for record in child.notifications('consume_input')],
            [1],
        )

    def run_encoding_crash(self, case):
        child = self.start_child(case)
        try:
            hold = child.wait_for('encoding_hold')
            self.assertEqual(hold['encoded_rows'], case.hold_after_encodes)
            self.assertEqual(child.notifications('handoff_started'), [])
            self.assertEqual(child.notifications('handoff_hold'), [])

            # The checkpoint enters while the batch is still being encoded.
            # It may return, but no row from this batch can be in that commit.
            child.send(cmd='commit', id='cp-encoding')
            child.wait_for('commit_started', lambda record: record['id'] == 'cp-encoding')
            child.wait_for('commit_returned', lambda record: record['id'] == 'cp-encoding')
            self.assertEqual(child.notifications('handoff_started'), [])
            self.assertEqual(child.notifications('handoff_hold'), [])
            self.assertEqual(
                [record['id'] for record in child.notifications('commit_returned')],
                ['cp-encoding'],
            )
            self.assert_encode_log(child, case.rows[:case.hold_after_encodes])
            self.assertEqual(child.notifications('update_returned'), [])
        finally:
            child.kill()

        encoded_raw = self.encoded_raw(child)
        disk = self.assert_disk({}, encoded_raw)
        self.assertEqual(
            pending_rows(case.rows, disk, encoded_raw),
            list(range(len(case.rows))),
        )

    def run_handoff_crash(self, case, crash_at):
        child = self.start_child(case)
        try:
            child.wait_for('handoff_hold', lambda record: (
                record['queued_rows'] == case.commit_position
            ))
            child.send(cmd='commit', id='cp-handoff')
            if crash_at == 'pre':
                child.wait_for('commit_pre_sqlite')
            else:
                child.wait_for('commit_post_sqlite')
            # The child is still parked at the chosen SQLite commit point, so
            # it has not received the commit return in either crash mode.
            self.assertEqual(child.notifications('commit_returned'), [])
            self.assertEqual(child.notifications('update_returned'), [])
            self.assert_encode_log(child, case.rows)
            self.assertEqual(
                [record['id'] for record in child.notifications('commit_started')],
                ['cp-handoff'],
            )
        finally:
            child.kill()

        encoded_raw = self.encoded_raw(child)
        if crash_at == 'pre':
            disk = self.assert_disk({}, encoded_raw)
            expected_pending = list(range(len(case.rows)))
        else:
            prefix = expected_prefix(case.rows, case.commit_position)
            disk = self.assert_disk(prefix, encoded_raw)
            expected_pending = pending_from_prefix(case.rows, case.commit_position)
        self.assertEqual(
            pending_rows(case.rows, disk, encoded_raw),
            expected_pending,
        )
        return disk

    def run_continuation(self, case, hold_at):
        child = self.start_child(case)
        try:
            child.wait_for('handoff_hold', lambda record: (
                record['queued_rows'] == case.commit_position
            ))
            child.send(cmd='commit', id='cp-first')
            if hold_at == 'pre':
                child.wait_for('commit_pre_sqlite')
            else:
                child.wait_for('commit_post_sqlite')
            child.send(cmd='release', gate=hold_at + '_commit')
            child.wait_for('commit_returned', lambda record: record['id'] == 'cp-first')

            # The checkpoint returned; now let the rest of the batch be handed
            # to the worker.  The writer's own reads are queued behind those
            # writes, so they also prove the writes were executed.
            child.send(cmd='release', gate='handoff')
            child.wait_for('update_returned')
            update_info = child.notifications('update_returned')[-1]
            self.assertEqual(update_info['traversals'], 1)
            self.assertEqual(update_info['handed_rows'], len(case.rows))
            self.assert_encode_log(child, case.rows)

            child.send(cmd='writer_read')
            writer_values = child.wait_for('writer_values')['values']
            for key, row in last_row_by_key(case.rows).items():
                self.assertEqual(writer_values[key]['freight'], row['freight'])
                self.assertEqual(writer_values[key]['source'], row['source'])

            # The independent connection only sees what the first commit
            # covered, even though the writer already sees every correction.
            encoded_raw = self.encoded_raw(child)
            prefix = expected_prefix(case.rows, case.commit_position)
            disk_before_second = self.assert_disk(prefix, encoded_raw)
            self.assertEqual(
                pending_rows(case.rows, disk_before_second, encoded_raw),
                pending_from_prefix(case.rows, case.commit_position),
            )

            # A second commit is required before the independent connection
            # can observe the remaining writes.
            child.send(cmd='commit', id='cp-second')
            child.wait_for('commit_returned', lambda record: record['id'] == 'cp-second')
            disk_after_second = self.assert_disk(
                last_row_by_key(case.rows), encoded_raw,
            )
            self.assertEqual(
                pending_rows(case.rows, disk_after_second, encoded_raw),
                [],
            )
            self.assertEqual(
                [record['id'] for record in child.notifications('commit_returned')],
                ['cp-first', 'cp-second'],
            )
        finally:
            try:
                if child.process.poll() is None:
                    child.send(cmd='exit')
                    child.wait_for('closed')
            finally:
                child.close_gracefully()

    def test_encoding_checkpoint_has_no_batch_rows(self):
        # Batch length and the point where encoding is held vary.  The
        # checkpoint may return, but zero batch rows can be in its commit.
        for length, hold_after, aliases in (
            (3, 1, {1}),
            (6, 4, {2, 5}),
            (8, 8, {1, 6}),
        ):
            with self.subTest(length=length, hold_after=hold_after):
                self.cleanup_workspace()
                self.new_workspace()
                try:
                    self.seed_old_freight()
                    self.run_encoding_crash(FreightCase(
                        name='encoding',
                        rows=make_rows(length, aliases),
                        commit_position=None,
                        hold_after_encodes=hold_after,
                    ))
                finally:
                    self.cleanup_workspace()

    def test_handoff_crash_matrix(self):
        # Length, commit position, alias positions, primary position.  Cases
        # cover aliases entirely before, straddling, and entirely after the
        # commit, no-alias controls, and a colliding primary that is not the
        # first row.  Each runs with a crash before SQLite commits and with a
        # crash after SQLite commits but before the caller sees it.
        matrix = [
            # no aliases: control for distinct keys on both sides, including a
            # checkpoint that enters before the first row is handed off
            (3, 0, set(), 0),
            (3, 1, set(), 0),
            (4, 2, set(), 0),
            (5, 3, set(), 0),
            # aliases wholly covered by the commit
            (4, 3, {1, 2}, 0),
            (5, 4, {1, 2}, 0),
            (6, 5, {2, 3}, 0),
            # aliases straddle the commit boundary
            (4, 2, {1, 2}, 0),
            (5, 2, {1, 3}, 0),
            (6, 3, {2, 4}, 0),
            # aliases wholly after the commit: only the primary is committed
            (4, 1, {1, 2}, 0),
            (5, 1, {2, 3}, 0),
            (6, 2, {3, 4}, 0),
            # the incident shape: A's old value is 12, primary 15 is committed,
            # later aliases also encoding 15 remain pending
            (3, 1, {1}, 0),
            (5, 1, {2, 3}, 0),
            # the colliding primary is later in the order
            (5, 2, {3, 4}, 2),
            (6, 3, {1, 2}, 4),
            (6, 3, {1, 2}, 5),
            # a checkpoint before any row reaches the worker
            (4, 0, {2, 3}, 0),
        ]
        for length, commit_position, aliases, primary_index in matrix:
            for crash_at in ('pre', 'post'):
                label = 'n%d-commit%d-primary%d-aliases%s-%s' % (
                    length, commit_position, primary_index,
                    '-'.join(map(str, sorted(aliases))) or 'none',
                    crash_at,
                )
                with self.subTest(case=label):
                    self.cleanup_workspace()
                    self.new_workspace()
                    try:
                        case = FreightCase(
                            name=label,
                            rows=make_rows(length, aliases, primary_index),
                            commit_position=commit_position,
                            pre_commit=(crash_at == 'pre'),
                            post_commit=(crash_at == 'post'),
                        )
                        self.seed_old_freight()
                        self.run_handoff_crash(case, crash_at)
                    finally:
                        self.cleanup_workspace()

    def test_continuation_before_commit(self):
        self.seed_old_freight()
        self.run_continuation(
            FreightCase(
                name='continue-pre',
                rows=make_rows(5, {2, 3}),
                commit_position=3,
                pre_commit=True,
                continue_after=True,
            ),
            hold_at='pre',
        )

    def test_continuation_after_commit(self):
        self.seed_old_freight()
        self.run_continuation(
            FreightCase(
                name='continue-post',
                rows=make_rows(5, {2, 3}),
                commit_position=3,
                post_commit=True,
                continue_after=True,
            ),
            hold_at='post',
        )


if __name__ == '__main__':
    unittest.main()
