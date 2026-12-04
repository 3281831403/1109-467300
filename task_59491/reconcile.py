"""GSB1109-PERSONAL-59491: reconcile merged Thrift collection transcripts.

The two collection connections (A = 站表/StationTable, B = 表码/TableCode)
were transcribed into one chronological table.  In the reply segment the
collector missed the connection label, and multiplexed Thrift replies carry
only the bare method name anyway (see
``thriftpy2.protocol.multiplex.TMultiplexedProtocol``: only CALL/ONEWAY
headers get the ``Service:method`` prefix; REPLY/EXCEPTION headers keep the
bare method name).  All sequence ids are 0, so seqid cannot separate the
two ``fetch`` calls.

This module uses thriftpy2 for the protocol-level facts the attribution
needs:

* ``thriftpy2.load`` parses the service definitions (method names, oneway
  flags, result/exception payload classes);
* ``TBinaryProtocol`` + ``TMemoryBuffer`` encode the fixture rows as real
  Thrift binary messages and decode the transcribed hex back into headers
  and payloads (bare vs ``Service:method`` names, success values and
  ``TApplicationException`` receipts);
* a constraint search over the trusted invariants (row order, known request
  sources, at most one outstanding reply-requiring call per connection,
  oneway calls never answered, exception receipts consume the one answer)
  enumerates every globally consistent attribution for each cutoff prefix.

Each cutoff is analyzed as an independent pure call, so a later cutoff can
never leak a matching back into an earlier one (the "delete the last
exception row, do not reuse the previous match" requirement).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

import thriftpy2
from thriftpy2.protocol.binary import TBinaryProtocol
from thriftpy2.thrift import TApplicationException, TMessageType
from thriftpy2.transport.memory import TMemoryBuffer

HERE = os.path.dirname(os.path.abspath(__file__))
THRIFT_PATH = os.path.join(HERE, "collect.thrift")
OUT_DIR = os.path.join(HERE, "out")

SERVICE_LABELS = {"站表": "StationTable", "表码": "TableCode"}

MTYPE_NAMES = {
    TMessageType.CALL: "CALL",
    TMessageType.REPLY: "REPLY",
    TMessageType.EXCEPTION: "EXCEPTION",
    TMessageType.ONEWAY: "ONEWAY",
}

EXCEPTION_TYPE_NAMES = {
    TApplicationException.UNKNOWN: "UNKNOWN",
    TApplicationException.UNKNOWN_METHOD: "UNKNOWN_METHOD",
    TApplicationException.INVALID_MESSAGE_TYPE: "INVALID_MESSAGE_TYPE",
    TApplicationException.WRONG_METHOD_NAME: "WRONG_METHOD_NAME",
    TApplicationException.BAD_SEQUENCE_ID: "BAD_SEQUENCE_ID",
    TApplicationException.MISSING_RESULT: "MISSING_RESULT",
    TApplicationException.INTERNAL_ERROR: "INTERNAL_ERROR",
    TApplicationException.PROTOCOL_ERROR: "PROTOCOL_ERROR",
    TApplicationException.INVALID_TRANSFORM: "INVALID_TRANSFORM",
    TApplicationException.INVALID_PROTOCOL: "INVALID_PROTOCOL",
    TApplicationException.UNSUPPORTED_CLIENT_TYPE: "UNSUPPORTED_CLIENT_TYPE",
}

STATUS_CONFIRMED = "confirmed"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_NO_REPLY = "no_reply_needed"
STATUS_UNANSWERED = "unanswered_cutoff"


@dataclass(frozen=True)
class MethodRef:
    service: str
    method: str
    service_cls: Any
    args_cls: Any
    result_cls: Any

    @property
    def oneway(self) -> bool:
        return bool(getattr(self.result_cls, "oneway", False))

    @property
    def key(self) -> tuple[str, str]:
        return self.service, self.method


class ServiceRegistry:
    """Resolve transcribed method labels against loaded Thrift services."""

    def __init__(self, thrift_path: str = THRIFT_PATH) -> None:
        self.module = thriftpy2.load(thrift_path)
        self.services: dict[str, type] = {}
        for attr_name in dir(self.module):
            attr = getattr(self.module, attr_name)
            if isinstance(attr, type) and hasattr(attr, "thrift_services"):
                self.services[attr_name] = attr
        self.methods: dict[tuple[str, str], MethodRef] = {}
        for service_name, service_cls in self.services.items():
            for method_name in service_cls.thrift_services:
                ref = MethodRef(
                    service=service_name,
                    method=method_name,
                    service_cls=service_cls,
                    args_cls=getattr(service_cls, f"{method_name}_args"),
                    result_cls=getattr(service_cls, f"{method_name}_result"),
                )
                self.methods[ref.key] = ref

    def _canonical_service(self, label: str) -> str:
        return SERVICE_LABELS.get(label, label)

    def resolve(self, api: str) -> list[MethodRef]:
        """Return every service method the transcribed ``api`` can name.

        A ``Service:method`` label (multiplexed request form, possibly with
        the Chinese collector label) resolves to exactly one method.  A bare
        method name (the form thriftpy2 writes for REPLY/EXCEPTION headers)
        resolves to every service that declares that method.
        """
        if ":" in api:
            service_label, method_name = api.split(":", 1)
            service_name = self._canonical_service(service_label)
            ref = self.methods.get((service_name, method_name))
            return [ref] if ref is not None else []
        return [ref for (service, method), ref in self.methods.items()
                if method == api]

    def ref(self, service: str, method: str) -> MethodRef:
        return self.methods[(service, method)]


@dataclass
class Row:
    lineno: int
    conn: str | None
    api: str
    mtype: int
    seqid: int
    wire_hex: str
    note: str = ""
    wire_header: dict[str, Any] = field(default_factory=dict)
    payload_summary: dict[str, Any] = field(default_factory=dict)
    header_matches_transcript: bool = True

    @property
    def is_request(self) -> bool:
        return self.mtype in (TMessageType.CALL, TMessageType.ONEWAY)

    @property
    def is_receipt(self) -> bool:
        return self.mtype in (TMessageType.REPLY, TMessageType.EXCEPTION)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lineno": self.lineno,
            "conn": self.conn,
            "api": self.api,
            "mtype": MTYPE_NAMES.get(self.mtype, str(self.mtype)),
            "seqid": self.seqid,
            "note": self.note,
            "wire_header": self.wire_header,
            "payload_summary": self.payload_summary,
            "header_matches_transcript": self.header_matches_transcript,
        }


def encode_message(api: str, mtype: int, seqid: int, payload: Any) -> str:
    """Encode one Thrift binary message frame and return its hex bytes."""
    transport = TMemoryBuffer()
    protocol = TBinaryProtocol(transport)
    protocol.write_message_begin(api, mtype, seqid)
    payload.write(protocol)
    protocol.write_message_end()
    return transport.getvalue().hex()


def _fresh_protocol(wire_hex: str) -> tuple[TBinaryProtocol, TMemoryBuffer]:
    transport = TMemoryBuffer(bytes.fromhex(wire_hex))
    return TBinaryProtocol(transport), transport


def decode_row(row: Row, registry: ServiceRegistry) -> Row:
    """Decode the row's wire frame with thriftpy2 and attach a summary."""
    protocol, _ = _fresh_protocol(row.wire_hex)
    wire_api, wire_mtype, wire_seq = protocol.read_message_begin()
    row.wire_header = {
        "api": wire_api,
        "mtype": MTYPE_NAMES.get(wire_mtype, wire_mtype),
        "seqid": wire_seq,
    }
    row.header_matches_transcript = (
        wire_api == row.api and wire_mtype == row.mtype
        and wire_seq == row.seqid
    )

    if wire_mtype in (TMessageType.CALL, TMessageType.ONEWAY):
        candidates = registry.resolve(wire_api)
        if not candidates:
            row.payload_summary = {"error": f"unknown method {wire_api!r}"}
            return row
        ref = candidates[0]
        args = ref.args_cls()
        args.read(protocol)
        protocol.read_message_end()
        row.payload_summary = {
            "resolved": f"{ref.service}:{ref.method}"
                        + (" [oneway]" if ref.oneway else ""),
            "args": repr(args),
        }
        return row

    if wire_mtype == TMessageType.EXCEPTION:
        exc = TApplicationException()
        exc.read(protocol)
        protocol.read_message_end()
        row.payload_summary = {
            "exception": {
                "type_code": exc.type,
                "type_name": EXCEPTION_TYPE_NAMES.get(exc.type, "UNKNOWN"),
                "message": exc.message,
            }
        }
        return row

    if wire_mtype == TMessageType.REPLY:
        decoded_candidates = []
        for ref in registry.resolve(wire_api):
            candidate_protocol, _ = _fresh_protocol(row.wire_hex)
            candidate_protocol.read_message_begin()
            result = ref.result_cls()
            result.read(candidate_protocol)
            candidate_protocol.read_message_end()
            entry: dict[str, Any] = {
                "resolved": f"{ref.service}:{ref.method}",
                "oneway_result_class": ref.oneway,
                "success": repr(getattr(result, "success", None)),
            }
            throws = {}
            for field_name, value in result.__dict__.items():
                if field_name != "success" and value is not None:
                    throws[field_name] = repr(value)
            if throws:
                entry["throws"] = throws
            decoded_candidates.append(entry)
        row.payload_summary = {"reply_candidates": decoded_candidates}
        return row

    row.payload_summary = {"error": f"unsupported message type {wire_mtype}"}
    return row


