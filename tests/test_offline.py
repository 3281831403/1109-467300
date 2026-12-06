import json
import os
import sys
import unittest

import fakeredis

import rpqueue
from rpqueue import offline


class _FakeConnMixin(object):
    def setUp(self):
        self._old_pool = rpqueue.POOL
        rpqueue.set_redis_connection(fakeredis.FakeRedis())
        self.conn = rpqueue.get_connection()
        self.queue = b'OFFLINE_TEST_QUEUE'
        rpqueue.clear_queue(self.queue, delete=True)

    def tearDown(self):
        rpqueue.clear_queue(self.queue, delete=True)
        rpqueue.set_redis_connection(self._old_pool)

    def _claimed(self, task):
        et = task.execute()
        self.conn.hdel(rpqueue.MESSAGES_KEY + self.queue, et.taskid)
        self.conn.lrem(rpqueue.NOW_KEY + self.queue, 0, et.taskid)
        return et


class TestStatusObservations(_FakeConnMixin, unittest.TestCase):
    '''
    Pin the three status observations that the offline accounting relies on.
    '''

    def _task(self, save_results=0):
        @rpqueue.task(queue=self.queue, save_results=save_results)
        def sample():
            return 1
        return sample

    def test_empty_sentinel_survives_past_publish_retention(self):
        task = self._task(save_results=30)
        et = self._claimed(task)
        key = rpqueue.RESULT_KEY + et.taskid.encode('latin-1')
        self.conn.setex(key, 30, b'')
        self.assertEqual(et.status, 'started')
        self.assertGreaterEqual(self.conn.ttl(key), 29)

    def test_started_remains_started_on_a_later_snapshot(self):
        task = self._task(save_results=30)
        et = self._claimed(task)
        key = rpqueue.RESULT_KEY + et.taskid.encode('latin-1')
        self.conn.setex(key, 30, b'')
        self.assertEqual(et.status, 'started')
        self.conn.expire(key, 30)
        self.assertEqual(et.status, 'started')

    def test_missing_key_is_reported_done_by_status(self):
        task = self._task()
        et = self._claimed(task)
        key = rpqueue.RESULT_KEY + et.taskid.encode('latin-1')
        self.assertFalse(self.conn.exists(key))
        self.assertEqual(et.status, 'done')

    def test_status_check_extends_retention(self):
        task = self._task(save_results=30)
        et = self._claimed(task)
        key = rpqueue.RESULT_KEY + et.taskid.encode('latin-1')
        self.conn.setex(key, 5, b'')
        self.conn.expire(key, 2)
        before = self.conn.ttl(key)
        self.assertEqual(et.status, 'started')
        self.assertGreater(self.conn.ttl(key), before)
        self.assertEqual(self.conn.ttl(key), 30)


def _sample_payload():
    return {
        'as_of': 1000,
        'final_snapshot': 'later',
        'daily': {'done': [
            {'task_id': 'ship-a', 'batch_id': 'first', 'position': 1},
            {'task_id': 'ship-b', 'batch_id': 'first', 'position': 2},
            {'task_id': 'audit-c', 'batch_id': 'first', 'position': 3},
            {'task_id': 'audit-d', 'batch_id': 'second', 'position': 4},
            {'task_id': 'ship-a', 'batch_id': 'second', 'position': 5},
        ]},
        'batches': [
            {'batch_id': 'first', 'enqueued_at': 900, 'retention_seconds': 30,
             'tasks': ['ship-a', 'ship-b', 'audit-c']},
            {'batch_id': 'second', 'enqueued_at': 950, 'retention_seconds': 30,
             'tasks': ['audit-d', 'ship-a']},
        ],
        'status_checks': [
            {'task_id': 'audit-c', 'batch_id': 'first', 'at': 960,
             'status': 'started', 'snapshot_id': 'earlier'},
            {'task_id': 'audit-d', 'batch_id': 'second', 'at': 970,
             'status': 'done', 'snapshot_id': 'earlier'},
            {'task_id': 'ship-b', 'batch_id': 'first', 'at': 1000,
             'status': 'started', 'snapshot_id': 'later'},
        ],
        'result_checks': [
            {'task_id': 'ship-a', 'batch_id': 'first', 'at': 940,
             'state': 'value', 'snapshot_id': 'earlier'},
            {'task_id': 'ship-a', 'batch_id': 'second', 'at': 980,
             'state': 'value', 'snapshot_id': 'later'},
            {'task_id': 'ship-b', 'batch_id': 'first', 'at': 950,
             'state': 'empty', 'snapshot_id': 'later'},
        ],
        'receipts': [
            {'task_id': 'audit-c', 'batch_id': 'first', 'at': 990},
        ],
    }


