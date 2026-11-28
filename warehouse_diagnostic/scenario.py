"""复现场景：三家供应商、三个分区、两份随批清单。

这是十万张票整批里被清单点名的一小撮票据（未列明的票默认顺序确定、
身份唯一，不消耗跨实现比较预算）。清单约束：各最多 8 组、每组最多 12 张，
可跨分区，同一张票可进两份清单的不同组。

分区（=供应商车道）：
    P1 Alpha 车道：A(100kg/到站10/正品)、X(110kg/到站11/正品)
    P2 Beta  车道：B(100kg/到站20/复验品)、Y(110kg/到站21/复验品)
    P3 Gamma 车道：C(100kg/到站30/正品)、D(120kg/到站31/复验品)、E(130kg/到站32/正品)
"""

from __future__ import annotations

from .measures import CrossEvidence
from .tickets import IdentityGroup, Manifests, OrderGroup, TicketSpec

TICKETS: dict[str, TicketSpec] = {
    "A": TicketSpec("A", "P1", "ALPHA", 100, 10, "正品"),
    "X": TicketSpec("X", "P1", "ALPHA", 110, 11, "正品"),
    "B": TicketSpec("B", "P2", "BETA", 100, 20, "复验品"),
    "Y": TicketSpec("Y", "P2", "BETA", 110, 21, "复验品"),
    "C": TicketSpec("C", "P3", "GAMMA", 100, 30, "正品"),
    "D": TicketSpec("D", "P3", "GAMMA", 120, 31, "复验品"),
    "E": TicketSpec("E", "P3", "GAMMA", 130, 32, "正品"),
}

PARTITION_LANES: dict[str, list[str]] = {
    "P1": ["A", "X"],
    "P2": ["B", "Y"],
    "P3": ["C", "D", "E"],
}

# 两种分区输入次序：原始次序与对调 P1/P2 后的次序。
INPUT_ORDERS: dict[str, list[str]] = {
    "原始次序(P1,P2,P3)": ["P1", "P2", "P3"],
    "对调次序(P2,P1,P3)": ["P2", "P1", "P3"],
}

MANIFESTS = Manifests(
    order_groups=(
        # 百公斤核心组：三张 100kg 票跨三家实现，清单担保计量键两两相等，
        # 因此排序可以继续走到到站号（10 < 20 < 30）。
        OrderGroup(
            name="O1-百公斤核心组",
            members=("A", "B", "C"),
            relations=(
                CrossEvidence("A", "B", "eq"),
                CrossEvidence("A", "C", "eq"),
                CrossEvidence("B", "C", "eq"),
            ),
        ),
        # 换边可比组：只担保 B < D 这一个方向。直接问 B<D 有证据；
        # 反方向 D<B 没有证据，只能靠 total_ordering 反射回退完成。
        OrderGroup(
            name="O2-换边可比组",
            members=("B", "D"),
            relations=(CrossEvidence("B", "D", "lt"),),
        ),
        # 待核对先后组：组内没有任何担保关系，X/Y/E 之间的跨实现
        # 先后一律属于「未担保、待核对」，两边都问不出结果。
        OrderGroup(
            name="O3-待核对先后组",
            members=("X", "Y", "E"),
            relations=(),
        ),
        # 兜底担保组：覆盖全批其余全部跨实现票对（未担保关系只允许出现在
        # O3 与 I2 列明的票组内）。公斤数层级 100 < 110 < 120 < 130。
        OrderGroup(
            name="O4-兜底担保组",
            members=("A", "X", "B", "Y", "C", "D", "E"),
            relations=(
                CrossEvidence("A", "Y", "lt"),    # 100 < 110
                CrossEvidence("A", "D", "lt"),    # 100 < 120
                CrossEvidence("A", "E", "lt"),    # 100 < 130
                CrossEvidence("X", "B", "gt"),    # 110 > 100
                CrossEvidence("X", "C", "gt"),    # 110 > 100
                CrossEvidence("X", "D", "lt"),    # 110 < 120
                CrossEvidence("B", "E", "lt"),    # 100 < 130
                CrossEvidence("Y", "C", "gt"),    # 110 > 100
                CrossEvidence("Y", "D", "lt"),    # 110 < 120
            ),
        ),
    ),
    identity_groups=(
        # 担保同票：A 与 C 计量键相等（O1）且同为正品，C 归并到 A 的来源下。
        IdentityGroup("I1-担保同票A/C", ("A", "C"), guaranteed=True),
        # 待核对同票：X 与 E 可能是同一批实物，但跨实现计量相等没有证据，
        # 不能归并；在来源闭合判断里视为尚未排除的可能。
        IdentityGroup("I2-待核对同票X/E", ("X", "E"), guaranteed=False),
        # 其余票各自身份唯一（清单同样覆盖全批）。
        IdentityGroup("I3-唯一票B", ("B",), guaranteed=True),
        IdentityGroup("I4-唯一票D", ("D",), guaranteed=True),
        IdentityGroup("I5-唯一票Y", ("Y",), guaranteed=True),
    ),
)


def all_order_evidence() -> list[CrossEvidence]:
    result: list[CrossEvidence] = []
    for group in MANIFESTS.order_groups:
        result.extend(group.relations)
    return result
