"""Correction-driven fare ingestion.

This module implements the ingestion state machine used by services that
stream fare corrections as CBOR event streams.  It is intentionally
domain-neutral: waybills and field names are opaque strings, and the only
fields with special treatment are the CBOR null/undefined markers.

Wire model
==========

The first event (``initial-response``) carries the base fare table::

    {
        "R17": {"rate.usd": 10, "fee.usd": 2},
        "R18": {"rate.usd": 20, "fee.usd": 3},
    }

Each correction is split across two events that share a correction
number and may arrive in either order, interleaved with other
corrections:

``Layout``
    Gives the waybill order for the correction.  ``waybills[i]`` is the
    waybill for slot ``i``.  An undefined entry means the waybill for
    that slot has not been read yet; later slots keep their original
    index.

``Patch``
    Gives one field dictionary per slot plus an optional precondition.
    A slot maps full field names (for example ``rate.usd``) to values.
    Inside a slot:

    * CBOR ``null`` clears the field.
    * CBOR ``undefined`` means "not read"; the current amount is kept.
    * A missing key means "not reported"; the current amount is kept.

    Preconditions have the shape
    ``{"waybill": "R18", "field": "fee.usd", "value": 3}`` and are
    evaluated against the amounts produced by earlier correction
    numbers.

``Seal``
    Declares that no more parts will arrive for the given correction
    number or any earlier number.  The settlement table is frozen at
    that point; later corrections continue to update the provisional
    table only.

Usage
=====

Feed parsed events to :class:`CorrectionLedger`::

    ledger = CorrectionLedger()
    for event in events:
        delivery = ledger.feed(event)
        if delivery.changed:
            write(delivery.changes)

Or consume a raw CBOR event stream directly with
:class:`CorrectionStream`::

    for delivery in CorrectionStream(raw_stream):
        for waybill, fields in delivery.changes.items():
            ...

To hand the caller only the fields it wants to write, use the ``claim``
parameter or :meth:`Delivery.claim`::

    claim = ledger.feed(event, claim=['rate.usd'])
    if claim.changed:
        apply(claim.as_dict())

Each claimed result also carries ``applied`` (the correction numbers in
effect for that frame) and ``corrections`` (the audit records for the
corrections completed by that frame), so the caller can verify why a
value changed.

Deliveries are immutable snapshots.  A delivery that was handed out
earlier keeps the state, change set and effective correction set that
existed when it was produced.
"""

import logging
import numbers
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Tuple

from botocore.cbor import is_undefined
from botocore.eventstream import EventStreamBuffer
from botocore.exceptions import EventStreamError

LOG = logging.getLogger(__name__)

# Field states recorded for a correction slot.
SET = 'set'
CLEARED = 'cleared'
NOT_READ = 'not_read'
NOT_REPORTED = 'not_reported'

_INITIAL_RESPONSE = 'initial-response'
_LAYOUT = 'layout'
_PATCH = 'patch'
_SEAL = 'seal'

_ABSENT = object()

_EVENT_KINDS = {
    'initial-response': _INITIAL_RESPONSE,
    'initialresponse': _INITIAL_RESPONSE,
    'initial': _INITIAL_RESPONSE,
    'layout': _LAYOUT,
    'patch': _PATCH,
    'seal': _SEAL,
}

_NUMBER_KEYS = (
    'correction',
    'correctionnumber',
    'correctionid',
    'correctionno',
    'number',
    'seq',
    'sequence',
    'id',
)

_LAYOUT_KEYS = (
    'waybills',
    'waybillorder',
    'waybill_order',
    'order',
    'slots',
    'layout',
    'shipments',
    'consignments',
    'entries',
)

_SLOT_KEYS = (
    'slots',
    'patches',
    'entries',
    'values',
    'deltas',
    'fields',
    'payload',
)

_CONDITION_KEYS = (
    'condition',
    'precondition',
    'requires',
    'when',
    'if',
)

_CONDITION_WAYBILL_KEYS = (
    'waybill',
    'waybillid',
    'shipment',
    'consignment',
    'slotwaybill',
)

_CONDITION_FIELD_KEYS = (
    'field',
    'key',
    'name',
    'attribute',
)

_CONDITION_VALUE_KEYS = (
    'value',
    'amount',
    'equals',
    'is',
    'equal',
)

