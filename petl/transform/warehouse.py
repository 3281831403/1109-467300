# -*- coding: utf-8 -*-
"""进仓认列（warehouse receipt attribution）。

业务背景
--------

同一笔隔离记录事后可能查出对应两次真实收件，旧模板不能再把它们当成同一张
单据核对。本模块只按**本次仍然生效的来源证明**把原始单据归到同一「原发生」
（occurrence，由 ``(来源号, 原发生号)`` 唯一确定），并在此基础上完成：

1. **双摆法**：每对重名列（``ColumnPair``）只有 ``left`` / ``right`` 两种摆法；
   同版盖章（同一 ``stamp``）的所有表对同一对列必须共用一套摆法。
2. **可核实校验**：实收不超过申报（``received <= declared``），
   毛重减皮重等于净重（``gross - tare == net``）。校验不通过的原件不是有效
   来源证明，只能进预检，不能直接隔离。
3. **许可隔离**：只有带许可（permit）的可疑原单才能被隔离；无许可的原件
   即便可疑也只能挂起，不能算进隔离额度。
4. **最少隔离 + 额度**：按原发生号尽量少隔离；隔离总数超过站里额度时，
   找不到共同版式，输出挡住它的规则、现行归属与对应原行，列位挂预检。
5. **留痕复核**：旧收件当天必须能重新打开，看得到当时按哪份归属、隔离了
   哪些单；当日复核与今日复核通过 ``WarehouseHistory`` 分开查询。
6. **分交**：已确认需要隔离的原单（quarantined）与列位还定不了的预检单
   （pending）分开交付，额度挡下的单列 blocked。
"""
from __future__ import absolute_import, print_function, division


from petl.util.base import wrap


LEFT = 'left'
RIGHT = 'right'
SIDES = (LEFT, RIGHT)

# 规则编号，写进 blocked / pending 的 rule 字段，便于复核时逐条解释。
RULE_SIDE_CONFLICT = 'side_conflict'
RULE_SPLIT_ATTRIBUTION = 'split_attribution'
RULE_NO_PERMIT = 'no_permit'
RULE_NO_EVIDENCE = 'no_effective_evidence'
RULE_QUOTA = 'quota_exceeded'
RULE_FAILED_CHECK = 'failed_check'
RULE_REQUIRED_PAIR = 'required_pair_unresolved'


def _number(value):
    """把单元格转成数字；None 与非数字抛 ValueError。"""
    if isinstance(value, bool):
        raise ValueError('boolean is not a measure')
    if isinstance(value, (int, float)):
        return value
    if value is None:
        raise ValueError('missing value')
    return float(value)


class ColumnPair(object):
    """一对重名列，``left`` / ``right`` 对应两种摆法各自使用的字段。"""

    __slots__ = ('name', 'left', 'right', 'required')

    def __init__(self, name, left, right, required=False):
        self.name = name
        self.left = left
        self.right = right
        # required=True 表示该对列必须在每个盖章组里找到共同版式
        # （例如「甲必须参加，实收放左」）。
        self.required = required

    def field_of(self, side):
        return self.left if side == LEFT else self.right

    def __repr__(self):
        return 'ColumnPair(%r, %r, %r, required=%r)' % (
            self.name, self.left, self.right, self.required)


class ReceiptTable(object):
    """一张来件表。

    `rows` 是普通 petl 表（首行表头）。来源号、原发生号、许可列通过字段名
    指定；``required_sides`` 给出本表对某对列的硬性摆法要求，例如
    ``{'qty': 'right'}`` 表示「乙要求放右」。``stamp`` 相同的表属于同版
    盖章，共用一套摆法。
    """

    __slots__ = ('name', 'header', 'data', 'stamp', 'source_field',
                 'occurrence_field', 'permit_field', 'required_sides')

    def __init__(self, name, rows, stamp=None, source='source',
                 occurrence='occurrence', permit='permit',
                 required_sides=None):
        materialised = list(rows)
        self.name = name
        self.header = tuple(materialised[0])
        self.data = tuple(materialised[1:])
        self.stamp = stamp if stamp is not None else name
        self.source_field = source
        self.occurrence_field = occurrence
        self.permit_field = permit
        self.required_sides = dict(required_sides or {})

    def _idx(self, field):
        return self.header.index(field)

    def cell(self, row, field):
        if field is None or field not in self.header:
            return None
        return row[self._idx(field)]

    def source_of(self, row):
        return row[self._idx(self.source_field)]

    def occurrence_of(self, row):
        return row[self._idx(self.occurrence_field)]

    def permitted(self, row):
        field = self.permit_field
        if field not in self.header:
            return False
        value = row[self._idx(field)]
        return bool(value)

    def iter_proofs(self, pair, failed_rows):
        """产出引用该对列的原件行；校验失败的行标记为非有效证明。"""
        if pair.left not in self.header or pair.right not in self.header:
            return
        left_idx = self._idx(pair.left)
        right_idx = self._idx(pair.right)
        for rownum, row in enumerate(self.data, start=1):
            if row[left_idx] is None and row[right_idx] is None:
                continue
            effective = (self.name, rownum) not in failed_rows
            yield _Proof(self, rownum, row, effective,
                         failed_rows.get((self.name, rownum), ()))


