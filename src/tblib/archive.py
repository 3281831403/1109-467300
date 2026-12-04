"""
Persistent archives for batch failures.

A batch failure is an :class:`ExceptionGroup` (possibly nested) whose members may be shared between
several positions, carry explicit causes (``__cause__``), implicit context (``__context__``),
suppression markers (``__suppress_context__``) and tracebacks.  :class:`BatchArchive` writes such a
graph to disk with :mod:`tblib` pickling so that a brand new process can reopen it and inspect the
exact exception graph.

The archive adds a workflow on top of the graph:

* :meth:`BatchArchive.approve` issues a :class:`Receipt` for one occurrence (a group position).
* :meth:`BatchArchive.request_rerun` redeems a receipt through a local rerun stand-in and returns a
  :class:`RerunTicket`.  A result that arrives late settles the ticket it was created for, never a
  ticket created by a later approval.
"""

import itertools
import pickle
import traceback
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from . import pickling_support

ARCHIVE_MAGIC = 'tblib-batch-archive'
ARCHIVE_VERSION = 1


class ArchiveError(Exception):
    pass


@dataclass
class Occurrence:
    """One position of an exception inside the group tree."""

    path: tuple
    oid: int
    type_name: str
    shared: bool


@dataclass
class RerunTicket:
    """A single rerun request.  Results settle against this ticket and this ticket only."""

    ticket_id: int
    receipt_id: int
    oid: int
    path: tuple
    state: str = 'pending'
    result: object = None
    error: BaseException = None

    def _settle(self, result=None, error=None):
        if self.state != 'pending':
            raise ArchiveError(f'Ticket {self.ticket_id} is already settled')
        self.result = result
        self.error = error
        self.state = 'failed' if error is not None else 'settled'


@dataclass
class Receipt:
    """An approval to rerun the exception at one group position (an occurrence)."""

    receipt_id: int
    path: tuple
    oid: int
    type_name: str
    state: str = 'issued'
    ticket_ids: list = field(default_factory=list)


class Deferred:
    """A manually resolved result handle, so out-of-order completion can be driven deterministically."""

    def __init__(self):
        self._settled = False
        self._result = None
        self._error = None
        self._callbacks = []

    @property
    def settled(self):
        return self._settled

    def add_callback(self, callback):
        if self._settled:
            callback(self._result, self._error)
        else:
            self._callbacks.append(callback)

    def resolve(self, result=None):
        self._complete(result, None)

    def fail(self, error):
        self._complete(None, error)

    def _complete(self, result, error):
        if self._settled:
            raise ArchiveError('Deferred can only be resolved once')
        self._settled = True
        self._result = result
        self._error = error
        callbacks = self._callbacks
        self._callbacks = []
        for callback in callbacks:
            callback(result, error)


class EmptyRerunStandIn:
    """Local, countable no-op rerun double.

    Every invocation is counted per exception object id and returns a fresh :class:`Deferred`, so the
    caller decides when the (empty) result arrives.  No real work is performed.
    """

    def __init__(self):
        self.calls = []
        self.counts = {}
        self.deferreds = []

    def __call__(self, exc, receipt):
        self.calls.append((receipt.oid, type(exc).__name__, receipt.receipt_id))
        self.counts[receipt.oid] = self.counts.get(receipt.oid, 0) + 1
        deferred = Deferred()
        self.deferreds.append(deferred)
        return deferred


def walk_occurrences(root):
    """Depth-first, finite traversal of group positions.

    Yields ``(path, exception)`` pairs where ``path`` is the tuple of member indexes from the root,
    e.g. ``(0, 1)``.  Shared exceptions are yielded once per position they occupy.
    """
    stack = [((), root)]
    while stack:
        path, exc = stack.pop()
        yield path, exc
        members = getattr(exc, 'exceptions', None)
        if isinstance(members, (tuple, list)):
            for index in range(len(members) - 1, -1, -1):
                stack.append(((*path, index), members[index]))


def walk_chain(exc):
    """Finite traversal of the explicit-cause / context chain of one exception.

    Follows ``__cause__`` first (then ``__context__``) and stops on already-visited objects, so cause
    cycles terminate instead of recursing forever.
    """
    seen = set()
    stack = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        linked = current.__cause__ if current.__cause__ is not None else current.__context__
        if linked is not None:
            stack.append(linked)


