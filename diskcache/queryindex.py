"""Online query index for events stored in a :class:`Cache`.

The index lives in the cache's SQLite database. Building it is incremental:
old values are read and decoded without holding a write transaction, and only
the resulting index rows plus the confirmed progress cursor are written in a
short transaction. Importing processes may continue to use ordinary ``set``,
``add``, and delete operations while a backfill is running.

An event is a cache item whose value carries a collection source and a
business time. Sources are strings or ``None`` (an explicitly missing source),
business times are integer seconds, and event ids are the string cache keys.
"""

import json
import sqlite3
import time
from collections.abc import Mapping
from typing import NamedTuple

NOT_READY = None
ANY_SOURCE = object()
_NOT_AVAILABLE = object()

STATUS_DISABLED = 'disabled'
STATUS_BUILDING = 'building'
STATUS_READY = 'ready'

MISSING_SOURCE = 'missing source'
MISSING_BUSINESS_TIME = 'missing business time'
INVALID_SOURCE = 'invalid source: expected str or None'
INVALID_BUSINESS_TIME = 'invalid business time: expected int'
INVALID_EVENT_ID = 'invalid event id: expected str'
INVALID_VALUE = 'invalid value: expected mapping or event object'

SOURCE_KEYS = (
    'source',
    'src',
    'origin',
    'collection_source',
    'collect_source',
    'source_name',
    '采集来源',
    '来源',
)
BUSINESS_TIME_KEYS = (
    'business_time',
    'businessTime',
    'business_ts',
    'biz_time',
    'biz_ts',
    'event_time',
    'timestamp',
    '业务时间',
    '业务时间戳',
)

META_TABLE = 'CacheQueryIndexMeta'
INDEX_TABLE = 'CacheQueryIndex'
SCHEMA = (
    'CREATE TABLE IF NOT EXISTS %s ('
    ' key TEXT NOT NULL UNIQUE,'
    ' value)' % META_TABLE,
    'CREATE TABLE IF NOT EXISTS %s ('
    ' rowid INTEGER PRIMARY KEY,'
    ' source TEXT,'
    ' business_time INTEGER,'
    ' store_time REAL)' % INDEX_TABLE,
    'CREATE INDEX IF NOT EXISTS CacheQueryIndex_source_time'
    ' ON %s (source, business_time, rowid)' % INDEX_TABLE,
    'CREATE INDEX IF NOT EXISTS CacheQueryIndex_business_time'
    ' ON %s (business_time, rowid)' % INDEX_TABLE,
    'CREATE TRIGGER IF NOT EXISTS CacheQueryIndex_delete'
    ' AFTER DELETE ON Cache FOR EACH ROW BEGIN'
    ' DELETE FROM %s WHERE rowid = OLD.rowid; END' % INDEX_TABLE,
    'CREATE TRIGGER IF NOT EXISTS CacheQueryIndex_update'
    ' AFTER UPDATE OF store_time ON Cache FOR EACH ROW BEGIN'
    ' DELETE FROM %s WHERE rowid = OLD.rowid; END' % INDEX_TABLE,
    'CREATE TRIGGER IF NOT EXISTS CacheQueryIndex_generation_insert'
    ' AFTER INSERT ON Cache FOR EACH ROW BEGIN'
    ' UPDATE %s SET value = value + 1'
    ' WHERE key = "generation"; END' % META_TABLE,
    'CREATE TRIGGER IF NOT EXISTS CacheQueryIndex_generation_delete'
    ' AFTER DELETE ON Cache FOR EACH ROW BEGIN'
    ' UPDATE %s SET value = value + 1'
    ' WHERE key = "generation"; END' % META_TABLE,
    'CREATE TRIGGER IF NOT EXISTS CacheQueryIndex_generation_update'
    ' AFTER UPDATE OF store_time, expire_time, key, raw, mode, filename,'
    ' value ON Cache FOR EACH ROW BEGIN'
    ' UPDATE %s SET value = value + 1'
    ' WHERE key = "generation"; END' % META_TABLE,
)


