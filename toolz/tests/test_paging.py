import pytest

from toolz.paging import (Source, MergedRecord, Checkpoint, DeliveryState,
                          Page, PageDelivery)


class GuardedShard:
    """List-backed shard that records reads and refuses cleaned rows."""

    def __init__(self, name, rows):
        self.name = name
        self.rows = list(rows)
        self.accessed = []
        self.unavailable = set()

    def remove_rows(self, *indices):
        self.unavailable.update(indices)

    def open_at(self, position):
        for index in range(position, len(self.rows)):
            if index in self.unavailable:
                raise AssertionError(
                    'shard %r read cleaned row %d' % (self.name, index))
            self.accessed.append(index)
            yield self.rows[index]

    def source(self):
        return Source(self.name, self.rows, self.open_at)


def row(minute, serial):
    return (minute, serial, 'payload-%s' % serial)


def key_of(value):
    return value[0], value[1]


def make_station_shards():
    north = GuardedShard('north',
                         [row(100, 'B'), row(100, 'C'), row(101, 'E')])
    south = GuardedShard('south',
                         [row(100, 'A'), row(100, 'C'), row(100, 'D')])
    return north, south


def delivery(shards, state=None, receipts=(), page_size=1,
             max_in_flight=3):
    return PageDelivery([shard.source() for shard in shards],
                        page_size=page_size,
                        max_in_flight=max_in_flight,
                        key=key_of, state=state, receipts=receipts)


def drain_pages(d):
    pages = []
    while True:
        page = d.next_page()
        if page is not None:
            pages.append(page)
            continue
        if d.is_exhausted:
            return pages
        # Window full: acknowledge the oldest open page.
        oldest = min(d.get_state().checkpoints)
        d.acknowledge(oldest)


def test_merged_records_dedup_and_copies():
    north, south = make_station_shards()
    pages = drain_pages(delivery([north, south]))
    records = [record for page in pages for record in page.records]

    assert [record.key for record in records] == [
        (100, 'A'), (100, 'B'), (100, 'C'), (100, 'D'), (101, 'E')]

    a, b, c, d, e = records
    assert a.copies == (('south', 0),)
    assert b.copies == (('north', 0),)
    assert c.copies == (('north', 1), ('south', 1))
    assert d.copies == (('south', 2),)
    assert e.copies == (('north', 2),)
    assert c.value == row(100, 'C')


def test_page_numbers_are_stable_and_one_based():
    north, south = make_station_shards()
    pages = drain_pages(delivery([north, south], page_size=2))
    assert [page.number for page in pages] == [1, 2, 3]
    assert [len(page.records) for page in pages] == [2, 2, 1]
    # A page may break inside the same posting minute.
    assert [record.key[0] for record in pages[0].records] == [100, 100]


def test_window_blocks_new_pages_until_acknowledged():
    north, south = make_station_shards()
    d = delivery([north, south], max_in_flight=3)
    first = [d.next_page().number for _ in range(3)]
    assert first == [1, 2, 3]
    assert d.next_page() is None
    assert not d.is_exhausted

    d.acknowledge(1)
    assert d.next_page().number == 4
    assert d.next_page() is None

    d.acknowledge(2)
    assert d.next_page().number == 5
    assert d.next_page() is None

    for number in (3, 4, 5):
        d.acknowledge(number)
    assert d.next_page() is None
    assert d.is_exhausted


def test_acknowledging_unknown_future_page_fails():
    north, south = make_station_shards()
    d = delivery([north, south])
    d.next_page()
    with pytest.raises(ValueError):
        d.acknowledge(99)


def test_state_roundtrip_holds_positions_only():
    north, south = make_station_shards()
    d = delivery([north, south], page_size=2)
    d.next_page()
    d.next_page()
    d.next_page()
    # Page 2 is confirmed while older page 1 is still open, so it stays in
    # the window and must survive in the recovery state.
    d.acknowledge(2)

    data = d.get_state().to_dict()
    restored = DeliveryState.from_dict(data)
    assert restored == d.get_state()

    def contains_payload(node):
        if isinstance(node, dict):
            return any(contains_payload(value) for value in node.values())
        if isinstance(node, (list, tuple)):
            return any(contains_payload(value) for value in node)
        return isinstance(node, tuple) and len(node) == 3

    assert not contains_payload(data)
    assert data['next_number'] == 4
    assert set(data['acknowledged']) == {2}
    assert {item['number'] for item in data['checkpoints']} == {1, 3}


