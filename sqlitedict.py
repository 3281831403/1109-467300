#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# This code is distributed under the terms and conditions
# from the Apache License, Version 2.0
#
# http://opensource.org/licenses/apache2.0.php
#
# This code was inspired by:
#  * http://code.activestate.com/recipes/576638-draft-for-an-sqlite3-based-dbm/
#  * http://code.activestate.com/recipes/526618/

"""
A lightweight wrapper around Python's sqlite3 database, with a dict-like interface
and multi-thread access support::

>>> mydict = SqliteDict('some.db', autocommit=True) # the mapping will be persisted to file `some.db`
>>> mydict['some_key'] = any_picklable_object
>>> print mydict['some_key']
>>> print len(mydict) # etc... all dict functions work

Pickle is used internally to serialize the values. Keys are strings.

If you don't use autocommit (default is no autocommit for performance), then
don't forget to call `mydict.commit()` when done with a transaction.

"""

import sqlite3
import os
import sys
import tempfile
import threading
import logging
import traceback
import contextvars
import inspect
import io
import re
import struct
from base64 import b64decode, b64encode
from dataclasses import dataclass
from pathlib import Path
import weakref

__version__ = '2.1.0'

__all__ = [
    'SqliteDict', 'open', 'open_reference', 'correct_from_reference',
    'issue_reference_corrections', 'reference_corrections',
    'encode', 'decode', 'encode_key', 'decode_key', 'identity',
    'ReferenceSnapshot', 'PinnedTable', 'RegionLookup', 'RegionAccessor',
    'REGION', 'current_lookup', 'OVERRIDE_MISSING', 'OverrideHit',
    'SupplierHit', 'RawLookup', 'LookupFact', 'RowCredential',
    'RegionCorrection', 'RowOutcome', 'CorrectionCredentials',
    'CorrectionResult', 'ReferenceError', 'MissingReferenceDatabase',
    'MissingReferenceTable', 'ReleaseMismatch', 'RowCorrectionError',
    'ReferenceLookupError', 'ReferenceSchemaError',
]


def reraise(tp, value, tb=None):
    if value is None:
        value = tp()
    if value.__traceback__ is not tb:
        raise value.with_traceback(tb)
    raise value


try:
    from cPickle import dumps, loads, HIGHEST_PROTOCOL as PICKLE_PROTOCOL
except ImportError:
    from pickle import dumps, loads, HIGHEST_PROTOCOL as PICKLE_PROTOCOL

# some Python 3 vs 2 imports
try:
    from collections import UserDict as DictClass
except ImportError:
    from UserDict import DictMixin as DictClass

try:
    from queue import Queue
except ImportError:
    from Queue import Queue


logger = logging.getLogger(__name__)

#
# There's a thread that holds the actual SQL connection (SqliteMultithread).
# We communicate with this thread via queues (request and responses).
# The requests can either be SQL commands or one of the "special" commands
# below:
#
# _REQUEST_CLOSE: request that the SQL connection be closed
# _REQUEST_COMMIT: request that any changes be committed to the DB
#
# Responses are either SQL records (e.g. results of a SELECT) or the magic
# _RESPONSE_NO_MORE command, which indicates nothing else will ever be written
# to the response queue.
#
_REQUEST_CLOSE = '--close--'
_REQUEST_COMMIT = '--commit--'
_RESPONSE_NO_MORE = '--no more--'

#
# We work with weak references for better memory efficiency.
# Dereferencing, checking the referent queue still exists, and putting to it
# is boring and repetitive, so we have a _put function to handle it for us.
#
_PUT_OK, _PUT_REFERENT_DESTROYED, _PUT_NOOP = 0, 1, 2


def _put(queue_reference, item):
    if queue_reference is not None:
        queue = queue_reference()
        if queue is None:
            #
            # We got a reference to a queue, but that queue no longer exists
            #
            retval = _PUT_REFERENT_DESTROYED
        else:
            queue.put(item)
            retval = _PUT_OK

        del queue
        return retval

    #
    # We didn't get a reference to a queue, so do nothing (no-op).
    #
    return _PUT_NOOP


def open(*args, **kwargs):
    """See documentation of the SqliteDict class."""
    return SqliteDict(*args, **kwargs)


def open_reference(filename, release=None, **kwargs):
    """Claim a pinned, read-only snapshot of a reference database.

    This is a module-level shortcut for :meth:`SqliteDict.open_reference`.
    """
    return ReferenceSnapshot(filename, release=release, **kwargs)


def correct_from_reference(filename, release, rows, backfill=None,
                           credentials=None, **kwargs):
    """Claim one reference commit, run corrections, and close the snapshot.

    ``kwargs`` are shared by :class:`ReferenceSnapshot` and its ``correct``
    method.  The returned :class:`CorrectionResult` owns no open connection.
    """
    snapshot_keys = (
        'reference_table', 'release_table', 'supplier_table',
        'release_column', 'timeout', 'encode_key', 'supplier_encode_key',
        'decode')
    run_keys = (
        'row_number', 'product', 'supplier', 'job')
    # Explicit run-level codecs override snapshot defaults; everything else is
    # a snapshot setting.  ``reference_table``/``supplier_table``/``decode`` are
    # accepted by both levels and mean the same thing there.
    snapshot_args = {}
    run_args = {}
    for key in list(kwargs):
        if key in run_keys:
            run_args[key] = kwargs.pop(key)
        elif key in snapshot_keys:
            snapshot_args[key] = kwargs.pop(key)
    run_args.update(kwargs)
    with ReferenceSnapshot(filename, release=release,
                           **snapshot_args) as snapshot:
        return snapshot.correct(rows, backfill, credentials=credentials,
                                **run_args)


issue_reference_corrections = correct_from_reference
reference_corrections = correct_from_reference


def encode(obj):
    """Serialize an object using pickle to a binary format accepted by SQLite."""
    return sqlite3.Binary(dumps(obj, protocol=PICKLE_PROTOCOL))


def decode(obj):
    """Deserialize objects retrieved from SQLite."""
    return loads(bytes(obj))


def encode_key(key):
    """Serialize a key using pickle + base64 encoding to text accepted by SQLite."""
    return b64encode(dumps(key, protocol=PICKLE_PROTOCOL)).decode("ascii")


def decode_key(key):
    """Deserialize a key retrieved from SQLite."""
    return loads(b64decode(key.encode("ascii")))


def identity(obj):
    """Identity f(x) = x function for encoding/decoding."""
    return obj