def build_canonical_rows(registry: ServiceRegistry) -> list[Row]:
    """Reconstruct the prompt's timeline as real Thrift wire messages.

    Row numbering follows the order given in the question:
      1  A -> 站表:fetch  CALL  seq 0   (reply-requiring)
      2  B -> 表码:fetch  CALL  seq 0   (reply-requiring)
      3  A -> 站表:notify ONEWAY seq 0  (the sequence-0 one-way notice; the
                                         prompt does not name its method, so
                                         StationTable.notify is the fixture
                                         representative; it never gets a reply)
      4  ? -> fetch       REPLY seq 0  (connection label missed; bare name)
      5  B -> fetch       EXCEPTION seq 0 (present only in cutoff S1)
    """
    station = registry.ref("StationTable", "fetch")
    table_code = registry.ref("TableCode", "fetch")
    notify = registry.ref("StationTable", "notify")
    fetch_data_cls = registry.module.FetchData

    rows = [
        Row(
            lineno=1, conn="A", api="站表:fetch",
            mtype=TMessageType.CALL, seqid=0,
            wire_hex=encode_message(
                "站表:fetch", TMessageType.CALL, 0,
                station.args_cls()),
            note="A 调「站表:fetch」，序号 0，需回复",
        ),
        Row(
            lineno=2, conn="B", api="表码:fetch",
            mtype=TMessageType.CALL, seqid=0,
            wire_hex=encode_message(
                "表码:fetch", TMessageType.CALL, 0,
                table_code.args_cls()),
            note="B 调「表码:fetch」，序号 0，需回复",
        ),
        Row(
            lineno=3, conn="A", api="站表:notify",
            mtype=TMessageType.ONEWAY, seqid=0,
            wire_hex=encode_message(
                "站表:notify", TMessageType.ONEWAY, 0,
                notify.args_cls(event="collector-notice")),
            note="A 的序号 0 单向通知（题面未给方法名，以 notify 代表）",
        ),
        Row(
            lineno=4, conn=None, api="fetch",
            mtype=TMessageType.REPLY, seqid=0,
            wire_hex=encode_message(
                "fetch", TMessageType.REPLY, 0,
                station.result_cls(success=fetch_data_cls(lines=["line-1",
                                                                  "line-2"]))),
            note="无连接号回复，只写方法名 fetch，带原有返回值",
        ),
        Row(
            lineno=5, conn="B", api="fetch",
            mtype=TMessageType.EXCEPTION, seqid=0,
            wire_hex=encode_message(
                "fetch", TMessageType.EXCEPTION, 0,
                TApplicationException(
                    type=TApplicationException.INTERNAL_ERROR,
                    message="fetch failed")),
            note="确定来自 B 的 fetch 异常回执（仅截档二包含）",
        ),
    ]
    return [decode_row(row, registry) for row in rows]


