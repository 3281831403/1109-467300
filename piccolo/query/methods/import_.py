"""
SQLite only, set based import behind :meth:`Insert.import_raw`.

Unlike a normal row instance insert, this entry point accepts raw field
mappings carrying a source line number (arrival order) and a revision number.
It folds repeated corrections to the same inventory key into a single row,
classifies each source record (insert, update, late, duplicate or conflict)
and returns one receipt per record, optionally mirroring the outcome into an
audit table.

Writes are batched to stay below SQLite's host parameter limit, never pull the
whole inventory table into Python, and - when the caller already has a
transaction open - run inside a savepoint so a failed batch rolls back without
touching the caller's earlier writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional, Sequence, Union

from piccolo.columns.base import Column
from piccolo.columns.defaults.base import Default
from piccolo.utils.sql_values import convert_to_sql_value

if TYPE_CHECKING:  # pragma: no cover
    from piccolo.engine.sqlite import SQLiteEngine, SQLiteTransaction
    from piccolo.query.methods.insert import Insert
    from piccolo.table import Table


# Older SQLite builds cap the number of host parameters per statement at
# 999. Stay below that so the same batching works everywhere.
SQLITE_PARAMETER_LIMIT = 900

# How many key values to bind into a single ``WHERE ... IN (...)`` snapshot.
SNAPSHOT_CHUNK_SIZE = 400

# Keep individual write statements reasonably small.
MAX_FLUSH_SIZE = 500


class ImportStatus(str, Enum):
    """
    The outcome of processing a single source record.
    """

    inserted = "inserted"
    updated = "updated"
    late = "late"
    duplicate = "duplicate"
    conflict = "conflict"


@dataclass
class ImportColumnMapping:
    """
    Describes how the raw fields map onto the inventory table.

    :param key_column:
        Identifies a stored item (for example a warehouse + product number).
        Records sharing this key are revisions of the same inventory row.
    :param revision_column:
        Holds the monotonically increasing revision number.
    :param source_line_column:
        The raw field carrying the source line number (arrival order). This is
        only read from the source mapping and written to the audit table, so
        it need not exist as a column on the inventory table.
    :param business_columns:
        Every business column a correction is allowed to overwrite. Only
        columns explicitly present on a source record are overwritten.
    :param quantity_column:
        Optional convenience alias, also treated as a business column.
    :param source_column:
        Optional convenience alias, also treated as a business column.

    """

    key_column: Union[Column, str]
    revision_column: Union[Column, str]
    source_line_column: Union[Column, str]
    business_columns: Sequence[Union[Column, str]] = field(
        default_factory=list
    )
    quantity_column: Optional[Union[Column, str]] = None
    source_column: Optional[Union[Column, str]] = None

    def resolve(self, table: type[Table]) -> "_ResolvedMapping":
        def as_column(value: Union[Column, str]) -> Column:
            return (
                value
                if isinstance(value, Column)
                else table._meta.get_column_by_name(value)
            )

        def field_name(value: Union[Column, str]) -> str:
            return value._meta.name if isinstance(value, Column) else value

        def add_unique(target: list[Column], candidate: Column) -> None:
            # ``Column.__eq__`` returns a ``Where`` clause, so identity must be
            # used when de-duplicating rather than ``in`` / ``==``.
            if not any(candidate is column for column in target):
                target.append(candidate)

        business: list[Column] = []
        for value in self.business_columns:
            add_unique(business, as_column(value))

        for extra in (self.quantity_column, self.source_column):
            if extra is not None:
                add_unique(business, as_column(extra))

        return _ResolvedMapping(
            key=as_column(self.key_column),
            revision=as_column(self.revision_column),
            source_line_field=field_name(self.source_line_column),
            business=business,
            quantity=(
                as_column(self.quantity_column)
                if self.quantity_column is not None
                else None
            ),
            source=(
                as_column(self.source_column)
                if self.source_column is not None
                else None
            ),
        )


@dataclass
class _ResolvedMapping:
    key: Column
    revision: Column
    source_line_field: str
    business: list[Column]
    quantity: Optional[Column]
    source: Optional[Column]


@dataclass
class ImportAuditTable:
    """
    Optional table which receives one row per processed source record. Only
    the mapped columns are written, so every column except ``table`` is
    optional.
    """

    table: type[Table]
    source_line_column: Optional[Union[Column, str]] = None
    primary_key_column: Optional[Union[Column, str]] = None
    status_column: Optional[Union[Column, str]] = None
    conflict_fields_column: Optional[Union[Column, str]] = None
    revision_column: Optional[Union[Column, str]] = None
    quantity_column: Optional[Union[Column, str]] = None
    source_column: Optional[Union[Column, str]] = None

    def resolve(self) -> "_ResolvedAudit":
        def as_column(value: Optional[Union[Column, str]]) -> Optional[Column]:
            if value is None:
                return None
            return (
                value
                if isinstance(value, Column)
                else self.table._meta.get_column_by_name(value)
            )

        return _ResolvedAudit(
            table=self.table,
            source_line=as_column(self.source_line_column),
            primary_key=as_column(self.primary_key_column),
            status=as_column(self.status_column),
            conflict_fields=as_column(self.conflict_fields_column),
            revision=as_column(self.revision_column),
            quantity=as_column(self.quantity_column),
            source=as_column(self.source_column),
        )


@dataclass
class _ResolvedAudit:
    table: type[Table]
    source_line: Optional[Column]
    primary_key: Optional[Column]
    status: Optional[Column]
    conflict_fields: Optional[Column]
    revision: Optional[Column]
    quantity: Optional[Column]
    source: Optional[Column]


@dataclass
class ImportReceipt:
    """
    The processing result for a single source record.

    :param source_line:
        The source line number supplied with the record.
    :param primary_key:
        The primary key of the inventory row the record relates to.
    :param status:
        One of :class:`ImportStatus`.
    :param revision:
        The revision number on the inventory row after processing.
    :param quantity:
        The quantity on the inventory row after processing.
    :param source:
        The source on the inventory row after processing.
    :param conflict_fields:
        The business columns which disagreed for a ``conflict`` receipt.

    """

    source_line: Any
    primary_key: Any
    status: ImportStatus
    revision: Any
    quantity: Any
    source: Any
    conflict_fields: list[str] = field(default_factory=list)


@dataclass
class _NormalizedRow:
    source_line: Any
    revision: Any
    key: Any
    provided: dict[Column, Any]


@dataclass
class ImportConfig:
    rows: Sequence[dict[str, Any]]
    mapping: "ImportColumnMapping"
    audit_table: Optional["ImportAuditTable"]


@dataclass
class _Intent:
    row: _NormalizedRow
    receipt: ImportReceipt


def _python_default(column: Column) -> Any:
    """
    Materialise a column's table defined default as a Python value.
    """
    value = column.get_default_value()
    if isinstance(value, Default):
        value = value.python()
    return value


def _quote(column: Column) -> str:
    return f'"{column._meta.db_column_name}"'


async def _execute(connection, sql: str, args: list[Any]) -> list[dict]:
    async with connection.execute(sql, args) as cursor:
        return await cursor.fetchall()


async def _snapshot(
    table: type[Table],
    columns: list[Column],
    key_column: Column,
    keys: list[Any],
) -> dict[Any, dict[str, Any]]:
    """
    Load the current inventory rows for every key referenced by the batch via
    chunked ``IN`` lookups, rather than pulling the whole table into Python.
    """
    stash: dict[Any, dict[str, Any]] = {}
    key_name = key_column._meta.db_column_name

    for start in range(0, len(keys), SNAPSHOT_CHUNK_SIZE):
        chunk = keys[start : start + SNAPSHOT_CHUNK_SIZE]  # noqa: E203
        response = await (
            table.select(*columns).where(key_column.is_in(chunk)).run()
        )
        for row in response:
            stash[row[key_name]] = row

    return stash


def _normalize(
    rows: Sequence[dict[str, Any]], mapping: _ResolvedMapping
) -> list[_NormalizedRow]:
    key_name = mapping.key._meta.name
    revision_name = mapping.revision._meta.name
    line_name = mapping.source_line_field
    business_names = {column._meta.name for column in mapping.business}
    allowed = {line_name, key_name, revision_name, *business_names}

    normalized: list[_NormalizedRow] = []
    for row in rows:
        if line_name not in row:
            raise ValueError(
                f"Source record is missing '{line_name}' (source line)."
            )
        if key_name not in row:
            raise ValueError(
                f"Source record is missing '{key_name}' (key column)."
            )
        if revision_name not in row:
            raise ValueError(
                f"Source record is missing '{revision_name}' (revision)."
            )

        unknown = set(row).difference(allowed)
        if unknown:
            raise ValueError(
                "Source record contains unrecognised columns - "
                f"{sorted(unknown)}."
            )

        provided = {
            column: row[column._meta.name]
            for column in mapping.business
            if column._meta.name in row
        }

        normalized.append(
            _NormalizedRow(
                source_line=row[line_name],
                revision=row[revision_name],
                key=row[key_name],
                provided=provided,
            )
        )

    return normalized


def _receipt_value(
    column: Optional[Column],
    row: _NormalizedRow,
    existing: Optional[dict[str, Any]],
    status: ImportStatus,
) -> Any:
    if column is None:
        return None
    if status is ImportStatus.inserted:
        if column in row.provided:
            return row.provided[column]
        return _python_default(column)
    if status is ImportStatus.updated:
        if column in row.provided:
            return row.provided[column]
        assert existing is not None
        return existing.get(column._meta.db_column_name)
    assert existing is not None
    return existing.get(column._meta.db_column_name)


class _BatchWriter:
    def __init__(
        self,
        table: type[Table],
        mapping: _ResolvedMapping,
        audit: Optional[_ResolvedAudit],
        stash: dict[Any, dict[str, Any]],
        connection,
    ):
        self.table = table
        self.mapping = mapping
        self.audit = audit
        self.stash = stash
        self.connection = connection

        self.pk = table._meta.primary_key
        self.insert_columns = self._build_insert_columns()
        self.insert_cap = max(
            1, SQLITE_PARAMETER_LIMIT // len(self.insert_columns)
        )

        set_count = 1 + len(mapping.business)
        # CASE binds two params per row per set column, plus one key per row
        # for the final ``IN`` clause.
        self.update_cap = max(1, SQLITE_PARAMETER_LIMIT // (2 * set_count + 1))

        self.audit_width = self._audit_width()
        self.audit_cap = (
            SQLITE_PARAMETER_LIMIT
            if audit is None or self.audit_width == 0
            else max(1, SQLITE_PARAMETER_LIMIT // self.audit_width)
        )

        self.flush_cap = min(
            MAX_FLUSH_SIZE,
            self.insert_cap,
            self.update_cap,
            self.audit_cap,
        )

        # Every receipt keyed by inventory key, so a primary key assigned by a
        # batched insert can be backfilled onto later (or earlier) receipts.
        self.receipts_by_key: dict[Any, list[ImportReceipt]] = {}

    def register_receipt(self, key: Any, receipt: ImportReceipt) -> None:
        self.receipts_by_key.setdefault(key, []).append(receipt)

    def _audit_width(self) -> int:
        if self.audit is None:
            return 0
        return len(
            [
                column
                for column in (
                    self.audit.source_line,
                    self.audit.primary_key,
                    self.audit.status,
                    self.audit.conflict_fields,
                    self.audit.revision,
                    self.audit.quantity,
                    self.audit.source,
                )
                if column is not None
            ]
        )

    @property
    def _table_name(self) -> str:
        return self.table._meta.get_formatted_tablename()

    def _build_insert_columns(self) -> list[Column]:
        columns = [self.pk]
        for column in [
            self.mapping.key,
            self.mapping.revision,
            *self.mapping.business,
        ]:
            if not any(column is existing for existing in columns):
                columns.append(column)
        return columns

    async def insert_rows(self, intents: list[_Intent]) -> None:
        if not intents:
            return

        width = len(self.insert_columns)
        row_sql = f"({','.join(['?'] * width)})"
        columns_sql = ",".join(
            _quote(column) for column in self.insert_columns
        )
        pk_name = self.pk._meta.db_column_name

        for start in range(0, len(intents), self.insert_cap):
            group = intents[start : start + self.insert_cap]  # noqa: E203
            values_sql = ",".join(row_sql for _ in group)
            args: list[Any] = []
            for intent in group:
                values = self._new_row_values(intent.row)
                args.extend(
                    convert_to_sql_value(value=values[column], column=column)
                    for column in self.insert_columns
                )

            sql = (
                f"INSERT INTO {self._table_name} ({columns_sql}) "
                f"VALUES {values_sql} RETURNING {_quote(self.pk)}"
            )
            returned = await _execute(self.connection, sql, args)

            for intent, result in zip(group, returned):
                primary_key = result[pk_name]
                intent.receipt.primary_key = primary_key
                self.stash[intent.row.key][pk_name] = primary_key
                # Backfill every receipt for this key, including ones already
                # emitted (duplicates / conflicts) before the flush.
                for receipt in self.receipts_by_key.get(intent.row.key, []):
                    receipt.primary_key = primary_key

    def _new_row_values(self, row: _NormalizedRow) -> dict[Column, Any]:
        values: dict[Column, Any] = {
            self.pk: None,
            self.mapping.key: row.key,
        }
        values[self.mapping.revision] = row.revision
        for column in self.mapping.business:
            if column in row.provided:
                values[column] = row.provided[column]
            else:
                values[column] = _python_default(column)
        return values

    async def update_rows(self, intents: list[_Intent]) -> None:
        if not intents:
            return

        business = self.mapping.business
        revision = self.mapping.revision

        # One target per distinct inventory row. Several source lines can
        # update the same row, and the in-memory stash already holds the
        # final value after every update, so we persist that state directly
        # rather than layering multiple CASE branches for the same key.
        targets: dict[Any, dict[Column, Any]] = {}
        for intent in intents:
            key = intent.row.key
            if key in targets:
                continue
            stash_row = self.stash[key]
            targets[key] = {
                column: stash_row[column._meta.db_column_name]
                for column in [revision, *business]
            }

        entries = list(targets.items())
        for start in range(0, len(entries), self.update_cap):
            group = entries[start : start + self.update_cap]  # noqa: E203

            assignments: list[str] = []
            args: list[Any] = []
            for column in [revision, *business]:
                cases = [f"CASE {_quote(self.pk)}"]
                for key, values in group:
                    cases.append("WHEN ? THEN ?")
                    args.append(self.stash[key][self.pk._meta.db_column_name])
                    args.append(
                        convert_to_sql_value(
                            value=values[column], column=column
                        )
                    )
                cases.append(f"ELSE {_quote(column)} END")
                assignments.append(f"{_quote(column)} = {' '.join(cases)}")

            keys = [
                self.stash[key][self.pk._meta.db_column_name]
                for key, _ in group
            ]
            args.extend(keys)
            in_sql = ",".join("?" for _ in keys)

            sql = (
                f"UPDATE {self._table_name} SET "
                f"{', '.join(assignments)} WHERE {_quote(self.pk)} "
                f"IN ({in_sql})"
            )
            await _execute(self.connection, sql, args)

    async def write_audit(self, receipts: list[ImportReceipt]) -> None:
        if self.audit is None or not receipts or self.audit_width == 0:
            return

        audit = self.audit
        table_name = audit.table._meta.get_formatted_tablename()
        mapped = [
            (audit.source_line, "source_line"),
            (audit.primary_key, "primary_key"),
            (audit.status, "status"),
            (audit.conflict_fields, "conflict_fields"),
            (audit.revision, "revision"),
            (audit.quantity, "quantity"),
            (audit.source, "source"),
        ]
        columns = [column for column, _ in mapped if column is not None]
        row_sql = f"({','.join(['?'] * len(columns))})"
        columns_sql = ",".join(_quote(column) for column in columns)

        for start in range(0, len(receipts), self.audit_cap):
            group = receipts[start : start + self.audit_cap]  # noqa: E203
            values_sql = ",".join(row_sql for _ in group)
            args: list[Any] = []
            for receipt in group:
                for column, attribute in mapped:
                    if column is None:
                        continue
                    value = getattr(receipt, attribute)
                    if attribute == "status":
                        value = receipt.status.value
                    elif attribute == "conflict_fields":
                        value = (
                            ",".join(receipt.conflict_fields)
                            if receipt.conflict_fields
                            else None
                        )
                    args.append(
                        convert_to_sql_value(value=value, column=column)
                    )

            sql = (
                f"INSERT INTO {table_name} ({columns_sql}) "
                f"VALUES {values_sql}"
            )
            await _execute(self.connection, sql, args)


async def _run(
    query: "Insert",
    connection,
    external_transaction: Optional["SQLiteTransaction"],
) -> list[ImportReceipt]:
    config = query.import_config  # type: ignore[attr-defined]
    table = query.table
    mapping = config.mapping.resolve(table)
    audit = config.audit_table.resolve() if config.audit_table else None

    # A single savepoint wraps the whole batch: if any write fails, every
    # inventory write and audit row produced by *this* batch is undone, while
    # anything the caller wrote before starting the batch stays intact.
    savepoint = (
        await external_transaction.savepoint()
        if external_transaction is not None
        else None
    )

    try:
        receipts = await _process(
            query=query,
            mapping=mapping,
            audit=audit,
            connection=connection,
        )
    except Exception:
        if savepoint is not None:
            await savepoint.rollback_to()
        raise

    if savepoint is not None:
        # Flatten the savepoint; the changes remain part of the caller's
        # transaction and commit / roll back together with it.
        await savepoint.release()

    return receipts


async def _process(
    query: "Insert",
    mapping: "_ResolvedMapping",
    audit: Optional["_ResolvedAudit"],
    connection,
) -> list[ImportReceipt]:
    config = query.import_config  # type: ignore[attr-defined]
    table = query.table
    normalized_rows = _normalize(config.rows, mapping)

    snapshot_columns: list[Column] = [
        table._meta.primary_key,
        mapping.key,
        mapping.revision,
    ]
    for column in mapping.business:
        if not any(column is existing for existing in snapshot_columns):
            snapshot_columns.append(column)

    keys = list(dict.fromkeys(row.key for row in normalized_rows))
    stash = (
        await _snapshot(
            table=table,
            columns=snapshot_columns,
            key_column=mapping.key,
            keys=keys,
        )
        if keys
        else {}
    )

    writer = _BatchWriter(
        table=table,
        mapping=mapping,
        audit=audit,
        stash=stash,
        connection=connection,
    )

    receipts: list[ImportReceipt] = []
    insert_intents: list[_Intent] = []
    update_intents: list[_Intent] = []
    pending: list[ImportReceipt] = []
    applied = 0

    async def flush() -> None:
        if not pending:
            return
        await writer.insert_rows(insert_intents)
        await writer.update_rows(update_intents)
        await writer.write_audit(pending)
        insert_intents.clear()
        update_intents.clear()
        pending.clear()

    pk_name = table._meta.primary_key._meta.db_column_name
    revision_name = mapping.revision._meta.db_column_name

    for row in normalized_rows:
        existing = stash.get(row.key)
        conflict_fields: list[str] = []

        if existing is None:
            status = ImportStatus.inserted
        elif row.revision < existing[revision_name]:
            status = ImportStatus.late
        elif row.revision > existing[revision_name]:
            status = ImportStatus.updated
        else:
            conflict_fields = [
                column._meta.name
                for column, value in row.provided.items()
                if existing.get(column._meta.db_column_name) != value
            ]
            status = (
                ImportStatus.conflict
                if conflict_fields
                else ImportStatus.duplicate
            )

        receipt = ImportReceipt(
            source_line=row.source_line,
            primary_key=(None if existing is None else existing[pk_name]),
            status=status,
            revision=(
                row.revision
                if status in (ImportStatus.inserted, ImportStatus.updated)
                else existing[revision_name]
            ),
            quantity=_receipt_value(mapping.quantity, row, existing, status),
            source=_receipt_value(mapping.source, row, existing, status),
            conflict_fields=conflict_fields,
        )
        receipts.append(receipt)
        pending.append(receipt)
        writer.register_receipt(row.key, receipt)

        if status is ImportStatus.inserted:
            new_row = {
                column._meta.db_column_name: (
                    None
                    if column is table._meta.primary_key
                    else (
                        row.key
                        if column is mapping.key
                        else (
                            row.revision
                            if column is mapping.revision
                            else (
                                row.provided[column]
                                if column in row.provided
                                else _python_default(column)
                            )
                        )
                    )
                )
                for column in snapshot_columns
            }
            stash[row.key] = new_row
            insert_intents.append(_Intent(row=row, receipt=receipt))
            applied += 1
        elif status is ImportStatus.updated:
            for column, value in row.provided.items():
                existing[column._meta.db_column_name] = value
            existing[revision_name] = row.revision
            update_intents.append(_Intent(row=row, receipt=receipt))
            applied += 1

        if applied >= writer.flush_cap or len(pending) >= writer.flush_cap:
            await flush()
            applied = 0

    await flush()
    return receipts


async def run_import(query: "Insert") -> list[ImportReceipt]:
    engine: SQLiteEngine = query.table._meta.db  # type: ignore[assignment]
    if engine.engine_type != "sqlite":
        raise ValueError(
            "The raw SQLite import is only available with a SQLite engine."
        )
    if engine.get_version_sync() < 3.35:
        raise NotImplementedError(
            "The raw SQLite import needs SQLite 3.35 or newer (RETURNING)."
        )

    external_transaction = engine.current_transaction.get()
    if external_transaction is not None:
        return await _run(
            query,
            connection=external_transaction.connection,
            external_transaction=external_transaction,
        )

    async with engine.transaction() as transaction:
        return await _run(
            query,
            connection=transaction.connection,
            external_transaction=None,
        )