class SqliteDict(DictClass):
    VALID_FLAGS = ['c', 'r', 'w', 'n']

    def __init__(self, filename=None, tablename='unnamed', flag='c',
                 autocommit=False, journal_mode="DELETE", encode=encode,
                 decode=decode, encode_key=identity, decode_key=identity,
                 timeout=5, outer_stack=True):
        """
        Initialize a thread-safe sqlite-backed dictionary. The dictionary will
        be a table `tablename` in database file `filename`. A single file (=database)
        may contain multiple tables.

        If no `filename` is given, a random file in temp will be used (and deleted
        from temp once the dict is closed/deleted).

        If you enable `autocommit`, changes will be committed after each operation
        (more inefficient but safer). Otherwise, changes are committed on `self.commit()`,
        `self.clear()` and `self.close()`.

        Set `journal_mode` to 'OFF' if you're experiencing sqlite I/O problems
        or if you need performance and don't care about crash-consistency.

        Set `outer_stack` to False to disable the output of the outer exception
        to the error logs.  This may improve the efficiency of sqlitedict
        operation at the expense of a detailed exception trace.

        The `flag` parameter. Exactly one of:
          'c': default mode, open for read/write, creating the db/table if necessary.
          'w': open for r/w, but drop `tablename` contents first (start with empty table)
          'r': open as read-only
          'n': create a new database (erasing any existing tables, not just `tablename`!).

        The `encode` and `decode` parameters are used to customize how the values
        are serialized and deserialized.
        The `encode` parameter must be a function that takes a single Python
        object and returns a serialized representation.
        The `decode` function must be a function that takes the serialized
        representation produced by `encode` and returns a deserialized Python
        object.
        The default is to use pickle.

        The `timeout` defines the maximum time (in seconds) to wait for initial Thread startup.

        """
        self.in_temp = filename is None
        if self.in_temp:
            fd, filename = tempfile.mkstemp(prefix='sqldict')
            os.close(fd)

        if flag not in SqliteDict.VALID_FLAGS:
            raise RuntimeError("Unrecognized flag: %s" % flag)
        self.flag = flag

        if flag == 'n':
            if os.path.exists(filename):
                os.remove(filename)

        dirname = os.path.dirname(filename)
        if dirname:
            if not os.path.exists(dirname):
                raise RuntimeError('Error! The directory does not exist, %s' % dirname)

        self.filename = filename

        # Use standard SQL escaping of double quote characters in identifiers, by doubling them.
        # See https://github.com/RaRe-Technologies/sqlitedict/pull/113
        self.tablename = tablename.replace('"', '""')

        self.autocommit = autocommit
        self.journal_mode = journal_mode
        self.encode = encode
        self.decode = decode
        self.encode_key = encode_key
        self.decode_key = decode_key
        self._outer_stack = outer_stack

        logger.debug("opening Sqlite table %r in %r" % (tablename, filename))
        self.conn = self._new_conn()
        if self.flag == 'r':
            exists = self.conn.select_one(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') "
                "AND name = ?", (tablename,))
            if exists is None:
                self.conn.close(force=True)
                self.conn = None
                msg = 'Refusing to create a new table "%s" in read-only DB mode' % tablename
                raise RuntimeError(msg)
        else:
            MAKE_TABLE = 'CREATE TABLE IF NOT EXISTS "%s" (key TEXT PRIMARY KEY, value BLOB)' % self.tablename
            self.conn.execute(MAKE_TABLE)
            self.conn.commit()
        if flag == 'w':
            self.clear()

    def _new_conn(self):
        return SqliteMultithread(
            self.filename,
            autocommit=self.autocommit,
            journal_mode=self.journal_mode,
            outer_stack=self._outer_stack,
            readonly=self.flag == 'r',
        )

    @classmethod
    def open_reference(cls, filename, release=None, **kwargs):
        """Open a pinned, strictly read-only view of a reference database.

        This is the entry point used by correction runs.  The returned
        :class:`ReferenceSnapshot` validates ``release`` immediately and holds
        one SQLite read transaction open, so every table read through it (even
        a table first touched later) comes from the same commit.  Writers may
        commit newer releases while the snapshot is alive without affecting it.

        Parameters besides ``filename`` and ``release`` are forwarded to
        :class:`ReferenceSnapshot` (for example ``release_table`` or
        ``reference_table``).
        """
        return ReferenceSnapshot(filename, release=release, **kwargs)

    def claim_reference(self, release=None, **kwargs):
        """Claim a correction snapshot from this read-only ``SqliteDict``.

        The instance must have been opened with ``flag='r'``.  ``self.tablename``
        is used as the override table unless ``reference_table`` is given.
        """
        if self.flag != 'r':
            raise RuntimeError(
                'claim_reference() requires a SqliteDict opened with flag="r"')
        kwargs.setdefault('reference_table', self.tablename)
        kwargs.setdefault('encode_key', self.encode_key)
        kwargs.setdefault('decode', self.decode)
        return ReferenceSnapshot(self.filename, release=release, **kwargs)

    def correct_reference(self, rows=None, backfill=None, credentials=None,
                          release=None, reference_table=None,
                          supplier_table=None, release_table=None,
                          release_column=None, timeout=5, encode_key=None,
                          supplier_encode_key=None, decode=None,
                          row_number=None, product=None, supplier=None):
        """Claim a snapshot and immediately run one correction pass.

        This is a convenience wrapper around :meth:`claim_reference` followed
        by :meth:`ReferenceSnapshot.correct`.  Snapshot configuration and
        per-row configuration are kept separate and can be supplied together.
        """
        snapshot_args = {
            'reference_table': (self.tablename if reference_table is None
                                else reference_table),
            'release_table': 'release' if release_table is None else release_table,
            'release_column': release_column,
            'timeout': timeout,
            'encode_key': self.encode_key if encode_key is None else encode_key,
            'decode': self.decode if decode is None else decode,
        }
        if supplier_table is not None:
            snapshot_args['supplier_table'] = supplier_table
        if supplier_encode_key is not None:
            snapshot_args['supplier_encode_key'] = supplier_encode_key
        snapshot = self.claim_reference(release=release, **snapshot_args)
        try:
            return snapshot.correct(
                rows, backfill, credentials=credentials,
                reference_table=reference_table,
                supplier_table=supplier_table,
                encode_key=encode_key,
                supplier_encode_key=supplier_encode_key,
                decode=decode,
                row_number=row_number,
                product=product,
                supplier=supplier)
        finally:
            snapshot.close()

    issue_corrections = correct_reference
    correct = correct_reference

    def __enter__(self):
        if not hasattr(self, 'conn') or self.conn is None:
            self.conn = self._new_conn()
        return self

    def __exit__(self, *exc_info):
        self.close()

    def __str__(self):
        return "SqliteDict(%s)" % (self.filename)

    def __repr__(self):
        return str(self)  # no need of something complex

    def __len__(self):
        # `select count (*)` is super slow in sqlite (does a linear scan!!)
        # As a result, len() is very slow too once the table size grows beyond trivial.
        # We could keep the total count of rows ourselves, by means of triggers,
        # but that seems too complicated and would slow down normal operation
        # (insert/delete etc).
        GET_LEN = 'SELECT COUNT(*) FROM "%s"' % self.tablename
        rows = self.conn.select_one(GET_LEN)[0]
        return rows if rows is not None else 0

    def __bool__(self):
        # No elements is False, otherwise True
        GET_MAX = 'SELECT MAX(ROWID) FROM "%s"' % self.tablename
        m = self.conn.select_one(GET_MAX)[0]
        # Explicit better than implicit and bla bla
        return True if m is not None else False

    def iterkeys(self):
        GET_KEYS = 'SELECT key FROM "%s" ORDER BY rowid' % self.tablename
        for key in self.conn.select(GET_KEYS):
            yield self.decode_key(key[0])

    def itervalues(self):
        GET_VALUES = 'SELECT value FROM "%s" ORDER BY rowid' % self.tablename
        for value in self.conn.select(GET_VALUES):
            yield self.decode(value[0])

    def iteritems(self):
        GET_ITEMS = 'SELECT key, value FROM "%s" ORDER BY rowid' % self.tablename
        for key, value in self.conn.select(GET_ITEMS):
            yield self.decode_key(key), self.decode(value)

    def keys(self):
        return self.iterkeys()

    def values(self):
        return self.itervalues()

    def items(self):
        return self.iteritems()

    def __contains__(self, key):
        HAS_ITEM = 'SELECT 1 FROM "%s" WHERE key = ?' % self.tablename
        return self.conn.select_one(HAS_ITEM, (self.encode_key(key),)) is not None

    def __getitem__(self, key):
        GET_ITEM = 'SELECT value FROM "%s" WHERE key = ?' % self.tablename
        item = self.conn.select_one(GET_ITEM, (self.encode_key(key),))
        if item is None:
            raise KeyError(key)
        return self.decode(item[0])

    def __setitem__(self, key, value):
        if self.flag == 'r':
            raise RuntimeError('Refusing to write to read-only SqliteDict')

        ADD_ITEM = 'REPLACE INTO "%s" (key, value) VALUES (?,?)' % self.tablename
        self.conn.execute(ADD_ITEM, (self.encode_key(key), self.encode(value)))
        if self.autocommit:
            self.commit()

    def __delitem__(self, key):
        if self.flag == 'r':
            raise RuntimeError('Refusing to delete from read-only SqliteDict')

        if key not in self:
            raise KeyError(key)
        DEL_ITEM = 'DELETE FROM "%s" WHERE key = ?' % self.tablename
        self.conn.execute(DEL_ITEM, (self.encode_key(key),))
        if self.autocommit:
            self.commit()

    def update(self, items=(), **kwds):
        if self.flag == 'r':
            raise RuntimeError('Refusing to update read-only SqliteDict')

        try:
            items = items.items()
        except AttributeError:
            pass
        items = [(self.encode_key(k), self.encode(v)) for k, v in items]

        UPDATE_ITEMS = 'REPLACE INTO "%s" (key, value) VALUES (?, ?)' % self.tablename
        self.conn.executemany(UPDATE_ITEMS, items)
        if kwds:
            self.update(kwds)
        if self.autocommit:
            self.commit()

    def __iter__(self):
        return self.iterkeys()

    def clear(self):
        if self.flag == 'r':
            raise RuntimeError('Refusing to clear read-only SqliteDict')

        # avoid VACUUM, as it gives "OperationalError: database schema has changed"
        CLEAR_ALL = 'DELETE FROM "%s";' % self.tablename
        self.conn.commit()
        self.conn.execute(CLEAR_ALL)
        self.conn.commit()

    @staticmethod
    def get_tablenames(filename):
        """get the names of the tables in an sqlite db as a list"""
        if not os.path.isfile(filename):
            raise IOError('file %s does not exist' % (filename))
        GET_TABLENAMES = 'SELECT name FROM sqlite_master WHERE type="table"'
        with sqlite3.connect(filename) as conn:
            cursor = conn.execute(GET_TABLENAMES)
            res = cursor.fetchall()

        return [name[0] for name in res]

    def commit(self, blocking=True):
        """
        Persist all data to disk.

        When `blocking` is False, the commit command is queued, but the data is
        not guaranteed persisted (default implication when autocommit=True).
        """
        if self.conn is not None:
            self.conn.commit(blocking)
    sync = commit

    def close(self, do_log=True, force=False):
        if do_log:
            logger.debug("closing %s" % self)
        if hasattr(self, 'conn') and self.conn is not None:
            if self.conn.autocommit and not force:
                # typically calls to commit are non-blocking when autocommit is
                # used.  However, we need to block on close() to ensure any
                # awaiting exceptions are handled and that all data is
                # persisted to disk before returning.
                self.conn.commit(blocking=True)
            self.conn.close(force=force)
            self.conn = None
        if self.in_temp:
            try:
                os.remove(self.filename)
            except Exception:
                pass

    def terminate(self):
        """Delete the underlying database file. Use with care."""
        if self.flag == 'r':
            raise RuntimeError('Refusing to terminate read-only SqliteDict')

        self.close()

        if self.filename == ':memory:':
            return

        logger.info("deleting %s" % self.filename)
        try:
            if os.path.isfile(self.filename):
                os.remove(self.filename)
        except (OSError, IOError):
            logger.exception("failed to delete %s" % (self.filename))

    def __del__(self):
        # like close(), but assume globals are gone by now (do not log!)
        try:
            self.close(do_log=False, force=True)
        except Exception:
            # prevent error log flood in case of multiple SqliteDicts
            # closed after connection lost (exceptions are always ignored
            # in __del__ method.
            pass


