"""放行诊断引擎。

三类阻断结论严格分开：

* ``ORDER_FAIL``    排序不成立：计量键大小关系已能确认，结果与候选先后矛盾；
* ``MERGE_FAIL``    同票归并有误：计量相等尚未确认就按验货等级并票；
* ``EVIDENCE_LACK`` 比较证据不足：两个方向都返回 NotImplemented，
                    或反方向只能靠 functools.total_ordering 反射回退。
"""

from __future__ import annotations

from dataclasses import dataclass

from .measures import MeasureComparator, make_measure
from .scenario import MANIFESTS, PARTITION_LANES, TICKETS, all_order_evidence
from .tickets import StationTrace, make_ticket_class

ORDER_FAIL = "排序不成立"
MERGE_FAIL = "同票归并有误"
EVIDENCE_LACK = "比较证据不足"
ORDER_OK = "排序成立"


@dataclass
class WeightRelation:
    """两张票计量键层面的票据级结论。"""

    status: str  # lt / gt / eq / unknown
    direct: bool  # True=比较器实测或同实现；False=清单组级传递推断
    source: str


@dataclass
class OrderProbe:
    pair: tuple[str, str]
    weight: WeightRelation
    station_consulted: bool
    station_detail: str
    decided: bool
    lt: bool | None
    reflected: bool
    classification: str
    note: str


@dataclass
class ReleasedTicket:
    representative: str
    sources: list[str]
    order_evidence: list[str]


@dataclass
class Blockage:
    head: str
    against: str
    classification: str
    relation: str
    detail: str


@dataclass
class RunReport:
    label: str
    mode: str
    flat_order: list[str]
    confirmed_prefix: list[ReleasedTicket]
    blockage: Blockage | None
    vendor_sequence: list[str]
    vendor_dropped: list[str]
    comparator_calls: int


class DiagnosticEngine:
    """一次完整诊断：严格/乐观两条供应商流水线共用同一批清单证据。"""

    def __init__(self) -> None:
        self.evidence = all_order_evidence()
        self.strict = self._build_subengine(optimistic=False)
        self.optimistic = self._build_subengine(optimistic=True)

    def _build_subengine(self, optimistic: bool) -> "SubEngine":
        return SubEngine(self.evidence, optimistic)


