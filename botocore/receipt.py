# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"). You
# may not use this file except in compliance with the License. A copy of
# the License is located at
#
# http://aws.amazon.com/apache2.0/
#
# or in the "license" file accompanying this file. This file is
# distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the specific
# language governing permissions and limitations under the License.
"""Optional request receipts that track where each serialized value came from.

When request receipts are enabled on a client, the serializers record the
business parameter path (for example ``Backup.Entries[0].Qty``) behind every
wire-level value (a form field, a JSON leaf, a URI label or a query string
item), along with where the value originated: an input parameter on the
primary or backup line, a fixed value defined by the service model, or a
value added by a gateway rule on ``request-created``.

The receipt objects are request scoped and live in the request context.  A
separate :class:`RequestReceipt` is produced for every transport attempt, so
receipts from the initial attempt remain queryable after a retry.  Receipts
are only published as *sent* once the request has actually been handed to the
transport layer.
"""

import contextvars
import copy
import threading
from collections import OrderedDict
from urllib.parse import urlsplit, urlunsplit

from botocore.utils import percent_encode

# Holds the tracer for the client call currently being serialized on this
# execution context. A client owns a single serializer instance, so the per
# call tracer is supplied through this variable rather than constructor
# state.
_active_tracer = contextvars.ContextVar(
    'botocore_request_receipt_tracer', default=None
)


def get_active_receipt_tracer():
    return _active_tracer.get()


class receipt_tracer_context:
    """Bind a receipt tracer for the duration of a serialization call."""

    def __init__(self, tracer):
        self._tracer = tracer
        self._token = None

    def __enter__(self):
        self._token = _active_tracer.set(self._tracer)
        return self._tracer

    def __exit__(self, exc_type, exc_value, traceback):
        _active_tracer.reset(self._token)


class Origin:
    """Where a serialized value originated from."""

    # The value was serialized from one of the parameters passed to the
    # client call (for example the primary or backup feed).
    INPUT = 'input'
    # The value is a fixed part of the modeled request, for example a query
    # string baked into the operation's ``requestUri``.
    FIXED = 'fixed'
    # The value was moved, added or replaced by a gateway rule running on
    # ``request-created`` immediately before the request was sent.
    GATEWAY = 'gateway'


class SuppressionReason:
    # The value was overwritten by another input parameter serializing to
    # the same wire location.
    OVERWRITTEN = 'overwritten'
    # The value was replaced by a gateway rule with a value of its own.
    GATEWAY_REPLACED = 'gateway-replaced'
    # The owning input parameter was an empty list, which serializes no
    # items of its own.
    EMPTY_LIST = 'empty-list'


class _Record:
    __slots__ = (
        'location',
        'path',
        'business_path',
        'origin',
        'key',
        'index',
        'emitted',
        'suppression_reason',
        'gateway_label',
    )

    def __init__(
        self,
        location,
        path,
        business_path,
        origin,
        key=None,
        index=None,
        emitted=True,
        suppression_reason=None,
        gateway_label=None,
    ):
        self.location = location
        # The wire-level path of the value (form field, JSON pointer-ish
        # path, URI label or query string key).
        self.path = path
        # The business parameter path the value was serialized from.
        self.business_path = business_path
        self.origin = origin
        # For query string records, the repeated key used on the wire.
        self.key = key
        # For repeated query string items, the 0 based position.
        self.index = index
        # Whether the value is actually present on the serialized request.
        self.emitted = emitted
        self.suppression_reason = suppression_reason
        self.gateway_label = gateway_label

    def to_dict(self):
        return {
            'location': self.location,
            'path': self.path,
            'business_path': self.business_path,
            'origin': self.origin,
            'key': self.key,
            'index': self.index,
            'emitted': self.emitted,
            'suppression_reason': self.suppression_reason,
            'gateway_label': self.gateway_label,
        }


