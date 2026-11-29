"""Reassemble row batches from column-paginated message streams.

Some upstream channels deliver a batch of rows (say, the SKU, price,
and in-warehouse flag of every line in a supplier shipment) as
independent *column pages*, all interleaved on a single forward-only
message stream. The :class:`Unbatch` specifier type reassembles those
pages back into rows, yielding them in their original row order, one
at a time, each paired with a picklable :class:`Checkpoint` which can
later resume the stream, even from another process.

The message stream is expected to carry three kinds of messages, each
tagged with an upstream resume *cursor*:

* a single **header**, giving the batch id, the total row count, and
  the currency shared by the whole batch
* **data pages**, giving a column name, a starting row number, and
  consecutive values. Pages of one column may arrive out of order and
  may re-report (correct) earlier values; the last report before the
  column seals wins.
* **seals**, giving a column name and a row number, finalizing all
  positions of that column below that row number.

A row is delivered once all columns are sealed past it, in original
row order. Rows whose flag column is falsy are finalized but not
delivered. Field locations on the messages are specified with glom's
usual path strings, so plain dicts and supplier objects registered
with :class:`Glommer` (for ``get``/``iterate``) both work as targets.
"""

from collections import deque

from .core import glom, Path, TargetRegistry, GlomError, bbrepr, format_invocation

# message kinds understood by Unbatch
HEADER = 'header'
PAGE = 'page'
SEAL = 'seal'

_KINDS = (HEADER, PAGE, SEAL)


class UnbatchError(GlomError):
    """Raised when a message stream violates the batch protocol, e.g.
    when a data page crosses a seal or window boundary.

    Carries structured context about the violation:

    .. attribute:: batch

       The id of the batch being processed (``None`` if the violation
       occurred before the batch header).

    .. attribute:: cursor

       The resume cursor of the offending message (or of the last
       consumed message, for end-of-stream violations).

    .. attribute:: column

       The name of the column involved, if any.

    .. attribute:: row

       The first violating row number, if any.
    """
    def __init__(self, reason, batch=None, cursor=None, column=None, row=None):
        self.reason = reason
        self.batch = batch
        self.cursor = cursor
        self.column = column
        self.row = row
        details = []
        if batch is not None:
            details.append('batch=%r' % (batch,))
        if cursor is not None:
            details.append('cursor=%r' % (cursor,))
        if column is not None:
            details.append('column=%r' % (column,))
        if row is not None:
            details.append('row=%r' % (row,))
        message = reason if not details else '%s (%s)' % (reason, ', '.join(details))
        super().__init__(message)
        return

    def __repr__(self):
        cn = self.__class__.__name__
        return '%s(%r, batch=%r, cursor=%r, column=%r, row=%r)' % (
            cn, self.reason, self.batch, self.cursor, self.column, self.row)


class Checkpoint:
    """A savable snapshot of an :class:`Unbatch` row stream.

    Checkpoints are yielded alongside every row. They are plain data
    objects -- safe to :mod:`pickle` and reload in another process --
    and their size grows with the configured window, not with the
    length of the batch. To resume, pass the last confirmed checkpoint
    to :meth:`Unbatch.resume` and glom it over a message stream
    reopened from :attr:`cursor`.

    .. attribute:: batch

       The batch id from the batch header.

    .. attribute:: total

       The total row count from the batch header.

    .. attribute:: currency

       The currency shared by the whole batch.

    .. attribute:: cursor

       The resume cursor of the last consumed message; a new upstream
       stream opened after this cursor continues the batch.

    .. attribute:: base

       The earliest not-yet-processed row number. Rows below this have
       been delivered (or skipped) and will not be delivered again.
    """
    def __init__(self, columns, batch, total, currency, cursor, base,
                 sealed, values, pending):
        self.columns = tuple(columns)
        self.batch = batch
        self.total = total
        self.currency = currency
        self.cursor = cursor
        self.base = base
        # per-column seal positions: rows below are finalized
        self.sealed = dict(sealed)
        # per-column reported values, pruned to the active window
        self.values = {col: dict(vals) for col, vals in values.items()}
        # finalized, warehoused rows not yet delivered
        self.pending = list(pending)
        return

    @property
    def next_row(self):
        "The original row number of the next row to be delivered (or skipped)."
        return self.base

    def __eq__(self, other):
        if not isinstance(other, Checkpoint):
            return NotImplemented
        return self.__dict__ == other.__dict__

    def __ne__(self, other):
        eq = self.__eq__(other)
        return eq if eq is NotImplemented else not eq

    def __repr__(self):
        cn = self.__class__.__name__
        return ('%s(batch=%r, total=%r, cursor=%r, base=%r, pending=%r)'
                % (cn, self.batch, self.total, self.cursor, self.base, len(self.pending)))