class QueryIndexIssue(NamedTuple):
    """A record that prevents the query index from being enabled."""

    key: object
    reason: str

    @property
    def event_id(self):
        """Event id associated with the issue."""
        return self.key

    @property
    def field(self):
        """Field name associated with the issue."""
        if 'source' in self.reason:
            return 'source'
        if 'business time' in self.reason or 'business_time' in self.reason:
            return 'business_time'
        if 'event id' in self.reason:
            return 'key'
        return 'value'

    @property
    def code(self):
        """Stable issue code."""
        return self.reason.split(':', 1)[0].replace(' ', '_')

    @property
    def message(self):
        """Human readable issue message."""
        return str(self)

    def __str__(self):
        return '%s: %s' % (self.key, self.reason)


class QueryIndexIssues(list):
    """List of issues which also supports lookup by event id."""

    def __init__(self, issues=()):
        super().__init__()
        self._reasons = {}
        self.extend(issues)

    def append(self, issue):
        """Append an issue and update the event id lookup."""
        if not isinstance(issue, QueryIndexIssue):
            issue = QueryIndexIssue(*issue)
        super().append(issue)
        self._reasons.setdefault(issue.key, issue.reason)

    def extend(self, issues):
        """Extend with `issues` and update the event id lookup."""
        for issue in issues:
            self.append(issue)

    def as_dict(self):
        """Return event id and reason pairs as a dict."""
        return dict(self._reasons)

    def get(self, key, default=None):
        """Return the reason for `key`, or `default`."""
        return self._reasons.get(key, default)

    def items(self):
        """Return event id and reason pairs."""
        return self._reasons.items()

    def keys(self):
        """Return event ids with issues."""
        return self._reasons.keys()

    def values(self):
        """Return issue reasons."""
        return self._reasons.values()

    def __getitem__(self, index):
        if isinstance(index, str):
            return self._reasons[index]
        return super().__getitem__(index)

    def __contains__(self, value):
        if isinstance(value, str):
            return value in self._reasons
        return super().__contains__(value)

    def __eq__(self, other):
        if isinstance(other, Mapping):
            return self.as_dict() == dict(other)
        return super().__eq__(other)

    def __ne__(self, other):
        result = self.__eq__(other)
        return NotImplemented if result is NotImplemented else not result


class QueryIndexError(Exception):
    """Base error for query index operations."""


class QueryIndexNotReady(QueryIndexError):
    """Raised when an operation requires an enabled query index."""


class QueryIndexValidationError(QueryIndexError, ValueError):
    """Raised when records violate the event field contract."""

    def __init__(self, issues):
        self.issues = QueryIndexIssues(issues)
        message = '; '.join(str(issue) for issue in self.issues)
        super().__init__(message or 'query index validation failed')

    @property
    def problems(self):
        """Alias for :attr:`issues`."""
        return self.issues

    @property
    def errors(self):
        """Alias for :attr:`issues`."""
        return self.issues


class QueryIndexValueError(QueryIndexValidationError):
    """Raised when a committed value violates the event field contract."""


def _schema(cache):
    sql = cache._sql_retry
    for statement in SCHEMA:
        sql(statement)
    for key in ('status', 'cursor', 'cursor_time', 'generation'):
        sql(
            'INSERT OR IGNORE INTO %s VALUES (?, ?)' % META_TABLE,
            (key, 0 if key != 'status' else STATUS_DISABLED),
        )


def _meta_get(cache, key, default=None):
    try:
        rows = cache._sql(
            'SELECT value FROM %s WHERE key = ?' % META_TABLE, (key,)
        ).fetchall()
    except Exception:  # pylint: disable=broad-except
        return default
    return rows[0][0] if rows else default


def _meta_set(cache, key, value):
    cache._sql_retry(
        'INSERT OR REPLACE INTO %s VALUES (?, ?)' % META_TABLE, (key, value)
    )


def status(cache):
    """Return query index status for `cache`."""
    value = _meta_get(cache, 'status')
    return value or STATUS_DISABLED


