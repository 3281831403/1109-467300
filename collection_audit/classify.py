"""Evidence model and three-way classification for first-publication dates.

The audit question is whether *the same work's first visible publication*
happens on or after the policy effective day.  The group recognises two
publication forms, ``online`` (``published-online``) and ``print``
(``published-print``); when both are declared the earlier one wins.  A form
that is not declared in the saved responses is never invented as an extra
first-publication candidate.

Classification against effective day ``E`` (which belongs to the effective
side):

* ``before``  — some declared form is provably entirely before ``E``
                (its interval upper bound ``hi < E``); the earliest
                publication is then necessarily before ``E``;
* ``effective`` — every declared form is provably on/after ``E``
                (each interval lower bound ``lo >= E``), so the earliest
                publication is on/after ``E``;
* ``pending`` — the available expressions leave the answer unresolved
                (coarse month/year intervals crossing ``E``, or no date
                evidence at all).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .dates import DateExpression

FORM_ONLINE = "online"
FORM_PRINT = "print"

FORM_FIELDS: dict[str, str] = {
    FORM_ONLINE: "published-online",
    FORM_PRINT: "published-print",
}
FIELD_FOR_FORM: dict[str, str] = {v: k for k, v in FORM_FIELDS.items()}

CATEGORY_EFFECTIVE = "effective"
CATEGORY_BEFORE = "before"
CATEGORY_PENDING = "pending"
CATEGORY_WITHDRAWN = "withdrawn"

CATEGORY_LABELS: dict[str, str] = {
    CATEGORY_EFFECTIVE: "必在生效日或以后",
    CATEGORY_BEFORE: "必在生效日前",
    CATEGORY_PENDING: "现有日期还不能判断（待核）",
    CATEGORY_WITHDRAWN: "已明确声明撤回（移出名单）",
}

CATEGORY_ORDER: tuple[str, ...] = (
    CATEGORY_EFFECTIVE,
    CATEGORY_BEFORE,
    CATEGORY_PENDING,
)


@dataclass(frozen=True)
class FormEvidence:
    """The current best evidence for one publication form of one work."""

    form: str
    field_name: str
    expression: DateExpression
    source: str
    deposit_ms: int | None
    select_requested: bool = True
    inherited: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = {
            "form": self.form,
            "field": self.field_name,
            "source": self.source,
            "deposited_ms": self.deposit_ms,
            "select_requested": self.select_requested,
            "inherited_from_prior_evidence": self.inherited,
        }
        data.update(self.expression.as_dict())
        return data


@dataclass
class WithdrawalDeclaration:
    """An explicit withdrawal declaration carried by a saved response."""

    source: str
    deposit_ms: int | None
    statement: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "deposited_ms": self.deposit_ms,
            "statement": self.statement,
            "reason": self.reason,
        }


@dataclass
class WorkState:
    """Merged, version-ordered evidence for one DOI."""

    doi: str
    titles: list[str] = field(default_factory=list)
    forms: dict[str, FormEvidence] = field(default_factory=dict)
    withdrawal: WithdrawalDeclaration | None = None
    snapshot_sources: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_date_evidence(self) -> bool:
        return bool(self.forms)


@dataclass
class Classification:
    """The judged category plus the raw expressions supporting it."""

    doi: str
    title: str
    category: str
    effective_date: date
    evidence: list[FormEvidence]
    decisive_forms: list[str]
    basis: str
    first_bounds: tuple[str, str] | None = None
    withdrawal: WithdrawalDeclaration | None = None

    def to_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "doi": self.doi,
            "title": self.title,
            "category": self.category,
            "category_label": CATEGORY_LABELS[self.category],
            "effective_date": self.effective_date.isoformat(),
            "decision_basis": self.basis,
            "date_evidence": [item.to_dict() for item in self.evidence],
            "decisive_forms": self.decisive_forms,
        }
        if self.first_bounds is not None:
            entry["first_publication_interval"] = {
                "earliest_possible": self.first_bounds[0],
                "latest_possible": self.first_bounds[1],
            }
        if self.withdrawal is not None:
            entry["withdrawal"] = self.withdrawal.to_dict()
        return entry


def _earliest_bounds(evidence: list[FormEvidence]) -> tuple[date, date]:
    """Possible range of the work's first visible publication.

    ``F = min over forms of the actual publication date`` with each form
    constrained to its parsed interval.  The earliest possible ``F`` is the
    minimum lower bound; the latest possible ``F`` is the minimum upper bound.
    """

    return min(item.expression.lo for item in evidence), min(
        item.expression.hi for item in evidence
    )


def _join_expr(items: list[FormEvidence]) -> str:
    return "；".join(
        f"{_form_label(item.form)} {item.expression.raw}"
        f"（{_precision_cn(item.expression.precision)}，"
        f"区间 {item.expression.lo.isoformat()}~{item.expression.hi.isoformat()}）"
        for item in items
    )


def _form_label(form: str) -> str:
    return "在线版" if form == FORM_ONLINE else "印版"


def _precision_cn(precision: str) -> str:
    return {"day": "精确到日", "month": "只到年月", "year": "只到年份"}[precision]


def classify_work(state: WorkState, effective: date) -> Classification:
    """Classify one merged work state against ``effective``."""

    title = state.titles[0] if state.titles else ""

    if state.withdrawal is not None:
        wd = state.withdrawal
        basis = (
            f"保存应答 {wd.source} 明确声明该作品撤回"
            f"（{wd.statement}"
            + (f"；原因：{wd.reason}" if wd.reason else "")
            + "），按规则从三类名单中去掉，单列撤回备查。"
        )
        return Classification(
            doi=state.doi,
            title=title,
            category=CATEGORY_WITHDRAWN,
            effective_date=effective,
            evidence=list(state.forms.values()),
            decisive_forms=[],
            basis=basis,
            withdrawal=wd,
        )

    evidence = sorted(
        state.forms.values(),
        key=lambda item: (item.expression.lo, item.form),
    )

    if not evidence:
        return Classification(
            doi=state.doi,
            title=title,
            category=CATEGORY_PENDING,
            effective_date=effective,
            evidence=[],
            decisive_forms=[],
            basis=(
                "现有保存应答未声明 online/print 任何版型的出版日期，"
                "无法确定第一次可见出版是否在生效日当天或以后，列入待核。"
            ),
        )

    lower, upper = _earliest_bounds(evidence)
    first_bounds = (lower.isoformat(), upper.isoformat())
    expr_summary = _join_expr(evidence)

    if upper < effective:
        decisive = [item.form for item in evidence if item.expression.hi == upper]
        decisive_text = "、".join(_form_label(form) for form in decisive)
        basis = (
            f"生效日为 {effective.isoformat()}（生效当日算生效一侧）。"
            f"可判定更早首发的{decisive_text}日期上界为 {upper.isoformat()}，"
            f"严格早于生效日；按 online/print 取更早一次，该作品第一次可见出版"
            f"必在生效日前。原日期表达：{expr_summary}。"
        )
        return Classification(
            doi=state.doi,
            title=title,
            category=CATEGORY_BEFORE,
            effective_date=effective,
            evidence=evidence,
            decisive_forms=decisive,
            basis=basis,
            first_bounds=first_bounds,
        )

    if lower >= effective:
        decisive = [item.form for item in evidence if item.expression.lo == lower]
        decisive_text = "、".join(_form_label(form) for form in decisive)
        basis = (
            f"生效日为 {effective.isoformat()}（生效当日算生效一侧）。"
            f"所有已声明版型的日期下界均不早于生效日，其中{decisive_text}的"
            f"下界 {lower.isoformat()} 为最早可能首发；按 online/print 取更早一次，"
            f"该作品第一次可见出版必在生效日当天或以后。原日期表达：{expr_summary}。"
        )
        return Classification(
            doi=state.doi,
            title=title,
            category=CATEGORY_EFFECTIVE,
            effective_date=effective,
            evidence=evidence,
            decisive_forms=decisive,
            basis=basis,
            first_bounds=first_bounds,
        )

    crossing = [item for item in evidence if item.expression.crosses(effective)]
    crossing_text = (
        "、".join(
            f"{_form_label(item.form)} {item.expression.raw}" for item in crossing
        )
        or "部分日期"
    )
    basis = (
        f"生效日为 {effective.isoformat()}（生效当日算生效一侧）。"
        f"现有日期只能给出首发区间 {lower.isoformat()}~{upper.isoformat()}，"
        f"区间跨越生效日，无法证明首发必在日前、也无法证明必在当天或以后；"
        f"跨越生效日的原日期表达为：{crossing_text}（粗粒度表达表示整月/全年中"
        f"有一天）。需补充精确日期应答后再判，先列待核。全部原日期表达：{expr_summary}。"
    )
    return Classification(
        doi=state.doi,
        title=title,
        category=CATEGORY_PENDING,
        effective_date=effective,
        evidence=evidence,
        decisive_forms=[item.form for item in crossing],
        basis=basis,
        first_bounds=first_bounds,
    )