def _method_keys(api: str, registry: ServiceRegistry) -> set[tuple[str, str]]:
    return {ref.key for ref in registry.resolve(api)}


def _receipt_outcome(row: Row, request_key: tuple[str, str] | None,
                     registry: ServiceRegistry) -> tuple[str, str]:
    if row.mtype == TMessageType.EXCEPTION:
        exc = row.payload_summary.get("exception", {})
        detail = (f"TApplicationException({exc.get('type_name')}="
                  f"{exc.get('type_code')}, message={exc.get('message')!r})")
        return "exception", detail
    candidates = row.payload_summary.get("reply_candidates", [])
    match = None
    for entry in candidates:
        service, method = entry["resolved"].split(":", 1)
        if request_key is None or (service, method) == request_key:
            match = entry
            break
    if match is None and candidates:
        match = candidates[0]
    success = match["success"] if match else "?"
    if match and match.get("throws"):
        return "exception", f"declared throws {match['throws']}"
    return "success", f"success={success}"


def _order_preserved(assignment: dict[int, int], call_rows: list[Row],
                     rows_by_lineno: dict[int, Row]) -> bool:
    order_index: dict[int, int] = {}
    for conn in ("A", "B"):
        conn_calls = [row.lineno for row in call_rows if row.conn == conn]
        for index, lineno in enumerate(conn_calls):
            order_index[lineno] = index
    by_conn: dict[str, list[tuple[int, int]]] = {}
    for receipt_id, request_id in assignment.items():
        request_row = rows_by_lineno[request_id]
        conn = request_row.conn
        if conn is None:
            return False
        by_conn.setdefault(conn, []).append(
            (receipt_id, order_index[request_id]))
    for pairs in by_conn.values():
        pairs.sort()
        indices = [request_index for _, request_index in pairs]
        if indices != sorted(indices) or len(set(indices)) != len(indices):
            return False
    return True