def is_ready(cache):
    """Return ``True`` when the query index is enabled."""
    return status(cache) == STATUS_READY


def _as_mapping(value):
    if isinstance(value, Mapping):
        return value

    if hasattr(value, '_asdict'):
        return value._asdict()

    names = SOURCE_KEYS + BUSINESS_TIME_KEYS
    present = [name for name in names if hasattr(value, name)]
    if present:
        return {name: getattr(value, name) for name in present}

    if isinstance(value, (str, bytes)):
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError):
            return None
        return loaded if isinstance(loaded, Mapping) else None

    try:
        return vars(value)
    except TypeError:
        return None


def _first(mapping, names):
    for name in names:
        if name in mapping:
            return True, mapping[name]
    return False, None


def _is_business_time(value):
    return isinstance(value, int) and not isinstance(value, bool)


def extract_fields(value, key=None):
    """Extract field presence and values from an event value.

    ``ValueError`` is raised when the value does not carry event fields.
    Missing individual fields are reported through the presence flags.
    """
    mapping = _as_mapping(value)

    if mapping is not None:
        has_source, source = _first(mapping, SOURCE_KEYS)
        has_time, business_time = _first(mapping, BUSINESS_TIME_KEYS)
        return has_source, source, has_time, business_time

    if isinstance(value, (tuple, list)):
        if len(value) >= 3 and key is not None and value[0] == key:
            _, source, business_time = value[0], value[1], value[2]
        elif len(value) >= 2:
            source, business_time = value[0], value[1]
        else:
            raise ValueError(INVALID_VALUE)
        return True, source, True, business_time

    raise ValueError(INVALID_VALUE)


def validate_record(key, value):
    """Return issues for `key` and `value`."""
    issues = []

    if not isinstance(key, str):
        issues.append(QueryIndexIssue(key, INVALID_EVENT_ID))

    try:
        fields = extract_fields(value, key)
        has_source, source, has_time, business_time = fields
    except (ValueError, TypeError):
        issues.append(QueryIndexIssue(key, INVALID_VALUE))
        return issues

    if not has_source:
        issues.append(QueryIndexIssue(key, MISSING_SOURCE))
    elif source is not None and not isinstance(source, str):
        issues.append(QueryIndexIssue(key, INVALID_SOURCE))

    if not has_time:
        issues.append(QueryIndexIssue(key, MISSING_BUSINESS_TIME))
    elif not _is_business_time(business_time):
        issues.append(QueryIndexIssue(key, INVALID_BUSINESS_TIME))
    return issues


def record_fields(key, value):
    """Return ``(source, business_time)`` for a valid record, else ``None``."""
    if not isinstance(key, str):
        return None

    try:
        fields = extract_fields(value, key)
        has_source, source, has_time, business_time = fields
    except (ValueError, TypeError):
        return None

    if not has_source or not has_time:
        return None

    if source is not None and not isinstance(source, str):
        return None

    if not _is_business_time(business_time):
        return None

    return source, business_time


def _decode(cache, mode, filename, value):
    try:
        return cache._disk.fetch(mode, filename, value, False)
    except IOError:
        return _NOT_AVAILABLE


def _cursor(cache):
    row = _meta_get(cache, 'cursor', 0)
    cursor_time = _meta_get(cache, 'cursor_time', 0)

    try:
        row = int(row or 0)
    except (TypeError, ValueError):
        row = 0

    try:
        cursor_time = float(cursor_time or 0)
    except (TypeError, ValueError):
        cursor_time = 0

    return cursor_time, row


def _cursor_set(cache, sql, cursor_time, rowid):
    current_time, current_row = _cursor(cache)

    if (cursor_time, rowid) <= (current_time, current_row):
        return

    sql(
        'INSERT OR REPLACE INTO %s VALUES (?, ?)' % META_TABLE,
        ('cursor_time', cursor_time),
    )
    sql(
        'INSERT OR REPLACE INTO %s VALUES (?, ?)' % META_TABLE,
        ('cursor', rowid),
    )


