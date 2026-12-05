# -*- coding: utf-8 -*-
from __future__ import absolute_import, print_function, division


from petl.test.helpers import ieq
from petl.transform.warehouse import (
    LEFT, RIGHT, ColumnPair, ReceiptTable, WarehouseHistory,
    verify_sources, warehouse_attribution,
    RULE_QUOTA, RULE_NO_PERMIT, RULE_FAILED_CHECK,
    RULE_SPLIT_ATTRIBUTION, RULE_SIDE_CONFLICT,
)


HEADER = ('source', 'occurrence', 'permit', 'recv_qty', 'book_qty',
          'declared', 'received', 'gross', 'tare', 'net')


def _table(name, rows, stamp, required=None, permit=True):
    data = [HEADER]
    for occ, values in rows:
        data.append((values.pop('source', 'SB'), occ,
                     values.pop('permit', permit),
                     values.get('recv_qty'), values.get('book_qty'),
                     values.get('declared'), values.get('received'),
                     values.get('gross'), values.get('tare'),
                     values.get('net')))
    return ReceiptTable(name, data, stamp=stamp,
                        required_sides={'qty': required} if required else None)


def _pair():
    # 一对重名数量列：左摆用实收列，右摆用账面列。
    return ColumnPair('qty', left='recv_qty', right='book_qty',
                      required=True)


def test_verify_sources_story_numbers():
    # 毛重 7、8，皮重 2、3，净重 5、6：7-2=5、8-3=5 可过；
    # 8、2、5：8-2=6!=5，没有一条原件能通过三栏公式。
    rows = (('source', 'occurrence', 'permit', 'declared', 'received',
             'gross', 'tare', 'net'),
            ('SB', 1, True, 10, 7, 7, 2, 5),
            ('SB', 2, True, 10, 8, 8, 3, 5),
            ('SB', 3, True, 10, 8, 8, 2, 5))
    checks = verify_sources([ReceiptTable('T', rows)])
    problems = list(checks)[1:]
    assert len(problems) == 1
    table, rownum, check, expected, actual, detail = problems[0]
    assert (table, rownum, check, expected, actual) == \
        ('T', 3, 'net_formula', 6, 5)

    # 实收超过申报同样要核实出来。
    rows2 = (('source', 'occurrence', 'permit', 'declared', 'received'),
             ('SB', 4, True, 5, 9))
    checks2 = verify_sources([ReceiptTable('T2', rows2)])
    problem = list(checks2)[1]
    assert problem[2] == 'received_not_over_declared'
    assert problem[3] == 5 and problem[4] == 9


