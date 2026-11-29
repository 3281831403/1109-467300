import pickle

import pytest

from glom import glom, Glommer, Unbatch, UnbatchError, Checkpoint, Iter


def make_spec(**kwargs):
    kwargs.setdefault('window', 8)
    return Unbatch(('sku', 'price', 'in_stock'), flag='in_stock',
                   optional=('price',), **kwargs)


def example_messages():
    # the scenario from the supply channel: five rows A, X, B, C, D,
    # in-warehouse flags [1, 0, 1, 1, 1]
    return [
        {'kind': 'header', 'cursor': 'c0', 'batch': 'B1', 'total': 5, 'currency': 'EUR'},
        {'kind': 'page', 'cursor': 'c1', 'column': 'sku', 'start': 0,
         'values': ['A', 'X', 'B', 'C', 'D']},
        {'kind': 'page', 'cursor': 'c2', 'column': 'in_stock', 'start': 0,
         'values': [1, 0, 1, 1, 1]},
        {'kind': 'seal', 'cursor': 'c3', 'column': 'sku', 'sealed': 5},
        {'kind': 'seal', 'cursor': 'c4', 'column': 'in_stock', 'sealed': 5},
        {'kind': 'page', 'cursor': 'c5', 'column': 'price', 'start': 3, 'values': [80]},
        {'kind': 'page', 'cursor': 'c6', 'column': 'price', 'start': 0, 'values': [30]},
        {'kind': 'page', 'cursor': 'c7', 'column': 'price', 'start': 2, 'values': [None]},
        {'kind': 'page', 'cursor': 'c8', 'column': 'price', 'start': 3, 'values': [88]},
        {'kind': 'seal', 'cursor': 'c9', 'column': 'price', 'sealed': 4},
        {'kind': 'seal', 'cursor': 'c10', 'column': 'price', 'sealed': 5},
    ]


class TrackingIter:
    # wraps an iterable, counting how many items were pulled
    def __init__(self, items):
        self._it = iter(items)
        self.reads = 0

    def __iter__(self):
        return self

    def __next__(self):
        self.reads += 1
        return next(self._it)


def test_basic_flow():
    spec = make_spec()
    rows = [row for row, _ in glom(example_messages(), spec)]
    assert [r['row'] for r in rows] == [0, 2, 3, 4]  # X (row 1) not warehoused
    assert rows[0] == {'row': 0, 'currency': 'EUR', 'sku': 'A', 'in_stock': 1, 'price': 30}
    # explicitly reported null price is kept as None
    assert rows[1] == {'row': 2, 'currency': 'EUR', 'sku': 'B', 'in_stock': 1, 'price': None}
    # corrected before sealing: last report (88) wins over 80
    assert rows[2] == {'row': 3, 'currency': 'EUR', 'sku': 'C', 'in_stock': 1, 'price': 88}
    # unreported optional price is omitted entirely
    assert rows[3] == {'row': 4, 'currency': 'EUR', 'sku': 'D', 'in_stock': 1}
    assert 'price' not in rows[3]


def test_out_of_order_and_empty_pages():
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B2', 'total': 3, 'currency': 'USD'},
        # later page of the same column arrives first
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 2, 'values': ['C']},
        {'kind': 'page', 'cursor': 2, 'column': 'sku', 'start': 0, 'values': ['A', 'B']},
        {'kind': 'page', 'cursor': 3, 'column': 'in_stock', 'start': 0, 'values': [1, 1, 1]},
        {'kind': 'seal', 'cursor': 4, 'column': 'in_stock', 'sealed': 3},
        {'kind': 'seal', 'cursor': 5, 'column': 'price', 'sealed': 3},
        {'kind': 'page', 'cursor': 6, 'column': 'sku', 'start': 1, 'values': []},  # no-op
        {'kind': 'seal', 'cursor': 7, 'column': 'sku', 'sealed': 3},
    ]
    rows = [row for row, _ in glom(messages, make_spec())]
    assert [r['sku'] for r in rows] == ['A', 'B', 'C']