_SEAL_NUMBER_KEYS = _NUMBER_KEYS + (
    'through',
    'upto',
    'upthrough',
    'seal',
    'sealedthrough',
)

_BASE_KEYS = (
    'base',
    'baserates',
    'rates',
    'waybills',
    'initial',
    'state',
    'fares',
)


def _normalize_key(key):
    return str(key).lower().replace('-', '').replace('_', '')


# Payload members that describe the patch as a whole rather than a slot.
_PATCH_META_KEYS = {
    _normalize_key(alias)
    for alias in _NUMBER_KEYS
    + _CONDITION_KEYS
    + (
        'slotcount',
        'slot_count',
        'count',
        'layout',
        'waybillorder',
        'waybills',
    )
}


def _lookup(mapping, aliases):
    """Return the first value in *mapping* whose key matches an alias."""
    if not isinstance(mapping, Mapping):
        return _ABSENT
    normalized = {_normalize_key(key): value for key, value in mapping.items()}
    for alias in aliases:
        if _normalize_key(alias) in normalized:
            return normalized[_normalize_key(alias)]
    return _ABSENT


def _is_number(value):
    return isinstance(value, numbers.Number) and not isinstance(value, bool)


def _event_kind(name):
    return _EVENT_KINDS.get(_normalize_key(name))


def _looks_like_fare_table(value):
    return bool(value) and all(
        isinstance(fields, Mapping) for fields in value.values()
    )


def _unwrap_payload(value):
    """Unwrap a modeled ``Payload`` member, when present."""
    if isinstance(value, Mapping):
        wrapped = _lookup(value, ('payload',))
        if wrapped is not _ABSENT and len(value) == 1:
            return wrapped
    return value


def _extract_number(payload, aliases=_NUMBER_KEYS):
    value = _lookup(payload, aliases)
    if value is _ABSENT or value is None:
        if _is_number(payload):
            return payload
        raise ValueError(
            'Correction event is missing a correction number: '
            f'{payload!r}'
        )
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        return int(value.strip())
    if not _is_number(value):
        raise ValueError(
            f'Invalid correction number in event payload: {value!r}'
        )
    return value


def _merge_payload(body):
    """Lift members of a nested ``Payload`` structure into *body*."""
    if not isinstance(body, Mapping):
        return body
    nested = _lookup(body, ('payload',))
    if nested is _ABSENT or not isinstance(nested, Mapping):
        return body
    merged = dict(nested)
    for key, value in body.items():
        if _normalize_key(key) == 'payload':
            continue
        merged.setdefault(key, value)
    return merged


def _extract_condition(payload):
    raw = _lookup(payload, _CONDITION_KEYS)
    if raw is _ABSENT or raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError(f'Invalid precondition: {raw!r}')
    if not raw:
        return None
    waybill = _lookup(raw, _CONDITION_WAYBILL_KEYS)
    field_name = _lookup(raw, _CONDITION_FIELD_KEYS)
    value = _lookup(raw, _CONDITION_VALUE_KEYS)
    if waybill is _ABSENT or field_name is _ABSENT or value is _ABSENT:
        raise ValueError(
            'Precondition must specify a waybill, a field and a value: '
            f'{raw!r}'
        )
    return Condition(waybill=waybill, field=field_name, value=value)


@dataclass(frozen=True)
class Condition:
    """A precondition evaluated against earlier corrections."""

    waybill: str
    field: str
    value: Any

    def matches(self, state):
        fields = state.get(self.waybill)
        if fields is None or self.field not in fields:
            return False
        amount = fields[self.field]
        if amount is None:
            return False
        return amount == self.value


@dataclass(frozen=True)
class FieldValue:
    """A single reported field value inside a correction slot."""

    state: str
    value: Any = None

    @property
    def is_set(self):
        return self.state == SET

    @property
    def is_cleared(self):
        return self.state == CLEARED

    @property
    def is_not_read(self):
        return self.state == NOT_READ


