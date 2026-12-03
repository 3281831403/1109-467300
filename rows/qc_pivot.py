# coding: utf-8
"""
rows.qc_pivot
=============

GSB1109 质检场景：长期纵表（门店、批号、项目、数值、单位）按“保存的规则”转成
可复原、可核损、可按草稿查询与增量更正的宽表。

新口径模块，刻意不修改 ``rows.operations.transpose``：未启用本口径时，
``rows.transpose`` 保持库内原有行为（见 tests/tests_qc_pivot.py 的回归断言）。

核心语义（与任务书逐条对应）：

* 项目按“项目定义版本”分列。同名短名 ``磨耗`` 在 2026Q1 是毫米 ``mm``
  （``MW-MM-Q1``），在 2026Q2 是百分数 ``%``（``MW-PCT-Q2``）——采集方确认
  两个短名此前确实相等，但它们是两个定义，宽表使用各自独立的数值/单位列，
  不合并同列、不换算单位、不跨季借值。
* 每个 ``(门店, 批号, 项目定义)`` 宽格四分流：
  ``NOT_APPLICABLE``（项目不适用）、``APPLICABLE_NO_ROW``（适用但未送一行）、
  ``EXPLICIT_EMPTY``（实际送行且数值为空）、``VALUE``（有现行值）；
  撤回 ``WITHDRAWN`` 作用于具体出现记录并在各稿凭据中保留可区分。
* 现行值按“原发生时间 ``occurred_at``”取尚未撤回的最后一项，不按接收时间；
  时间相同再按发生号/记录号确定性排序。
* 草稿不可变：原发布稿与更正稿各自独立。撤回事件按 ``occurrence_id``（发生号）
  精确作废那一次出现；晚到补单显式携带定义版本与原出现 ID，归入正确的旧定义。
* 身份不依赖源行绝对顺序：``record_id`` / ``occurrence_id`` / 自然键定位；
  重复记录各自独立、可在厂里逐条追认。
* 月报更正只产出“受影响宽格 + 对应纵表凭据”的增量包，不重放整季纵表。

仅依赖 Python 标准库；``rows.Table`` 适配为惰性导入。

命令行::

    python -m rows.qc_pivot build
    python -m rows.qc_pivot query --draft CORRECTED-Q1 --store ST01 \\
        --batch B2026Q1-001 --definition MW-MM-Q1
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import re
import shutil
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 常量与状态码
# ---------------------------------------------------------------------------

RULES_VERSION_FALLBACK = "gsb-pivot-rules/1.0.0"

VALUE = "VALUE"
EXPLICIT_EMPTY = "EXPLICIT_EMPTY"
APPLICABLE_NO_ROW = "APPLICABLE_NO_ROW"
NOT_APPLICABLE = "NOT_APPLICABLE"
WITHDRAWN = "WITHDRAWN"

STATE_CODES = (VALUE, EXPLICIT_EMPTY, APPLICABLE_NO_ROW, NOT_APPLICABLE, WITHDRAWN)

SOURCE_LONG_FIELDS = ["门店", "批号", "项目", "数值", "单位"]

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "gsb_qc"
DEFAULT_RULES_PATH = REPO_ROOT / "rules" / "gsb_pivot_rules.json"
DEFAULT_OUT_DIR = REPO_ROOT / "deliverables" / "gsb-qc"

WIDE_DRAFT_KEYS = {
    "PUBLISHED-Q1": "q1_published",
    "WITHDRAWN-Q1": "q1_withdrawn",
    "CORRECTED-Q1": "q1_corrected",
    "PUBLISHED-Q2": "q2_published",
    "CROSS": "cross",
}


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Store:
    store_id: str
    store_name: str


@dataclass(frozen=True)
class ItemDefinition:
    definition_id: str
    short_name: str
    version: str
    season_tag: str
    unit: str
    value_kind: str
    applies_seasons: Tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class Applicability:
    season: str
    definition_id: str
    store_id: str
    batch_id: str

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.definition_id, self.store_id, self.batch_id)


@dataclass
class Occurrence:
    """一次实际出现（纵表中的一行凭据）。"""

    record_id: str
    store_id: str
    batch_id: str
    definition_id: str
    short_name: str
    unit: str
    value_text: str = ""
    occurrence_id: str = ""  # 发生号 / 原出现 ID；第一次空值可能没有正式发生号
    occurred_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    record_kind: str = "ORIGINAL"  # ORIGINAL / LATE_SUPPLEMENT
    source_ref: str = ""
    note: str = ""
    ratification: str = "PENDING"  # RATIFIED / PENDING / REJECTED
    ratified_by: str = ""
    ratified_at: str = ""
    withdrawn: bool = False
    withdrawn_by_event: str = ""
    withdraw_reason: str = ""

    @property
    def is_empty(self) -> bool:
        return self.value_text is None or self.value_text.strip() == ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["occurred_at"] = iso_dt(self.occurred_at)
        data["received_at"] = iso_dt(self.received_at)
        data["is_empty"] = self.is_empty
        return data


@dataclass
class Ratification:
    record_id: str
    decision: str
    operator: str
    ratified_at: str
    note: str = ""


@dataclass
class CorrectionEvent:
    event_id: str
    event_type: str  # WITHDRAW / LATE_SUPPLEMENT
    event_at: Optional[datetime]
    received_at: Optional[datetime]
    operator: str
    store_id: str
    batch_id: str
    definition_id: str
    short_name: str
    target_occurrence_id: str = ""
    record_id: str = ""
    occurrence_id: str = ""  # 补单携带的原出现 ID
    occurred_at: Optional[datetime] = None  # 补单的原发生时间
    value: str = ""
    unit: str = ""
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        for field_name in ("event_at", "received_at", "occurred_at"):
            data[field_name] = iso_dt(getattr(self, field_name))
        return data


@dataclass
class CellResolution:
    store_id: str
    batch_id: str
    definition_id: str
    state: str
    wide_value: str  # 写入宽表“数值”列的内容（非有值状态可能是标记或空串）
    raw_value: str  # 现行出现的原始数值字符串（无现行则为 ""）
    unit_display: str
    provenance: str
    current_record_id: str = ""
    current_occurrence_id: str = ""
    candidates: List[Occurrence] = field(default_factory=list)
    note: str = ""

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.store_id, self.batch_id, self.definition_id)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "store_id": self.store_id,
            "batch_id": self.batch_id,
            "definition_id": self.definition_id,
            "state": self.state,
            "state_label": STATE_LABELS.get(self.state, self.state),
            "wide_value": self.wide_value,
            "raw_value": self.raw_value,
            "unit_display": self.unit_display,
            "provenance": self.provenance,
            "current_record_id": self.current_record_id,
            "current_occurrence_id": self.current_occurrence_id,
            "candidate_record_ids": [o.record_id for o in self.candidates],
            "withdrawn_record_ids": [o.record_id for o in self.candidates if o.withdrawn],
            "note": self.note,
        }


STATE_LABELS = {
    VALUE: "有值",
    EXPLICIT_EMPTY: "明确发空",
    APPLICABLE_NO_ROW: "适用未发",
    NOT_APPLICABLE: "不适用",
    WITHDRAWN: "已撤回",
}


@dataclass
class WideColumn:
    header: str
    definition_id: str
    short_name: str
    version: str
    unit: str
    role: str  # value / unit / status / provenance


@dataclass
class WideTable:
    title: str
    rules_version: str
    key_headers: List[str]
    columns: List[WideColumn]
    rows: List[Dict[str, str]]
    resolutions: List[CellResolution]
    stores: Dict[str, Store]

    @property
    def fieldnames(self) -> List[str]:
        return self.key_headers + [column.header for column in self.columns]

    @property
    def pair_fieldnames(self) -> List[str]:
        return self.key_headers + [
            column.header for column in self.columns if column.role in ("value", "unit")
        ]

    @property
    def resolution_map(self) -> Dict[Tuple[str, str, str], CellResolution]:
        return {resolution.key: resolution for resolution in self.resolutions}

    def get(self, store_id: str, batch_id: str, definition_id: str) -> CellResolution:
        return self.resolution_map[(store_id, batch_id, definition_id)]

    def write_csv(self, path: Path, audit: bool = True) -> Path:
        fieldnames = self.fieldnames if audit else self.pair_fieldnames
        write_csv_dicts(path, self.rows, fieldnames)
        return path

    def to_rows_table(self):
        """惰性转换为 rows.Table（全文本字段）。

        rows 的表头 slug 会剥离非 ASCII 字符，因此这里使用稳定的 ASCII 列名
        ``qc_col_NN``，并在返回表上挂 ``qc_header_map`` 映射回原始中文列头；
        CSV/JSON 交付物始终保留原始中文列头，不受此适配影响。
        """
        from collections import OrderedDict

        import rows
        from rows.fields import TextField

        original_headers = self.fieldnames
        ascii_headers = ["qc_col_{:02d}".format(index) for index in range(len(original_headers))]
        fields = OrderedDict((name, TextField) for name in ascii_headers)
        table = rows.Table(fields=fields)
        for row in self.rows:
            table.append(
                {ascii_name: row.get(original_header, "")
                 for ascii_name, original_header in zip(ascii_headers, original_headers)}
            )
        table.qc_header_map = dict(zip(ascii_headers, original_headers))
        return table


@dataclass
class DraftInfo:
    draft_id: str
    label: str
    season: str
    published_at: str
    ledger_key: str
    applicability: List[Applicability]
    definition_ids: List[str]
    description: str = ""


@dataclass
class CheckResult:
    check_id: str
    requirement: str
    passed: bool
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ScenarioBundle:
    data_dir: Path
    rules: "RuleBook"
    stores: Dict[str, Store]
    definitions: Dict[str, ItemDefinition]
    applicability_q1: List[Applicability]
    applicability_q2: List[Applicability]
    corrections: List[CorrectionEvent]
    ratifications: List[Ratification]
    raw_long_q1: List[Dict[str, str]]
    raw_long_q2: List[Dict[str, str]]
    ledgers: Dict[str, "Ledger"]
    drafts: Dict[str, DraftInfo]
    wides: Dict[str, WideTable]
    reconciliations: Dict[str, List[Dict[str, Any]]]
    monthly_package: Dict[str, Any]
    narrative_queries: Dict[str, Any]
    checks: List[CheckResult] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 规则
# ---------------------------------------------------------------------------


class RuleBook:
    """加载并解释保存的转宽/复原规则。"""

    def __init__(self, data: Dict[str, Any]):
        self.data = data
        self.version = data.get("rules_version", RULES_VERSION_FALLBACK)
        columns = data["columns"]
        self.header_template = columns["header_template"]
        self.roles = columns["roles"]
        self.key_headers = columns["key_headers"]
        self.states = data["states"]
        self.item_order: List[str] = list(data.get("item_order", []))
        self.selection = data.get("selection", {})

    def header(self, definition: ItemDefinition, role: str) -> str:
        return self.header_template.format(
            short_name=definition.short_name,
            unit=definition.unit,
            version=definition.version,
            season=definition.season_tag,
            role=self.roles[role],
        )

    def state_label(self, state: str) -> str:
        return self.states.get(state, {}).get("label", STATE_LABELS.get(state, state))

    def state_token(self, state: str) -> str:
        token = self.states.get(state, {}).get("wide_value_token", "")
        return "" if token is None else str(token)

    def label_to_state(self, label: str) -> str:
        for code, spec in self.states.items():
            if spec.get("label") == label:
                return code
        return label

    def ordered_definitions(self, definitions: Dict[str, ItemDefinition]) -> List[ItemDefinition]:
        order_index = {definition_id: index for index, definition_id in enumerate(self.item_order)}
        return sorted(
            definitions.values(),
            key=lambda definition: (
                order_index.get(definition.definition_id, 10_000),
                definition.definition_id,
            ),
        )

    def scope_definition_ids(self, season: str, applicability: Sequence[Applicability]) -> List[str]:
        applicable_ids = {item.definition_id for item in applicability if item.season == season}
        ordered = [
            definition_id
            for definition_id in self.item_order
            if definition_id in applicable_ids
        ]
        for definition_id in applicable_ids:
            if definition_id not in ordered:
                ordered.append(definition_id)
        return ordered


def load_rules(path: Path) -> RuleBook:
    with open(path, "r", encoding="utf-8") as handle:
        return RuleBook(json.load(handle))


# ---------------------------------------------------------------------------
# CSV / 时间工具
# ---------------------------------------------------------------------------


def read_csv_dicts(path: Path) -> List[Dict[str, str]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv_dicts(path: Path, rows: Sequence[Dict[str, Any]], fieldnames: Sequence[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def parse_dt(value: Optional[str]) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return datetime.fromisoformat(text)


def iso_dt(value: Optional[datetime]) -> str:
    return value.isoformat(sep="T") if isinstance(value, datetime) else ""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 台账：出现记录、事件、追认
# ---------------------------------------------------------------------------


class Ledger:
    """只追加身份的出现台账；草稿通过深拷贝获得互不影响的视图。"""

    def __init__(self, rules: Optional[RuleBook] = None):
        self.rules = rules
        self.occurrences: Dict[str, Occurrence] = {}
        self.events: List[CorrectionEvent] = []
        self.ratifications: List[Ratification] = []

    def add(self, occurrence: Occurrence) -> Occurrence:
        if occurrence.record_id in self.occurrences:
            raise ValueError("重复 record_id，不能覆盖: {}".format(occurrence.record_id))
        self.occurrences[occurrence.record_id] = occurrence
        return occurrence

    def add_event(self, event: CorrectionEvent) -> None:
        self.events.append(event)

    def by_key(self, store_id: str, batch_id: str, definition_id: str) -> List[Occurrence]:
        return [
            occurrence
            for occurrence in self.occurrences.values()
            if occurrence.store_id == store_id
            and occurrence.batch_id == batch_id
            and occurrence.definition_id == definition_id
        ]

    def withdraw(self, event: CorrectionEvent) -> Occurrence:
        target: Optional[Occurrence] = None
        if event.target_occurrence_id:
            target = next(
                (
                    occurrence
                    for occurrence in self.occurrences.values()
                    if occurrence.occurrence_id == event.target_occurrence_id
                ),
                None,
            )
        if target is None and event.record_id:
            target = self.occurrences.get(event.record_id)
        if target is None:
            raise KeyError(
                "撤回事件 {} 找不到目标出现: occurrence_id={!r} record_id={!r}".format(
                    event.event_id, event.target_occurrence_id, event.record_id
                )
            )
        target.withdrawn = True
        target.withdrawn_by_event = event.event_id
        target.withdraw_reason = event.reason
        return target

    def ratify(
        self,
        record_id: str,
        decision: str = "ratified",
        operator: str = "",
        ratified_at: Optional[str] = None,
        note: str = "",
    ) -> Ratification:
        occurrence = self.occurrences.get(record_id)
        if occurrence is None:
            raise KeyError("追认找不到记录: {}".format(record_id))
        timestamp = ratified_at or datetime.now().replace(microsecond=0).isoformat()
        occurrence.ratification = decision
        occurrence.ratified_by = operator
        occurrence.ratified_at = timestamp
        ratification = Ratification(record_id, decision, operator, timestamp, note)
        self.ratifications.append(ratification)
        return ratification

    def clone(self) -> "Ledger":
        return copy.deepcopy(self)


def occurrence_order_key(occurrence: Occurrence) -> Tuple[datetime, str, str]:
    return (
        occurrence.occurred_at or datetime.min,
        occurrence.occurrence_id or "",
        occurrence.record_id,
    )


def select_current(occurrences: Sequence[Occurrence], exclude_withdrawn: bool = True) -> Optional[Occurrence]:
    """现行值 = 原发生时间最晚的未撤回出现（不看接收时间）。"""
    active = [
        occurrence
        for occurrence in occurrences
        if not (exclude_withdrawn and occurrence.withdrawn)
    ]
    if not active:
        return None
    return max(active, key=occurrence_order_key)


def provenance_ref(occurrence: Occurrence) -> str:
    if occurrence.occurrence_id:
        return occurrence.occurrence_id
    return "record:{}".format(occurrence.record_id)


# ---------------------------------------------------------------------------
# 解析宽格状态
# ---------------------------------------------------------------------------


def resolve_cell(
    *,
    ledger: Ledger,
    definition: ItemDefinition,
    store_id: str,
    batch_id: str,
    applicability_index: Dict[Tuple[str, str, str], Applicability],
    rules: RuleBook,
) -> CellResolution:
    key = (definition.definition_id, store_id, batch_id)
    applicable = key in applicability_index
    candidates = sorted(
        ledger.by_key(store_id, batch_id, definition.definition_id),
        key=lambda occurrence: occurrence.record_id,
    )
    withdrawn = [occurrence for occurrence in candidates if occurrence.withdrawn]

    if not applicable:
        return CellResolution(
            store_id=store_id,
            batch_id=batch_id,
            definition_id=definition.definition_id,
            state=NOT_APPLICABLE,
            wide_value=rules.state_token(NOT_APPLICABLE),
            raw_value="",
            unit_display="—",
            provenance="—",
            candidates=candidates,
            note="项目定义 {} 不适用于该门店/批次的适用清单".format(definition.definition_id),
        )

    if not candidates:
        return CellResolution(
            store_id=store_id,
            batch_id=batch_id,
            definition_id=definition.definition_id,
            state=APPLICABLE_NO_ROW,
            wide_value=rules.state_token(APPLICABLE_NO_ROW),
            raw_value="",
            unit_display=definition.unit,
            provenance="无发生记录",
            candidates=candidates,
            note="清单适用但未送来任何纵表行",
        )

    current = select_current(candidates)
    if current is None:
        return CellResolution(
            store_id=store_id,
            batch_id=batch_id,
            definition_id=definition.definition_id,
            state=WITHDRAWN,
            wide_value=rules.state_token(WITHDRAWN),
            raw_value="",
            unit_display=definition.unit,
            provenance=";".join(provenance_ref(item) for item in withdrawn),
            candidates=candidates,
            note="全部出现均已按发生号撤回",
        )

    if current.is_empty:
        state = EXPLICIT_EMPTY
        wide_value = ""  # 数值列确为空；状态列与凭据列负责表达“明确发空 + 指回”
        note = "现行出现实际送行但数值为空，凭据指回 {}".format(provenance_ref(current))
    else:
        state = VALUE
        wide_value = current.value_text
        note = "按原发生时间取未撤回最后一项：{}".format(provenance_ref(current))

    return CellResolution(
        store_id=store_id,
        batch_id=batch_id,
        definition_id=definition.definition_id,
        state=state,
        wide_value=wide_value,
        raw_value=current.value_text if not current.is_empty else "",
        unit_display=definition.unit,
        provenance=provenance_ref(current),
        current_record_id=current.record_id,
        current_occurrence_id=current.occurrence_id,
        candidates=candidates,
        note=note,
    )


# ---------------------------------------------------------------------------
# 宽表构建
# ---------------------------------------------------------------------------

_HEADER_RE = re.compile(r"^(?P<short>.+?)\[(?P<unit>[^\]·]+)·(?P<version>[^\]]+)\](?P<role>数值|单位|状态|凭据)$")


def parse_column_header(header: str) -> Optional[Dict[str, str]]:
    match = _HEADER_RE.match(header.strip())
    if not match:
        return None
    return match.groupdict()


def build_wide_table(
    *,
    title: str,
    rules: RuleBook,
    stores: Dict[str, Store],
    definitions: Sequence[ItemDefinition],
    applicability: Sequence[Applicability],
    ledger: Ledger,
    row_keys: Optional[Sequence[Tuple[str, str]]] = None,
) -> WideTable:
    definition_map = {definition.definition_id: definition for definition in definitions}
    ordered_definitions = rules.ordered_definitions(definition_map)
    applicability_index = {item.key: item for item in applicability}

    scoped_ids = {definition.definition_id for definition in ordered_definitions}
    if row_keys is None:
        row_keys = sorted(
            {
                (item.store_id, item.batch_id)
                for item in applicability
                if item.definition_id in scoped_ids
            },
            key=lambda key: (key[0], key[1]),
        )

    key_headers = [
        rules.key_headers["store_id"],
        rules.key_headers["store_name"],
        rules.key_headers["batch_id"],
    ]
    columns: List[WideColumn] = []
    for definition in ordered_definitions:
        for role in ("value", "unit", "status", "provenance"):
            columns.append(
                WideColumn(
                    header=rules.header(definition, role),
                    definition_id=definition.definition_id,
                    short_name=definition.short_name,
                    version=definition.version,
                    unit=definition.unit,
                    role=role,
                )
            )

    resolutions: List[CellResolution] = []
    rows: List[Dict[str, str]] = []
    for store_id, batch_id in row_keys:
        store = stores.get(store_id)
        row: Dict[str, str] = {
            key_headers[0]: store_id,
            key_headers[1]: store.store_name if store else store_id,
            key_headers[2]: batch_id,
        }
        for definition in ordered_definitions:
            resolution = resolve_cell(
                ledger=ledger,
                definition=definition,
                store_id=store_id,
                batch_id=batch_id,
                applicability_index=applicability_index,
                rules=rules,
            )
            resolutions.append(resolution)
            header_value = rules.header(definition, "value")
            header_unit = rules.header(definition, "unit")
            header_status = rules.header(definition, "status")
            header_provenance = rules.header(definition, "provenance")
            row[header_value] = resolution.wide_value
            row[header_unit] = resolution.unit_display
            row[header_status] = rules.state_label(resolution.state)
            row[header_provenance] = resolution.provenance
        rows.append(row)

    return WideTable(
        title=title,
        rules_version=rules.version,
        key_headers=key_headers,
        columns=columns,
        rows=rows,
        resolutions=resolutions,
        stores=stores,
    )


def cell_audit_rows(wide: WideTable, rules: RuleBook) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for resolution in wide.resolutions:
        store = wide.stores.get(resolution.store_id)
        rows.append(
            {
                "门店编号": resolution.store_id,
                "门店": store.store_name if store else resolution.store_id,
                "批号": resolution.batch_id,
                "定义ID": resolution.definition_id,
                "项目短名": next(
                    (column.short_name for column in wide.columns if column.definition_id == resolution.definition_id),
                    "",
                ),
                "宽格状态": rules.state_label(resolution.state),
                "状态码": resolution.state,
                "宽格数值": resolution.wide_value,
                "现行原始值": resolution.raw_value,
                "单位": resolution.unit_display,
                "现行凭据": resolution.provenance,
                "现行记录ID": resolution.current_record_id,
                "现行发生号": resolution.current_occurrence_id,
                "原始出现数": len(resolution.candidates),
                "有效出现数": len([item for item in resolution.candidates if not item.withdrawn]),
                "撤回数": len([item for item in resolution.candidates if item.withdrawn]),
                "明确空值出现数": len([item for item in resolution.candidates if item.is_empty]),
                "晚到补单数": len([item for item in resolution.candidates if item.record_kind == "LATE_SUPPLEMENT"]),
                "说明": resolution.note,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 复原与核损
# ---------------------------------------------------------------------------


def restore_source_long(ledger: Ledger, stores: Dict[str, Store]) -> List[Dict[str, str]]:
    """把草稿台账还原为源纵表的五行形状（保留空值行与撤回行，按记录号稳定排序）。"""
    rows: List[Dict[str, str]] = []
    for occurrence in sorted(ledger.occurrences.values(), key=lambda item: item.record_id):
        store = stores.get(occurrence.store_id)
        rows.append(
            {
                "门店": store.store_name if store else occurrence.store_id,
                "批号": occurrence.batch_id,
                "项目": occurrence.short_name,
                "数值": occurrence.value_text,
                "单位": occurrence.unit,
            }
        )
    return rows


def restore_evidence_long(
    ledger: Ledger,
    stores: Dict[str, Store],
    definitions: Optional[Dict[str, ItemDefinition]] = None,
) -> List[Dict[str, Any]]:
    """还原带身份/时间/状态/追认的证据纵表；每条实际出现一行，绝不丢记录。"""
    definitions = definitions or {}
    grouped: Dict[Tuple[str, str, str], List[Occurrence]] = {}
    for occurrence in ledger.occurrences.values():
        grouped.setdefault(
            (occurrence.store_id, occurrence.batch_id, occurrence.definition_id), []
        ).append(occurrence)

    rows: List[Dict[str, Any]] = []
    for key in sorted(grouped):
        occurrences = grouped[key]
        current = select_current(occurrences)
        for occurrence in sorted(occurrences, key=lambda item: occurrence.record_id):
            store = stores.get(occurrence.store_id)
            if occurrence.withdrawn:
                record_state = "已撤回"
            elif current is not None and occurrence.record_id == current.record_id:
                record_state = "现行"
            else:
                record_state = "在册未选中"
            rows.append(
                {
                    "门店编号": occurrence.store_id,
                    "门店": store.store_name if store else occurrence.store_id,
                    "批号": occurrence.batch_id,
                    "项目": occurrence.short_name,
                    "定义ID": occurrence.definition_id,
                    "版本": definitions.get(occurrence.definition_id).version if definitions.get(occurrence.definition_id) else "",
                    "单位": occurrence.unit,
                    "数值": occurrence.value_text,
                    "是否明确空值": "是" if occurrence.is_empty else "否",
                    "记录ID": occurrence.record_id,
                    "发生号": occurrence.occurrence_id,
                    "原发生时间": iso_dt(occurrence.occurred_at),
                    "接收时间": iso_dt(occurrence.received_at),
                    "记录性质": "晚到补单" if occurrence.record_kind == "LATE_SUPPLEMENT" else "原始出现",
                    "记录状态": record_state,
                    "撤回事件": occurrence.withdrawn_by_event,
                    "追认状态": occurrence.ratification,
                    "追认人": occurrence.ratified_by,
                    "追认时间": occurrence.ratified_at,
                    "备注": occurrence.note,
                }
            )
    return rows


def reconciliation_rows(wide: WideTable, rules: RuleBook) -> List[Dict[str, Any]]:
    return cell_audit_rows(wide, rules)


def verify_wide_csv_against_ledger(
    *,
    wide_csv_path: Path,
    rules: RuleBook,
    definitions: Dict[str, ItemDefinition],
    ledger: Ledger,
    applicability: Sequence[Applicability],
    stores: Dict[str, Store],
) -> List[str]:
    """按保存的规则解码交付宽表 CSV，并用凭据台账逐格核对（复原校验）。"""
    rows = read_csv_dicts(wide_csv_path)
    name_to_id = {store.store_name: store.store_id for store in stores.values()}
    def_by_header_key = {
        (definition.short_name, definition.unit, definition.version): definition
        for definition in definitions.values()
    }
    applicability_index = {item.key: item for item in applicability}
    mismatches: List[str] = []

    for row_index, row in enumerate(rows, start=2):  # 含表头，CSV 第 2 行起为数据
        store_id = row.get(rules.key_headers["store_id"]) or name_to_id.get(
            row.get(rules.key_headers["store_name"], ""), ""
        )
        batch_id = row.get(rules.key_headers["batch_id"], "")
        for header, cell in row.items():
            parsed = parse_column_header(header)
            if not parsed or parsed["role"] not in ("value", "status", "provenance"):
                continue
            definition = def_by_header_key.get(
                (parsed["short"], parsed["unit"], parsed["version"])
            )
            if definition is None:
                continue
            resolution = resolve_cell(
                ledger=ledger,
                definition=definition,
                store_id=store_id,
                batch_id=batch_id,
                applicability_index=applicability_index,
                rules=rules,
            )
            if parsed["role"] == "value" and cell != resolution.wide_value:
                mismatches.append(
                    "行{} 列{}: 宽表值 {!r} != 台账解析 {!r}".format(
                        row_index, header, cell, resolution.wide_value
                    )
                )
            elif parsed["role"] == "status" and cell != rules.state_label(resolution.state):
                mismatches.append(
                    "行{} 列{}: 状态 {!r} != {!r}".format(
                        row_index, header, cell, rules.state_label(resolution.state)
                    )
                )
            elif parsed["role"] == "provenance" and cell != resolution.provenance:
                mismatches.append(
                    "行{} 列{}: 凭据 {!r} != {!r}".format(
                        row_index, header, cell, resolution.provenance
                    )
                )
    return mismatches


# ---------------------------------------------------------------------------
# 月报增量更正包
# ---------------------------------------------------------------------------


def _cell_signature(resolution: CellResolution) -> Tuple[Any, ...]:
    return (
        resolution.state,
        resolution.wide_value,
        resolution.current_record_id,
        resolution.current_occurrence_id,
        tuple(sorted(o.record_id for o in resolution.candidates if o.withdrawn)),
    )


def build_monthly_package(
    *,
    package_id: str,
    before_draft_id: str,
    after_draft_id: str,
    before_wide: WideTable,
    after_wide: WideTable,
    before_ledger: Ledger,
    after_ledger: Ledger,
    events: Sequence[CorrectionEvent],
    generated_at: str,
) -> Dict[str, Any]:
    before_map = before_wide.resolution_map
    after_map = after_wide.resolution_map
    scope_keys: List[Tuple[str, str, str]] = []
    changed_cells: List[Dict[str, Any]] = []

    for key in sorted(after_map.keys()):
        before = before_map.get(key)
        after = after_map[key]
        if before is None or _cell_signature(before) == _cell_signature(after):
            continue
        scope_keys.append(key)
        store = after_wide.stores.get(key[0])
        related_events = [
            event.event_id
            for event in events
            if (event.store_id, event.batch_id, event.definition_id) == key
        ]
        changed_cells.append(
            {
                "store_id": key[0],
                "store_name": store.store_name if store else key[0],
                "batch_id": key[1],
                "definition_id": key[2],
                "wide_column_group": "{}[{}]".format(
                    next((c.short_name for c in after_wide.columns if c.definition_id == key[2]), ""),
                    next((c.unit for c in after_wide.columns if c.definition_id == key[2]), ""),
                ),
                "before": {
                    "state": before.state,
                    "state_label": STATE_LABELS[before.state],
                    "value": before.raw_value,
                    "unit": before.unit_display,
                    "provenance": before.provenance,
                    "current_record_id": before.current_record_id,
                    "current_occurrence_id": before.current_occurrence_id,
                },
                "after": {
                    "state": after.state,
                    "state_label": STATE_LABELS[after.state],
                    "value": after.raw_value,
                    "wide_value_cell": after.wide_value,
                    "unit": after.unit_display,
                    "provenance": after.provenance,
                    "current_record_id": after.current_record_id,
                    "current_occurrence_id": after.current_occurrence_id,
                },
                "related_event_ids": related_events,
            }
        )

    scope_set = set(scope_keys)
    scope_events = [
        event
        for event in events
        if (event.store_id, event.batch_id, event.definition_id) in scope_set
    ]
    evidence_rows: List[Dict[str, Any]] = []
    for event in scope_events:
        evidence_rows.append(
            {
                "证据类型": "更正事件",
                "ID": event.event_id,
                "门店编号": event.store_id,
                "批号": event.batch_id,
                "定义ID": event.definition_id,
                "角色": event.event_type,
                "发生时间": iso_dt(event.event_at),
                "接收时间": iso_dt(event.received_at),
                "数值": event.value,
                "单位": event.unit,
                "状态": "已应用",
                "说明": event.reason,
            }
        )
    for key in sorted(scope_set):
        for occurrence in sorted(after_ledger.by_key(*key), key=lambda item: item.record_id):
            evidence_rows.append(
                {
                    "证据类型": "纵表出现凭据",
                    "ID": occurrence.record_id,
                    "门店编号": occurrence.store_id,
                    "批号": occurrence.batch_id,
                    "定义ID": occurrence.definition_id,
                    "角色": "撤回目标" if occurrence.withdrawn else (
                        "晚到补单" if occurrence.record_kind == "LATE_SUPPLEMENT" else "现行/在册出现"
                    ),
                    "发生时间": iso_dt(occurrence.occurred_at),
                    "接收时间": iso_dt(occurrence.received_at),
                    "数值": occurrence.value_text,
                    "单位": occurrence.unit,
                    "状态": "已撤回({})".format(occurrence.withdrawn_by_event) if occurrence.withdrawn else occurrence.ratification,
                    "说明": occurrence.note,
                }
            )

    total_cells = len(after_wide.resolutions)
    package = {
        "package_id": package_id,
        "generated_at": generated_at,
        "basis_draft_id": before_draft_id,
        "target_draft_id": after_draft_id,
        "report_scope": "2026Q1 月报（GSB1109）",
        "replay_full_season": False,
        "update_strategy": "仅更新本次更正影响的宽格及其对应纵表凭据，不重放整季纵表",
        "total_q1_wide_cells": total_cells,
        "affected_cell_count": len(changed_cells),
        "unchanged_cell_count": total_cells - len(changed_cells),
        "scope_keys": [list(key) for key in scope_keys],
        "affected_cells": changed_cells,
        "evidence": evidence_rows,
        "apply_instructions": [
            "月报端只按 affected_cells 逐格覆盖宽表对应项目列组的数值/单位/状态/凭据",
            "按 evidence 中事件与 record_id/发生号核对纵表凭据后入账",
            "其余 {} 个宽格保持原发布稿结果，不得因本次撤回重算或重放整季".format(
                total_cells - len(changed_cells)
            ),
        ],
    }
    return package


def monthly_patch_rows(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for cell in package["affected_cells"]:
        before = cell["before"]
        after = cell["after"]
        rows.append(
            {
                "包ID": package["package_id"],
                "门店编号": cell["store_id"],
                "门店": cell["store_name"],
                "批号": cell["batch_id"],
                "定义ID": cell["definition_id"],
                "项目列组": cell["wide_column_group"],
                "变更类型": "宽格更正",
                "发布稿状态": before["state_label"],
                "发布稿数值": before["value"],
                "发布稿单位": before["unit"],
                "发布稿凭据": before["provenance"],
                "更正稿状态": after["state_label"],
                "更正稿数值": after["value"],
                "更正稿宽格显示": after["wide_value_cell"],
                "更正稿单位": after["unit"],
                "更正稿凭据": after["provenance"],
                "关联事件": ";".join(cell["related_event_ids"]),
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 夹具加载
# ---------------------------------------------------------------------------


def load_stores(path: Path) -> Dict[str, Store]:
    return {
        row["store_id"]: Store(store_id=row["store_id"], store_name=row["store_name"])
        for row in read_csv_dicts(path)
    }


def load_definitions(path: Path) -> Dict[str, ItemDefinition]:
    definitions: Dict[str, ItemDefinition] = {}
    for row in read_csv_dicts(path):
        definitions[row["definition_id"]] = ItemDefinition(
            definition_id=row["definition_id"],
            short_name=row["short_name"],
            version=row["version"],
            season_tag=row["season_tag"],
            unit=row["unit"],
            value_kind=row["value_kind"],
            applies_seasons=tuple(part for part in row["applies_seasons"].split(";") if part),
            note=row.get("note", ""),
        )
    return definitions


def load_applicability(path: Path) -> List[Applicability]:
    return [
        Applicability(
            season=row["season"],
            definition_id=row["definition_id"],
            store_id=row["store_id"],
            batch_id=row["batch_id"],
        )
        for row in read_csv_dicts(path)
    ]


def load_registry(path: Path) -> List[Occurrence]:
    occurrences: List[Occurrence] = []
    for row in read_csv_dicts(path):
        occurrences.append(
            Occurrence(
                record_id=row["record_id"],
                occurrence_id=row.get("occurrence_id", ""),
                store_id=row["store_id"],
                batch_id=row["batch_id"],
                definition_id=row["definition_id"],
                short_name=row["short_name"],
                value_text=row.get("value", "").strip(),
                unit=row["unit"],
                occurred_at=parse_dt(row.get("occurred_at")),
                received_at=parse_dt(row.get("received_at")),
                record_kind=row.get("record_kind", "ORIGINAL"),
                source_ref=row.get("source_ref", ""),
                note=row.get("note", ""),
            )
        )
    return occurrences


def load_ratifications(path: Path) -> List[Ratification]:
    return [
        Ratification(
            record_id=row["record_id"],
            decision=row["decision"],
            operator=row["operator"],
            ratified_at=row["ratified_at"],
            note=row.get("note", ""),
        )
        for row in read_csv_dicts(path)
    ]


def load_corrections(path: Path) -> List[CorrectionEvent]:
    events: List[CorrectionEvent] = []
    for row in read_csv_dicts(path):
        events.append(
            CorrectionEvent(
                event_id=row["event_id"],
                event_type=row["event_type"],
                event_at=parse_dt(row.get("event_at")),
                received_at=parse_dt(row.get("received_at")),
                operator=row.get("operator", ""),
                store_id=row["store_id"],
                batch_id=row["batch_id"],
                definition_id=row["definition_id"],
                short_name=row["short_name"],
                target_occurrence_id=row.get("target_occurrence_id", ""),
                record_id=row.get("record_id", ""),
                occurrence_id=row.get("occurrence_id", ""),
                occurred_at=parse_dt(row.get("occurred_at")),
                value=row.get("value", "").strip(),
                unit=row.get("unit", ""),
                reason=row.get("reason", ""),
            )
        )
    return sorted(events, key=lambda event: (event.event_at or datetime.min, event.event_id))


def apply_ratifications(ledger: Ledger, ratifications: Sequence[Ratification]) -> None:
    for ratification in ratifications:
        if ratification.record_id in ledger.occurrences:
            ledger.ratify(
                ratification.record_id,
                decision=ratification.decision,
                operator=ratification.operator,
                ratified_at=ratification.ratified_at,
                note=ratification.note,
            )


def apply_corrections(
    ledger: Ledger,
    events: Sequence[CorrectionEvent],
    ratifications: Sequence[Ratification],
) -> None:
    for event in events:
        ledger.add_event(event)
        if event.event_type == "WITHDRAW":
            ledger.withdraw(event)
        elif event.event_type == "LATE_SUPPLEMENT":
            occurrence = Occurrence(
                record_id=event.record_id,
                occurrence_id=event.occurrence_id,
                store_id=event.store_id,
                batch_id=event.batch_id,
                definition_id=event.definition_id,
                short_name=event.short_name,
                value_text=event.value,
                unit=event.unit,
                occurred_at=event.occurred_at,
                received_at=event.received_at,
                record_kind="LATE_SUPPLEMENT",
                source_ref=event.event_id,
                note=event.reason,
            )
            ledger.add(occurrence)
            apply_ratifications(ledger, [r for r in ratifications if r.record_id == occurrence.record_id])


# ---------------------------------------------------------------------------
# 场景装配与自检预言
# ---------------------------------------------------------------------------


def _check(checks: List[CheckResult], check_id: str, requirement: str, condition: bool, detail: str) -> None:
    checks.append(CheckResult(check_id, requirement, bool(condition), detail))


def scenario_checks(bundle: ScenarioBundle) -> List[CheckResult]:
    checks: List[CheckResult] = []
    rules = bundle.rules
    pub_wide = bundle.wides["q1_published"]
    wd_wide = bundle.wides["q1_withdrawn"]
    corr_wide = bundle.wides["q1_corrected"]
    q2_wide = bundle.wides["q2_published"]
    cross_wide = bundle.wides["cross"]
    pub_ledger = bundle.ledgers["PUBLISHED-Q1"]
    corr_ledger = bundle.ledgers["CORRECTED-Q1"]

    t1 = ("ST01", "B2026Q1-001", "MW-MM-Q1")
    pub_cell = pub_wide.get(*t1)
    wd_cell = wd_wide.get(*t1)
    corr_cell = corr_wide.get(*t1)

    # GSB-01 既有 transpose 口径保持不变
    try:
        import rows
        import rows.operations

        transpose_ok = rows.transpose is rows.operations.transpose
        from collections import OrderedDict

        table = rows.Table(
            fields=OrderedDict([("key", rows.fields.TextField), ("v", rows.fields.TextField)])
        )
        table.append({"key": "a", "v": "value_a"})
        table.append({"key": "b", "v": "value_b"})
        transposed = rows.transpose(table, fields_column="key")
        transpose_ok = (
            transpose_ok
            and transposed.field_names == ["a", "b"]
            and transposed[0].a == "value_a"
            and transposed[0].b == "value_b"
        )
        _check(
            checks, "GSB-01-TRANSPOSE-UNCHANGED",
            "未开新口径时 rows.transpose 保持库内原行为",
            transpose_ok,
            "rows.transpose 仍指向 rows.operations.transpose 且功能正常",
        )
    except Exception as exc:  # pragma: no cover - 环境缺 rows 时才会发生
        _check(checks, "GSB-01-TRANSPOSE-UNCHANGED", "rows.transpose 保持", False, "异常: {!r}".format(exc))

    # GSB-02 规则把同名短名拆成版本列
    h_v1 = rules.header(bundle.definitions["MW-MM-Q1"], "value")
    h_v2 = rules.header(bundle.definitions["MW-PCT-Q2"], "value")
    _check(
        checks, "GSB-02-VERSIONED-COLUMNS",
        "保存的规则为同名磨耗生成 mm·v1 与 %·v2 两组独立列",
        h_v1 == "磨耗[mm·v1]数值" and h_v2 == "磨耗[%·v2]数值" and h_v1 != h_v2
        and h_v1 in cross_wide.fieldnames and h_v2 in cross_wide.fieldnames,
        "列头: {!r} / {!r}".format(h_v1, h_v2),
    )

    # GSB-03 原发布稿第一批现行值 = 第二次 12.5mm
    _check(
        checks, "GSB-03-PUBLISHED-FOCUS-VALUE",
        "撤回前第一批磨耗历史宽表显示第二次有值 12.5mm",
        pub_cell.state == VALUE and pub_cell.raw_value == "12.5"
        and pub_cell.unit_display == "mm"
        and pub_cell.current_record_id == "REC-Q1-0002"
        and pub_cell.current_occurrence_id == "OCC-2026Q1-B001-MW-02"
        and pub_cell.provenance == "OCC-2026Q1-B001-MW-02",
        "state={} value={!r} provenance={}".format(pub_cell.state, pub_cell.raw_value, pub_cell.provenance),
    )

    # GSB-04 原发布稿可还原恰好两条原材料
    pub_focus = pub_ledger.by_key(*t1)
    pub_ids = sorted(o.record_id for o in pub_focus)
    pub_values = {o.record_id: o.value_text for o in pub_focus}
    _check(
        checks, "GSB-04-PUBLISHED-RESTORE-TWO-ROWS",
        "原发布稿仍可还原第一批磨耗的两条原材料（第一次空、第二次值）",
        pub_ids == ["REC-Q1-0001", "REC-Q1-0002"]
        and pub_values["REC-Q1-0001"] == "" and pub_values["REC-Q1-0002"] == "12.5",
        "records={} values={}".format(pub_ids, pub_values),
    )

    # GSB-05 撤回后显示明确空并指回第一次
    _check(
        checks, "GSB-05-WITHDRAWN-EMPTY-POINTS-FIRST",
        "撤回第二次显示后宽格为明确空，凭据指回第一次空值记录",
        wd_cell.state == EXPLICIT_EMPTY and wd_cell.wide_value == ""
        and wd_cell.current_record_id == "REC-Q1-0001"
        and wd_cell.provenance == "record:REC-Q1-0001"
        and wd_cell.current_occurrence_id == "",
        "state={} wide_value={!r} provenance={}".format(wd_cell.state, wd_cell.wide_value, wd_cell.provenance),
    )

    # GSB-06 只撤走确有发生号的那一次
    withdrawn_ids = sorted(o.record_id for o in wd_ledger_occurrences(wd_wide, t1) if o.withdrawn)
    event = next(e for e in bundle.corrections if e.event_id == "CORR-20260519-W01")
    target_occ = pub_ledger.occurrences["REC-Q1-0002"]
    _check(
        checks, "GSB-06-WITHDRAW-ONLY-NUMBERED-OCCURRENCE",
        "更正只撤走撤回事件按发生号指定的那一次，第一次无发生号空行不动",
        withdrawn_ids == ["REC-Q1-0002"]
        and event.target_occurrence_id == "OCC-2026Q1-B001-MW-02"
        and target_occ.occurrence_id == "OCC-2026Q1-B001-MW-02"
        and pub_ledger.occurrences["REC-Q1-0001"].occurrence_id == ""
        and corr_ledger.occurrences["REC-Q1-0001"].withdrawn is False,
        "withdrawn={} target={}".format(withdrawn_ids, event.target_occurrence_id),
    )

    # GSB-07 更正稿：晚到记录按原发生时间排序，第一次空仍为现行
    corr_ids = sorted(o.record_id for o in corr_ledger.by_key(*t1))
    late = corr_ledger.occurrences.get("REC-Q1-9001")
    first = corr_ledger.occurrences["REC-Q1-0001"]
    _check(
        checks, "GSB-07-CORRECTED-TIME-ORDER",
        "晚到旧值原时间设在第一次空之前；现行按原发生时间取未撤回最后项，依旧显示空",
        corr_ids == ["REC-Q1-0001", "REC-Q1-0002", "REC-Q1-9001"]
        and late is not None and late.value_text == "8.7" and late.unit == "mm"
        and late.occurred_at == datetime(2026, 1, 5, 8, 30)
        and first.occurred_at == datetime(2026, 1, 10, 9, 0)
        and late.received_at == datetime(2026, 5, 20, 14, 0)
        and corr_cell.state == EXPLICIT_EMPTY
        and corr_cell.current_record_id == "REC-Q1-0001"
        and corr_cell.raw_value == "",
        "candidates={} winner={} state={}".format(corr_ids, corr_cell.current_record_id, corr_cell.state),
    )

    # GSB-08 原发布稿不被更正污染
    _check(
        checks, "GSB-08-PUBLISHED-IMMUTABLE",
        "分别查询原发布稿与更正稿：发布稿保持两条原材料与 12.5 现行值",
        pub_wide.get(*t1).state == VALUE
        and "REC-Q1-9001" not in pub_ledger.occurrences
        and all(not o.withdrawn for o in pub_ledger.by_key(*t1))
        and len(pub_ledger.by_key(*t1)) == 2,
        "published focus count={}".format(len(pub_ledger.by_key(*t1))),
    )

    # GSB-09 晚到记录归正确旧定义，不进 Q2 百分数列
    q2_mw = q2_wide.get("ST01", "B2026Q2-001", "MW-PCT-Q2")
    _check(
        checks, "GSB-09-LATE-TO-OLD-DEFINITION",
        "晚到补单携带定义版本 MW-MM-Q1 与原出现 ID，归第一季毫米定义",
        late.definition_id == "MW-MM-Q1"
        and late.occurrence_id == "OCC-2026Q1-B001-MW-L00"
        and late.record_kind == "LATE_SUPPLEMENT"
        and "REC-Q1-9001" not in bundle.ledgers["PUBLISHED-Q2"].occurrences
        and q2_mw.raw_value == "3.2" and q2_mw.unit_display == "%",
        "late def={} occ={}; q2 cell={}".format(late.definition_id, late.occurrence_id, q2_mw.raw_value),
    )

    # GSB-10 Q2 四种状态可区分（含部分门店适用）
    q2_cases = {
        ("ST01", "B2026Q2-001", "MW-PCT-Q2"): (VALUE, "3.2"),
        ("ST02", "B2026Q2-001", "MW-PCT-Q2"): (APPLICABLE_NO_ROW, "未报送"),
        ("ST01", "B2026Q2-002", "MW-PCT-Q2"): (EXPLICIT_EMPTY, ""),
        ("ST03", "B2026Q2-001", "MW-PCT-Q2"): (NOT_APPLICABLE, "不适用"),
    }
    q2_ok = True
    q2_detail = []
    for key, (state, wide_token) in q2_cases.items():
        cell = q2_wide.get(*key)
        ok = cell.state == state and cell.wide_value == wide_token
        q2_ok = q2_ok and ok
        q2_detail.append("{}:{}({!r}/{})".format(key[0], key[1], cell.state, cell.wide_value))
    _check(checks, "GSB-10-Q2-STATE-DISTINCTION", "Q2 磨耗：有值/适用未发/明确发空/不适用四态分明", q2_ok, "; ".join(q2_detail))

    # GSB-11 不跨季借值、不同列类型不串
    leak_checks = [
        cross_wide.get("ST03", "B2026Q2-001", "MW-PCT-Q2").state == NOT_APPLICABLE,
        cross_wide.get("ST01", "B2026Q1-001", "MW-PCT-Q2").state == NOT_APPLICABLE,
        cross_wide.get("ST01", "B2026Q2-001", "MW-MM-Q1").state == NOT_APPLICABLE,
        cross_wide.get("ST03", "B2026Q1-002", "MW-PCT-Q2").state == NOT_APPLICABLE,
    ]
    pct_header = rules.header(bundle.definitions["MW-PCT-Q2"], "value")
    mm_header = rules.header(bundle.definitions["MW-MM-Q1"], "value")
    pct_values = {row[pct_header] for row in cross_wide.rows}
    mm_values = {row[mm_header] for row in cross_wide.rows}
    leak_ok = all(leak_checks) and "12.5" not in pct_values and "8.7" not in pct_values and "3.2" in pct_values
    _check(
        checks, "GSB-11-NO-CROSS-SEASON-FILL",
        "Q2 部分门店适用不得借 Q1 补列值；mm 与 % 列互不串值",
        leak_ok,
        "pct列取值集合={}；mm列含12.5={}".format(sorted(pct_values), "12.5" in mm_values),
    )

    # GSB-12 单位不换算、不混用
    unit_ok = True
    unit_detail = []
    for occ in corr_ledger.occurrences.values():
        expected_unit = bundle.definitions[occ.definition_id].unit
        if occ.unit != expected_unit:
            unit_ok = False
            unit_detail.append("{}:{}!={}".format(occ.record_id, occ.unit, expected_unit))
    q2_ledger = bundle.ledgers["PUBLISHED-Q2"]
    for occ in q2_ledger.occurrences.values():
        if occ.unit != bundle.definitions[occ.definition_id].unit:
            unit_ok = False
            unit_detail.append("Q2 {}:{}".format(occ.record_id, occ.unit))
    _check(checks, "GSB-12-NO-UNIT-CONVERSION", "跨定义不换算单位，每条记录单位与其定义一致", unit_ok, ";".join(unit_detail) or "全部一致")

    # GSB-13 不依赖文件绝对顺序：逆序装载台账重建宽表一致
    reversed_ledger = Ledger(rules)
    for occ in reversed(list(pub_ledger.occurrences.values())):
        reversed_ledger.add(copy.deepcopy(occ))
    reversed_wide = build_wide_table(
        title="reversed", rules=rules, stores=bundle.stores,
        definitions=[bundle.definitions[did] for did in bundle.drafts["PUBLISHED-Q1"].definition_ids],
        applicability=bundle.applicability_q1, ledger=reversed_ledger,
    )
    order_ok = reversed_wide.rows == pub_wide.rows and reversed_wide.fieldnames == pub_wide.fieldnames
    _check(checks, "GSB-13-ORDER-INDEPENDENT", "打乱/逆序源行不影响批次定位与宽表结果", order_ok,
           "逆序重建行数={}，与正序一致={}".format(len(reversed_wide.rows), order_ok))

    # GSB-14 重复记录逐条追认、按 record_id 独立
    rat_ids = {r.record_id for r in bundle.ratifications}
    dup_ledger = Ledger(rules)
    dup_ledger.add(Occurrence(
        record_id="DUP-A", store_id="ST02", batch_id="B2026Q1-001",
        definition_id="MW-MM-Q1", short_name="磨耗", unit="mm", value_text="10.8",
        occurrence_id="OCC-DUP-A", occurred_at=datetime(2026, 1, 12, 10, 0)))
    dup_ledger.add(Occurrence(
        record_id="DUP-B", store_id="ST02", batch_id="B2026Q1-001",
        definition_id="MW-MM-Q1", short_name="磨耗", unit="mm", value_text="10.8",
        occurrence_id="OCC-DUP-B", occurred_at=datetime(2026, 1, 12, 10, 5)))
    dup_ledger.ratify("DUP-A", operator="厂检员-周敏", ratified_at="2026-01-13T09:20:00")
    per_record_ok = (
        dup_ledger.occurrences["DUP-A"].ratification == "ratified"
        and dup_ledger.occurrences["DUP-B"].ratification == "PENDING"
        and len(dup_ledger.ratifications) == 1
        and "REC-Q1-0003" in rat_ids and "REC-Q1-0004" in rat_ids
        and len(pub_ledger.by_key("ST02", "B2026Q1-001", "MW-MM-Q1")) == 2
    )
    _check(checks, "GSB-14-DUPLICATE-RATIFICATION", "重复记录保留两个身份并可逐条追认，互不影响", per_record_ok,
           "ST02 磨耗出现记录={}，追认日志含两条={}；逐条追认后 DUP-B 状态={}".format(
               [o.record_id for o in pub_ledger.by_key("ST02", "B2026Q1-001", "MW-MM-Q1")],
               {"REC-Q1-0003", "REC-Q1-0004"} <= rat_ids,
               dup_ledger.occurrences["DUP-B"].ratification))

    # GSB-15 现行值排序规则的合成反例（接收时间与发生时间错位）
    def _synthetic(late_occurred: datetime, empty_occurred: datetime) -> Optional[str]:
        ledger = Ledger(rules)
        ledger.add(Occurrence(
            record_id="SYN-LATE", store_id="S", batch_id="B", definition_id="MW-MM-Q1",
            short_name="磨耗", unit="mm", value_text="8.7",
            occurrence_id="SYN-L", occurred_at=late_occurred,
            received_at=datetime(2026, 5, 20, 14, 0), record_kind="LATE_SUPPLEMENT"))
        ledger.add(Occurrence(
            record_id="SYN-EMPTY", store_id="S", batch_id="B", definition_id="MW-MM-Q1",
            short_name="磨耗", unit="mm", value_text="",
            occurrence_id="SYN-E", occurred_at=empty_occurred,
            received_at=datetime(2026, 1, 10, 16, 20)))
        current = select_current(ledger.by_key("S", "B", "MW-MM-Q1"))
        return current.record_id if current else None

    # 夹具情形：晚到值原时间更早 -> 空值记录胜
    case_fixture = _synthetic(datetime(2026, 1, 5, 8, 30), datetime(2026, 1, 10, 9, 0))
    # 反例：晚到值原时间更晚 -> 晚到值胜（证明排序确实按 occurred_at 而非接收时间）
    case_reversed = _synthetic(datetime(2026, 1, 15, 8, 30), datetime(2026, 1, 10, 9, 0))
    _check(
        checks, "GSB-15-CURRENT-BY-OCCURRED-TIME",
        "现行值按原发生时间取最后未撤回项；晚到记录原时间在第一次空之前时仍显示空",
        case_fixture == "SYN-EMPTY" and case_reversed == "SYN-LATE",
        "早于空值时选中={}；晚于空值时选中={}".format(case_fixture, case_reversed),
    )

    # GSB-16 月报增量范围：只有一个宽格变更
    package = bundle.monthly_package
    patch_ok = (
        package["replay_full_season"] is False
        and package["affected_cell_count"] == 1
        and package["scope_keys"] == [list(t1)]
        and package["total_q1_wide_cells"] == len(pub_wide.resolutions) == 12
        and package["unchanged_cell_count"] == 11
        and package["affected_cells"][0]["before"]["value"] == "12.5"
        and package["affected_cells"][0]["before"]["provenance"] == "OCC-2026Q1-B001-MW-02"
        and package["affected_cells"][0]["after"]["state"] == EXPLICIT_EMPTY
        and package["affected_cells"][0]["after"]["provenance"] == "record:REC-Q1-0001"
        and {"CORR-20260519-W01", "SUPP-20260520-L01"} <= {
            row["ID"] for row in package["evidence"] if row["证据类型"] == "更正事件"
        }
    )
    _check(checks, "GSB-16-MONTHLY-INCREMENTAL-SCOPE",
           "月报不重放整季，仅更新受影响宽格与对应纵表凭据",
           patch_ok,
           "affected={}/{} scope={}".format(package["affected_cell_count"], package["total_q1_wide_cells"], package["scope_keys"]))

    # GSB-17 各稿状态可区分且核损台账覆盖
    pub_states = {r["状态码"] for r in bundle.reconciliations["q1_published"]}
    corr_states = {r["状态码"] for r in bundle.reconciliations["q1_corrected"]}
    q2_states = {r["状态码"] for r in bundle.reconciliations["q2_published"]}
    coverage_ok = (
        {VALUE, EXPLICIT_EMPTY, APPLICABLE_NO_ROW, NOT_APPLICABLE} <= q2_states
        and VALUE in pub_states
        and EXPLICIT_EMPTY in corr_states
        and any(row["撤回数"] == 1 for row in bundle.reconciliations["q1_corrected"])
    )
    _check(checks, "GSB-17-RECONCILIATION-STATES", "适用未发/明确发空/撤回/不适用在各稿核损表中仍可区分",
           coverage_ok, "Q2状态={} 更正稿状态={}".format(sorted(q2_states), sorted(corr_states)))

    # GSB-18 原始五字段纵表与发布稿复原多重集一致（含重复行）
    restored_pub = restore_source_long(pub_ledger, bundle.stores)
    raw_tuples = sorted(tuple(row[field] for field in SOURCE_LONG_FIELDS) for row in bundle.raw_long_q1)
    restored_tuples = sorted(tuple(row[field] for field in SOURCE_LONG_FIELDS) for row in restored_pub)
    _check(checks, "GSB-18-RAW-ROUNDTRIP-PUBLISHED", "按规则与台账可把原发布稿宽表材料复原为原纵表全部数据行",
           raw_tuples == restored_tuples and len(restored_pub) == 10,
           "raw={}行 restored={}行".format(len(raw_tuples), len(restored_tuples)))

    # GSB-19 更正稿复原包含三条焦点原材料（撤回行仍在，晚到行归旧定义）
    restored_corr = restore_source_long(corr_ledger, bundle.stores)
    focus_restored = [
        row for row in restored_corr
        if row["批号"] == "B2026Q1-001" and row["门店"] == "杭州湖滨店" and row["项目"] == "磨耗"
    ]
    focus_tuples = sorted((row["数值"], row["单位"]) for row in focus_restored)
    _check(
        checks, "GSB-19-CORRECTED-RESTORE-FOCUS",
        "更正稿可复原：两条原原材料 + 一条晚到旧值；撤回的 12.5 仍作为凭据行保留",
        len(focus_restored) == 3 and focus_tuples == [("", "mm"), ("12.5", "mm"), ("8.7", "mm")],
        "focus long rows={}".format(focus_tuples),
    )

    return checks


def wd_ledger_occurrences(wd_wide: WideTable, key: Tuple[str, str, str]) -> List[Occurrence]:
    cell = wd_wide.get(*key)
    return cell.candidates


# ---------------------------------------------------------------------------
# 场景装配
# ---------------------------------------------------------------------------


def assemble_scenario(data_dir: Path, rules: RuleBook) -> ScenarioBundle:
    data_dir = Path(data_dir)
    stores = load_stores(data_dir / "stores.csv")
    definitions = load_definitions(data_dir / "item_definitions.csv")
    appl_q1 = load_applicability(data_dir / "applicability_q1.csv")
    appl_q2 = load_applicability(data_dir / "applicability_q2.csv")
    corrections = load_corrections(data_dir / "corrections.csv")
    ratifications = load_ratifications(data_dir / "ratifications.csv")
    raw_q1 = read_csv_dicts(data_dir / "long_q1_raw.csv")
    raw_q2 = read_csv_dicts(data_dir / "long_q2_raw.csv")
    q1_occurrences = load_registry(data_dir / "occurrence_registry_q1.csv")
    q2_occurrences = load_registry(data_dir / "occurrence_registry_q2.csv")

    # 草稿一：第一季原发布稿（冻结发布时材料）
    pub_q1 = Ledger(rules)
    for occurrence in q1_occurrences:
        pub_q1.add(copy.deepcopy(occurrence))
    apply_ratifications(pub_q1, ratifications)

    # 草稿二：收到撤回、尚未收到晚到补单的瞬间（深拷贝，不污染发布稿）
    withdrawn_q1 = pub_q1.clone()
    apply_corrections(
        withdrawn_q1,
        [event for event in corrections if event.event_type == "WITHDRAW"],
        ratifications,
    )

    # 草稿三：第一季更正稿（撤回 + 晚到补单全部应用）
    corrected_q1 = pub_q1.clone()
    apply_corrections(corrected_q1, corrections, ratifications)

    # 第二季发布稿（新定义 %，独立材料）
    pub_q2 = Ledger(rules)
    for occurrence in q2_occurrences:
        pub_q2.add(copy.deepcopy(occurrence))
    apply_ratifications(pub_q2, ratifications)

    # 跨季版本分列宽表所用合并台账：更正后的 Q1 + Q2，身份不冲突
    cross_ledger = Ledger(rules)
    for occurrence in corrected_q1.occurrences.values():
        cross_ledger.add(copy.deepcopy(occurrence))
    for occurrence in pub_q2.occurrences.values():
        cross_ledger.add(copy.deepcopy(occurrence))

    q1_ids = rules.scope_definition_ids("2026Q1", appl_q1)
    q2_ids = rules.scope_definition_ids("2026Q2", appl_q2)
    q1_defs = [definitions[did] for did in q1_ids]
    q2_defs = [definitions[did] for did in q2_ids]
    all_defs = rules.ordered_definitions(definitions)

    wides = {
        "q1_published": build_wide_table(
            title="2026Q1 质检宽表·原发布稿 PUBLISHED-Q1-20260201",
            rules=rules, stores=stores, definitions=q1_defs,
            applicability=appl_q1, ledger=pub_q1,
        ),
        "q1_withdrawn": build_wide_table(
            title="2026Q1 质检宽表·撤回后瞬间 WITHDRAWN-Q1-20260519",
            rules=rules, stores=stores, definitions=q1_defs,
            applicability=appl_q1, ledger=withdrawn_q1,
        ),
        "q1_corrected": build_wide_table(
            title="2026Q1 质检宽表·更正稿 CORRECTED-Q1-20260520",
            rules=rules, stores=stores, definitions=q1_defs,
            applicability=appl_q1, ledger=corrected_q1,
        ),
        "q2_published": build_wide_table(
            title="2026Q2 质检宽表·原发布稿 PUBLISHED-Q2-20260430",
            rules=rules, stores=stores, definitions=q2_defs,
            applicability=appl_q2, ledger=pub_q2,
        ),
        "cross": build_wide_table(
            title="跨季同名短名版本分列宽表（磨耗 mm·v1 与 %·v2 独立列组）",
            rules=rules, stores=stores, definitions=all_defs,
            applicability=appl_q1 + appl_q2, ledger=cross_ledger,
        ),
    }

    reconciliations = {
        "q1_published": reconciliation_rows(wides["q1_published"], rules),
        "q1_withdrawn": reconciliation_rows(wides["q1_withdrawn"], rules),
        "q1_corrected": reconciliation_rows(wides["q1_corrected"], rules),
        "q2_published": reconciliation_rows(wides["q2_published"], rules),
        "cross": reconciliation_rows(wides["cross"], rules),
    }

    generated_at = datetime.now().replace(microsecond=0).isoformat()
    monthly_package = build_monthly_package(
        package_id="MONTHLY-GSB1109-202605",
        before_draft_id="PUBLISHED-Q1-20260201",
        after_draft_id="CORRECTED-Q1-20260520",
        before_wide=wides["q1_published"],
        after_wide=wides["q1_corrected"],
        before_ledger=pub_q1,
        after_ledger=corrected_q1,
        events=corrections,
        generated_at=generated_at,
    )

    drafts = {
        "PUBLISHED-Q1": DraftInfo(
            draft_id="PUBLISHED-Q1-20260201", label="第一季原发布稿", season="2026Q1",
            published_at="2026-02-01T18:00:00", ledger_key="PUBLISHED-Q1",
            applicability=appl_q1, definition_ids=q1_ids,
            description="冻结发布时两条第一批磨耗原材料与全部 Q1 记录",
        ),
        "WITHDRAWN-Q1": DraftInfo(
            draft_id="WITHDRAWN-Q1-20260519", label="第一季撤回后瞬间稿", season="2026Q1",
            published_at="2026-05-19T10:00:00", ledger_key="WITHDRAWN-Q1",
            applicability=appl_q1, definition_ids=q1_ids,
            description="应用 CORR-20260519-W01 撤回 OCC-...-02 后、晚到补单到达前",
        ),
        "CORRECTED-Q1": DraftInfo(
            draft_id="CORRECTED-Q1-20260520", label="第一季更正稿", season="2026Q1",
            published_at="2026-05-20T16:00:00", ledger_key="CORRECTED-Q1",
            applicability=appl_q1, definition_ids=q1_ids,
            description="叠加撤回与晚到补单 SUPP-20260520-L01 后的更正稿",
        ),
        "PUBLISHED-Q2": DraftInfo(
            draft_id="PUBLISHED-Q2-20260430", label="第二季原发布稿", season="2026Q2",
            published_at="2026-04-30T18:00:00", ledger_key="PUBLISHED-Q2",
            applicability=appl_q2, definition_ids=q2_ids,
            description="第二季磨耗百分数新定义，仅部分门店适用",
        ),
    }
    ledgers = {
        "PUBLISHED-Q1": pub_q1,
        "WITHDRAWN-Q1": withdrawn_q1,
        "CORRECTED-Q1": corrected_q1,
        "PUBLISHED-Q2": pub_q2,
        "CROSS": cross_ledger,
    }

    bundle = ScenarioBundle(
        data_dir=data_dir, rules=rules, stores=stores, definitions=definitions,
        applicability_q1=appl_q1, applicability_q2=appl_q2, corrections=corrections,
        ratifications=ratifications, raw_long_q1=raw_q1, raw_long_q2=raw_q2,
        ledgers=ledgers, drafts=drafts, wides=wides,
        reconciliations=reconciliations, monthly_package=monthly_package,
        narrative_queries={},
    )
    bundle.narrative_queries = build_narrative_queries(bundle)
    bundle.checks = scenario_checks(bundle)
    return bundle


# ---------------------------------------------------------------------------
# 叙述性查询答案（任务书要求的几次查询）
# ---------------------------------------------------------------------------


def _cell_dict(wide: WideTable, key: Tuple[str, str, str]) -> Dict[str, Any]:
    return wide.get(*key).to_dict()


def build_narrative_queries(bundle: ScenarioBundle) -> Dict[str, Any]:
    t1 = ("ST01", "B2026Q1-001", "MW-MM-Q1")
    pub = bundle.wides["q1_published"].get(*t1)
    wd = bundle.wides["q1_withdrawn"].get(*t1)
    corr = bundle.wides["q1_corrected"].get(*t1)
    corr_ledger = bundle.ledgers["CORRECTED-Q1"]

    timeline = []
    for occurrence in sorted(corr_ledger.by_key(*t1), key=occurrence_order_key):
        timeline.append(
            {
                "record_id": occurrence.record_id,
                "occurrence_id": occurrence.occurrence_id,
                "original_occurred_at": iso_dt(occurrence.occurred_at),
                "received_at": iso_dt(occurrence.received_at),
                "value": occurrence.value_text,
                "unit": occurrence.unit,
                "kind": occurrence.record_kind,
                "withdrawn": occurrence.withdrawn,
                "withdrawn_event": occurrence.withdrawn_by_event,
                "in_current_selection": (
                    not occurrence.withdrawn
                    and corr.current_record_id == occurrence.record_id
                ),
            }
        )

    q2_matrix = {}
    for key in [
        ("ST01", "B2026Q2-001", "MW-PCT-Q2"),
        ("ST02", "B2026Q2-001", "MW-PCT-Q2"),
        ("ST01", "B2026Q2-002", "MW-PCT-Q2"),
        ("ST03", "B2026Q2-001", "MW-PCT-Q2"),
    ]:
        cell = bundle.wides["q2_published"].get(*key)
        q2_matrix["{}|{}|{}".format(*key)] = cell.to_dict()

    return {
        "title": "GSB1109 质检宽表历史查询与复原结论",
        "rule_version": bundle.rules.version,
        "queries": [
            {
                "id": "Q1-撤回前查第一批历史宽表",
                "draft": "PUBLISHED-Q1-20260201（原发布稿）",
                "question": "落为宽表后查询第一批 B2026Q1-001 的磨耗历史宽表，撤回前结果是什么？",
                "answer": "宽格仍有数：现行值 12.5 mm，凭据为第二次出现 OCC-2026Q1-B001-MW-02（REC-Q1-0002）。",
                "cell": pub.to_dict(),
            },
            {
                "id": "Q2-撤回后查第一批历史宽表",
                "draft": "WITHDRAWN-Q1-20260519（撤回后瞬间）",
                "question": "撤回第二次显示后再查第一批历史宽表，结果如何？",
                "answer": "宽格显示明确的空（数值列空，状态=明确发空），凭据指回第一次空值记录 REC-Q1-0001（该次无正式发生号）。",
                "cell": wd.to_dict(),
            },
            {
                "id": "Q3-原发布稿复原原材料",
                "draft": "PUBLISHED-Q1-20260201",
                "question": "分别查询原发布稿：能还原几条原材料？",
                "answer": "仍可还原两条原材料：REC-Q1-0001 第一次数值为空（明确发空），REC-Q1-0002 第二次 12.5 mm（有发生号）。",
                "restored_focus_rows": [
                    row
                    for row in restore_source_long(bundle.ledgers["PUBLISHED-Q1"], bundle.stores)
                    if row["门店"] == "杭州湖滨店"
                    and row["批号"] == "B2026Q1-001"
                    and row["项目"] == "磨耗"
                ],
            },
            {
                "id": "Q4-更正稿撤回与晚到旧值",
                "draft": "CORRECTED-Q1-20260520（更正稿）",
                "question": "切换到第二季同名项目后收到 Q1 现行值撤回与一条认定属于 Q1 的晚到旧值；更正稿如何处理？",
                "answer": (
                    "撤回只作用于确有发生号的 OCC-2026Q1-B001-MW-02（REC-Q1-0002）；"
                    "晚到补单 REC-Q1-9001 携带定义版本 MW-MM-Q1 与原出现 ID OCC-2026Q1-B001-MW-L00，"
                    "归回第一季毫米定义，不进入第二季磨耗百分数列。现行值按原发生时间取尚未撤回的最后一项："
                    "晚到记录原时间 2026-01-05 早于第一次空值 2026-01-10，故选中的仍是第一次空值，宽格依旧显示明确空。"
                ),
                "cell": corr.to_dict(),
                "timeline_by_occurred_at": timeline,
            },
            {
                "id": "Q5-第二季同名项部分门店适用",
                "draft": "PUBLISHED-Q2-20260430",
                "question": "第二季磨耗（%）只在部分门店适用，列值如何呈现且不借第一季？",
                "answer": "杭州 ST01/B2026Q2-001 为 3.2%；宁波 ST02/B2026Q2-001 适用但未报送（未报送）；杭州 ST01/B2026Q2-002 明确发空；温州 ST03/B2026Q2-001 不适用（不适用），不借 Q1 的 9.6mm 等任何值。",
                "state_matrix": q2_matrix,
            },
            {
                "id": "Q6-月报增量更新范围",
                "draft": "MONTHLY-GSB1109-202605",
                "question": "月报端是否因撤回一批而重放整季纵表？更新范围是什么？",
                "answer": "不重放整季；仅 1 个宽格（ST01/B2026Q1-001/MW-MM-Q1）由 12.5mm 有值更正为明确空并改指 REC-Q1-0001，附带撤回事件、两次原始出现与晚到补单凭据；其余 11 个 Q1 宽格不变。",
                "package_summary": {
                    "affected_cell_count": bundle.monthly_package["affected_cell_count"],
                    "total_q1_wide_cells": bundle.monthly_package["total_q1_wide_cells"],
                    "scope_keys": bundle.monthly_package["scope_keys"],
                    "replay_full_season": bundle.monthly_package["replay_full_season"],
                },
            },
        ],
    }


# ---------------------------------------------------------------------------
# 流水线：写出整套交付物
# ---------------------------------------------------------------------------

ARTIFACT_SUBDIRS = ("wide", "audit", "restore", "reconcile", "monthly", "queries", "rules", "source_materials")


def run_pipeline(data_dir: Path, rules_path: Path, out_dir: Path) -> ScenarioBundle:
    data_dir = Path(data_dir)
    rules_path = Path(rules_path)
    out_dir = Path(out_dir)
    for subdir in ARTIFACT_SUBDIRS:
        (out_dir / subdir).mkdir(parents=True, exist_ok=True)

    rules = load_rules(rules_path)
    bundle = assemble_scenario(data_dir, rules)

    wide_files = {
        "q1_published": ("wide/wide_q1_published", True),
        "q1_withdrawn": ("wide/wide_q1_withdrawn", True),
        "q1_corrected": ("wide/wide_q1_corrected", True),
        "q2_published": ("wide/wide_q2_published", True),
        "cross": ("wide/wide_cross_season_version_split", True),
    }
    for key, (relative, _) in wide_files.items():
        wide = bundle.wides[key]
        wide.write_csv(out_dir / (relative + "_extended.csv"), audit=True)
        wide.write_csv(out_dir / (relative + "_pairs.csv"), audit=False)

    # 在交付包根目录放置以业务命名的“交给报表的一份宽表”直读副本（数值+单位对）
    report_copies = {
        "wide/wide_q1_published_pairs.csv": "报表宽表_Q1原发布稿.csv",
        "wide/wide_q1_withdrawn_pairs.csv": "报表宽表_Q1撤回后瞬间.csv",
        "wide/wide_q1_corrected_pairs.csv": "报表宽表_Q1更正稿.csv",
        "wide/wide_q2_published_pairs.csv": "报表宽表_Q2.csv",
        "wide/wide_cross_season_version_split_pairs.csv": "报表宽表_跨季版本分列.csv",
    }
    for source_relative, target_name in report_copies.items():
        shutil.copy2(out_dir / source_relative, out_dir / target_name)

    audit_names = {
        "q1_published": "audit/cell_audit_q1_published.csv",
        "q1_withdrawn": "audit/cell_audit_q1_withdrawn.csv",
        "q1_corrected": "audit/cell_audit_q1_corrected.csv",
        "q2_published": "audit/cell_audit_q2_published.csv",
        "cross": "audit/cell_audit_cross.csv",
    }
    audit_fields = [
        "门店编号", "门店", "批号", "定义ID", "项目短名", "宽格状态", "状态码", "宽格数值",
        "现行原始值", "单位", "现行凭据", "现行记录ID", "现行发生号", "原始出现数", "有效出现数",
        "撤回数", "明确空值出现数", "晚到补单数", "说明",
    ]
    for key, relative in audit_names.items():
        write_csv_dicts(out_dir / relative, bundle.reconciliations[key], audit_fields)

    restore_specs = [
        ("PUBLISHED-Q1", "restore/restored_q1_published_source_shape.csv", True),
        ("PUBLISHED-Q1", "restore/restored_q1_published_evidence.csv", False),
        ("WITHDRAWN-Q1", "restore/restored_q1_withdrawn_evidence.csv", False),
        ("CORRECTED-Q1", "restore/restored_q1_corrected_source_shape.csv", True),
        ("CORRECTED-Q1", "restore/restored_q1_corrected_evidence.csv", False),
        ("PUBLISHED-Q2", "restore/restored_q2_published_source_shape.csv", True),
        ("PUBLISHED-Q2", "restore/restored_q2_published_evidence.csv", False),
    ]
    evidence_fields = [
        "门店编号", "门店", "批号", "项目", "定义ID", "单位", "数值", "是否明确空值", "记录ID",
        "发生号", "原发生时间", "接收时间", "记录性质", "记录状态", "撤回事件", "追认状态",
        "追认人", "追认时间", "备注",
    ]
    for ledger_key, relative, source_shape in restore_specs:
        ledger = bundle.ledgers[ledger_key]
        if source_shape:
            write_csv_dicts(
                out_dir / relative,
                restore_source_long(ledger, bundle.stores),
                SOURCE_LONG_FIELDS,
            )
        else:
            write_csv_dicts(
                out_dir / relative,
                restore_evidence_long(ledger, bundle.stores, bundle.definitions),
                evidence_fields,
            )

    reconcile_fields = audit_fields
    for key, relative in {
        "q1_published": "reconcile/reconciliation_q1_published.csv",
        "q1_withdrawn": "reconcile/reconciliation_q1_withdrawn.csv",
        "q1_corrected": "reconcile/reconciliation_q1_corrected.csv",
        "q2_published": "reconcile/reconciliation_q2_published.csv",
        "cross": "reconcile/reconciliation_cross.csv",
    }.items():
        write_csv_dicts(out_dir / relative, bundle.reconciliations[key], reconcile_fields)

    package = bundle.monthly_package
    with open(out_dir / "monthly/monthly_correction_package.json", "w", encoding="utf-8") as handle:
        json.dump(package, handle, ensure_ascii=False, indent=2)
    patch_fields = [
        "包ID", "门店编号", "门店", "批号", "定义ID", "项目列组", "变更类型",
        "发布稿状态", "发布稿数值", "发布稿单位", "发布稿凭据",
        "更正稿状态", "更正稿数值", "更正稿宽格显示", "更正稿单位", "更正稿凭据", "关联事件",
    ]
    write_csv_dicts(out_dir / "monthly/monthly_cell_patch.csv", monthly_patch_rows(package), patch_fields)
    evidence_fields_pkg = ["证据类型", "ID", "门店编号", "批号", "定义ID", "角色", "发生时间", "接收时间", "数值", "单位", "状态", "说明"]
    write_csv_dicts(out_dir / "monthly/monthly_evidence.csv", package["evidence"], evidence_fields_pkg)

    with open(out_dir / "queries/narrative_queries.json", "w", encoding="utf-8") as handle:
        json.dump(bundle.narrative_queries, handle, ensure_ascii=False, indent=2)

    # 规则与来源材料随交付包留存，保证“宽表 + 足够复原的来源材料”自包含
    shutil.copy2(rules_path, out_dir / "rules" / rules_path.name)
    for csv_path in sorted(data_dir.glob("*.csv")):
        shutil.copy2(csv_path, out_dir / "source_materials" / csv_path.name)

    # 交付宽表与台账的落盘后复核：按规则解码更正稿宽表并与凭据台账核对
    artifact_checks: List[CheckResult] = []
    mismatches = verify_wide_csv_against_ledger(
        wide_csv_path=out_dir / "wide/wide_q1_corrected_extended.csv",
        rules=rules, definitions=bundle.definitions,
        ledger=bundle.ledgers["CORRECTED-Q1"],
        applicability=bundle.applicability_q1, stores=bundle.stores,
    )
    artifact_checks.append(
        CheckResult(
            "GSB-20-WIDE-CSV-ROUNDTRIP",
            "落盘宽表可按保存规则解码并与凭据台账逐格核对一致",
            not mismatches,
            "mismatches={}".format(mismatches[:5]),
        )
    )
    required_files = [
        "wide/wide_q1_published_pairs.csv",
        "wide/wide_q1_corrected_extended.csv",
        "wide/wide_q2_published_pairs.csv",
        "wide/wide_cross_season_version_split_pairs.csv",
        "restore/restored_q1_published_source_shape.csv",
        "restore/restored_q1_corrected_source_shape.csv",
        "monthly/monthly_correction_package.json",
        "queries/narrative_queries.json",
        "rules/gsb_pivot_rules.json",
    ]
    missing = [relative for relative in required_files if not (out_dir / relative).exists()]
    artifact_checks.append(
        CheckResult(
            "GSB-21-DELIVERABLE-FILES",
            "报表宽表、复原材料、月报包、规则与查询答案均已落盘",
            not missing,
            "missing={}".format(missing),
        )
    )

    all_checks = list(bundle.checks) + artifact_checks
    report = {
        "scenario": "GSB1109-PERSONAL-59445 质检纵转宽（版本口径/草稿/撤回/晚到/增量月报）",
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "rules_version": rules.version,
        "total_checks": len(all_checks),
        "passed_checks": sum(1 for check in all_checks if check.passed),
        "failed_checks": sum(1 for check in all_checks if not check.passed),
        "all_passed": all(check.passed for check in all_checks),
        "checks": [check.to_dict() for check in all_checks],
    }
    with open(out_dir / "verification_report.json", "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)

    # 交付包说明
    _write_delivery_readme(out_dir, bundle, report)

    # 清单（最后写，包含全部产物哈希；manifest 自身不计入）
    manifest_files = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            manifest_files.append(
                {"path": str(path.relative_to(out_dir)), "bytes": path.stat().st_size, "sha256": sha256_file(path)}
            )
    manifest = {
        "bundle": "GSB1109 宽表交付包",
        "generated_at": report["generated_at"],
        "rules_version": rules.version,
        "file_count": len(manifest_files),
        "files": manifest_files,
    }
    with open(out_dir / "manifest.json", "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)

    bundle.checks = all_checks
    return bundle


def _write_delivery_readme(out_dir: Path, bundle: ScenarioBundle, report: Dict[str, Any]) -> None:
    content = f"""# GSB1109 质检宽表交付包

