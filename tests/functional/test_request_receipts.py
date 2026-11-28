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
"""End to end tests for optional request receipts.

These tests drive two locally modeled services (an AWS Query service and a
REST JSON service) through the real serializer, retry machinery and a stub
transport.  Receipts are asserted against the exact values handed to the
transport, including values that a ``request-created`` gateway rule moved or
replaced.
"""

from unittest import mock

from botocore.config import Config
from botocore.receipt import (
    GatewayQueryEditor,
    Origin,
    SuppressionReason,
    get_current_receipt,
)
from tests import ClientHTTPStubber
from tests.functional import FunctionalSessionTest

PRIMARY = {'Entries': [{'Qty': 0}, {'Qty': 4}]}
BACKUP = {'Entries': [{'Qty': 0}]}
TWO_TAGS = ['x', 'x']


def _receipts(client):
    return client.meta.request_receipts.last_call


def _business_paths(receipt, key):
    return [
        (item['origin'], item['business_path'])
        for item in receipt.query_items(key)
    ]


class RequestReceiptTestBase(FunctionalSessionTest):
    service_name = None
    operation_response = b'{}'

    def create_receipt_client(self, **config_kwargs):
        config_kwargs.setdefault('enable_request_receipts', True)
        return self.session.create_client(
            self.service_name,
            region_name='us-west-2',
            aws_access_key_id='access_key',
            aws_secret_access_key='secret_key',
            config=Config(**config_kwargs),
        )

    def call(self, client, **kwargs):
        with ClientHTTPStubber(client) as stubber:
            stubber.add_response(body=self.operation_response)
            client.collect_feed(**kwargs)
            return stubber.requests[0]


class TestQueryReceipts(RequestReceiptTestBase):
    service_name = 'feed-query'
    operation_response = b'<CollectFeedResponse/>'

    def test_primary_then_backup_attributes_each_member(self):
        client = self.create_receipt_client()
        request = self.call(client, Primary=PRIMARY, Backup=BACKUP)
        # The wire carries two members; the first slot was overwritten by
        # the backup line while the second primary member survived.
        self.assertIn('feed.entries.member.1.qty=0', request.body)
        self.assertIn('feed.entries.member.2.qty=4', request.body)
        receipt = _receipts(client)[0]
        first = receipt.body_item('feed.entries.member.1.qty')
        second = receipt.body_item('feed.entries.member.2.qty')
        self.assertEqual(first['business_path'], 'Backup.Entries[0].Qty')
        self.assertEqual(first['origin'], Origin.INPUT)
        self.assertEqual(second['business_path'], 'Primary.Entries[1].Qty')
        suppressed = {
            item['business_path']: item['suppression_reason']
            for item in receipt.suppressed_items()
        }
        self.assertEqual(
            suppressed.get('Primary.Entries[0].Qty'),
            SuppressionReason.OVERWRITTEN,
        )

    def test_swapped_order_points_both_members_back_to_primary(self):
        client = self.create_receipt_client()
        request = self.call(client, Backup=BACKUP, Primary=PRIMARY)
        self.assertIn('feed.entries.member.1.qty=0', request.body)
        receipt = _receipts(client)[0]
        # Even though the first value is still 0, it is now sourced from
        # the primary line because the primary structure was serialized last.
        self.assertEqual(
            receipt.body_item('feed.entries.member.1.qty')['business_path'],
            'Primary.Entries[0].Qty',
        )
        self.assertEqual(
            receipt.body_item('feed.entries.member.2.qty')['business_path'],
            'Primary.Entries[1].Qty',
        )
        suppressed = [
            item['business_path'] for item in receipt.suppressed_items()
        ]
        self.assertIn('Backup.Entries[0].Qty', suppressed)