class RequestReceipt:
    """Provenance information for a single serialization of a request.

    The same base receipt is built once per client call by the serializers.
    Each transport attempt works on a copy so that gateway rules mutating one
    attempt never leak into the next attempt.
    """

    # Serialization locations.
    BODY = 'body'
    QUERY = 'querystring'
    URI = 'uri'

    def __init__(self):
        # Body records keyed by their wire path.
        self._body = {}
        # URI label records keyed by their modeled member name.
        self._uri = {}
        # Query string items contributed by input parameters, keyed by the
        # wire query key and kept in emission order.
        self._query = {}
        # Query string items that are fixed parts of the modeled request.
        # They always precede input supplied items on the wire.
        self._fixed_query = []
        # Records that are no longer present on the wire, kept so that the
        # receipt can explain what overrode or suppressed them.
        self.suppressed = []
        # Ordered log of the mutations declared by gateway rules.
        self.gateway_actions = []
        # The 1 based transport attempt number, assigned by the endpoint.
        self.attempt = None
        # Whether the attempt reached the transport layer.
        self.sent = False
        # The URL of the prepared request, captured once it is sent.
        self.url = None

    def clone(self):
        new = RequestReceipt()
        new._body = {path: copy.copy(rec) for path, rec in self._body.items()}
        new._uri = {name: copy.copy(rec) for name, rec in self._uri.items()}
        new._query = {
            key: [copy.copy(rec) for rec in records]
            for key, records in self._query.items()
        }
        new._fixed_query = [copy.copy(rec) for rec in self._fixed_query]
        new.suppressed = [copy.copy(rec) for rec in self.suppressed]
        new.gateway_actions = [dict(action) for action in self.gateway_actions]
        return new

    # ------------------------------------------------------------------
    # Recording API used by the serializers.
    # ------------------------------------------------------------------

    def record_body(self, path, business_path):
        existing = self._body.get(path)
        if existing is not None and existing.business_path != business_path:
            self._suppress(existing, SuppressionReason.OVERWRITTEN)
        self._body[path] = _Record(
            location=self.BODY,
            path=path,
            business_path=business_path,
            origin=Origin.INPUT,
        )

    def mark_body_prefix_suppressed(self, prefix):
        """Mark every current body record below ``prefix`` as overwritten.

        This covers container replacements, such as a backup structure
        overwriting the primary structure at the same JSON member.
        """
        markers = (prefix + '.', prefix + '[')
        for path, record in list(self._body.items()):
            if path == prefix or path.startswith(markers):
                self._suppress(record, SuppressionReason.OVERWRITTEN)
                del self._body[path]

    def record_uri(self, member_name, business_path):
        self._uri[member_name] = _Record(
            location=self.URI,
            path=member_name,
            business_path=business_path,
            origin=Origin.INPUT,
        )

    def record_fixed_query(self, key, index, value_path=None):
        record = _Record(
            location=self.QUERY,
            path=key,
            business_path=value_path,
            origin=Origin.FIXED,
            key=key,
            index=index,
        )
        self._fixed_query.append(record)

    def begin_query_list(self, key, business_path):
        """Claim a query key for a new input list parameter.

        Each REST query list parameter replaces whatever a previously
        serialized list parameter contributed to the same wire key, so the
        previous input items are marked as overwritten.
        """
        existing = self._query.pop(key, [])
        for record in existing:
            self._suppress(record, SuppressionReason.OVERWRITTEN)
        self._query[key] = []

    def record_query_item(self, key, index, business_path):
        record = _Record(
            location=self.QUERY,
            path=key,
            business_path=business_path,
            origin=Origin.INPUT,
            key=key,
            index=index,
        )
        self._query[key].append(record)

    def record_empty_query_list(self, key, business_path):
        # An empty list claims the query key just like any other input
        # parameter, but it emits no items of its own.
        existing = self._query.pop(key, [])
        for record in existing:
            self._suppress(record, SuppressionReason.OVERWRITTEN)
        self._query[key] = []
        self.suppressed.append(
            _Record(
                location=self.QUERY,
                path=key,
                business_path=business_path,
                origin=Origin.INPUT,
                key=key,
                emitted=False,
                suppression_reason=SuppressionReason.EMPTY_LIST,
            )
        )

    def _suppress(self, record, reason):
        record.emitted = False
        record.suppression_reason = reason
        self.suppressed.append(record)

    # ------------------------------------------------------------------
    # Lookup API used by callers and tests.
    # ------------------------------------------------------------------

    def lookup(self, location, path):
        """Return the emitted record at a wire location/path, if any."""
        if location == self.BODY:
            record = self._body.get(path)
        elif location == self.URI:
            record = self._uri.get(path)
        else:
            raise ValueError(f"Unsupported lookup location: {location}")
        if record is not None and record.emitted:
            return record.to_dict()
        return None

    def body_item(self, path):
        return self.lookup(self.BODY, path)

    def uri_item(self, member_name):
        return self.lookup(self.URI, member_name)

    def query_items(self, key):
        """Return all emitted query items for ``key`` in wire order.

        Fixed query items defined by the model always come first, followed
        by input supplied and gateway supplied items.
        """
        records = [
            record.to_dict()
            for record in self._fixed_query
            if record.key == key and record.emitted
        ]
        records.extend(
            record.to_dict()
            for record in self._query.get(key, [])
            if record.emitted
        )
        for index, record in enumerate(records):
            record['index'] = index
        return records

    def suppressed_items(self):
        return [record.to_dict() for record in self.suppressed]

    def gateway_actions_log(self):
        return [dict(action) for action in self.gateway_actions]

    # ------------------------------------------------------------------
    # Gateway API used by request-created rules.
    # ------------------------------------------------------------------

    def _unified_query_records(self, key):
        records = [
            record
            for record in self._fixed_query
            if record.key == key and record.emitted
        ]
        records.extend(
            record for record in self._query.get(key, []) if record.emitted
        )
        return records

    def gateway_moved_query(self, key, from_index, to_index, label=None):
        """Declare that a gateway rule reordered query items."""
        records = self._unified_query_records(key)
        moving = records.pop(from_index)
        records.insert(to_index, moving)
        self._store_unified_query(key, records)
        self.gateway_actions.append(
            {
                'type': 'moved',
                'key': key,
                'from': from_index,
                'to': to_index,
                'business_path': moving.business_path,
                'label': label,
            }
        )

    def gateway_replaced_query(self, key, index, label=None):
        """Declare that a gateway rule replaced the item at ``index``."""
        records = self._unified_query_records(key)
        original = records[index]
        replacement = _Record(
            location=self.QUERY,
            path=key,
            business_path=None,
            origin=Origin.GATEWAY,
            key=key,
            index=index,
            gateway_label=label,
        )
        records[index] = replacement
        original.emitted = False
        original.suppression_reason = SuppressionReason.GATEWAY_REPLACED
        original.gateway_label = label
        self.suppressed.append(original)
        self._store_unified_query(key, records)
        self.gateway_actions.append(
            {
                'type': 'replaced',
                'key': key,
                'index': index,
                'replaced': original.business_path,
                'label': label,
            }
        )

    def gateway_added_query(self, key, label=None):
        """Declare that a gateway rule appended a new item for ``key``."""
        records = self._unified_query_records(key)
        # The action log uses the unified wire position, which includes any
        # fixed query items preceding the input supplied items.
        unified_index = len(records)
        record = _Record(
            location=self.QUERY,
            path=key,
            business_path=None,
            origin=Origin.GATEWAY,
            key=key,
            index=unified_index,
            gateway_label=label,
        )
        records.append(record)
        self._store_unified_query(key, records)
        self.gateway_actions.append(
            {
                'type': 'added',
                'key': key,
                'index': unified_index,
                'label': label,
            }
        )
        return unified_index

    def _store_unified_query(self, key, records):
        fixed = [record for record in records if record.origin == Origin.FIXED]
        others = [
            record for record in records if record.origin != Origin.FIXED
        ]
        self._fixed_query = [
            record
            for record in self._fixed_query
            if not (record.key == key and record.emitted)
        ]
        self._fixed_query.extend(fixed)
        for index, record in enumerate(others):
            record.index = index
        self._query[key] = others