@dataclass(frozen=True)
class SlotRecord:
    """Audit record for one slot of a correction."""

    index: int
    waybill: Optional[str]
    fields: Mapping[str, FieldValue] = field(default_factory=dict)
    waybill_undefined: bool = False
    slot_undefined: bool = False

    @property
    def waybill_not_read(self):
        return self.waybill is None or self.slot_undefined

    def state_of(self, field_name):
        """Return the state of *field_name* in this slot."""
        if self.waybill_not_read:
            return NOT_READ
        value = self.fields.get(field_name)
        if value is None:
            return NOT_REPORTED
        return value.state

    def value_of(self, field_name):
        value = self.fields.get(field_name)
        if value is None:
            return _ABSENT
        return value.value


@dataclass(frozen=True)
class CorrectionRecord:
    """Immutable audit view of a completed correction."""

    number: int
    waybills: Tuple[Optional[str], ...]
    slots: Tuple[SlotRecord, ...]
    condition: Optional[Condition]
    applied: bool
    origin: Tuple[str, ...] = ()

    @property
    def condition_met(self):
        return self.condition is None or self.applied

    def slot(self, index):
        return self.slots[index]

    def field_state(self, waybill, field_name):
        """Return the state of a field for *waybill* in this correction."""
        for slot in self.slots:
            if slot.waybill == waybill:
                state = slot.state_of(field_name)
                if state != NOT_REPORTED:
                    return state
        return NOT_REPORTED

    def cleared_fields(self):
        cleared = {}
        for slot in self.slots:
            if slot.waybill is None:
                continue
            for field_name, value in slot.fields.items():
                if value.state == CLEARED:
                    entry = cleared.setdefault(slot.waybill, {})
                    entry[field_name] = slot.index
        return cleared


@dataclass(frozen=True)
class Change:
    """A net change for one field between two deliveries."""

    waybill: str
    field: str
    previous: Any
    current: Any
    was_present: bool = True
    cleared: bool = False
    restored: bool = False

    @property
    def waybill_field(self):
        return self.waybill, self.field


@dataclass(frozen=True)
class Claim:
    """The result of claiming the fields that changed in a delivery."""

    changes: Mapping[str, Mapping[str, Change]]
    applied: frozenset
    corrections: Tuple[CorrectionRecord, ...]
    settlement: Optional[Mapping[str, Mapping[str, Any]]]
    sealed_through: Optional[int]

    @property
    def changed(self):
        return bool(self.changes)

    def fields(self):
        return tuple(
            (waybill, name)
            for waybill, changes in self.changes.items()
            for name in changes
        )

    def as_dict(self, include_cleared=True):
        """Return ``{waybill: {field: amount}}`` for claimed changes.

        Cleared fields are present with a value of ``None`` so callers
        can distinguish "clear it" from "leave it alone".
        """
        result = {}
        for waybill, changes in self.changes.items():
            for name, change in changes.items():
                if change.cleared and not include_cleared:
                    continue
                result.setdefault(waybill, {})[name] = change.current
        return result


@dataclass(frozen=True)
class Delivery:
    """Immutable snapshot produced for one ingested frame."""

    state: Mapping[str, Mapping[str, Any]]
    changes: Mapping[str, Mapping[str, Change]]
    corrections: Tuple[CorrectionRecord, ...]
    applied: frozenset
    settlement: Optional[Mapping[str, Mapping[str, Any]]]
    sealed_through: Optional[int]
    frame: str
    sequence: int
    seal_updated: bool = False

    @property
    def changed(self):
        return bool(self.changes)

    def claim(self, fields=None):
        """Claim the net changes in this delivery.

        :param fields: an optional iterable of field names (for example
            ``['rate.usd']``) restricting which changed fields are
            claimed.  ``None`` claims every changed field.
        """
        selected = None
        if fields is not None:
            selected = {str(name) for name in fields}
        changes = {}
        for waybill, waybill_changes in self.changes.items():
            for name, change in waybill_changes.items():
                if selected is not None and name not in selected:
                    continue
                changes.setdefault(waybill, {})[name] = change
        return Claim(
            changes=changes,
            applied=self.applied,
            corrections=self.corrections,
            settlement=self.settlement,
            sealed_through=self.sealed_through,
        )

    def field(self, waybill, name):
        """Return the amount currently held for a waybill field."""
        return self.state.get(waybill, {}).get(name)

    def __getitem__(self, waybill):
        return self.state[waybill]

    # Common names for the same claimed delta.
    def take(self, fields=None):
        return self.claim(fields=fields)

    def updates(self, fields=None):
        return self.claim(fields=fields)

    def delta(self, fields=None):
        return self.claim(fields=fields)