class _Proof(object):
    __slots__ = ('table', 'rownum', 'row', 'effective', 'failures',
                 'occ_id', 'permitted')

    def __init__(self, table, rownum, row, effective, failures):
        self.table = table
        self.rownum = rownum
        self.row = row
        self.effective = effective
        self.failures = failures
        self.occ_id = (table.source_of(row), table.occurrence_of(row))
        self.permitted = table.permitted(row)


def verify_sources(tables, declared='declared', received='received',
                   gross='gross', tare='tare', net='net'):
    """核实来源证明，返回问题表（petl 表）。

    两项校验，表中缺字段则跳过该项：

    * 实收不超申报：``received <= declared``；
    * 三栏公式：``gross - tare == net``。

    结果表头为 ``('table', 'row', 'check', 'expected', 'actual', 'detail')``，
    同一原件可命中多条。例如毛重 8、皮重 2、净重 5 时，8-2=6≠5，没有任何
    一条原件能通过三栏公式。
    """
    out = [('table', 'row', 'check', 'expected', 'actual', 'detail')]
    for rt in tables:
        for rownum, row in enumerate(rt.data, start=1):
            if (declared in rt.header and received in rt.header
                    and rt.cell(row, declared) is not None
                    and rt.cell(row, received) is not None):
                try:
                    declared_value = _number(rt.cell(row, declared))
                    received_value = _number(rt.cell(row, received))
                except ValueError as err:
                    out.append((rt.name, rownum, 'received_not_over_declared',
                                None, None, str(err)))
                else:
                    if received_value > declared_value:
                        out.append((rt.name, rownum,
                                    'received_not_over_declared',
                                    declared_value, received_value,
                                    'received %s > declared %s'
                                    % (received_value, declared_value)))
            if all(f in rt.header for f in (gross, tare, net)):
                values = [rt.cell(row, f) for f in (gross, tare, net)]
                if any(v is None for v in values):
                    continue
                try:
                    gross_value, tare_value, net_value = map(_number, values)
                except ValueError as err:
                    out.append((rt.name, rownum, 'net_formula', None, None,
                                str(err)))
                else:
                    expected = gross_value - tare_value
                    if expected != net_value:
                        out.append((rt.name, rownum, 'net_formula',
                                    expected, net_value,
                                    'gross %s - tare %s = %s != net %s'
                                    % (gross_value, tare_value, expected,
                                       net_value)))
    return wrap(tuple(out))


def _failure_index(checks):
    """把 verify_sources 的结果按 (table, rownum) 归集。"""
    index = {}
    if checks is None:
        return index
    rows = iter(checks)
    next(rows, None)
    for table, rownum, check, expected, actual, detail in rows:
        index.setdefault((table, rownum), []).append(check)
    return {key: tuple(value) for key, value in index.items()}


class _Option(object):
    """某种摆法的可行性解释。"""

    __slots__ = ('side', 'feasible', 'cost', 'isolated', 'reasons')

    def __init__(self, side, feasible, cost, isolated, reasons):
        self.side = side
        self.feasible = feasible
        self.cost = cost
        self.isolated = tuple(sorted(isolated))
        self.reasons = tuple(sorted(set(reasons)))


class Placement(object):
    """一对列在一个盖章组里的最终摆法。"""

    __slots__ = ('stamp', 'pair', 'side', 'tables', 'evidence',
                 'isolated', 'reasons')

    def __init__(self, stamp, pair, side, tables, evidence, isolated, reasons):
        self.stamp = stamp
        self.pair = pair
        self.side = side
        self.tables = tuple(tables)
        self.evidence = tuple(evidence)
        self.isolated = tuple(sorted(isolated))
        self.reasons = tuple(reasons)