def index_graph(root):
    """Assign stable ids to every reachable exception: group members and cause/context chains.

    The same exception object gets a single id no matter how many group positions or chains reference
    it, so cause material referenced from several places stays one piece of material.  Traversal order
    is deterministic, which lets a reopened archive re-index its restored graph and verify identity.

    Reference descriptors describe where an object is seen:

    * ``('member', *path)`` - a group position;
    * ``('cause', depth, *path)`` / ``('context', depth, *path)`` - a chain link reached from the
      member at ``path``.
    """
    id_to_oid = {}
    occurrences = {}
    canonical = {}
    type_names = {}
    references = {}

    def register(exc, descriptor):
        key = id(exc)
        oid = id_to_oid.get(key)
        if oid is None:
            oid = len(id_to_oid) + 1
            id_to_oid[key] = oid
            canonical[oid] = descriptor
            type_names[oid] = type(exc).__name__
        references.setdefault(oid, []).append(descriptor)
        return oid

    for path, exc in walk_occurrences(root):
        register(exc, ('member', *path))
        occurrences[tuple(path)] = id_to_oid[id(exc)]

        seen = set()
        stack = [(exc, 0)]
        while stack:
            current, depth = stack.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            if current.__cause__ is not None:
                register(current.__cause__, ('cause', depth + 1, *path))
                stack.append((current.__cause__, depth + 1))
            if current.__context__ is not None:
                register(current.__context__, ('context', depth + 1, *path))
                stack.append((current.__context__, depth + 1))

    return {
        'id_to_oid': id_to_oid,
        'occurrences': occurrences,
        'canonical': canonical,
        'type_names': type_names,
        'references': references,
    }


def iter_linked(exc):
    """Finite traversal of every exception reachable through cause/context edges (both included)."""
    seen = set()
    stack = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)


def build_object_map(root, index):
    """Map every indexed oid to the actual (restored) exception object, asserting identity."""
    fresh = index_graph(root)
    if fresh['occurrences'] != index['occurrences']:
        raise ArchiveError('Restored group positions do not match the archived index')
    if fresh['type_names'] != index['type_names']:
        raise ArchiveError('Restored exception types do not match the archived index')

    objects = {}
    for path, exc in walk_occurrences(root):
        oid = fresh['occurrences'][tuple(path)]
        existing = objects.get(oid)
        if existing is not None and existing is not exc:
            raise ArchiveError(f'Shared object identity for oid {oid} was lost across the archive boundary')
        objects[oid] = exc
    for _, exc in walk_occurrences(root):
        for linked in iter_linked(exc):
            objects.setdefault(fresh['id_to_oid'][id(linked)], linked)
    return objects, fresh['id_to_oid']