class TestRestJsonReceipts(RequestReceiptTestBase):
    service_name = 'feed-rest'

    def _call(self, client, **kwargs):
        kwargs.setdefault('Warehouse', 'W/7')
        return self.call(client, **kwargs)

    def test_uri_label_is_traced(self):
        client = self.create_receipt_client()
        request = self._call(client)
        self.assertIn('/warehouses/W%2F7', request.url)
        receipt = _receipts(client)[0]
        uri_item = receipt.uri_item('warehouse')
        self.assertEqual(uri_item['business_path'], 'Warehouse')
        self.assertEqual(uri_item['origin'], Origin.INPUT)

    def test_primary_then_backup_keeps_only_backup_entry(self):
        client = self.create_receipt_client()
        request = self._call(client, Primary=PRIMARY, Backup=BACKUP)
        self.assertEqual(
            request.body,
            b'{"feed": {"entries": [{"qty": 0}]}}',
        )
        receipt = _receipts(client)[0]
        self.assertEqual(
            receipt.body_item('feed.entries[0].qty')['business_path'],
            'Backup.Entries[0].Qty',
        )
        self.assertIsNone(receipt.body_item('feed.entries[1].qty'))

    def test_swapped_order_points_first_item_to_primary_and_keeps_second(self):
        client = self.create_receipt_client()
        self._call(client, Backup=BACKUP, Primary=PRIMARY)
        receipt = _receipts(client)[0]
        self.assertEqual(
            receipt.body_item('feed.entries[0].qty')['business_path'],
            'Primary.Entries[0].Qty',
        )
        # The second primary entry is still reachable under the primary line.
        second = receipt.body_item('feed.entries[1].qty')
        self.assertEqual(second['business_path'], 'Primary.Entries[1].Qty')

    def test_empty_clear_list_last_emits_only_fixed_query(self):
        client = self.create_receipt_client()
        request = self._call(
            client,
            Primary=PRIMARY,
            MainTags=TWO_TAGS,
            SpareTags=TWO_TAGS,
            ClearTags=[],
        )
        self.assertEqual(
            request.url,
            'https://feedrest.us-west-2.amazonaws.com/warehouses/W%2F7?tag=x',
        )
        receipt = _receipts(client)[0]
        self.assertEqual(
            _business_paths(receipt, 'tag'),
            [(Origin.FIXED, None)],
        )
        suppressed = {
            item['business_path']: item['suppression_reason']
            for item in receipt.suppressed_items()
        }
        # The two earlier lists were overridden...
        self.assertEqual(
            suppressed.get('MainTags[0]'), SuppressionReason.OVERWRITTEN
        )
        self.assertEqual(
            suppressed.get('SpareTags[1]'), SuppressionReason.OVERWRITTEN
        )
        # ...and the empty list claims the key without emitting anything.
        self.assertEqual(
            suppressed.get('ClearTags'), SuppressionReason.EMPTY_LIST
        )
        self.assertEqual(len(receipt.query_items('tag')), 1)

    def test_clear_first_then_main_last_orders_three_tags(self):
        client = self.create_receipt_client()
        request = self._call(
            client,
            ClearTags=[],
            SpareTags=TWO_TAGS,
            MainTags=TWO_TAGS,
        )
        self.assertEqual(
            request.url,
            'https://feedrest.us-west-2.amazonaws.com/warehouses/'
            'W%2F7?tag=x&tag=x&tag=x',
        )
        receipt = _receipts(client)[0]
        self.assertEqual(
            _business_paths(receipt, 'tag'),
            [
                (Origin.FIXED, None),
                (Origin.INPUT, 'MainTags[0]'),
                (Origin.INPUT, 'MainTags[1]'),
            ],
        )


