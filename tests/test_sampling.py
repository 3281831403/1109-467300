import io
import json

import pytest

import simdjson
import simdjson.sampling as sampling
from simdjson import ArraySlice, Occurrence, ProjectionError, Sample


RECORD_ONE = (
    b'{"desc":"first","d\\u0065sc":"second",'
    b'"items":[{"sku":"A0"},{"sku":"A1"},{"sku":"A2"}],'
    b'"unselected":2147483648,"noise":"' + b'z' * 200 + b'"}'
)
RECORD_BAD_TAIL = b'{"short":"must-not-publish","items":[{"sku":9}]} junk'
RECORD_THREE = (
    b'{"desc":"x","d\\u0065sc":"y",'
    b'"items":[{"sku":"B0"},{"sku":"B1"}],"unselected":7}'
)
PAYLOAD = RECORD_ONE + b'\n' + RECORD_BAD_TAIL + b'\n' + RECORD_THREE + b'\n'

PLAN = Sample([
    Occurrence('desc', 2, projection='A'),
    ArraySlice('/items', 1, 2, field='sku', projection='A'),
    ArraySlice('/items', 0, 2, field='sku', projection='B'),
    Occurrence('desc', 2, projection='B'),
])


class OneShotReader(io.BytesIO):
    """A reader whose contents can only be consumed once."""

    def __init__(self, data):
        super().__init__(data)
        self.read_calls = 0
        self.bytes_read = 0

    def read(self, size=-1):
        self.read_calls += 1
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def test_full_narrative_from_memory():
    with simdjson.parse_sample(PAYLOAD, PLAN, batch_size=1024) as stream:
        first = next(stream)
        assert first.line == 1
        # True document order: the second desc precedes the items array.
        assert first.values == {
            'A': ['second', 'A1'],
            'B': ['second', 'A0', 'A1'],
        }
        # Three distinct positions materialized, not one per destination.
        assert first.materialized == 3
        # Shared original positions are the very same Python object.
        assert first.values['A'][0] is first.values['B'][0]
        assert first.values['A'][1] is first.values['B'][2]

        ledger = [
            (entry.path, [(d.projection, d.position) for d in entry.destinations])
            for entry in first.receipt
        ]
        assert ledger == [
            ('/desc', [('A', 0), ('B', 0)]),
            ('/items/0/sku', [('B', 1)]),
            ('/items/1/sku', [('A', 1), ('B', 2)]),
        ]

        with pytest.raises(ProjectionError) as caught:
            next(stream)
        # The syntactically bad line publishes none of its earlier fields.
        assert caught.value.line == 2
        assert caught.value.path is None

        third = next(stream)
        assert third.line == 3
        assert third.values == {
            'A': ['y', 'B1'],
            'B': ['y', 'B0', 'B1'],
        }
        with pytest.raises(StopIteration):
            next(stream)
        assert stream.closed


def test_unselected_int32_column_is_readable():
    # 2147483648 lives on a column the plan does not select.
    plan = Sample([Occurrence('desc', 1, projection='D')])
    with simdjson.parse_sample(PAYLOAD, plan) as stream:
        record = next(stream)
    assert record.values == {'D': ['first']}
    assert record.materialized == 1


def test_selecting_overflowing_column_reports_line_and_path():
    plan = Sample([Occurrence('unselected', 1, projection='C')])
    with simdjson.parse_sample(PAYLOAD, plan) as stream:
        with pytest.raises(ProjectionError) as caught:
            next(stream)
    error = caught.value
    assert error.line == 1
    assert error.path == '/unselected'
    assert '2147483648' in str(error)


@pytest.mark.parametrize('value,ok', [
    (2147483647, True),
    (-2147483648, True),
    (2147483648, False),
    (-2147483649, False),
])
def test_int32_boundary_only_applies_to_selected_numbers(value, ok):
    line = json.dumps({'n': value}).encode()
    with simdjson.parse_sample(line, Sample([Occurrence('n', 1)])) as stream:
        if ok:
            assert next(stream).values['default'] == [value]
        else:
            with pytest.raises(ProjectionError) as caught:
                next(stream)
            assert caught.value.path == '/n'
    # The same number never trips the check on an unselected column.
    safe = json.dumps({'n': value, 'other': value}).encode()
    with simdjson.parse_sample(safe, Sample([Occurrence('other', 1)])) as stream:
        if ok:
            assert next(stream).values['default'] == [value]
        else:
            with pytest.raises(ProjectionError):
                next(stream)