def test_checkpoint_resume_example():
    spec = make_spec()
    stream = glom(TrackingIter(example_messages()), spec)

    row_a, checkpoint = next(stream)
    assert row_a['sku'] == 'A'
    assert checkpoint.cursor == 'c9'
    assert checkpoint.batch == 'B1'
    assert checkpoint.next_row == 1

    # the checkpoint survives a pickle round trip, as when saved and
    # reloaded by another process
    checkpoint = pickle.loads(pickle.dumps(checkpoint))

    # resume over a stream reopened from the checkpoint's cursor
    remaining = [m for m in example_messages() if m['cursor'] == 'c10']
    tracker = TrackingIter(remaining)
    resumed = glom(tracker, spec.resume(checkpoint))

    row_b, ckpt_b = next(resumed)
    assert row_b['sku'] == 'B' and row_b['price'] is None
    row_c, ckpt_c = next(resumed)
    assert row_c['sku'] == 'C' and row_c['price'] == 88
    # B and C came out of the checkpoint; no new messages were read
    assert tracker.reads == 0

    row_d, ckpt_d = next(resumed)
    assert row_d['sku'] == 'D' and 'price' not in row_d
    assert tracker.reads == 1  # exactly the price seal to row 5

    with pytest.raises(StopIteration):
        next(resumed)


def test_resume_with_boundary_violation():
    spec = make_spec()
    stream = glom(example_messages(), spec)
    _, checkpoint = next(stream)
    checkpoint = pickle.loads(pickle.dumps(checkpoint))

    # the reopened stream's first message re-reports a sealed row
    bad_page = {'kind': 'page', 'cursor': 'cX', 'column': 'price', 'start': 3,
                'values': [999]}
    resumed = glom(iter([bad_page]), spec.resume(checkpoint))

    # rows confirmed before the bad news are still delivered
    assert next(resumed)[0]['sku'] == 'B'
    assert next(resumed)[0]['sku'] == 'C'

    with pytest.raises(UnbatchError) as exc_info:
        next(resumed)
    err = exc_info.value
    assert err.batch == 'B1'
    assert err.cursor == 'cX'
    assert err.column == 'price'
    assert err.row == 3  # first violating row of the rejected page

    # and the previously confirmed checkpoint still resumes fine
    good = glom([m for m in example_messages() if m['cursor'] == 'c10'],
                spec.resume(checkpoint))
    assert [r['sku'] for r, _ in good] == ['B', 'C', 'D']


def test_no_source_reads_while_pending():
    spec = make_spec(window=4)
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B3', 'total': 4, 'currency': 'USD'},
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 0, 'values': list('ABCD')},
        {'kind': 'page', 'cursor': 2, 'column': 'in_stock', 'start': 0, 'values': [1, 1, 1, 1]},
        {'kind': 'seal', 'cursor': 3, 'column': 'sku', 'sealed': 4},
        {'kind': 'seal', 'cursor': 4, 'column': 'in_stock', 'sealed': 4},
        {'kind': 'seal', 'cursor': 5, 'column': 'price', 'sealed': 4},
    ]
    tracker = TrackingIter(messages)
    stream = glom(tracker, spec)
    assert tracker.reads == 0  # nothing read before the first pull
    first, _ = next(stream)
    assert first['sku'] == 'A'
    reads_after_first = tracker.reads
    assert reads_after_first == 6  # the whole stream, lazily consumed
    # every following pull comes from the pending queue, no more reads
    for expected_sku in 'BCD':
        row, _ = next(stream)
        assert row['sku'] == expected_sku
        assert tracker.reads == reads_after_first