本目录由 `rows.qc_pivot` 按 `rules/gsb_pivot_rules.json` 的保存规则一键生成，
包含交给报表的宽表与足以复原原纵表、核清损失、执行月报增量更新的全部来源材料。

## 自检结果

- 检查项：{report['total_checks']}，通过：{report['passed_checks']}，失败：{report['failed_checks']}
- 全部通过：{report['all_passed']}
- 明细见 `verification_report.json`；复跑：`.venv/bin/python scripts/gsb_qc_scenario.py build`

## 目录索引

- 根目录 `报表宽表_*.csv`：直接交给报表的宽表副本（每个项目一对数值+单位列，
  非有值状态用 `未报送`/`不适用` 标记，明确发空留空并由状态/凭据列佐证）。
- `wide/`：宽表全量版本。`*_pairs.csv` 是交给报表的“每个项目一对数值+单位列”版本；
  `*_extended.csv` 额外带 `状态/凭据` 列，区分 有值/明确发空/适用未发/不适用。
  - `wide_q1_published_*`：第一季原发布稿（第一批磨耗现行 12.5mm）
  - `wide_q1_withdrawn_*`：撤回第二次发生号后的瞬间（明确空，指回 REC-Q1-0001）
  - `wide_q1_corrected_*`：更正稿（叠加撤回与晚到 8.7mm；现行仍为第一次空）
  - `wide_q2_published_*`：第二季（磨耗 %·v2，仅部分门店适用）
  - `wide_cross_season_version_split_*`：跨季同名短名版本分列总宽表