class SubEngine:
    def __init__(self, evidence, optimistic: bool) -> None:
        self.optimistic = optimistic
        self.mode = "乐观归并" if optimistic else "严格归并"
        self.comparator = MeasureComparator(evidence)
        self.station_trace = StationTrace()
        self.ticket_cls = make_ticket_class(
            self.comparator, self.station_trace, optimistic=optimistic
        )
        self.tickets: dict[str, object] = {}
        for spec in TICKETS.values():
            measure = make_measure(spec.impl, spec.kg, spec.ticket_id)
            self.tickets[spec.ticket_id] = self.ticket_cls(
                ticket_id=spec.ticket_id,
                partition=spec.partition,
                impl=spec.impl,
                weight=measure,
                station=spec.station,
                grade=spec.grade,
            )
        self.probes: list[OrderProbe] = []

    # -- 计量键关系（清单已担保的关系直接采用，不耗比较器调用） -------------

    def weight_relation(self, left_id: str, right_id: str) -> WeightRelation:
        left = TICKETS[left_id]
        right = TICKETS[right_id]
        if left.impl == right.impl:
            if left.kg < right.kg:
                return WeightRelation("lt", True, f"同实现 {left.impl} 按公斤数 {left.kg}<{right.kg}")
            if left.kg > right.kg:
                return WeightRelation("gt", True, f"同实现 {left.impl} 按公斤数 {left.kg}>{right.kg}")
            return WeightRelation("eq", True, f"同实现 {left.impl} 公斤数相等 {left.kg}")

        if self.comparator._eq.get((left_id, right_id)):
            return WeightRelation("eq", True, "先后清单直接担保计量键相等")
        if self.comparator._lt.get((left_id, right_id)):
            return WeightRelation("lt", True, "先后清单直接担保 <")
        if self.comparator._lt.get((right_id, left_id)):
            return WeightRelation("gt", True, "先后清单直接担保 >（反方向列明）")

        inferred = self._infer_within_order_group(left_id, right_id)
        if inferred is not None:
            return WeightRelation(inferred, False, "同组担保相等关系传递推断")
        return WeightRelation(
            "unknown", False,
            "异实现且清单未担保：比较器正、反两个方向都返回 NotImplemented",
        )

    def _infer_within_order_group(self, left_id: str, right_id: str) -> str | None:
        for group in MANIFESTS.order_groups:
            if left_id not in group.members or right_id not in group.members:
                continue
            edges: dict[str, set[str]] = {}
            for ev in group.relations:
                if ev.kind != "eq":
                    continue
                edges.setdefault(ev.left, set()).add(ev.right)
                edges.setdefault(ev.right, set()).add(ev.left)
            seen = {left_id}
            stack = [left_id]
            while stack:
                node = stack.pop()
                for nxt in edges.get(node, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            if right_id in seen:
                return "eq"
        return None

    # -- 实测探针：真正调用 attrs 生成的比较运算符 ---------------------------

    def probe(self, left_id: str, right_id: str) -> OrderProbe:
        left = self.tickets[left_id]
        right = self.tickets[right_id]
        weight = self.weight_relation(left_id, right_id)

        before = len(self.station_trace.calls)
        station_consulted = False
        decided = False
        lt: bool | None = None
        reflected = False
        note = ""
        try:
            lt = left < right
            decided = True
        except TypeError as exc:
            note = f"attrs 排序抛 TypeError：{exc}"
        station_consulted = len(self.station_trace.calls) > before

        if decided:
            # 反射回退仅指：直接方向没有 lt 证据，反方向有证据，
            # functools.total_ordering 用反方向运算符完成本次比较。
            cross_impl = TICKETS[left_id].impl != TICKETS[right_id].impl
            direct_lt = self.comparator._lt.get((left_id, right_id))
            reverse_lt = self.comparator._lt.get((right_id, left_id))
            reflected = (
                cross_impl and direct_lt is None and reverse_lt is not None
            )
            if station_consulted:
                station_detail = (
                    f"已走到到站号比较：到站{TICKETS[left_id].station} "
                    f"vs 到站{TICKETS[right_id].station}（计量键判等后元组回落）"
                )
            else:
                station_detail = "未走到到站号：计量键第一段已分出大小，元组短路"
            classification = ORDER_OK
        else:
            station_detail = "未走到到站号：计量键第一段双向 NotImplemented，元组即中断"
            classification = (
                ORDER_FAIL if weight.status != "unknown" else EVIDENCE_LACK
            )

        probe = OrderProbe(
            pair=(left_id, right_id),
            weight=weight,
            station_consulted=station_consulted,
            station_detail=station_detail,
            decided=decided,
            lt=lt,
            reflected=reflected,
            classification=classification,
            note=note,
        )
        self.probes.append(probe)
        return probe

    # -- 候选先后声明检验：把输入次序隐含的「earlier 应先放行」交给实测 ----

    def claim_check(self, earlier_id: str, later_id: str) -> "OrderProbe":
        """检验声明「earlier 应排在 later 之前」是否站得住。

        已能确认计量大小却与声明矛盾 -> 排序不成立；
        双向 NotImplemented -> 比较证据不足；
        实测支持该声明 -> 排序成立。
        """
        probe = self.probe(earlier_id, later_id)
        if not probe.decided:
            probe.classification = EVIDENCE_LACK
            probe.note = (
                f"声明 {earlier_id} 先于 {later_id}，但 {probe.note or '计量关系未明'}，无法裁决"
            )
            return probe
        if probe.lt is True:
            probe.classification = ORDER_OK
            probe.note = f"声明 {earlier_id} 先于 {later_id} 与实测一致"
            return probe
        # probe.lt is False：earlier 并不先于 later
        if probe.weight.status == "gt":
            probe.classification = ORDER_FAIL
            probe.note = (
                f"声明 {earlier_id} 先于 {later_id}，但计量键已确认 {earlier_id} 更重（gt），"
                f"该先后排序不成立"
            )
        else:
            probe.classification = ORDER_FAIL
            probe.note = (
                f"声明 {earlier_id} 先于 {later_id}，但实测 {earlier_id}<{later_id} 为 False，"
                f"该先后排序不成立"
            )
        return probe

    # -- 同票判定 -------------------------------------------------------------

    def correct_same_item(self, left_id: str, right_id: str) -> tuple[bool, str]:
        for group in MANIFESTS.identity_groups:
            if (
                group.guaranteed
                and left_id in group.members
                and right_id in group.members
            ):
                return True, f"同票清单 {group.name} 担保"
        weight = self.weight_relation(left_id, right_id)
        same_grade = TICKETS[left_id].grade == TICKETS[right_id].grade
        if weight.status == "eq" and same_grade:
            return True, "计量键确认相等且验货等级相同"
        if weight.status == "unknown" and same_grade:
            return False, "验货等级相同但计量相等未确认，禁止归并"
        return False, "计量不等或验货等级不同"

    def tentative_twins(self, ticket_id: str) -> list[str]:
        result = []
        for group in MANIFESTS.identity_groups:
            if not group.guaranteed and ticket_id in group.members:
                result.extend(m for m in group.members if m != ticket_id)
        return result

    def guaranteed_twins(self, ticket_id: str) -> list[str]:
        result = []
        for group in MANIFESTS.identity_groups:
            if group.guaranteed and ticket_id in group.members:
                result.extend(m for m in group.members if m != ticket_id)
        return result

    # -- 证据图驱动的最长可放行前缀（与分区输入次序无关） --------------------

    def confirmed_prefix(
        self, flat_order: list[str]
    ) -> tuple[list[ReleasedTicket], Blockage | None]:
        remaining = set(TICKETS)
        released: list[ReleasedTicket] = []

        while remaining:
            heads = self._confirmed_heads(remaining)
            if not heads:
                blockage = self._frontier_blockage(remaining, flat_order)
                return released, blockage

            head_id = sorted(heads)[0]
            twins = [t for t in self.guaranteed_twins(head_id) if t in remaining]
            sources = [head_id, *twins]
            evidence = []
            for twin in twins:
                same, why = self.correct_same_item(head_id, twin)
                if same:
                    evidence.append(f"{head_id}≡{twin}：{why}")
            released.append(
                ReleasedTicket(
                    representative=head_id,
                    sources=[
                        f"{tid}（分区 {TICKETS[tid].partition}/{TICKETS[tid].impl}/"
                        f"{TICKETS[tid].kg}kg/到站{TICKETS[tid].station}/{TICKETS[tid].grade}）"
                        for tid in sources
                    ],
                    order_evidence=evidence,
                )
            )
            remaining.difference_update(sources)
        return released, None

    def _confirmed_heads(self, remaining: set[str]) -> set[str]:
        heads = set()
        for candidate in remaining:
            if all(
                self._confirmed_le(candidate, other)
                for other in remaining
                if other != candidate
            ):
                heads.add(candidate)
        # 同票代表与其担保孪生票算同一个放行单位。
        canonical = set()
        for head in heads:
            if not any(head in self.guaranteed_twins(other) for other in canonical):
                canonical.add(head)
        return canonical

    def _confirmed_le(self, left_id: str, right_id: str) -> bool:
        relation = self.weight_relation(left_id, right_id)
        if relation.status == "lt":
            return True
        if relation.status == "gt":
            return False
        if relation.status == "eq":
            same, _ = self.correct_same_item(left_id, right_id)
            if same:
                return True
            return TICKETS[left_id].station <= TICKETS[right_id].station
        return False

    def _frontier_blockage(
        self, remaining: set[str], flat_order: list[str]
    ) -> Blockage:
        position = {tid: idx for idx, tid in enumerate(flat_order)}
        ordered_remaining = [tid for tid in flat_order if tid in remaining]

        unknown_pairs = []
        for left_id in ordered_remaining:
            for right_id in ordered_remaining:
                if left_id == right_id:
                    continue
                relation = self.weight_relation(left_id, right_id)
                if relation.status == "unknown":
                    unknown_pairs.append((left_id, right_id, relation))

        # 队首锚定到该输入次序下第一个仍未放行的票。
        head = ordered_remaining[0]
        head_unknowns = sorted(
            ((other, rel) for left, other, rel in unknown_pairs if left == head),
            key=lambda item: position[item[0]],
        )
        partners = "、".join(other for other, _ in head_unknowns)

        merge_candidates = [
            (other, rel)
            for other, rel in head_unknowns
            if other in self.tentative_twins(head)
        ]
        if merge_candidates:
            other, relation = merge_candidates[0]
            return Blockage(
                head=head,
                against=other,
                classification=MERGE_FAIL,
                relation="待核对同票（计量键关系=unknown）",
                detail=(
                    f"{head} 的全部未决对象：{partners}；其中 {head} 与 {other} "
                    f"同属待核对同票组，{relation.source}；不能归并也不能排除同票，"
                    f"{head} 的来源是否已齐无法确认"
                ),
            )

        other, relation = head_unknowns[0]
        return Blockage(
            head=head,
            against=other,
            classification=EVIDENCE_LACK,
            relation=f"计量键关系={relation.status}",
            detail=(
                f"{head} 的全部未决对象：{partners}；以 {head}↔{other} 为例，"
                f"{relation.source}；到站号比较不会被触发"
                f"（元组在计量第一段即中断），队首候选分不出先后"
            ),
        )

    # -- 供应商原始流水线：车道队首竞标 + attrs 原生 == 归并 ----------------

    def vendor_run(self, lane_order: list[str]) -> tuple[list[str], list[str]]:
        lanes = {
            lane: [self.tickets[tid] for tid in PARTITION_LANES[lane]]
            for lane in lane_order
        }
        sequence: list[str] = []
        dropped: list[str] = []
        while any(lanes.values()):
            heads = [lanes[lane][0] for lane in lane_order if lanes[lane]]
            incumbent = heads[0]
            for candidate in heads[1:]:
                try:
                    if candidate < incumbent:
                        incumbent = candidate
                except TypeError:
                    # 双向 NotImplemented：保留先输入车道的队首
                    continue
            merged_into = None
            for prior_id in sequence:
                if incumbent == self.tickets[prior_id]:
                    merged_into = prior_id
                    break
            lane_of = next(
                lane for lane in lane_order
                if lanes[lane] and lanes[lane][0] is incumbent
            )
            lanes[lane_of].pop(0)
            if merged_into is not None:
                dropped.append(f"{incumbent.ticket_id} 被并入 {merged_into}")
            else:
                sequence.append(incumbent.ticket_id)
        return sequence, dropped

    def run(self, label: str, lane_order: list[str]) -> RunReport:
        flat_order = []
        for lane in lane_order:
            flat_order.extend(PARTITION_LANES[lane])

        prefix, blockage = self.confirmed_prefix(flat_order)
        sequence, dropped = self.vendor_run(lane_order)

        return RunReport(
            label=label,
            mode="乐观归并" if self.optimistic else "严格归并",
            flat_order=flat_order,
            confirmed_prefix=prefix,
            blockage=blockage,
            vendor_sequence=sequence,
            vendor_dropped=dropped,
            comparator_calls=self.comparator.calls,
        )