def enumerate_solutions(rows: list[Row], registry: ServiceRegistry
                        ) -> dict[str, Any]:
    """Enumerate every consistent receipt->request assignment."""
    rows_by_lineno = {row.lineno: row for row in rows}
    call_rows = [row for row in rows if row.mtype == TMessageType.CALL]
    receipt_rows = [row for row in rows if row.is_receipt]

    candidates: dict[int, list[int]] = {}
    for receipt in receipt_rows:
        compatible: list[int] = []
        receipt_keys = _method_keys(receipt.api, registry)
        for request in call_rows:
            if request.lineno >= receipt.lineno:
                continue
            if receipt.conn is not None and receipt.conn != request.conn:
                continue
            request_keys = _method_keys(request.api, registry)
            if not (receipt_keys & request_keys):
                continue
            compatible.append(request.lineno)
        candidates[receipt.lineno] = compatible

    solutions: list[dict[int, int]] = []
    assignment: dict[int, int] = {}

    def search(position: int, used_requests: set[int]) -> None:
        if position == len(receipt_rows):
            if _order_preserved(assignment, call_rows, rows_by_lineno):
                solutions.append(dict(assignment))
            return
        receipt = receipt_rows[position]
        for request_id in candidates[receipt.lineno]:
            if request_id in used_requests:
                continue
            assignment[receipt.lineno] = request_id
            search(position + 1, used_requests | {request_id})
            del assignment[receipt.lineno]

    search(0, set())

    receipt_possible: dict[int, list[int]] = {
        receipt.lineno: sorted({solution[receipt.lineno]
                                for solution in solutions
                                if receipt.lineno in solution})
        for receipt in receipt_rows
    }

    request_reports: list[dict[str, Any]] = []
    for request in rows:
        if not request.is_request:
            continue
        if request.mtype == TMessageType.ONEWAY:
            request_reports.append({
                "lineno": request.lineno,
                "conn": request.conn,
                "api": request.api,
                "mtype": MTYPE_NAMES[request.mtype],
                "seqid": request.seqid,
                "status": STATUS_NO_REPLY,
                "status_zh": "无需回复",
                "reason": "oneway 单向方法：协议定义上不产生回执，回复栏恒空",
                "answers": [],
                "cutoff_unanswered_possible": False,
            })
            continue

        edges: dict[tuple[int, str], dict[str, Any]] = {}
        unmatched_in_some_solution = False
        matched_solution_count = 0
        for solution in solutions:
            if request.lineno in solution.values():
                matched_solution_count += 1
            else:
                unmatched_in_some_solution = True
        matched_in_all = bool(solutions) and (
            matched_solution_count == len(solutions))
        for solution in solutions:
            for receipt_id, request_id in solution.items():
                if request_id != request.lineno:
                    continue
                receipt = rows_by_lineno[receipt_id]
                request_key = next(iter(_method_keys(request.api,
                                                      registry)), None)
                outcome, detail = _receipt_outcome(receipt, request_key,
                                                   registry)
                edge_key = (receipt_id, outcome)
                edges[edge_key] = {
                    "receipt_lineno": receipt_id,
                    "outcome": outcome,
                    "outcome_zh": "异常答复" if outcome == "exception"
                    else "成功回复",
                    "detail": detail,
                    "receipt_conn": receipt.conn,
                    "receipt_api": receipt.api,
                }
        answer_list = sorted(edges.values(), key=lambda edge:
                             edge["receipt_lineno"])

        if not answer_list:
            status = STATUS_UNANSWERED
            status_zh = "未答（截档内无任何相容回执）"
        elif len(answer_list) == 1 and matched_in_all:
            status = STATUS_CONFIRMED
            edge = answer_list[0]
            status_zh = ("已确认：" + edge["outcome_zh"]
                         + f"（第 {edge['receipt_lineno']} 行）")
        else:
            status = STATUS_AMBIGUOUS
            status_zh = "归属不唯一：需列全部相容归属"

        request_reports.append({
            "lineno": request.lineno,
            "conn": request.conn,
            "api": request.api,
            "mtype": MTYPE_NAMES[request.mtype],
            "seqid": request.seqid,
            "status": status,
            "status_zh": status_zh,
            "answers": answer_list,
            "cutoff_unanswered_possible": unmatched_in_some_solution,
            "possible_solutions": len(solutions),
        })

    receipt_reports = []
    for receipt in receipt_rows:
        possible = receipt_possible[receipt.lineno]
        confirmed = (len(possible) == 1
                     and all(solution.get(receipt.lineno) == possible[0]
                             for solution in solutions))
        receipt_reports.append({
            "lineno": receipt.lineno,
            "conn": receipt.conn,
            "api": receipt.api,
            "mtype": MTYPE_NAMES[receipt.mtype],
            "seqid": receipt.seqid,
            "candidate_request_linenos": possible,
            "confirmed_request_lineno": possible[0] if confirmed else None,
            "attribution_zh": (
                f"唯一归属第 {possible[0]} 行" if confirmed
                else "相容来源：" + "、".join(f"第 {qid} 行" for qid in possible)
            ),
        })

    return {
        "candidates": candidates,
        "solutions": [dict(solution) for solution in solutions],
        "receipts": receipt_reports,
        "requests": request_reports,
    }


