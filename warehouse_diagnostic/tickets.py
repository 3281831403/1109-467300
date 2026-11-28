"""仓单（票据）模型与两份随批交接清单。

排序规则（题面）：
    先按计量排序；计量键判等才回落到到站号；
    同票（同一批实物）由「计量相等 + 验货等级相同」决定，到站号不参与同票判定。

字段的比较方式全部用 ``attrs.cmp_using`` 生成：

* 计量字段：异实现且无清单证据时返回 ``NotImplemented``；
* 到站号字段：排序按号码，相等判断恒为 True（在 attrs 生成的 ``__eq__``
  的 ``and`` 链里保持中性），从而保证到站号不参与同票判定。
"""

from __future__ import annotations

from dataclasses import dataclass

import attrs

from attr._cmp import cmp_using

from .measures import CrossEvidence, MeasureComparator, build_measure_cmp


@dataclass(frozen=True)
class OrderGroup:
    """先后关系清单中的一组：组内列明担保的计量比较关系。"""

    name: str
    relations: tuple[CrossEvidence, ...]
    members: tuple[str, ...]


@dataclass(frozen=True)
class IdentityGroup:
    """同票关系清单中的一组。

    guaranteed=True ：担保同票，组内票号是同一批实物；
    guaranteed=False：待核对票组，只说明「可能同票」，不能据此归并，
    但在来源闭合判断里必须视为尚未排除的可能。
    """

    name: str
    members: tuple[str, ...]
    guaranteed: bool


@dataclass(frozen=True)
class Manifests:
    """随批交接的两份清单，各自覆盖全批。"""

    order_groups: tuple[OrderGroup, ...]
    identity_groups: tuple[IdentityGroup, ...]

    def __post_init__(self) -> None:
        assert len(self.order_groups) <= 8
        assert len(self.identity_groups) <= 8
        for group in (*self.order_groups, *self.identity_groups):
            assert len(group.members) <= 12


@dataclass(frozen=True)
class TicketSpec:
    """一张票的构造参数。"""

    ticket_id: str
    partition: str
    impl: str
    kg: float
    station: int
    grade: str


class StationTrace:
    """记录到站号比较实际被触发的票对（验证计量短路后是否真的走到到站号）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def lt(self, a: int, b: int) -> bool:
        self.calls.append((a, b))
        return a < b


def make_ticket_class(
    comparator: MeasureComparator,
    station_trace: StationTrace,
    optimistic: bool = False,
):
    """生成实际的 attrs 仓单类。

    optimistic=True 复刻供应商原始的乐观归并：同票用计量比较器在
    计量无法判定时不返回 NotImplemented，而是当作相等 —— 同票判定
    因此退化为「只看验货等级」，会把待核对票组错误并成一张。
    排序比较器在两种模式下保持一致，归并缺陷不污染排序结果。
    """

    # 排序用计量比较器：两种模式下完全一致，NotImplemented 正常上抛，
    # 保证供应商的排序行为不会被归并缺陷污染。
    order_measure_cmp = build_measure_cmp(comparator)

    # 同票用计量比较器：乐观模式复刻供应商原始归并 —— 计量无法判定时
    # 不返回 NotImplemented，而是当作相等；严格模式与排序比较器相同。
    identity_measure_cmp = build_measure_cmp(comparator)
    if optimistic:
        base_eq = identity_measure_cmp.__eq__

        def __eq__(self, other):  # type: ignore[no-untyped-def]
            result = base_eq(self, other)
            if result is NotImplemented:
                return True
            return result

        identity_measure_cmp = type(
            "OptimisticMeasureKey",
            (identity_measure_cmp,),
            {"__eq__": __eq__},
        )

    # attrs 对同一字段的 eq_key 与 order_key 分别求值：
    # 相等键恒真 -> 在 attrs 生成的 __eq__ 的 and 链里中性，到站号不参与同票；
    # 排序键按真实号码 -> 计量键判等后，元组能正确回落至到站号比较。
    station_identity = cmp_using(
        eq=lambda a, b: True,
        require_same_type=False,
        class_name="StationIdentityKey",
    )
    station_order = cmp_using(
        eq=lambda a, b: a == b,
        lt=station_trace.lt,
        require_same_type=False,
        class_name="StationOrderKey",
    )

    @attrs.define(frozen=True, hash=False, eq=True, order=True)
    class Ticket:
        ticket_id: str = attrs.field(eq=False, order=False)
        partition: str = attrs.field(eq=False, order=False)
        impl: str = attrs.field(eq=False, order=False)
        weight: object = attrs.field(
            eq=identity_measure_cmp, order=order_measure_cmp
        )
        station: int = attrs.field(eq=station_identity, order=station_order)
        grade: str = attrs.field(eq=True, order=False)

        def __repr__(self) -> str:
            return (
                f"Ticket({self.ticket_id}, {self.impl}, "
                f"{self.weight.kg:g}kg, 到站{self.station}, {self.grade})"
            )

    return Ticket