def test_file_source_is_read_once_with_bounded_reads():
    source = OneShotReader(PAYLOAD)
    # Larger than any single record, smaller than the whole payload, so the
    # source must be probed more than once while every byte is still consumed.
    with simdjson.load_sample(source, PLAN, batch_size=384) as stream:
        records, errors = [], 0
        while True:
            try:
                records.append(next(stream))
            except ProjectionError:
                errors += 1
            except StopIteration:
                break
    assert source.bytes_read == len(PAYLOAD)
    assert source.read_calls >= 2  # bounded reads, not a single whole-file read
    assert errors == 1
    assert [record.line for record in records] == [1, 3]
    assert stream.materialized_total == 6
    assert not source.closed  # caller-owned files stay open


def test_short_reads_split_every_boundary():
    source = OneShotReader(PAYLOAD)

    class TinyReader(OneShotReader):
        def read(self, size=-1):
            return super().read(min(size, 3))

    source = TinyReader(PAYLOAD)
    with simdjson.load_sample(source, PLAN, batch_size=1024) as stream:
        first = next(stream)
        with pytest.raises(ProjectionError):
            next(stream)
        third = next(stream)
    assert first.values['A'] == ['second', 'A1']
    assert third.values['A'] == ['y', 'B1']
    assert source.bytes_read == len(PAYLOAD)


def test_read_volume_and_materialized_node_count():
    long_strings = b','.join(
        b'"pad%03d":"%s"' % (i, b'q' * 500) for i in range(40)
    )
    # Escaped duplicate keys, all unrequested except the second occurrence.
    record = (
        b'{"desc":1,"d\\u0065sc":2,"d\\u0065sc":3,'
        b'"items":[{"sku":10},{"sku":11},{"sku":12},{"sku":13}],'
        + long_strings + b'}'
    )
    source = OneShotReader(record + b'\n')
    plan = Sample([
        Occurrence('desc', 2, projection='A'),
        ArraySlice('/items', 1, 3, field='sku', projection='A'),
        ArraySlice('/items', 0, 3, field='sku', projection='B'),
    ])
    with simdjson.load_sample(source, plan, batch_size=65536) as stream:
        result = next(stream)
    assert source.bytes_read == len(record) + 1
    # Second desc + items[1].sku + items[2].sku + items[0].sku = four nodes.
    assert result.materialized == 4
    assert result.values['A'] == [2, 11, 12]
    assert result.values['B'] == [10, 11, 12]
    # The overlapping sku is one object shared by both projections.
    a_skus = result.values['A'][1:]
    b_skus = result.values['B'][1:]
    assert a_skus[0] is b_skus[0] and a_skus[1] is b_skus[1]


def test_only_requested_fragments_reach_the_parser():
    calls = []

    class CountingParser(simdjson.Parser):
        def parse(self, src, recursive=False):
            calls.append((bytes(src), recursive))
            return super().parse(src, recursive)

    original = sampling.Parser
    sampling.Parser = CountingParser
    try:
        with simdjson.parse_sample(RECORD_ONE, PLAN) as stream:
            next(stream)
    finally:
        sampling.Parser = original

    # One whole-line syntax check plus one parse per distinct selected node.
    assert len(calls) == 1 + 3
    assert calls[0] == (RECORD_ONE, False)
    fragments = [fragment for fragment, _ in calls[1:]]
    assert b'"second"' in fragments
    assert b'"A0"' in fragments
    assert b'"A1"' in fragments
    # The long unrequested string is never parsed on its own.
    assert all(b'z' * 200 not in fragment for fragment in fragments)
    assert all(recursive for _, recursive in calls[1:])


def test_escaped_duplicate_keys_count_in_document_order():
    line = b'{"a":1,"\\u0061":2,"a":3}'
    plan = Sample([Occurrence('a', occurrence) for occurrence in (1, 2, 3)])
    with simdjson.parse_sample(line, plan) as stream:
        record = next(stream)
    assert record.values['default'] == [1, 2, 3]
    assert [entry.occurrence for entry in record.receipt] == [1, 2, 3]
    assert [entry.path for entry in record.receipt] == ['/a', '/a', '/a']


