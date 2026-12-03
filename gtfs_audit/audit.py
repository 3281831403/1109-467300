"""Audit orchestration: turn GTFS rows + rule tables into feasible ranges,
one coherent completed timetable, and human-referenceable conflicts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .loader import (
    HandoverRule,
    StopRow,
    TravelRule,
    handover_rules_from_rule_table,
    load_handover_rules,
    load_stop_times,
    load_travel_rules,
)
from .stp import ANCHOR, INF, Edge, solve_stp, validate_assignment
from .timeutil import format_clock


ARR_FIELD = "arrival_time"
DEP_FIELD = "departure_time"
FIELD_KEY = {ARR_FIELD: "arr", DEP_FIELD: "dep"}
FIELD_LABEL = {ARR_FIELD: "到达", DEP_FIELD: "离站"}


@dataclass
class RangeItem:
    trip_id: str
    stop_sequence: int
    stop_id: str
    field: str
    field_label: str
    earliest: Optional[str]
    latest: Optional[str]
    earliest_seconds: Optional[int]
    latest_seconds: Optional[int]
    constrained: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Conflict:
    kind: str
    title: str
    detail: str
    rule: Optional[Dict[str, Any]]
    gtfs_rows: List[Dict[str, Any]]
    gap_seconds: Optional[int] = None
    required_min_seconds: Optional[int] = None
    required_max_seconds: Optional[int] = None
    deficit_seconds: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class AuditResult:
    gtfs_source: str
    fieldnames: List[str]
    ranges: List[RangeItem] = field(default_factory=list)
    filled_rows: List[Dict[str, str]] = field(default_factory=list)
    conflicts: List[Conflict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    assignment: Dict[str, int] = field(default_factory=dict)
    core_consistent: bool = True
    validator_violations: List[Dict[str, Any]] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gtfs_source": self.gtfs_source,
            "core_consistent": self.core_consistent,
            "stats": self.stats,
            "warnings": self.warnings,
            "ranges": [item.to_dict() for item in self.ranges],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "validator_violations": self.validator_violations,
            "assignment": self.assignment,
        }


def _node(trip_id: str, seq: int, field_key: str) -> Tuple[str, int, str]:
    return (trip_id, seq, field_key)


def _gtfs_ref(row: StopRow, field: str, source_label: str) -> Dict[str, Any]:
    value = row.arr_raw if field == ARR_FIELD else row.dep_raw
    seconds = row.arr if field == ARR_FIELD else row.dep
    return {
        "source": source_label,
        "file_line": row.file_line,
        "trip_id": row.trip_id,
        "stop_sequence": row.seq,
        "stop_id": row.stop_id,
        "field": field,
        "raw_time": value,
        "seconds": seconds,
        "raw_row": dict(row.raw),
    }


def _rule_ref(rule: Any) -> Dict[str, Any]:
    return {
        "source": rule.source,
        "file_line": rule.file_line,
        "rule_id": getattr(rule, "handover_id", None) or "L{}".format(rule.file_line),
        "raw_row": dict(rule.raw),
    }


def _ordered_trip_rows(stop_rows: Sequence[StopRow]) -> Dict[str, List[StopRow]]:
    grouped: Dict[str, List[StopRow]] = {}
    for row in stop_rows:
        grouped.setdefault(row.trip_id, []).append(row)
    for rows in grouped.values():
        rows.sort(key=lambda r: (r.seq, r.file_line))
    return grouped


def _choose_endpoint_row(
    rows: List[StopRow],
    position: str,
    preference: str,
) -> Tuple[StopRow, str]:
    """Pick the endpoint row and the time field to use for a handover.

    ``position`` is ``"last"`` (trip end) or ``"first"`` (trip start).
    ``preference`` is ``"auto"`` / ``"arrival"`` / ``"departure"``.
    """
    row = rows[-1] if position == "last" else rows[0]
    if preference == "arrival":
        return row, "arr"
    if preference == "departure":
        return row, "dep"
    # auto: a trip ends at its last stop's arrival and starts at its
    # first stop's departure; blank endpoints are variables to solve.
    if position == "last":
        return row, "arr"
    return row, "dep"


def audit_feed(
    gtfs_path: str,
    rules_path: Optional[str] = None,
    handover_path: Optional[str] = None,
    rule_index: str = "upstream",
    handover_end: str = "auto",
    handover_start: str = "auto",
) -> AuditResult:
    if rule_index not in ("upstream", "downstream"):
        raise ValueError("rule_index must be 'upstream' or 'downstream'")
    if handover_end not in ("auto", "arrival", "departure"):
        raise ValueError("handover_end must be 'auto', 'arrival' or 'departure'")
    if handover_start not in ("auto", "arrival", "departure"):
        raise ValueError("handover_start must be 'auto', 'arrival' or 'departure'")

    stop_rows, fieldnames, gtfs_source = load_stop_times(gtfs_path)
    travel_rules = load_travel_rules(rules_path) if rules_path else []
    handover_rules = load_handover_rules(handover_path) if handover_path else []
    if rules_path:
        handover_rules = handover_rules_from_rule_table(rules_path) + handover_rules

    trip_rows = _ordered_trip_rows(stop_rows)
    row_by_key: Dict[Tuple[str, int], StopRow] = {}
    for row in stop_rows:
        row_by_key.setdefault((row.trip_id, row.seq), row)

    result = AuditResult(gtfs_source=gtfs_source, fieldnames=list(fieldnames))
    result.stats = {
        "stop_time_rows": len(stop_rows),
        "trips": len(trip_rows),
        "travel_rules": len(travel_rules),
        "handover_rules": len(handover_rules),
        "unknown_fields": sum(
            1 for row in stop_rows
            for raw in (row.arr_raw, row.dep_raw) if raw == ""
        ),
    }

    node_order: List[Tuple[str, int, str]] = []
    node_seen: set = set()

    def ensure_node(trip_id: str, seq: int, field_key: str) -> Tuple[str, int, str]:
        node = _node(trip_id, seq, field_key)
        if node not in node_seen:
            node_seen.add(node)
            node_order.append(node)
        return node

    edges: List[Edge] = []

    def add_pin(row: StopRow, field_name: str, seconds: int) -> None:
        field_key = FIELD_KEY[field_name]
        node = ensure_node(row.trip_id, row.seq, field_key)
        ref = _gtfs_ref(row, field_name, gtfs_source)
        edges.append(Edge(ANCHOR, node, seconds, "pin", {"gtfs": ref}))
        edges.append(Edge(node, ANCHOR, -seconds, "pin", {"gtfs": ref}))

    for row in stop_rows:
        if row.arr is not None:
            add_pin(row, ARR_FIELD, row.arr)
        if row.dep is not None:
            add_pin(row, DEP_FIELD, row.dep)

    # Trip-internal travel / dwell constraints from the rule table.
    for rule in travel_rules:
        current = row_by_key.get((rule.trip_id, rule.seq))
        if current is None:
            result.warnings.append(
                "规则行 L{} 的 trip_id={} stop_sequence={} 在 GTFS 中找不到对应站序，已跳过".format(
                    rule.file_line, rule.trip_id, rule.seq
                )
            )
            continue
        rows = trip_rows.get(rule.trip_id, [])
        try:
            position = next(i for i, r in enumerate(rows) if r is current)
        except StopIteration:
            position = next(i for i, r in enumerate(rows) if r.file_line == current.file_line)

        rule_ref = _rule_ref(rule)

        if rule_index == "upstream":
            segment_from, segment_to = current, rows[position + 1] if position + 1 < len(rows) else None
            dwell_row = current
        else:
            segment_from = rows[position - 1] if position - 1 >= 0 else None
            segment_to = current
            dwell_row = current

        if segment_from is not None and segment_to is not None:
            dep_node = ensure_node(segment_from.trip_id, segment_from.seq, "dep")
            arr_node = ensure_node(segment_to.trip_id, segment_to.seq, "arr")
            seg_ref = {
                "rule": rule_ref,
                "segment_from": _gtfs_ref(segment_from, DEP_FIELD, gtfs_source),
                "segment_to": _gtfs_ref(segment_to, ARR_FIELD, gtfs_source),
            }
            if rule.max_travel is not None:
                edges.append(Edge(dep_node, arr_node, rule.max_travel, "travel_max", seg_ref))
            if rule.min_travel is not None:
                edges.append(Edge(arr_node, dep_node, -rule.min_travel, "travel_min", seg_ref))
        elif rule.min_travel is not None or rule.max_travel is not None:
            result.warnings.append(
                "规则行 L{} (trip={}, seq={}) 缺少相邻站，行驶约束未加入".format(
                    rule.file_line, rule.trip_id, rule.seq
                )
            )

        if rule.min_dwell is not None or rule.max_dwell is not None:
            arr_node = ensure_node(dwell_row.trip_id, dwell_row.seq, "arr")
            dep_node = ensure_node(dwell_row.trip_id, dwell_row.seq, "dep")
            dwell_ref = {
                "rule": rule_ref,
                "stop": _gtfs_ref(dwell_row, ARR_FIELD, gtfs_source),
            }
            if rule.max_dwell is not None:
                edges.append(Edge(arr_node, dep_node, rule.max_dwell, "dwell_max", dwell_ref))
            if rule.min_dwell is not None:
                edges.append(Edge(dep_node, arr_node, -rule.min_dwell, "dwell_min", dwell_ref))

    # Handover links between consecutive trips served by the same vehicle.
    handover_links: List[Dict[str, Any]] = []
    conflicted_handover_keys: set = set()

    for ho in handover_rules:
        prev_rows = trip_rows.get(ho.prev_trip)
        next_rows = trip_rows.get(ho.next_trip)
        if not prev_rows or not next_rows:
            result.warnings.append(
                "交班规则 {} (L{}) 引用的车次缺失：{} -> {}".format(
                    ho.handover_id, ho.file_line, ho.prev_trip, ho.next_trip
                )
            )
            continue
        prev_end_row, prev_field_key = _choose_endpoint_row(prev_rows, "last", handover_end)
        next_start_row, next_field_key = _choose_endpoint_row(next_rows, "first", handover_start)
        prev_node = ensure_node(prev_end_row.trip_id, prev_end_row.seq, prev_field_key)
        next_node = ensure_node(next_start_row.trip_id, next_start_row.seq, next_field_key)
        key = (ho.source, ho.file_line, ho.handover_id)
        ho_ref = _rule_ref(ho)
        endpoint_refs = [
            _gtfs_ref(
                prev_end_row,
                ARR_FIELD if prev_field_key == "arr" else DEP_FIELD,
                gtfs_source,
            ),
            _gtfs_ref(
                next_start_row,
                ARR_FIELD if next_field_key == "arr" else DEP_FIELD,
                gtfs_source,
            ),
        ]
        origin_base = {"handover": ho_ref, "handover_key": key, "endpoints": endpoint_refs}
        if ho.min_gap is not None:
            edges.append(
                Edge(next_node, prev_node, -ho.min_gap, "handover_min", dict(origin_base))
            )
        if ho.max_gap is not None:
            edges.append(
                Edge(prev_node, next_node, ho.max_gap, "handover_max", dict(origin_base))
            )
        handover_links.append(
            {
                "rule": ho,
                "key": key,
                "prev_row": prev_end_row,
                "prev_field": prev_field_key,
                "next_row": next_start_row,
                "next_field": next_field_key,
                "prev_node": prev_node,
                "next_node": next_node,
                "endpoint_refs": endpoint_refs,
            }
        )

    # Per-trip STP solves give exact ranges even when a cross-trip
    # handover is an unavoidable conflict between registered times.
    trip_stp: Dict[str, StpResult] = {}
    trip_bounds: Dict[Tuple[str, int, str], Tuple[Optional[int], Optional[int]]] = {}
    trip_assign: Dict[Tuple[str, int, str], int] = {}
    for trip_id, rows in trip_rows.items():
        local_nodes: List[Any] = [ANCHOR]
        local_seen = {ANCHOR}
        for row in rows:
            for field_key in ("arr", "dep"):
                node = _node(trip_id, row.seq, field_key)
                if node not in local_seen:
                    local_seen.add(node)
                    local_nodes.append(node)
        local_edges = [e for e in edges if _edge_belongs_to_trip(e, trip_id, handover_links)]
        stp = solve_stp(local_nodes, local_edges)
        trip_stp[trip_id] = stp
        if stp.inconsistent:
            result.conflicts.append(
                Conflict(
                    kind="trip_timing",
                    title="车次 {} 内部行驶/停留约束与已登记时刻不相容".format(trip_id),
                    detail=(
                        "该车次的时间约束图存在负环，说明按规则边界无法同时满足已登记的到离时刻；"
                        "请检查对应规则行与 stop_times 原行。"
                    ),
                    rule=None,
                    gtfs_rows=[
                        _gtfs_ref(r, ARR_FIELD if r.arr is not None else DEP_FIELD, gtfs_source)
                        for r in rows
                    ],
                )
            )
        assignment = stp.assignment()
        for node in local_nodes:
            if node == ANCHOR:
                continue
            lo, hi = stp.bounds(node)
            trip_bounds[node] = (lo, hi)
            if node in assignment and assignment[node] < INF:
                trip_assign[node] = assignment[node]

    # Domain-level handover feasibility using the per-trip feasible intervals.
    for link in handover_links:
        ho: HandoverRule = link["rule"]
        prev_node = link["prev_node"]
        next_node = link["next_node"]
        pe_lo, pe_hi = trip_bounds.get(prev_node, (None, None))
        ns_lo, ns_hi = trip_bounds.get(next_node, (None, None))
        if pe_lo is None or pe_hi is None or ns_lo is None or ns_hi is None:
            continue
        gap_min = ns_lo - pe_hi
        gap_max = ns_hi - pe_lo
        gap_registered: Optional[int] = None
        prev_seconds = link["prev_row"].arr if link["prev_field"] == "arr" else link["prev_row"].dep
        next_seconds = link["next_row"].arr if link["next_field"] == "arr" else link["next_row"].dep
        if prev_seconds is not None and next_seconds is not None:
            gap_registered = next_seconds - prev_seconds

        conflict = None
        deficit: Optional[int] = None
        if ho.min_gap is not None and gap_max < ho.min_gap:
            deficit = ho.min_gap - gap_max
            actual = gap_registered if gap_registered is not None else gap_max
            conflict = Conflict(
                kind="handover",
                title="交班冲突：{} 结束到 {} 发车的间隔不足".format(ho.prev_trip, ho.next_trip),
                detail=(
                    "交班规则 {}（{} L{}）要求至少 {} 秒；按各空白的可行范围，最大可实现间隔为 {} 秒"
                    "（已登记端点的实际间隔为 {} 秒），仍差 {} 秒。两端时刻均为已登记硬约束，"
                    "补填空白无法消除该冲突。".format(
                        ho.handover_id,
                        os_path_basename(ho.source),
                        ho.file_line,
                        ho.min_gap,
                        gap_max,
                        actual if actual is not None else "未知",
                        deficit,
                    )
                ),
                rule=_rule_ref(ho),
                gtfs_rows=link["endpoint_refs"],
                gap_seconds=gap_registered if gap_registered is not None else gap_max,
                required_min_seconds=ho.min_gap,
                required_max_seconds=ho.max_gap,
                deficit_seconds=deficit,
            )
        elif ho.max_gap is not None and gap_min > ho.max_gap:
            deficit = gap_min - ho.max_gap
            conflict = Conflict(
                kind="handover",
                title="交班冲突：{} 结束到 {} 发车的间隔超过上限".format(ho.prev_trip, ho.next_trip),
                detail=(
                    "交班规则 {}（{} L{}）要求至多 {} 秒；最小可实现间隔为 {} 秒，超出 {} 秒。".format(
                        ho.handover_id, os_path_basename(ho.source), ho.file_line,
                        ho.max_gap, gap_min, deficit,
                    )
                ),
                rule=_rule_ref(ho),
                gtfs_rows=link["endpoint_refs"],
                gap_seconds=gap_registered,
                required_min_seconds=ho.min_gap,
                required_max_seconds=ho.max_gap,
                deficit_seconds=deficit,
            )
        if conflict is not None:
            result.conflicts.append(conflict)
            conflicted_handover_keys.add(link["key"])

    # Authoritative solve on the satisfiable core (conflicting handover
    # edges removed; their violation is reported above and re-checked).
    core_edges = [
        e for e in edges
        if e.origin.get("handover_key") not in conflicted_handover_keys
    ]
    all_nodes: List[Any] = [ANCHOR] + node_order
    core = solve_stp(all_nodes, core_edges)
    use_global = not core.inconsistent
    result.core_consistent = use_global

    bounds_source = core.bounds if use_global else None
    assignment_source: Dict[Tuple[str, int, str], int] = {}
    if use_global:
        global_assignment = core.assignment()
        for node in node_order:
            value = global_assignment.get(node)
            if value is not None and value < INF:
                assignment_source[node] = value
    else:
        assignment_source = dict(trip_assign)
        result.warnings.append(
            "剔除冲突交班边后时间约束仍存在负环，范围改用各车次独立求解结果；请查看冲突报告。"
        )

    def bounds_for(node: Tuple[str, int, str]) -> Tuple[Optional[int], Optional[int]]:
        if bounds_source is not None:
            return bounds_source(node)
        return trip_bounds.get(node, (None, None))

    # Range items for every blank arrival/departure field.
    for row in stop_rows:
        for field_name, raw_value in ((ARR_FIELD, row.arr_raw), (DEP_FIELD, row.dep_raw)):
            if raw_value != "":
                continue
            field_key = FIELD_KEY[field_name]
            node = _node(row.trip_id, row.seq, field_key)
            earliest, latest = bounds_for(node)
            constrained = earliest is not None and latest is not None
            result.ranges.append(
                RangeItem(
                    trip_id=row.trip_id,
                    stop_sequence=row.seq,
                    stop_id=row.stop_id,
                    field=field_name,
                    field_label=FIELD_LABEL[field_name],
                    earliest=format_clock(earliest) if earliest is not None else None,
                    latest=format_clock(latest) if latest is not None else None,
                    earliest_seconds=earliest,
                    latest_seconds=latest,
                    constrained=constrained,
                )
            )
            if constrained:
                result.assignment["{}|{}|{}".format(row.trip_id, row.seq, field_key)] = (
                    assignment_source.get(node, latest)
                )

    # One coherent completed timetable; registered strings are kept verbatim.
    for row in stop_rows:
        out_row = dict(row.raw)
        if row.arr_raw == "":
            node = _node(row.trip_id, row.seq, "arr")
            value = assignment_source.get(node)
            if value is not None:
                out_row[ARR_FIELD] = format_clock(value)
        if row.dep_raw == "":
            node = _node(row.trip_id, row.seq, "dep")
            value = assignment_source.get(node)
            if value is not None:
                out_row[DEP_FIELD] = format_clock(value)
        result.filled_rows.append(out_row)

    # Independent validation of the chosen assignment against every encoded edge.
    full_assignment: Dict[Any, int] = {}
    if use_global:
        full_assignment.update(core.assignment())
    else:
        full_assignment.update(trip_assign)
        full_assignment[ANCHOR] = 0
    for row in stop_rows:
        if row.arr is not None:
            full_assignment[_node(row.trip_id, row.seq, "arr")] = row.arr
        if row.dep is not None:
            full_assignment[_node(row.trip_id, row.seq, "dep")] = row.dep
    violations = validate_assignment(full_assignment, edges)
    for edge, breach in violations:
        origin = edge.origin or {}
        handover = origin.get("handover")
        rule = origin.get("rule")
        result.validator_violations.append(
            {
                "kind": edge.kind,
                "breach_seconds": breach,
                "handover": handover,
                "rule": rule,
                "endpoints": origin.get("endpoints") or (
                    [origin.get("segment_from"), origin.get("segment_to")]
                    if origin.get("segment_from")
                    else [origin.get("stop")]
                ),
            }
        )

    result.stats["range_items"] = len(result.ranges)
    result.stats["conflicts"] = len(result.conflicts)
    result.stats["validator_violations"] = len(result.validator_violations)
    return result


def _edge_belongs_to_trip(edge: Edge, trip_id: str, handover_links: Sequence[Dict[str, Any]]) -> bool:
    """Trip-local edges are pins/travel/dwell for this trip's nodes.

    Handover edges connect two trips and are excluded from per-trip solves.
    """
    if edge.kind.startswith("handover"):
        return False
    for node in (edge.u, edge.v):
        if isinstance(node, tuple) and len(node) == 3 and node[0] == trip_id:
            return True
    return False


def os_path_basename(path: str) -> str:
    return path.rstrip("/").split("/")[-1] if path else ""


def render_markdown(result: AuditResult) -> str:
    lines: List[str] = []
    lines.append("# GTFS 空白时刻核对报告")
    lines.append("")
    lines.append("- GTFS 来源：`{}`".format(result.gtfs_source))
    lines.append(
        "- 行数/车次/规则：{stop_time_rows} 行 stop_times，{trips} 个车次，"
        "{travel_rules} 条行驶停留规则，{handover_rules} 条交班规则".format(**result.stats)
    )
    lines.append("- 可解核心一致：{}".format("是" if result.core_consistent else "否（见冲突）"))
    lines.append("")
    lines.append("## 每处未知时刻的可行范围（最早 ~ 最晚，含端点）")
    lines.append("")
    if not result.ranges:
        lines.append("没有空白到离时刻。")
    else:
        lines.append(
            "| trip_id | stop_sequence | stop_id | 字段 | 最早 | 最晚 | 最早(秒) | 最晚(秒) |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for item in result.ranges:
            lines.append(
                "| {trip_id} | {stop_sequence} | {stop_id} | {field_label}({field}) | {earliest} | {latest} | {earliest_seconds} | {latest_seconds} |".format(
                    **item.to_dict()
                )
            )
    lines.append("")
    lines.append("## 冲突")
    lines.append("")
    if not result.conflicts:
        lines.append("未发现冲突；所有规则与已登记时刻可同时满足。")
    for index, conflict in enumerate(result.conflicts, 1):
        lines.append("### 冲突 {}：{}".format(index, conflict.title))
        lines.append("")
        lines.append(conflict.detail)
        lines.append("")
        if conflict.rule:
            lines.append(
                "- 规则原行：`{}:{}`（{}）".format(
                    conflict.rule.get("source", ""),
                    conflict.rule.get("file_line", ""),
                    conflict.rule.get("rule_id", ""),
                )
            )
            lines.append("  - 原始内容：`{}`".format(conflict.rule.get("raw_row")))
        for ref in conflict.gtfs_rows:
            lines.append(
                "- GTFS 原行：`{}:{}` trip=`{}` stop_sequence=`{}` stop=`{}` 字段=`{}` 登记值=`{}`".format(
                    ref.get("source", ""),
                    ref.get("file_line", ""),
                    ref.get("trip_id", ""),
                    ref.get("stop_sequence", ""),
                    ref.get("stop_id", ""),
                    ref.get("field", ""),
                    ref.get("raw_time", ""),
                )
            )
            lines.append("  - 原始行：`{}`".format(ref.get("raw_row")))
        lines.append("")
    if result.warnings:
        lines.append("## 警告")
        lines.append("")
        for warning in result.warnings:
            lines.append("- {}".format(warning))
        lines.append("")
    return "\n".join(lines)