def _build_day_one():
    # 甲必须参加、实收放左；乙在 B1、B2 都要求放右，旧签证明同一发生 O1。
    table_a = _table('A', [('OA', {'source': 'SA', 'recv_qty': 3,
                                   'book_qty': 3})],
                     stamp='S1', required=LEFT)
    table_b1 = _table('B1', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    table_b2 = _table('B2', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    return table_a, table_b1, table_b2


def test_day_one_left_with_one_quota_isolates_one_yi_occurrence():
    tables = _build_day_one()
    history = WarehouseHistory()
    result = warehouse_attribution(
        tables, [_pair()], quota=1, history=history, as_of='day1')

    # 右摆过不了甲的硬性左摆（甲的原号不可疑、不能隔离）；左摆只需隔离
    # 乙的同一个原号 O1，一条额度正好够。
    assert len(result.placements) == 1
    placement = result.placements[0]
    assert placement.side == LEFT
    assert placement.isolated == (('SB', 'O1'),)
    assert any(r.startswith(RULE_SIDE_CONFLICT) for r in placement.reasons)

    quarantined = result.quarantined
    assert len(quarantined) == 1
    record = quarantined[0]
    assert (record.source, record.occurrence) == ('SB', 'O1')
    assert record.tables == ('B1', 'B2')
    assert record.permit_evidence  # 只有带许可的可疑原单能进隔离
    assert result.blocked == []
    # 确认隔离与预检分交：本场景没有定不了列位的预检单。
    assert result.pending == []


def test_same_stamp_shares_one_placement():
    tables = _build_day_one()
    result = warehouse_attribution(tables, [_pair()])
    placement = result.placements[0]
    assert placement.tables == ('A', 'B1', 'B2')
    assert len(result.placements) == 1


def test_without_permit_occurrence_cannot_be_quarantined():
    tables = _build_day_one()
    for rt in tables[1:]:
        rt.data = tuple(
            row[:2] + (False,) + row[3:] for row in rt.data)
    result = warehouse_attribution(tables, [_pair()], quota=1)
    # 左右两种摆法都不成立：乙的冲突原件没有许可，不能隔离。
    assert result.placements == []
    assert result.quarantined == []
    assert len(result.blocked) >= 1
    assert all(item.rule.startswith(RULE_NO_PERMIT)
               for item in result.blocked)
    assert result.pending  # 定不了列位的进预检，不进确认隔离


def test_split_two_real_receipts_old_quota_blocks_new_quota_restores():
    history = WarehouseHistory()

    # 旧收件当天：按一份来源证明归同一原发生 O1，左摆、隔离 O1。
    day_one = warehouse_attribution(
        _build_day_one(), [_pair()], quota=1,
        history=history, as_of='2026-12-05')
    assert day_one.placements[0].side == LEFT
    assert day_one.quarantined[0].occurrence == 'O1'

    # 厂里确认 B1、B2 实际是两笔：数没改，但来源 SB 拆成 O1、O2。
    table_a = _table('A', [('OA', {'source': 'SA', 'recv_qty': 3,
                                   'book_qty': 3})],
                     stamp='S1', required=LEFT)
    table_b1 = _table('B1', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    table_b2 = _table('B2', [('O2', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    day_two_tables = [table_a, table_b1, table_b2]

    # 旧额度（一条）下已经找不到共同版式。
    blocked = warehouse_attribution(
        day_two_tables, [_pair()], quota=1,
        history=history, as_of='2026-12-06-blocked')
    assert blocked.placements == []
    assert blocked.quarantined == []
    blocked_occs = {(item.source, item.occurrence)
                    for item in blocked.blocked}
    assert blocked_occs == {('SB', 'O1'), ('SB', 'O2')}
    assert all(item.rule == RULE_QUOTA for item in blocked.blocked)
    # 挡住它的规则、现行归属（B1/B2）都要随原行交出来。
    owners = {item.occurrence: item.current_attribution
              for item in blocked.blocked}
    assert owners == {'O1': ('B1',), 'O2': ('B2',)}
    # 预检单保留实际原位（旧位置左）和两种摆法的完整解释。
    pending = blocked.pending
    assert pending and all(item.original_side == LEFT for item in pending)
    assert all(len(item.options) == 2 for item in pending)

    # 放宽到两笔：恢复旧位置（左摆），两笔各自隔离。
    restored = warehouse_attribution(
        day_two_tables, [_pair()], quota=2,
        history=history, as_of='2026-12-06-restored')
    assert len(restored.placements) == 1
    assert restored.placements[0].side == LEFT
    assert restored.placements[0].isolated == \
        (('SB', 'O1'), ('SB', 'O2'))
    assert any(RULE_SPLIT_ATTRIBUTION in r
               for r in restored.placements[0].reasons)
    assert {q.occurrence for q in restored.quarantined} == {'O1', 'O2'}
    assert restored.blocked == []


def test_history_reopens_day_snapshot_separately():
    history = WarehouseHistory()
    warehouse_attribution(_build_day_one(), [_pair()], quota=1,
                          history=history, as_of='day1')

    table_a = _table('A', [('OA', {'source': 'SA', 'recv_qty': 3,
                                   'book_qty': 3})],
                     stamp='S1', required=LEFT)
    table_b1 = _table('B1', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    table_b2 = _table('B2', [('O2', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    warehouse_attribution([table_a, table_b1, table_b2], [_pair()],
                          quota=2, history=history, as_of='day2')

    assert history.labels() == ('day1', 'day2')

    day1 = history.open('day1')
    rows = list(day1)[1:]
    # 当天看得到：按 O1 一笔归属、左摆、O1 被隔开。
    placement_rows = [r for r in rows if r[1] == 'placement']
    assert all(r[-1] == LEFT for r in placement_rows)
    pinned = {(r[6], r[7]) for r in rows
              if r[1] in ('placement', 'quarantined')}
    assert ('SB', 'O1') in pinned and ('SB', 'O2') not in pinned
    quarantined_rows = [r for r in rows if r[1] == 'quarantined']
    assert {(r[6], r[7]) for r in quarantined_rows} == {('SB', 'O1')}

    # 今日复核是两笔；旧快照仍能原样打开。
    day2 = history.open('day2')
    pinned2 = {(r[6], r[7]) for r in list(day2)[1:]
               if r[1] in ('placement', 'quarantined')}
    assert ('SB', 'O1') in pinned2 and ('SB', 'O2') in pinned2
    assert len(list(history.open('day1'))) == len(list(day1))


def test_failed_check_rows_are_pending_never_quarantined():
    # B2 的原件三栏公式不过（8-2!=5），不是有效来源证明。
    table_a = _table('A', [('OA', {'source': 'SA', 'recv_qty': 3,
                                   'book_qty': 3})],
                     stamp='S1', required=LEFT)
    table_b1 = _table('B1', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    bad_rows = (HEADER,
                ('SB', 'O1', True, 4, 4, 10, 8, 8, 2, 5))
    table_b2 = ReceiptTable('B2', bad_rows, stamp='S1',
                            required_sides={'qty': RIGHT})
    # B3 与 B1、B2 共同引用 O1，使 O1 构成可疑原单、隔离方案可成立。
    table_b3 = _table('B3', [('O1', {'recv_qty': 4, 'book_qty': 4})],
                      stamp='S1', required=RIGHT)
    checks = verify_sources([table_a, table_b1, table_b2, table_b3])
    result = warehouse_attribution(
        [table_a, table_b1, table_b2, table_b3], [_pair()],
        quota=2, checks=checks)

    pending = result.pending
    assert any(p.table == 'B2' and p.row == 1
               and p.original_side == LEFT
               and p.reason.startswith(RULE_FAILED_CHECK)
               for p in pending)
    # 左摆仍成立：O1 被隔离，但失效的 B2 行不能进确认隔离单。
    assert len(result.placements) == 1
    assert result.placements[0].side == LEFT
    quarantined_tables = {table for record in result.quarantined
                          for table, _ in record.rows}
    assert quarantined_tables == {'B1', 'B3'}
    assert 'B2' not in quarantined_tables


def test_quota_counts_distinct_occurrences_stationwide():
    # 两个盖章组各需隔离一个原发生；额度只有一条时第二组被挡住。
    first = _build_day_one()
    second_tables = []
    for rt in _build_day_one():
        cloned = ReceiptTable(
            rt.name + '2',
            (rt.header,) + tuple(
                ('SB', row[1] + 'X') + row[2:] for row in rt.data),
            stamp='S2', required_sides=dict(rt.required_sides))
        second_tables.append(cloned)

    result = warehouse_attribution(list(first) + second_tables, [_pair()],
                                   quota=1)
    stamps = {p.stamp for p in result.placements}
    assert stamps == {'S1'}
    assert len(result.quarantined) == 1
    assert all(item.rule == RULE_QUOTA for item in result.blocked)
    blocked_stamps = {p.stamp for p in result.pending}
    assert 'S2' in blocked_stamps


def test_tie_between_minimum_explanations_keeps_original_side():
    # 无硬性要求时两侧都零隔离：并列最优，应保留快照里的实际原位（右）。
    history = WarehouseHistory()
    first_tables = [
        _table('A', [('OA', {'source': 'SA', 'recv_qty': 3, 'book_qty': 3})],
               stamp='S1')]
    first = warehouse_attribution(
        first_tables, [_pair()], history=history, as_of='day1')
    # 无历史时默认左摆。
    assert first.placements[0].side == LEFT

    forced_right = [
        _table('A', [('OA', {'source': 'SA', 'recv_qty': 3, 'book_qty': 3})],
               stamp='S1', required=RIGHT)]
    warehouse_attribution(forced_right, [_pair()], history=history,
                          as_of='day2')

    # 再次无硬性要求：两侧代价相同，按历史原位右摆。
    again = warehouse_attribution(
        first_tables, [_pair()], history=history, as_of='day3')
    assert again.placements[0].side == RIGHT
    assert again.placements[0].isolated == ()


def test_result_tables_are_petl_tables():
    result = warehouse_attribution(_build_day_one(), [_pair()], quota=1)
    for table in (result.placements_table(), result.quarantined_table(),
                  result.pending_table(), result.blocked_table()):
        rows = list(table)
        assert len(rows) >= 1  # 至少含表头
        ieq(rows, table)