@dataclass
class _Correction:
    number: int
    waybills: Tuple[Optional[str], ...]
    slots: Tuple[Mapping[str, FieldValue], ...]
    condition: Optional[Condition]
    origin: Tuple[str, ...]
    undefined_slots: Tuple[bool, ...] = ()

    def record(self, applied):
        slot_records = []
        for index, waybill in enumerate(self.waybills):
            values = dict(self.slots[index]) if index < len(self.slots) else {}
            slot_undefined = (
                index < len(self.undefined_slots)
                and self.undefined_slots[index]
            )
            slot_records.append(
                SlotRecord(
                    index=index,
                    waybill=waybill,
                    fields=values,
                    waybill_undefined=waybill is None,
                    slot_undefined=slot_undefined,
                )
            )
        return CorrectionRecord(
            number=self.number,
            waybills=self.waybills,
            slots=tuple(slot_records),
            condition=self.condition,
            applied=applied,
            origin=self.origin,
        )


@dataclass
class _PartialCorrection:
    layout: Any = None
    patch: Any = None
    origin: Tuple[str, ...] = ()


def _copy_state(state):
    return {
        waybill: dict(fields) for waybill, fields in state.items()
    }


def _state_diff(previous, current):
    changes = {}
    waybills = list(previous)
    for waybill in current:
        if waybill not in previous:
            waybills.append(waybill)
    for waybill in waybills:
        old_fields = previous.get(waybill, {})
        new_fields = current.get(waybill, {})
        names = list(old_fields)
        for name in new_fields:
            if name not in old_fields:
                names.append(name)
        for name in names:
            old = old_fields.get(name, _ABSENT)
            new = new_fields.get(name, _ABSENT)
            if old is _ABSENT and new is _ABSENT:
                continue
            if old is not _ABSENT and new is not _ABSENT and old == new:
                continue
            changes.setdefault(waybill, {})[name] = Change(
                waybill=waybill,
                field=name,
                previous=None if old is _ABSENT else old,
                current=None if new is _ABSENT else new,
                was_present=old is not _ABSENT,
                cleared=new is None,
            )
    return changes


def _mark_restored(changes, base):
    marked = {}
    for waybill, waybill_changes in changes.items():
        base_fields = base.get(waybill, {})
        updated = {}
        for name, change in waybill_changes.items():
            if (
                not change.cleared
                and name in base_fields
                and base_fields[name] == change.current
            ):
                updated[name] = Change(
                    waybill=change.waybill,
                    field=change.field,
                    previous=change.previous,
                    current=change.current,
                    was_present=change.was_present,
                    cleared=False,
                    restored=True,
                )
            else:
                updated[name] = change
        marked[waybill] = updated
    return marked


def _normalize_slots(payload):
    raw_slots = _lookup(payload, _SLOT_KEYS)
    if raw_slots is _ABSENT:
        if isinstance(payload, (list, tuple)):
            raw_slots = payload
        elif isinstance(payload, Mapping):
            # A flat single-slot patch: {"correction": 1, "rate.usd": 12}.
            fields = {
                key: value
                for key, value in payload.items()
                if _normalize_key(key) not in _PATCH_META_KEYS
            }
            raw_slots = [fields] if fields else []
        else:
            raw_slots = []
    if isinstance(raw_slots, Mapping):
        raw_slots = [raw_slots]
    if not isinstance(raw_slots, (list, tuple)):
        raise ValueError(f'Invalid correction slots: {raw_slots!r}')
    normalized = []
    for raw_slot in raw_slots:
        if is_undefined(raw_slot) or raw_slot is None:
            normalized.append((True, {}))
            continue
        if not isinstance(raw_slot, Mapping):
            raise ValueError(f'Invalid correction slot: {raw_slot!r}')
        values = {}
        for field_name, raw_value in raw_slot.items():
            if is_undefined(raw_value):
                values[field_name] = FieldValue(NOT_READ)
            elif raw_value is None:
                values[field_name] = FieldValue(CLEARED)
            else:
                values[field_name] = FieldValue(SET, raw_value)
        normalized.append((False, values))
    return tuple(normalized)


