"""Acknowledged delivery support for inventory-style pagination.

The classes in this module model the caller-side ledger used by an inventory
collector.  A delivery is handed to a writer before it is acknowledged.  The
writer is expected to be idempotent by ``delivery_id`` so an unacknowledged
delivery can be handed off again after a collector restart.
"""

import copy
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from botocore.exceptions import InvalidDeliveryStateError

PENDING = 'pending'
CONFIRMED = 'confirmed'

ADD = 'add'
MODIFY = 'modify'
REMOVE = 'remove'

MISSING_EVIDENCE = 'missing_evidence'
CONFIRMED_REMOVAL = 'confirmed_removal'
PENDING_REMOVAL = 'pending_removal'

_OPERATION_ALIASES = {
    'add': ADD,
    'added': ADD,
    'create': ADD,
    'created': ADD,
    'new': ADD,
    'insert': ADD,
    'modify': MODIFY,
    'modified': MODIFY,
    'update': MODIFY,
    'updated': MODIFY,
    'revision': MODIFY,
    'revised': MODIFY,
    'change': MODIFY,
    'changed': MODIFY,
    'remove': REMOVE,
    'removed': REMOVE,
    'delete': REMOVE,
    'deleted': REMOVE,
}


def _normalize_operation(operation):
    if operation is None:
        raise InvalidDeliveryStateError(
            error_msg='A delivery must have an operation.'
        )
    normalized = _OPERATION_ALIASES.get(str(operation).lower())
    if normalized is None:
        raise InvalidDeliveryStateError(
            error_msg=f'Unknown delivery operation: {operation!r}'
        )
    return normalized


def _version_key(version):
    if version is None:
        return None
    return str(version)


def _delivery_id_of(value):
    if isinstance(value, DeliveryRecord):
        return value.delivery_id
    if isinstance(value, Mapping):
        for key in ('delivery_id', 'id', 'DeliveryId', 'delivery_number'):
            if key in value and value[key] is not None:
                return str(value[key])
    return str(value)


@dataclass
class DeliveryRecord(Mapping):
    """One unit of delivery in the acknowledged delivery protocol.

    ``delivery_id`` is stable across retries.  For additions and revisions the
    record also carries the collection and the face model version the writer
    must persist.  Removal deliveries carry the version that was being
    removed as ``previous_version``.
    """

    delivery_id: str
    operation: str
    collection_id: str
    face_model_version: object = None
    previous_version: object = None
    sequence: int = 0
    round: int = 0
    status: str = PENDING
    evidence: str = None
    reason: str = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        self.operation = _normalize_operation(self.operation)
        if self.delivery_id is not None:
            self.delivery_id = str(self.delivery_id)
        if self.collection_id is not None:
            self.collection_id = str(self.collection_id)

    @property
    def id(self):
        return self.delivery_id

    @property
    def delivery_number(self):
        return self.delivery_id

    @property
    def collection(self):
        return self.collection_id

    @property
    def version(self):
        return self.face_model_version

    @property
    def kind(self):
        return self.operation

    @property
    def is_confirmed(self):
        return self.status == CONFIRMED

    @property
    def acknowledged(self):
        return self.is_confirmed

    @property
    def is_removal(self):
        return self.operation == REMOVE

    def to_dict(self):
        return {
            'delivery_id': self.delivery_id,
            'operation': self.operation,
            'collection_id': self.collection_id,
            'face_model_version': self.face_model_version,
            'previous_version': self.previous_version,
            'sequence': self.sequence,
            'round': self.round,
            'status': self.status,
            'evidence': self.evidence,
            'reason': self.reason,
            'metadata': self.metadata,
        }

    @classmethod
    def from_dict(cls, value):
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            raise InvalidDeliveryStateError(
                error_msg='Delivery records must be dictionaries.'
            )
        known = {
            'delivery_id',
            'operation',
            'collection_id',
            'face_model_version',
            'previous_version',
            'sequence',
            'round',
            'status',
            'evidence',
            'reason',
            'metadata',
        }
        kwargs = {key: value[key] for key in known if key in value}
        if 'id' in value and 'delivery_id' not in kwargs:
            kwargs['delivery_id'] = value['id']
        if 'collection' in value and 'collection_id' not in kwargs:
            kwargs['collection_id'] = value['collection']
        if 'version' in value and 'face_model_version' not in kwargs:
            kwargs['face_model_version'] = value['version']
        return cls(**kwargs)

    def __getitem__(self, key):
        if key in self.metadata:
            return self.metadata[key]
        aliases = {
            'id': 'delivery_id',
            'DeliveryId': 'delivery_id',
            'delivery_number': 'delivery_id',
            'DeliveryNumber': 'delivery_id',
            'collection': 'collection_id',
            'collectionId': 'collection_id',
            'CollectionId': 'collection_id',
            'Collection': 'collection_id',
            'version': 'face_model_version',
            'faceModelVersion': 'face_model_version',
            'FaceModelVersion': 'face_model_version',
            'Version': 'face_model_version',
            'kind': 'operation',
            'Operation': 'operation',
            'Type': 'operation',
            'State': 'status',
            'Acknowledged': 'status',
            'PreviousVersion': 'previous_version',
            'Sequence': 'sequence',
            'Round': 'round',
            'Evidence': 'evidence',
            'Reason': 'reason',
        }
        key = aliases.get(key, key)
        try:
            return getattr(self, key)
        except AttributeError as error:
            raise KeyError(key) from error

    def __iter__(self):
        return iter(self.to_dict())

    def __len__(self):
        return len(self.to_dict())

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        try:
            self[key]
        except KeyError:
            return False
        return True

    def __eq__(self, other):
        if isinstance(other, Mapping):
            return self.to_dict() == dict(other)
        if isinstance(other, DeliveryRecord):
            return self.to_dict() == other.to_dict()
        return NotImplemented

    def __hash__(self):
        return hash(self.delivery_id)