def _index_row(sql, rowid, source, business_time, store_time):
    sql(
        'INSERT OR REPLACE INTO %s'
        ' (rowid, source, business_time, store_time)'
        ' VALUES (?, ?, ?, ?)' % INDEX_TABLE,
        (rowid, source, business_time, store_time),
    )


def _remove_row(sql, rowid):
    sql('DELETE FROM %s WHERE rowid = ?' % INDEX_TABLE, (rowid,))


def prepare_write(cache, key, value):
    """Return ``(status, error)`` for a pending cache write.

    The status is read once so callers can pass it to :func:`index_write`
    without another lookup. The error is ``None`` unless the index is enabled
    and the value violates the event field contract.
    """
    state = status(cache)

    if state != STATUS_READY:
        return state, None

    issues = validate_record(key, value)
    return state, QueryIndexValueError(issues) if issues else None


def write_error(cache, key, value):
    """Return a validation error for a committed write, or ``None``."""
    return prepare_write(cache, key, value)[1]


def check_write(cache, key, value):
    """Validate a write when the index is enabled.

    Raises :exc:`QueryIndexValueError` without modifying the cache when the
    value violates the event contract.
    """
    error = prepare_write(cache, key, value)[1]

    if error is not None:
        raise error


def index_write(cache, sql, db_key, raw, key, value, state=None):
    """Maintain the index after a successful cache write."""
    if state not in (STATUS_BUILDING, STATUS_READY):
        state = status(cache)

    if state not in (STATUS_BUILDING, STATUS_READY):
        return

    fields = record_fields(key, value)

    rows = sql(
        'SELECT rowid, store_time FROM Cache WHERE key = ? AND raw = ?',
        (db_key, raw),
    ).fetchall()

    if not rows:
        return

    ((rowid, store_time),) = rows

    if fields is None:
        _remove_row(sql, rowid)
        return

    source, business_time = fields
    _index_row(sql, rowid, source, business_time, store_time)