class SqliteMultithread(threading.Thread):
    """
    Wrap sqlite connection in a way that allows concurrent requests from multiple threads.

    This is done by internally queueing the requests and processing them sequentially
    in a separate thread (in the same order they arrived).

    """
    def __init__(self, filename, autocommit, journal_mode, outer_stack=True, readonly=False):
        super(SqliteMultithread, self).__init__()
        self.filename = filename
        self.autocommit = autocommit
        self.journal_mode = journal_mode
        self.readonly = readonly
        # use request queue of unlimited size
        self.reqs = Queue()
        self.daemon = True
        self._outer_stack = outer_stack
        self.log = logging.getLogger('sqlitedict.SqliteMultithread')

        #
        # Parts of this object's state get accessed from different threads, so
        # we use synchronization to avoid race conditions.  For example,
        # .exception gets set inside the new daemon thread that we spawned, but
        # gets read from the main thread.  This is particularly important
        # during initialization: the Thread needs some time to actually start
        # working, and until this happens, any calls to e.g.
        # check_raise_error() will prematurely return None, meaning all is
        # well.  If the that connection happens to fail, we'll never know about
        # it, and instead wait for a result that never arrives (effectively,
        # deadlocking).  Locking solves this problem by eliminating the race
        # condition.
        #
        self._lock = threading.Lock()
        self._lock.acquire()
        self.exception = None

        self.start()

    def _connect(self):
        """Connect to the underlying database.

        Raises an exception on failure.  Returns the connection and cursor on success.
        """
        try:
            if self.readonly:
                uri = Path(os.path.abspath(self.filename)).as_uri()
                sep = '&' if '?' in uri else '?'
                conn = sqlite3.connect(
                    uri + sep + 'mode=ro',
                    uri=True,
                    isolation_level=None,
                    check_same_thread=False,
                )
            elif self.autocommit:
                conn = sqlite3.connect(self.filename, isolation_level=None, check_same_thread=False)
            else:
                conn = sqlite3.connect(self.filename, check_same_thread=False)
        except Exception:
            self.log.exception("Failed to initialize connection for filename: %s" % self.filename)
            self.exception = sys.exc_info()
            raise

        try:
            if self.readonly:
                conn.execute('PRAGMA query_only = ON')
            else:
                try:
                    conn.execute('PRAGMA journal_mode = %s' % self.journal_mode)
                except sqlite3.OperationalError:
                    # Changing journal mode needs an exclusive lock.  If the
                    # database is already in the requested mode (commonly WAL
                    # with another process connected), there is nothing to do.
                    current = conn.execute('PRAGMA journal_mode').fetchone()
                    current = current[0] if current else None
                    if str(current).lower() != str(self.journal_mode).lower():
                        raise
            conn.text_factory = str
            cursor = conn.cursor()
            conn.commit()
            if not self.readonly:
                cursor.execute('PRAGMA synchronous=OFF')
        except Exception:
            self.log.exception("Failed to execute PRAGMA statements.")
            self.exception = sys.exc_info()
            raise

        return conn, cursor

    def run(self):
        #
        # Nb. this is what actually runs inside the new daemon thread.
        # self._lock is locked at this stage - see the initializer function.
        #
        try:
            conn, cursor = self._connect()
        finally:
            self._lock.release()

        res_ref = None
        while True:
            #
            # req: an SQL command or one of the --magic-- commands we use internally
            # arg: arguments for the command
            # res_ref: a weak reference to the queue into which responses must be placed
            # outer_stack: the outer stack, for producing more informative traces in case of error
            #
            req, arg, res_ref, outer_stack = self.reqs.get()

            if req == _REQUEST_CLOSE:
                assert res_ref, ('--close-- without return queue', res_ref)
                break
            elif req == _REQUEST_COMMIT:
                conn.commit()
                _put(res_ref, _RESPONSE_NO_MORE)
            else:
                try:
                    cursor.execute(req, arg)
                except Exception:
                    with self._lock:
                        self.exception = (e_type, e_value, e_tb) = sys.exc_info()

                    inner_stack = traceback.extract_stack()

                    # An exception occurred in our thread, but we may not
                    # immediately able to throw it in our calling thread, if it has
                    # no return `res` queue: log as level ERROR both the inner and
                    # outer exception immediately.
                    #
                    # Any iteration of res.get() or any next call will detect the
                    # inner exception and re-raise it in the calling Thread; though
                    # it may be confusing to see an exception for an unrelated
                    # statement, an ERROR log statement from the 'sqlitedict.*'
                    # namespace contains the original outer stack location.
                    self.log.error('Inner exception:')
                    for item in traceback.format_list(inner_stack):
                        self.log.error(item)
                    self.log.error('')  # deliniate traceback & exception w/blank line
                    for item in traceback.format_exception_only(e_type, e_value):
                        self.log.error(item)

                    self.log.error('')  # exception & outer stack w/blank line

                    if self._outer_stack:
                        self.log.error('Outer stack:')
                        for item in traceback.format_list(outer_stack):
                            self.log.error(item)
                        self.log.error('Exception will be re-raised at next call.')
                    else:
                        self.log.error(
                            'Unable to show the outer stack. Pass '
                            'outer_stack=True when initializing the '
                            'SqliteDict instance to show the outer stack.'
                        )

                if res_ref:
                    for rec in cursor:
                        if _put(res_ref, rec) == _PUT_REFERENT_DESTROYED:
                            #
                            # The queue we are sending responses to got garbage
                            # collected.  Nobody is listening anymore, so we
                            # stop sending responses.
                            #
                            break

                    _put(res_ref, _RESPONSE_NO_MORE)

                if self.autocommit:
                    conn.commit()

        self.log.debug('received: %s, send: --no more--', req)
        conn.close()

        _put(res_ref, _RESPONSE_NO_MORE)

    def check_raise_error(self):
        """
        Check for and raise exception for any previous sqlite query.

        For the `execute*` family of method calls, such calls are non-blocking and any
        exception raised in the thread cannot be handled by the calling Thread (usually
        MainThread).  This method is called on `close`, and prior to any subsequent
        calls to the `execute*` methods to check for and raise an exception in a
        previous call to the MainThread.
        """
        with self._lock:
            if self.exception:
                e_type, e_value, e_tb = self.exception

                # clear self.exception, if the caller decides to handle such
                # exception, we should not repeatedly re-raise it.
                self.exception = None

                self.log.error('An exception occurred from a previous statement, view '
                               'the logging namespace "sqlitedict" for outer stack.')

                # The third argument to raise is the traceback object, and it is
                # substituted instead of the current location as the place where
                # the exception occurred, this is so that when using debuggers such
                # as `pdb', or simply evaluating the naturally raised traceback, we
                # retain the original (inner) location of where the exception
                # occurred.
                reraise(e_type, e_value, e_tb)

    def execute(self, req, arg=None, res=None):
        """
        `execute` calls are non-blocking: just queue up the request and return immediately.

        :param req: The request (an SQL command)
        :param arg: Arguments to the SQL command
        :param res: A queue in which to place responses as they become available
        """
        self.check_raise_error()
        stack = None

        if self._outer_stack:
            # NOTE: This might be a lot of information to pump into an input
            # queue, affecting performance.  I've also seen earlier versions of
            # jython take a severe performance impact for throwing exceptions
            # so often.
            stack = traceback.extract_stack()[:-1]

        #
        # We pass a weak reference to the response queue instead of a regular
        # reference, because we want the queues to be garbage-collected
        # more aggressively.
        #
        res_ref = None
        if res:
            res_ref = weakref.ref(res)

        self.reqs.put((req, arg or tuple(), res_ref, stack))

    def executemany(self, req, items):
        for item in items:
            self.execute(req, item)
        self.check_raise_error()

    def select(self, req, arg=None):
        """
        Unlike sqlite's native select, this select doesn't handle iteration efficiently.

        The result of `select` starts filling up with values as soon as the
        request is dequeued, and although you can iterate over the result normally
        (`for res in self.select(): ...`), the entire result will be in memory.
        """
        res = Queue()  # results of the select will appear as items in this queue
        self.execute(req, arg, res)
        while True:
            rec = res.get()
            self.check_raise_error()
            if rec == _RESPONSE_NO_MORE:
                break
            yield rec

    def select_one(self, req, arg=None):
        """Return only the first row of the SELECT, or None if there are no matching rows."""
        try:
            return next(iter(self.select(req, arg)))
        except StopIteration:
            return None

    def commit(self, blocking=True):
        if blocking:
            # by default, we await completion of commit() unless
            # blocking=False.  This ensures any available exceptions for any
            # previous statement are thrown before returning, and that the
            # data has actually persisted to disk!
            self.select_one(_REQUEST_COMMIT)
        else:
            # otherwise, we fire and forget as usual.
            self.execute(_REQUEST_COMMIT)

    def close(self, force=False):
        if force:
            # If a SqliteDict is being killed or garbage-collected, then select_one()
            # could hang forever because run() might already have exited and therefore
            # can't process the request. Instead, push the close command to the requests
            # queue directly. If run() is still alive, it will exit gracefully. If not,
            # then there's nothing we can do anyway.
            self.reqs.put((_REQUEST_CLOSE, None, weakref.ref(Queue()), None))
        else:
            # we abuse 'select' to "iter" over a "--close--" statement so that we
            # can confirm the completion of close before joining the thread and
            # returning (by semaphore '--no more--'
            self.select_one(_REQUEST_CLOSE)
            self.join()


