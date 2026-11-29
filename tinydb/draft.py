"""
Previewable drafts for TinyDB tables.

A :class:`Draft` opens on a snapshot of the table's committed documents and
collects field changes keyed by document ID.  A draft can be previewed any
number of times before it is committed.  Each preview is an independent
snapshot: it sees the committed documents from when the draft was opened plus
the draft changes that were made before the preview.

When a draft is committed, every preview is replayed against the latest
committed data in the original edit order.  If a preview no longer produces
the same rows and field values that it originally displayed, or if a document
that the draft edits has been replaced by another document with the same ID,
:class:`DraftConflict` is raised and no part of the draft is written.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any, Optional

from .queries import QueryLike

__all__ = (
    'Draft',
    'DraftConflict',
    'DraftConflictError',
    'DraftPreviewConflict',
    'DraftRowReplacementConflict',
    'Preview',
)


class _Missing:
    """Sentinel for a field that is absent (as opposed to ``None``)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return '<missing>'

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return (_get_missing, ())


MISSING = _Missing()


#: How often a commit re-validates when the table keeps being written to.
_MAX_COMMIT_ATTEMPTS = 5


def _get_missing():
    return MISSING


def _value(doc: Mapping, field: str):
    """Return a field value, distinguishing a missing field from ``None``."""

    if field in doc:
        return doc[field]
    return MISSING


def _equal(left, right) -> bool:
    if left is MISSING or right is MISSING:
        return left is right
    try:
        result = left == right
    except Exception:
        return False
    if isinstance(result, bool):
        return result
    # Objects such as NumPy arrays return a non-boolean from ``==``.
    try:
        return bool(result)
    except Exception:
        return False


