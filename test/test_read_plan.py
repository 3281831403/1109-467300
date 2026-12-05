import io
import unittest

from hdfs.read_plan import (
    ByteRange,
    EqualityCertificate,
    EqualityQuery,
    ReadCost,
    SignedValue,
    Source,
    PlanningError,
    VerificationModel,
    execute_plan,
    plan_ranges,
)


class FakeHdfsClient(object):
    def __init__(self, files, checksums=None):
        self.files = files
        self.checksums = checksums or {}
        self.read_calls = []
        self.checksum_calls = []

    def read(self, hdfs_path, offset=0, length=None, **kwargs):
        self.read_calls.append((hdfs_path, offset, length))
        data = self.files[hdfs_path][offset:offset + length]
        return io.BytesIO(data)

    def checksum(self, hdfs_path):
        self.checksum_calls.append(hdfs_path)
        return self.checksums.get(hdfs_path, {'algorithm': 'MD5', 'bytes': 'aa', 'length': 0})


def memory_reader(volumes):
    calls = []

    def read_request(request):
        calls.append(request)
        return volumes[request.source.key][request.offset:request.end]

    read_request.calls = calls
    return read_request


class ReadPlanTests(unittest.TestCase):
    def setUp(self):
        self.source_a = Source('snap-a', '/archive/jia', snapshot_root='/archive')
        self.source_b = Source('snap-b', '/archive/yi', snapshot_root='/archive')
        self.query = EqualityQuery(
            'review-front-front',
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_b, 0, 2),
        )
        self.certificate_a_front_to_b_back = EqualityCertificate(
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_b, 2, 4),
            'receipt-a-front-b-back',
        )
        self.certificate_a_back_to_b_front = EqualityCertificate(
            ByteRange(self.source_a, 2, 4),
            ByteRange(self.source_b, 0, 2),
            'receipt-a-back-b-front',
        )
        self.certificates = (
            self.certificate_a_front_to_b_back,
            self.certificate_a_back_to_b_front,
        )

    def test_narrative_example_combines_required_bytes_in_one_a_read(self):
        volumes = {
            self.source_a.key: b'xyzw',
            self.source_b.key: b'zwxy',
        }
        reader = memory_reader(volumes)

        plan = plan_ranges(self.query, self.certificates, cost_model=ReadCost(1, 1))

        self.assertEqual(plan.total_cost, 5)
        self.assertEqual(len(plan.requests), 1)
        request = plan.requests[0]
        self.assertIs(request.source, self.source_a)
        self.assertEqual((request.offset, request.length), (0, 4))
        self.assertEqual(request.cost, 5)
        self.assertEqual(
            request.source.read_path(),
            '/archive/.snapshot/snap-a/jia',
        )

        report = execute_plan(plan, reader=reader)
        self.assertEqual(reader.calls, [request])
        self.assertEqual(report.answers, {'review-front-front': False})
        result = report.result_for('review-front-front')
        self.assertEqual(result.status, 'verified_unequal')
        self.assertEqual(
            [(item.left_offset, item.right_offset, item.left_value, item.right_value)
             for item in result.comparisons if not item.equal],
            [(0, 0, ord('x'), ord('z')), (1, 1, ord('y'), ord('w'))],
        )

    def test_narrative_example_can_verify_equal_with_same_plan(self):
        volumes = {
            self.source_a.key: b'xyxy',
            self.source_b.key: b'xyxy',
        }
        plan = plan_ranges(self.query, self.certificates, cost_model=ReadCost(1, 1))
        report = execute_plan(plan, reader=memory_reader(volumes))

        self.assertEqual(plan.total_cost, 5)
        self.assertEqual(report.answers, {'review-front-front': True})
        self.assertEqual(report.result_for('review-front-front').status,
                         'verified_equal')

    def test_direct_signed_certificate_skips_all_reads(self):
        direct = EqualityCertificate(
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_b, 0, 2),
            'direct-front-front',
        )
        plan = plan_ranges(self.query, self.certificates + (direct,), cost_model=ReadCost(1, 1))

        self.assertEqual(plan.requests, ())
        self.assertEqual(plan.total_cost, 0)
        analysis = plan.model.queries[0]
        self.assertEqual(analysis.state, 'certified_equal')
        self.assertTrue(analysis.equal)

        def forbidden_reader(request):
            raise AssertionError('certified query must not read data')

        report = execute_plan(plan, reader=forbidden_reader)
        self.assertEqual(report.answers, {'review-front-front': True})
        self.assertEqual(report.result_for('review-front-front').status,
                         'certified_equal')

    def test_plain_query_reads_each_original_range_once(self):
        volumes = {
            self.source_a.key: b'ab',
            self.source_b.key: b'ab',
        }
        plan = plan_ranges(self.query, (), cost_model=ReadCost(1, 1))

        self.assertEqual(plan.total_cost, 6)
        self.assertEqual(
            [(request.source.key, request.offset, request.length)
             for request in plan.requests],
            [
                (self.source_a.key, 0, 2),
                (self.source_b.key, 0, 2),
            ],
        )
        report = execute_plan(plan, reader=memory_reader(volumes))
        self.assertTrue(report.answers['review-front-front'])

    def test_batch_queries_share_merged_requests(self):
        queries = [
            EqualityQuery(
                'pair-one',
                ByteRange(self.source_a, 0, 2),
                ByteRange(self.source_b, 0, 2),
            ),
            EqualityQuery(
                'pair-two',
                ByteRange(self.source_a, 2, 4),
                ByteRange(self.source_b, 2, 4),
            ),
        ]
        volumes = {
            self.source_a.key: b'abcd',
            self.source_b.key: b'abcd',
        }
        plan = plan_ranges(queries, (), cost_model=ReadCost(1, 1))

        self.assertEqual(
            [(request.source.key, request.offset, request.length)
             for request in plan.requests],
            [
                (self.source_a.key, 0, 4),
                (self.source_b.key, 0, 4),
            ],
        )
        self.assertEqual(plan.total_cost, 10)
        self.assertEqual(
            {request.request_id: request.basis for request in plan.requests},
            {
                plan.requests[0].request_id: ('pair-one', 'pair-two'),
                plan.requests[1].request_id: ('pair-one', 'pair-two'),
            },
        )

        report = execute_plan(plan, reader=memory_reader(volumes))
        self.assertEqual(report.answers, {'pair-one': True, 'pair-two': True})
        first = report.result_for('pair-one')
        second = report.result_for('pair-two')
        self.assertEqual(
            [(item.left_offset, item.right_offset) for item in first.comparisons],
            [(0, 0), (1, 1)],
        )
        self.assertEqual(
            [(item.left_offset, item.right_offset) for item in second.comparisons],
            [(2, 2), (3, 3)],
        )

    def test_adjacent_same_source_ranges_are_merged_to_save_fixed_charge(self):
        query = EqualityQuery(
            'same-volume-halves',
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_a, 2, 4),
        )
        plan = plan_ranges(query, (), cost_model=ReadCost(1, 1))

        self.assertEqual(len(plan.requests), 1)
        self.assertEqual((plan.requests[0].offset, plan.requests[0].length), (0, 4))
        self.assertEqual(plan.total_cost, 5)

        report = execute_plan(
            plan, reader=memory_reader({self.source_a.key: b'abab'}),
        )
        self.assertTrue(report.answers['same-volume-halves'])

    def test_separated_ranges_remain_separate_when_gap_bytes_cost_more_than_fixed(self):
        query = EqualityQuery(
            'separated',
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_a, 10, 12),
        )
        plan = plan_ranges(query, (), cost_model=ReadCost(1, 1))

        self.assertEqual(
            [(request.offset, request.length, request.cost) for request in plan.requests],
            [(0, 2, 3), (10, 2, 3)],
        )
        self.assertEqual(plan.total_cost, 6)

    def test_merged_request_can_cross_unmodeled_gap_bytes(self):
        query = EqualityQuery(
            'cross-gap',
            ByteRange(self.source_a, 0, 2),
            ByteRange(self.source_a, 10, 12),
        )
        plan = plan_ranges(query, (), cost_model=ReadCost(10, 1))

        self.assertEqual(len(plan.requests), 1)
        request = plan.requests[0]
        self.assertEqual((request.offset, request.length), (0, 12))
        self.assertEqual(request.cost, 22)

        volume = b'ab' + b'.' * 8 + b'ab'
        report = execute_plan(plan, reader=memory_reader({self.source_a.key: volume}))
        self.assertTrue(report.answers['cross-gap'])
        self.assertEqual(report.result_for('cross-gap').status, 'verified_equal')

    def test_signed_outer_segments_do_not_certify_unsigned_sandwich(self):
        query = EqualityQuery(
            'full-eight',
            ByteRange(self.source_a, 0, 8),
            ByteRange(self.source_b, 0, 8),
        )
        certificates = (
            EqualityCertificate(ByteRange(self.source_a, 0, 2),
                                ByteRange(self.source_b, 0, 2), 'left'),
            EqualityCertificate(ByteRange(self.source_a, 6, 8),
                                ByteRange(self.source_b, 6, 8), 'right'),
        )
        plan = plan_ranges(query, certificates, cost_model=ReadCost(1, 1))

        self.assertEqual(
            [(request.source.key, request.offset, request.length)
             for request in plan.requests],
            [
                (self.source_a.key, 2, 4),
                (self.source_b.key, 2, 4),
            ],
        )
        self.assertEqual(plan.total_cost, 10)

        volumes = {
            self.source_a.key: b'01234567',
            self.source_b.key: b'01234567',
        }
        report = execute_plan(plan, reader=memory_reader(volumes))
        result = report.result_for('full-eight')
        self.assertTrue(result.equal)
        self.assertEqual(result.status, 'verified_equal')
        self.assertEqual(
            {item.index: item.basis for item in result.comparisons
             if item.basis == 'certificate'},
            {0: 'certificate', 1: 'certificate', 6: 'certificate', 7: 'certificate'},
        )

    def test_overlapping_certificates_link_only_overlapping_signed_bytes(self):
        model = VerificationModel()
        certificate_one = EqualityCertificate(
            ByteRange(self.source_a, 0, 4),
            ByteRange(self.source_b, 10, 14),
        )
        certificate_two = EqualityCertificate(
            ByteRange(self.source_a, 2, 6),
            ByteRange(self.source_b, 20, 24),
        )
        model.add_certificate(certificate_one)
        model.add_certificate(certificate_two)
        model.add_range(ByteRange(self.source_b, 14, 20))

        find = model.dsu.find
        self.assertEqual(
            find(model.cell_id(ByteRange(self.source_a, 2, 3), 2)),
            find(model.cell_id(ByteRange(self.source_b, 12, 13), 12)),
        )
        self.assertEqual(
            find(model.cell_id(ByteRange(self.source_b, 12, 13), 12)),
            find(model.cell_id(ByteRange(self.source_b, 20, 21), 20)),
        )
        self.assertEqual(
            find(model.cell_id(ByteRange(self.source_a, 4, 5), 4)),
            find(model.cell_id(ByteRange(self.source_b, 22, 23), 22)),
        )
        self.assertNotEqual(
            find(model.cell_id(ByteRange(self.source_b, 14, 15), 14)),
            find(model.cell_id(ByteRange(self.source_b, 20, 21), 20)),
        )

    def test_known_signed_value_propagates_through_certificate_and_reduces_read(self):
        known = SignedValue(ByteRange(self.source_a, 2, 4), b'xy', 'signed-a-back')
        plan = plan_ranges(
            self.query,
            (self.certificate_a_back_to_b_front,),
            known_values=(known,),
            cost_model=ReadCost(1, 1),
        )

        self.assertEqual(len(plan.requests), 1)
        self.assertEqual((plan.requests[0].source.key, plan.requests[0].offset,
                          plan.requests[0].length),
                         (self.source_a.key, 0, 2))
        volumes = {self.source_a.key: b'xy??'}
        report = execute_plan(plan, reader=memory_reader(volumes))
        self.assertTrue(report.answers['review-front-front'])
        self.assertEqual(report.result_for('review-front-front').status,
                         'verified_equal')

    def test_known_equal_values_answer_without_reads(self):
        known_left = SignedValue(ByteRange(self.source_a, 0, 2), b'ab')
        known_right = SignedValue(ByteRange(self.source_b, 0, 2), b'ab')
        plan = plan_ranges(
            self.query,
            (),
            known_values=(known_left, known_right),
        )
        self.assertEqual(plan.requests, ())
        def forbidden_reader(request):
            raise AssertionError('no read expected')

        report = execute_plan(plan, reader=forbidden_reader)
        self.assertTrue(report.answers['review-front-front'])
        self.assertEqual(report.result_for('review-front-front').status,
                         'known_equal')

    def test_client_execution_uses_snapshot_path_and_checksum_evidence(self):
        source = Source('snap-fixed', '/logical/volume', read_path='/snap-fixed/volume')
        query = EqualityQuery(
            'client-query',
            ByteRange(source, 0, 2),
            ByteRange(source, 2, 4),
        )
        checksum = {'algorithm': 'MD5', 'bytes': 'cd', 'length': 4}
        client = FakeHdfsClient(
            {'/snap-fixed/volume': b'abab'},
            checksums={'/snap-fixed/volume': checksum},
        )

        plan = plan_ranges(query, (), cost_model=ReadCost(1, 1))
        report = execute_plan(plan, client=client, include_checksums=True)

        self.assertEqual(client.read_calls, [('/snap-fixed/volume', 0, 4)])
        self.assertEqual(client.checksum_calls, ['/snap-fixed/volume'])
        self.assertTrue(report.answers['client-query'])
        self.assertEqual(report.checksums[source.key], checksum)

    def test_unpinned_live_source_is_rejected(self):
        with self.assertRaises(PlanningError):
            Source('', '/live/volume')

    def test_snapshot_path_in_logical_path_is_accepted(self):
        source = Source('', '/archive/.snapshot/snap-fixed/volume')
        self.assertEqual(source.read_path(), '/archive/.snapshot/snap-fixed/volume')

    def test_dict_inputs_are_supported(self):
        plan = plan_ranges(
            queries=[{
                'query_id': 'dict-query',
                'left': {'snapshot': 's', 'path': '/a', 'start': 0, 'end': 2},
                'right': {'snapshot': 's', 'path': '/b', 'start': 0, 'end': 2},
            }],
            certificates=[{
                'left': {'snapshot': 's', 'path': '/a', 'start': 0, 'end': 2},
                'right': {'snapshot': 's', 'path': '/c', 'start': 4, 'end': 6},
            }],
        )
        self.assertEqual(plan.query_ids, ('dict-query',))
        self.assertTrue(plan.requests)
        self.assertTrue(all(request.source.snapshot == 's' for request in plan.requests))

    def test_invalid_certificate_length_rejected(self):
        with self.assertRaises(PlanningError):
            EqualityCertificate(
                ByteRange(self.source_a, 0, 2),
                ByteRange(self.source_b, 0, 3),
            )


if __name__ == '__main__':
    unittest.main()