class QuarantineRecord(object):
    """已确认需要隔离的原单（带许可、且为最少隔离方案选中）。"""

    __slots__ = ('source', 'occurrence', 'tables', 'rows', 'reasons',
                 'permit_evidence', 'contexts')

    def __init__(self, occ_id, tables, rows, reasons, permit_evidence,
                 contexts=None):
        self.source, self.occurrence = occ_id
        self.tables = tuple(sorted(tables))
        self.rows = tuple(sorted(rows))
        self.reasons = tuple(sorted(set(reasons)))
        self.permit_evidence = tuple(sorted(permit_evidence))
        self.contexts = tuple(sorted(contexts or ()))


class PendingRecord(object):
    """列位定不了的预检单：保留实际原位与能一起成立的依据。"""

    __slots__ = ('stamp', 'pair', 'table', 'row', 'source', 'occurrence',
                 'original_side', 'options', 'reason')

    def __init__(self, stamp, pair, table, row, source, occurrence,
                 original_side, options, reason):
        self.stamp = stamp
        self.pair = pair
        self.table = table
        self.row = row
        self.source = source
        self.occurrence = occurrence
        self.original_side = original_side
        self.options = tuple(options)
        self.reason = reason


class BlockedRecord(object):
    """额度做不到时，对应原行、现行归属与挡住它的规则。"""

    __slots__ = ('source', 'occurrence', 'current_attribution', 'rule',
                 'detail')

    def __init__(self, occ_id, current_attribution, rule, detail):
        self.source, self.occurrence = occ_id
        self.current_attribution = tuple(sorted(current_attribution))
        self.rule = rule
        self.detail = detail


class WarehouseHistory(object):
    """历次认列快照，支持把「当日」与「今日复核」分开查。"""

    HEADER = ('as_of', 'kind', 'stamp', 'pair', 'table', 'row', 'source',
              'occurrence', 'attribution', 'quarantined', 'side')

    def __init__(self):
        self._snapshots = []

    def record(self, as_of, attribution):
        for row in attribution.history_rows(as_of):
            self._snapshots.append(row)

    def open(self, as_of=None):
        """打开某次快照；不给 as_of 时返回最近一次。"""
        if not self._snapshots:
            return wrap((self.HEADER,))
        labels = [row[0] for row in self._snapshots]
        if as_of is None:
            as_of = labels[-1]
        rows = tuple(row for row in self._snapshots if row[0] == as_of)
        return wrap((self.HEADER,) + rows)

    def labels(self):
        seen = []
        for row in self._snapshots:
            if row[0] not in seen:
                seen.append(row[0])
        return tuple(seen)

    def table(self):
        return wrap((self.HEADER,) + tuple(self._snapshots))


class WarehouseAttribution(object):
    """一次进仓认列的完整结果。"""

    PLACEMENT_HEADER = ('stamp', 'pair', 'side', 'tables', 'evidence',
                        'isolated_occurrences', 'reasons')
    QUARANTINE_HEADER = ('source', 'occurrence', 'tables', 'rows', 'reasons',
                         'permit_evidence')
    PENDING_HEADER = ('stamp', 'pair', 'table', 'row', 'source', 'occurrence',
                      'original_side', 'options', 'reason')
    BLOCKED_HEADER = ('source', 'occurrence', 'current_attribution', 'rule',
                      'detail')

    def __init__(self):
        self.placements = []
        self.quarantined = []
        self.pending = []
        self.blocked = []

    def placements_table(self):
        rows = [self.PLACEMENT_HEADER]
        for item in self.placements:
            rows.append((item.stamp, item.pair, item.side, item.tables,
                         item.evidence, item.isolated, item.reasons))
        return wrap(tuple(rows))

    def quarantined_table(self):
        rows = [self.QUARANTINE_HEADER]
        for item in self.quarantined:
            rows.append((item.source, item.occurrence, item.tables, item.rows,
                         item.reasons, item.permit_evidence))
        return wrap(tuple(rows))

    def pending_table(self):
        rows = [self.PENDING_HEADER]
        for item in self.pending:
            options = tuple((opt.side, opt.feasible, opt.cost,
                             opt.isolated, opt.reasons)
                            for opt in item.options)
            rows.append((item.stamp, item.pair, item.table, item.row,
                         item.source, item.occurrence, item.original_side,
                         options, item.reason))
        return wrap(tuple(rows))

    def blocked_table(self):
        rows = [self.BLOCKED_HEADER]
        for item in self.blocked:
            rows.append((item.source, item.occurrence,
                         item.current_attribution, item.rule, item.detail))
        return wrap(tuple(rows))

    def history_rows(self, as_of):
        rows = []
        # 每条参与摆法的有效证明留一行：当时的盖章组、列对、原发生与原位，
        # 下次复核据此判断来源是否被拆成多笔。
        for placement in self.placements:
            for table_name, rownum, occ_id in placement.evidence:
                rows.append((as_of, 'placement', placement.stamp,
                             placement.pair, table_name, rownum,
                             occ_id[0], occ_id[1], None, False,
                             placement.side))
        for item in self.quarantined:
            contexts = item.contexts or ((None, None),)
            for stamp, pair_name in contexts:
                for table_name, rownum in item.rows:
                    rows.append((as_of, 'quarantined', stamp, pair_name,
                                 table_name, rownum, item.source,
                                 item.occurrence, item.tables, True, None))
        for item in self.pending:
            rows.append((as_of, 'pending', item.stamp, item.pair,
                         item.table, item.row, item.source, item.occurrence,
                         None, False, item.original_side))
        return tuple(rows)