class DeliveryLedger:
    """Persistent state for acknowledged deliveries.

    The ledger can be serialized with :meth:`to_dict` and restored with
    :meth:`from_dict`.  Callers are expected to save the state after every
    acknowledged delivery and again when collection is interrupted.
    """

    STATE_VERSION = 1

    def __init__(self, state=None, known=None, pending=None, confirmed=None):
        self._sequence = 0
        self._known = {}
        self._confirmed = {}
        self._pending = {}
        self._pending_order = []
        self._removed = {}
        self._last_applied = {}
        self._refresh_active = False
        self._refresh_completed = False
        self._refresh_observed = []
        self._removal_evidence_complete = False
        self._missing_removal_evidence = set()
        self._round = 0
        self._last_roster_change = None
        self._cursor = None
        self._refresh_required = False
        if state is not None:
            self.load_state(state)
        if known:
            for collection_id, version in dict(known).items():
                self.seed_confirmed(collection_id, version)
        if confirmed:
            for value in _as_records(confirmed):
                self.register_confirmed(value)
        if pending:
            for value in _as_records(pending):
                self.register_pending(value)

    @property
    def state_version(self):
        return self.STATE_VERSION

    @property
    def known(self):
        return dict(self._known)

    @property
    def known_collections(self):
        return list(self._known)

    def known_version(self, collection_id):
        return self._known.get(str(collection_id))

    def is_known(self, collection_id):
        return str(collection_id) in self._known

    @property
    def records(self):
        result = dict(self._confirmed)
        result.update(self._pending)
        return result

    @property
    def confirmed(self):
        return dict(self._confirmed)

    @property
    def confirmed_deliveries(self):
        return list(self._confirmed.values())

    @property
    def pending(self):
        return dict(self._pending)

    @property
    def pending_deliveries(self):
        return [
            self._pending[delivery_id]
            for delivery_id in self._pending_order
            if delivery_id in self._pending
        ]

    @property
    def removed(self):
        return dict(self._removed)

    @property
    def confirmed_removals(self):
        return dict(self._removed)

    @property
    def missing_removal_evidence(self):
        return set(self._missing_removal_evidence)

    @property
    def removal_evidence_complete(self):
        return self._removal_evidence_complete

    @property
    def refresh_active(self):
        return self._refresh_active

    @property
    def refresh_completed(self):
        return self._refresh_completed

    @property
    def refresh_observed(self):
        return [tuple(item) for item in self._refresh_observed]

    @property
    def last_roster_change(self):
        return self._last_roster_change

    @property
    def cursor(self):
        return copy.deepcopy(self._cursor)

    @property
    def refresh_required(self):
        return self._refresh_required

    def set_cursor(self, cursor, roster=None, refresh=False):
        self._cursor = copy.deepcopy(cursor)
        if roster is not None:
            self._cursor_roster(roster)
        if refresh:
            self._refresh_required = True

    def _cursor_roster(self, roster):
        self._cursor = dict(self._cursor or {})
        self._cursor['roster'] = [
            [str(collection_id), version] for collection_id, version in roster
        ]

    def cursor_roster(self):
        if not self._cursor:
            return []
        return [
            (str(collection_id), version)
            for collection_id, version in self._cursor.get('roster', [])
        ]

    def clear_cursor(self):
        self._cursor = None

    def require_refresh(self):
        self._refresh_required = True

    def acknowledge_refresh(self):
        self._refresh_required = False

    def get(self, delivery_id):
        delivery_id = _delivery_id_of(delivery_id)
        return self._pending.get(delivery_id) or self._confirmed.get(
            delivery_id
        )

    def __getitem__(self, delivery_id):
        record = self.get(delivery_id)
        if record is None:
            raise KeyError(delivery_id)
        return record

    def __contains__(self, delivery_id):
        return self.get(delivery_id) is not None

    def _next_sequence(self):
        self._sequence += 1
        return self._sequence

    def _default_delivery_id(
        self, operation, collection_id, face_model_version=None
    ):
        if operation == REMOVE:
            raw = f'remove:{collection_id}:{face_model_version}'
        else:
            raw = f'{collection_id}/{face_model_version}'
        if len(raw) <= 120:
            return raw
        return hashlib.sha1(raw.encode('utf-8')).hexdigest()

    def _unique_delivery_id(self, delivery_id, operation, collection_id):
        if delivery_id is None:
            return None
        delivery_id = str(delivery_id)
        existing = self.get(delivery_id)
        if existing is None:
            return delivery_id
        if existing.collection_id == str(collection_id):
            return delivery_id
        suffix = 2
        candidate = f'{delivery_id}#{suffix}'
        while self.get(candidate) is not None:
            suffix += 1
            candidate = f'{delivery_id}#{suffix}'
        return candidate

    def register(
        self,
        operation,
        collection_id,
        face_model_version=None,
        previous_version=None,
        delivery_id=None,
        status=PENDING,
        evidence=None,
        reason=None,
        metadata=None,
    ):
        operation = _normalize_operation(operation)
        collection_id = str(collection_id)
        if delivery_id is None:
            delivery_id = self._default_delivery_id(
                operation, collection_id, face_model_version
            )
        delivery_id = self._unique_delivery_id(
            delivery_id, operation, collection_id
        )
        existing = self.get(delivery_id)
        if existing is not None:
            return existing
        record = DeliveryRecord(
            delivery_id=delivery_id,
            operation=operation,
            collection_id=collection_id,
            face_model_version=face_model_version,
            previous_version=previous_version,
            sequence=self._next_sequence(),
            round=self._round,
            status=status,
            evidence=evidence,
            reason=reason,
            metadata=dict(metadata or {}),
        )
        if status == CONFIRMED:
            self._confirmed[delivery_id] = record
            self._apply_confirmed(record)
        else:
            self._pending[delivery_id] = record
            self._pending_order.append(delivery_id)
        return record

    def register_change(
        self,
        operation,
        collection_id,
        face_model_version=None,
        previous_version=None,
        delivery_id=None,
        metadata=None,
    ):
        """Register an addition, revision, or removal idempotently.

        A confirmed record for the same collection and version is reused only
        while that version is still the collection's current version.  Once
        the collection has moved on, a later return to the earlier version is
        a new delivery and receives a new delivery id.
        """
        operation = _normalize_operation(operation)
        collection_id = str(collection_id)
        base_id = delivery_id or self._default_delivery_id(
            operation, collection_id, face_model_version
        )
        existing = self.get(base_id)
        if existing is not None:
            if existing.status == PENDING:
                return existing, False
            current = self._known.get(collection_id)
            if operation == REMOVE:
                if collection_id in self._removed:
                    return existing, False
            elif _version_key(current) == _version_key(face_model_version):
                return existing, False
            base_id = self._next_generation_id(base_id)
        return (
            self.register(
                operation,
                collection_id,
                face_model_version=face_model_version,
                previous_version=previous_version,
                delivery_id=base_id,
                metadata=metadata,
            ),
            True,
        )

    def _next_generation_id(self, base_id):
        suffix = 2
        candidate = f'{base_id}#{suffix}'
        while self.get(candidate) is not None:
            suffix += 1
            candidate = f'{base_id}#{suffix}'
        return candidate

    def register_pending(self, record, delivery_id=None, **kwargs):
        record = _coerce_record(
            record,
            delivery_id=delivery_id,
            status=PENDING,
            sequence=self._next_sequence(),
            round=self._round,
            **kwargs,
        )
        existing = self.get(record.delivery_id)
        if existing is not None:
            return existing
        self._pending[record.delivery_id] = record
        self._pending_order.append(record.delivery_id)
        return record

    def register_confirmed(self, record, delivery_id=None, **kwargs):
        record = _coerce_record(
            record,
            delivery_id=delivery_id,
            status=CONFIRMED,
            sequence=self._next_sequence(),
            round=self._round,
            **kwargs,
        )
        existing = self.get(record.delivery_id)
        if existing is not None:
            return existing
        self._confirmed[record.delivery_id] = record
        self._apply_confirmed(record)
        return record

    def seed_confirmed(
        self, collection_id, face_model_version, delivery_id=None
    ):
        return self.register_confirmed(
            DeliveryRecord(
                delivery_id=delivery_id
                or self._default_delivery_id(
                    ADD, str(collection_id), face_model_version
                ),
                operation=ADD,
                collection_id=collection_id,
                face_model_version=face_model_version,
            )
        )

    def confirm(self, delivery_id):
        delivery_id = _delivery_id_of(delivery_id)
        record = self._pending.get(delivery_id)
        if record is not None:
            del self._pending[delivery_id]
            if delivery_id in self._pending_order:
                self._pending_order.remove(delivery_id)
            record.status = CONFIRMED
            self._confirmed[delivery_id] = record
            self._apply_confirmed(record)
            return True
        if delivery_id in self._confirmed:
            return True
        return False

    acknowledge = confirm
    ack = confirm
    confirm_delivery = confirm

    def is_confirmed(self, delivery_id):
        return _delivery_id_of(delivery_id) in self._confirmed

    def is_pending(self, delivery_id):
        return _delivery_id_of(delivery_id) in self._pending

    def was_delivered(self, delivery_id):
        return _delivery_id_of(delivery_id) in self.records

    def _apply_confirmed(self, record):
        collection_id = record.collection_id
        previous_sequence = self._last_applied.get(collection_id, -1)
        if record.sequence < previous_sequence:
            return False
        self._last_applied[collection_id] = record.sequence
        if record.operation == REMOVE:
            self._known.pop(collection_id, None)
            self._removed[collection_id] = record
            self._missing_removal_evidence.discard(collection_id)
        else:
            self._known[collection_id] = record.face_model_version
            self._removed.pop(collection_id, None)
            self._missing_removal_evidence.discard(collection_id)
        return True

    def _refresh_known(self):
        return {
            collection_id: version
            for collection_id, version in self._known.items()
            if collection_id not in self._removed
        }

    def pending_for(self, collection_id):
        collection_id = str(collection_id)
        return [
            record
            for record in self.pending_deliveries
            if record.collection_id == collection_id
        ]

    def has_pending(self, collection_id, face_model_version=None):
        for record in self.pending_for(collection_id):
            if face_model_version is None:
                return True
            if _version_key(record.face_model_version) == _version_key(
                face_model_version
            ):
                return True
        return False

    def has_pending_for_version(self, collection_id, face_model_version):
        return self.has_pending(collection_id, face_model_version)

    def has_unacknowledged(self, collection_id):
        return bool(self.pending_for(collection_id))

    def begin_refresh(self, observed=None):
        self._refresh_active = True
        self._refresh_completed = False
        self._refresh_observed = []
        self._removal_evidence_complete = False
        self._missing_removal_evidence = set()
        self._last_roster_change = None
        if observed:
            for collection_id, version in observed:
                self.observe(collection_id, version)

    notify_refresh = begin_refresh
    start_refresh = begin_refresh

    def observe(self, collection_id, face_model_version):
        self._refresh_observed.append([str(collection_id), face_model_version])

    def observed_versions(self):
        result = {}
        for collection_id, version in self._refresh_observed:
            result[collection_id] = version
        return result

    def report_roster_change(self, collection_id, old_version, new_version):
        self._last_roster_change = {
            'collection_id': str(collection_id),
            'previous_version': old_version,
            'face_model_version': new_version,
        }
        return dict(self._last_roster_change)

    def finish_refresh(self, removal_evidence_complete=True):
        self._refresh_active = False
        self._refresh_completed = True
        self._removal_evidence_complete = removal_evidence_complete
        if removal_evidence_complete:
            self._missing_removal_evidence = set()
        else:
            observed = set(self.observed_versions())
            known = set(self._known)
            self._missing_removal_evidence.update(known - observed)
        return self.removal_candidates()

    def removal_candidates(self):
        observed = set(self.observed_versions())
        result = []
        for collection_id in self._known:
            if collection_id in observed:
                continue
            if self.pending_for(collection_id):
                continue
            result.append(collection_id)
        return result

    def mark_missing_removal_evidence(self, collection_ids=None):
        if collection_ids is None:
            observed = set(self.observed_versions())
            collection_ids = set(self._known) - observed
        for collection_id in collection_ids:
            self._missing_removal_evidence.add(str(collection_id))

    def confirm_removal_evidence(self):
        self._removal_evidence_complete = True
        self._missing_removal_evidence = set()

    def removal_status(self, collection_id):
        collection_id = str(collection_id)
        if collection_id in self._removed:
            return CONFIRMED_REMOVAL
        for record in self.pending_for(collection_id):
            if record.operation == REMOVE:
                return PENDING_REMOVAL
        if collection_id in self._missing_removal_evidence:
            return MISSING_EVIDENCE
        return None

    def is_removal_confirmed(self, collection_id):
        return str(collection_id) in self._removed

    def missing_removal_basis(self, collection_id):
        return self.removal_status(collection_id) == MISSING_EVIDENCE

    def next_round(self):
        self._round += 1
        return self._round

    def to_dict(self):
        return {
            'version': self.STATE_VERSION,
            'sequence': self._sequence,
            'round': self._round,
            'known': copy.deepcopy(self._known),
            'confirmed': {
                key: record.to_dict()
                for key, record in self._confirmed.items()
            },
            'pending': {
                key: record.to_dict() for key, record in self._pending.items()
            },
            'pending_order': list(self._pending_order),
            'removed': {
                key: record.to_dict() for key, record in self._removed.items()
            },
            'last_applied': dict(self._last_applied),
            'cursor': copy.deepcopy(self._cursor),
            'refresh_required': self._refresh_required,
            'refresh': {
                'active': self._refresh_active,
                'completed': self._refresh_completed,
                'observed': copy.deepcopy(self._refresh_observed),
                'removal_evidence_complete': (self._removal_evidence_complete),
                'missing_removal_evidence': sorted(
                    self._missing_removal_evidence
                ),
                'last_roster_change': copy.deepcopy(self._last_roster_change),
            },
        }

    state = property(lambda self: self.to_dict())

    def load_state(self, state):
        if isinstance(state, str):
            try:
                state = json.loads(state)
            except (TypeError, ValueError) as error:
                raise InvalidDeliveryStateError(
                    error_msg=f'Invalid delivery state: {error}'
                )
        if not isinstance(state, dict):
            raise InvalidDeliveryStateError(
                error_msg='Delivery state must be a dictionary.'
            )
        if 'ledger' in state and isinstance(state['ledger'], dict):
            state = state['ledger']
        if 'version' in state and state['version'] != self.STATE_VERSION:
            raise InvalidDeliveryStateError(
                error_msg=(
                    f'Unsupported delivery state version: {state["version"]}'
                )
            )
        self._sequence = int(state.get('sequence', 0))
        self._round = int(state.get('round', 0))
        self._known = {
            str(key): value
            for key, value in (state.get('known') or {}).items()
        }
        self._confirmed = {
            str(key): DeliveryRecord.from_dict(value)
            for key, value in (state.get('confirmed') or {}).items()
        }
        self._pending = {
            str(key): DeliveryRecord.from_dict(value)
            for key, value in (state.get('pending') or {}).items()
        }
        self._pending_order = [
            str(key) for key in (state.get('pending_order') or self._pending)
        ]
        for delivery_id in list(self._pending):
            if delivery_id not in self._pending_order:
                self._pending_order.append(delivery_id)
        self._removed = {
            str(key): DeliveryRecord.from_dict(value)
            for key, value in (state.get('removed') or {}).items()
        }
        self._last_applied = {
            str(key): int(value)
            for key, value in (state.get('last_applied') or {}).items()
        }
        self._cursor = copy.deepcopy(state.get('cursor'))
        self._refresh_required = bool(state.get('refresh_required', False))
        refresh = state.get('refresh') or {}
        self._refresh_active = bool(refresh.get('active', False))
        self._refresh_completed = bool(refresh.get('completed', False))
        self._refresh_observed = [
            [str(collection_id), version]
            for collection_id, version in refresh.get('observed', [])
        ]
        self._removal_evidence_complete = bool(
            refresh.get('removal_evidence_complete', False)
        )
        self._missing_removal_evidence = {
            str(collection_id)
            for collection_id in refresh.get('missing_removal_evidence', [])
        }
        self._last_roster_change = refresh.get('last_roster_change')
        return self

    from_dict = load_state

    @classmethod
    def from_state(cls, state):
        return cls(state=state)

    def clone(self):
        return DeliveryLedger(state=self.to_dict())