def test_window_boundary():
    spec = make_spec(window=2)
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B4', 'total': 5, 'currency': 'USD'},
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 1, 'values': ['B', 'C', 'D']},
    ]
    stream = glom(messages, spec)
    with pytest.raises(UnbatchError) as exc_info:
        next(stream)
    err = exc_info.value
    assert err.batch == 'B4'
    assert err.cursor == 1
    assert err.column == 'sku'
    assert err.row == 2  # rows 0 and 1 fit the window, row 2 is the first violation


def test_sealed_rows_cannot_be_re_reported():
    spec = make_spec()
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B5', 'total': 3, 'currency': 'USD'},
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 0, 'values': list('ABC')},
        {'kind': 'seal', 'cursor': 2, 'column': 'sku', 'sealed': 2},
        {'kind': 'page', 'cursor': 3, 'column': 'sku', 'start': 1, 'values': ['Z']},
    ]
    stream = glom(messages, spec)
    with pytest.raises(UnbatchError) as exc_info:
        list(stream)
    err = exc_info.value
    assert (err.batch, err.cursor, err.column, err.row) == ('B5', 3, 'sku', 1)


def test_missing_required_value():
    spec = make_spec()
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B6', 'total': 2, 'currency': 'USD'},
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 0, 'values': ['A']},
        {'kind': 'page', 'cursor': 2, 'column': 'in_stock', 'start': 0, 'values': [1, 1]},
        {'kind': 'seal', 'cursor': 3, 'column': 'sku', 'sealed': 2},  # row 1 has no sku
        {'kind': 'seal', 'cursor': 4, 'column': 'in_stock', 'sealed': 2},
        {'kind': 'seal', 'cursor': 5, 'column': 'price', 'sealed': 2},
    ]
    stream = glom(messages, spec)
    assert next(stream)[0]['sku'] == 'A'
    with pytest.raises(UnbatchError) as exc_info:
        next(stream)
    err = exc_info.value
    assert (err.batch, err.column, err.row) == ('B6', 'sku', 1)


def test_premature_end_of_stream():
    spec = make_spec()
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B7', 'total': 2, 'currency': 'USD'},
        {'kind': 'page', 'cursor': 1, 'column': 'sku', 'start': 0, 'values': list('AB')},
        {'kind': 'seal', 'cursor': 2, 'column': 'sku', 'sealed': 2},
    ]
    with pytest.raises(UnbatchError) as exc_info:
        list(glom(messages, spec))
    assert exc_info.value.batch == 'B7'


def test_header_protocol():
    spec = make_spec()
    # page before header
    with pytest.raises(UnbatchError):
        list(glom([{'kind': 'page', 'cursor': 0, 'column': 'sku', 'start': 0,
                    'values': ['A']}], spec))
    # duplicate header
    messages = [
        {'kind': 'header', 'cursor': 0, 'batch': 'B8', 'total': 1, 'currency': 'USD'},
        {'kind': 'header', 'cursor': 1, 'batch': 'B9', 'total': 1, 'currency': 'USD'},
    ]
    with pytest.raises(UnbatchError):
        list(glom(messages, spec))
    # unknown kind
    with pytest.raises(UnbatchError):
        list(glom([{'kind': 'mystery', 'cursor': 0}], spec))
    # empty batch completes right after the header
    assert list(glom([{'kind': 'header', 'cursor': 0, 'batch': 'B8', 'total': 0,
                       'currency': 'USD'}], spec)) == []