def _group_tables(tables):
    # 按来件顺序保留盖章组与组内表序，顺读处理、先到先得额度。
    groups = {}
    for rt in tables:
        groups.setdefault(rt.stamp, []).append(rt)
    return groups


def _pinned_attribution(history, stamp, pair_name):
    """取该盖章组/列对最近一次有归属记录的快照。

    钉住的归属既包括参与摆法的有效证明，也包括当天被隔开的原发生，
    否则事后拆笔时会漏掉「当天其实存在、只是被隔离」的那一笔。额度挡住、
    没有产出摆法的复核不能冲掉这条基线。
    """
    if history is None or not history._snapshots:
        return set(), None
    labels = []
    for row in history._snapshots:
        if row[0] not in labels:
            labels.append(row[0])
    for label in reversed(labels):
        occs = set()
        side = None
        for row in history._snapshots:
            if row[0] != label or row[2] != stamp or row[3] != pair_name:
                continue
            if row[1] not in ('placement', 'quarantined'):
                continue
            if row[7] is not None:
                occs.add((row[6], row[7]))
            if row[10] is not None:
                side = row[10]
        if occs:
            return occs, side
    return set(), None


def _evaluate_side(tables, pair, side, proofs_by_table, pinned_occs):
    """评估一种摆法，返回 _Option（隔离集合、费用、不可行原因）。"""
    isolated = set()
    reasons = []

    effective_proofs = [
        proof for rt in tables for proof in proofs_by_table[rt.name]
        if proof.effective
    ]
    # 可疑原单：同版组里被两张以上表的原件共同引用的原发生（旧签把它们
    # 钉成同一发生），只有可疑且带许可的原单才允许隔离。
    owners = {}
    for proof in effective_proofs:
        owners.setdefault(proof.occ_id, set()).add(proof.table.name)
    suspicious = {occ_id for occ_id, names in owners.items()
                  if len(names) > 1}

    # 规则一：来源证明事后拆成多笔真实收件（当前原发生数多于历史钉住的
    # 归属），该来源在本组的全部原发生都要隔离才能恢复版式；任一原发生
    # 无许可原件则不可行。跨表引用同一原发生本身是正常的旧签佐证，不触发
    # 隔离。
    if pinned_occs:
        current = {proof.occ_id for proof in effective_proofs}
        pinned_sources = dict()
        for source, occ in pinned_occs:
            pinned_sources.setdefault(source, set()).add(occ)
        current_sources = dict()
        for source, occ in current:
            current_sources.setdefault(source, set()).add((source, occ))
        for source, current_occs in current_sources.items():
            pinned = pinned_sources.get(source, set())
            if len(current_occs) > len(pinned):
                for occ_id in sorted(current_occs):
                    permitted = any(proof.permitted
                                    for proof in effective_proofs
                                    if proof.occ_id == occ_id)
                    if not permitted:
                        reasons.append('%s:%s' % (RULE_NO_PERMIT, source))
                    else:
                        isolated.add(occ_id)
                reasons.append(RULE_SPLIT_ATTRIBUTION)

    # 规则二：本表硬性要求的摆法与候选摆法冲突时，只能隔离支撑该要求的
    # 带许可可疑原单；拆笔已隔离的不再重复计算，剩下的冲突原件只要有一条
    # 不能隔离（无许可或不可疑），该摆法就不可行。
    for rt in tables:
        required = rt.required_sides.get(pair.name)
        if required is None or required == side:
            continue
        remaining = [
            proof for proof in proofs_by_table[rt.name]
            if proof.effective and proof.occ_id not in isolated]
        candidates = {proof.occ_id for proof in remaining
                      if proof.permitted and proof.occ_id in suspicious}
        unlicensed = [proof for proof in remaining
                      if proof.occ_id not in candidates]
        if unlicensed:
            reasons.append('%s:%s' % (RULE_NO_PERMIT, rt.name))
        elif candidates:
            isolated.update(candidates)
            reasons.append('%s:%s' % (RULE_SIDE_CONFLICT, rt.name))

    # 隔离之后，候选侧仍须至少留一份有效证明（列不能空摆）。
    surviving = False
    evidence = []
    for rt in tables:
        for proof in proofs_by_table[rt.name]:
            if not proof.effective or proof.occ_id in isolated:
                continue
            field = pair.field_of(side)
            if field in rt.header and proof.row[rt._idx(field)] is not None:
                surviving = True
                evidence.append((rt.name, proof.rownum, proof.occ_id))
    if not surviving:
        reasons.append(RULE_NO_EVIDENCE)

    # 无许可的冲突无法靠隔离解决，缺有效证明同样无法解决。
    feasible = not any(rule.startswith(RULE_NO_PERMIT) or
                       rule == RULE_NO_EVIDENCE for rule in reasons)
    return _Option(side, feasible, len(isolated), isolated, reasons), evidence