#
# Reference-table corrections
# ===========================
#
# A correction run pins one commit of a WAL database, validates the release
# number registered in that same commit, and then compares the *lookup facts*
# recorded for each original row against the pinned tables.  Only rows whose
# facts (table, queried key, hit/miss, returned key, SQLite storage class and
# value content) changed are sent through the original backfill function again.
# Rows that did not change are reused verbatim and neither the backfill function
# nor the value decoder is called for them.
#


class ReferenceError(RuntimeError):
    """Base class for reference snapshot and correction errors."""


class MissingReferenceDatabase(ReferenceError):
    """The reference database file does not exist or cannot be opened."""


class MissingReferenceTable(ReferenceError):
    """A required table is absent from the claimed reference commit."""


class ReleaseMismatch(ReferenceError):
    """The release number in the database is not the claimed release."""


class RowCorrectionError(ReferenceError):
    """A row failed while rerunning its backfill function.

    The exception carries ``row_number`` and the original exception.  When it is
    raised no correction result is returned, so a caller can never receive half
    of an acceptable batch.
    """

    def __init__(self, row_number, cause):
        self.row_number = row_number
        self.cause = cause
        ReferenceError.__init__(
            self,
            'row %r failed while rerunning its backfill function: %s'
            % (row_number, cause)
        )


class ReferenceLookupError(ReferenceError):
    """A lookup needed by a backfill function could not be satisfied."""


class ReferenceSchemaError(ReferenceError):
    """A table has a shape this API cannot interpret."""


def _quote_identifier(name):
    if not isinstance(name, str) or not name:
        raise ReferenceSchemaError('table name must be a non-empty string')
    return '"%s"' % name.replace('"', '""')


def _same_content(storage_type, left, right):
    """Compare two SQLite values using storage class and exact content."""
    if storage_type == 'null':
        return left is None and right is None
    if storage_type == 'integer':
        return type(left) is int and type(right) is int and left == right
    if storage_type == 'real':
        # struct.pack distinguishes -0.0 from 0.0 and treats NaNs bitwise.
        try:
            return struct.pack('>d', left) == struct.pack('>d', right)
        except (TypeError, struct.error):
            return left == right
    if storage_type == 'blob':
        return bytes(left) == bytes(right)
    return type(left) is type(right) and left == right


@dataclass(frozen=True)
class RawLookup(object):
    """One actual SQLite lookup result, before any value decoding."""

    key: object
    key_storage_type: str
    storage_type: str
    value: object

    @property
    def type(self):
        return self.storage_type

    @property
    def storage_class(self):
        return self.storage_type

    @property
    def value_type(self):
        return self.storage_type

    @property
    def key_type(self):
        return self.key_storage_type

    def __eq__(self, other):
        if not isinstance(other, RawLookup):
            return NotImplemented
        return (self.key == other.key
                and self.key_storage_type == other.key_storage_type
                and self.storage_type == other.storage_type
                and _same_content(self.storage_type, self.value, other.value))

    def __hash__(self):
        if self.storage_type == 'blob':
            value = bytes(self.value)
        elif self.storage_type == 'real':
            value = struct.pack('>d', self.value)
        else:
            value = self.value
        return hash((self.key, self.key_storage_type,
                     self.storage_type, value))


@dataclass(frozen=True)
class LookupFact(object):
    """A lookup performed for one original row.

    ``found=False`` is the only representation of "this key was absent".  A row
    that exists with SQL NULL is ``found=True`` with ``storage_type='null'`` and
    ``value=None``; the two are deliberately distinguishable.
    """

    row_number: object
    role: str
    table: str
    query_key: object
    found: bool
    key: object = None
    key_storage_type: object = None
    storage_type: object = None
    value: object = None
    key_column: object = 'key'
    value_column: object = 'value'

    def matches(self, raw):
        if not self.found:
            return raw is None
        if raw is None:
            return False
        return (self.key == raw.key
                and self.key_storage_type == raw.key_storage_type
                and self.storage_type == raw.storage_type
                and _same_content(self.storage_type, self.value, raw.value))


@dataclass(frozen=True)
class RowCredential(object):
    """Complete, replayable lookup evidence for one stable original row."""

    row_number: object
    product: object
    supplier: object
    region: object
    facts: tuple

    def looks_same_in(self, snapshot):
        """Return True when every recorded lookup still has the same result.

        No backfill function and no value decoder is involved here.
        """
        for fact in self.facts:
            try:
                raw = snapshot._raw_lookup(
                    fact.table, fact.query_key,
                    fact.key_column, fact.value_column)
            except MissingReferenceTable:
                # The table this fact was read from no longer exists in the
                # claimed release, so the lookup fact cannot be reused.
                return False
            if not fact.matches(raw):
                return False
        return True


@dataclass(frozen=True)
class RegionCorrection(object):
    """A region change for one original row."""

    row_number: object
    product: object
    supplier: object
    old_region: object
    new_region: object
    old_credential: RowCredential
    new_credential: RowCredential