class QueryIndex:
    """Online query index manager for a cache.

    The manager is lightweight and holds no database connection of its own.
    Multiple processes may open the same cache directory and resume an
    interrupted backfill from the confirmed cursor.
    """

    def __init__(self, cache, timeout=60, **settings):
        from .core import Cache

        if isinstance(cache, Cache):
            self._cache = cache
            self._owned = False
        else:
            self._cache = Cache(cache, timeout=timeout, **settings)
            self._owned = True

        self._processed = 0

    def __repr__(self):
        return 'QueryIndex(%r, status=%r)' % (
            self._cache.directory,
            self.status,
        )

    @property
    def cache(self):
        """Cache associated with the index."""
        return self._cache

    @property
    def directory(self):
        """Cache directory."""
        return self._cache.directory

    @property
    def status(self):
        """Index status: ``disabled``, ``building`` or ``ready``."""
        return status(self._cache)

    @property
    def ready(self):
        """``True`` when the index may be queried."""
        return self.status == STATUS_READY

    @property
    def enabled(self):
        """``True`` when the index may be queried."""
        return self.ready

    def is_ready(self):
        """Return ``True`` when the index may be queried."""
        return self.ready

    @property
    def cursor(self):
        """Last rowid whose backfill progress was confirmed."""
        return _cursor(self._cache)[1]

    @property
    def progress(self):
        """Confirmed backfill progress as ``(store_time, rowid)``."""
        return _cursor(self._cache)

    @property
    def processed(self):
        """Number of rows processed by the most recent backfill call."""
        return self._processed

    def start(self, **kwargs):
        """Start or resume building the query index.

        Existing records are not scanned here. Call :meth:`backfill` (or
        :meth:`enable`, which performs both) to build the index.
        """
        del kwargs
        cache = self._cache
        _schema(cache)

        if self.status != STATUS_READY:
            _meta_set(cache, 'status', STATUS_BUILDING)

        return self

    begin = start
    build = start

    def backfill(
        self,
        limit=None,
        batch_size=100,
        retry=True,
        on_record=None,
        **kwargs
    ):
        """Build the index incrementally from the confirmed cursor.

        Each batch is read without a write transaction, decoded outside of
        SQLite, and then written in a short transaction. Progress is committed
        with that transaction, so a later process resumes where this one
        stopped.

        :param int limit: maximum number of rows to process (default all)
        :param int batch_size: rows decoded between short transactions
        :param bool retry: retry when the database is temporarily locked
        :param on_record: optional callback invoked after a record is decoded
        :return: number of rows processed
        """
        if 'batch' in kwargs:
            batch_size = kwargs['batch']
        if 'chunk_size' in kwargs:
            batch_size = kwargs['chunk_size']
        if 'callback' in kwargs:
            on_record = kwargs['callback']

        if batch_size is None or batch_size < 1:
            raise ValueError('batch_size must be a positive integer')
        if limit is not None and limit < 0:
            raise ValueError('limit must be non-negative')

        cache = self._cache
        _schema(cache)

        if self.status == STATUS_DISABLED:
            self.start()

        count = 0
        remaining = limit

        while remaining is None or remaining > 0:
            size = batch_size
            if remaining is not None:
                size = min(size, remaining)

            cursor_time, cursor = _cursor(cache)
            select = (
                'SELECT rowid, key, raw, store_time, expire_time,'
                ' mode, filename, value FROM Cache'
                ' WHERE store_time > ? OR (store_time = ? AND rowid > ?)'
                ' ORDER BY store_time, rowid LIMIT ?'
            )
            rows = cache._sql(
                select, (cursor_time, cursor_time, cursor, size)
            ).fetchall()

            if not rows:
                break

            decoded = []
            now = time.time()

            for row in rows:
                (
                    rowid,
                    db_key,
                    raw,
                    store_time,
                    expire_time,
                    mode,
                    filename,
                    value,
                ) = row
                expired = expire_time is not None and expire_time <= now
                fields = None

                if not expired:
                    try:
                        event_id = cache._disk.get(db_key, raw)
                    except Exception:  # pylint: disable=broad-except
                        event_id = db_key

                    try:
                        event = _decode(cache, mode, filename, value)
                    except Exception:  # pylint: disable=broad-except
                        event = None

                    if event is not _NOT_AVAILABLE:
                        fields = record_fields(event_id, event)

                decoded.append((rowid, store_time, expired, fields))

            if on_record is not None:
                for row, item in zip(rows, decoded):
                    on_record(row, item)

            with cache._transact(retry) as (sql, _):
                with_time = time.time()

                for rowid, store_time, _expired, fields in decoded:
                    current = sql(
                        'SELECT store_time, expire_time FROM Cache'
                        ' WHERE rowid = ?',
                        (rowid,),
                    ).fetchall()

                    if not current:
                        # Deleted after the batch was read. The delete
                        # trigger removed any index row.
                        continue

                    current_store_time, current_expire_time = current[0]
                    current_expired = (
                        current_expire_time is not None
                        and current_expire_time <= with_time
                    )

                    if current_store_time != store_time:
                        # Replaced after the batch was read. The write hook
                        # already indexed the replacement.
                        continue

                    existing = sql(
                        'SELECT store_time FROM %s WHERE rowid = ?'
                        % INDEX_TABLE,
                        (rowid,),
                    ).fetchall()

                    if (
                        existing
                        and existing[0][0] == current_store_time
                    ):
                        # A concurrent writer already indexed this exact
                        # version. Do not let an older decoded value win.
                        continue

                    if current_expired or fields is None:
                        _remove_row(sql, rowid)
                    else:
                        source, business_time = fields
                        _index_row(
                            sql,
                            rowid,
                            source,
                            business_time,
                            current_store_time,
                        )

                last_store_time = rows[-1][3]
                _cursor_set(cache, sql, last_store_time, rows[-1][0])

            count += len(rows)
            self._processed = count

            if remaining is not None:
                remaining -= len(rows)

        return count

    rebuild = backfill
    resume = backfill

    def check(self, now=None, batch_size=100, **kwargs):
        """Return issues in the current, unexpired cache records.

        The result only reflects the records present at the time it runs.
        Deleted and expired records are ignored. The index is not enabled.
        """
        if 'chunk_size' in kwargs:
            batch_size = kwargs['chunk_size']

        cache = self._cache
        _schema(cache)
        issues = QueryIndexIssues()
        rowid = 0
        current_time = time.time() if now is None else now

        while True:
            select = (
                'SELECT rowid, key, raw, expire_time, mode, filename, value'
                ' FROM Cache WHERE rowid > ? ORDER BY rowid LIMIT ?'
            )
            rows = cache._sql(select, (rowid, batch_size)).fetchall()

            if not rows:
                break

            for row in rows:
                rowid = row[0]

                if row[3] is not None and row[3] <= current_time:
                    continue

                try:
                    event_id = cache._disk.get(row[1], row[2])
                except Exception:  # pylint: disable=broad-except
                    event_id = row[1]

                try:
                    event = cache._disk.fetch(
                        row[4], row[5], row[6], False
                    )
                except IOError:
                    # Deleted after the batch was read.
                    continue
                except Exception:  # pylint: disable=broad-except
                    issues.append(QueryIndexIssue(event_id, INVALID_VALUE))
                    continue

                issues.extend(validate_record(event_id, event))

            rowid = rows[-1][0]

        issues.sort(key=lambda issue: (str(issue.key), issue.reason))
        return issues

    validate = check
    inspect = check

    def enable(self, backfill=True, attempts=20, **kwargs):
        """Enable the query index.

        When `backfill` is true, remaining records are indexed before
        validation. When any current record is invalid, the status remains
        ``building`` and :exc:`QueryIndexValidationError` is raised with the
        offending event ids and reasons.

        Enabling is confirmed against a database generation counter. If an
        importing process commits a change while records are being validated,
        validation is repeated so the result always reflects current records.
        ``attempts`` bounds that repetition; :exc:`QueryIndexNotReady` is
        raised when concurrent writes prevent confirmation.
        """
        if self.ready:
            return True

        self.start()

        if backfill:
            self.backfill(**kwargs)

        cache = self._cache

        for _ in range(attempts):
            generation = _meta_get(cache, 'generation', 0)
            issues = self.check()

            with cache._transact(True) as (sql, _):
                current = sql(
                    'SELECT value FROM %s WHERE key = "generation"'
                    % META_TABLE
                ).fetchall()
                current = current[0][0] if current else 0

                if current != generation:
                    continue

                if issues:
                    raise QueryIndexValidationError(issues)

                sql(
                    'UPDATE %s SET value = ? WHERE key = "status"'
                    % META_TABLE,
                    (STATUS_READY,),
                )
                return True

        raise QueryIndexNotReady(
            'concurrent writes prevented confirming the query index'
        )

    finish = enable
    complete = enable
    finalize = enable
    activate = enable

    def require_ready(self):
        """Raise :exc:`QueryIndexNotReady` unless the index is enabled."""
        if not self.ready:
            raise QueryIndexNotReady(
                'query index is not ready; current status is %r' % self.status
            )
        return self._cache

    def try_enable(self, **kwargs):
        """Enable the index and return issues instead of raising."""
        try:
            self.enable(**kwargs)
        except QueryIndexValidationError as error:
            return error.issues
        return QueryIndexIssues()

    def query(
        self,
        source=ANY_SOURCE,
        start=None,
        end=None,
        start_time=None,
        end_time=None,
        with_values=False,
        retry=False,
        **kwargs
    ):
        """Query event ids by collection source and business time.

        The business time range is left-closed and right-open. Results are
        ordered by business time and then event id, both ascending. Expired
        items are not returned even when they have not yet been culled.

        Before the index is enabled, ``NOT_READY`` (``None``) is returned.
        """
        if start_time is not None:
            start = start_time
        if end_time is not None:
            end = end_time
        if 'business_time_start' in kwargs:
            start = kwargs['business_time_start']
        if 'business_time_end' in kwargs:
            end = kwargs['business_time_end']
        if 'start_business_time' in kwargs:
            start = kwargs['start_business_time']
        if 'end_business_time' in kwargs:
            end = kwargs['end_business_time']

        # Accept query(start, end) and query(start, end, source) too.
        if isinstance(source, int) and isinstance(start, int) and end is None:
            source, start, end = ANY_SOURCE, source, start
        elif (
            isinstance(source, int)
            and isinstance(start, int)
            and isinstance(end, (str, type(None)))
        ):
            source, start, end = end, source, start

        if start is None or end is None:
            raise TypeError('query requires start and end business times')
        if not _is_business_time(start) or not _is_business_time(end):
            raise TypeError('business times must be integers')
        if source is not ANY_SOURCE:
            if source is not None and not isinstance(source, str):
                raise TypeError('source must be a string or None')

        while True:
            try:
                return self._query(source, start, end, with_values, retry)
            except sqlite3.OperationalError:
                if not retry:
                    raise

    def _query(self, source, start, end, with_values, retry):
        if not self.ready:
            return NOT_READY

        now = time.time()
        where = [
            'i.store_time = c.store_time',
            'i.business_time >= ?',
            'i.business_time < ?',
            '(c.expire_time IS NULL OR c.expire_time > ?)',
        ]
        args = [start, end, now]

        if source is None:
            where.append('i.source IS NULL')
        elif source is not ANY_SOURCE:
            where.append('i.source = ?')
            args.append(source)

        select = (
            'SELECT c.key, c.raw, i.business_time FROM %s AS i'
            ' JOIN Cache AS c ON c.rowid = i.rowid WHERE %s'
            % (INDEX_TABLE, ' AND '.join(where))
        )
        rows = self._cache._sql(select, tuple(args)).fetchall()
        result = []

        for key, raw, business_time in rows:
            result.append(
                (business_time, self._cache._disk.get(key, raw))
            )

        result.sort(key=lambda item: (item[0], item[1]))

        if with_values:
            return [
                (event_id, self._cache.get(event_id, retry=retry))
                for _, event_id in result
            ]

        return [event_id for _, event_id in result]

    def __call__(self, *args, **kwargs):
        return self.query(*args, **kwargs)

    def query_items(self, *args, **kwargs):
        """Query returning ``(event_id, value)`` pairs."""
        kwargs['with_values'] = True
        return self.query(*args, **kwargs)

    def reset(self):
        """Remove the index and return to the disabled state."""
        sql = self._cache._sql_retry
        for name in (
            'CacheQueryIndex_delete',
            'CacheQueryIndex_update',
            'CacheQueryIndex_generation_insert',
            'CacheQueryIndex_generation_delete',
            'CacheQueryIndex_generation_update',
        ):
            sql('DROP TRIGGER IF EXISTS %s' % name)
        sql('DROP INDEX IF EXISTS CacheQueryIndex_source_time')
        sql('DROP INDEX IF EXISTS CacheQueryIndex_business_time')
        sql('DROP TABLE IF EXISTS %s' % INDEX_TABLE)
        sql('DELETE FROM %s' % META_TABLE)

    drop = reset
    disable = reset

    def close(self):
        """Close the cache when this manager owns it."""
        if self._owned:
            self._cache.close()


EventIndex = QueryIndex
SourceTimeIndex = QueryIndex


def enable_query_index(cache, **kwargs):
    """Enable the query index on `cache`."""
    return QueryIndex(cache).enable(**kwargs)


def backfill_query_index(cache, **kwargs):
    """Backfill the query index on `cache`."""
    return QueryIndex(cache).backfill(**kwargs)


def check_query_index(cache, **kwargs):
    """Check event fields on `cache`."""
    return QueryIndex(cache).check(**kwargs)


def query_index(cache, *args, **kwargs):
    """Query `cache` through its query index."""
    return QueryIndex(cache).query(*args, **kwargs)