def test_missing_occurrence_and_array_path():
    line = b'{"other":1}'
    with simdjson.parse_sample(line, Sample([Occurrence('desc', 1)])) as stream:
        record = next(stream)
    assert record.values == {'default': []}

    with simdjson.parse_sample(
        line, Sample([ArraySlice('/items', 0, 1, field='sku')])
    ) as stream:
        with pytest.raises(ProjectionError) as caught:
            next(stream)
    assert caught.value.path == '/items'
    assert caught.value.line == 1


def test_array_range_exceeds_size():
    line = b'{"items":[{"sku":1},{"sku":2}]}'
    plan = Sample([ArraySlice('/items', 0, 3, field='sku')])
    with simdjson.parse_sample(line, plan) as stream:
        with pytest.raises(ProjectionError) as caught:
            next(stream)
    assert caught.value.path == '/items'
    assert 'exceeds 2 element' in str(caught.value)


def test_missing_subfield_reports_element_path():
    line = b'{"items":[{"sku":1},{}]}'
    plan = Sample([ArraySlice('/items', 0, 2, field='sku')])
    with simdjson.parse_sample(line, plan) as stream:
        with pytest.raises(ProjectionError) as caught:
            next(stream)
    assert caught.value.path == '/items/1'


def test_root_array_and_whole_element_selection():
    line = b'[{"v":1},{"v":2},{"v":3}]'
    plan = Sample([ArraySlice('', 1, 3)])
    with simdjson.parse_sample(line, plan) as stream:
        record = next(stream)
    assert record.values['default'] == [{'v': 2}, {'v': 3}]
    assert [entry.path for entry in record.receipt] == ['/1', '/2']


def test_invalid_line_does_not_publish_earlier_fields():
    line = b'{"short":1} tail'
    with simdjson.parse_sample(
        line, Sample([Occurrence('short', 1)])
    ) as stream:
        with pytest.raises(ProjectionError) as caught:
            next(stream)
    assert caught.value.line == 1


def test_stream_resumes_after_bad_line_under_same_plan():
    good = b'{"desc":"ok"}'
    payload = good + b'\n{bad\n' + good + b'\n'
    plan = Sample([Occurrence('desc', 1)])
    with simdjson.parse_sample(payload, plan) as stream:
        assert next(stream).values == {'default': ['ok']}
        with pytest.raises(ProjectionError):
            next(stream)
        resumed = next(stream)
    assert resumed.line == 3
    assert resumed.values == {'default': ['ok']}


def test_blank_lines_and_crlf_and_bom():
    payload = b'\xef\xbb\xbf\r\n{"desc":1}\r\n\n{"desc":2}\n'
    with simdjson.parse_sample(
        payload, Sample([Occurrence('desc', 1)])
    ) as stream:
        records = list(stream)
    assert [record.line for record in records] == [2, 4]
    assert [record.values['default'] for record in records] == [[1], [2]]


def test_oversized_record_rejected_for_both_sources():
    record = b'"' + b'x' * 100 + b'"'
    with simdjson.parse_sample(record + b'\n', Sample([Occurrence('a', 1)]),
                               batch_size=64) as stream:
        with pytest.raises(ProjectionError):
            next(stream)
    source = OneShotReader(record + b'\n')
    with simdjson.load_sample(source, Sample([Occurrence('a', 1)]),
                              batch_size=64) as stream:
        with pytest.raises(ProjectionError):
            next(stream)
        assert next(stream, None) is None


def test_path_based_file(tmp_path):
    path = tmp_path / 'records.ndjson'
    path.write_bytes(PAYLOAD)
    with simdjson.load_sample(path, PLAN, batch_size=1024) as stream:
        first = next(stream)
        with pytest.raises(ProjectionError):
            next(stream)
        third = next(stream)
    assert first.values['B'] == ['second', 'A0', 'A1']
    assert third.line == 3


def test_context_manager_and_closed_state():
    stream = simdjson.parse_sample(b'{"a":1}\n', Sample([Occurrence('a', 1)]))
    assert not stream.closed
    with stream as entered:
        assert entered is stream
        assert next(stream).values == {'default': [1]}
    assert stream.closed
    assert list(stream) == []
    stream.close()