class TestGatewayRetryReceipts(RequestReceiptTestBase):
    service_name = 'feed-rest'

    def _gateway_rule(self, request, **kwargs):
        receipt = get_current_receipt(request.context)
        editor = GatewayQueryEditor.from_request(request)
        if receipt.attempt == 1:
            # Swap the two main list items (unified indices 1 and 2;
            # index 0 is the fixed query).
            editor.move_query_item(
                'tag', from_index=2, to_index=1, label='swap-main-tags'
            )
        else:
            # Preserve the order but source the first main item from the
            # gateway using the same literal value.
            editor.replace_query_item('tag', 1, label='gateway-main-tag-0')

    def test_retry_keeps_separate_receipts_per_sent_attempt(self):
        client = self.create_receipt_client(
            retries={'mode': 'standard', 'total_max_attempts': 2}
        )
        service_id = client.meta.service_model.service_id.hyphenize()
        client.meta.events.register(
            f'request-created.{service_id}.CollectFeed',
            self._gateway_rule,
        )
        with mock.patch('time.sleep'):
            with ClientHTTPStubber(client) as stubber:
                stubber.add_response(status=500, body=b'{}')
                stubber.add_response(status=200, body=b'{}')
                client.collect_feed(
                    Warehouse='W/7',
                    ClearTags=[],
                    SpareTags=TWO_TAGS,
                    MainTags=TWO_TAGS,
                )
                urls = [request.url for request in stubber.requests]

        # The reordering and replacement keep the literal URL identical.
        self.assertEqual(urls[0], urls[1])
        recorder = client.meta.request_receipts.last_recorder
        self.assertEqual(len(recorder.sent_receipts), 2)
        first, second = recorder.sent_receipts

        # Initial attempt: fixed query then the swapped main items.
        self.assertEqual(
            _business_paths(first, 'tag'),
            [
                (Origin.FIXED, None),
                (Origin.INPUT, 'MainTags[1]'),
                (Origin.INPUT, 'MainTags[0]'),
            ],
        )
        # The first receipt stays queryable after the retry.
        self.assertTrue(first.sent)
        self.assertEqual(
            first.query_items('tag')[2]['business_path'],
            'MainTags[0]',
        )

        # Retry: fixed query, the gateway item, then the surviving main item.
        retry_items = second.query_items('tag')
        self.assertEqual(retry_items[1]['origin'], Origin.GATEWAY)
        self.assertEqual(retry_items[1]['gateway_label'], 'gateway-main-tag-0')
        self.assertEqual(retry_items[2]['business_path'], 'MainTags[1]')
        replaced = [
            item
            for item in second.suppressed_items()
            if item['suppression_reason'] == SuppressionReason.GATEWAY_REPLACED
        ]
        self.assertEqual(len(replaced), 1)
        self.assertEqual(replaced[0]['business_path'], 'MainTags[0]')

    def test_receipts_are_only_published_for_sent_attempts(self):
        from botocore.exceptions import ConnectionError

        client = self.create_receipt_client(
            retries={'mode': 'standard', 'total_max_attempts': 2}
        )
        service_id = client.meta.service_model.service_id.hyphenize()
        client.meta.events.register(
            f'request-created.{service_id}.CollectFeed',
            self._gateway_rule,
        )
        event_name = f'before-send.{service_id}.CollectFeed'
        transport_calls = []

        def fail_first_attempt(request, **kwargs):
            transport_calls.append(request)
            if len(transport_calls) == 1:
                # The attempt was about to be sent but the transport failed;
                # the receipt for that attempt must not be marked sent.
                raise ConnectionError(error='boom')
            # Let the normal stubber answer the retry.
            return None

        client.meta.events.register(event_name, fail_first_attempt)
        with mock.patch('time.sleep'):
            with ClientHTTPStubber(client) as stubber:
                stubber.add_response(status=200, body=b'{}')
                client.collect_feed(Warehouse='W/7', MainTags=TWO_TAGS)
        recorder = client.meta.request_receipts.last_recorder
        # Two attempts were prepared, but only the retry reached the stub
        # transport, so only one receipt is exposed as sent.
        self.assertEqual(len(recorder.all_receipts), 2)
        self.assertEqual(len(recorder.sent_receipts), 1)
        self.assertTrue(recorder.sent_receipts[0].sent)
        self.assertFalse(recorder.all_receipts[0].sent)


class TestGatewayInjectionReceipts(RequestReceiptTestBase):
    service_name = 'feed-rest'

    def test_gateway_added_query_item_is_logged_and_traced(self):
        client = self.create_receipt_client()
        service_id = client.meta.service_model.service_id.hyphenize()

        def inject_tag(request, **kwargs):
            GatewayQueryEditor.from_request(request).add_query_item(
                'tag', 'x', label='gateway-injected-tag'
            )

        client.meta.events.register(
            f'request-created.{service_id}.CollectFeed', inject_tag
        )
        request = self.call(client, Warehouse='W/7', MainTags=['x'])
        # Fixed query, the main item, then the gateway injected item.
        self.assertEqual(
            request.url,
            'https://feedrest.us-west-2.amazonaws.com/warehouses/'
            'W%2F7?tag=x&tag=x&tag=x',
        )
        receipt = _receipts(client)[0]
        items = receipt.query_items('tag')
        self.assertEqual(
            [(item['origin'], item['business_path']) for item in items],
            [
                (Origin.FIXED, None),
                (Origin.INPUT, 'MainTags[0]'),
                (Origin.GATEWAY, None),
            ],
        )
        self.assertEqual(items[2]['gateway_label'], 'gateway-injected-tag')
        self.assertEqual(
            receipt.gateway_actions_log(),
            [
                {
                    'type': 'added',
                    'key': 'tag',
                    'index': 2,
                    'label': 'gateway-injected-tag',
                }
            ],
        )


class TestReceiptsDisabled(FunctionalSessionTest):
    def test_client_without_receipts_has_no_receipt_collection(self):
        client = self.session.create_client(
            'feed-rest',
            region_name='us-west-2',
            aws_access_key_id='access_key',
            aws_secret_access_key='secret_key',
        )
        self.assertIsNone(client.meta.request_receipts)
        with ClientHTTPStubber(client) as stubber:
            stubber.add_response(body=b'{}')
            client.collect_feed(Warehouse='W/7', MainTags=TWO_TAGS)
            self.assertEqual(
                stubber.requests[0].url,
                'https://feedrest.us-west-2.amazonaws.com/warehouses/'
                'W%2F7?tag=x&tag=x&tag=x',
            )