@dataclass(frozen=True)
class RowOutcome(object):
    """What a correction run did with one row."""

    row_number: object
    product: object
    supplier: object
    old_region: object
    new_region: object
    rerun: bool
    reissued_credential: bool
    credential: RowCredential
    correction: object = None

    @property
    def region_changed(self):
        return self.correction is not None

    @property
    def facts_changed(self):
        return self.reissued_credential

    @property
    def old(self):
        return self.old_region

    @property
    def new(self):
        return self.new_region

    @property
    def row(self):
        return self.row_number

    @property
    def region(self):
        return self.new_region

    @property
    def changed(self):
        return self.correction is not None


class CorrectionCredentials(object):
    """Immutable collection of complete per-row credentials.

    It can be pickled as-is (including across processes), written with
    :meth:`save` and restored with :meth:`load`.
    """

    def __init__(self, entries=()):
        rows = {}
        if hasattr(entries, 'items'):
            for row_number, entry in entries.items():
                if isinstance(entry, RowCredential):
                    credential = entry
                elif isinstance(entry, (tuple, list)):
                    credential = RowCredential(*entry)
                else:
                    credential = entry
                if credential.row_number != row_number:
                    raise ValueError(
                        'credential for row %r is keyed as %r'
                        % (credential.row_number, row_number))
                if credential.row_number in rows:
                    raise ValueError('duplicate row number in credentials: %r'
                                     % (credential.row_number,))
                rows[credential.row_number] = credential
            self._rows = rows
            return
        for entry in entries:
            if isinstance(entry, RowCredential):
                credential = entry
            else:
                credential = RowCredential(*entry)
            if credential.row_number in rows:
                raise ValueError('duplicate row number in credentials: %r'
                                 % (credential.row_number,))
            rows[credential.row_number] = credential
        self._rows = rows

    def __getitem__(self, row_number):
        return self._rows[row_number]

    def get(self, row_number, default=None):
        return self._rows.get(row_number, default)

    def __contains__(self, row_number):
        return row_number in self._rows

    def __iter__(self):
        return iter(self._rows.values())

    def __len__(self):
        return len(self._rows)

    def keys(self):
        return self._rows.keys()

    def values(self):
        return self._rows.values()

    def items(self):
        return self._rows.items()

    def as_dict(self):
        return dict(self._rows)

    def to_dict(self):
        return dict(self._rows)

    def replace(self, credential):
        """Return a new set with ``credential`` replacing its row's entry."""
        rows = dict(self._rows)
        rows[credential.row_number] = credential
        return CorrectionCredentials(rows)

    def updated(self, *credentials):
        """Return a new set with the given credentials replaced/added."""
        rows = dict(self._rows)
        for credential in credentials:
            if isinstance(credential, (tuple, list)):
                credential = RowCredential(*credential)
            rows[credential.row_number] = credential
        return CorrectionCredentials(rows)

    def merge(self, other):
        """Return a new set; entries from ``other`` win on duplicate rows."""
        rows = dict(self._rows)
        for credential in other:
            if not isinstance(credential, RowCredential):
                credential = RowCredential(*credential)
            rows[credential.row_number] = credential
        return CorrectionCredentials(rows)

    def __eq__(self, other):
        if not isinstance(other, CorrectionCredentials):
            return NotImplemented
        return self._rows == other._rows

    def __repr__(self):
        return 'CorrectionCredentials(%d rows)' % len(self._rows)

    def copy(self):
        return CorrectionCredentials(self._rows.values())

    def save(self, filename):
        with io.open(filename, 'wb') as fh:
            fh.write(dumps(self, protocol=PICKLE_PROTOCOL))

    @classmethod
    def load(cls, filename):
        with io.open(filename, 'rb') as fh:
            data = fh.read()
        try:
            obj = loads(data)
        except Exception as exc:
            raise TypeError(
                'not a CorrectionCredentials file: %r (%s)'
                % (filename, exc))
        if isinstance(obj, cls):
            return obj
        if isinstance(obj, dict):
            return cls(obj)
        raise TypeError('not a CorrectionCredentials file: %r' % (filename,))


class CorrectionResult(object):
    """One complete correction delivery.

    ``corrections`` contains only output-region changes.  ``credentials`` is
    the complete evidence set for every original row in this run, whether it
    was rerun or reused, and is what the caller stores for the next release.
    Nothing is persisted by the run itself: if the caller ignores this result,
    the old credentials and the same release remain valid for a retry.
    """

    def __init__(self, release, outcomes):
        self.release = release
        self._outcomes = tuple(outcomes)
        self._by_row = dict((o.row_number, o) for o in self._outcomes)
        if len(self._by_row) != len(self._outcomes):
            raise ValueError('duplicate row number in correction result')

    def __iter__(self):
        return iter(self._outcomes)

    def __len__(self):
        return len(self._outcomes)

    def __getitem__(self, row_number):
        return self._by_row[row_number]

    def get(self, row_number, default=None):
        return self._by_row.get(row_number, default)

    def rows(self):
        return self._by_row

    @property
    def outcomes(self):
        return self._outcomes

    @property
    def corrections(self):
        return tuple(o.correction for o in self._outcomes if o.correction is not None)

    @property
    def credentials(self):
        return CorrectionCredentials(o.credential for o in self._outcomes)

    @property
    def rerun_rows(self):
        return tuple(o.row_number for o in self._outcomes if o.rerun)

    @property
    def reused_rows(self):
        return tuple(o.row_number for o in self._outcomes if not o.rerun)

    @property
    def reissued_rows(self):
        return tuple(o.row_number for o in self._outcomes if o.reissued_credential)

    def region_changes(self):
        return dict((c.row_number, (c.old_region, c.new_region))
                    for c in self.corrections)

    #: Common aliases used by callers of the correction entry point.
    @property
    def lookup_facts(self):
        return self.credentials

    @property
    def next_credentials(self):
        return self.credentials

    @property
    def evidence(self):
        return self.credentials

    @property
    def changes(self):
        return self.corrections


class PinnedTable(object):
    """A read-only view over one table of a :class:`ReferenceSnapshot`."""

    def __init__(self, snapshot, tablename, encode_key=identity, decode=identity,
                 decode_key=identity):
        self._snapshot = snapshot
        self.tablename = tablename
        self.encode_key = encode_key
        self.decode = decode
        self._decode_key = decode_key

    def __str__(self):
        return 'PinnedTable(%s:%s)' % (self._snapshot.filename, self.tablename)

    __repr__ = __str__

    def __len__(self):
        sql = 'SELECT COUNT(*) FROM %s' % _quote_identifier(self.tablename)
        return self._snapshot._select_one(sql)[0]

    def __contains__(self, key):
        return self._snapshot._raw_lookup(
            self.tablename, self.encode_key(key)) is not None

    def raw_get(self, key):
        return self._snapshot._raw_lookup(self.tablename, self.encode_key(key))

    def __getitem__(self, key):
        raw = self.raw_get(key)
        if raw is None:
            raise KeyError(key)
        return self.decode(raw.value)

    def get(self, key, default=None):
        raw = self.raw_get(key)
        if raw is None:
            return default
        return self.decode(raw.value)

    def keys(self):
        sql = 'SELECT key FROM %s ORDER BY rowid' % _quote_identifier(self.tablename)
        for row in self._snapshot._select(sql):
            yield self._decode_key(row[0])

    def values(self):
        sql = 'SELECT value FROM %s ORDER BY rowid' % _quote_identifier(self.tablename)
        for row in self._snapshot._select(sql):
            yield self.decode(row[0])

    def items(self):
        sql = 'SELECT key, value FROM %s ORDER BY rowid' % _quote_identifier(self.tablename)
        for key, value in self._snapshot._select(sql):
            yield self._decode_key(key), self.decode(value)

    def decode_key(self, key):
        return self._decode_key(key)

    def select(self, sql, params=()):
        return self._snapshot._select(sql, params)

    def select_one(self, sql, params=()):
        return self._snapshot._select_one(sql, params)

    def __setitem__(self, key, value):
        raise RuntimeError('Refusing to write to a pinned reference table')

    def __delitem__(self, key):
        raise RuntimeError('Refusing to delete from a pinned reference table')

    def update(self, *args, **kwargs):
        raise RuntimeError('Refusing to write to a pinned reference table')

    def clear(self):
        raise RuntimeError('Refusing to write to a pinned reference table')


class _HitBase(object):
    __slots__ = ('fact', '_decoder', '_region', '_decoded')

    def __init__(self, fact, decoder):
        self.fact = fact
        self._decoder = decoder
        self._region = None
        self._decoded = False

    @property
    def key(self):
        return self.fact.key

    @property
    def value(self):
        return self.fact.value

    @property
    def storage_type(self):
        return self.fact.storage_type

    @property
    def region(self):
        if not self._decoded:
            self._region = self._decoder(self.fact.value)
            self._decoded = True
        return self._region

    def __repr__(self):
        return '%s(key=%r, storage_type=%r, value=%r)' % (
            type(self).__name__, self.key, self.storage_type, self.value)