class ReceiptTracer:
    """Per-call handle handed to the serializers when receipts are enabled."""

    def __init__(self, receipt):
        self._receipt = receipt

    @property
    def receipt(self):
        return self._receipt

    def record_body(self, path, business_path):
        self._receipt.record_body(path, business_path)

    def mark_body_prefix_suppressed(self, prefix):
        self._receipt.mark_body_prefix_suppressed(prefix)

    def record_uri(self, member_name, business_path):
        self._receipt.record_uri(member_name, business_path)

    def record_fixed_query(self, key, index, business_path=None):
        self._receipt.record_fixed_query(key, index, business_path)

    def begin_query_list(self, key, business_path):
        self._receipt.begin_query_list(key, business_path)

    def record_query_item(self, key, index, business_path):
        self._receipt.record_query_item(key, index, business_path)

    def record_empty_query_list(self, key, business_path):
        self._receipt.record_empty_query_list(key, business_path)


class RequestReceiptRecorder:
    """Owns the receipt lifecycle for a single client call.

    A base receipt is produced while serializing the request.  Before every
    transport attempt the endpoint asks the recorder for a fresh copy, and
    the copy is only published as a sent receipt once the request reaches
    the transport layer.
    """

    CONTEXT_KEY = 'request_receipt_recorder'
    CURRENT_RECEIPT_KEY = 'current_request_receipt'

    def __init__(self):
        self._base_receipt = RequestReceipt()
        self._tracer = ReceiptTracer(self._base_receipt)
        self._attempt_receipts = []
        self._current = None
        self._lock = threading.Lock()

    @property
    def tracer(self):
        return self._tracer

    def start_attempt(self, attempt_number=None):
        attempt_receipt = self._base_receipt.clone()
        with self._lock:
            if attempt_number is None:
                attempt_number = len(self._attempt_receipts) + 1
            attempt_receipt.attempt = attempt_number
            self._attempt_receipts.append(attempt_receipt)
            self._current = attempt_receipt
        return attempt_receipt

    def mark_sent(self, url=None):
        if self._current is None:
            return
        self._current.sent = True
        self._current.url = url

    @property
    def current_receipt(self):
        return self._current

    @property
    def sent_receipts(self):
        """Receipts for the attempts that actually reached the transport."""
        with self._lock:
            return [
                receipt for receipt in self._attempt_receipts if receipt.sent
            ]

    @property
    def all_receipts(self):
        with self._lock:
            return list(self._attempt_receipts)


