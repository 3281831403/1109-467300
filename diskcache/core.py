"""Core disk and file backed cache API.
"""

import codecs
import contextlib as cl
import errno
import functools as ft
import hashlib
import io
import json
import os
import os.path as op
import pickle
import pickletools
import sqlite3
import struct
import tempfile
import threading
import time
import warnings
import zlib

from .intervals import (
    MIRROR,
    REVIEW,
    Dispute,
    DisputeGroup,
    Gap,
    IntervalResult,
    ReadSpan,
    ReceiptConflict,
)


def full_name(func):
    """Return full name of `func` by adding the module and function name."""
    return func.__module__ + '.' + func.__qualname__


class Constant(tuple):
    """Pretty display of immutable constant."""

    def __new__(cls, name):
        return tuple.__new__(cls, (name,))

    def __repr__(self):
        return '%s' % self[0]


DBNAME = 'cache.db'
ENOVAL = Constant('ENOVAL')
UNKNOWN = Constant('UNKNOWN')


def interval_token(value):
    """Return a stable database token for an attachment or revision value."""
    return pickle.dumps(value, protocol=4)


def interval_kind(kind):
    """Normalize a receipt kind to ``MIRROR`` or ``REVIEW``."""
    if kind is None:
        return MIRROR
    if isinstance(kind, bool):
        return REVIEW if kind else MIRROR
    if isinstance(kind, int) and kind in (MIRROR, REVIEW):
        return kind
    text = str(kind).strip().lower()
    if text in ('mirror', 'source', 'provider', 'original', 'normal'):
        return MIRROR
    if text in ('review', 'verified', 'check', 'audit', 'corrected'):
        return REVIEW
    raise ValueError('invalid receipt kind: %r' % (kind,))


MODE_NONE = 0
MODE_RAW = 1
MODE_BINARY = 2
MODE_TEXT = 3
MODE_PICKLE = 4

DEFAULT_SETTINGS = {
    'statistics': 0,  # False
    'tag_index': 0,  # False
    'eviction_policy': 'least-recently-stored',
    'size_limit': 2**30,  # 1gb
    'cull_limit': 10,
    'sqlite_auto_vacuum': 1,  # FULL
    'sqlite_cache_size': 2**13,  # 8,192 pages
    'sqlite_journal_mode': 'wal',
    'sqlite_mmap_size': 2**26,  # 64mb
    'sqlite_synchronous': 1,  # NORMAL
    'disk_min_file_size': 2**15,  # 32kb
    'disk_pickle_protocol': pickle.HIGHEST_PROTOCOL,
}

METADATA = {
    'count': 0,
    'size': 0,
    'hits': 0,
    'misses': 0,
}

EVICTION_POLICY = {
    'none': {
        'init': None,
        'get': None,
        'cull': None,
    },
    'least-recently-stored': {
        'init': (
            'CREATE INDEX IF NOT EXISTS Cache_store_time ON'
            ' Cache (store_time)'
        ),
        'get': None,
        'cull': 'SELECT {fields} FROM Cache ORDER BY store_time LIMIT ?',
    },
    'least-recently-used': {
        'init': (
            'CREATE INDEX IF NOT EXISTS Cache_access_time ON'
            ' Cache (access_time)'
        ),
        'get': 'access_time = {now}',
        'cull': 'SELECT {fields} FROM Cache ORDER BY access_time LIMIT ?',
    },
    'least-frequently-used': {
        'init': (
            'CREATE INDEX IF NOT EXISTS Cache_access_count ON'
            ' Cache (access_count)'
        ),
        'get': 'access_count = access_count + 1',
        'cull': 'SELECT {fields} FROM Cache ORDER BY access_count LIMIT ?',
    },
}


class Disk:
    """Cache key and value serialization for SQLite database and files."""

    def __init__(self, directory, min_file_size=0, pickle_protocol=0):
        """Initialize disk instance.

        :param str directory: directory path
        :param int min_file_size: minimum size for file use
        :param int pickle_protocol: pickle protocol for serialization

        """
        self._directory = directory
        self.min_file_size = min_file_size
        self.pickle_protocol = pickle_protocol

    def hash(self, key):
        """Compute portable hash for `key`.

        :param key: key to hash
        :return: hash value

        """
        mask = 0xFFFFFFFF
        disk_key, _ = self.put(key)
        type_disk_key = type(disk_key)

        if type_disk_key is sqlite3.Binary:
            return zlib.adler32(disk_key) & mask
        elif type_disk_key is str:
            return zlib.adler32(disk_key.encode('utf-8')) & mask  # noqa
        elif type_disk_key is int:
            return disk_key % mask
        else:
            assert type_disk_key is float
            return zlib.adler32(struct.pack('!d', disk_key)) & mask

    def put(self, key):
        """Convert `key` to fields key and raw for Cache table.

        :param key: key to convert
        :return: (database key, raw boolean) pair

        """
        # pylint: disable=unidiomatic-typecheck
        type_key = type(key)

        if type_key is bytes:
            return sqlite3.Binary(key), True
        elif (
            (type_key is str)
            or (
                type_key is int
                and -9223372036854775808 <= key <= 9223372036854775807
            )
            or (type_key is float)
        ):
            return key, True
        else:
            data = pickle.dumps(key, protocol=self.pickle_protocol)
            result = pickletools.optimize(data)
            return sqlite3.Binary(result), False

    def get(self, key, raw):
        """Convert fields `key` and `raw` from Cache table to key.

        :param key: database key to convert
        :param bool raw: flag indicating raw database storage
        :return: corresponding Python key

        """
        # pylint: disable=unidiomatic-typecheck
        if raw:
            return bytes(key) if type(key) is sqlite3.Binary else key
        else:
            return pickle.load(io.BytesIO(key))

    def store(self, value, read, key=UNKNOWN):
        """Convert `value` to fields size, mode, filename, and value for Cache
        table.

        :param value: value to convert
        :param bool read: True when value is file-like object
        :param key: key for item (default UNKNOWN)
        :return: (size, mode, filename, value) tuple for Cache table

        """
        # pylint: disable=unidiomatic-typecheck
        type_value = type(value)
        min_file_size = self.min_file_size

        if (
            (type_value is str and len(value) < min_file_size)
            or (
                type_value is int
                and -9223372036854775808 <= value <= 9223372036854775807
            )
            or (type_value is float)
        ):
            return 0, MODE_RAW, None, value
        elif type_value is bytes:
            if len(value) < min_file_size:
                return 0, MODE_RAW, None, sqlite3.Binary(value)
            else:
                filename, full_path = self.filename(key, value)
                self._write(full_path, io.BytesIO(value), 'xb')
                return len(value), MODE_BINARY, filename, None
        elif type_value is str:
            filename, full_path = self.filename(key, value)
            self._write(full_path, io.StringIO(value), 'x', 'UTF-8')
            size = op.getsize(full_path)
            return size, MODE_TEXT, filename, None
        elif read:
            reader = ft.partial(value.read, 2**22)
            filename, full_path = self.filename(key, value)
            iterator = iter(reader, b'')
            size = self._write(full_path, iterator, 'xb')
            return size, MODE_BINARY, filename, None
        else:
            result = pickle.dumps(value, protocol=self.pickle_protocol)

            if len(result) < min_file_size:
                return 0, MODE_PICKLE, None, sqlite3.Binary(result)
            else:
                filename, full_path = self.filename(key, value)
                self._write(full_path, io.BytesIO(result), 'xb')
                return len(result), MODE_PICKLE, filename, None

    def _write(self, full_path, iterator, mode, encoding=None):
        full_dir, _ = op.split(full_path)

        for count in range(1, 11):
            with cl.suppress(OSError):
                os.makedirs(full_dir)

            try:
                # Another cache may have deleted the directory before
                # the file could be opened.
                writer = open(full_path, mode, encoding=encoding)
            except OSError:
                if count == 10:
                    # Give up after 10 tries to open the file.
                    raise
                continue

            with writer:
                size = 0
                for chunk in iterator:
                    size += len(chunk)
                    writer.write(chunk)
                return size

    def fetch(self, mode, filename, value, read):
        """Convert fields `mode`, `filename`, and `value` from Cache table to
        value.

        :param int mode: value mode raw, binary, text, or pickle
        :param str filename: filename of corresponding value
        :param value: database value
        :param bool read: when True, return an open file handle
        :return: corresponding Python value
        :raises: IOError if the value cannot be read

        """
        # pylint: disable=unidiomatic-typecheck,consider-using-with
        if mode == MODE_RAW:
            return bytes(value) if type(value) is sqlite3.Binary else value
        elif mode == MODE_BINARY:
            if read:
                return open(op.join(self._directory, filename), 'rb')
            else:
                with open(op.join(self._directory, filename), 'rb') as reader:
                    return reader.read()
        elif mode == MODE_TEXT:
            full_path = op.join(self._directory, filename)
            with open(full_path, 'r', encoding='UTF-8') as reader:
                return reader.read()
        elif mode == MODE_PICKLE:
            if value is None:
                with open(op.join(self._directory, filename), 'rb') as reader:
                    return pickle.load(reader)
            else:
                return pickle.load(io.BytesIO(value))

    def filename(self, key=UNKNOWN, value=UNKNOWN):
        """Return filename and full-path tuple for file storage.

        Filename will be a randomly generated 28 character hexadecimal string
        with ".val" suffixed. Two levels of sub-directories will be used to
        reduce the size of directories. On older filesystems, lookups in
        directories with many files may be slow.

        The default implementation ignores the `key` and `value` parameters.

        In some scenarios, for example :meth:`Cache.push
        <diskcache.Cache.push>`, the `key` or `value` may not be known when the
        item is stored in the cache.

        :param key: key for item (default UNKNOWN)
        :param value: value for item (default UNKNOWN)

        """
        # pylint: disable=unused-argument
        hex_name = codecs.encode(os.urandom(16), 'hex').decode('utf-8')
        sub_dir = op.join(hex_name[:2], hex_name[2:4])
        name = hex_name[4:] + '.val'
        filename = op.join(sub_dir, name)
        full_path = op.join(self._directory, filename)
        return filename, full_path

    def remove(self, file_path):
        """Remove a file given by `file_path`.

        This method is cross-thread and cross-process safe. If an OSError
        occurs, it is suppressed.

        :param str file_path: relative path to file

        """
        full_path = op.join(self._directory, file_path)
        full_dir, _ = op.split(full_path)

        # Suppress OSError that may occur if two caches attempt to delete the
        # same file or directory at the same time.

        with cl.suppress(OSError):
            os.remove(full_path)

        with cl.suppress(OSError):
            os.removedirs(full_dir)


class JSONDisk(Disk):
    """Cache key and value using JSON serialization with zlib compression."""

    def __init__(self, directory, compress_level=1, **kwargs):
        """Initialize JSON disk instance.

        Keys and values are compressed using the zlib library. The
        `compress_level` is an integer from 0 to 9 controlling the level of
        compression; 1 is fastest and produces the least compression, 9 is
        slowest and produces the most compression, and 0 is no compression.

        :param str directory: directory path
        :param int compress_level: zlib compression level (default 1)
        :param kwargs: super class arguments

        """
        self.compress_level = compress_level
        super().__init__(directory, **kwargs)

    def put(self, key):
        json_bytes = json.dumps(key).encode('utf-8')
        data = zlib.compress(json_bytes, self.compress_level)
        return super().put(data)

    def get(self, key, raw):
        data = super().get(key, raw)
        return json.loads(zlib.decompress(data).decode('utf-8'))

    def store(self, value, read, key=UNKNOWN):
        if not read:
            json_bytes = json.dumps(value).encode('utf-8')
            value = zlib.compress(json_bytes, self.compress_level)
        return super().store(value, read, key=key)

    def fetch(self, mode, filename, value, read):
        data = super().fetch(mode, filename, value, read)
        if not read:
            data = json.loads(zlib.decompress(data).decode('utf-8'))
        return data


class Timeout(Exception):
    """Database timeout expired."""


class UnknownFileWarning(UserWarning):
    """Warning used by Cache.check for unknown files."""


class EmptyDirWarning(UserWarning):
    """Warning used by Cache.check for empty directories."""


def args_to_key(base, args, kwargs, typed, ignore):
    """Create cache key out of function arguments.

    :param tuple base: base of key
    :param tuple args: function arguments
    :param dict kwargs: function keyword arguments
    :param bool typed: include types in cache key
    :param set ignore: positional or keyword args to ignore
    :return: cache key tuple

    """
    args = tuple(arg for index, arg in enumerate(args) if index not in ignore)
    key = base + args + (None,)

    if kwargs:
        kwargs = {key: val for key, val in kwargs.items() if key not in ignore}
        sorted_items = sorted(kwargs.items())

        for item in sorted_items:
            key += item

    if typed:
        key += tuple(type(arg) for arg in args)

        if kwargs:
            key += tuple(type(value) for _, value in sorted_items)

    return key


