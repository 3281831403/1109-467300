"""三家供应商的计量实现与跨实现比较器（基于 attrs.cmp_using）。

每个计量实现都把票重包成自己的类型；同实现内部完全可比较，
跨实现的比较结果由交接清单（证据）决定，没有证据时返回
``NotImplemented`` —— 对应 ``cmp_using`` 把 ``NotImplemented`` 原样上抛的语义。
"""

from __future__ import annotations

from dataclasses import dataclass

from attr._cmp import cmp_using


class Measure:
    """计量值基类，子类区分不同供应商的计量实现。"""

    __slots__ = ("kg", "ticket")

    def __init__(self, kg: float, ticket: str = "") -> None:
        self.kg = kg
        self.ticket = ticket

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.kg:g})"


class AlphaMeasure(Measure):
    """供应商 Alpha（A、C 所在分区）。"""


class BetaMeasure(Measure):
    """供应商 Beta（B 所在分区）。"""


class GammaMeasure(Measure):
    """供应商 Gamma（放行边界上的异实现票）。"""


_IMPL_REGISTRY: dict[str, type[Measure]] = {
    "ALPHA": AlphaMeasure,
    "BETA": BetaMeasure,
    "GAMMA": GammaMeasure,
}


def make_measure(impl: str, kg: float, ticket: str = "") -> Measure:
    return _IMPL_REGISTRY[impl](kg, ticket)


@dataclass(frozen=True)
class CrossEvidence:
    """两张票计量键之间一条已担保的比较证据。

    kind 取值：``"lt"`` / ``"gt"`` / ``"eq"``，
    分别担保 left 的计量键 < / > / == right 的计量键。
    """

    left: str
    right: str
    kind: str


class MeasureComparator:
    """带调用计数的计量比较器。

    比较顺序固定为「同实现 -> 清单证据 -> 无法判定」：

    * 同实现：直接按公斤数比较，结果确定；
    * 异实现：只承认交接清单里列明的证据，其余一律 ``None``
      （在 cmp_using 包装层翻译成 ``NotImplemented``）。
    """

    def __init__(self, evidence: list[CrossEvidence]) -> None:
        # 只对跨实现比较计数（同实现按公斤数本地可比，不占用供应商预算）。
        self.calls = 0
        self._lt: dict[tuple[str, str], bool] = {}
        self._eq: dict[tuple[str, str], bool] = {}
        for item in evidence:
            pair = (item.left, item.right)
            if item.kind == "lt":
                # 只登记清单列明的方向；反方向查不到就返回 NotImplemented，
                # 由 functools.total_ordering 的反射回退决定能否完成比较。
                self._lt[pair] = True
            elif item.kind == "gt":
                self._lt[(item.right, item.left)] = True
            elif item.kind == "eq":
                # 相等天然对称，两个方向都登记。
                self._eq[pair] = True
                self._eq[(item.right, item.left)] = True
            else:  # pragma: no cover - 构造期即约束
                raise ValueError(f"unknown evidence kind: {item.kind}")

    def lt(self, a: Measure, b: Measure) -> bool | None:
        if type(a) is type(b):
            return a.kg < b.kg
        self.calls += 1
        return self._lt.get((a.ticket, b.ticket))

    def eq(self, a: Measure, b: Measure) -> bool | None:
        if type(a) is type(b):
            return a.kg == b.kg
        self.calls += 1
        return self._eq.get((a.ticket, b.ticket))


def build_measure_cmp(comparator: MeasureComparator):
    """用 attrs.cmp_using 生成计量字段的比较类。

    比较函数返回 ``None`` 时翻译成 ``NotImplemented``，
    cmp_using 会让对应的 dunder 也返回 ``NotImplemented``：
    若反向也无法完成，Python 抛 ``TypeError``；
    若反向可以完成（total_ordering 的反射回退），比较仍有确定结果。
    """

    def _lt(a: Measure, b: Measure):
        result = comparator.lt(a, b)
        return NotImplemented if result is None else result

    def _eq(a: Measure, b: Measure):
        result = comparator.eq(a, b)
        return NotImplemented if result is None else result

    return cmp_using(
        eq=_eq,
        lt=_lt,
        require_same_type=False,
        class_name="MeasureKey",
    )
