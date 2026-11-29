"""Crash-test child process for the freight correction import.

The child deliberately uses the real ``SqliteDict.update()`` and blocking
``SqliteDict.commit()`` entry points, together with the real SQLite file and
``SqliteMultithread`` worker.  It only instruments the three places where the
test needs to establish a reproducible ordering:

* a value codec callback while ``update()`` is still encoding the order,
* ``SqliteMultithread.execute()`` while ``update()`` hands rows to the worker,
* the worker connection's ``commit()`` before/after SQLite commits.

The parent drives the child over stdin and observes progress over stdout.  All
waits are event based; the child never sleeps or polls a database to infer that
some other thread has advanced.
"""
from __future__ import print_function

import base64
import json
import os
import sys
import threading
import traceback

try:
    from queue import Queue
except ImportError:  # pragma: no cover - Python 2 compatibility
    from Queue import Queue

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import sqlitedict  # noqa: E402
from sqlitedict import SqliteDict  # noqa: E402


class EventWriter(object):
    def __init__(self):
        self._lock = threading.Lock()

    def emit(self, event, **fields):
        record = {'event': event}
        record.update(fields)
        line = json.dumps(record, sort_keys=True)
        with self._lock:
            print(line, flush=True)


class CommandReader(threading.Thread):
    """Route commands from the scheduler to the relevant gate or worker."""

    daemon = True

    def __init__(self, gates, commit_queue):
        super(CommandReader, self).__init__()
        self.gates = gates
        self.commit_queue = commit_queue

    def run(self):
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            command = json.loads(line)
            name = command['cmd']
            if name == 'release':
                self.gates[command['gate']].set()
            elif name == 'commit':
                self.commit_queue.put(command['id'])
            elif name == 'writer_read':
                self.gates['writer_read'].set()
            elif name == 'exit':
                # Releasing everything first keeps cleanup bounded even when
                # the scheduler exits after an assertion failure.
                for gate in self.gates.values():
                    gate.set()
            else:
                raise RuntimeError('unknown command %r' % (command,))


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument('config')
    args = parser.parse_args()
    with open(args.config) as config_file:
        config = json.load(config_file)

    writer = EventWriter()
    gates = {name: threading.Event() for name in (
        'encoding', 'handoff', 'pre_commit', 'post_commit',
        'writer_read', 'exit',
    )}
    commit_queue = Queue()
    armed = threading.Event()
    thread_state = threading.local()
    encode_count = [0]
    handed_rows = [0]
    main_thread = threading.current_thread()

    # The codecs below wrap the production codecs.  They record the exact
    # records produced by this run; the test never re-encodes the input to
    # reconstruct them.
    def encode_key(logical_key):
        encoded_key = logical_key.split('@', 1)[0]
        thread_state.logical_key = logical_key
        thread_state.encoded_key = encoded_key
        writer.emit(
            'encode_key',
            logical_key=logical_key,
            encoded_key=encoded_key,
        )
        return encoded_key

    def encode_value(value):
        raw = sqlitedict.encode(value)
        encode_count[0] += 1
        sequence = encode_count[0]
        writer.emit(
            'encoded_row',
            sequence=sequence,
            logical_key=getattr(thread_state, 'logical_key', None),
            encoded_key=getattr(thread_state, 'encoded_key', None),
            freight=value['freight'],
            source=value['source'],
            raw_b64=base64.b64encode(bytes(raw)).decode('ascii'),
        )
        if config.get('hold_after_encodes') == sequence:
            writer.emit('encoding_hold', encoded_rows=sequence)
            gates['encoding'].wait()
        return raw

    class HookedConnection(sqlitedict.sqlite3.Connection):
        def commit(self):
            if not armed.is_set():
                return sqlitedict.sqlite3.Connection.commit(self)
            writer.emit('commit_pre_sqlite')
            if config.get('pause_pre_commit'):
                gates['pre_commit'].wait()
            sqlitedict.sqlite3.Connection.commit(self)
            writer.emit('commit_post_sqlite')
            if config.get('pause_post_commit'):
                gates['post_commit'].wait()

    real_connect = sqlitedict.sqlite3.connect

    def hooked_connect(*connect_args, **connect_kwargs):
        connect_kwargs.setdefault('factory', HookedConnection)
        return real_connect(*connect_args, **connect_kwargs)

    sqlitedict.sqlite3.connect = hooked_connect

    class OneShotOrder(object):
        """A correction order that can only be consumed by update() once."""

        def __init__(self, rows):
            self.rows = rows
            self.traversals = 0

        def __iter__(self):
            self.traversals += 1
            writer.emit('consume_input', traversals=self.traversals)
            if self.traversals != 1:
                raise RuntimeError('correction order consumed more than once')
            for row in self.rows:
                yield row['logical_key'], {
                    'freight': row['freight'],
                    'source': row['source'],
                }

    try:
        db = SqliteDict(
            config['db_path'],
            tablename=config['tablename'],
            autocommit=False,
            encode=encode_value,
            decode=sqlitedict.decode,
            encode_key=encode_key,
            decode_key=sqlitedict.identity,
        )

        real_execute = db.conn.execute

        def gated_execute(request, arg=None, response=None):
            is_batch_row = (
                armed.is_set()
                and request.startswith('REPLACE INTO')
                and threading.current_thread() is main_thread
            )
            if is_batch_row:
                row_index = handed_rows[0]
                handed_rows[0] += 1
                if row_index == 0:
                    writer.emit('handoff_started')
                if config.get('commit_position') == row_index:
                    writer.emit('handoff_hold', queued_rows=row_index)
                    gates['handoff'].wait()
            return real_execute(request, arg, response)

        db.conn.execute = gated_execute

        def checkpoint_thread():
            while True:
                commit_id = commit_queue.get()
                if commit_id is None:
                    return
                writer.emit('commit_started', id=commit_id)
                db.commit(blocking=True)
                writer.emit('commit_returned', id=commit_id)

        threading.Thread(target=checkpoint_thread, daemon=True).start()
        reader = CommandReader(gates, commit_queue)
        reader.start()

        # Drain the CREATE TABLE commit queued by SqliteDict.__init__ so that
        # the commit hook is armed only for test-driven commits.
        db.commit(blocking=True)
        armed.set()
        writer.emit('ready')
        sys.stdout.flush()

        writer.emit('update_starting')
        order = OneShotOrder(config['rows'])
        db.update(order)
        writer.emit(
            'update_returned',
            traversals=order.traversals,
            handed_rows=handed_rows[0],
        )

        if config.get('continue_after_checkpoint'):
            gates['writer_read'].wait()
            keys = []
            for row in config['rows']:
                if row['encoded_key'] not in keys:
                    keys.append(row['encoded_key'])
            values = {}
            for key in keys:
                values[key] = db[key]
            writer.emit('writer_values', values=values)

            gates['exit'].wait()
            db.close()
            writer.emit('closed')
        else:
            # In crash modes the parent kills this process while it is blocked
            # in one of the gates above.  Reaching this line means the run did
            # not stop where the test intended.
            gates['exit'].wait()
            writer.emit('unexpected_continue')
            db.close()
    except Exception:
        writer.emit('error', traceback=traceback.format_exc())
        raise


if __name__ == '__main__':
    main()