class RequestReceipts:
    """Per-client collection of the receipts produced by API calls.

    A new :class:`RequestReceiptRecorder` is registered for every client
    call made while receipts are enabled. Only receipts for attempts that
    actually reached the transport are exposed as sent receipts.
    """

    def __init__(self):
        self._recorders = []
        self._lock = threading.Lock()

    def new_recorder(self):
        recorder = RequestReceiptRecorder()
        with self._lock:
            self._recorders.append(recorder)
        return recorder

    @property
    def recorders(self):
        with self._lock:
            return list(self._recorders)

    @property
    def last_recorder(self):
        with self._lock:
            if not self._recorders:
                return None
            return self._recorders[-1]

    @property
    def last_call(self):
        """Sent receipts of the most recent client call."""
        recorder = self.last_recorder
        if recorder is None:
            return []
        return recorder.sent_receipts

    @property
    def all_sent(self):
        """Every sent receipt, in the order the attempts were made."""
        receipts = []
        with self._lock:
            recorders = list(self._recorders)
        for recorder in recorders:
            receipts.extend(recorder.sent_receipts)
        return receipts

    def clear(self):
        with self._lock:
            self._recorders = []


def get_current_receipt(context):
    """Return the receipt for the in-flight attempt from a request context."""
    if context is None:
        return None
    return context.get(RequestReceiptRecorder.CURRENT_RECEIPT_KEY)


class GatewayQueryEditor:
    """Helper for ``request-created`` rules that reorder or add query items.

    The editor keeps the receipt in sync with the URL mutation, so the rule
    only has to declare what it did.  Every mutation is also written to the
    receipt's gateway action log.  The URL is edited on its already encoded
    pieces so values such as ``W%2F7`` elsewhere in the URL are preserved
    untouched.
    """

    def __init__(self, request, receipt):
        self._request = request
        self._receipt = receipt

    @classmethod
    def from_request(cls, request):
        receipt = get_current_receipt(request.context)
        if receipt is None:
            raise RuntimeError(
                'No request receipt is available. Enable request receipts on '
                'the client before registering a gateway rule.'
            )
        return cls(request, receipt)

    def move_query_item(self, key, from_index, to_index, label=None):
        """Move the item at ``from_index`` within ``key``'s items."""
        self._receipt.gateway_moved_query(
            key, from_index, to_index, label=label
        )
        groups = self._grouped_query_pairs()
        groups[key].insert(to_index, groups[key].pop(from_index))
        self._write_groups(groups)

    def replace_query_item(self, key, index, label=None):
        """Mark the item at ``index`` as gateway supplied.

        The replacement carries the same literal wire value, so the URL does
        not change; only the provenance recorded in the receipt does.
        """
        self._receipt.gateway_replaced_query(key, index, label=label)

    def add_query_item(self, key, value, label=None):
        """Append a new ``key=value`` item and record its provenance."""
        index = self._receipt.gateway_added_query(key, label=label)
        groups = self._grouped_query_pairs()
        groups.setdefault(key, []).append(f'{key}={percent_encode(value)}')
        self._write_groups(groups)
        return index

    def _grouped_query_pairs(self):
        parts = urlsplit(self._request.url)
        groups = OrderedDict()
        for pair in parts.query.split('&'):
            if not pair:
                continue
            item_key = pair.split('=', 1)[0]
            groups.setdefault(item_key, []).append(pair)
        return groups

    def _write_groups(self, groups):
        parts = urlsplit(self._request.url)
        query = '&'.join(pair for pairs in groups.values() for pair in pairs)
        self._request.url = urlunsplit(
            (parts.scheme, parts.netloc, parts.path, query, parts.fragment)
        )