class _State:
    """Mutable reassembly state, internal to a single Unbatch run."""
    def __init__(self):
        self.batch = None
        self.total = None
        self.currency = None
        self.cursor = None
        self.base = 0
        self.sealed = {}
        self.values = {}
        self.pending = deque()
        return

    @classmethod
    def from_checkpoint(cls, checkpoint, columns):
        state = cls()
        state.batch = checkpoint.batch
        state.total = checkpoint.total
        state.currency = checkpoint.currency
        state.cursor = checkpoint.cursor
        state.base = checkpoint.base
        state.sealed = dict(checkpoint.sealed)
        state.values = {col: dict(checkpoint.values.get(col, ())) for col in columns}
        for col in columns:
            state.sealed.setdefault(col, 0)
        state.pending = deque(checkpoint.pending)
        return state


class Unbatch:
    """A specifier type which reassembles rows from a stream of
    column-paginated batch messages.

    Applying an ``Unbatch`` spec to a message stream returns an
    iterator of ``(row, checkpoint)`` pairs, in original row order.
    Each *row* is a dict carrying the original row number under
    ``'row'``, the batch currency under ``'currency'``, and one key
    per column. Values of *optional* columns are omitted when
    unreported, and kept as ``None`` when explicitly reported null.

    >>> spec = Unbatch(('sku', 'price', 'in_stock'), window=4,
    ...                flag='in_stock', optional=('price',))
    >>> messages = [
    ...     {'kind': 'header', 'cursor': 0, 'batch': 'B1', 'total': 2, 'currency': 'USD'},
    ...     {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 0, 'values': ['A', 'B']},
    ...     {'kind': 'page', 'cursor': 2, 'column': 'in_stock', 'start': 0, 'values': [1, 1]},
    ...     {'kind': 'seal', 'cursor': 3, 'column': 'sku', 'sealed': 2},
    ...     {'kind': 'seal', 'cursor': 4, 'column': 'in_stock', 'sealed': 2},
    ...     {'kind': 'seal', 'cursor': 5, 'column': 'price', 'sealed': 2},
    ... ]
    >>> rows = glom(messages, spec)
    >>> row, checkpoint = next(rows)
    >>> row
    {'row': 0, 'currency': 'USD', 'sku': 'A', 'in_stock': 1}

    The *checkpoint* can be persisted (it pickles) and later resumed
    in another process over a stream reopened from its cursor:

    >>> resumed = glom(new_messages, spec.resume(checkpoint))  # doctest: +SKIP

    As long as finalized rows are still waiting to be delivered,
    pulling the next row never reads from the message stream.

    Args:
       columns (tuple): Names of the batch columns, in row order.
       window (int): Max number of rows a data page may span ahead of
          the earliest unprocessed row.
       flag (str): Name of the boolean column marking rows for
          delivery; rows with a falsy flag are finalized but skipped.
          Defaults to ``None``, delivering every row.
       optional (tuple): Names of columns which may go unreported;
          missing values are omitted from the row instead of raising.
       cursor, kind, batch, total, currency, column, start, values, sealed:
          glom path strings locating each field on the messages.
    """
    def __init__(self, columns, window, flag=None, optional=(),
                 cursor='cursor', kind='kind', batch='batch', total='total',
                 currency='currency', column='column', start='start',
                 values='values', sealed='sealed', _checkpoint=None):
        columns = tuple(columns)
        if not columns:
            raise ValueError('expected at least one column, got: %r' % (columns,))
        if not isinstance(window, int) or window < 1:
            raise ValueError('expected window to be a positive int, got: %r' % (window,))
        optional = tuple(optional)
        unknown = [col for col in optional if col not in columns]
        if unknown:
            raise ValueError('optional columns not present in columns: %r' % (unknown,))
        if flag is not None and flag not in columns:
            raise ValueError('flag column %r not present in columns: %r' % (flag, columns))
        self.columns = columns
        self.window = window
        self.flag = flag
        self.optional = optional
        self.cursor_path = cursor
        self.kind_path = kind
        self.batch_path = batch
        self.total_path = total
        self.currency_path = currency
        self.column_path = column
        self.start_path = start
        self.values_path = values
        self.sealed_path = sealed
        self._checkpoint = _checkpoint
        return

    def resume(self, checkpoint):
        """Return a new spec which continues this batch from
        *checkpoint*, a :class:`Checkpoint` previously yielded by this
        spec (and possibly reloaded from storage in another process).

        Glom the returned spec over a message stream reopened from
        ``checkpoint.cursor`` to pick up right where the last
        confirmed row left off.
        """
        if not isinstance(checkpoint, Checkpoint):
            raise TypeError('expected a Checkpoint, got: %r' % (checkpoint,))
        if checkpoint.columns != self.columns:
            raise ValueError('checkpoint columns %r do not match spec columns %r'
                             % (checkpoint.columns, self.columns))
        return type(self)(self.columns, self.window, flag=self.flag, optional=self.optional,
                          cursor=self.cursor_path, kind=self.kind_path,
                          batch=self.batch_path, total=self.total_path,
                          currency=self.currency_path, column=self.column_path,
                          start=self.start_path, values=self.values_path,
                          sealed=self.sealed_path, _checkpoint=checkpoint)

    def glomit(self, target, scope):
        if self._checkpoint is None:
            state = _State()
        else:
            state = _State.from_checkpoint(self._checkpoint, self.columns)
        return self._row_stream(target, scope, state)

    def _row_stream(self, target, scope, state):
        iterate = scope[TargetRegistry].get_handler('iterate', target, path=scope[Path])
        try:
            source = iter(iterate(target))
        except Exception as e:
            raise TypeError('failed to iterate on instance of type %r at %r (got %r)'
                            % (target.__class__.__name__, Path(*scope[Path]), e))
        exhausted = False
        while True:
            while state.pending:
                row = state.pending.popleft()
                yield row, self._snapshot(state)
            if state.batch is not None:
                self._materialize(state)
                if state.pending:
                    continue
                if state.base >= state.total:
                    return
            if exhausted:
                column = None
                for col in self.columns:
                    if state.sealed.get(col, 0) < state.total:
                        column = col
                        break
                raise UnbatchError('message stream ended before all columns'
                                   ' were sealed to the batch end',
                                   batch=state.batch, cursor=state.cursor,
                                   column=column,
                                   row=None if column is None else state.sealed[column])
            try:
                message = next(source)
            except StopIteration:
                exhausted = True
                continue
            self._process(message, state, scope)

    def _snapshot(self, state):
        return Checkpoint(self.columns, state.batch, state.total, state.currency,
                          state.cursor, state.base, state.sealed, state.values,
                          state.pending)

    def _process(self, message, state, scope):
        get = lambda path: scope[glom](message, path, scope)
        cursor = get(self.cursor_path)
        kind = get(self.kind_path)
        if kind == HEADER:
            if state.batch is not None:
                raise UnbatchError('unexpected batch header',
                                   batch=state.batch, cursor=cursor)
            total = get(self.total_path)
            if not isinstance(total, int) or total < 0:
                raise UnbatchError('expected total to be a non-negative int, got: %r' % (total,),
                                   cursor=cursor)
            state.batch = get(self.batch_path)
            state.total = total
            state.currency = get(self.currency_path)
            state.sealed = {col: 0 for col in self.columns}
            state.values = {col: {} for col in self.columns}
        elif state.batch is None:
            raise UnbatchError('expected batch header, got %r message' % (kind,),
                               cursor=cursor)
        elif kind == PAGE:
            self._apply_page(state, get(self.column_path), get(self.start_path),
                             get(self.values_path), cursor)
        elif kind == SEAL:
            self._apply_seal(state, get(self.column_path), get(self.sealed_path), cursor)
        else:
            raise UnbatchError('expected message kind to be one of %r, got: %r' % (_KINDS, kind),
                               batch=state.batch, cursor=cursor)
        state.cursor = cursor
        return

    def _apply_page(self, state, column, start, values, cursor):
        if column not in state.sealed:
            raise UnbatchError('page for unknown column',
                               batch=state.batch, cursor=cursor, column=column, row=start)
        if not isinstance(start, int):
            raise UnbatchError('expected page start to be an int, got: %r' % (start,),
                               batch=state.batch, cursor=cursor, column=column)
        values = list(values)
        if not values:
            return
        sealed = state.sealed[column]
        if start < sealed:
            raise UnbatchError('page crosses sealed boundary; sealed rows cannot be re-reported',
                               batch=state.batch, cursor=cursor, column=column, row=start)
        upper = min(state.base + self.window, state.total)
        if start + len(values) > upper:
            raise UnbatchError('page crosses window boundary',
                               batch=state.batch, cursor=cursor, column=column,
                               row=max(start, upper))
        col_values = state.values[column]
        for offset, value in enumerate(values):
            col_values[start + offset] = value
        return

    def _apply_seal(self, state, column, sealed, cursor):
        if column not in state.sealed:
            raise UnbatchError('seal for unknown column',
                               batch=state.batch, cursor=cursor, column=column)
        if not isinstance(sealed, int) or sealed < 0:
            raise UnbatchError('expected seal to be a non-negative int, got: %r' % (sealed,),
                               batch=state.batch, cursor=cursor, column=column)
        if sealed > state.total:
            raise UnbatchError('seal beyond batch end',
                               batch=state.batch, cursor=cursor, column=column, row=sealed)
        if sealed <= state.sealed[column]:
            return  # regressive or duplicate seal, nothing changes
        state.sealed[column] = sealed
        return

    def _materialize(self, state):
        # Rows are materialized one at a time, so every finalized row
        # is delivered (with its Checkpoint) before a problem with a
        # later row is reported, and so the pending queue -- and every
        # Checkpoint -- stays bounded by the window, not the batch.
        while state.base < state.total and not state.pending:
            row_no = state.base
            for col in self.columns:
                if state.sealed[col] <= row_no:
                    return  # earliest unprocessed row not finalized yet
            row = {'row': row_no, 'currency': state.currency}
            for col in self.columns:
                if row_no in state.values[col]:
                    row[col] = state.values[col][row_no]
                elif col in self.optional:
                    pass  # unreported optional value, omitted from the row
                else:
                    raise UnbatchError('missing value for required column',
                                       batch=state.batch, cursor=state.cursor,
                                       column=col, row=row_no)
            if self.flag is None or row.get(self.flag):
                state.pending.append(row)
            state.base += 1
            for col in self.columns:
                state.values[col].pop(row_no, None)
        return

    def __repr__(self):
        kwargs = {'window': self.window}
        if self.flag is not None:
            kwargs['flag'] = self.flag
        if self.optional:
            kwargs['optional'] = self.optional
        if self._checkpoint is not None:
            kwargs['resume'] = self._checkpoint
        return format_invocation(self.__class__.__name__, (self.columns,), kwargs, repr=bbrepr)