def _coerce_record(
    value, delivery_id=None, status=None, sequence=None, round=None, **kwargs
):
    if isinstance(value, DeliveryRecord):
        record = DeliveryRecord.from_dict(value.to_dict())
    elif isinstance(value, dict):
        record = DeliveryRecord.from_dict(value)
    else:
        raise InvalidDeliveryStateError(
            error_msg=f'Unsupported delivery record: {value!r}'
        )
    if delivery_id is not None:
        record.delivery_id = str(delivery_id)
    if status is not None:
        record.status = status
    if sequence is not None:
        record.sequence = sequence
    if round is not None:
        record.round = round
    for key, item in kwargs.items():
        if hasattr(record, key):
            setattr(record, key, item)
    return record


def _as_records(values):
    if isinstance(values, dict):
        values = values.values()
    return list(values)


class AcknowledgedDeliveryPaginator:
    """Small convenience wrapper around a botocore paginator.

    ``paginator`` is a ``botocore.paginate.Paginator``.  The wrapper exposes
    the ledger and forwards the acknowledged delivery configuration to the
    underlying ``paginate`` method.
    """

    def __init__(
        self,
        paginator,
        ledger=None,
        collection_key='CollectionIds',
        version_key='FaceModelVersions',
        refresh=False,
        delivery_id_factory=None,
        **config,
    ):
        self._paginator = paginator
        self.ledger = ledger or DeliveryLedger()
        self._collection_key = collection_key
        self._version_key = version_key
        self._refresh = refresh
        self._delivery_id_factory = delivery_id_factory
        self._config = config
        self._last_paginator = None

    @property
    def state(self):
        return self.ledger.to_dict()

    def paginate(self, **kwargs):
        pagination_config = dict(kwargs.pop('PaginationConfig', {}) or {})
        delivery_config = dict(self._config)
        delivery_config.update(
            {
                'ledger': self.ledger,
                'collection_key': self._collection_key,
                'version_key': self._version_key,
                'refresh': self._refresh,
                'delivery_id_factory': self._delivery_id_factory,
            }
        )
        delivery_config.update(
            pagination_config.pop('AcknowledgedDelivery', {}) or {}
        )
        pagination_config['AcknowledgedDelivery'] = delivery_config
        kwargs['PaginationConfig'] = pagination_config
        self._last_paginator = self._paginator.paginate(**kwargs)
        return self._last_paginator

    def confirm(self, delivery_id):
        return self.ledger.confirm(delivery_id)

    acknowledge = confirm
    ack = confirm

    def begin_refresh(self, observed=None):
        return self.ledger.begin_refresh(observed)

    notify_refresh = begin_refresh

    def removal_status(self, collection_id):
        return self.ledger.removal_status(collection_id)

    @property
    def missing_removal_evidence(self):
        return self.ledger.missing_removal_evidence

    @property
    def confirmed_removals(self):
        return self.ledger.confirmed_removals

    @property
    def resume_token(self):
        if self._last_paginator is not None:
            return self._last_paginator.resume_token
        return None


InventoryPaginator = AcknowledgedDeliveryPaginator
InventorySync = AcknowledgedDeliveryPaginator
AcknowledgedDeliveryLedger = DeliveryLedger
InventoryLedger = DeliveryLedger
Delivery = DeliveryRecord
DeliveryStatus = {
    'pending': PENDING,
    'confirmed': CONFIRMED,
    'missing_evidence': MISSING_EVIDENCE,
    'confirmed_removal': CONFIRMED_REMOVAL,
    'pending_removal': PENDING_REMOVAL,
}