- `audit/`：每个宽格的状态、现行凭据、候选/撤回/空值/晚到计数（核损台账）
- `restore/`：按规则+凭据台账复原的原纵表；`*_source_shape.csv` 为源五字段形状，
  `*_evidence.csv` 带记录 ID/发生号/原发生时间/追认与撤回状态
- `reconcile/`：各稿核清损失表
- `monthly/`：月报增量更正包（仅 1 个受影响宽格 + 对应凭据，不重放整季）
- `queries/narrative_queries.json`：任务书六组查询的结构化答案与时间线
- `rules/`：保存的转宽/复原规则；`source_materials/`：原始五字段纵表、
  项目定义、适用清单、发生台账、追认日志、更正事件

## 关键口径

1. `磨耗[mm·v1]`（MW-MM-Q1）与 `磨耗[%·v2]`（MW-PCT-Q2）是两个项目定义，
   列组独立、单位不换算、跨季不借值。
2. 现行值按原发生时间取未撤回最后一项，不按接收时间。
3. 撤回按发生号精确作用于一次出现；原发布稿与更正稿互不覆盖、可分别查询。
4. 身份用 record_id/occurrence_id/自然键，不依赖源行绝对顺序；重复记录逐条追认。
"""
    with open(out_dir / "README_交付包.md", "w", encoding="utf-8") as handle:
        handle.write(content)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_check_summary(bundle: ScenarioBundle) -> int:
    failed = [check for check in bundle.checks if not check.passed]
    for check in bundle.checks:
        marker = "PASS" if check.passed else "FAIL"
        print("[{}] {} - {}".format(marker, check.check_id, check.requirement))
        if not check.passed:
            print("       detail: {}".format(check.detail))
    print("\n{}/{} checks passed".format(
        len(bundle.checks) - len(failed), len(bundle.checks)
    ))
    return 1 if failed else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rows.qc_pivot",
        description="GSB1109 质检纵转宽：版本分列、草稿、撤回/晚到、复原与月报增量包",
    )
    subparsers = parser.add_subparsers(dest="command")

    build_parser = subparsers.add_parser("build", help="生成整套交付物并运行自检")
    build_parser.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    build_parser.add_argument("--rules", default=str(DEFAULT_RULES_PATH))
    build_parser.add_argument("--out", default=str(DEFAULT_OUT_DIR))

    query_parser = subparsers.add_parser("query", help="按草稿查询某个宽格")
    query_parser.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    query_parser.add_argument("--rules", default=str(DEFAULT_RULES_PATH))
    query_parser.add_argument("--draft", default="CORRECTED-Q1", choices=sorted(WIDE_DRAFT_KEYS))
    query_parser.add_argument("--store", default="ST01")
    query_parser.add_argument("--batch", default="B2026Q1-001")
    query_parser.add_argument("--definition", default="MW-MM-Q1")

    args = parser.parse_args(argv)
    command = args.command or "build"

    if command == "query":
        rules = load_rules(Path(args.rules))
        bundle = assemble_scenario(Path(args.data), rules)
        wide = bundle.wides[WIDE_DRAFT_KEYS[args.draft]]
        cell = wide.get(args.store, args.batch, args.definition)
        print(json.dumps(cell.to_dict(), ensure_ascii=False, indent=2))
        return 0

    bundle = run_pipeline(Path(args.data), Path(args.rules), Path(args.out))
    print("交付包已生成: {}".format(args.out))
    return _print_check_summary(bundle)


if __name__ == "__main__":
    sys.exit(main())