def test_reject_text_file():
    with pytest.raises(TypeError):
        simdjson.load_sample(io.StringIO('{"a":1}\n'), Sample([Occurrence('a', 1)]))


@pytest.mark.parametrize('size', [0, -1, 31, 2 ** 100, 1.5, '64', True])
def test_invalid_batch_size(size):
    sample = Sample([Occurrence('a', 1)])
    with pytest.raises((TypeError, ValueError, OverflowError)):
        simdjson.parse_sample(b'', sample, batch_size=size)
    with pytest.raises((TypeError, ValueError, OverflowError)):
        simdjson.load_sample(io.BytesIO(), sample, batch_size=size)


def test_plan_validation():
    with pytest.raises(ValueError):
        Sample([])
    with pytest.raises(ValueError):
        Occurrence('', 1)
    with pytest.raises(ValueError):
        Occurrence('a', 0)
    with pytest.raises(ValueError):
        Occurrence('a', 2147483648)
    with pytest.raises(ValueError):
        ArraySlice('items', 0, 1)
    with pytest.raises(ValueError):
        ArraySlice('/items', 2, 1)
    with pytest.raises(ValueError):
        ArraySlice('/items', 2147483648, 2147483649)
    with pytest.raises(TypeError):
        Sample([object()])


def test_sample_requires_sample_object():
    with pytest.raises(TypeError):
        simdjson.parse_sample(b'{}', [])
    with pytest.raises(TypeError):
        simdjson.load_sample(io.BytesIO(), [])


def test_nested_occurrence_path():
    line = b'{"meta":{"k":1,"k":2}}'
    plan = Sample([Occurrence('k', 2, path='/meta')])
    with simdjson.parse_sample(line, plan) as stream:
        record = next(stream)
    assert record.values['default'] == [2]
    assert record.receipt.entries[0].path == '/meta/k'


def test_original_parser_object_and_array_apis_still_work(parser):
    doc = parser.parse(RECORD_ONE)
    assert isinstance(doc, simdjson.Object)
    assert isinstance(doc['items'], simdjson.Array)
    assert doc['items'][1]['sku'] == 'A1'
    assert len(doc) == 5
    assert list(doc.keys()) == ['desc', 'desc', 'items', 'unselected', 'noise']


def test_string_input_and_stream_counters():
    text = '{"desc":1}\n{"desc":2}\n'
    with simdjson.parse_sample(text, Sample([Occurrence('desc', 1)])) as stream:
        assert stream.bytes_read == len(text.encode('utf-8'))
        records = list(stream)
    assert [record.values['default'] for record in records] == [[1], [2]]
    assert stream.lines_seen == 2
    assert stream.records_emitted == 2
    assert stream.materialized_total == 2
    assert stream.closed


def test_reentrant_next_and_close_are_rejected():
    payload = b'{"items":[{"sku":1}]}\n'
    plan = Sample([ArraySlice('/items', 0, 1, field='sku')])

    class ReentrantReader(io.BytesIO):
        def read(self, size=-1):
            with pytest.raises(RuntimeError, match='executing'):
                next(stream)
            with pytest.raises(RuntimeError, match='executing'):
                stream.close()
            return super().read(size)

    stream = simdjson.load_sample(ReentrantReader(payload), plan)
    assert next(stream).values == {'default': [1]}
    stream.close()
    with pytest.raises(StopIteration):
        next(stream)


def test_wanted_field_before_bad_tail_is_never_published():
    plan = Sample([Occurrence('short', 1)])
    stream = simdjson.parse_sample(RECORD_BAD_TAIL, plan)
    with pytest.raises(ProjectionError) as caught:
        next(stream)
    assert caught.value.line == 1
    # Nothing was emitted for the syntactically invalid record.
    assert stream.records_emitted == 0
    assert stream.materialized_total == 0


def test_unselected_long_strings_are_not_materialized():
    record = (
        b'{"keep":1,"noise":"' + b'q' * 1000
        + b'","more":{"nested":"' + b'r' * 1000 + b'"}}'
    )
    plan = Sample([Occurrence('keep', 1)])
    with simdjson.parse_sample(record, plan) as stream:
        result = next(stream)
    assert result.values == {'default': [1]}
    assert result.materialized == 1
    assert result.receipt.entries[0].path == '/keep'