def _normalize_layout(payload):
    raw_waybills = _lookup(payload, _LAYOUT_KEYS)
    if raw_waybills is _ABSENT:
        if isinstance(payload, (list, tuple)):
            raw_waybills = payload
        else:
            raise ValueError(
                f'Layout event is missing its waybill order: {payload!r}'
            )
    if not isinstance(raw_waybills, (list, tuple)):
        raise ValueError(f'Invalid waybill order: {raw_waybills!r}')
    waybills = []
    for waybill in raw_waybills:
        if is_undefined(waybill) or waybill is None:
            waybills.append(None)
        else:
            waybills.append(waybill)
    return tuple(waybills)


def _normalize_patch(payload):
    normalized = _normalize_slots(payload)
    slots = tuple(values for _, values in normalized)
    undefined = tuple(
        is_undefined_slot for is_undefined_slot, _ in normalized
    )
    raw_condition = _lookup(payload, _CONDITION_KEYS)
    condition = (
        _extract_condition(payload)
        if raw_condition is not _ABSENT
        else None
    )
    return slots, undefined, condition


class CorrectionLedger:
    """Replays fare corrections into provisional and settlement tables."""

    def __init__(self, base=None):
        self._base = {}
        self._state = {}
        self._sealed_state = None
        self._sealed_applied = frozenset()
        self._sealed_through = None
        self._partials = {}
        self._corrections = {}
        self._evaluated = {}
        self._applied = frozenset()
        self._sequence = 0
        if base is not None:
            self.set_base(base)

    # -- base handling -------------------------------------------------
    def set_base(self, base):
        """Install the base fare table from the initial response."""
        base = _unwrap_payload(base)
        base = self._extract_base(base)
        self._base = self._normalize_base(base)
        if self._sealed_state is not None:
            raise ValueError(
                'Cannot replace the base table after the ledger is sealed'
            )
        self._recompute()
        return self._delivery('initial-response')

    def _extract_base(self, base):
        if isinstance(base, Mapping):
            nested = _lookup(base, _BASE_KEYS)
            if (
                nested is not _ABSENT
                and isinstance(nested, Mapping)
                and _looks_like_fare_table(nested)
            ):
                return nested
        return base

    def _normalize_base(self, base):
        if base is None:
            return {}
        if not isinstance(base, Mapping):
            raise ValueError(f'Invalid base fare table: {base!r}')
        normalized = {}
        for waybill, fields in base.items():
            if not isinstance(fields, Mapping):
                raise ValueError(
                    f'Invalid base fare entry for {waybill!r}: {fields!r}'
                )
            normalized[waybill] = dict(fields)
        return normalized

    # -- ingestion -----------------------------------------------------
    def feed(self, event, payload=_ABSENT, claim=None):
        """Ingest one frame and return its :class:`Delivery`.

        ``event`` may be a parsed event dict such as
        ``{'Layout': {...}}``, a ``(name, payload)`` pair, or an event
        name together with a separate *payload* argument.

        ``claim`` controls the return value: ``None`` returns the full
        delivery, ``'changes'`` (or ``True``) returns
        ``delivery.claim()`` and an iterable of field names returns
        ``delivery.claim(fields=...)``.
        """
        name, body = self._split_event(event, payload)
        self._sequence += 1
        kind = _event_kind(name)
        if kind is None:
            raise ValueError(f'Unknown correction event: {name!r}')
        if kind == _INITIAL_RESPONSE:
            delivery = self._handle_initial(body)
        elif kind == _LAYOUT:
            delivery = self._handle_part(kind, body)
        elif kind == _PATCH:
            delivery = self._handle_part(kind, body)
        else:
            delivery = self._handle_seal(body)
        return self._apply_claim(delivery, claim)

    ingest = feed

    def process(self, event, payload=_ABSENT, claim=None):
        return self.feed(event, payload, claim=claim)

    def _apply_claim(self, delivery, claim):
        if claim is None:
            return delivery
        if claim is True or claim == 'changes':
            return delivery.claim()
        if claim == 'state':
            return delivery
        return delivery.claim(fields=claim)

    def _split_event(self, event, payload):
        if payload is not _ABSENT:
            if not isinstance(event, str):
                raise ValueError(
                    'Event name must be a string when a payload is given'
                )
            return event, self._unwrap_body(payload)
        if isinstance(event, (tuple, list)) and len(event) == 2:
            return event[0], self._unwrap_body(event[1])
        if not isinstance(event, Mapping):
            raise ValueError(f'Invalid correction event: {event!r}')
        # Support a single event-type key, e.g. {'Layout': {...}}.
        if len(event) == 1:
            name, body = next(iter(event.items()))
            if _event_kind(name) is not None:
                return name, self._unwrap_body(body)
        # Support {'eventType': 'Layout', 'payload': {...}}.
        type_name = _lookup(event, ('eventtype', 'event-type', 'type', 'name'))
        if type_name is not _ABSENT and _event_kind(type_name) is not None:
            body = _lookup(event, ('payload', 'body', 'data'))
            return type_name, self._unwrap_body(
                None if body is _ABSENT else body
            )
        raise ValueError(
            f'Unable to determine the correction event: {event!r}'
        )

    def _unwrap_body(self, body):
        body = _unwrap_payload(body)
        return _merge_payload(body)

    def _split_part_body(self, kind, body):
        """Normalize a Layout/Patch body, lifting a modeled Payload member.

        In the modeled shape ``Payload`` is a structure member, so a
        ``Patch`` body may look like ``{"correction": 42, "Payload":
        {"slots": [...]}}``.  Lift the payload members next to the
        correction number while leaving any explicit outer slot list
        untouched.
        """
        if not isinstance(body, Mapping):
            return body
        nested = _lookup(body, ('payload',))
        if nested is _ABSENT or not isinstance(nested, Mapping):
            return body
        merged = {
            key: value
            for key, value in body.items()
            if _normalize_key(key) != 'payload'
        }
        for key, value in nested.items():
            merged.setdefault(key, value)
        return merged

    def _handle_initial(self, body):
        base = self._extract_base(body)
        self._base = self._normalize_base(base)
        if self._sealed_state is None:
            self._recompute()
        return self._delivery('initial-response')

    def _handle_part(self, kind, body):
        body = self._split_part_body(kind, body)
        number = _extract_number(body)
        if self._is_sealed(number):
            LOG.info(
                'Ignoring %s for sealed correction %s', kind, number
            )
            return self._delivery(kind)
        partial = self._partials.setdefault(number, _PartialCorrection())
        if kind == _LAYOUT:
            partial.layout = _normalize_layout(body)
        else:
            partial.patch = _normalize_patch(body)
        if kind not in partial.origin:
            partial.origin = partial.origin + (kind,)
        if partial.layout is not None and partial.patch is not None:
            slots, undefined_slots, condition = partial.patch
            correction = _Correction(
                number=number,
                waybills=partial.layout,
                slots=slots,
                undefined_slots=undefined_slots,
                condition=condition,
                origin=partial.origin,
            )
            del self._partials[number]
            self._corrections[number] = correction
            self._recompute(newly_completed=(number,))
        return self._delivery(kind)

    def _is_sealed(self, number):
        return (
            self._sealed_through is not None
            and number <= self._sealed_through
        )

    def _handle_seal(self, body):
        body = self._unwrap_body(body)
        if isinstance(body, Mapping):
            number = _extract_number(body, _SEAL_NUMBER_KEYS)
        elif _is_number(body):
            number = body
        else:
            raise ValueError(f'Invalid seal event: {body!r}')
        if self._sealed_through is not None:
            if number <= self._sealed_through:
                return self._delivery('seal')
            return self._advance_seal(number)
        self._sealed_state, self._sealed_applied, self._evaluated = (
            self._replay(self._base, self._corrections, maximum=number)
        )
        self._sealed_through = number
        self._prune_sealed()
        self._recompute()
        return self._delivery('seal', seal_updated=True)

    def _advance_seal(self, number):
        candidates = {
            num: correction
            for num, correction in self._corrections.items()
            if num <= number
        }
        state, applied, evaluated = self._replay(
            self._sealed_state, candidates, maximum=number
        )
        self._sealed_state = state
        self._sealed_applied = self._sealed_applied | frozenset(applied)
        self._sealed_through = number
        self._prune_sealed()
        self._recompute()
        return self._delivery('seal', seal_updated=True)

    def _prune_sealed(self):
        sealed = self._sealed_through
        self._corrections = {
            number: correction
            for number, correction in self._corrections.items()
            if number > sealed
        }
        self._partials = {
            number: partial
            for number, partial in self._partials.items()
            if number > sealed
        }

    # -- evaluation ----------------------------------------------------
    def _replay(self, base, corrections, maximum=None):
        state = _copy_state(base)
        applied = set()
        evaluated = {}
        for number in sorted(corrections):
            if maximum is not None and number > maximum:
                continue
            correction = corrections[number]
            if correction.condition is not None and not (
                correction.condition.matches(state)
            ):
                evaluated[number] = False
                continue
            for slot_index, waybill in enumerate(correction.waybills):
                if waybill is None:
                    continue
                if (
                    slot_index < len(correction.undefined_slots)
                    and correction.undefined_slots[slot_index]
                ):
                    continue
                slot = (
                    correction.slots[slot_index]
                    if slot_index < len(correction.slots)
                    else {}
                )
                for field_name, field_value in slot.items():
                    if field_value.state == NOT_READ:
                        continue
                    fields = state.setdefault(waybill, {})
                    if field_value.state == CLEARED:
                        fields[field_name] = None
                    else:
                        fields[field_name] = field_value.value
            applied.add(number)
            evaluated[number] = True
        return state, frozenset(applied), evaluated

    def _recompute(self, newly_completed=()):
        previous = getattr(self, '_state', {})
        base = (
            self._sealed_state
            if self._sealed_state is not None
            else self._base
        )
        self._state, applied, evaluated = self._replay(
            base, self._corrections
        )
        if self._sealed_state is not None:
            self._applied = frozenset(self._sealed_applied | applied)
        else:
            self._applied = applied
        self._evaluated = dict(evaluated)
        changes = _state_diff(previous, self._state)
        self._last_changes = _mark_restored(changes, self._base)
        self._last_completed = tuple(newly_completed)

    def _delivery(self, frame, seal_updated=False):
        corrections = []
        completed = getattr(self, '_last_completed', ())
        for number in completed:
            correction = self._corrections.get(number)
            if correction is None:
                continue
            corrections.append(
                correction.record(self._evaluated.get(number, False))
            )
        changes = getattr(self, '_last_changes', {})
        delivery = Delivery(
            state=_copy_state(self._state),
            changes={
                waybill: dict(waybill_changes)
                for waybill, waybill_changes in changes.items()
            },
            corrections=tuple(corrections),
            applied=frozenset(self._applied),
            settlement=self._settlement_snapshot(),
            sealed_through=self._sealed_through,
            frame=frame,
            sequence=self._sequence,
            seal_updated=seal_updated,
        )
        # A frame's change set is consumed once; later frames start fresh.
        self._last_changes = {}
        self._last_completed = ()
        return delivery

    def _settlement_snapshot(self):
        if self._sealed_state is None:
            return None
        return _copy_state(self._sealed_state)

    # -- inspection ----------------------------------------------------
    @property
    def state(self):
        """The current provisional fare table."""
        return _copy_state(self._state)

    @property
    def settlement(self):
        """The frozen settlement table, or ``None`` before sealing."""
        return self._settlement_snapshot()

    @property
    def sealed_through(self):
        return self._sealed_through

    @property
    def provisional(self):
        """The current provisional fare table."""
        return self.state

    @property
    def provisional_table(self):
        return self.state

    @property
    def settlement_table(self):
        return self.settlement

    @property
    def applied_corrections(self):
        return self.applied

    @property
    def applied(self):
        """Correction numbers currently in effect."""
        return frozenset(self._applied)

    @property
    def corrections(self):
        """Audit records for corrections still retained in memory."""
        return tuple(
            self._corrections[number].record(
                self._evaluated.get(number, False)
            )
            for number in sorted(self._corrections)
        )

    @property
    def pending(self):
        """Correction numbers with only one of Layout/Patch received."""
        return frozenset(self._partials)