SCENARIOS = [
    {
        "id": "S0",
        "title": "截档一：时序表止于第 4 行（无连接号 fetch 回复）",
        "prefix_size": 4,
        "mutation": "基础截档，无第 5 行异常回执",
    },
    {
        "id": "S1",
        "title": "截档二：追加第 5 行——确定来自 B 的 fetch 异常回执",
        "prefix_size": 5,
        "mutation": "在 S0 后追加 B 的异常回执，且此前无 B 的新 fetch",
    },
    {
        "id": "S2",
        "title": "截档三：删去第 5 行异常回执后独立重算（回到前 4 行）",
        "prefix_size": 4,
        "mutation": "删除最后一行异常回执；禁止沿用 S1 的匹配",
    },
]


def run_scenario(scenario: dict[str, Any], canonical_rows: list[Row],
                 registry: ServiceRegistry) -> dict[str, Any]:
    prefix = canonical_rows[: scenario["prefix_size"]]
    result = enumerate_solutions(prefix, registry)
    return {
        "id": scenario["id"],
        "title": scenario["title"],
        "mutation": scenario["mutation"],
        "visible_linenos": [row.lineno for row in prefix],
        "rows": [row.to_dict() for row in prefix],
        "analysis": result,
    }


def analyze_all() -> dict[str, Any]:
    registry = ServiceRegistry()
    canonical_rows = build_canonical_rows(registry)
    scenarios = [run_scenario(spec, canonical_rows, registry)
                 for spec in SCENARIOS]
    return {
        "question_id": "GSB1109-PERSONAL-59491",
        "thrift_file": THRIFT_PATH,
        "thrift_services": {
            name: {
                "methods": list(cls.thrift_services),
                "oneway": {
                    method: bool(getattr(
                        getattr(cls, f"{method}_result"), "oneway", False))
                    for method in cls.thrift_services
                },
            }
            for name, cls in registry.services.items()
        },
        "canonical_rows": [row.to_dict() for row in canonical_rows],
        "scenarios": scenarios,
    }