class DraftConflict(Exception):
    """
    Raised when a draft can no longer be committed without losing an update.

    The exception carries information about the earliest affected preview (if
    any) and the rows that changed:

    - :attr:`preview` / :attr:`preview_index` / :attr:`preview_number`
    - :attr:`doc_id` (first affected document ID, if any)
    - :attr:`doc_ids` / :attr:`changed_doc_ids`
    - :attr:`kind` (``'preview'``, ``'replaced'``, ``'field_changed'`` or
      ``'missing'``)
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = 'preview',
        preview=None,
        preview_index: Optional[int] = None,
        doc_ids: Optional[Iterable[int]] = None,
        added: Optional[Iterable[int]] = None,
        removed: Optional[Iterable[int]] = None,
        changed: Optional[Iterable[int]] = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.preview = preview
        self.preview_index = preview_index
        self.preview_number = (
            None if preview_index is None else preview_index + 1
        )

        ids = list(dict.fromkeys(doc_ids or ()))
        self.doc_ids = ids
        self.changed_doc_ids = ids
        self.row_ids = ids
        self.doc_id = ids[0] if ids else None

        self.added = list(added or ())
        self.removed = list(removed or ())
        self.changed = list(changed or ())

        # Convenience summary of the affected rows by kind.  ``rows`` is a
        # mapping from document ID to the kind of difference observed.
        self.rows: dict[int, str] = {}
        for doc_id in self.added:
            self.rows[doc_id] = 'added'
        for doc_id in self.removed:
            self.rows[doc_id] = 'removed'
        for doc_id in self.changed:
            self.rows[doc_id] = 'changed'
        for doc_id in ids:
            self.rows.setdefault(doc_id, self.kind)

        #: The committed row as it was originally displayed, per document ID.
        self.expected_rows: dict[int, dict] = {}
        #: The committed row at the time of the conflict, per document ID.
        self.actual_rows: dict[int, dict] = {}
        #: The field changes that the draft would have applied.
        self.pending_changes: dict[int, dict] = {}


DraftConflictError = DraftConflict


class DraftPreviewConflict(DraftConflict):
    """A preview no longer matches the latest committed data."""


class DraftRowReplacementConflict(DraftConflict):
    """A document edited by the draft was removed and inserted again."""


class _RowMixin:
    """Adds a read-only ``doc_id`` item alias to preview rows."""

    def __getitem__(self, key):
        if key == 'doc_id' and not super().__contains__(key):
            return self.doc_id
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key == 'doc_id' and not super().__contains__(key):
            return self.doc_id
        return super().get(key, default)

    def __contains__(self, key):
        if key == 'doc_id':
            return True
        return super().__contains__(key)


_row_classes: dict[type, type] = {}


def _row_class(document_class: type) -> type:
    """Build (and cache) a preview row class based on ``document_class``."""

    if document_class in _row_classes:
        return _row_classes[document_class]

    try:
        row_class = type('DraftDocument', (_RowMixin, document_class), {})
    except TypeError:  # pragma: no cover - exotic document classes
        row_class = type('DraftDocument', (_RowMixin, dict), {})

    _row_classes[document_class] = row_class
    return row_class


class Preview(list):
    """
    The result of :meth:`Draft.preview`.

    It is a normal list of document rows (each carrying a ``doc_id``) and
    additionally offers:

    - :attr:`rows` (the list itself)
    - :attr:`doc_ids`
    - :attr:`by_id` (a mapping from document ID to row)
    - :attr:`cond`, :attr:`fields`
    """

    def __init__(
        self,
        rows: Iterable,
        *,
        cond: QueryLike,
        fields,
        sequence: int,
    ):
        super().__init__(rows)
        self.cond = cond
        self.fields = fields
        self.sequence = sequence

        # Internal record of exactly what this preview displayed, used to
        # validate the preview at commit time.
        self._records = [
            (row.doc_id, copy.deepcopy(dict(row)))
            for row in self
        ]

        # Per-document condition results.  ``_evaluations`` maps a document
        # ID to ``(generation, document, result)`` so an unchanged document
        # never has to run the condition again.
        self._evaluations: dict[int, tuple] = {}

    @property
    def rows(self) -> 'Preview':
        return self

    @property
    def doc_ids(self) -> list[int]:
        return [row.doc_id for row in self]

    @property
    def by_id(self) -> dict:
        return {row.doc_id: row for row in self}

    @property
    def result(self) -> dict:
        """Mapping from document ID to the displayed fields."""
        return {row.doc_id: dict(row) for row in self}

    def get_row(self, doc_id: int, default=None):
        """Return the row for ``doc_id`` (or ``default``)."""
        return self.by_id.get(doc_id, default)

    def keys(self):
        return self.by_id.keys()

    def values(self):
        return self.by_id.values()

    def items(self):
        return self.by_id.items()

    def __contains__(self, item):
        if isinstance(item, int) and not isinstance(item, bool):
            return item in self.by_id
        return super().__contains__(item)

    def __eq__(self, other):
        # Preview equality is list equality; comparing against a mapping is
        # handled by ``Preview``, not by the rows.
        return super().__eq__(other)

    __hash__ = None

    def __getitem__(self, key):
        # Positional access (``preview[0]``) always works.  For an integer
        # outside the list range, fall back to lookup by document ID, which
        # allows ``preview[19]`` for a single row with ID 19.
        if isinstance(key, int) and not isinstance(key, bool):
            if key >= len(self) or key < -len(self):
                by_id = self.by_id
                if key in by_id:
                    return by_id[key]
        return super().__getitem__(key)

    def __repr__(self) -> str:
        return 'Preview({!r})'.format(list(self))


class _Edit:
    """A staged edit (update, insert or remove) for one document ID."""

    __slots__ = (
        'kind',
        'doc_id',
        'fields',
        'deletes',
        'document',
        'baseline_fields',
        'baseline_present',
        'baseline_generation',
    )

    def __init__(
        self,
        kind: str,
        doc_id: int,
        *,
        fields: Optional[Mapping[str, Any]] = None,
        deletes: Iterable[str] = (),
        document: Optional[Mapping] = None,
        baseline_fields: Optional[Mapping[str, Any]] = None,
        baseline_present: bool = True,
        baseline_generation: Optional[int] = None,
    ):
        self.kind = kind
        self.doc_id = doc_id
        self.fields = copy.deepcopy(dict(fields or {}))
        self.deletes = tuple(deletes)
        self.document = (
            copy.deepcopy(dict(document)) if document is not None else None
        )
        self.baseline_fields = copy.deepcopy(dict(baseline_fields or {}))
        self.baseline_present = baseline_present
        self.baseline_generation = baseline_generation

    def __repr__(self) -> str:
        return '<_Edit {} doc_id={}>'.format(self.kind, self.doc_id)


class Draft:
    """
    A previewable, atomically committed set of table changes.

    Create a draft with :meth:`tinydb.table.Table.draft`::

        draft = table.draft()
        draft.update({'on_shelf': False}, doc_id=12)
        rows = draft.preview(where('on_shelf') == False, ['sku'])
        draft.commit()

    The draft starts from the committed table contents at the time it is
    opened.  Field changes are staged by document ID and only written when
    :meth:`commit` succeeds.
    """

    def __init__(self, table):
        self._table = table
        self._closed = False
        self._committed = False

        documents, generations, _ = table._snapshot_state()
        self._view: dict[int, dict] = copy.deepcopy(documents)
        self._view_generations: dict[int, Any] = dict(generations)
        self._ops: list[Any] = []
        self._sequence = 0

        # cache: (condition_key, doc_id) -> list of
        # ``(generation, document, result)`` entries.  A document may have
        # several versions during a draft (committed content and content
        # edited by the draft), and each version keeps its own result so a
        # commit never has to re-run a condition that a preview already ran.
        self._evaluation_cache: dict[tuple, list[tuple]] = {}

    # -- context manager ----------------------------------------------------

    def __enter__(self) -> 'Draft':
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if exc_type is None:
            if not self._committed:
                self.commit()
        else:
            self.discard()

    # -- staging edits ------------------------------------------------------

    def update(self, *args, **kwargs) -> 'Draft':
        """
        Stage a field update.

        The accepted call shapes mirror :meth:`~tinydb.table.Table.update`::

            draft.update({'on_shelf': False}, doc_id=12)
            draft.update({'on_shelf': False}, doc_ids=[12, 13])
            draft.update(12, {'on_shelf': False})
            draft.update({'on_shelf': False}, cond=where('sku') == 'X')
        """

        fields, doc_id, doc_ids, cond = self._parse_update(args, kwargs)
        if not isinstance(fields, Mapping) and not callable(fields):
            raise ValueError('Fields must be a Mapping or a callable')

        if doc_ids is not None:
            ids = list(doc_ids)
        elif doc_id is not None:
            ids = [doc_id]
        elif cond is not None:
            ids = [
                doc_id for doc_id, doc in self._view.items()
                if cond(copy.deepcopy(doc))
            ]
        else:
            # Match ``Table.update``: without a target, update everything.
            ids = list(self._view)

        for identifier in ids:
            self._stage_update(identifier, fields)

        return self

    def set(self, doc_id: int, fields: Optional[Mapping] = None,
            **field_values) -> 'Draft':
        """Stage field changes for one document."""
        self._ensure_open()

        if fields is None:
            fields = field_values
        elif field_values:
            merged = dict(fields)
            merged.update(field_values)
            fields = merged

        self._stage_update(doc_id, fields)
        return self

    stage = set
    edit = set
    update_document = set
    stage_document = set

    def set_field(self, doc_id: int, field: str, value: Any) -> 'Draft':
        """Stage a single field change for one document."""
        self._stage_update(doc_id, {field: value})
        return self

    def delete_field(self, doc_id: int, field: str) -> 'Draft':
        """Stage the removal of a field from one document."""
        self._stage_update(doc_id, {}, delete_fields=[field])
        return self

    remove_field = delete_field

    def insert(self, document: Optional[Mapping] = None,
               doc_id: Optional[int] = None, **fields) -> 'Draft':
        """Stage the insertion of a new document."""
        self._ensure_open()

        if document is None:
            document = fields
        elif fields:
            merged = dict(document)
            merged.update(fields)
            document = merged

        if not isinstance(document, Mapping):
            raise ValueError('Document is not a Mapping')

        if doc_id is None:
            doc_id = getattr(document, 'doc_id', None)
        if doc_id is None:
            if self._view:
                doc_id = max(self._view) + 1
            else:
                doc_id = 1

        doc_id = int(doc_id)
        if doc_id in self._view:
            raise ValueError(
                'Document with ID {} already exists'.format(doc_id)
            )

        stored = copy.deepcopy(dict(document))
        self._view[doc_id] = stored
        generation = self._table._allocate_generation()
        self._view_generations[doc_id] = generation

        self._append(_Edit(
            'insert',
            doc_id,
            document=stored,
            baseline_present=False,
            baseline_generation=generation,
        ))
        return self

    def remove(self, doc_id: Optional[int] = None,
               doc_ids: Optional[Iterable[int]] = None,
               cond: Optional[QueryLike] = None) -> 'Draft':
        """Stage the removal of one or more documents."""
        self._ensure_open()

        if doc_ids is None:
            if doc_id is None and cond is None:
                raise RuntimeError('Use doc_id, doc_ids or cond')
            if doc_id is not None:
                doc_ids = [doc_id]
            else:
                doc_ids = [
                    identifier for identifier, doc in self._view.items()
                    if cond(copy.deepcopy(doc))
                ]

        for identifier in doc_ids:
            identifier = int(identifier)
            if identifier not in self._view:
                continue
            generation = self._view_generations.get(identifier)
            del self._view[identifier]
            self._view_generations.pop(identifier, None)
            self._append(_Edit(
                'remove',
                identifier,
                baseline_present=True,
                baseline_generation=generation,
            ))

        return self

    delete = remove

    def _parse_update(self, args, kwargs):
        fields = kwargs.pop('fields', None)
        doc_id = kwargs.pop('doc_id', None)
        doc_ids = kwargs.pop('doc_ids', None)
        cond = kwargs.pop('cond', None)
        if kwargs:
            raise TypeError(
                'Unexpected keyword arguments: {}'.format(
                    ', '.join(sorted(kwargs))
                )
            )

        if args:
            first, *rest = args
            if isinstance(first, Mapping) or callable(first):
                fields = first
                if rest and doc_id is None and doc_ids is None:
                    if isinstance(rest[0], (list, tuple, set)):
                        doc_ids = rest[0]
                    else:
                        doc_id = rest[0]
            elif doc_id is None and not rest:
                doc_id = first
            elif doc_id is None and rest:
                doc_id = first
                fields = rest[0]

        if fields is None:
            raise TypeError('Missing fields argument')
        return fields, doc_id, doc_ids, cond

    def _stage_update(self, doc_id, fields, delete_fields=()) -> None:
        self._ensure_open()
        doc_id = int(doc_id)
        present = doc_id in self._view
        current = copy.deepcopy(self._view.get(doc_id, {}))
        before = copy.deepcopy(current)

        if callable(fields):
            target = copy.deepcopy(current)
            fields(target)
            sets = {
                key: value for key, value in target.items()
                if key not in before or not _equal(before[key], value)
            }
            deletes = tuple(key for key in before if key not in target)
        else:
            sets = dict(fields)
            deletes = tuple(delete_fields)

        baseline = {}
        for field in list(sets) + list(deletes):
            baseline[field] = copy.deepcopy(_value(before, field))

        if not present:
            # An update of a missing document creates it.  Stage it as an
            # insertion so it can be previewed and committed consistently.
            generation = self._table._allocate_generation()
            self._view_generations[doc_id] = generation
            for field, value in sets.items():
                current[field] = copy.deepcopy(value)
            self._view[doc_id] = current
            self._append(_Edit(
                'insert',
                doc_id,
                document=current,
                baseline_present=False,
                baseline_generation=generation,
            ))
            return

        generation = self._view_generations.get(doc_id)
        baseline_present = True
        baseline_generation = generation

        for field, value in sets.items():
            current[field] = copy.deepcopy(value)
        for field in deletes:
            current.pop(field, None)
        self._view[doc_id] = current

        self._append(_Edit(
            'update',
            doc_id,
            fields=sets,
            deletes=deletes,
            baseline_fields=baseline,
            baseline_present=baseline_present,
            baseline_generation=baseline_generation,
        ))

    def _append(self, operation) -> None:
        self._sequence += 1
        self._ops.append(operation)

    # -- previewing ---------------------------------------------------------

    def preview(self, cond: Optional[QueryLike] = None,
                fields=None, *,
                condition: Optional[QueryLike] = None,
                query: Optional[QueryLike] = None,
                field: Optional[str] = None,
                select: Optional[Iterable[str]] = None) -> Preview:
        """
        Preview the documents matching ``cond``.

        :param cond: a TinyDB query / callable that accepts a document
        :param fields: the fields to display.  ``None`` displays the whole
                       document; a single field name or an iterable of field
                       names selects specific fields.  Missing fields are
                       omitted (which is different from a field whose value is
                       ``None``).
        :returns: a :class:`Preview`, which is a list of independent document
                  rows
        """

        self._ensure_open()

        if cond is None:
            cond = condition if condition is not None else query
        if cond is None:
            raise TypeError('Missing preview condition')

        if field is not None:
            fields = field
        elif select is not None and fields is None:
            fields = select

        normalized_fields = self._normalize_fields(fields)
        rows = []

        for doc_id, doc in self._view.items():
            if self._evaluate(cond, doc_id, doc,
                              self._view_generations.get(doc_id)):
                display = self._display(doc, normalized_fields)
                document_class = _row_class(self._table.document_class)
                rows.append(document_class(copy.deepcopy(display), doc_id))

        preview = Preview(
            rows,
            cond=cond,
            fields=normalized_fields,
            sequence=self._sequence,
        )
        self._append(preview)

        return preview

    # Aliases emphasizing the "evaluate a condition now" behaviour.
    show = preview
    preview_query = preview
    preview_search = preview

    @staticmethod
    def _normalize_fields(fields):
        if fields is None:
            return None
        if isinstance(fields, str):
            return (fields,)
        return tuple(fields)

    @staticmethod
    def _display(doc: Mapping, fields) -> dict:
        if fields is None:
            return copy.deepcopy(dict(doc))

        display = {}
        for field in fields:
            if field in doc:
                display[field] = copy.deepcopy(doc[field])
        return display

    @staticmethod
    def _condition_key(cond):
        try:
            cacheable = getattr(cond, 'is_cacheable', None)
            if callable(cacheable) and not cacheable():
                return None
            hash(cond)
        except Exception:
            return ('id', id(cond))
        return cond

    def _evaluate(self, cond, doc_id: int, doc: Mapping, generation) -> bool:
        condition_key = self._condition_key(cond)

        if condition_key is None:
            # The condition explicitly declares that its result must not be
            # cached.  Always evaluate it.
            return bool(cond(copy.deepcopy(doc)))

        key = (condition_key, doc_id)
        entries = self._evaluation_cache.setdefault(key, [])

        for entry_generation, entry_doc, entry_result in entries:
            if entry_generation == generation and _equal(entry_doc, doc):
                return entry_result

        result = bool(cond(copy.deepcopy(doc)))
        entries.append((
            generation,
            copy.deepcopy(dict(doc)),
            result,
        ))
        return result

    # -- committing ---------------------------------------------------------

    def commit(self) -> None:
        """
        Validate every preview against the latest committed data and write the
        draft atomically.

        :raises DraftConflict: if a preview changed, a field that the draft
                               overwrites changed, or an edited document was
                               replaced.  In that case nothing is written.
        """

        self._ensure_open()

        # Try the fast path first: validate against the last snapshot.
        # Only if a normal write happened while conditions were running do
        # we re-validate against fresh data (unchanged documents reuse
        # their cached condition results).
        latest, generations, version = self._table._snapshot_state()

        for attempt in range(_MAX_COMMIT_ATTEMPTS):
            working, working_generations = self._validate(
                latest, generations,
            )

            # The exploration above never holds the table lock, so a slow
            # condition cannot block normal reads or writes.  Only the
            # final save is serialized.
            with self._table._lock:
                current_version = self._table._version
                if current_version == version:
                    self._table._write_documents_locked(
                        working, working_generations
                    )
                    self._committed = True
                    self._closed = True
                    return

                # A normal write happened after the last condition was
                # evaluated.  Refresh the snapshot and re-run validation
                # so that write is part of this commit's decision.
                latest, generations, version = (
                    self._table._snapshot_state_locked()
                )

        raise RuntimeError(
            'The table kept changing while the draft was being '
            'committed; please retry'
        )

    # Common aliases for the commit operation.
    save = commit
    apply = commit
    submit = commit

    def discard(self) -> None:
        """Throw away the draft without writing anything."""
        self._closed = True

    rollback = discard
    abort = discard

    def _validate(self, latest, generations):
        # Start from the latest committed data so that documents inserted by
        # other writers while the draft was open survive the commit.  The
        # draft only writes the documents it actually edited (plus documents
        # created by the draft itself).
        working = copy.deepcopy(latest)
        working_generations = dict(generations)
        preview_index = 0

        for operation in self._ops:
            if isinstance(operation, Preview):
                self._validate_preview(
                    operation, preview_index, working,
                    working_generations,
                )
                preview_index += 1
            else:
                self._apply_edit(
                    operation, working, working_generations,
                )

        return working, working_generations

    def _apply_edit(self, edit: _Edit, working, generations) -> None:
        doc_id = edit.doc_id

        if edit.kind == 'insert':
            if doc_id in working:
                raise self._replacement_conflict(edit)
            working[doc_id] = copy.deepcopy(edit.document)
            generations[doc_id] = edit.baseline_generation
            return

        if doc_id not in working:
            raise self._edit_conflict(
                edit, 'missing',
                'Document {} is no longer present'.format(doc_id),
            )

        if generations.get(doc_id) != edit.baseline_generation:
            raise self._replacement_conflict(edit)

        if edit.kind == 'remove':
            del working[doc_id]
            generations.pop(doc_id, None)
            return

        doc = working[doc_id]
        for field, original in edit.baseline_fields.items():
            current = _value(doc, field)
            if not _equal(current, original):
                raise self._edit_conflict(
                    edit,
                    'field_changed',
                    'Field {!r} of document {} changed'.format(
                        field, doc_id
                    ),
                )

        for field, value in edit.fields.items():
            doc[field] = copy.deepcopy(value)
        for field in edit.deletes:
            doc.pop(field, None)

    def _validate_preview(self, preview: Preview, preview_index: int,
                          working, generations) -> None:
        rows = []

        for doc_id, doc in working.items():
            if self._evaluate(
                preview.cond, doc_id, doc, generations.get(doc_id)
            ):
                rows.append((
                    doc_id,
                    self._display(doc, preview.fields),
                ))

        old_rows = preview._records
        old_by_id = {doc_id: display for doc_id, display in old_rows}
        new_by_id = {doc_id: display for doc_id, display in rows}

        old_ids = set(old_by_id)
        new_ids = set(new_by_id)

        added = sorted(new_ids - old_ids, key=str)
        removed = sorted(old_ids - new_ids, key=str)

        changed_set = {
            doc_id for doc_id in old_ids & new_ids
            if not _equal(old_by_id[doc_id], new_by_id[doc_id])
        }

        # Row numbers matter too: a row that moved to another position no
        # longer matches what the preview displayed.
        old_order = [doc_id for doc_id, _ in old_rows]
        new_order = [doc_id for doc_id, _ in rows]
        if old_order != new_order:
            common = old_ids & new_ids
            old_positions = {
                doc_id: index for index, doc_id in enumerate(old_order)
            }
            new_positions = {
                doc_id: index for index, doc_id in enumerate(new_order)
            }
            changed_set.update(
                doc_id for doc_id in common
                if old_positions[doc_id] != new_positions[doc_id]
            )

        changed = sorted(changed_set, key=str)

        if added or removed or changed:
            doc_ids = added + removed + changed
            details = []
            if added:
                details.append(
                    'additional row(s): {}'.format(
                        ', '.join(str(i) for i in added)
                    )
                )
            if removed:
                details.append(
                    'missing row(s): {}'.format(
                        ', '.join(str(i) for i in removed)
                    )
                )
            if changed:
                details.append(
                    'changed row(s): {}'.format(
                        ', '.join(str(i) for i in changed)
                    )
                )

            message = (
                'Preview {} no longer matches the committed data ({})'.format(
                    preview_index + 1, '; '.join(details)
                )
            )
            error = DraftPreviewConflict(
                message,
                kind='preview',
                preview=preview,
                preview_index=preview_index,
                doc_ids=doc_ids,
                added=added,
                removed=removed,
                changed=changed,
            )
            error.expected_rows = copy.deepcopy(old_by_id)
            error.actual_rows = copy.deepcopy(new_by_id)
            raise error

    def _replacement_conflict(self, edit: _Edit) -> DraftConflict:
        message = (
            'Document {} was removed and inserted again; the draft edit '
            'targets a different record'.format(edit.doc_id)
        )
        return DraftRowReplacementConflict(
            message,
            kind='replaced',
            preview=self._preview_for(edit.doc_id),
            preview_index=self._preview_index_for(edit.doc_id),
            doc_ids=[edit.doc_id],
        )

    def _edit_conflict(self, edit: _Edit, kind: str,
                       message: str) -> DraftConflict:
        error = DraftConflict(
            message,
            kind=kind,
            preview=self._preview_for(edit.doc_id),
            preview_index=self._preview_index_for(edit.doc_id),
            doc_ids=[edit.doc_id],
        )
        error.pending_changes = {
            edit.doc_id: {
                'fields': copy.deepcopy(edit.fields),
                'deleted': list(edit.deletes),
            }
        }
        return error

    def _preview_for(self, doc_id: int):
        for preview in (op for op in self._ops if isinstance(op, Preview)):
            if doc_id in preview.by_id:
                return preview
        return None

    def _preview_index_for(self, doc_id: int):
        index = 0
        for operation in self._ops:
            if isinstance(operation, Preview):
                if doc_id in operation.by_id:
                    return index
                index += 1
        return None

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError('The draft has already been closed')