def test_restart_redelivers_only_unacknowledged_without_cleaned_reads():
    north, south = make_station_shards()
    d = delivery([north, south])
    page1 = d.next_page()
    page2 = d.next_page()
    page3 = d.next_page()
    assert [page.number for page in (page1, page2, page3)] == [1, 2, 3]

    d.acknowledge(1)  # receipt for page 1 reached the merge side
    state = d.get_state().to_dict()

    # Only rows covered by receipts that actually landed may be cleaned:
    # page 1 owns south row 0, page 3 owns north row 1 and south row 1.
    # North row 0 (page 2, B) is unacknowledged and must stay readable.
    north = GuardedShard('north', north.rows)
    south = GuardedShard('south', south.rows)
    north.remove_rows(1)
    south.remove_rows(0, 1)

    restarted = delivery([north, south], state=state, receipts=[1, 3])
    redelivered = restarted.next_page()
    assert redelivered.number == 2
    assert redelivered == page2
    assert redelivered.records[0].copies == (('north', 0),)

    # Only north row 0 (B) is read; C rows and cleaned rows are untouched.
    assert north.accessed == [0]
    assert south.accessed == []

    # Page 4 is new and fits the three-page window (2 open, 3 counts too).
    page4 = restarted.next_page()
    assert page4.number == 4
    assert page4.records[0].key == (100, 'D')
    assert restarted.next_page() is None

    restarted.acknowledge(2)
    page5 = restarted.next_page()
    assert page5.number == 5
    assert page5.records[0].key == (101, 'E')


def test_restart_redelivers_both_unacknowledged_pages():
    north, south = make_station_shards()
    d = delivery([north, south])
    page1 = d.next_page()
    page2 = d.next_page()
    page3 = d.next_page()
    d.acknowledge(1)
    state = d.get_state().to_dict()

    north = GuardedShard('north', north.rows)
    south = GuardedShard('south', south.rows)
    south.remove_rows(0)  # only page 1's row (south row 0) is gone

    restarted = delivery([north, south], state=state, receipts=[1])
    assert restarted.next_page() == page2
    again_c = restarted.next_page()
    assert again_c == page3
    assert again_c.records[0].copies == (('north', 1), ('south', 1))
    assert north.accessed == [0, 1]
    assert south.accessed == [1]

    page4 = restarted.next_page()
    assert page4.records[0].key == (100, 'D')


def test_redelivery_keeps_page_content_and_sources_under_fuzz():
    import random

    rng = random.Random(20261130)
    for _ in range(40):
        shard_data = []
        all_rows = []
        for name in ('a', 'b', 'c', 'd'):
            rows = []
            for minute in rng.sample(range(50), rng.randrange(5, 20)):
                value = row(minute, rng.randrange(4))
                rows.append(value)
                all_rows.append((name, value))
            rows.sort(key=key_of)
            shard_data.append((name, rows))

        expected = {}
        for name, value in all_rows:
            record = expected.setdefault(
                key_of(value), {'value': value, 'copies': []})
            record['copies'].append((name, shard_row(rows_of(shard_data,
                                                             name),
                                                     value)))
        expected_records = [
            MergedRecord(key, info['value'], sorted(info['copies']))
            for key, info in sorted(expected.items())]

        guards = [GuardedShard(name, rows) for name, rows in shard_data]
        page_size = rng.randrange(1, 4)
        max_in_flight = rng.randrange(1, 5)
        d = delivery(guards, page_size=page_size,
                     max_in_flight=max_in_flight)

        delivered = {}
        on_disk = set()
        crash_after = rng.randrange(1, 8)
        delivered_count = 0

        for _ in range(300):
            page = d.next_page()
            if page is None:
                if d.is_exhausted:
                    break
                open_pages = sorted(d.get_state().checkpoints)
                if rng.random() < 0.8 and open_pages:
                    d.acknowledge(open_pages[0])
                    on_disk.add(open_pages[0])
                continue

            delivered_count += 1
            if page.number in delivered:
                assert page == delivered[page.number]
            else:
                delivered[page.number] = page

            if delivered_count >= crash_after and rng.random() < 0.3:
                state = d.get_state().to_dict()
                receipts = sorted(on_disk)
                guards = [GuardedShard(name, rows)
                          for name, rows in shard_data]
                # Rows covered by receipts on disk may have been cleaned;
                # reopening must never need them again.
                covered = {name: set() for name, _ in shard_data}
                for number in receipts:
                    checkpoint = delivered[number].checkpoint
                    for name in covered:
                        covered[name].update(
                            range(checkpoint.start[name],
                                  checkpoint.end[name]))
                for guard in guards:
                    guard.remove_rows(*covered[guard.name])
                d = delivery(guards, state=state, receipts=receipts,
                             page_size=page_size,
                             max_in_flight=max_in_flight)
                crash_after = delivered_count + rng.randrange(1, 8)

        merged = [record for number in sorted(delivered)
                  for record in delivered[number].records]
        assert merged == expected_records