class OverrideHit(_HitBase):
    """A real override row.  SQL NULL is a hit, not a miss."""


class SupplierHit(_HitBase):
    """A supplier default row."""


#: Returned by ``RegionLookup.override_value`` when the override key is absent.
OVERRIDE_MISSING = object()


class RegionAccessor(object):
    """Ambient lookup context for original backfill functions.

    Functions that only accept the row (``def backfill(row): ...``) can reach
    the current row's :class:`RegionLookup` through :func:`current_lookup` or
    this object::

        REGION.override(product)            # None on a miss
        REGION.resolve(product, supplier)   # override, else supplier default

    Outside :meth:`ReferenceSnapshot.correct` the accessor raises
    :class:`ReferenceLookupError` rather than silently reading a live database.
    """

    _current = contextvars.ContextVar('sqlitedict_region_lookup', default=None)

    def _lookup(self):
        lookup = self._current.get()
        if lookup is None:
            raise ReferenceLookupError(
                'no correction lookup is active in this context')
        return lookup

    def override(self, product):
        return self._lookup().override(product)

    def resolve(self, product, supplier):
        return self._lookup().resolve(product, supplier)

    region = resolve
    lookup_region = resolve

    def supplier(self, supplier):
        return self._lookup().supplier(supplier)

    def get(self, product, default=None):
        return self._lookup().get(product, default)

    def __getitem__(self, product):
        return self._lookup()[product]

    def __contains__(self, product):
        return product in self._lookup()


REGION = RegionAccessor()


def current_lookup():
    """Return the :class:`RegionLookup` of the row currently being rerun."""
    return REGION._lookup()


class RegionLookup(object):
    """Lookup context handed to the original per-row backfill function.

    The usual implementation is simply::

        def backfill(row, ref):
            return ref.resolve(row['product'], row['supplier'])

    ``resolve`` queries the override table first and only on a miss reads the
    supplier default.  Calling :meth:`override` directly is also supported;
    it returns ``None`` for an absent key, while a row holding SQL NULL is a
    normal :class:`OverrideHit`.
    """

    def __init__(self, snapshot, row_number, reference_table, supplier_table,
                 encode_key, supplier_encode_key, decode):
        self._snapshot = snapshot
        self.row_number = row_number
        self.reference_table = reference_table
        self.supplier_table = supplier_table
        self.encode_key = encode_key
        self.supplier_encode_key = supplier_encode_key
        self.decode = decode
        self.facts = []
        self._reference_columns = snapshot._key_value_columns(reference_table)
        self._supplier_columns = (
            snapshot._key_value_columns(supplier_table)
            if supplier_table is not None else None)

    def _record(self, role, table, query_key, raw, columns=(('key', 'value'))):
        key_column, value_column = columns
        if raw is None:
            fact = LookupFact(self.row_number, role, table, query_key, False,
                              key_column=key_column, value_column=value_column)
        else:
            fact = LookupFact(self.row_number, role, table, query_key, True,
                              raw.key, raw.key_storage_type,
                              raw.storage_type, raw.value,
                              key_column, value_column)
        self.facts.append(fact)
        return fact

    def _lookup(self, tablename, query_key, columns):
        key_column, value_column = columns
        return self._snapshot._raw_lookup(
            tablename, query_key, key_column, value_column)

    def lookup_raw(self, tablename, query_key, key_column='key',
                   value_column='value'):
        """Perform an explicit, recorded lookup in any pinned table.

        ``query_key`` is already encoded.  Returns ``None`` for a miss, or a
        :class:`RawLookup` carrying the actual key, storage class and value.
        """
        raw = self._snapshot._raw_lookup(
            tablename, query_key, key_column, value_column)
        self._record('explicit', tablename, query_key, raw,
                     (key_column, value_column))
        return raw

    def override(self, product):
        """Look up ``product`` in the override table.

        Returns ``None`` only when no row exists for the encoded key.  A row
        containing integer 1, real 1.0 or SQL NULL all return an
        :class:`OverrideHit`.
        """
        query_key = self.encode_key(product)
        raw = self._lookup(self.reference_table, query_key,
                           self._reference_columns)
        fact = self._record('override', self.reference_table, query_key, raw,
                            self._reference_columns)
        if raw is None:
            return None
        return OverrideHit(fact, self.decode)

    def override_record(self, product):
        """Return the raw SQLite row for ``product``, or ``None`` on a miss."""
        query_key = self.encode_key(product)
        raw = self._lookup(self.reference_table, query_key,
                           self._reference_columns)
        self._record('override', self.reference_table, query_key, raw,
                     self._reference_columns)
        return raw

    def override_value(self, product):
        hit = self.override(product)
        if hit is None:
            return OVERRIDE_MISSING
        return hit.region

    def supplier(self, supplier):
        """Look up the supplier's default region in the pinned commit."""
        if self.supplier_table is None:
            self._record('supplier', '<supplier-lookup>', supplier, None)
            raise ReferenceLookupError(
                'no supplier table is configured for supplier %r' % (supplier,))
        query_key = self.supplier_encode_key(supplier)
        raw = self._lookup(self.supplier_table, query_key,
                           self._supplier_columns)
        fact = self._record('supplier', self.supplier_table, query_key, raw,
                            self._supplier_columns)
        if raw is None:
            raise ReferenceLookupError(
                'supplier %r is absent from table %r'
                % (supplier, self.supplier_table))
        return SupplierHit(fact, self.decode)

    def supplier_value(self, supplier):
        return self.supplier(supplier).region

    def __getitem__(self, product):
        hit = self.override(product)
        if hit is None:
            raise KeyError(product)
        return hit.region

    def get(self, product, default=None):
        hit = self.override(product)
        return default if hit is None else hit.region

    def __contains__(self, product):
        return self.override_record(product) is not None

    def resolve(self, product, supplier):
        """Override first; supplier default only when the key is absent."""
        hit = self.override(product)
        if hit is not None:
            return hit.region
        return self.supplier(supplier).region

    region_for = resolve
    lookup_region = resolve
    region = resolve