class BatchArchive:
    def __init__(self, path, root, index, receipts=None, tickets=None):
        self.path = path
        self.root = root
        self._path_to_oid = {tuple(member_path): oid for member_path, oid in index['occurrences'].items()}
        self._oid_to_canonical = {int(oid): descriptor for oid, descriptor in index['canonical'].items()}
        self._oid_type = {int(oid): name for oid, name in index['type_names'].items()}
        self._references = {int(oid): list(descriptors) for oid, descriptors in index['references'].items()}
        self._objects, id_to_oid = build_object_map(root, index)
        self._oid_by_id = dict(id_to_oid)
        self._receipts = {receipt.receipt_id: receipt for receipt in (receipts or [])}
        self._receipt_ids = itertools.count(max(self._receipts, default=0) + 1)
        self._tickets = {ticket.ticket_id: ticket for ticket in (tickets or [])}
        self._ticket_ids = itertools.count(max(self._tickets, default=0) + 1)

    @classmethod
    def create(cls, path, root):
        """Build an archive from a real exception group, assigning stable object ids."""
        return cls(path, root, index_graph(root))

    def save(self):
        pickling_support.install()
        payload = {
            'magic': ARCHIVE_MAGIC,
            'version': ARCHIVE_VERSION,
            'root': self.root,
            'index': {
                'occurrences': dict(self._path_to_oid),
                'canonical': dict(self._oid_to_canonical),
                'type_names': dict(self._oid_type),
                'references': dict(self._references),
            },
            'receipts': list(self._receipts.values()),
            'tickets': list(self._tickets.values()),
        }
        with Path(self.path).open('wb') as handle:
            pickle.dump(payload, handle)

    @classmethod
    def load(cls, path):
        pickling_support.install()
        with Path(path).open('rb') as handle:
            payload = pickle.load(handle)
        if payload.get('magic') != ARCHIVE_MAGIC:
            raise ArchiveError(f'{path!r} is not a tblib batch archive')
        if payload.get('version') != ARCHIVE_VERSION:
            raise ArchiveError(f'Unsupported archive version {payload.get("version")!r}')
        return cls(path, payload['root'], payload['index'], payload.get('receipts'), payload.get('tickets'))

    def occurrences(self):
        return [
            Occurrence(member_path, oid, self._oid_type[oid], self.is_shared(oid)) for member_path, oid in sorted(self._path_to_oid.items())
        ]

    def oid_of(self, path):
        try:
            return self._path_to_oid[tuple(path)]
        except KeyError:
            raise ArchiveError(f'No occurrence at group position {tuple(path)!r}') from None

    def canonical_descriptor(self, oid):
        try:
            return self._oid_to_canonical[int(oid)]
        except KeyError:
            raise ArchiveError(f'Unknown object id {oid!r}') from None

    def references_of(self, oid):
        """Every place (group position or chain link) that references one object id."""
        try:
            return list(self._references[int(oid)])
        except KeyError:
            raise ArchiveError(f'Unknown object id {oid!r}') from None

    def paths_of(self, oid):
        oid = int(oid)
        return [member_path for member_path, mapped in self._path_to_oid.items() if mapped == oid]

    def is_shared(self, oid):
        return len(self.paths_of(oid)) > 1

    def exception(self, oid):
        try:
            return self._objects[int(oid)]
        except KeyError:
            raise ArchiveError(f'Unknown object id {oid!r}') from None

    def oid_for(self, exc):
        """Object id of a live exception from the restored graph (``None`` for ``None``)."""
        if exc is None:
            return None
        return self._oid_by_id[id(exc)]

    def approve(self, path):
        """Issue a receipt for the exception occurrence at ``path``."""
        path = tuple(path)
        oid = self.oid_of(path)
        for receipt in self._receipts.values():
            if receipt.path == path:
                raise ArchiveError(f'Occurrence {path!r} already has receipt {receipt.receipt_id}')
        receipt = Receipt(next(self._receipt_ids), path, oid, self._oid_type[oid])
        self._receipts[receipt.receipt_id] = receipt
        return receipt

    def receipt(self, receipt_id):
        try:
            return self._receipts[receipt_id]
        except KeyError:
            raise ArchiveError(f'Unknown receipt {receipt_id!r}') from None

    def request_rerun(self, receipt_id, stand_in):
        """Redeem a receipt through ``stand_in`` and bind the result to a new ticket."""
        receipt = self.receipt(receipt_id)
        if receipt.state == 'redeemed':
            raise ArchiveError(f'Receipt {receipt_id} has already been redeemed')
        exc = self.exception(receipt.oid)
        deferred = stand_in(exc, receipt)
        ticket = RerunTicket(next(self._ticket_ids), receipt.receipt_id, receipt.oid, receipt.path)
        deferred.add_callback(ticket._settle)
        self._tickets[ticket.ticket_id] = ticket
        receipt.ticket_ids.append(ticket.ticket_id)
        receipt.state = 'redeemed'
        return ticket.ticket_id

    def ticket(self, ticket_id):
        try:
            return self._tickets[ticket_id]
        except KeyError:
            raise ArchiveError(f'Unknown ticket {ticket_id!r}') from None

    def traceback_summary(self, oid):
        """Render the stored traceback of one exception (original source paths included)."""
        exc = self.exception(oid)
        return ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))

    def evidence(self):
        """Plain-data snapshot of the whole graph: positions, sharing, links and traceback presence."""
        described = set()
        objects = []
        for occurrence in self.occurrences():
            for linked in iter_linked(self.exception(occurrence.oid)):
                oid = self.oid_for(linked)
                if oid in described:
                    continue
                described.add(oid)
                objects.append(
                    {
                        'oid': oid,
                        'type': type(linked).__name__,
                        'canonical_descriptor': list(self.canonical_descriptor(oid)),
                        'references': [list(descriptor) for descriptor in self.references_of(oid)],
                        'member_paths': [list(member_path) for member_path in self.paths_of(oid)],
                        'shared': self.is_shared(oid),
                        'cause_oid': self.oid_for(linked.__cause__),
                        'context_oid': self.oid_for(linked.__context__),
                        'suppress_context': bool(linked.__suppress_context__),
                        'has_traceback': linked.__traceback__ is not None,
                        'chain_oids': [self.oid_for(item) for item in walk_chain(linked)],
                    }
                )
        return {
            'occurrences': [
                {
                    'path': list(occurrence.path),
                    'oid': occurrence.oid,
                    'type': occurrence.type_name,
                    'shared': occurrence.shared,
                }
                for occurrence in self.occurrences()
            ],
            'objects': objects,
        }