def warehouse_attribution(tables, pairs, quota=None, checks=None,
                          history=None, as_of=None):
    """执行一次进仓认列，返回 `WarehouseAttribution`。

    参数
    ----

    tables : list[ReceiptTable]
        本次来件表；同 ``stamp`` 的表视为同版盖章。
    pairs : list[ColumnPair]
        重名列对，每对只有左/右两种摆法。
    quota : int | None
        本次站里允许隔离的原发生总数；None 表示不限额度。
    checks : petl 表 | None
        `verify_sources` 的结果，命中校验的原件不算有效来源证明。
    history : WarehouseHistory | None
        历史快照，用于取实际原位、钉住的原发生归属与已确认隔离。
    as_of : object
        本次复核标签（如当日日期），写入历史快照。
    """
    failed_rows = _failure_index(checks)
    result = WarehouseAttribution()
    groups = _group_tables(tables)

    # 隔离原因与许可证据按原发生归集，最后统一生成确认隔离单。
    iso_reasons = {}
    iso_permit = {}
    iso_owners = {}
    iso_rows = {}
    iso_contexts = {}
    blocked_emitted = set()
    # 额度按全站累计：不同原发生计数，同一原发生在多对列/多张表里只算一次。
    used_quota = set()

    for stamp in groups:
        group_tables = list(groups[stamp])
        for pair in pairs:
            proofs_by_table = {}
            for rt in group_tables:
                proofs_by_table[rt.name] = list(
                    rt.iter_proofs(pair, failed_rows))

            # 校验失败的原件直接进预检，不参与摆法、也不能被隔离。
            for rt in group_tables:
                left_idx = rt.header.index(pair.left) \
                    if pair.left in rt.header else None
                right_idx = rt.header.index(pair.right) \
                    if pair.right in rt.header else None
                for proof in proofs_by_table[rt.name]:
                    if proof.effective:
                        continue
                    original_side = None
                    if left_idx is not None and proof.row[left_idx] is not None:
                        original_side = LEFT
                    elif right_idx is not None and \
                            proof.row[right_idx] is not None:
                        original_side = RIGHT
                    result.pending.append(PendingRecord(
                        stamp, pair.name, rt.name, proof.rownum,
                        proof.occ_id[0], proof.occ_id[1], original_side, (),
                        '%s:%s' % (RULE_FAILED_CHECK,
                                   ','.join(proof.failures))))

            if not any(proofs_by_table[rt.name] for rt in group_tables):
                if pair.required:
                    for rt in group_tables:
                        result.pending.append(PendingRecord(
                            stamp, pair.name, rt.name, None, None, None,
                            None, (), RULE_REQUIRED_PAIR))
                continue

            pinned_occs, historical_side = _pinned_attribution(
                history, stamp, pair.name)
            options = []
            evidence_by_side = {}
            for side in SIDES:
                option, evidence = _evaluate_side(
                    group_tables, pair, side, proofs_by_table, pinned_occs)
                options.append(option)
                evidence_by_side[side] = evidence

            feasible_options = [opt for opt in options if opt.feasible]
            demanded = set(rt.required_sides.get(pair.name)
                           for rt in group_tables)
            demanded.discard(None)
            preferred = (next(iter(demanded)) if len(demanded) == 1
                         else historical_side or LEFT)

            chosen = None
            if feasible_options:
                minimum = min(opt.cost for opt in feasible_options)
                cheapest = [opt for opt in feasible_options
                            if opt.cost == minimum]
                preferred_options = [opt for opt in cheapest
                                     if opt.side == preferred]
                chosen = preferred_options[0] if preferred_options else \
                    cheapest[0]

            # 本对列涉及的全部有效原发生与现行归属，blocked 时逐条交代；
            # 校验失败的原件已进预检，不再列入。
            involved = {}
            for rt in group_tables:
                for proof in proofs_by_table[rt.name]:
                    if proof.effective:
                        involved.setdefault(proof.occ_id, set()).add(rt.name)

            def emit_blocked(occ_ids, rule, detail):
                for occ_id in sorted(occ_ids):
                    if occ_id in blocked_emitted:
                        continue
                    blocked_emitted.add(occ_id)
                    result.blocked.append(BlockedRecord(
                        occ_id, involved.get(occ_id, ()), rule, detail))

            if chosen is None:
                # 两种摆法都不成立（无许可或无有效证明）。
                reasons = tuple(sorted({
                    reason for opt in options for reason in opt.reasons}))
                rule = next((r for r in reasons
                             if r.startswith(RULE_NO_PERMIT)),
                            RULE_NO_EVIDENCE)
                emit_blocked(involved, rule, '; '.join(reasons))
                original_side = historical_side or preferred
                for rt in group_tables:
                    result.pending.append(PendingRecord(
                        stamp, pair.name, rt.name, None, None, None,
                        original_side, options, RULE_REQUIRED_PAIR))
                continue

            chosen_isolated = set(chosen.isolated)
            incremental = chosen_isolated - used_quota
            quota_blocked = quota is not None and \
                len(used_quota) + len(incremental) > quota
            if quota_blocked:
                detail = 'quota %s exhausted: %s used, %s more required' \
                    % (quota, len(used_quota), len(incremental))
                emit_blocked(chosen_isolated or involved.keys(),
                             RULE_QUOTA, detail)
                # 预检单保留实际原位（历史摆法），不是这次没成立的新侧。
                original_side = historical_side or preferred
                for rt in group_tables:
                    result.pending.append(PendingRecord(
                        stamp, pair.name, rt.name, None, None, None,
                        original_side, options, RULE_QUOTA))
                continue

            evidence = evidence_by_side[chosen.side]
            result.placements.append(Placement(
                stamp, pair.name, chosen.side,
                [rt.name for rt in group_tables], evidence,
                chosen.isolated, chosen.reasons))
            used_quota.update(chosen_isolated)
            for occ_id in chosen_isolated:
                iso_reasons.setdefault(occ_id, set()).update(
                    chosen.reasons)
                iso_contexts.setdefault(occ_id, set()).add(
                    (stamp, pair.name))
                owners = iso_owners.setdefault(occ_id, set())
                row_refs = iso_rows.setdefault(occ_id, set())
                permits = iso_permit.setdefault(occ_id, set())
                for rt in group_tables:
                    for proof in proofs_by_table[rt.name]:
                        if proof.occ_id != occ_id or not proof.effective:
                            continue
                        owners.add(rt.name)
                        row_refs.add((rt.name, proof.rownum))
                        if proof.permitted:
                            permits.add((rt.name, proof.rownum))

    for occ_id in sorted(iso_reasons):
        result.quarantined.append(QuarantineRecord(
            occ_id, iso_owners[occ_id], iso_rows[occ_id],
            iso_reasons[occ_id], iso_permit[occ_id],
            iso_contexts[occ_id]))

    if history is not None and as_of is not None:
        history.record(as_of, result)
    return result