class ReferenceSnapshot(object):
    """One strictly read-only, pinned commit of a reference database.

    Construct with :meth:`SqliteDict.open_reference` or the module-level
    :func:`open_reference`.  The release number is read from ``release_table``
    and checked before the snapshot is handed back.  The SQLite read
    transaction remains open until :meth:`close`, so every table read through
    this object (including a table first opened after a writer committed a new
    release) observes the same commit.

    Typical use::

        with SqliteDict.open_reference(path, release=55,
                                       reference_table='regions',
                                       supplier_table='suppliers') as ref:
            result = ref.correct(
                rows, backfill,
                credentials=old_credentials,
                row_number=lambda row: row['line'],
                product=lambda row: row['product'],
                supplier=lambda row: row['supplier'],
                encode_key=job.encode_key,
                decode=job.decode,
            )
        result.corrections       # only actual region changes
        result.credentials       # complete credentials for the next release
    """

    def __init__(self, filename, release=None, reference_table='regions',
                 release_table='release', supplier_table='suppliers',
                 release_column=None, timeout=5, encode_key=identity,
                 supplier_encode_key=None, decode=identity):
        if filename is None:
            raise MissingReferenceDatabase('no reference database was given')
        if filename == ':memory:':
            raise MissingReferenceDatabase(
                'a correction snapshot requires a database file, not :memory:')

        path = os.path.abspath(filename)
        if not os.path.isfile(path):
            raise MissingReferenceDatabase(
                'reference database does not exist: %s' % path)
        self.filename = path
        self.requested_release = release
        self.reference_table = reference_table
        self.release_table = release_table
        self.supplier_table = supplier_table
        self.release_column = release_column
        self.encode_key = encode_key
        self.supplier_encode_key = supplier_encode_key or encode_key
        self.decode = decode
        self._lock = threading.RLock()
        self._closed = False
        self._names = set()

        uri = Path(path).as_uri() + '?mode=ro'
        try:
            conn = sqlite3.connect(
                uri, uri=True, isolation_level=None,
                check_same_thread=False, timeout=timeout)
        except sqlite3.Error as exc:
            raise MissingReferenceDatabase(
                'cannot open reference database %s: %s' % (path, exc))
        self._conn = conn

        try:
            try:
                conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
            except sqlite3.DatabaseError as exc:
                raise MissingReferenceDatabase(
                    'not a readable SQLite reference database %s: %s'
                    % (path, exc))
            conn.execute('PRAGMA query_only = ON')
            # This is the commit-pinning point.  Everything, including tables
            # opened later through this object, reads this same snapshot.
            conn.execute('BEGIN')
            names = self._table_names()
            self._names = names
            self.release_table = _discover_table(
                names, release_table, 'release',
                ['reference_release', 'releases', 'meta', 'metadata',
                 'version'], 'release')
            self.reference_table = _discover_table(
                names, reference_table, 'regions',
                ['region', 'overrides', 'override', 'region_overrides',
                 'reference', 'reference_regions'], 'reference')
            if supplier_table is not None:
                supplier_table = _discover_table(
                    names, supplier_table, 'suppliers',
                    ['supplier', 'vendors', 'vendor', 'supplier_regions'],
                    'supplier')
                self.supplier_table = supplier_table
            self.release = _coerce_release(self._read_release())
            if release is not None and self.release != _coerce_release(release):
                raise ReleaseMismatch(
                    'database release is %r, but %r was claimed'
                    % (self.release, release))
            self._validate_key_value_table(self.reference_table)
            if self.supplier_table is not None:
                self._validate_key_value_table(self.supplier_table)
        except Exception:
            try:
                conn.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            conn.close()
            self._closed = True
            raise

    def _table_names(self):
        rows = self._select(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")
        return set(row[0] for row in rows)

    def _key_value_columns(self, tablename):
        columns = [row[1] for row in self._select(
            'PRAGMA table_info(%s)' % _quote_identifier(tablename))]
        if 'key' in columns and 'value' in columns:
            return ('key', 'value')
        raise ReferenceSchemaError(
            'table %r must have key and value columns, found %r'
            % (tablename, columns))

    def _validate_key_value_table(self, tablename):
        self._key_value_columns(tablename)

    def _read_release(self):
        table = _quote_identifier(self.release_table)
        columns = [row[1] for row in self._select('PRAGMA table_info(%s)' % table)]
        if not columns:
            raise ReferenceSchemaError(
                'release table %r has no columns' % (self.release_table,))

        def rows_for(sql, params=()):
            rows = self._select(sql, params)
            if len(rows) > 1:
                raise ReferenceSchemaError(
                    'release table %r contains more than one release'
                    % (self.release_table,))
            return rows

        def only_known_columns(*names):
            if len(columns) != len(names) or set(columns) != set(names):
                raise ReferenceSchemaError(
                    'release table %r is not recognisable (columns: %r); '
                    'pass release_column to name the release column'
                    % (self.release_table, columns))

        if self.release_column is not None:
            if self.release_column not in columns:
                raise ReferenceSchemaError(
                    'release column %r is absent from %r'
                    % (self.release_column, self.release_table))
            rows = rows_for('SELECT %s FROM %s'
                            % (_quote_identifier(self.release_column), table))
            if not rows:
                raise ReferenceSchemaError(
                    'release table %r is empty' % (self.release_table,))
            return rows[0][0]

        if len(columns) == 1:
            rows = rows_for('SELECT %s FROM %s'
                            % (_quote_identifier(columns[0]), table))
            if not rows:
                raise ReferenceSchemaError(
                    'release table %r is empty' % (self.release_table,))
            return rows[0][0]

        if 'key' in columns and 'value' in columns:
            only_known_columns('key', 'value')
            for key in ('release', 'version', 'reference_release',
                        'release_id'):
                rows = self._select(
                    'SELECT value FROM %s WHERE key = ?' % table, (key,))
                if len(rows) == 1:
                    return rows[0][0]
            rows = rows_for('SELECT value FROM %s' % table)
            if rows:
                return rows[0][0]
            raise ReferenceSchemaError(
                'release table %r is empty' % (self.release_table,))

        for single in ('key', 'release', 'version', 'reference_release',
                       'release_id', 'version_id', 'id', 'value'):
            if columns == [single]:
                rows = rows_for('SELECT %s FROM %s'
                                % (_quote_identifier(single), table))
                if not rows:
                    raise ReferenceSchemaError(
                        'release table %r is empty' % (self.release_table,))
                return rows[0][0]

        rows = rows_for('SELECT * FROM %s' % table)
        if len(rows) == 1:
            for column in ('release', 'version', 'reference_release',
                           'release_id', 'version_id', 'id', 'value'):
                if column in columns:
                    return rows[0][columns.index(column)]

        raise ReferenceSchemaError(
            'cannot find a release number in table %r (columns: %r); '
            'pass release_column to name it'
            % (self.release_table, columns))

    def _check_open(self):
        if self._closed:
            raise ReferenceError('reference snapshot is closed')

    def _select(self, sql, params=()):
        with self._lock:
            self._check_open()
            return self._conn.execute(sql, params).fetchall()

    def _select_one(self, sql, params=()):
        rows = self._select(sql, params)
        return rows[0] if rows else None

    def _raw_lookup(self, tablename, query_key, key_column='key',
                    value_column='value'):
        self._check_open()
        if tablename not in self._names:
            raise MissingReferenceTable(
                'table %r is missing from claimed release %r'
                % (tablename, self.release))
        key_sql = _quote_identifier(key_column)
        value_sql = _quote_identifier(value_column)
        sql = ('SELECT %s, typeof(%s), %s, typeof(%s) FROM %s WHERE %s = ?'
               % (key_sql, key_sql, value_sql, value_sql,
                  _quote_identifier(tablename), key_sql))
        rows = self._select(sql, (query_key,))
        if not rows:
            return None
        key, key_storage_type, value, storage_type = rows[0]
        return RawLookup(key, key_storage_type, storage_type, value)

    def table(self, tablename, encode_key=None, decode=None,
              decode_key=None):
        """Open a read-only table view bound to this pinned commit."""
        self._check_open()
        if tablename not in self._names:
            raise MissingReferenceTable(
                'table %r is missing from claimed release %r'
                % (tablename, self.release))
        table = PinnedTable(
            self, tablename,
            encode_key=self.encode_key if encode_key is None else encode_key,
            decode=self.decode if decode is None else decode,
            decode_key=decode_key if decode_key is not None else identity)
        return table

    open_table = table
    read_table = table

    @property
    def reference(self):
        return self.table(self.reference_table)

    @property
    def suppliers(self):
        if self.supplier_table is None:
            raise MissingReferenceTable('no supplier table is configured')
        return self.table(self.supplier_table)

    def _invoke_backfill(self, backfill, row, lookup):
        try:
            signature = inspect.signature(backfill)
        except (TypeError, ValueError):
            return backfill(row, lookup)

        positional = 0
        keyword_lookup = False
        var_positional = False
        for parameter in signature.parameters.values():
            if parameter.kind == parameter.VAR_POSITIONAL:
                var_positional = True
            elif parameter.kind in (parameter.POSITIONAL_ONLY,
                                    parameter.POSITIONAL_OR_KEYWORD):
                positional += 1
                if parameter.name in ('lookup', 'reference', 'ref'):
                    keyword_lookup = True
            elif parameter.kind == parameter.KEYWORD_ONLY:
                if parameter.name in ('lookup', 'reference', 'ref'):
                    keyword_lookup = True
        if var_positional or positional >= 2:
            return backfill(row, lookup)
        if keyword_lookup:
            return backfill(row, lookup=lookup)
        if positional == 1:
            # A single-argument original function reaches the same recorded
            # lookup through current_lookup() / REGION.
            return backfill(row)
        raise TypeError(
            'backfill must accept (row, reference) so lookup evidence can be '
            'recorded; got signature %s' % (signature,))

    def _run_row(self, row, row_number, product, supplier, backfill,
                 reference_table=None, supplier_table=None, encode_key=None,
                 supplier_encode_key=None, decode=None):
        lookup = RegionLookup(
            self, row_number,
            self.reference_table if reference_table is None else reference_table,
            self.supplier_table if supplier_table is None else supplier_table,
            self.encode_key if encode_key is None else encode_key,
            self.supplier_encode_key if supplier_encode_key is None else supplier_encode_key,
            self.decode if decode is None else decode)
        token = REGION._current.set(lookup)
        try:
            region = self._invoke_backfill(backfill, row, lookup)
            credential = RowCredential(
                row_number, product, supplier, region, tuple(lookup.facts))
        except RowCorrectionError:
            raise
        except Exception as exc:
            raise RowCorrectionError(row_number, exc)
        finally:
            REGION._current.reset(token)
        return credential

    def correct(self, rows, backfill=None, credentials=None, row_number=None,
                product=None, supplier=None, reference_table=None,
                supplier_table=None, encode_key=None, supplier_encode_key=None,
                decode=None, job=None):
        """Produce corrections and complete credentials in one atomic run.

        ``rows`` retains its order and each item's stable original row number is
        obtained through ``row_number`` (or common mapping/attribute names).
        ``backfill(row, lookup)`` is the original backfill function and must be
        rerunnable for any single row.  ``credentials`` is the credential set
        from the previous release, or ``None`` on the first backfill.

        A job object can be passed as ``job`` (or as ``backfill`` when it is not
        callable); its ``backfill`` / ``run_row`` method and its declared
        ``encode_key`` / ``supplier_encode_key`` / ``decode`` are used unless
        supplied explicitly.

        If any row raises, :class:`RowCorrectionError` is raised and no result
        is returned.  Data is never written to the reference database.
        """
        self._check_open()
        if job is None and backfill is not None and not callable(backfill):
            job = backfill
            backfill = None
        if job is not None:
            if backfill is None:
                backfill = _resolve_callable(
                    job, ('backfill', 'run_row', 'fill_row', 'backfill_row',
                          'recompute'))
            if encode_key is None:
                encode_key = _resolve_callable(
                    job, ('encode_key', 'key_encoder', 'encode_lookup_key'))
            if supplier_encode_key is None:
                supplier_encode_key = _resolve_callable(
                    job, ('supplier_encode_key', 'encode_supplier_key',
                          'supplier_key_encoder'))
            if decode is None:
                decode = _resolve_callable(
                    job, ('decode', 'value_decoder', 'decode_value'))
            if row_number is None:
                row_number = _resolve_callable(
                    job, ('row_number', 'get_row_number', 'row_key'))
            if product is None:
                product = _resolve_callable(
                    job, ('product', 'get_product', 'product_of'))
            if supplier is None:
                supplier = _resolve_callable(
                    job, ('supplier', 'get_supplier', 'supplier_of'))
        if backfill is None or not callable(backfill):
            raise TypeError('correct() requires a callable backfill function')

        effective_reference = (self.reference_table if reference_table is None
                               else reference_table)
        effective_supplier = (self.supplier_table if supplier_table is None
                              else supplier_table)
        if effective_reference not in self._names:
            raise MissingReferenceTable(
                'reference table %r is missing from claimed release %r'
                % (effective_reference, self.release))
        self._validate_key_value_table(effective_reference)
        if effective_supplier is not None:
            if effective_supplier not in self._names:
                raise MissingReferenceTable(
                    'supplier table %r is missing from claimed release %r'
                    % (effective_supplier, self.release))
            self._validate_key_value_table(effective_supplier)

        effective_encode = (self.encode_key if encode_key is None
                            else encode_key)
        if supplier_encode_key is not None:
            effective_supplier_encode = supplier_encode_key
        elif encode_key is not None:
            effective_supplier_encode = encode_key
        elif effective_supplier == self.supplier_table:
            effective_supplier_encode = self.supplier_encode_key
        elif self.supplier_encode_key is self.encode_key:
            # Same codec was declared for both tables, so follow the override
            # codec supplied for this run too.
            effective_supplier_encode = effective_encode
        else:
            effective_supplier_encode = self.supplier_encode_key
        effective_decode = self.decode if decode is None else decode

        row_number = row_number or _default_row_number
        product = product or _default_product
        supplier = supplier or _default_supplier
        old_credentials = credentials
        if old_credentials is None:
            old_credentials = CorrectionCredentials()
        elif not isinstance(old_credentials, CorrectionCredentials):
            old_credentials = CorrectionCredentials(old_credentials)

        outcomes = []
        seen = set()
        for row in rows:
            try:
                number = row_number(row)
                row_product = product(row)
                row_supplier = supplier(row)
            except Exception as exc:
                raise RowCorrectionError('<unknown>', exc)
            if number in seen:
                raise ValueError('duplicate original row number: %r' % (number,))
            seen.add(number)

            previous = old_credentials.get(number)
            reused = False
            if previous is not None:
                if (previous.product == row_product
                        and previous.supplier == row_supplier
                        and previous.looks_same_in(self)):
                    credential = previous
                    reused = True
                else:
                    credential = self._run_row(
                        row, number, row_product, row_supplier, backfill,
                        effective_reference, effective_supplier,
                        effective_encode, effective_supplier_encode,
                        effective_decode)
            else:
                credential = self._run_row(
                    row, number, row_product, row_supplier, backfill,
                    effective_reference, effective_supplier,
                    effective_encode, effective_supplier_encode,
                    effective_decode)

            old_region = previous.region if previous is not None else None
            if reused:
                outcome = RowOutcome(
                    number, row_product, row_supplier, old_region,
                    credential.region, False, False, credential)
            else:
                correction = None
                if previous is not None and old_region != credential.region:
                    correction = RegionCorrection(
                        number, row_product, row_supplier,
                        old_region, credential.region, previous, credential)
                outcome = RowOutcome(
                    number, row_product, row_supplier, old_region,
                    credential.region, True, True, credential, correction)
            outcomes.append(outcome)
        return CorrectionResult(self.release, outcomes)

    correct_rows = correct
    run_corrections = correct
    correct_for_release = correct
    issue_corrections = correct

    def rerun_row(self, row, backfill, row_number=None, product=None,
                  supplier=None, reference_table=None, supplier_table=None,
                  encode_key=None, supplier_encode_key=None, decode=None,
                  credentials=None):
        """Rerun exactly one original row and return its fresh credential."""
        result = self.correct(
            [row], backfill, credentials=credentials,
            row_number=row_number, product=product, supplier=supplier,
            reference_table=reference_table, supplier_table=supplier_table,
            encode_key=encode_key, supplier_encode_key=supplier_encode_key,
            decode=decode)
        return result.outcomes[0].credential

    def close(self):
        if getattr(self, '_closed', True):
            return
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            self._conn.close()
            self._names.clear()

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *exc_info):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def _coerce_release(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, bytes):
        # A release registered through SqliteDict itself is pickled.
        try:
            return _coerce_release(loads(value))
        except Exception:
            pass
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            return value
    if isinstance(value, str) and re.match(r'^[+-]?\d+$', value.strip()):
        return int(value.strip())
    return value


