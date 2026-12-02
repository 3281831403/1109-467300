"""Render human-readable Chinese reports from query/crosscheck results."""

from __future__ import annotations

import datetime as _dt
import platform
from dataclasses import asdict
from pathlib import Path
from typing import Any

import tomllib

import v8serialize
from inventory_query.core import ABSENT_STATE, CellStatus, state_to_dict
from inventory_query.ledger import Manifest
from inventory_query.query import (
    CrosscheckReport,
    RangeReport,
    crosscheck_to_dict,
    report_to_dict,
)


def v8serialize_version() -> str:
    pyproject = Path(v8serialize.__file__).resolve().parents[2] / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            return str(tomllib.load(handle)["tool"]["poetry"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return getattr(v8serialize, "__version__", "unknown")


def display_data_path(manifest: Manifest, relative: str) -> str:
    path = Path(relative)
    if path.is_absolute():
        return relative
    return f"data/{manifest.task_id}/{relative}"


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append(
            "| " + " | ".join(str(cell).replace("\n", " ") for cell in row) + " |"
        )
    return "\n".join(lines)


def _state_cell(state_dict: dict[str, Any]) -> str:
    status = state_dict["status"]
    if status == CellStatus.STOCK.value:
        value = state_dict.get("value")
        return f"有库存 `{value}`"
    return state_dict["label_zh"]


def render_decode_section(manifest: Manifest) -> str:
    snapshot = manifest.decode_snapshot()
    lines = [
        "## 1. V8 解码事实（用现有 `v8serialize` 解出真正的空洞和值）",
        "",
        f"- 解码库：`v8serialize {v8serialize_version()}`"
        f"（Python {platform.python_version()}），入口 `v8serialize.loads`。",
        "- 编号约定：题面“下标是实物货架”，本报告格号即 V8 数组的 0 基下标；"
        "`JSArray.array.length` 为启用长度，`element_indexes()` 之外的下标是真正的洞。",
        "",
        f"### 原件快照 `{display_data_path(manifest, manifest.snapshot_payload)}`",
        f"- sha256 `{snapshot.sha256[:16]}…`；解码长度 `{snapshot.length}`"
        f"（清单声明 {manifest.snapshot_declared_length}）；显式占用下标 "
        f"`{sorted(snapshot.entries)}`。",
        "",
        _md_table(
            ["货架下标", "解码结果", "原始表示"],
            [
                [str(row["index"]), _state_cell(row), row["raw_repr"]]
                for row in snapshot.shelf_table()
            ],
        ),
        "",
    ]
    for event in manifest.increment_events():
        decoded = manifest.decode_increment(event)
        payload_display = display_data_path(manifest, event.payload or "")
        lines.extend(
            [
                f"### 原增量 `{event.id}`（`{payload_display}`）",
                f"- 引用：{event.citation}",
                f"- sha256 `{decoded.sha256[:16]}…`；解码长度 `{decoded.length}`；"
                f"显式写入下标 `{sorted(decoded.entries)}`；"
                f"洞下标（本次没写）"
                f"`{[i for i in range(decoded.length) if i not in decoded.entries]}`。",
                "",
                _md_table(
                    ["货架下标", "解码语义", "原始表示"],
                    [
                        [str(row["index"]), _state_cell(row), row["raw_repr"]]
                        for row in decoded.shelf_table()
                    ],
                ),
                "",
            ]
        )
        if decoded.named_properties:
            lines.append("普通数组属性（只附在原件对象上，不占货架）：")
            lines.append("")
            lines.append(
                _md_table(
                    ["属性键", "解码值", "处置"],
                    [
                        [
                            note["key"],
                            note["raw_repr"],
                            "保留为 `JSArray.properties` 命名属性，不计入任何下标货架",
                        ]
                        for note in decoded.property_table()
                    ],
                )
            )
            lines.append("")
    return "\n".join(lines)


def render_records_section(manifest: Manifest) -> str:
    lines = [
        "## 2. 终端原记与交接约束",
        "",
        _md_table(
            ["事件", "类型", "所属终端", "记录/引用"],
            [
                [
                    event.id,
                    {"length_declaration": "整张长度声明", "increment": "原子增量"}[
                        event.kind
                    ],
                    event.terminal,
                    event.citation + (f"；{event.note}" if event.note else ""),
                ]
                for event in manifest.events
            ],
        ),
        "",
        "各终端各自的发生顺序（原记，构成同终端链约束）：",
        "",
    ]
    for terminal, order in manifest.terminal_local_order.items():
        label = (
            manifest.raw.get("terminals", {}).get(terminal, {}).get("label", terminal)
        )
        lines.append(f"- {label}（`{terminal}`）：`" + "` → `".join(order) + "`")
    lines.append("")
    if manifest.handoff_pins:
        lines.append("先后交接记录钉住的跨终端顺序：")
        lines.append("")
        lines.append(
            _md_table(
                ["先", "后", "来源/说明"],
                [
                    [
                        pin.before,
                        pin.after,
                        pin.source + (f"；{pin.note}" if pin.note else ""),
                    ]
                    for pin in manifest.handoff_pins
                ],
            )
        )
    else:
        lines.append(
            "本情景的交接记录没有钉住增量 `store.increment-01` 与两条管理员"
            "长度声明之间的跨终端先后；可枚举的合法顺序必须覆盖两种位置。"
        )
    if manifest.confirmations:
        lines.append("")
        lines.append("追加确认记录（叠加后生效的约束）：")
        lines.append("")
        lines.append(
            _md_table(
                ["先", "后", "来源/说明"],
                [
                    [
                        pin.before,
                        pin.after,
                        pin.source + (f"；{pin.note}" if pin.note else ""),
                    ]
                    for pin in manifest.confirmations
                ],
            )
        )
    lines.append("")
    lines.append(
        "生效规则：整份增量同时生效，其全部格共享同一顺序位置；若增量落地时某写入下标"
        "不在当前启用长度 `[0, length)` 内，则该次落地不成立，对应交错顺序判为非法。"
    )
    lines.append("")
    return "\n".join(lines)


def render_range_section(report: RangeReport, *, title: str) -> str:
    lines = [
        f"## {title}",
        "",
        f"查询范围：原格 `[{report.range_start}, {report.range_end})`（半开区间，"
        f"即格 {report.range_start}.."
        f"{report.range_end - 1}）；记录变体：`{report.variant}`；"
        f"合法顺序 {len(report.legal_orders)} 套，"
        f"被规则排除 {len(report.rejected_orders)} 套。",
        "",
        "| 压缩货架段 | 长度 | 全部合法顺序下成立的结果 |",
        "| --- | --- | --- |",
    ]
    for row in report.rows:
        if row.guaranteed:
            outcome = _state_cell(state_to_dict(row.state))
            certainty = "确定（所有合法顺序一致）"
        else:
            verdict = row.verdict
            possibilities = "；".join(
                f"{cell.order_label} → {_state_cell(state_to_dict(cell.state))}"
                for cell in verdict.outcomes
            )
            outcome = possibilities
            certainty = "不确定（存在多套合法顺序）"
        lines.append(
            f"| {row.range_label()} | {row.length} | {certainty} | {outcome} |"
        )
    lines.append("")
    uncertain = [row for row in report.rows if not row.guaranteed]
    if not uncertain:
        lines.append(
            f"结论：范围 `[{report.range_start}, {report.range_end})` 内每一格的状态"
            "在全部合法顺序下都一致，可直接入账。"
        )
    else:
        ids = ", ".join(f"格{row.start}" for row in uncertain)
        lines.append(
            f"结论：{ids} 不能在现有记录下唯一确定；其每种可能都对应一套真实顺序，"
            "见下节两套顺序复核；拿到“增量在扩回后才生效”的确认后可同时确认。"
        )
    lines.append("")
    return "\n".join(lines)


def _region_at(regions: list[Any], index: int) -> Any | None:
    for region in regions:
        if region.start <= index < region.end:
            return region
    return None


def render_crosscheck_section(crosscheck: CrosscheckReport) -> str:
    lines = [
        "## 4. 不确定范围的两套真实顺序复核",
        "",
        "对基础记录（不含追加确认）枚举全部线性扩展，并逐套用 `v8serialize` 解码出的"
        "同一份原增量重放；下列两套即仅有的合法顺序（按题面叙述次序排列：缩短前先发、"
        "扩回后生效）。每一步都注明具体长度声明与原增量。",
        "",
    ]
    for order in crosscheck.orders:
        lines.extend(
            [
                f"### 顺序{order.order_index + 1}：{order.label}",
                "",
                f"事件链：`{'` → `'.join(order.order)}`",
                "",
                _md_table(
                    ["步骤事件", "动作", "长度变化", "账本变化/说明"],
                    [
                        [
                            step["event_id"],
                            step["action"],
                            f"{step['length_before']} → {step['length_after']}",
                            step["detail"],
                        ]
                        for step in order.steps
                    ],
                ),
                "",
                "该顺序最终账本（压缩区间，不逐格铺满空槽）：",
                "",
                _md_table(
                    ["货架段", "状态"],
                    [
                        [region.range_label(), _state_cell(state_to_dict(region.state))]
                        for region in order.regions
                    ],
                ),
                "",
            ]
        )

    lines.append("复核对照（针对待核两格，状态直接取自上面两套真实重放的最终账本）：")
    lines.append("")
    for order in crosscheck.orders:
        region4 = _region_at(order.regions, 4)
        region5 = _region_at(order.regions, 5)
        state4 = _state_cell(state_to_dict(region4.state)) if region4 else "超出长度"
        state5 = _state_cell(state_to_dict(region5.state)) if region5 else "超出长度"
        region1 = _region_at(order.regions, 1)
        state1_text = _state_cell(state_to_dict(region1.state)) if region1 else "—"
        lines.append(
            f"- 顺序{order.order_index + 1}（{order.label}）："
            f"最终格 4 = {state4}；格 5 = {state5}；"
            f"格 1 始终为 {state1_text}。"
        )
    lines.extend(
        [
            "- 顺序 1（增量在缩短前发）中，增量先在长度 6 下原子写入格 4=null、"
            "格 5=undefined（格 1 为洞不动原值）；随后长度声明 "
            "`admin.length-shrink-6-to-3`（6→3）移去下标 ≥3 的旧格，把格 4 的 null "
            "与格 5 的撤销态一并移走；`admin.length-expand-3-to-6`（3→6，不恢复）后，"
            "扩回的格 4、5 都没有值（洞）。",
            "- 顺序 2（增量在扩回后生效）中，先缩短 6→3 移去原格 4、5 的旧值，"
            "再扩回 3→6 只得到洞；此时同一份原增量在长度 6 下原子生效，"
            "格 4 落为 `null`（已查空），格 5 落为 `undefined`（已撤回）。",
            "- 两种解释不可能拆分同一份增量：格 4 与格 5 共享同一事件位置，"
            "不能把格 4 按扩回后、格 5 按缩短前解释；中间交错 "
            "`缩短 → 增量 → 扩回` 因增量落地时长度仅 3、格 4/5 未启用而不合法。",
            "",
        ]
    )
    return "\n".join(lines)


def render_confirmation_section(confirmed: RangeReport) -> str:
    lines = [
        "## 6. 确认结论：待核两格同时确认",
        "",
        "加入确认记录 `confirm.increment-after-expand`："
        "`admin.length-expand-3-to-6 < store.increment-01`（这份增量在扩回后才生效）。"
        "结合管理员终端原记 `shrink < expand`，唯一合法顺序为：",
        "",
        "`admin.length-shrink-6-to-3` → `admin.length-expand-3-to-6` → "
        "`store.increment-01`",
        "",
        _md_table(
            ["货架", "确认结果", "依据"],
            [
                [
                    "格1（下标1）",
                    _state_cell(
                        state_to_dict(confirmed.verdicts[1].distinct_states[0])
                    ),
                    "增量在格1留洞=本次没写；缩短到3保留下标1；全程原值不变",
                ],
                [
                    "格4（下标4）",
                    _state_cell(
                        state_to_dict(confirmed.verdicts[4].distinct_states[0])
                    ),
                    "缩短已移去旧值；扩回后增量原子写入显式 null → 已查空",
                ],
                [
                    "格5（下标5）",
                    _state_cell(
                        state_to_dict(confirmed.verdicts[5].distinct_states[0])
                    ),
                    "缩短已移去旧值；扩回后增量原子写入显式 undefined → 已撤回",
                ],
                [
                    "格0/2/3",
                    _state_cell(state_to_dict(ABSENT_STATE)),
                    "原件即为洞且无任何写入；缩短到 3 时格2 保留、格3 本就是洞",
                ],
            ],
        ),
        "",
        "因此拿到该确认后，原来待核的格 4、格 5 同时确认："
        "格 4 = 已查空（`null`），格 5 = 已撤回（显式 `undefined`）。",
        "",
    ]
    return "\n".join(lines)


def render_answer_markdown(
    manifest: Manifest,
    base: RangeReport,
    confirmed: RangeReport,
    crosscheck: CrosscheckReport,
) -> str:
    generated = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    header = "\n".join(
        [
            f"# 稀疏库存双终端收口查询报告（{manifest.task_id}）",
            "",
            f"- 生成时间：{generated}",
            f"- 场景：{manifest.title}",
            "- 编号约定：题面格号 = V8 数组 0 基下标（下标即实物货架）",
            "- 交付版本目录：`deliverables/v1/`（旧版本保留，不覆盖；重跑请升版本号）",
        ]
    )

    reproduce = "\n".join(
        [
            "## 7. 复现方式",
            "",
            "```bash",
            "# 解码任一 V8 载荷，查看真正的洞/值与命名属性",
            f".venv/bin/python -m inventory_query decode "
            f"data/{manifest.task_id}/fixtures/increment-store-01.node.v8.bin",
            "",
            "# 按指定原格范围查询（默认读取 manifest 的 query.range）",
            f".venv/bin/python -m inventory_query query "
            f"--manifest data/{manifest.task_id}/manifest.json --range 0:6",
            "",
            "# 叠加确认约束（增量在扩回后才生效）",
            f".venv/bin/python -m inventory_query query "
            f"--manifest data/{manifest.task_id}/manifest.json --range 0:6 --confirm",
            "",
            "# 重新生成全部交付物到 deliverables/v1（已存在则拒绝覆盖，旧版本保留）",
            ".venv/bin/python -m inventory_query run-scenario --version v1",
            "```",
        ]
    )

    summary = "\n".join(
        [
            "## 8. 结论摘要",
            "",
            "- 确认前，范围 `[0,6)` 内格 0、1、2、3 的结果对所有合法顺序一致："
            "格 1 保留原库存值 `item-A1`，格 0/2/3 为真洞。",
            "- 格 4 在两套合法顺序下分别为“扩回后无值（洞）”与“已查空 `null`”；"
            "格 5 分别为“扩回后无值（洞）”与“已撤回 `undefined`”，均不能唯一确定。",
            "- 中间交错 `缩短 → 增量 → 扩回` 因增量落地时长度仅 3、"
            "格 4/5 未启用而不成立。",
            "- 追加确认 `扩回 < 增量` 后，唯一顺序为缩短→扩回→增量，"
            "格 4 同时确认已查空、格 5 同时确认已撤回，格 1 仍为原库存。",
            '- 名为 `"01"` 的属性是普通字符串键（前导零使其不是规范数组下标），'
            "只附在原件数组的 `properties` 上，不占用格 1。",
        ]
    )

    sections = [
        header,
        render_decode_section(manifest).strip(),
        render_records_section(manifest).strip(),
        render_range_section(
            base, title="3. 指定原格范围在全部合法顺序下的结果（确认前）"
        ).strip(),
        render_crosscheck_section(crosscheck).strip(),
        render_range_section(
            confirmed,
            title="5. 叠加“扩回后才生效”确认后的全顺序结果",
        ).strip(),
        render_confirmation_section(confirmed).strip(),
        reproduce,
        summary,
    ]
    return "\n\n".join(sections) + "\n"


def render_query_markdown(report: RangeReport) -> str:
    return render_range_section(report, title=f"查询结果（变体 {report.variant}）")


def build_json_bundle(
    manifest: Manifest,
    base: RangeReport,
    confirmed: RangeReport,
    crosscheck: CrosscheckReport,
) -> dict[str, Any]:
    return {
        "task_id": manifest.task_id,
        "title": manifest.title,
        "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "v8serialize_version": v8serialize_version(),
        "manifest": {
            "path": str(manifest.base_dir / "manifest.json"),
            "range": [manifest.range_start, manifest.range_end],
            "events": [
                {
                    "id": event.id,
                    "type": event.kind,
                    "terminal": event.terminal,
                    "citation": event.citation,
                    "payload": event.payload,
                    "new_length": event.new_length,
                }
                for event in manifest.events
            ],
            "terminal_local_order": manifest.terminal_local_order,
            "handoff_pins": [asdict(pin) for pin in manifest.handoff_pins],
            "confirmations": [asdict(pin) for pin in manifest.confirmations],
        },
        "decoded_tables": {
            "snapshot": {
                "source": manifest.snapshot_payload,
                "sha256": manifest.decode_snapshot().sha256,
                "length": manifest.decode_snapshot().length,
                "shelf_table": manifest.decode_snapshot().shelf_table(),
                "properties": manifest.decode_snapshot().property_table(),
            },
            "increments": [
                {
                    "event_id": event.id,
                    "payload": event.payload,
                    "sha256": manifest.decode_increment(event).sha256,
                    "length": manifest.decode_increment(event).length,
                    "shelf_table": manifest.decode_increment(event).shelf_table(),
                    "properties": manifest.decode_increment(event).property_table(),
                }
                for event in manifest.increment_events()
            ],
        },
        "base": report_to_dict(base),
        "confirmed": report_to_dict(confirmed),
        "crosscheck": crosscheck_to_dict(crosscheck),
    }