class TestOfflineAccounting(unittest.TestCase):
    def test_same_task_two_batches_is_two_completions(self):
        report = offline.analyze(_sample_payload())
        self.assertEqual(report['completed_lower_bound'], 3)
        support = {(item['task_id'], item['batch_id'])
                   for item in report['lower_bound_support']}
        self.assertIn(('ship-a', 'first'), support)
        self.assertIn(('ship-a', 'second'), support)
        self.assertEqual(report['completed_upper_bound'], 4)

    def test_late_result_ticket_does_not_explain_both_batches(self):
        payload = _sample_payload()
        payload['result_checks'] = [
            {'task_id': 'ship-a', 'batch_id': 'first', 'at': 940,
             'state': 'value'},
            {'task_id': 'ship-a', 'batch_id': 'second', 'at': 980,
             'state': 'value'},
        ]
        payload['daily']['done'] = [
            {'task_id': 'ship-a', 'batch_id': 'first', 'position': 1},
            {'task_id': 'ship-a', 'batch_id': 'second', 'position': 2},
        ]
        payload['batches'][0]['tasks'] = ['ship-a']
        payload['batches'][1]['tasks'] = ['ship-a']
        report = offline.analyze(payload)
        self.assertEqual(report['completed_lower_bound'], 2)
        self.assertEqual(report['completed_upper_bound'], 2)

    def test_empty_sentinel_then_started_never_becomes_done(self):
        report = offline.analyze(_sample_payload())
        unconfirmed = {(item['task_id'], item['batch_id'])
                       for item in report['unconfirmed']}
        self.assertIn(('ship-b', 'first'), unconfirmed)
        not_completed = {(item['task_id'], item['batch_id'])
                         for item in report['not_completed']}
        self.assertIn(('ship-b', 'first'), not_completed)
        resolved = {(item['task_id'], item['batch_id'])
                    for item in report['lower_bound_support']}
        self.assertNotIn(('ship-b', 'first'), resolved)

    def test_untagged_result_read_stays_with_newest_registration(self):
        payload = {
            'as_of': 1000,
            'daily': {'done': ['shared', 'shared']},
            'batches': [
                {'batch_id': 'old', 'enqueued_at': 900, 'retention_seconds': 30,
                 'tasks': ['shared']},
                {'batch_id': 'new', 'enqueued_at': 950, 'retention_seconds': 30,
                 'tasks': ['shared']},
            ],
            'result_checks': [
                {'task_id': 'shared', 'at': 980, 'state': 'value'},
            ],
        }
        report = offline.analyze(payload)
        self.assertEqual(report['completed_lower_bound'], 1)
        support = report['lower_bound_support'][0]
        self.assertIsNone(support['batch_id'])
        self.assertEqual(support['confirmed_by'][0]['at'], 980)
        self.assertEqual(report['completed_upper_bound'], 2)

    def test_done_without_key_is_unresolved_not_success(self):
        report = offline.analyze(_sample_payload())
        unresolved = {(item['task_id'], item['batch_id'])
                      for item in report['unresolved']}
        self.assertIn(('audit-d', 'second'), unresolved)
        self.assertEqual(report['earliest_receipt_position']['task_id'], 'ship-b')
        self.assertLessEqual(report['completed_upper_bound'],
                             report['claims_total'])

    def test_earliest_receipt_prefers_earliest_publish(self):
        report = offline.analyze(_sample_payload())
        earliest = report['earliest_receipt_position']
        self.assertEqual(earliest['task_id'], 'ship-b')
        self.assertEqual(earliest['enqueued_at'], 900)

    def test_real_receipt_then_expired_key_is_still_confirmed(self):
        payload = _sample_payload()
        payload['receipts'] = [
            {'task_id': 'audit-c', 'batch_id': 'first', 'at': 920},
        ]
        payload['result_checks'].append(
            {'task_id': 'audit-c', 'batch_id': 'first', 'at': 1000,
             'state': 'absent', 'snapshot_id': 'later'})
        report = offline.analyze(payload)
        support = {(item['task_id'], item['batch_id'])
                   for item in report['lower_bound_support']}
        self.assertIn(('audit-c', 'first'), support)
        expired = report['expired_after_completion']
        self.assertTrue(any(item['task_id'] == 'audit-c'
                            and item['completed_at'] == 920
                            and item['expired_at'] == 1000
                            for item in expired))

    def test_status_refresh_extends_retention_past_publish(self):
        report = offline.analyze(_sample_payload())
        windows = [item for item in report['retention_windows']
                   if item['task_id'] == 'ship-b']
        self.assertEqual(len(windows), 1)
        window = windows[0]
        self.assertEqual(window['expires_by_publish'], 930)
        self.assertEqual(window['retention_until'], 1030)
        self.assertEqual(window['retention_basis_kind'], 'status_refresh')

    def test_fixture_replays_bounds_and_expiry_contrast(self):
        path = os.path.join(os.path.dirname(__file__), 'fixtures',
                            'offline_ledger.json')
        with open(path) as handle:
            payload = json.load(handle)
        report = offline.analyze(payload)
        self.assertEqual(report['completed_lower_bound'], 3)
        self.assertEqual(report['completed_upper_bound'], 4)
        expired = report['expired_after_completion']
        self.assertTrue(any(item['task_id'] == 'audit-c' and
                            item['completed_at'] == 940 and
                            item['expired_at'] == 1000
                            for item in expired))
        self.assertEqual(report['earliest_receipt_position']['task_id'],
                         'ship-b')
        self.assertEqual(report['earliest_receipt_position']['claim_position'],
                         2)

    def test_upper_bound_support_is_replayable(self):
        report = offline.analyze(_sample_payload())
        decreased = report['completed_upper_bound'] - report['completed_lower_bound']
        excluded = report['upper_bound_support']['excluded_as_not_completed']
        self.assertEqual(decreased, len(excluded))


if __name__ == '__main__':
    unittest.main()