def _discover_table(names, requested, default_name, aliases, kind):
    if requested in names:
        return requested
    if requested == default_name:
        # Only the built-in default may fall back to conventional table names.
        # An explicitly named missing table is always an error.
        for candidate in aliases:
            if candidate in names:
                return candidate
    raise MissingReferenceTable(
        '%s table %r is missing' % (kind, requested))


def _row_field(row, names):
    for name in names:
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            pass
        if hasattr(row, name):
            return getattr(row, name)
    raise KeyError(names)


def _default_row_number(row):
    if isinstance(row, (int, str)):
        return row
    names = ('row_number', 'row_no', 'row_number_original', 'line_number',
             'line_no', 'line', 'source_row', 'source_row_number',
             'original_row', 'original_row_number', 'original_line',
             'record_number', 'record_no', 'seq', 'sequence',
             'id', 'row_id', 'n')
    try:
        return _row_field(row, names)
    except KeyError:
        pass
    if isinstance(row, (tuple, list)) and row:
        return row[0]
    raise TypeError(
        'cannot determine the stable original row number; pass row_number=...')


def _default_product(row):
    names = ('product', 'product_id', 'product_code', 'product_no',
             'sku', 'item', 'item_id', 'p')
    try:
        return _row_field(row, names)
    except KeyError:
        pass
    if isinstance(row, (tuple, list)) and len(row) >= 2:
        return row[1]
    raise TypeError('cannot determine the product; pass product=...')


def _default_supplier(row):
    names = ('supplier', 'supplier_id', 'supplier_code', 'supplier_no',
             'vendor', 'vendor_id', 'vendor_code', 's')
    try:
        return _row_field(row, names)
    except KeyError:
        pass
    if isinstance(row, (tuple, list)) and len(row) >= 3:
        return row[2]
    raise TypeError('cannot determine the supplier; pass supplier=...')


def _resolve_callable(job, candidates):
    for name in candidates:
        value = getattr(job, name, None)
        if value is not None:
            return value
    return None