class Cache:
    """Disk and file backed cache."""

    def __init__(self, directory=None, timeout=60, disk=Disk, **settings):
        """Initialize cache instance.

        :param str directory: cache directory
        :param float timeout: SQLite connection timeout
        :param disk: Disk type or subclass for serialization
        :param settings: any of DEFAULT_SETTINGS

        """
        try:
            assert issubclass(disk, Disk)
        except (TypeError, AssertionError):
            raise ValueError('disk must subclass diskcache.Disk') from None

        if directory is None:
            directory = tempfile.mkdtemp(prefix='diskcache-')
        directory = str(directory)
        directory = op.expanduser(directory)
        directory = op.expandvars(directory)

        self._directory = directory
        self._timeout = 0  # Manually handle retries during initialization.
        self._local = threading.local()
        self._txn_id = None
        self._interval_cache = {}
        self._interval_lock = threading.Lock()

        if not op.isdir(directory):
            try:
                os.makedirs(directory, 0o755)
            except OSError as error:
                if error.errno != errno.EEXIST:
                    raise EnvironmentError(
                        error.errno,
                        'Cache directory "%s" does not exist'
                        ' and could not be created' % self._directory,
                    ) from None

        sql = self._sql_retry

        # Setup Settings table.

        try:
            current_settings = dict(
                sql('SELECT key, value FROM Settings').fetchall()
            )
        except sqlite3.OperationalError:
            current_settings = {}

        sets = DEFAULT_SETTINGS.copy()
        sets.update(current_settings)
        sets.update(settings)

        for key in METADATA:
            sets.pop(key, None)

        # Chance to set pragmas before any tables are created.

        for key, value in sorted(sets.items()):
            if key.startswith('sqlite_'):
                self.reset(key, value, update=False)

        sql(
            'CREATE TABLE IF NOT EXISTS Settings ('
            ' key TEXT NOT NULL UNIQUE,'
            ' value)'
        )

        # Setup Disk object (must happen after settings initialized).

        kwargs = {
            key[5:]: value
            for key, value in sets.items()
            if key.startswith('disk_')
        }
        self._disk = disk(directory, **kwargs)

        # Set cached attributes: updates settings and sets pragmas.

        for key, value in sets.items():
            query = 'INSERT OR REPLACE INTO Settings VALUES (?, ?)'
            sql(query, (key, value))
            self.reset(key, value)

        for key, value in METADATA.items():
            query = 'INSERT OR IGNORE INTO Settings VALUES (?, ?)'
            sql(query, (key, value))
            self.reset(key)

        ((self._page_size,),) = sql('PRAGMA page_size').fetchall()

        # Setup Cache table.

        sql(
            'CREATE TABLE IF NOT EXISTS Cache ('
            ' rowid INTEGER PRIMARY KEY,'
            ' key BLOB,'
            ' raw INTEGER,'
            ' store_time REAL,'
            ' expire_time REAL,'
            ' access_time REAL,'
            ' access_count INTEGER DEFAULT 0,'
            ' tag BLOB,'
            ' size INTEGER DEFAULT 0,'
            ' mode INTEGER DEFAULT 0,'
            ' filename TEXT,'
            ' value BLOB)'
        )

        sql(
            'CREATE UNIQUE INDEX IF NOT EXISTS Cache_key_raw ON'
            ' Cache(key, raw)'
        )

        # Setup interval receipt tables.

        sql(
            'CREATE TABLE IF NOT EXISTS Interval ('
            ' attachment BLOB NOT NULL,'
            ' revision BLOB NOT NULL,'
            ' total INTEGER NOT NULL,'
            ' next_offset INTEGER NOT NULL DEFAULT 0,'
            ' generation INTEGER NOT NULL DEFAULT 0,'
            ' version INTEGER NOT NULL DEFAULT 0,'
            ' body_name TEXT,'
            ' body_size INTEGER NOT NULL DEFAULT 0,'
            ' PRIMARY KEY (attachment, revision))'
        )

        sql(
            'CREATE TABLE IF NOT EXISTS IntervalReceipt ('
            ' attachment BLOB NOT NULL,'
            ' revision BLOB NOT NULL,'
            ' number BLOB NOT NULL,'
            ' source BLOB,'
            ' kind INTEGER NOT NULL,'
            ' start_offset INTEGER NOT NULL,'
            ' stop_offset INTEGER NOT NULL,'
            ' digest BLOB NOT NULL,'
            ' body_offset INTEGER NOT NULL,'
            ' size INTEGER NOT NULL,'
            ' generation INTEGER NOT NULL DEFAULT 0,'
            ' active INTEGER NOT NULL DEFAULT 1,'
            ' created REAL NOT NULL,'
            ' PRIMARY KEY (attachment, revision, number))'
        )

        sql(
            'CREATE INDEX IF NOT EXISTS IntervalReceipt_range ON'
            ' IntervalReceipt'
            ' (attachment, revision, start_offset, stop_offset)'
        )

        sql(
            'CREATE INDEX IF NOT EXISTS Cache_expire_time ON'
            ' Cache (expire_time) WHERE expire_time IS NOT NULL'
        )

        query = EVICTION_POLICY[self.eviction_policy]['init']

        if query is not None:
            sql(query)

        # Use triggers to keep Metadata updated.

        sql(
            'CREATE TRIGGER IF NOT EXISTS Settings_count_insert'
            ' AFTER INSERT ON Cache FOR EACH ROW BEGIN'
            ' UPDATE Settings SET value = value + 1'
            ' WHERE key = "count"; END'
        )

        sql(
            'CREATE TRIGGER IF NOT EXISTS Settings_count_delete'
            ' AFTER DELETE ON Cache FOR EACH ROW BEGIN'
            ' UPDATE Settings SET value = value - 1'
            ' WHERE key = "count"; END'
        )

        sql(
            'CREATE TRIGGER IF NOT EXISTS Settings_size_insert'
            ' AFTER INSERT ON Cache FOR EACH ROW BEGIN'
            ' UPDATE Settings SET value = value + NEW.size'
            ' WHERE key = "size"; END'
        )

        sql(
            'CREATE TRIGGER IF NOT EXISTS Settings_size_update'
            ' AFTER UPDATE ON Cache FOR EACH ROW BEGIN'
            ' UPDATE Settings'
            ' SET value = value + NEW.size - OLD.size'
            ' WHERE key = "size"; END'
        )

        sql(
            'CREATE TRIGGER IF NOT EXISTS Settings_size_delete'
            ' AFTER DELETE ON Cache FOR EACH ROW BEGIN'
            ' UPDATE Settings SET value = value - OLD.size'
            ' WHERE key = "size"; END'
        )

        # Create tag index if requested.

        if self.tag_index:  # pylint: disable=no-member
            self.create_tag_index()
        else:
            self.drop_tag_index()

        # Close and re-open database connection with given timeout.

        self.close()
        self._timeout = timeout
        self._sql  # pylint: disable=pointless-statement

    @property
    def directory(self):
        """Cache directory."""
        return self._directory

    @property
    def timeout(self):
        """SQLite connection timeout value in seconds."""
        return self._timeout

    @property
    def disk(self):
        """Disk used for serialization."""
        return self._disk

    @property
    def _con(self):
        # Check process ID to support process forking. If the process
        # ID changes, close the connection and update the process ID.

        local_pid = getattr(self._local, 'pid', None)
        pid = os.getpid()

        if local_pid != pid:
            self.close()
            self._local.pid = pid

        con = getattr(self._local, 'con', None)

        if con is None:
            con = self._local.con = sqlite3.connect(
                op.join(self._directory, DBNAME),
                timeout=self._timeout,
                isolation_level=None,
            )

            # Some SQLite pragmas work on a per-connection basis so
            # query the Settings table and reset the pragmas. The
            # Settings table may not exist so catch and ignore the
            # OperationalError that may occur.

            try:
                select = 'SELECT key, value FROM Settings'
                settings = con.execute(select).fetchall()
            except sqlite3.OperationalError:
                pass
            else:
                for key, value in settings:
                    if key.startswith('sqlite_'):
                        self.reset(key, value, update=False)

        return con

    @property
    def _sql(self):
        return self._con.execute

    @property
    def _sql_retry(self):
        sql = self._sql

        # 2018-11-01 GrantJ - Some SQLite builds/versions handle
        # the SQLITE_BUSY return value and connection parameter
        # "timeout" differently. For a more reliable duration,
        # manually retry the statement for 60 seconds. Only used
        # by statements which modify the database and do not use
        # a transaction (like those in ``__init__`` or ``reset``).
        # See Issue #85 for and tests/issue_85.py for more details.

        def _execute_with_retry(statement, *args, **kwargs):
            start = time.time()
            while True:
                try:
                    return sql(statement, *args, **kwargs)
                except sqlite3.OperationalError as exc:
                    if str(exc) != 'database is locked':
                        raise
                    diff = time.time() - start
                    if diff > 60:
                        raise
                    time.sleep(0.001)

        return _execute_with_retry

    @cl.contextmanager
    def transact(self, retry=False):
        """Context manager to perform a transaction by locking the cache.

        While the cache is locked, no other write operation is permitted.
        Transactions should therefore be as short as possible. Read and write
        operations performed in a transaction are atomic. Read operations may
        occur concurrent to a transaction.

        Transactions may be nested and may not be shared between threads.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        >>> cache = Cache()
        >>> with cache.transact():  # Atomically increment two keys.
        ...     _ = cache.incr('total', 123.4)
        ...     _ = cache.incr('count', 1)
        >>> with cache.transact():  # Atomically calculate average.
        ...     average = cache['total'] / cache['count']
        >>> average
        123.4

        :param bool retry: retry if database timeout occurs (default False)
        :return: context manager for use in `with` statement
        :raises Timeout: if database timeout occurs

        """
        with self._transact(retry=retry):
            yield

    @cl.contextmanager
    def _transact(self, retry=False, filename=None):
        sql = self._sql
        filenames = []
        _disk_remove = self._disk.remove
        tid = threading.get_ident()
        txn_id = self._txn_id

        if tid == txn_id:
            begin = False
        else:
            while True:
                try:
                    sql('BEGIN IMMEDIATE')
                    begin = True
                    self._txn_id = tid
                    break
                except sqlite3.OperationalError:
                    if retry:
                        continue
                    if filename is not None:
                        _disk_remove(filename)
                    raise Timeout from None

        try:
            yield sql, filenames.append
        except BaseException:
            if begin:
                assert self._txn_id == tid
                self._txn_id = None
                sql('ROLLBACK')
            raise
        else:
            if begin:
                assert self._txn_id == tid
                self._txn_id = None
                sql('COMMIT')
            for name in filenames:
                if name is not None:
                    _disk_remove(name)

    def set(self, key, value, expire=None, read=False, tag=None, retry=False):
        """Set `key` and `value` item in cache.

        When `read` is `True`, `value` should be a file-like object opened
        for reading in binary mode.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param value: value for item
        :param float expire: seconds until item expires
            (default None, no expiry)
        :param bool read: read value as bytes from file (default False)
        :param str tag: text to associate with key (default None)
        :param bool retry: retry if database timeout occurs (default False)
        :return: True if item was set
        :raises Timeout: if database timeout occurs

        """
        now = time.time()
        db_key, raw = self._disk.put(key)
        expire_time = None if expire is None else now + expire
        size, mode, filename, db_value = self._disk.store(value, read, key=key)
        columns = (expire_time, tag, size, mode, filename, db_value)

        # The order of SELECT, UPDATE, and INSERT is important below.
        #
        # Typical cache usage pattern is:
        #
        # value = cache.get(key)
        # if value is None:
        #     value = expensive_calculation()
        #     cache.set(key, value)
        #
        # Cache.get does not evict expired keys to avoid writes during lookups.
        # Commonly used/expired keys will therefore remain in the cache making
        # an UPDATE the preferred path.
        #
        # The alternative is to assume the key is not present by first trying
        # to INSERT and then handling the IntegrityError that occurs from
        # violating the UNIQUE constraint. This optimistic approach was
        # rejected based on the common cache usage pattern.
        #
        # INSERT OR REPLACE aka UPSERT is not used because the old filename may
        # need cleanup.

        with self._transact(retry, filename) as (sql, cleanup):
            rows = sql(
                'SELECT rowid, filename FROM Cache'
                ' WHERE key = ? AND raw = ?',
                (db_key, raw),
            ).fetchall()

            if rows:
                ((rowid, old_filename),) = rows
                cleanup(old_filename)
                self._row_update(rowid, now, columns)
            else:
                self._row_insert(db_key, raw, now, columns)

            self._cull(now, sql, cleanup)

            return True

    def __setitem__(self, key, value):
        """Set corresponding `value` for `key` in cache.

        :param key: key for item
        :param value: value for item
        :return: corresponding value
        :raises KeyError: if key is not found

        """
        self.set(key, value, retry=True)

    def _row_update(self, rowid, now, columns):
        sql = self._sql
        expire_time, tag, size, mode, filename, value = columns
        sql(
            'UPDATE Cache SET'
            ' store_time = ?,'
            ' expire_time = ?,'
            ' access_time = ?,'
            ' access_count = ?,'
            ' tag = ?,'
            ' size = ?,'
            ' mode = ?,'
            ' filename = ?,'
            ' value = ?'
            ' WHERE rowid = ?',
            (
                now,  # store_time
                expire_time,
                now,  # access_time
                0,  # access_count
                tag,
                size,
                mode,
                filename,
                value,
                rowid,
            ),
        )

    def _row_insert(self, key, raw, now, columns):
        sql = self._sql
        expire_time, tag, size, mode, filename, value = columns
        sql(
            'INSERT INTO Cache('
            ' key, raw, store_time, expire_time, access_time,'
            ' access_count, tag, size, mode, filename, value'
            ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                key,
                raw,
                now,  # store_time
                expire_time,
                now,  # access_time
                0,  # access_count
                tag,
                size,
                mode,
                filename,
                value,
            ),
        )

    def _cull(self, now, sql, cleanup, limit=None):
        cull_limit = self.cull_limit if limit is None else limit

        if cull_limit == 0:
            return

        # Evict orphaned interval bodies.

        select_orphan = (
            'SELECT attachment, revision, body_name FROM Interval'
            ' WHERE body_name IS NOT NULL'
            ' AND NOT EXISTS ('
            '  SELECT 1 FROM IntervalReceipt'
            '  WHERE IntervalReceipt.attachment = Interval.attachment'
            '  AND IntervalReceipt.revision = Interval.revision'
            '  AND IntervalReceipt.active = 1)'
            ' LIMIT ?'
        )
        rows = sql(select_orphan, (cull_limit,)).fetchall()

        for attachment, revision, body_name in rows:
            cleanup(body_name)
            sql(
                'UPDATE Interval SET body_name = NULL, body_size = 0,'
                ' generation = generation + 1, next_offset = 0,'
                ' version = version + 1'
                ' WHERE attachment = ? AND revision = ?',
                (attachment, revision),
            )

        # Evict expired keys.

        select_expired_template = (
            'SELECT %s FROM Cache'
            ' WHERE expire_time IS NOT NULL AND expire_time < ?'
            ' ORDER BY expire_time LIMIT ?'
        )

        select_expired = select_expired_template % 'filename'
        rows = sql(select_expired, (now, cull_limit)).fetchall()

        if rows:
            delete_expired = 'DELETE FROM Cache WHERE rowid IN (%s)' % (
                select_expired_template % 'rowid'
            )
            sql(delete_expired, (now, cull_limit))

            for (filename,) in rows:
                cleanup(filename)

            cull_limit -= len(rows)

            if cull_limit == 0:
                return

        # Evict keys by policy.

        select_policy = EVICTION_POLICY[self.eviction_policy]['cull']

        if select_policy is None or self.volume() < self.size_limit:
            return

        select_filename = select_policy.format(fields='filename', now=now)
        rows = sql(select_filename, (cull_limit,)).fetchall()

        if rows:
            delete = 'DELETE FROM Cache WHERE rowid IN (%s)' % (
                select_policy.format(fields='rowid', now=now)
            )
            sql(delete, (cull_limit,))

            for (filename,) in rows:
                cleanup(filename)

    def touch(self, key, expire=None, retry=False):
        """Touch `key` in cache and update `expire` time.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param float expire: seconds until item expires
            (default None, no expiry)
        :param bool retry: retry if database timeout occurs (default False)
        :return: True if key was touched
        :raises Timeout: if database timeout occurs

        """
        now = time.time()
        db_key, raw = self._disk.put(key)
        expire_time = None if expire is None else now + expire

        with self._transact(retry) as (sql, _):
            rows = sql(
                'SELECT rowid, expire_time FROM Cache'
                ' WHERE key = ? AND raw = ?',
                (db_key, raw),
            ).fetchall()

            if rows:
                ((rowid, old_expire_time),) = rows

                if old_expire_time is None or old_expire_time > now:
                    sql(
                        'UPDATE Cache SET expire_time = ? WHERE rowid = ?',
                        (expire_time, rowid),
                    )
                    return True

        return False

    def add(self, key, value, expire=None, read=False, tag=None, retry=False):
        """Add `key` and `value` item to cache.

        Similar to `set`, but only add to cache if key not present.

        Operation is atomic. Only one concurrent add operation for a given key
        will succeed.

        When `read` is `True`, `value` should be a file-like object opened
        for reading in binary mode.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param value: value for item
        :param float expire: seconds until the key expires
            (default None, no expiry)
        :param bool read: read value as bytes from file (default False)
        :param str tag: text to associate with key (default None)
        :param bool retry: retry if database timeout occurs (default False)
        :return: True if item was added
        :raises Timeout: if database timeout occurs

        """
        now = time.time()
        db_key, raw = self._disk.put(key)
        expire_time = None if expire is None else now + expire
        size, mode, filename, db_value = self._disk.store(value, read, key=key)
        columns = (expire_time, tag, size, mode, filename, db_value)

        with self._transact(retry, filename) as (sql, cleanup):
            rows = sql(
                'SELECT rowid, filename, expire_time FROM Cache'
                ' WHERE key = ? AND raw = ?',
                (db_key, raw),
            ).fetchall()

            if rows:
                ((rowid, old_filename, old_expire_time),) = rows

                if old_expire_time is None or old_expire_time > now:
                    cleanup(filename)
                    return False

                cleanup(old_filename)
                self._row_update(rowid, now, columns)
            else:
                self._row_insert(db_key, raw, now, columns)

            self._cull(now, sql, cleanup)

            return True

    def incr(self, key, delta=1, default=0, retry=False):
        """Increment value by delta for item with key.

        If key is missing and default is None then raise KeyError. Else if key
        is missing and default is not None then use default for value.

        Operation is atomic. All concurrent increment operations will be
        counted individually.

        Assumes value may be stored in a SQLite column. Most builds that target
        machines with 64-bit pointer widths will support 64-bit signed
        integers.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param int delta: amount to increment (default 1)
        :param int default: value if key is missing (default 0)
        :param bool retry: retry if database timeout occurs (default False)
        :return: new value for item
        :raises KeyError: if key is not found and default is None
        :raises Timeout: if database timeout occurs

        """
        now = time.time()
        db_key, raw = self._disk.put(key)
        select = (
            'SELECT rowid, expire_time, filename, value FROM Cache'
            ' WHERE key = ? AND raw = ?'
        )

        with self._transact(retry) as (sql, cleanup):
            rows = sql(select, (db_key, raw)).fetchall()

            if not rows:
                if default is None:
                    raise KeyError(key)

                value = default + delta
                columns = (None, None) + self._disk.store(
                    value, False, key=key
                )
                self._row_insert(db_key, raw, now, columns)
                self._cull(now, sql, cleanup)
                return value

            ((rowid, expire_time, filename, value),) = rows

            if expire_time is not None and expire_time < now:
                if default is None:
                    raise KeyError(key)

                value = default + delta
                columns = (None, None) + self._disk.store(
                    value, False, key=key
                )
                self._row_update(rowid, now, columns)
                self._cull(now, sql, cleanup)
                cleanup(filename)
                return value

            value += delta

            columns = 'store_time = ?, value = ?'
            update_column = EVICTION_POLICY[self.eviction_policy]['get']

            if update_column is not None:
                columns += ', ' + update_column.format(now=now)

            update = 'UPDATE Cache SET %s WHERE rowid = ?' % columns
            sql(update, (now, value, rowid))

            return value

    def decr(self, key, delta=1, default=0, retry=False):
        """Decrement value by delta for item with key.

        If key is missing and default is None then raise KeyError. Else if key
        is missing and default is not None then use default for value.

        Operation is atomic. All concurrent decrement operations will be
        counted individually.

        Unlike Memcached, negative values are supported. Value may be
        decremented below zero.

        Assumes value may be stored in a SQLite column. Most builds that target
        machines with 64-bit pointer widths will support 64-bit signed
        integers.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param int delta: amount to decrement (default 1)
        :param int default: value if key is missing (default 0)
        :param bool retry: retry if database timeout occurs (default False)
        :return: new value for item
        :raises KeyError: if key is not found and default is None
        :raises Timeout: if database timeout occurs

        """
        return self.incr(key, -delta, default, retry)

    def get(
        self,
        key,
        default=None,
        read=False,
        expire_time=False,
        tag=False,
        retry=False,
    ):
        """Retrieve value from cache. If `key` is missing, return `default`.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param default: value to return if key is missing (default None)
        :param bool read: if True, return file handle to value
            (default False)
        :param bool expire_time: if True, return expire_time in tuple
            (default False)
        :param bool tag: if True, return tag in tuple (default False)
        :param bool retry: retry if database timeout occurs (default False)
        :return: value for item or default if key not found
        :raises Timeout: if database timeout occurs

        """
        db_key, raw = self._disk.put(key)
        update_column = EVICTION_POLICY[self.eviction_policy]['get']
        select = (
            'SELECT rowid, expire_time, tag, mode, filename, value'
            ' FROM Cache WHERE key = ? AND raw = ?'
            ' AND (expire_time IS NULL OR expire_time > ?)'
        )

        if expire_time and tag:
            default = (default, None, None)
        elif expire_time or tag:
            default = (default, None)

        if not self.statistics and update_column is None:
            # Fast path, no transaction necessary.

            rows = self._sql(select, (db_key, raw, time.time())).fetchall()

            if not rows:
                return default

            ((rowid, db_expire_time, db_tag, mode, filename, db_value),) = rows

            try:
                value = self._disk.fetch(mode, filename, db_value, read)
            except IOError:
                # Key was deleted before we could retrieve result.
                return default

        else:  # Slow path, transaction required.
            cache_hit = (
                'UPDATE Settings SET value = value + 1 WHERE key = "hits"'
            )
            cache_miss = (
                'UPDATE Settings SET value = value + 1 WHERE key = "misses"'
            )

            with self._transact(retry) as (sql, _):
                rows = sql(select, (db_key, raw, time.time())).fetchall()

                if not rows:
                    if self.statistics:
                        sql(cache_miss)
                    return default

                (
                    (rowid, db_expire_time, db_tag, mode, filename, db_value),
                ) = rows  # noqa: E127

                try:
                    value = self._disk.fetch(mode, filename, db_value, read)
                except IOError:
                    # Key was deleted before we could retrieve result.
                    if self.statistics:
                        sql(cache_miss)
                    return default

                if self.statistics:
                    sql(cache_hit)

                now = time.time()
                update = 'UPDATE Cache SET %s WHERE rowid = ?'

                if update_column is not None:
                    sql(update % update_column.format(now=now), (rowid,))

        if expire_time and tag:
            return (value, db_expire_time, db_tag)
        elif expire_time:
            return (value, db_expire_time)
        elif tag:
            return (value, db_tag)
        else:
            return value

    def __getitem__(self, key):
        """Return corresponding value for `key` from cache.

        :param key: key matching item
        :return: corresponding value
        :raises KeyError: if key is not found

        """
        value = self.get(key, default=ENOVAL, retry=True)
        if value is ENOVAL:
            raise KeyError(key)
        return value

    def read(self, key, retry=False):
        """Return file handle value corresponding to `key` from cache.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key matching item
        :param bool retry: retry if database timeout occurs (default False)
        :return: file open for reading in binary mode
        :raises KeyError: if key is not found
        :raises Timeout: if database timeout occurs

        """
        handle = self.get(key, default=ENOVAL, read=True, retry=retry)
        if handle is ENOVAL:
            raise KeyError(key)
        return handle

    # Interval receipts ---------------------------------------------------

    @staticmethod
    def _interval_arg(kwargs, *names):
        for name in names:
            if name in kwargs:
                return kwargs.pop(name)
        return ENOVAL

    @classmethod
    def _interval_register_args(cls, args, kwargs):
        kwargs = dict(kwargs)
        values = [ENOVAL, ENOVAL, ENOVAL]
        for index, value in enumerate(args[:3]):
            values[index] = value
        names = (
            ('attachment', 'attachment_id', 'attachment_name', 'name', 'key'),
            ('revision', 'rev', 'version', 'revision_id'),
            (
                'total',
                'total_bytes',
                'total_size',
                'size',
                'length',
                'num_bytes',
            ),
        )
        for index, aliases in enumerate(names):
            value = cls._interval_arg(kwargs, *aliases)
            if value is not ENOVAL:
                if values[index] is not ENOVAL:
                    raise TypeError('multiple values for interval argument')
                values[index] = value
        if len(args) > 3:
            raise TypeError('too many positional arguments')
        if ENOVAL in values:
            raise TypeError('attachment, revision and total are required')
        return values, kwargs

    @classmethod
    def _interval_submit_args(cls, args, kwargs):
        kwargs = dict(kwargs)
        values = [ENOVAL] * 6

        if len(args) >= 6:
            for index, value in enumerate(args[:6]):
                values[index] = value
            if len(args) > 6:
                raise TypeError('too many positional arguments')
        elif len(args) == 5:
            values[0], values[1], values[3], values[4], values[5] = args
        elif len(args) == 4:
            values[2:] = list(args)
        elif len(args) == 3:
            values[3], values[4], values[5] = args
        else:
            for index, value in enumerate(args):
                values[index] = value

        names = (
            ('attachment', 'attachment_id', 'attachment_name', 'name', 'key'),
            ('revision', 'rev', 'version', 'revision_id'),
            ('source', 'provider', 'mirror', 'origin', 'sender'),
            (
                'receipt',
                'receipt_id',
                'number',
                'receipt_number',
                'receipt_no',
                'id',
            ),
            (
                'start',
                'offset',
                'start_offset',
                'begin',
                'start_pos',
                'position',
            ),
            (
                'stream',
                'data',
                'value',
                'content',
                'reader',
                'file',
                'chunk',
            ),
        )
        for index, aliases in enumerate(names):
            value = cls._interval_arg(kwargs, *aliases)
            if value is not ENOVAL:
                if values[index] is not ENOVAL:
                    raise TypeError('multiple values for interval argument')
                values[index] = value

        kind = cls._interval_arg(
            kwargs, 'kind', 'receipt_kind', 'type'
        )
        if kind is ENOVAL:
            kind = MIRROR
            for flag in ('review', 'is_review', 'verified', 'correction'):
                if kwargs.pop(flag, False):
                    kind = REVIEW
                    break
        else:
            kind = interval_kind(kind)

        expected = cls._interval_arg(
            kwargs, 'expected', 'expected_size', 'expected_length'
        )
        return values, kind, expected, kwargs

    @classmethod
    def _interval_revoke_args(cls, args, kwargs):
        kwargs = dict(kwargs)
        values = [ENOVAL, ENOVAL, ENOVAL]

        if len(args) == 1:
            values[2] = args[0]
        elif len(args) == 2:
            values[0], values[2] = args
        else:
            for index, value in enumerate(args[:3]):
                values[index] = value
            if len(args) > 3:
                raise TypeError('too many positional arguments')

        names = (
            ('attachment', 'attachment_id', 'attachment_name', 'name', 'key'),
            ('revision', 'rev', 'version', 'revision_id'),
            (
                'receipt',
                'receipt_id',
                'number',
                'receipt_number',
                'receipt_no',
                'id',
            ),
        )
        for index, aliases in enumerate(names):
            value = cls._interval_arg(kwargs, *aliases)
            if value is not ENOVAL:
                if values[index] is not ENOVAL:
                    raise TypeError('multiple values for interval argument')
                values[index] = value
        return values, kwargs

    @classmethod
    def _interval_query_args(cls, args, kwargs):
        kwargs = dict(kwargs)
        values = [ENOVAL] * 4

        if len(args) == 4:
            values[:] = args
        elif len(args) == 2:
            if isinstance(args[1], (tuple, list)):
                values[0], values[2] = args[0], args[1]
            else:
                values[2], values[3] = args
        elif len(args) == 3:
            if isinstance(args[2], (tuple, list)):
                values[0], values[1], values[2] = args
            else:
                values[0], values[2], values[3] = args
        else:
            for index, value in enumerate(args):
                values[index] = value
            if len(args) > 4:
                raise TypeError('too many positional arguments')

        names = (
            ('attachment', 'attachment_id', 'attachment_name', 'name', 'key'),
            ('revision', 'rev', 'version', 'revision_id'),
            (
                'start',
                'offset',
                'start_offset',
                'begin',
                'start_pos',
                'position',
            ),
            ('stop', 'end', 'stop_offset', 'finish'),
        )
        for index, aliases in enumerate(names):
            value = cls._interval_arg(kwargs, *aliases)
            if value is not ENOVAL:
                if values[index] is not ENOVAL:
                    raise TypeError('multiple values for interval argument')
                values[index] = value

        if isinstance(values[2], (tuple, list)) and len(values[2]) == 2:
            span = values[2]
            if values[3] is not ENOVAL:
                raise TypeError('multiple values for interval stop')
            values[2], values[3] = span

        length = cls._interval_arg(kwargs, 'length', 'count')
        if length is not ENOVAL:
            if values[3] is not ENOVAL:
                raise TypeError('multiple values for interval stop')
            values[3] = values[2] + length

        default = cls._interval_arg(kwargs, 'default', 'fallback')
        return values, default, kwargs

    @staticmethod
    def _interval_tokens(attachment, revision):
        return interval_token(attachment), interval_token(revision)

    @staticmethod
    def _interval_body_path(directory, body_name):
        return op.join(directory, body_name)

    @staticmethod
    def _interval_meta(sql, attachment_token, revision_token):
        rows = sql(
            'SELECT total, next_offset, generation, version,'
            ' body_name, body_size FROM Interval'
            ' WHERE attachment = ? AND revision = ?',
            (attachment_token, revision_token),
        ).fetchall()
        return rows[0] if rows else None

    @staticmethod
    def _interval_receipts(
        sql, attachment_token, revision_token, generation, start, stop
    ):
        return sql(
            'SELECT number, kind, start_offset, stop_offset, body_offset,'
            ' source, digest FROM IntervalReceipt'
            ' WHERE attachment = ? AND revision = ? AND active = 1'
            ' AND generation = ?'
            ' AND start_offset < ? AND stop_offset > ?'
            ' ORDER BY start_offset, created, rowid',
            (
                attachment_token,
                revision_token,
                generation,
                stop,
                start,
            ),
        ).fetchall()

    def _interval_resolve(
        self, sql, attachment, revision, retry=False
    ):
        if attachment is not ENOVAL and revision is not ENOVAL:
            return attachment, revision

        if attachment is not ENOVAL and revision is ENOVAL:
            rows = sql(
                'SELECT attachment, revision FROM Interval'
                ' WHERE attachment = ?',
                (interval_token(attachment),),
            ).fetchall()
        elif attachment is ENOVAL and revision is not ENOVAL:
            rows = sql(
                'SELECT attachment, revision FROM Interval'
                ' WHERE revision = ?',
                (interval_token(revision),),
            ).fetchall()
        else:
            rows = sql(
                'SELECT attachment, revision FROM Interval'
            ).fetchall()

        if len(rows) != 1:
            default = getattr(self, '_interval_default', None)
            if default is not None:
                if (
                    attachment is ENOVAL
                    or interval_token(attachment)
                    == self._interval_tokens(*default)[0]
                ) and (
                    revision is ENOVAL
                    or interval_token(revision)
                    == self._interval_tokens(*default)[1]
                ):
                    return default
            raise KeyError(
                'attachment and revision are required or ambiguous'
            )

        row = rows[0]
        return pickle.loads(bytes(row[0])), pickle.loads(bytes(row[1]))

    @staticmethod
    def _interval_write(stream, full_path, offset, size, create=False):
        stream.seek(0)
        with cl.suppress(OSError):
            os.makedirs(op.dirname(full_path))
        mode = 'xb' if create else 'r+b'
        with open(full_path, mode) as writer:
            writer.seek(offset)
            writer.truncate()
            remaining = size
            while remaining:
                chunk = stream.read(min(2**22, remaining))
                if not chunk:
                    raise IOError('receipt stream ended unexpectedly')
                writer.write(chunk)
                remaining -= len(chunk)
        return size

    @staticmethod
    def _interval_stage(stream, expected=ENOVAL):
        if isinstance(stream, os.PathLike):
            stream = open(stream, 'rb')
        elif isinstance(stream, str):
            stream = open(stream, 'rb')

        if isinstance(stream, (bytes, bytearray, memoryview)):
            data = bytes(stream)
            if not data:
                return None
            staged = io.BytesIO(data)
            size = len(data)
        elif hasattr(stream, 'read'):
            staged = tempfile.SpooledTemporaryFile(max_size=2**22)
            size = 0
            try:
                while True:
                    chunk = stream.read(2**22)
                    if chunk is None:
                        raise IOError('incomplete receipt stream')
                    if isinstance(chunk, str):
                        raise TypeError('receipt stream must be binary')
                    if not chunk:
                        break
                    chunk = bytes(chunk)
                    staged.write(chunk)
                    size += len(chunk)
                staged.seek(0)
            except Exception:
                staged.close()
                return None
        elif hasattr(stream, '__iter__'):
            staged = tempfile.SpooledTemporaryFile(max_size=2**22)
            size = 0
            try:
                for chunk in stream:
                    if isinstance(chunk, str):
                        raise TypeError('receipt stream must be binary')
                    if not chunk:
                        continue
                    chunk = bytes(chunk)
                    staged.write(chunk)
                    size += len(chunk)
                staged.seek(0)
            except Exception:
                staged.close()
                return None
        else:
            return None

        if size == 0:
            staged.close()
            return None
        if expected is not ENOVAL and expected is not None:
            if size != expected:
                staged.close()
                return None

        digest = hashlib.sha256()
        staged.seek(0)
        while True:
            chunk = staged.read(2**22)
            if not chunk:
                break
            digest.update(chunk)
        staged.seek(0)
        return staged, size, digest.digest()

    def _interval_open_body(self, attachment, revision, meta):
        del attachment, revision
        body_name = meta[4]
        if not body_name:
            return None, None
        full_path = self._interval_body_path(self._directory, body_name)
        if not op.exists(full_path):
            return None, None
        return full_path, meta[5]

    def register_attachment(self, *args, **kwargs):
        """Register an attachment revision and its total byte count.

        Receipts may only reference registered attachment revisions.  Calling
        this method again with the same total is idempotent.  A different
        total for an existing revision raises :exc:`ValueError`.

        :param attachment: attachment identifier
        :param revision: revision identifier
        :param int total: total byte count of the revision
        :param bool retry: retry if database timeout occurs (default False)
        :return: True when the attachment revision is registered
        :raises ValueError: if the total conflicts with a prior registration
        :raises Timeout: if database timeout occurs

        """
        (attachment, revision, total), kwargs = \
            self._interval_register_args(args, kwargs)
        if not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise ValueError('total must be a non-negative integer')
        attachment_token, revision_token = self._interval_tokens(
            attachment, revision
        )
        retry = kwargs.pop('retry', False)

        with self._transact(retry) as (sql, _):
            row = self._interval_meta(
                sql, attachment_token, revision_token
            )

            if row is None:
                sql(
                    'INSERT INTO Interval'
                    ' (attachment, revision, total, next_offset,'
                    ' generation, version)'
                    ' VALUES (?, ?, ?, 0, 0, 0)',
                    (attachment_token, revision_token, total),
                )
            elif row[0] != total:
                raise ValueError(
                    'attachment revision already registered with'
                    ' total %d' % row[0]
                )

        self._interval_default = (attachment, revision)
        return True

    declare_attachment = register_attachment
    register_interval = register_attachment
    declare_interval = register_attachment
    attach = register_attachment
    register = register_attachment
    declare = register_attachment
    register_revision = register_attachment

    def _interval_append(
        self, sql, cleanup, attachment, revision, meta, body_stream, size
    ):
        attachment_token, revision_token = self._interval_tokens(
            attachment, revision
        )
        total, next_offset, generation, version, body_name, body_size = meta
        created = time.time()
        reset = not body_name

        if body_name:
            full_path = self._interval_body_path(
                self._directory, body_name
            )
            if not op.exists(full_path):
                reset = True
            elif op.getsize(full_path) < body_size:
                reset = True

        if not reset:
            full_path = self._interval_body_path(
                self._directory, body_name
            )
            body_offset = op.getsize(full_path)
            self._interval_write(
                body_stream, full_path, body_offset, size
            )
            return (
                body_offset,
                body_offset + size,
                generation,
                version + 1,
                next_offset,
                body_name,
            )

        if body_name:
            cleanup(body_name)
        if next_offset or generation:
            generation += 1
            version += 1
        sql(
            'UPDATE IntervalReceipt SET active = 0'
            ' WHERE attachment = ? AND revision = ?'
            ' AND generation <> ?',
            (attachment_token, revision_token, generation),
        )
        filename, full_path = self._disk.filename()
        self._interval_write(
            body_stream, full_path, 0, size, create=True
        )
        return 0, size, generation, version + 1, next_offset, filename

    def submit_receipt(self, *args, **kwargs):
        """Submit a byte range receipt for an attachment revision.

        The range starts at `start` and is half-open; its length is determined
        by the binary `stream`.  Receipts that extend beyond the registered
        total, are empty, or whose stream fails are ignored and return
        ``False``.  A receipt number may only identify one content.  An
        identical resend is a no-op, including after revocation.  Reusing a
        receipt number for different content raises :exc:`ReceiptConflict`.

        Review receipts override mirror receipts over their covered range.

        :param attachment: attachment identifier
        :param revision: revision identifier
        :param source: provider or mirror identifier
        :param receipt: receipt number
        :param int start: starting byte offset (inclusive)
        :param stream: binary file-like object or bytes
        :param kind: "mirror" (default) or "review"
        :param bool retry: retry if database timeout occurs (default False)
        :return: True when a new receipt was stored
        :raises ReceiptConflict: if the receipt number has other content
        :raises KeyError: if the attachment revision is not registered
        :raises Timeout: if database timeout occurs

        """
        (attachment, revision, source, receipt, start, stream), \
            kind, expected, kwargs = self._interval_submit_args(
                args, kwargs
            )
        retry = kwargs.pop('retry', False)

        if not isinstance(start, int) or isinstance(start, bool) or start < 0:
            return False

        staged = self._interval_stage(stream, expected)
        if staged is None:
            return False
        body_stream, size, digest = staged

        try:
            with self._transact(retry) as (sql, cleanup):
                attachment, revision = self._interval_resolve(
                    sql, attachment, revision
                )
                attachment_token, revision_token = self._interval_tokens(
                    attachment, revision
                )
                meta = self._interval_meta(
                    sql, attachment_token, revision_token
                )
                if meta is None:
                    raise KeyError(attachment)

                total = meta[0]
                stop = start + size
                if stop > total:
                    return False

                source_token = (
                    None if source is None else interval_token(source)
                )
                receipt_token = interval_token(receipt)

                rows = sql(
                    'SELECT source, kind, start_offset, stop_offset,'
                    ' digest, size FROM IntervalReceipt'
                    ' WHERE attachment = ? AND revision = ?'
                    ' AND number = ?',
                    (attachment_token, revision_token, receipt_token),
                ).fetchall()

                if rows:
                    old = rows[0]
                    same = (
                        old[0] == source_token
                        and old[1] == kind
                        and old[2] == start
                        and old[3] == stop
                        and bytes(old[4]) == digest
                        and old[5] == size
                    )
                    if same:
                        return False
                    raise ReceiptConflict(
                        'receipt %r already has different content'
                        % (receipt,)
                    )

                (
                    body_offset,
                    body_size,
                    generation,
                    version,
                    _,
                    body_name,
                ) = self._interval_append(
                    sql,
                    cleanup,
                    attachment,
                    revision,
                    meta,
                    body_stream,
                    size,
                )

                sql(
                    'INSERT INTO IntervalReceipt'
                    ' (attachment, revision, number, source, kind,'
                    ' start_offset, stop_offset, digest, body_offset,'
                    ' size, generation, active, created)'
                    ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)',
                    (
                        attachment_token,
                        revision_token,
                        receipt_token,
                        source_token,
                        kind,
                        start,
                        stop,
                        digest,
                        body_offset,
                        size,
                        generation,
                        time.time(),
                    ),
                )

                sql(
                    'UPDATE Interval SET next_offset = ?, generation = ?,'
                    ' version = ?, body_name = ?, body_size = ?'
                    ' WHERE attachment = ? AND revision = ?',
                    (
                        body_size,
                        generation,
                        version,
                        body_name,
                        body_size,
                        attachment_token,
                        revision_token,
                    ),
                )

                self._cull(time.time(), sql, cleanup)
                return True
        finally:
            body_stream.close()

    def submit_review(self, *args, **kwargs):
        """Submit a review receipt; see :meth:`submit_receipt`."""
        kwargs['kind'] = REVIEW
        return self.submit_receipt(*args, **kwargs)

    add_receipt = submit_receipt
    put_receipt = submit_receipt
    receive = submit_receipt
    receive_range = submit_receipt
    submit_interval = submit_receipt
    add_interval = submit_receipt
    put_interval = submit_receipt
    write_interval = submit_receipt
    submit_fragment = submit_receipt
    add_fragment = submit_receipt
    receipt = submit_receipt
    put_receipt_range = submit_receipt

    add_review = submit_review
    put_review = submit_review
    receive_review = submit_review
    review_range = submit_review
    submit_correction = submit_review
    add_correction = submit_review

    def revoke_receipt(self, *args, **kwargs):
        """Revoke a receipt by number.

        Revocation only affects the named receipt.  Other receipts keep their
        own content and remain effective even when they submitted the same
        bytes.  Resubmitting a revoked receipt does not restore it.

        The receipt may be identified globally by number, within an attachment,
        or within an attachment revision.

        :param attachment: attachment identifier (optional)
        :param revision: revision identifier (optional)
        :param receipt: receipt number
        :param bool retry: retry if database timeout occurs (default False)
        :return: True when an active receipt was revoked
        :raises Timeout: if database timeout occurs

        """
        (attachment, revision, receipt), kwargs = \
            self._interval_revoke_args(args, kwargs)
        retry = kwargs.pop('retry', False)
        receipt_token = interval_token(receipt)

        with self._transact(retry) as (sql, _):
            conditions = ['number = ?']
            parameters = [receipt_token]

            if attachment is not ENOVAL:
                conditions.append('attachment = ?')
                parameters.append(interval_token(attachment))

            if revision is not ENOVAL:
                conditions.append('revision = ?')
                parameters.append(interval_token(revision))

            select = (
                'SELECT attachment, revision, active FROM IntervalReceipt'
                ' WHERE %s' % ' AND '.join(conditions)
            )
            rows = sql(select, parameters).fetchall()

            if not rows:
                return False

            if attachment is ENOVAL:
                revisions = {(row[0], row[1]) for row in rows}
                if len(revisions) != 1:
                    return False

            if all(not row[2] for row in rows):
                return False

            update = (
                'UPDATE IntervalReceipt SET active = 0'
                ' WHERE %s' % ' AND '.join(conditions)
            )
            sql(update, parameters)

            affected = {(row[0], row[1]) for row in rows}
            for attachment_token, revision_token in affected:
                sql(
                    'UPDATE Interval SET version = version + 1'
                    ' WHERE attachment = ? AND revision = ?',
                    (attachment_token, revision_token),
                )
            return True

    revoke = revoke_receipt
    cancel_receipt = revoke_receipt
    withdraw_receipt = revoke_receipt
    remove_receipt = revoke_receipt
    delete_receipt = revoke_receipt
    revoke_interval = revoke_receipt
    revoke_fragment = revoke_receipt
    revoke_range = revoke_receipt
    cancel = revoke_receipt

    @cl.contextmanager
    def _interval_read_transact(self):
        sql = self._sql
        tid = threading.get_ident()

        if self._txn_id == tid:
            yield sql
            return

        sql('BEGIN')
        try:
            yield sql
        except BaseException:
            sql('ROLLBACK')
            raise
        else:
            sql('COMMIT')

    @staticmethod
    def _interval_prepare_ranges(receipts, start, stop):
        points = {start, stop}
        for receipt in receipts:
            points.add(max(start, receipt[2]))
            points.add(min(stop, receipt[3]))
        return sorted(points)

    @staticmethod
    def _interval_groups(receipts, data_by_receipt):
        groups = {}
        for receipt in receipts:
            data = data_by_receipt[receipt[0]]
            groups.setdefault(data, []).append(receipt)

        result = []
        for data, members in groups.items():
            result.append(
                DisputeGroup(
                    data,
                    [
                        pickle.loads(bytes(member[0]))
                        for member in members
                    ],
                    [
                        None
                        if member[5] is None
                        else pickle.loads(bytes(member[5]))
                        for member in members
                    ],
                )
            )
        return result

    @staticmethod
    def _interval_boundaries(data_by_receipt, length):
        boundaries = {0, length}
        for data in data_by_receipt.values():
            previous = data[0]
            for index in range(1, length):
                value = data[index]
                if value != previous:
                    boundaries.add(index)
                    previous = value
        return sorted(boundaries)

    @staticmethod
    def _interval_partition(groups):
        return frozenset(
            frozenset(interval_token(receipt) for receipt in group.receipts)
            for group in groups
        )

    @staticmethod
    def _interval_merge_groups(previous, current):
        merged = []
        for group in previous:
            key = frozenset(
                interval_token(receipt) for receipt in group.receipts
            )
            for other in current:
                other_key = frozenset(
                    interval_token(receipt) for receipt in other.receipts
                )
                if key == other_key:
                    merged.append(
                        DisputeGroup(
                            group.data + other.data,
                            list(group.receipts),
                            list(group.sources),
                        )
                    )
                    break
            else:
                return None
        return merged

    def _interval_query_body(self, descriptor, receipts, start, stop):
        if descriptor is None:
            if receipts:
                return None
            return IntervalResult(
                [], [] if start == stop else [Gap(start, stop)], []
            )

        points = self._interval_prepare_ranges(receipts, start, stop)
        read_ranges = []
        missing_ranges = []
        dispute_ranges = []
        read_cache = {}

        for index in range(len(points) - 1):
            segment_start = points[index]
            segment_stop = points[index + 1]
            covering = [
                receipt
                for receipt in receipts
                if receipt[2] <= segment_start
                and receipt[3] >= segment_stop
            ]

            if not covering:
                missing_ranges.append((segment_start, segment_stop))
                continue

            reviews = [
                receipt for receipt in covering if receipt[1] == REVIEW
            ]
            selected = reviews or [
                receipt for receipt in covering if receipt[1] == MIRROR
            ]

            if not selected:
                missing_ranges.append((segment_start, segment_stop))
                continue

            data_by_receipt = {}
            length = segment_stop - segment_start

            signatures = {
                (receipt[2], receipt[3], bytes(receipt[6]))
                for receipt in selected
            }

            if len(signatures) == 1:
                receipt = selected[0]
                data = os.pread(
                    descriptor,
                    length,
                    receipt[4] + segment_start - receipt[2],
                )
                if len(data) != length:
                    return None
                read_ranges.append((segment_start, data))
                continue

            for receipt in selected:
                key = (receipt[0], segment_start)
                data = read_cache.get(key)
                if data is None:
                    offset = receipt[4] + segment_start - receipt[2]
                    data = os.pread(descriptor, length, offset)
                    if len(data) != length:
                        return None
                    read_cache[key] = data
                data_by_receipt[receipt[0]] = data

            boundaries = self._interval_boundaries(
                data_by_receipt, length
            )

            for lower, upper in zip(boundaries, boundaries[1:]):
                sub_start = segment_start + lower
                sub_stop = segment_start + upper
                sub_data = {
                    key: data[lower:upper]
                    for key, data in data_by_receipt.items()
                }
                groups = self._interval_groups(selected, sub_data)

                if len(groups) == 1:
                    read_ranges.append((sub_start, groups[0].data))
                else:
                    dispute_ranges.append(
                        (sub_start, sub_stop, groups)
                    )

        read_result = []
        for range_start, data in read_ranges:
            if read_result and read_result[-1].stop == range_start:
                previous = read_result[-1]
                read_result[-1] = ReadSpan(
                    previous.start, previous.data + data
                )
            else:
                read_result.append(ReadSpan(range_start, data))

        missing_result = []
        for range_start, range_stop in missing_ranges:
            if missing_result and missing_result[-1].stop == range_start:
                previous = missing_result[-1]
                missing_result[-1] = Gap(previous.start, range_stop)
            else:
                missing_result.append(Gap(range_start, range_stop))

        dispute_result = []
        for range_start, range_stop, groups in dispute_ranges:
            if dispute_result:
                previous = dispute_result[-1]
                if (
                    previous.stop == range_start
                    and self._interval_partition(previous.groups)
                    == self._interval_partition(groups)
                ):
                    merged = self._interval_merge_groups(
                        previous.groups, groups
                    )
                    if merged is not None:
                        dispute_result[-1] = Dispute(
                            previous.start, range_stop, merged
                        )
                        continue
            dispute_result.append(
                Dispute(range_start, range_stop, groups)
            )

        return IntervalResult(
            read_result, missing_result, dispute_result
        )

    def query_interval(self, *args, **kwargs):
        """Query a byte range of an attachment revision.

        The result has three attributes: ``read`` contains contiguous
        :class:`ReadSpan` values, ``missing`` contains :class:`Gap` values that
        no active receipt covers and ``conflicts`` contains :class:`Dispute`
        values.  Each dispute groups receipts by the bytes they submitted.

        Active review receipts take precedence over mirror receipts within
        their covered range.  The three lists are computed from one committed
        database snapshot.

        :param attachment: attachment identifier
        :param revision: revision identifier
        :param int start: starting byte offset (inclusive)
        :param int stop: ending byte offset (exclusive)
        :param default: value returned when the attachment body is missing
        :param bool retry: retry if database timeout occurs (default False)
        :return: :class:`IntervalResult` or `default`
        :raises Timeout: if database timeout occurs

        """
        (attachment, revision, start, stop), default, kwargs = \
            self._interval_query_args(args, kwargs)
        retry = kwargs.pop('retry', False)

        if start is ENOVAL:
            raise TypeError('start is required')
        if stop is ENOVAL:
            return None if default is ENOVAL else default

        if not isinstance(start, int) or isinstance(start, bool) or start < 0:
            raise ValueError('start must be a non-negative integer')
        if not isinstance(stop, int) or isinstance(stop, bool) or stop < start:
            raise ValueError('stop must be an integer not less than start')

        miss = None if default is ENOVAL else default

        try:
            with self._interval_read_transact() as sql:
                attachment, revision = self._interval_resolve(
                    sql, attachment, revision
                )
                attachment_token, revision_token = self._interval_tokens(
                    attachment, revision
                )
                meta = self._interval_meta(
                    sql, attachment_token, revision_token
                )
                if meta is None:
                    return miss

                total, next_offset, generation, version = meta[:4]

                if stop > total:
                    raise ValueError('stop exceeds attachment total')

                full_path, _ = self._interval_open_body(
                    attachment, revision, meta
                )

                if full_path is None:
                    if next_offset:
                        return miss
                    return IntervalResult(
                        [],
                        [] if start == stop else [Gap(start, stop)],
                        [],
                    )

                try:
                    descriptor = os.open(full_path, os.O_RDONLY)
                except OSError:
                    if next_offset:
                        return miss
                    descriptor = None

                try:
                    rows = self._interval_receipts(
                        sql,
                        attachment_token,
                        revision_token,
                        generation,
                        start,
                        stop,
                    )

                    if descriptor is None:
                        return IntervalResult(
                            [],
                            []
                            if start == stop
                            else [Gap(start, stop)],
                            [],
                        )

                    cache_key = (
                        attachment_token,
                        revision_token,
                        generation,
                        start,
                        stop,
                        tuple(
                            (
                                bytes(receipt[0]),
                                receipt[1],
                                receipt[2],
                                receipt[3],
                                receipt[4],
                                bytes(receipt[6]),
                            )
                            for receipt in rows
                        ),
                    )
                    lock = self._interval_lock
                    with lock:
                        cached = self._interval_cache.get(cache_key)

                    if cached is not None:
                        return IntervalResult(
                            list(cached.read),
                            list(cached.missing),
                            list(cached.conflicts),
                        )

                    result = self._interval_query_body(
                        descriptor, rows, start, stop
                    )
                    if result is None:
                        return miss
                finally:
                    if descriptor is not None:
                        os.close(descriptor)
        except sqlite3.OperationalError:
            if retry:
                return self.query_interval(
                    attachment,
                    revision,
                    start,
                    stop,
                    default=default,
                    retry=True,
                )
            raise

        covered = result.bytes_read + sum(
            gap.length for gap in result.missing
        )
        covered += sum(
            dispute.stop - dispute.start for dispute in result.conflicts
        )

        if covered <= 2**20:
            with lock:
                if len(self._interval_cache) > 256:
                    self._interval_cache.clear()
                self._interval_cache[cache_key] = result

        return result

    read_interval = query_interval
    get_interval = query_interval
    query_range = query_interval
    read_range = query_interval
    get_range = query_interval
    resolve_interval = query_interval
    lookup_interval = query_interval
    query_fragment = query_interval
    query_attachment = query_interval
    read_attachment = query_interval
    attachment_range = query_interval
    range_query = query_interval
    interval = query_interval
    query = query_interval

    def __contains__(self, key):
        """Return `True` if `key` matching item is found in cache.

        :param key: key matching item
        :return: True if key matching item

        """
        sql = self._sql
        db_key, raw = self._disk.put(key)
        select = (
            'SELECT rowid FROM Cache'
            ' WHERE key = ? AND raw = ?'
            ' AND (expire_time IS NULL OR expire_time > ?)'
        )

        rows = sql(select, (db_key, raw, time.time())).fetchall()

        return bool(rows)

    def pop(
        self, key, default=None, expire_time=False, tag=False, retry=False
    ):  # noqa: E501
        """Remove corresponding item for `key` from cache and return value.

        If `key` is missing, return `default`.

        Operation is atomic. Concurrent operations will be serialized.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key for item
        :param default: value to return if key is missing (default None)
        :param bool expire_time: if True, return expire_time in tuple
            (default False)
        :param bool tag: if True, return tag in tuple (default False)
        :param bool retry: retry if database timeout occurs (default False)
        :return: value for item or default if key not found
        :raises Timeout: if database timeout occurs

        """
        db_key, raw = self._disk.put(key)
        select = (
            'SELECT rowid, expire_time, tag, mode, filename, value'
            ' FROM Cache WHERE key = ? AND raw = ?'
            ' AND (expire_time IS NULL OR expire_time > ?)'
        )

        if expire_time and tag:
            default = default, None, None
        elif expire_time or tag:
            default = default, None

        with self._transact(retry) as (sql, _):
            rows = sql(select, (db_key, raw, time.time())).fetchall()

            if not rows:
                return default

            ((rowid, db_expire_time, db_tag, mode, filename, db_value),) = rows

            sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))

        try:
            value = self._disk.fetch(mode, filename, db_value, False)
        except IOError:
            # Key was deleted before we could retrieve result.
            return default
        finally:
            if filename is not None:
                self._disk.remove(filename)

        if expire_time and tag:
            return value, db_expire_time, db_tag
        elif expire_time:
            return value, db_expire_time
        elif tag:
            return value, db_tag
        else:
            return value

    def __delitem__(self, key, retry=True):
        """Delete corresponding item for `key` from cache.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default `True`).

        :param key: key matching item
        :param bool retry: retry if database timeout occurs (default True)
        :raises KeyError: if key is not found
        :raises Timeout: if database timeout occurs

        """
        db_key, raw = self._disk.put(key)

        with self._transact(retry) as (sql, cleanup):
            rows = sql(
                'SELECT rowid, filename FROM Cache'
                ' WHERE key = ? AND raw = ?'
                ' AND (expire_time IS NULL OR expire_time > ?)',
                (db_key, raw, time.time()),
            ).fetchall()

            if not rows:
                raise KeyError(key)

            ((rowid, filename),) = rows
            sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))
            cleanup(filename)

            return True

    def delete(self, key, retry=False):
        """Delete corresponding item for `key` from cache.

        Missing keys are ignored.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param key: key matching item
        :param bool retry: retry if database timeout occurs (default False)
        :return: True if item was deleted
        :raises Timeout: if database timeout occurs

        """
        # pylint: disable=unnecessary-dunder-call
        try:
            return self.__delitem__(key, retry=retry)
        except KeyError:
            return False

    def push(
        self,
        value,
        prefix=None,
        side='back',
        expire=None,
        read=False,
        tag=None,
        retry=False,
    ):
        """Push `value` onto `side` of queue identified by `prefix` in cache.

        When prefix is None, integer keys are used. Otherwise, string keys are
        used in the format "prefix-integer". Integer starts at 500 trillion.

        Defaults to pushing value on back of queue. Set side to 'front' to push
        value on front of queue. Side must be one of 'back' or 'front'.

        Operation is atomic. Concurrent operations will be serialized.

        When `read` is `True`, `value` should be a file-like object opened
        for reading in binary mode.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        See also `Cache.pull`.

        >>> cache = Cache()
        >>> print(cache.push('first value'))
        500000000000000
        >>> cache.get(500000000000000)
        'first value'
        >>> print(cache.push('second value'))
        500000000000001
        >>> print(cache.push('third value', side='front'))
        499999999999999
        >>> cache.push(1234, prefix='userids')
        'userids-500000000000000'

        :param value: value for item
        :param str prefix: key prefix (default None, key is integer)
        :param str side: either 'back' or 'front' (default 'back')
        :param float expire: seconds until the key expires
            (default None, no expiry)
        :param bool read: read value as bytes from file (default False)
        :param str tag: text to associate with key (default None)
        :param bool retry: retry if database timeout occurs (default False)
        :return: key for item in cache
        :raises Timeout: if database timeout occurs

        """
        if prefix is None:
            min_key = 0
            max_key = 999999999999999
        else:
            min_key = prefix + '-000000000000000'
            max_key = prefix + '-999999999999999'

        now = time.time()
        raw = True
        expire_time = None if expire is None else now + expire
        size, mode, filename, db_value = self._disk.store(value, read)
        columns = (expire_time, tag, size, mode, filename, db_value)
        order = {'back': 'DESC', 'front': 'ASC'}
        select = (
            'SELECT key FROM Cache'
            ' WHERE ? < key AND key < ? AND raw = ?'
            ' ORDER BY key %s LIMIT 1'
        ) % order[side]

        with self._transact(retry, filename) as (sql, cleanup):
            rows = sql(select, (min_key, max_key, raw)).fetchall()

            if rows:
                ((key,),) = rows

                if prefix is not None:
                    num = int(key[(key.rfind('-') + 1) :])
                else:
                    num = key

                if side == 'back':
                    num += 1
                else:
                    assert side == 'front'
                    num -= 1
            else:
                num = 500000000000000

            if prefix is not None:
                db_key = '{0}-{1:015d}'.format(prefix, num)
            else:
                db_key = num

            self._row_insert(db_key, raw, now, columns)
            self._cull(now, sql, cleanup)

            return db_key

    def pull(
        self,
        prefix=None,
        default=(None, None),
        side='front',
        expire_time=False,
        tag=False,
        retry=False,
    ):
        """Pull key and value item pair from `side` of queue in cache.

        When prefix is None, integer keys are used. Otherwise, string keys are
        used in the format "prefix-integer". Integer starts at 500 trillion.

        If queue is empty, return default.

        Defaults to pulling key and value item pairs from front of queue. Set
        side to 'back' to pull from back of queue. Side must be one of 'front'
        or 'back'.

        Operation is atomic. Concurrent operations will be serialized.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        See also `Cache.push` and `Cache.get`.

        >>> cache = Cache()
        >>> cache.pull()
        (None, None)
        >>> for letter in 'abc':
        ...     print(cache.push(letter))
        500000000000000
        500000000000001
        500000000000002
        >>> key, value = cache.pull()
        >>> print(key)
        500000000000000
        >>> value
        'a'
        >>> _, value = cache.pull(side='back')
        >>> value
        'c'
        >>> cache.push(1234, 'userids')
        'userids-500000000000000'
        >>> _, value = cache.pull('userids')
        >>> value
        1234

        :param str prefix: key prefix (default None, key is integer)
        :param default: value to return if key is missing
            (default (None, None))
        :param str side: either 'front' or 'back' (default 'front')
        :param bool expire_time: if True, return expire_time in tuple
            (default False)
        :param bool tag: if True, return tag in tuple (default False)
        :param bool retry: retry if database timeout occurs (default False)
        :return: key and value item pair or default if queue is empty
        :raises Timeout: if database timeout occurs

        """
        # Caution: Nearly identical code exists in Cache.peek
        if prefix is None:
            min_key = 0
            max_key = 999999999999999
        else:
            min_key = prefix + '-000000000000000'
            max_key = prefix + '-999999999999999'

        order = {'front': 'ASC', 'back': 'DESC'}
        select = (
            'SELECT rowid, key, expire_time, tag, mode, filename, value'
            ' FROM Cache WHERE ? < key AND key < ? AND raw = 1'
            ' ORDER BY key %s LIMIT 1'
        ) % order[side]

        if expire_time and tag:
            default = default, None, None
        elif expire_time or tag:
            default = default, None

        while True:
            while True:
                with self._transact(retry) as (sql, cleanup):
                    rows = sql(select, (min_key, max_key)).fetchall()

                    if not rows:
                        return default

                    (
                        (rowid, key, db_expire, db_tag, mode, name, db_value),
                    ) = rows

                    sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))

                    if db_expire is not None and db_expire < time.time():
                        cleanup(name)
                    else:
                        break

            try:
                value = self._disk.fetch(mode, name, db_value, False)
            except IOError:
                # Key was deleted before we could retrieve result.
                continue
            finally:
                if name is not None:
                    self._disk.remove(name)
            break

        if expire_time and tag:
            return (key, value), db_expire, db_tag
        elif expire_time:
            return (key, value), db_expire
        elif tag:
            return (key, value), db_tag
        else:
            return key, value

    def peek(
        self,
        prefix=None,
        default=(None, None),
        side='front',
        expire_time=False,
        tag=False,
        retry=False,
    ):
        """Peek at key and value item pair from `side` of queue in cache.

        When prefix is None, integer keys are used. Otherwise, string keys are
        used in the format "prefix-integer". Integer starts at 500 trillion.

        If queue is empty, return default.

        Defaults to peeking at key and value item pairs from front of queue.
        Set side to 'back' to pull from back of queue. Side must be one of
        'front' or 'back'.

        Expired items are deleted from cache. Operation is atomic. Concurrent
        operations will be serialized.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        See also `Cache.pull` and `Cache.push`.

        >>> cache = Cache()
        >>> for letter in 'abc':
        ...     print(cache.push(letter))
        500000000000000
        500000000000001
        500000000000002
        >>> key, value = cache.peek()
        >>> print(key)
        500000000000000
        >>> value
        'a'
        >>> key, value = cache.peek(side='back')
        >>> print(key)
        500000000000002
        >>> value
        'c'

        :param str prefix: key prefix (default None, key is integer)
        :param default: value to return if key is missing
            (default (None, None))
        :param str side: either 'front' or 'back' (default 'front')
        :param bool expire_time: if True, return expire_time in tuple
            (default False)
        :param bool tag: if True, return tag in tuple (default False)
        :param bool retry: retry if database timeout occurs (default False)
        :return: key and value item pair or default if queue is empty
        :raises Timeout: if database timeout occurs

        """
        # Caution: Nearly identical code exists in Cache.pull
        if prefix is None:
            min_key = 0
            max_key = 999999999999999
        else:
            min_key = prefix + '-000000000000000'
            max_key = prefix + '-999999999999999'

        order = {'front': 'ASC', 'back': 'DESC'}
        select = (
            'SELECT rowid, key, expire_time, tag, mode, filename, value'
            ' FROM Cache WHERE ? < key AND key < ? AND raw = 1'
            ' ORDER BY key %s LIMIT 1'
        ) % order[side]

        if expire_time and tag:
            default = default, None, None
        elif expire_time or tag:
            default = default, None

        while True:
            while True:
                with self._transact(retry) as (sql, cleanup):
                    rows = sql(select, (min_key, max_key)).fetchall()

                    if not rows:
                        return default

                    (
                        (rowid, key, db_expire, db_tag, mode, name, db_value),
                    ) = rows

                    if db_expire is not None and db_expire < time.time():
                        sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))
                        cleanup(name)
                    else:
                        break

            try:
                value = self._disk.fetch(mode, name, db_value, False)
            except IOError:
                # Key was deleted before we could retrieve result.
                continue
            break

        if expire_time and tag:
            return (key, value), db_expire, db_tag
        elif expire_time:
            return (key, value), db_expire
        elif tag:
            return (key, value), db_tag
        else:
            return key, value

    def peekitem(self, last=True, expire_time=False, tag=False, retry=False):
        """Peek at key and value item pair in cache based on iteration order.

        Expired items are deleted from cache. Operation is atomic. Concurrent
        operations will be serialized.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        >>> cache = Cache()
        >>> for num, letter in enumerate('abc'):
        ...     cache[letter] = num
        >>> cache.peekitem()
        ('c', 2)
        >>> cache.peekitem(last=False)
        ('a', 0)

        :param bool last: last item in iteration order (default True)
        :param bool expire_time: if True, return expire_time in tuple
            (default False)
        :param bool tag: if True, return tag in tuple (default False)
        :param bool retry: retry if database timeout occurs (default False)
        :return: key and value item pair
        :raises KeyError: if cache is empty
        :raises Timeout: if database timeout occurs

        """
        order = ('ASC', 'DESC')
        select = (
            'SELECT rowid, key, raw, expire_time, tag, mode, filename, value'
            ' FROM Cache ORDER BY rowid %s LIMIT 1'
        ) % order[last]

        while True:
            while True:
                with self._transact(retry) as (sql, cleanup):
                    rows = sql(select).fetchall()

                    if not rows:
                        raise KeyError('dictionary is empty')

                    (
                        (
                            rowid,
                            db_key,
                            raw,
                            db_expire,
                            db_tag,
                            mode,
                            name,
                            db_value,
                        ),
                    ) = rows

                    if db_expire is not None and db_expire < time.time():
                        sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))
                        cleanup(name)
                    else:
                        break

            key = self._disk.get(db_key, raw)

            try:
                value = self._disk.fetch(mode, name, db_value, False)
            except IOError:
                # Key was deleted before we could retrieve result.
                continue
            break

        if expire_time and tag:
            return (key, value), db_expire, db_tag
        elif expire_time:
            return (key, value), db_expire
        elif tag:
            return (key, value), db_tag
        else:
            return key, value

    def memoize(
        self, name=None, typed=False, expire=None, tag=None, ignore=()
    ):
        """Memoizing cache decorator.

        Decorator to wrap callable with memoizing function using cache.
        Repeated calls with the same arguments will lookup result in cache and
        avoid function evaluation.

        If name is set to None (default), the callable name will be determined
        automatically.

        When expire is set to zero, function results will not be set in the
        cache. Cache lookups still occur, however. Read
        :doc:`case-study-landing-page-caching` for example usage.

        If typed is set to True, function arguments of different types will be
        cached separately. For example, f(3) and f(3.0) will be treated as
        distinct calls with distinct results.

        The original underlying function is accessible through the __wrapped__
        attribute. This is useful for introspection, for bypassing the cache,
        or for rewrapping the function with a different cache.

        >>> from diskcache import Cache
        >>> cache = Cache()
        >>> @cache.memoize(expire=1, tag='fib')
        ... def fibonacci(number):
        ...     if number == 0:
        ...         return 0
        ...     elif number == 1:
        ...         return 1
        ...     else:
        ...         return fibonacci(number - 1) + fibonacci(number - 2)
        >>> print(fibonacci(100))
        354224848179261915075

        An additional `__cache_key__` attribute can be used to generate the
        cache key used for the given arguments.

        >>> key = fibonacci.__cache_key__(100)
        >>> print(cache[key])
        354224848179261915075

        Remember to call memoize when decorating a callable. If you forget,
        then a TypeError will occur. Note the lack of parenthenses after
        memoize below:

        >>> @cache.memoize
        ... def test():
        ...     pass
        Traceback (most recent call last):
            ...
        TypeError: name cannot be callable

        :param cache: cache to store callable arguments and return values
        :param str name: name given for callable (default None, automatic)
        :param bool typed: cache different types separately (default False)
        :param float expire: seconds until arguments expire
            (default None, no expiry)
        :param str tag: text to associate with arguments (default None)
        :param set ignore: positional or keyword args to ignore (default ())
        :return: callable decorator

        """
        # Caution: Nearly identical code exists in DjangoCache.memoize
        if callable(name):
            raise TypeError('name cannot be callable')

        def decorator(func):
            """Decorator created by memoize() for callable `func`."""
            base = (full_name(func),) if name is None else (name,)

            @ft.wraps(func)
            def wrapper(*args, **kwargs):
                """Wrapper for callable to cache arguments and return values."""
                key = wrapper.__cache_key__(*args, **kwargs)
                result = self.get(key, default=ENOVAL, retry=True)

                if result is ENOVAL:
                    result = func(*args, **kwargs)
                    if expire is None or expire > 0:
                        self.set(key, result, expire, tag=tag, retry=True)

                return result

            def __cache_key__(*args, **kwargs):
                """Make key for cache given function arguments."""
                return args_to_key(base, args, kwargs, typed, ignore)

            wrapper.__cache_key__ = __cache_key__
            return wrapper

        return decorator

    def check(self, fix=False, retry=False):
        """Check database and file system consistency.

        Intended for use in testing and post-mortem error analysis.

        While checking the Cache table for consistency, a writer lock is held
        on the database. The lock blocks other cache clients from writing to
        the database. For caches with many file references, the lock may be
        held for a long time. For example, local benchmarking shows that a
        cache with 1,000 file references takes ~60ms to check.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param bool fix: correct inconsistencies
        :param bool retry: retry if database timeout occurs (default False)
        :return: list of warnings
        :raises Timeout: if database timeout occurs

        """
        # pylint: disable=access-member-before-definition,W0201
        with warnings.catch_warnings(record=True) as warns:
            sql = self._sql

            # Check integrity of database.

            rows = sql('PRAGMA integrity_check').fetchall()

            if len(rows) != 1 or rows[0][0] != 'ok':
                for (message,) in rows:
                    warnings.warn(message)

            if fix:
                sql('VACUUM')

            with self._transact(retry) as (sql, _):

                # Check Cache.filename against file system.

                filenames = set()
                select = (
                    'SELECT rowid, size, filename FROM Cache'
                    ' WHERE filename IS NOT NULL'
                )

                rows = sql(select).fetchall()

                for rowid, size, filename in rows:
                    full_path = op.join(self._directory, filename)
                    filenames.add(full_path)

                    if op.exists(full_path):
                        real_size = op.getsize(full_path)

                        if size != real_size:
                            message = 'wrong file size: %s, %d != %d'
                            args = full_path, real_size, size
                            warnings.warn(message % args)

                            if fix:
                                sql(
                                    'UPDATE Cache SET size = ?'
                                    ' WHERE rowid = ?',
                                    (real_size, rowid),
                                )

                        continue

                    warnings.warn('file not found: %s' % full_path)

                    if fix:
                        sql('DELETE FROM Cache WHERE rowid = ?', (rowid,))

                select = (
                    'SELECT attachment, revision, body_name, body_size'
                    ' FROM Interval WHERE body_name IS NOT NULL'
                )
                rows = sql(select).fetchall()

                for attachment, revision, body_name, body_size in rows:
                    full_path = op.join(self._directory, body_name)
                    filenames.add(full_path)

                    if not op.exists(full_path):
                        warnings.warn('file not found: %s' % full_path)

                        if fix:
                            sql(
                                'UPDATE Interval SET body_name = NULL,'
                                ' body_size = 0,'
                                ' generation = generation + 1,'
                                ' next_offset = 0,'
                                ' version = version + 1'
                                ' WHERE attachment = ? AND revision = ?',
                                (attachment, revision),
                            )
                        continue

                    real_size = op.getsize(full_path)

                    if body_size != real_size:
                        message = 'wrong file size: %s, %d != %d'
                        args = full_path, real_size, body_size
                        warnings.warn(message % args)

                        if fix:
                            sql(
                                'UPDATE Interval SET body_size = ?'
                                ' WHERE attachment = ? AND revision = ?',
                                (real_size, attachment, revision),
                            )

                # Check file system against Cache.filename.

                for dirpath, _, files in os.walk(self._directory):
                    paths = [op.join(dirpath, filename) for filename in files]
                    error = set(paths) - filenames

                    for full_path in error:
                        if DBNAME in full_path:
                            continue

                        message = 'unknown file: %s' % full_path
                        warnings.warn(message, UnknownFileWarning)

                        if fix:
                            os.remove(full_path)

                # Check for empty directories.

                for dirpath, dirs, files in os.walk(self._directory):
                    if not (dirs or files):
                        message = 'empty directory: %s' % dirpath
                        warnings.warn(message, EmptyDirWarning)

                        if fix:
                            os.rmdir(dirpath)

                # Check Settings.count against count of Cache rows.

                self.reset('count')
                ((count,),) = sql('SELECT COUNT(key) FROM Cache').fetchall()

                if self.count != count:
                    message = 'Settings.count != COUNT(Cache.key); %d != %d'
                    warnings.warn(message % (self.count, count))

                    if fix:
                        sql(
                            'UPDATE Settings SET value = ? WHERE key = ?',
                            (count, 'count'),
                        )

                # Check Settings.size against sum of Cache.size column.

                self.reset('size')
                select_size = 'SELECT COALESCE(SUM(size), 0) FROM Cache'
                ((size,),) = sql(select_size).fetchall()

                if self.size != size:
                    message = 'Settings.size != SUM(Cache.size); %d != %d'
                    warnings.warn(message % (self.size, size))

                    if fix:
                        sql(
                            'UPDATE Settings SET value = ? WHERE key =?',
                            (size, 'size'),
                        )

            return warns

    def create_tag_index(self):
        """Create tag index on cache database.

        It is better to initialize cache with `tag_index=True` than use this.

        :raises Timeout: if database timeout occurs

        """
        sql = self._sql
        sql(
            'CREATE INDEX IF NOT EXISTS Cache_tag_rowid ON Cache(tag, rowid) '
            'WHERE tag IS NOT NULL'
        )
        self.reset('tag_index', 1)

    def drop_tag_index(self):
        """Drop tag index on cache database.

        :raises Timeout: if database timeout occurs

        """
        sql = self._sql
        sql('DROP INDEX IF EXISTS Cache_tag_rowid')
        self.reset('tag_index', 0)

    def evict(self, tag, retry=False):
        """Remove items with matching `tag` from cache.

        Removing items is an iterative process. In each iteration, a subset of
        items is removed. Concurrent writes may occur between iterations.

        If a :exc:`Timeout` occurs, the first element of the exception's
        `args` attribute will be the number of items removed before the
        exception occurred.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param str tag: tag identifying items
        :param bool retry: retry if database timeout occurs (default False)
        :return: count of rows removed
        :raises Timeout: if database timeout occurs

        """
        select = (
            'SELECT rowid, filename FROM Cache'
            ' WHERE tag = ? AND rowid > ?'
            ' ORDER BY rowid LIMIT ?'
        )
        args = [tag, 0, 100]
        return self._select_delete(select, args, arg_index=1, retry=retry)

    def expire(self, now=None, retry=False):
        """Remove expired items from cache.

        Removing items is an iterative process. In each iteration, a subset of
        items is removed. Concurrent writes may occur between iterations.

        If a :exc:`Timeout` occurs, the first element of the exception's
        `args` attribute will be the number of items removed before the
        exception occurred.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param float now: current time (default None, ``time.time()`` used)
        :param bool retry: retry if database timeout occurs (default False)
        :return: count of items removed
        :raises Timeout: if database timeout occurs

        """
        select = (
            'SELECT rowid, expire_time, filename FROM Cache'
            ' WHERE ? < expire_time AND expire_time < ?'
            ' ORDER BY expire_time LIMIT ?'
        )
        args = [0, now or time.time(), 100]
        return self._select_delete(select, args, row_index=1, retry=retry)

    def cull(self, retry=False):
        """Cull items from cache until volume is less than size limit.

        Removing items is an iterative process. In each iteration, a subset of
        items is removed. Concurrent writes may occur between iterations.

        If a :exc:`Timeout` occurs, the first element of the exception's
        `args` attribute will be the number of items removed before the
        exception occurred.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param bool retry: retry if database timeout occurs (default False)
        :return: count of items removed
        :raises Timeout: if database timeout occurs

        """
        now = time.time()

        # Remove expired items.

        count = self.expire(now)

        # Remove items by policy.

        select_policy = EVICTION_POLICY[self.eviction_policy]['cull']

        if select_policy is None:
            return 0

        select_filename = select_policy.format(fields='filename', now=now)

        try:
            while self.volume() > self.size_limit:
                with self._transact(retry) as (sql, cleanup):
                    rows = sql(select_filename, (10,)).fetchall()

                    if not rows:
                        break

                    count += len(rows)
                    delete = (
                        'DELETE FROM Cache WHERE rowid IN (%s)'
                        % select_policy.format(fields='rowid', now=now)
                    )
                    sql(delete, (10,))

                    for (filename,) in rows:
                        cleanup(filename)

                    if self.volume() > self.size_limit:
                        orphans = sql(
                            'SELECT attachment, revision, body_name'
                            ' FROM Interval WHERE body_name IS NOT NULL'
                            ' AND NOT EXISTS ('
                            '  SELECT 1 FROM IntervalReceipt'
                            '  WHERE IntervalReceipt.attachment'
                            '  = Interval.attachment'
                            '  AND IntervalReceipt.revision'
                            '  = Interval.revision'
                            '  AND IntervalReceipt.active = 1)'
                            ' LIMIT 10'
                        ).fetchall()
                        for attachment, revision, body_name in orphans:
                            cleanup(body_name)
                            sql(
                                'UPDATE Interval SET body_name = NULL,'
                                ' body_size = 0,'
                                ' generation = generation + 1,'
                                ' next_offset = 0, version = version + 1'
                                ' WHERE attachment = ? AND revision = ?',
                                (attachment, revision),
                            )
                            count += 1
        except Timeout:
            raise Timeout(count) from None

        return count

    def clear(self, retry=False):
        """Remove all items from cache.

        Removing items is an iterative process. In each iteration, a subset of
        items is removed. Concurrent writes may occur between iterations.

        If a :exc:`Timeout` occurs, the first element of the exception's
        `args` attribute will be the number of items removed before the
        exception occurred.

        Raises :exc:`Timeout` error when database timeout occurs and `retry` is
        `False` (default).

        :param bool retry: retry if database timeout occurs (default False)
        :return: count of rows removed
        :raises Timeout: if database timeout occurs

        """
        select = (
            'SELECT rowid, filename FROM Cache'
            ' WHERE rowid > ?'
            ' ORDER BY rowid LIMIT ?'
        )
        args = [0, 100]
        count = self._select_delete(select, args, retry=retry)

        with self._transact(retry) as (sql, cleanup):
            rows = sql(
                'SELECT attachment, revision, body_name FROM Interval'
                ' WHERE body_name IS NOT NULL'
            ).fetchall()
            for _, _, body_name in rows:
                cleanup(body_name)
            sql('DELETE FROM IntervalReceipt')
            sql('DELETE FROM Interval')

        return count

    def _select_delete(
        self, select, args, row_index=0, arg_index=0, retry=False
    ):
        count = 0
        delete = 'DELETE FROM Cache WHERE rowid IN (%s)'

        try:
            while True:
                with self._transact(retry) as (sql, cleanup):
                    rows = sql(select, args).fetchall()

                    if not rows:
                        break

                    count += len(rows)
                    sql(delete % ','.join(str(row[0]) for row in rows))

                    for row in rows:
                        args[arg_index] = row[row_index]
                        cleanup(row[-1])

        except Timeout:
            raise Timeout(count) from None

        return count

    def iterkeys(self, reverse=False):
        """Iterate Cache keys in database sort order.

        >>> cache = Cache()
        >>> for key in [4, 1, 3, 0, 2]:
        ...     cache[key] = key
        >>> list(cache.iterkeys())
        [0, 1, 2, 3, 4]
        >>> list(cache.iterkeys(reverse=True))
        [4, 3, 2, 1, 0]

        :param bool reverse: reverse sort order (default False)
        :return: iterator of Cache keys

        """
        sql = self._sql
        limit = 100
        _disk_get = self._disk.get

        if reverse:
            select = (
                'SELECT key, raw FROM Cache'
                ' ORDER BY key DESC, raw DESC LIMIT 1'
            )
            iterate = (
                'SELECT key, raw FROM Cache'
                ' WHERE key = ? AND raw < ? OR key < ?'
                ' ORDER BY key DESC, raw DESC LIMIT ?'
            )
        else:
            select = (
                'SELECT key, raw FROM Cache'
                ' ORDER BY key ASC, raw ASC LIMIT 1'
            )
            iterate = (
                'SELECT key, raw FROM Cache'
                ' WHERE key = ? AND raw > ? OR key > ?'
                ' ORDER BY key ASC, raw ASC LIMIT ?'
            )

        row = sql(select).fetchall()

        if row:
            ((key, raw),) = row
        else:
            return

        yield _disk_get(key, raw)

        while True:
            rows = sql(iterate, (key, raw, key, limit)).fetchall()

            if not rows:
                break

            for key, raw in rows:
                yield _disk_get(key, raw)

    def _iter(self, ascending=True):
        sql = self._sql
        rows = sql('SELECT MAX(rowid) FROM Cache').fetchall()
        ((max_rowid,),) = rows
        yield  # Signal ready.

        if max_rowid is None:
            return

        bound = max_rowid + 1
        limit = 100
        _disk_get = self._disk.get
        rowid = 0 if ascending else bound
        select = (
            'SELECT rowid, key, raw FROM Cache'
            ' WHERE ? < rowid AND rowid < ?'
            ' ORDER BY rowid %s LIMIT ?'
        ) % ('ASC' if ascending else 'DESC')

        while True:
            if ascending:
                args = (rowid, bound, limit)
            else:
                args = (0, rowid, limit)

            rows = sql(select, args).fetchall()

            if not rows:
                break

            for rowid, key, raw in rows:
                yield _disk_get(key, raw)

    def __iter__(self):
        """Iterate keys in cache including expired items."""
        iterator = self._iter()
        next(iterator)
        return iterator

    def __reversed__(self):
        """Reverse iterate keys in cache including expired items."""
        iterator = self._iter(ascending=False)
        next(iterator)
        return iterator

    def stats(self, enable=True, reset=False):
        """Return cache statistics hits and misses.

        :param bool enable: enable collecting statistics (default True)
        :param bool reset: reset hits and misses to 0 (default False)
        :return: (hits, misses)

        """
        # pylint: disable=E0203,W0201
        result = (self.reset('hits'), self.reset('misses'))

        if reset:
            self.reset('hits', 0)
            self.reset('misses', 0)

        self.reset('statistics', enable)

        return result

    def volume(self):
        """Return estimated total size of cache on disk.

        :return: size in bytes

        """
        ((page_count,),) = self._sql('PRAGMA page_count').fetchall()
        ((body_size,),) = self._sql(
            'SELECT COALESCE(SUM(body_size), 0) FROM Interval'
        ).fetchall()
        total_size = (
            self._page_size * page_count + self.reset('size') + body_size
        )
        return total_size

    def close(self):
        """Close database connection."""
        con = getattr(self._local, 'con', None)

        if con is None:
            return

        con.close()

        try:
            delattr(self._local, 'con')
        except AttributeError:
            pass

    def __enter__(self):
        # Create connection in thread.
        # pylint: disable=unused-variable
        connection = self._con  # noqa
        return self

    def __exit__(self, *exception):
        self.close()

    def __len__(self):
        """Count of items in cache including expired items."""
        return self.reset('count')

    def __getstate__(self):
        return (self.directory, self.timeout, type(self.disk))

    def __setstate__(self, state):
        self.__init__(*state)

    def reset(self, key, value=ENOVAL, update=True):
        """Reset `key` and `value` item from Settings table.

        Use `reset` to update the value of Cache settings correctly. Cache
        settings are stored in the Settings table of the SQLite database. If
        `update` is ``False`` then no attempt is made to update the database.

        If `value` is not given, it is reloaded from the Settings
        table. Otherwise, the Settings table is updated.

        Settings with the ``disk_`` prefix correspond to Disk
        attributes. Updating the value will change the unprefixed attribute on
        the associated Disk instance.

        Settings with the ``sqlite_`` prefix correspond to SQLite
        pragmas. Updating the value will execute the corresponding PRAGMA
        statement.

        SQLite PRAGMA statements may be executed before the Settings table
        exists in the database by setting `update` to ``False``.

        :param str key: Settings key for item
        :param value: value for item (optional)
        :param bool update: update database Settings table (default True)
        :return: updated value for item
        :raises Timeout: if database timeout occurs

        """
        sql = self._sql
        sql_retry = self._sql_retry

        if value is ENOVAL:
            select = 'SELECT value FROM Settings WHERE key = ?'
            ((value,),) = sql_retry(select, (key,)).fetchall()
            setattr(self, key, value)
            return value

        if update:
            statement = 'UPDATE Settings SET value = ? WHERE key = ?'
            sql_retry(statement, (value, key))

        if key.startswith('sqlite_'):
            pragma = key[7:]

            # 2016-02-17 GrantJ - PRAGMA and isolation_level=None
            # don't always play nicely together. Retry setting the
            # PRAGMA. I think some PRAGMA statements expect to
            # immediately take an EXCLUSIVE lock on the database. I
            # can't find any documentation for this but without the
            # retry, stress will intermittently fail with multiple
            # processes.

            # 2018-11-05 GrantJ - Avoid setting pragma values that
            # are already set. Pragma settings like auto_vacuum and
            # journal_mode can take a long time or may not work after
            # tables have been created.

            start = time.time()
            while True:
                try:
                    try:
                        ((old_value,),) = sql(
                            'PRAGMA %s' % (pragma)
                        ).fetchall()
                        update = old_value != value
                    except ValueError:
                        update = True
                    if update:
                        sql('PRAGMA %s = %s' % (pragma, value)).fetchall()
                    break
                except sqlite3.OperationalError as exc:
                    if str(exc) != 'database is locked':
                        raise
                    diff = time.time() - start
                    if diff > 60:
                        raise
                    time.sleep(0.001)
        elif key.startswith('disk_'):
            attr = key[5:]
            setattr(self._disk, attr, value)

        setattr(self, key, value)
        return value