def _iter_chunks(raw_stream):
    if hasattr(raw_stream, 'stream'):
        yield from raw_stream.stream()
        return
    if hasattr(raw_stream, 'read'):
        while True:
            chunk = raw_stream.read(1024)
            if not chunk:
                return
            yield chunk
        return
    yield from raw_stream


def _is_parsed_event_stream(value):
    return (
        not hasattr(value, 'stream')
        and not hasattr(value, 'read')
        and hasattr(value, '__iter__')
    )


class CorrectionStream:
    """Consume a raw CBOR event stream as correction deliveries.

    The stream handles the ``initial-response``, ``Layout``, ``Patch``
    and ``Seal`` event types.  Service error events raise
    :class:`~botocore.exceptions.EventStreamError` exactly like
    :class:`~botocore.eventstream.EventStream`; deliveries produced
    before the error remain valid snapshots.
    """

    def __init__(
        self,
        raw_stream,
        ledger=None,
        operation_name=None,
        only_changes=False,
    ):
        self._raw_stream = raw_stream
        self._ledger = ledger if ledger is not None else CorrectionLedger()
        self._operation_name = operation_name
        self._only_changes = only_changes
        self._parser = _create_payload_parser()

    @property
    def ledger(self):
        return self._ledger

    def __iter__(self):
        if _is_parsed_event_stream(self._raw_stream):
            yield from self._iter_parsed(self._raw_stream)
            return
        buffer = EventStreamBuffer()
        for chunk in _iter_chunks(self._raw_stream):
            buffer.add_data(chunk)
            for message in buffer:
                delivery = self._handle_message(message)
                if delivery is None:
                    continue
                if self._only_changes and not (
                    delivery.changed or delivery.seal_updated
                ):
                    continue
                yield delivery

    def _iter_parsed(self, stream):
        for event in stream:
            try:
                delivery = self._ledger.feed(event)
            except EventStreamError:
                raise
            if self._only_changes and not (
                delivery.changed or delivery.seal_updated
            ):
                continue
            yield delivery

    def _handle_message(self, message):
        headers = message.headers
        message_type = headers.get(':message-type')
        if message_type in ('error', 'exception'):
            raise EventStreamError(
                self._error_response(headers, message.payload),
                self._operation_name or '',
            )
        event_type = headers.get(':event-type')
        if event_type is None:
            return None
        payload = self._parse_payload(message.payload)
        return self._ledger.feed(event_type, payload)

    def _error_response(self, headers, payload):
        message = headers.get(':error-message', '')
        if not message and payload:
            try:
                parsed = self._parse_payload(payload)
            except Exception:
                parsed = None
            if isinstance(parsed, Mapping):
                message = parsed.get(
                    'message', parsed.get('Message', '')
                )
        return {
            'Error': {
                'Code': headers.get(
                    ':error-code', headers.get(':exception-type', '')
                ),
                'Message': message,
            }
        }

    def _parse_payload(self, payload):
        from botocore.parsers import ResponseParserError

        if not payload:
            return {}
        stream = self._parser.get_peekable_stream_from_bytes(payload)
        try:
            return self._parser.parse_data_item(stream)
        except ResponseParserError:
            raise


