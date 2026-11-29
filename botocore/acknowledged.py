"""Acknowledged delivery iterator for inventory-style pagination.

This module implements the opt-in ``AcknowledgedDelivery`` pagination mode.
It is layered on top of the ordinary paginator: when the mode is not
requested, ``botocore.paginate`` keeps its existing behavior.
"""

import copy

import jmespath

from botocore.delivery import (
    ADD,
    MODIFY,
    REMOVE,
    DeliveryLedger,
    _version_key,
)
from botocore.paginate import TokenDecoder, TokenEncoder

NORMAL = 'normal'
REFRESH = 'refresh'
REMOVALS = 'removals'
DONE = 'done'


class AcknowledgedDeliveryPageIterator:
    """Yield idempotent deliveries for an inventory listing.

    The iterator is selected with
    ``PaginationConfig={'AcknowledgedDelivery': ...}``.  Each yielded page
    contains a ``Deliveries`` list.  A caller hands every delivery to its
    writer and then acknowledges it through :meth:`confirm` (or by confirming
    on the supplied ``DeliveryLedger``).

    ``NextToken`` is an opaque caller-saved resume token.  It contains the
    delivery ledger, the inventory reading position, and any refresh state.
    Passing it back as ``PaginationConfig['StartingToken']`` resumes exactly
    where the previous batch stopped.

    Delivery rules:

    * If a round starts with pending deliveries, it re-sends up to
      ``MaxItems`` of them using their original delivery ids and stops.  New
      work starts in a later round after acknowledgment.
    * Additions, revisions, removals, and pending re-sends all count toward
      ``MaxItems``.
    * A refresh reads and validates one page at a time.  A page whose paired
      arrays differ in length is not delivered at all and provides no removal
      evidence.  Removals are produced only after the entire listing has been
      read and every page has been valid.
    """

    def __init__(
        self,
        method,
        input_tokens,
        output_tokens,
        more_results,
        result_keys,
        non_aggregate_keys,
        limit_key,
        max_items,
        starting_token,
        page_size,
        op_kwargs,
        config=None,
    ):
        self._method = method
        self._input_tokens = list(input_tokens)
        self._output_tokens = list(output_tokens)
        self._more_results = more_results
        self._result_keys = result_keys
        self._non_aggregate_key_exprs = non_aggregate_keys
        self._non_aggregate_part = {}
        self._limit_key = limit_key
        self._max_items = max_items
        self._page_size = page_size
        self._op_kwargs = dict(op_kwargs)
        self._encoder = TokenEncoder()
        self._decoder = TokenDecoder()
        config = self._normalize_config(config)
        self._collection_key = config.get('collection_key', 'CollectionIds')
        self._version_key = config.get('version_key', 'FaceModelVersions')
        self._strict = bool(config.get('strict', True))
        self._delivery_id_factory = config.get('delivery_id_factory')
        self._writer = (
            config.get('writer')
            or config.get('sink')
            or config.get('deliver')
            or config.get('on_delivery')
        )
        self._auto_confirm = bool(config.get('auto_confirm', False))
        self._explicit_ledger = config.get('ledger') is not None
        self._ledger = config.get('ledger')
        if self._ledger is None:
            self._ledger = DeliveryLedger(state=config.get('state'))
        self._refresh_requested = bool(config.get('refresh', False))
        self._resume_token = None
        self._cursor = None
        self._finished = False
        self._resumed = False
        self._load_starting_token(starting_token)

    @staticmethod
    def _normalize_config(config):
        if config is None or config is False:
            return {}
        if config is True:
            return {}
        if isinstance(config, str):
            return {}
        if isinstance(config, DeliveryLedger):
            return {'ledger': config}
        if isinstance(config, dict):
            return dict(config)
        result = {}
        for name in (
            'ledger',
            'state',
            'collection_key',
            'version_key',
            'strict',
            'delivery_id_factory',
            'refresh',
            'writer',
            'sink',
            'deliver',
            'on_delivery',
            'auto_confirm',
        ):
            if hasattr(config, name):
                result[name] = getattr(config, name)
        return result

    @property
    def ledger(self):
        return self._ledger

    @property
    def state(self):
        return self._ledger.to_dict()

    @property
    def result_keys(self):
        return self._result_keys

    @property
    def non_aggregate_part(self):
        return self._non_aggregate_part

    @property
    def resume_token(self):
        return self._resume_token

    @property
    def token(self):
        return self._encode()

    @property
    def deliveries(self):
        return self._ledger.pending_deliveries

    @property
    def pending_deliveries(self):
        return self._ledger.pending_deliveries

    @property
    def confirmed_deliveries(self):
        return self._ledger.confirmed_deliveries

    def confirm(self, delivery_id):
        return self._ledger.confirm(delivery_id)

    acknowledge = confirm
    ack = confirm
    confirm_delivery = confirm

    def begin_refresh(self, observed=None):
        return self._ledger.begin_refresh(observed)

    notify_refresh = begin_refresh

    def _decode(self, token):
        if isinstance(token, dict):
            return token
        if token is None:
            return None
        try:
            return self._decoder.decode(token)
        except (TypeError, ValueError):
            return token

    def _new_cursor(self, mode=NORMAL):
        return {
            'mode': mode,
            'phase': 'read',
            'service_token': None,
            'page_roster': None,
            'index': 0,
            'pass_observed': [],
            'observed': [],
            'incomplete': False,
            'removal_evidence_complete': False,
            'removal_plan': [],
            'removal_offset': 0,
            'roster_change': None,
        }

    def _load_starting_token(self, token):
        decoded = self._decode(token)
        embedded_state = None
        cursor = None
        if isinstance(decoded, dict):
            embedded_state = decoded.get('boto_delivery_state')
            cursor = decoded.get('boto_delivery_cursor')
        resumed = False
        if embedded_state is not None:
            if not self._explicit_ledger:
                self._ledger.load_state(embedded_state)
            if cursor:
                self._cursor = copy.deepcopy(cursor)
                resumed = True
        elif isinstance(decoded, dict):
            self._cursor = self._new_cursor()
            self._cursor['service_token'] = {
                name: value
                for name, value in decoded.items()
                if name in self._input_tokens
            }
        elif decoded is not None:
            self._cursor = self._new_cursor()
            self._cursor['service_token'] = {self._input_tokens[0]: decoded}
        else:
            stored = self._ledger.cursor
            if stored:
                self._cursor = copy.deepcopy(stored)
                resumed = True
        if not self._cursor:
            self._cursor = self._new_cursor()
        default = self._new_cursor()
        for key, value in default.items():
            self._cursor.setdefault(key, value)
        resuming_refresh = bool(
            resumed and self._cursor.get('mode') == REFRESH
        )
        if resuming_refresh:
            self._resumed = True
            return
        if self._refresh_requested or self._ledger.refresh_required:
            self._start_refresh()
        elif resumed:
            self._resumed = True

    def _start_refresh(self, roster_change=None):
        self._ledger.begin_refresh()
        self._cursor = self._new_cursor(REFRESH)
        if roster_change:
            self._ledger.report_roster_change(
                roster_change['collection_id'],
                roster_change['previous_version'],
                roster_change['face_model_version'],
            )
            self._cursor['roster_change'] = roster_change
            self._ledger.require_refresh()

    def _enter_refresh(self, roster_change=None):
        self._start_refresh(roster_change=roster_change)

    def _encode(self):
        self._ledger.set_cursor(self._cursor)
        self._resume_token = self._encoder.encode(
            {
                'boto_delivery_state': self._ledger.to_dict(),
                'boto_delivery_cursor': copy.deepcopy(self._cursor),
            }
        )
        return self._resume_token

    def _request(self, token):
        kwargs = dict(self._op_kwargs)
        if self._page_size is not None and self._limit_key is not None:
            kwargs[self._limit_key] = self._page_size
        for name, value in (token or {}).items():
            if value is not None:
                kwargs[name] = value
            elif name in kwargs:
                del kwargs[name]
        return self._method(**kwargs)

    def _page_items(self, response):
        collections = jmespath.compile(self._collection_key).search(response)
        versions = jmespath.compile(self._version_key).search(response)
        if collections is None:
            collections = []
        if versions is None:
            versions = []
        return collections, versions

    def _next_token(self, response):
        token = {}
        for output, input_name in zip(self._output_tokens, self._input_tokens):
            token[input_name] = output.search(response) or None
        if all(value is None for value in token.values()):
            return None
        return token

    def _has_more(self, response):
        if self._more_results is None:
            return True
        return bool(self._more_results.search(response))

    @staticmethod
    def _snapshot(collections, versions):
        return [
            [str(collection), version]
            for collection, version in zip(collections, versions)
        ]

    def _roster_change_between(self, previous, current):
        if previous is None:
            return None
        previous_map = {item[0]: item[1] for item in previous}
        for collection, version in current:
            old = previous_map.get(collection)
            if old is None:
                continue
            if _version_key(old) == _version_key(version):
                continue
            if collection in self._ledger.known:
                return self._ledger.report_roster_change(
                    collection, old, version
                )
        current_map = {item[0]: item[1] for item in current}
        for collection, known in self._ledger.known.items():
            version = current_map.get(collection)
            if version is None:
                continue
            if _version_key(known) != _version_key(version):
                return self._ledger.report_roster_change(
                    collection, known, version
                )
        return None

    def _page_compatible(self, previous, current):
        if previous is None:
            return True
        if len(previous) != len(current):
            return False
        for (old_id, old_version), (new_id, new_version) in zip(
            previous, current
        ):
            if old_id != new_id:
                return False
            if _version_key(old_version) != _version_key(new_version):
                if old_id in self._ledger.known:
                    return False
        return True

    def _pending(self):
        return list(self._ledger.pending_deliveries)

    def _known_version_change(self, current_roster):
        for collection, version in current_roster:
            known = self._ledger.known_version(collection)
            if known is None:
                continue
            if _version_key(known) != _version_key(version):
                return self._ledger.report_roster_change(
                    collection, known, version
                )
        return None

    def _payload(
        self,
        deliveries,
        *,
        mode,
        incomplete=False,
        refresh=False,
        roster_change=None,
        removal_evidence_complete=None,
        **extra,
    ):
        if removal_evidence_complete is None:
            removal_evidence_complete = self._ledger.removal_evidence_complete
        missing = set(self._ledger.missing_removal_evidence)
        if not removal_evidence_complete:
            observed = set(self._ledger.observed_versions())
            missing.update(set(self._ledger.known_collections) - observed)
        state = self._ledger.to_dict()
        payload = {
            'Deliveries': list(deliveries),
            'deliveries': list(deliveries),
            'PendingDeliveries': self._ledger.pending_deliveries,
            'pending_deliveries': self._ledger.pending_deliveries,
            'ConfirmedDeliveries': self._ledger.confirmed_deliveries,
            'DeliveryState': state,
            'State': state,
            'Phase': mode,
            'Refresh': bool(refresh),
            'RefreshRequired': bool(self._ledger.refresh_required),
            'PageIncomplete': bool(incomplete),
            'RemovalEvidenceComplete': bool(removal_evidence_complete),
            'MissingRemovalEvidence': sorted(missing),
            'ConfirmedRemoval': sorted(self._ledger.confirmed_removals),
            'RosterChange': roster_change,
            'InventoryChanged': bool(roster_change),
        }
        payload.update(extra)
        return payload

    def _yield_page(self, deliveries, **kwargs):
        self._deliver_to_writer(deliveries)
        self._ledger.set_cursor(self._cursor)
        payload = self._payload(deliveries, **kwargs)
        payload['NextToken'] = self._encode()
        payload['ResumeToken'] = payload['NextToken']
        return payload

    def _deliver_to_writer(self, deliveries):
        if not deliveries:
            return
        handler = self._writer
        if handler is None:
            return
        for delivery in deliveries:
            if callable(handler):
                result = handler(delivery)
            else:
                result = handler.deliver(delivery)
            if result is True or self._auto_confirm:
                self._ledger.confirm(delivery.delivery_id)

    def _register(self, operation, collection, version=None, previous=None):
        delivery_id = None
        if self._delivery_id_factory is not None:
            delivery_id = self._delivery_id_factory(
                operation, collection, version
            )
        if operation == REMOVE:
            face_model_version = previous
        else:
            face_model_version = version
        record, _ = self._ledger.register_change(
            operation,
            collection,
            face_model_version=face_model_version,
            previous_version=previous,
            delivery_id=delivery_id,
        )
        return record

    def _change_for(self, collection, version):
        if self._ledger.has_pending_for_version(collection, version):
            return None
        known = self._ledger.known_version(collection)
        if known is None:
            return (ADD, collection, version, None)
        if _version_key(known) == _version_key(version):
            return None
        return (MODIFY, collection, version, known)

    def _removal_for(self, collection):
        if self._ledger.is_removal_confirmed(collection):
            return None
        if self._ledger.pending_for(collection):
            return None
        previous = self._ledger.known_version(collection)
        if previous is None:
            return None
        return (REMOVE, collection, previous, previous)

    def __iter__(self):
        if self._finished:
            return
        yield from self._run()
        self._finished = True

    def _pending_page(self, pending):
        limit = self._max_items
        batch = pending if limit is None else pending[:limit]
        mode = self._cursor.get('mode', NORMAL)
        return self._yield_page(
            batch,
            mode=mode,
            refresh=mode == REFRESH,
            incomplete=self._cursor.get('incomplete', False),
            removal_evidence_complete=self._cursor.get(
                'removal_evidence_complete'
            ),
        )

    def _run(self):
        quota = self._max_items
        emitted_any = False
        pending = self._pending()
        if pending:
            batch = pending if quota is None else pending[:quota]
            yield self._pending_page(batch)
            # New work may proceed in the same round only when every pending
            # delivery was acknowledged while it was being handed off.
            if self._pending():
                return
            if quota is not None:
                quota -= len(batch)
                if quota == 0:
                    return
        while True:
            mode = self._cursor.get('mode', NORMAL)
            phase = self._cursor.get('phase', 'read')
            if phase == DONE:
                if not emitted_any:
                    yield self._yield_page(
                        [],
                        mode=mode,
                        refresh=mode == REFRESH,
                    )
                return
            if phase == 'deliver_removals':
                batch, done = self._removals_batch(quota)
                if batch:
                    quota = None if quota is None else quota - len(batch)
                    emitted_any = True
                    yield self._yield_page(
                        batch,
                        mode=mode,
                        refresh=mode == REFRESH,
                        removal_evidence_complete=True,
                        HasMoreDeliveries=not done,
                        HasMore=not done,
                    )
                if done:
                    self._cursor['phase'] = DONE
                    self._ledger.clear_cursor()
                    continue
                if quota == 0:
                    return
                continue
            if mode == REFRESH:
                step = self._refresh_page_step(quota)
            else:
                step = self._normal_page_step(quota)
            page = step.get('page')
            if page is not None:
                if page.get('Deliveries'):
                    emitted_any = True
                    count = len(page['Deliveries'])
                    quota = None if quota is None else quota - count
                yield page
            if step.get('stop'):
                return
            if quota == 0:
                return

    def _normal_page_step(self, quota):
        cursor = self._cursor
        token = cursor.get('service_token')
        saved_roster = cursor.get('page_roster')
        response = self._request(token)
        collections, versions = self._page_items(response)
        if len(collections) != len(versions):
            if not self._strict:
                return self._incomplete_page(
                    collections, versions, token, mode=NORMAL
                )
            return self._incomplete_page(
                collections, versions, token, mode=NORMAL
            )
        current_roster = self._snapshot(collections, versions)
        index = int(cursor.get('index') or 0)
        if self._resumed:
            self._resumed = False
            changed = self._known_version_change(current_roster)
            if changed is not None:
                self._enter_refresh(roster_change=changed)
                page = self._yield_page(
                    [],
                    mode=REFRESH,
                    refresh=True,
                    roster_change=changed,
                    InventoryChanged=True,
                    removal_evidence_complete=False,
                )
                return {'page': page, 'stop': False}
        if saved_roster is not None and not self._page_compatible(
            saved_roster, current_roster
        ):
            change = self._roster_change_between(saved_roster, current_roster)
            self._enter_refresh(roster_change=change)
            page = self._yield_page(
                [],
                mode=REFRESH,
                refresh=True,
                roster_change=change,
                removal_evidence_complete=False,
            )
            return {'page': page, 'stop': False}
        if saved_roster is not None:
            index = int(cursor.get('index') or 0)
        else:
            index = 0
        records = []
        position = index
        while position < len(collections):
            collection = collections[position]
            version = versions[position]
            key = [str(collection), version]
            change = self._change_for(collection, version)
            if change is not None:
                if quota is not None and len(records) >= quota:
                    break
                operation, item_collection, item_version, previous = change
                records.append(
                    self._register(
                        operation, item_collection, item_version, previous
                    )
                )
            if key not in cursor['pass_observed']:
                cursor['pass_observed'].append(key)
            position += 1
        next_token = self._next_token(response)
        has_next = next_token is not None and self._has_more(response)
        if position < len(collections):
            cursor['service_token'] = token
            cursor['page_roster'] = current_roster
            cursor['index'] = position
            page = self._yield_page(
                records,
                mode=NORMAL,
                HasMoreDeliveries=True,
                HasMore=True,
            )
            return {'page': page, 'stop': True}
        cursor['page_roster'] = None
        cursor['index'] = 0
        if has_next:
            cursor['service_token'] = next_token
            page = self._yield_page(
                records,
                mode=NORMAL,
                HasMoreDeliveries=True,
                HasMore=True,
            )
            return {
                'page': page,
                'stop': quota is not None and quota - len(records) <= 0,
            }
        observed = {item[0] for item in cursor['pass_observed']}
        removals = []
        for collection in self._ledger.known_collections:
            if collection in observed:
                continue
            removal = self._removal_for(collection)
            if removal is not None:
                removals.append(removal)
        room = None
        if quota is not None:
            room = max(quota - len(records), 0)
        selected = removals if room is None else removals[:room]
        for operation, collection, version, previous in selected:
            records.append(
                self._register(operation, collection, version, previous)
            )
        remaining = removals[len(selected) :]
        cursor['service_token'] = None
        cursor['pass_observed'] = []
        cursor['removal_evidence_complete'] = True
        self._ledger.confirm_removal_evidence()
        if remaining:
            cursor['removal_plan'] = [
                [op, coll, ver, prev] for op, coll, ver, prev in remaining
            ]
            cursor['removal_offset'] = 0
            cursor['phase'] = 'deliver_removals'
        else:
            cursor['phase'] = DONE
            self._ledger.clear_cursor()
        page = self._yield_page(
            records,
            mode=NORMAL,
            removal_evidence_complete=True,
            HasMoreDeliveries=bool(remaining),
            HasMore=bool(remaining),
        )
        return {'page': page, 'stop': bool(remaining)}

    def _incomplete_page(self, collections, versions, token, mode):
        self._ledger.mark_missing_removal_evidence()
        self._cursor['incomplete'] = True
        self._cursor['removal_evidence_complete'] = False
        self._cursor['page_roster'] = None
        self._cursor['index'] = 0
        self._cursor['service_token'] = token
        if mode == REFRESH:
            self._cursor['mode'] = REFRESH
        page = self._yield_page(
            [],
            mode=mode,
            refresh=mode == REFRESH,
            incomplete=True,
            removal_evidence_complete=False,
        )
        return {'page': page, 'stop': True}

    def _refresh_page_step(self, quota):
        cursor = self._cursor
        token = cursor.get('service_token')
        response = self._request(token)
        collections, versions = self._page_items(response)
        if len(collections) != len(versions):
            return self._incomplete_page(
                collections, versions, token, mode=REFRESH
            )
        saved_roster = cursor.get('page_roster')
        current_roster = self._snapshot(collections, versions)
        index = int(cursor.get('index') or 0)
        if saved_roster is None:
            for collection, version in zip(collections, versions):
                if [str(collection), version] not in cursor['observed']:
                    cursor['observed'].append([str(collection), version])
                self._ledger.observe(collection, version)
            index = 0
        records = []
        position = index
        while position < len(collections):
            collection = collections[position]
            version = versions[position]
            change = self._change_for(collection, version)
            if change is not None:
                if quota is not None and len(records) >= quota:
                    break
                operation, item_collection, item_version, previous = change
                records.append(
                    self._register(
                        operation, item_collection, item_version, previous
                    )
                )
            position += 1
        next_token = self._next_token(response)
        has_next = next_token is not None and self._has_more(response)
        if position < len(collections):
            cursor['service_token'] = token
            cursor['page_roster'] = current_roster
            cursor['index'] = position
            page = self._yield_page(
                records,
                mode=REFRESH,
                refresh=True,
                removal_evidence_complete=False,
                HasMoreDeliveries=True,
                HasMore=True,
            )
            return {'page': page, 'stop': True}
        cursor['page_roster'] = None
        cursor['index'] = 0
        if has_next:
            cursor['service_token'] = next_token
            page = self._yield_page(
                records,
                mode=REFRESH,
                refresh=True,
                removal_evidence_complete=False,
                HasMoreDeliveries=True,
                HasMore=True,
            )
            return {
                'page': page,
                'stop': quota is not None and quota - len(records) <= 0,
            }
        self._ledger.finish_refresh(removal_evidence_complete=True)
        cursor['removal_evidence_complete'] = True
        cursor['service_token'] = None
        observed = set(self._ledger.observed_versions())
        removals = []
        for collection in self._ledger.removal_candidates():
            if collection in observed:
                continue
            removal = self._removal_for(collection)
            if removal is not None:
                removals.append(removal)
        room = None
        if quota is not None:
            room = max(quota - len(records), 0)
        selected = removals if room is None else removals[:room]
        for operation, collection, version, previous in selected:
            records.append(
                self._register(operation, collection, version, previous)
            )
        remaining = removals[len(selected) :]
        self._ledger.acknowledge_refresh()
        if remaining:
            cursor['removal_plan'] = [
                [op, coll, ver, prev] for op, coll, ver, prev in remaining
            ]
            cursor['removal_offset'] = 0
            cursor['phase'] = 'deliver_removals'
        else:
            cursor['phase'] = DONE
            self._ledger.clear_cursor()
        page = self._yield_page(
            records,
            mode=REFRESH,
            refresh=True,
            removal_evidence_complete=True,
            roster_change=cursor.get('roster_change'),
            InventoryChanged=bool(cursor.get('roster_change')),
            HasMoreDeliveries=bool(remaining),
            HasMore=bool(remaining),
        )
        return {'page': page, 'stop': bool(remaining)}

    def _removals_batch(self, quota):
        plan = self._cursor.get('removal_plan') or []
        offset = int(self._cursor.get('removal_offset') or 0)
        selected = []
        position = offset
        while position < len(plan):
            if quota is not None and len(selected) >= quota:
                break
            operation, collection, version, previous = plan[position]
            removal = self._removal_for(collection)
            if removal is not None:
                selected.append(
                    self._register(operation, collection, version, previous)
                )
            position += 1
        self._cursor['removal_offset'] = position
        if position < len(plan):
            return selected, False
        # Make sure nothing remains pending for a delayed re-ack.
        return selected, True

    def build_full_result(self):
        result = {'Deliveries': []}
        for page in self:
            result['Deliveries'].extend(page.get('Deliveries', []))
            if page.get('NextToken') is not None:
                result['NextToken'] = page['NextToken']
            for key in (
                'PendingDeliveries',
                'ConfirmedDeliveries',
                'DeliveryState',
                'RefreshRequired',
                'PageIncomplete',
                'MissingRemovalEvidence',
                'ConfirmedRemoval',
                'RosterChange',
                'InventoryChanged',
            ):
                if page.get(key):
                    result[key] = page[key]
        return result

    def search(self, expression):
        compiled = jmespath.compile(expression)
        for page in self:
            results = compiled.search(page)
            if isinstance(results, list):
                yield from results
            else:
                yield results


AcknowledgedDeliveryIterator = AcknowledgedDeliveryPageIterator
InventoryPageIterator = AcknowledgedDeliveryPageIterator