def _compact_payload(payload: dict[str, Any]) -> str:
    if "resolved" in payload and "args" in payload:
        return f"{payload['resolved']}；args={payload['args']}"
    if "exception" in payload:
        exc = payload["exception"]
        return (f"TApplicationException({exc['type_name']}="
                f"{exc['type_code']}, message={exc['message']!r})")
    if "reply_candidates" in payload:
        parts = [f"{entry['resolved']} -> success={entry['success']}"
                 for entry in payload["reply_candidates"]]
        return "；".join(parts)
    return json.dumps(payload, ensure_ascii=False)


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# GSB1109-PERSONAL-59491 — Thrift 双连接回执归属")
    lines.append("")
    lines.append("## 方法（thriftpy2）")
    lines.append("")
    lines.append("- `thriftpy2.load('collect.thrift')` 读取服务定义："
                 "`StationTable`（抄录标签「站表」）与 `TableCode`（「表码」）"
                 "都声明 `fetch`；`StationTable.notify` 为 `oneway`。")
    lines.append("- 每条时序行都编码为真实 Thrift binary 消息"
                 "（`TBinaryProtocol` + `TMemoryBuffer`），再用服务生成的"
                 " `*_args`/`*_result`/`TApplicationException` 解码；"
                 "头部分别读出方法名、消息类型（CALL=1/REPLY=2/"
                 "EXCEPTION=3/ONEWAY=4）与序号。")
    lines.append("- 多路复用命名规则（thriftpy2 自身实现）：请求头为 "
                 "`服务:方法`，而 REPLY/EXCEPTION 头只写裸方法名——"
                 "所以第 4 行的裸 `fetch` 同时匹配两个服务的 `fetch`。")
    lines.append("- 归属用约束搜索枚举全部全局一致匹配：请求来源已知、"
                 "行序可信、回复只能回答更早的相容请求、每请求至多一次答复、"
                 "每连接同时至多一个待答 CALL、ONEWAY 不占回复栏、"
                 "EXCEPTION 也算一次答复。每个截档独立计算。")
    lines.append("")
    lines.append("## 完整时序行（fixture，含线协议解码）")
    lines.append("")
    lines.append("| 行 | 连接 | 抄录方法名 | 消息类型 | 序号 | 线协议头解码 | 载荷摘要 |")
    lines.append("|---:|:---:|---|:---:|---:|---|---|")
    for row in report["canonical_rows"]:
        header = f"{row['wire_header'].get('api')} / " \
                 f"{row['wire_header'].get('mtype')} / " \
                 f"seq={row['wire_header'].get('seqid')}"
        summary = _compact_payload(row["payload_summary"]).replace("|", "\\|")
        note = row["note"].replace("|", "\\|")
        lines.append(
            f"| {row['lineno']} | {row['conn'] or '缺失'} | "
            f"`{row['api']}` | {row['mtype']} | {row['seqid']} | "
            f"{header} | {summary}<br>{note} |")
    lines.append("")

    for scenario in report["scenarios"]:
        analysis = scenario["analysis"]
        lines.append(f"## {scenario['id']} — {scenario['title']}")
        lines.append("")
        lines.append(f"截档说明：{scenario['mutation']}；"
                     f"可见原始行：{scenario['visible_linenos']}。")
        lines.append("")
        lines.append("### 回执 → 采集请求的归属")
        lines.append("")
        lines.append("| 回执行 | 连接 | 方法 | 类型 | 仍相容的请求来源 | 唯一归属 |")
        lines.append("|---:|:---:|---|:---:|---|---|")
        for receipt in analysis["receipts"]:
            candidates = "、".join(f"第 {qid} 行"
                                  for qid in receipt["candidate_request_linenos"])
            confirmed = (f"第 {receipt['confirmed_request_lineno']} 行"
                         if receipt["confirmed_request_lineno"] is not None
                         else "不能唯一确定")
            lines.append(
                f"| {receipt['lineno']} | {receipt['conn'] or '缺失'} | "
                f"`{receipt['api']}` | {receipt['mtype']} | "
                f"{candidates or '无相容请求'} | {confirmed} |")
        lines.append("")
        lines.append(f"全局一致匹配数：{len(analysis['solutions'])}；"
                     f"匹配集合："
                     + ", ".join(f"回执{r}→请求{q}"
                                 for solution in analysis["solutions"]
                                 for r, q in sorted(solution.items())))
        lines.append("")
        lines.append("### 每个原请求的当前可确认结果")
        lines.append("")
        lines.append("| 原始请求行 | 来源 | 方法 | 判定 | 对应原始行与结果 |")
        lines.append("|---:|:---:|---|---|---|")
        for request in analysis["requests"]:
            if request["status"] == STATUS_NO_REPLY:
                result_cell = "—（协议上无回执栏）"
            elif request["status"] == STATUS_CONFIRMED:
                edge = request["answers"][0]
                result_cell = (f"第 {edge['receipt_lineno']} 行，"
                               f"{edge['outcome_zh']}：`{edge['detail']}`")
            elif request["status"] == STATUS_UNANSWERED:
                result_cell = "截档内没有任何相容回执 → 未答（截档截断）"
            else:
                options = []
                for edge in request["answers"]:
                    options.append(
                        f"第 {edge['receipt_lineno']} 行"
                        f"（{edge['outcome_zh']}：`{edge['detail']}`）")
                if request["cutoff_unanswered_possible"]:
                    options.append("本截档内无回执 → 未答（截档截断，"
                                   "仍可能在后续行到达）")
                result_cell = "；".join(options)
            lines.append(
                f"| {request['lineno']} | {request['conn']} | "
                f"`{request['api']}` | {request['status_zh']} | "
                f"{result_cell} |")
        lines.append("")

    lines.append("## 结论")
    lines.append("")
    lines.append("- **S0（止于第 4 行）**：第 4 行裸 `fetch` 回复有两个"
                 "仍相容来源——第 1 行 A「站表:fetch」与第 2 行 B"
                 "「表码:fetch」（均 seq 0、均为各自连接唯一待答 CALL、"
                 "裸方法名同时匹配两个服务）。两个全局一致匹配为 "
                 "`4→1` 与 `4→2`；因此第 1、2 行的结果都不能唯一确认，"
                 "未被选中的那个 fetch 在本截档内处于未答（截档）状态。"
                 "第 3 行 A 的单向通知按 oneway 定义列为「无需回复」，"
                 "始终没有回复栏。")
    lines.append("- **S1（追加第 5 行 B 的 fetch 异常回执）**：第 5 行来源"
                 "确定为 B，且此前 B 没有新的 fetch，按「异常回执也占该请求"
                 "的一次答复」，第 5 行只能答复第 2 行 B「表码:fetch」"
                 "（异常）。第 2 行的答复槽位由此占用，第 4 行不能再归 B；"
                 "约束搜索得到唯一匹配 `4→1`（成功回复，返回值按 "
                 "StationTable.fetch_result 协议读出）与 `5→2`"
                 "（TApplicationException 异常）。第 3 行仍为无需回复。")
    lines.append("- **S2（删去第 5 行后重算）**：输入回到前 4 行，分析是"
                 "独立纯计算，不读取 S1 的结论；结果与 S0 完全相同——"
                 "第 4 行在 `4→1` / `4→2` 间仍不可唯一归属，"
                 "不能沿用上一次 `4→A` 的匹配。")
    lines.append("- **失败类别不混记**：oneway 是「无需回复」（协议类别，"
                 "不是失败）；EXCEPTION 回执是「已答复但异常」（占一次答复）；"
                 "截档内无相容回执的 CALL 才记「未答（截档）」；"
                 "证据不足的回复记「归属多解」并列出全部相容归属。")
    lines.append("")
    lines.append("复现：`.venv/bin/python task_59491/reconcile.py`"
                 "（写出 `task_59491/out/result.json` 与 "
                 "`task_59491/out/REPORT.md`）；"
                 "校验：`.venv/bin/python -m pytest task_59491/ -v`。")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    report = analyze_all()
    os.makedirs(OUT_DIR, exist_ok=True)
    json_path = os.path.join(OUT_DIR, "result.json")
    md_path = os.path.join(OUT_DIR, "REPORT.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    markdown = _render_markdown(report)
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(markdown)

    for scenario in report["scenarios"]:
        analysis = scenario["analysis"]
        match_text = ", ".join(
            f"R{r}->Q{q}" for solution in analysis["solutions"]
            for r, q in sorted(solution.items()))
        print(f"[{scenario['id']}] visible={scenario['visible_linenos']} "
              f"solutions={len(analysis['solutions'])} "
              f"matches={match_text}")
        for request in analysis["requests"]:
            print(f"    row {request['lineno']} ({request['conn']}) "
                  f"{request['api']}: {request['status_zh']}")
    print(f"wrote {json_path}")
    print(f"wrote {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