def _create_payload_parser():
    from botocore.parsers import PreservingEventStreamCBORParser

    return PreservingEventStreamCBORParser()


# -- convenience aliases -------------------------------------------------
# These names describe the same concepts and are provided so callers can
# use the vocabulary that fits their integration.
FareLedger = CorrectionLedger
Ledger = CorrectionLedger
CorrectionIngestor = CorrectionLedger
IngestStream = CorrectionStream
IngestionResult = Delivery
DeliveryResult = Delivery
CorrectionDelta = Delivery
ClaimedChanges = Claim
CorrectionAudit = CorrectionRecord


def ingest_events(events, base=None, fields=None):
    """Feed parsed events and return the final provisional state.

    :param events: an iterable of events accepted by
        :meth:`CorrectionLedger.feed`.
    :param base: an optional base fare table; when omitted the stream's
        ``initial-response`` event must provide it.
    :param fields: an optional iterable of field names to restrict the
        returned value to.  When omitted the full ``{waybill: {field:
        amount}}`` table is returned.
    """
    ledger = CorrectionLedger(base)
    last = None
    for event in events:
        last = ledger.feed(event)
    state = ledger.state
    if fields is None:
        return state
    selected = {str(name) for name in fields}
    return {
        waybill: {
            name: amount
            for name, amount in waybill_fields.items()
            if name in selected
        }
        for waybill, waybill_fields in state.items()
    }