def test_registered_supplier_objects():
    # supplier objects registered with a Glommer for get/iterate work
    # as well as plain dicts
    class Msg:
        def __init__(self, **fields):
            self.__dict__.update(fields)

    class Channel:
        def __init__(self, messages):
            self.messages = messages

    glommer = Glommer()
    glommer.register(Msg, get=lambda msg, name: getattr(msg, name))
    glommer.register(Channel, iterate=lambda channel: iter(channel.messages))

    spec = Unbatch(('sku', 'price', 'in_stock'), window=4, flag='in_stock',
                   optional=('price',), cursor='meta.cursor', kind='meta.kind')
    channel = Channel([
        Msg(meta={'cursor': 0, 'kind': 'header'}, batch='B10', total=1, currency='GBP'),
        Msg(meta={'cursor': 1, 'kind': 'page'}, column='sku', start=0, values=['A']),
        Msg(meta={'cursor': 2, 'kind': 'page'}, column='in_stock', start=0, values=[1]),
        Msg(meta={'cursor': 3, 'kind': 'seal'}, column='sku', sealed=1),
        Msg(meta={'cursor': 4, 'kind': 'seal'}, column='in_stock', sealed=1),
        Msg(meta={'cursor': 5, 'kind': 'seal'}, column='price', sealed=1),
    ])
    rows = list(glommer.glom(channel, spec))
    assert rows[0][0] == {'row': 0, 'currency': 'GBP', 'sku': 'A', 'in_stock': 1}
    assert rows[0][1].cursor == 5


def test_spec_composition():
    # Unbatch slots into existing specs like any other specifier
    target = {'shipment': example_messages()}
    out = glom(target, {'skus': ('shipment', make_spec(), Iter(lambda pair: pair[0]['sku']), list)})
    assert out == {'skus': ['A', 'B', 'C', 'D']}


def test_checkpoint_is_window_sized():
    spec = make_spec(window=2)
    total = 50
    messages = [{'kind': 'header', 'cursor': 0, 'batch': 'B11', 'total': total,
                 'currency': 'USD'}]
    cursor = 1
    for start in range(0, total, 2):
        messages.append({'kind': 'page', 'cursor': cursor, 'column': 'sku',
                         'start': start, 'values': ['s%d' % i for i in range(start, start + 2)]})
        cursor += 1
        messages.append({'kind': 'page', 'cursor': cursor, 'column': 'in_stock',
                         'start': start, 'values': [1, 1]})
        cursor += 1
        messages.append({'kind': 'seal', 'cursor': cursor, 'column': 'sku', 'sealed': start + 2})
        cursor += 1
        messages.append({'kind': 'seal', 'cursor': cursor, 'column': 'in_stock', 'sealed': start + 2})
        cursor += 1
        messages.append({'kind': 'seal', 'cursor': cursor, 'column': 'price', 'sealed': start + 2})
        cursor += 1
    stream = glom(iter(messages), spec)
    for i, (row, checkpoint) in enumerate(stream):
        assert row['row'] == i
        assert len(checkpoint.pending) <= 2
        assert all(len(vals) <= 2 for vals in checkpoint.values.values())
        # round-trips through pickle, ready for another process
        pickle.loads(pickle.dumps(checkpoint))
    assert i == total - 1


def test_resume_validation():
    spec = make_spec()
    with pytest.raises(TypeError):
        spec.resume('not-a-checkpoint')
    stream = glom(example_messages(), spec)
    _, checkpoint = next(stream)
    other = Unbatch(('sku', 'price'), window=8)
    with pytest.raises(ValueError):
        other.resume(checkpoint)


def test_constructor_validation():
    with pytest.raises(ValueError):
        Unbatch((), window=4)
    with pytest.raises(ValueError):
        Unbatch(('sku',), window=0)
    with pytest.raises(ValueError):
        Unbatch(('sku',), window=4, optional=('nope',))
    with pytest.raises(ValueError):
        Unbatch(('sku',), window=4, flag='nope')


def test_repr():
    spec = make_spec()
    assert repr(spec) == ("Unbatch(('sku', 'price', 'in_stock'), flag='in_stock',"
                          " optional=('price',), window=8)")
    assert repr(Checkpoint(('sku',), 'B1', 5, 'EUR', 'c9', 4, {}, {}, [])) == \
        "Checkpoint(batch='B1', total=5, cursor='c9', base=4, pending=0)"
    err = UnbatchError('page crosses window boundary', batch='B1', cursor='c1',
                       column='sku', row=7)
    assert "'B1'" in str(err) and "'c1'" in str(err) and "'sku'" in str(err)
    assert 'row=7' in str(err)