def rows_of(shard_data, name):
    for shard_name, rows in shard_data:
        if shard_name == name:
            return rows
    raise KeyError(name)


def shard_row(rows, value):
    return next(index for index, candidate in enumerate(rows)
                if candidate == value)


def test_default_key_uses_rows_directly():
    left = GuardedShard('left', [1, 3, 5])
    right = GuardedShard('right', [2, 3, 5])
    d = PageDelivery([left.source(), right.source()], page_size=2,
                     max_in_flight=4)
    pages = drain_pages(d)
    records = [record for page in pages for record in page.records]
    assert [record.key for record in records] == [1, 2, 3, 5]
    assert records[2].copies == (('left', 1), ('right', 1))
    assert records[3].copies == (('left', 2), ('right', 2))


def test_empty_shards_and_single_shard():
    empty = GuardedShard('empty', [])
    only = GuardedShard('only', [row(1, 'X')])
    d = delivery([empty, only])
    page = d.next_page()
    assert page.records[0].copies == (('only', 0),)
    d.acknowledge(1)
    assert d.next_page() is None
    assert d.is_exhausted


def test_all_empty_shards_are_exhausted_immediately():
    d = delivery([GuardedShard('a', []), GuardedShard('b', [])])
    assert d.next_page() is None
    assert d.is_exhausted


def test_first_delivery_reads_page_by_page_without_full_scan():
    big = GuardedShard('big', [row(minute, 'X') for minute in range(1000)])
    small = GuardedShard('small', [row(0, 'Y')])
    d = delivery([big, small], page_size=2, max_in_flight=1)

    page = d.next_page()
    assert len(page.records) == 2
    # Only the heap heads and one page's worth of rows are touched;
    # the 1000-row shard is never scanned up front.
    assert len(big.accessed) <= 4 and max(big.accessed) < 4
    assert d.next_page() is None
    d.acknowledge(1)
    assert d.next_page() is not None


def test_confirmed_middle_page_keeps_occupying_the_window():
    north, south = make_station_shards()
    d = delivery([north, south], max_in_flight=3)
    for _ in range(3):
        d.next_page()
    d.acknowledge(2)  # confirmed, but pages 1 and 3 still bracket it

    state = d.get_state().to_dict()
    assert set(state['acknowledged']) == {2}
    assert d.in_flight == 3
    assert d.next_page() is None  # the confirmed page still holds a slot

    d.acknowledge(1)  # now only page 3 and compacted-away 1/2 remain
    assert d.in_flight == 1
    assert d.next_page().number == 4


def test_invalid_arguments():
    shard = GuardedShard('s', [row(1, 'X')])
    with pytest.raises(ValueError):
        PageDelivery([shard.source()], page_size=0, max_in_flight=1)
    with pytest.raises(ValueError):
        PageDelivery([shard.source()], page_size=1, max_in_flight=0)

    duplicate = GuardedShard('s', [row(2, 'Y')])
    with pytest.raises(ValueError):
        PageDelivery([shard.source(), duplicate.source()],
                     page_size=1, max_in_flight=1)


def test_state_shard_mismatch_is_rejected():
    north, south = make_station_shards()
    d = delivery([north, south])
    d.next_page()
    state = d.get_state().to_dict()

    other = GuardedShard('west', north.rows)
    with pytest.raises(ValueError):
        delivery([north, other], state=state)


def test_old_receipts_are_idempotent():
    north, south = make_station_shards()
    d = delivery([north, south], max_in_flight=2)
    d.next_page()
    d.next_page()
    d.acknowledge(1)
    d.acknowledge(2)
    state = d.get_state().to_dict()

    north = GuardedShard('north', north.rows)
    south = GuardedShard('south', south.rows)
    restarted = delivery([north, south], state=state,
                         receipts=[1, 2, 1])
    assert restarted.in_flight == 0
    assert restarted.next_page().number == 3


def test_checkpoint_serialization():
    checkpoint = Checkpoint(2, {'a': 0, 'b': 1}, {'a': 2, 'b': 1})
    assert Checkpoint.from_dict(checkpoint.to_dict()) == checkpoint
