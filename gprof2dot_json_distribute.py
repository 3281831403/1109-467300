#!/usr/bin/env python3
"""Local distribution port for gprof2dot JSON stack volumes.

The gprof2dot JSON profile format (see schema.json) stores sampled stack
events as ``callchain`` arrays ordered callee-first (the chain head is the
sampled leaf that receives the self cost).  Operations share one source
sampling volume with several teams, but each signed distribution order
(签单) authorizes a different set of original function keys and a different
set of publishable service names.

Deleting unapproved frames straight from a chain fabricates direct calls
that never happened (for example ``F -> R`` when the real stack was
``F -> hidden -> hidden -> R``).  This port instead collapses every
maximal contiguous run of unapproved frames into ONE placeholder node,
so the omitted segment is bridged faithfully:

    visible caller -> placeholder -> visible callee

A placeholder identity is the order-scoped segment signature:

    (order id, segment kind, published visible adjacent endpoints,
     reaches-leaf flag)

Distinct signatures therefore produce distinct placeholder nodes.  A
sample whose every frame is unapproved is routed to the order's approved
fully-hidden node, so the volume total always equals the source total and
every sample cost is booked exactly once.

The emitted document is a plain gprof2dot JSON profile: stock
``gprof2dot -f json`` reads it without any modification.

Subcommands:
    distribute  transform one source volume with one order into a volume
    reconcile   verify a ``distribution/`` tree, regenerate the
                archivist-only reconciliation document and DOT evidence
"""

import argparse
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOL_DIR

ORDER_FORMAT = "gprof2dot-json-distribution-order/1"

# Segment signature kinds.
KIND_BRIDGE = "bridge"        # hidden run bounded by visible frames on both sides
KIND_LEAF = "leaf"            # hidden run contains the sampled leaf, one visible caller
KIND_TAIL = "tail"            # hidden run sits at the outermost caller end
KIND_ALL_HIDDEN = "all-hidden"  # every frame of the event is hidden


def die(message):
    sys.stderr.write("error: %s\n" % message)
    sys.exit(1)


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def dump_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def format_cost(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# ---------------------------------------------------------------------------
# Order (签单) handling
# ---------------------------------------------------------------------------

def validate_order(order):
    if not isinstance(order, dict):
        die("order must be a JSON object")
    for key in ("order_id", "team", "service_names"):
        if key not in order:
            die("distribution order is missing required key %r" % key)
    if not isinstance(order["order_id"], str) or not order["order_id"]:
        die("order_id must be a non-empty string")
    if not isinstance(order["team"], str) or not order["team"]:
        die("team must be a non-empty string")
    services = order["service_names"]
    if not isinstance(services, dict) or not services:
        die("service_names must be a non-empty object mapping original "
            "function names to publishable service names")
    for original, published in services.items():
        if not isinstance(original, str) or not original:
            die("service_names keys must be non-empty strings")
        if not isinstance(published, str) or not published:
            die("service_names value for %r must be a non-empty string" % original)
    placeholder_names = order.get("placeholder_names", {})
    if not isinstance(placeholder_names, dict):
        die("placeholder_names must be an object")
    for signature, published in placeholder_names.items():
        if not isinstance(signature, str) or not isinstance(published, str) or not published:
            die("placeholder_names entries must map signature strings to "
                "non-empty published names")
    fully_hidden = order.get("fully_hidden_service")
    if fully_hidden is not None and (not isinstance(fully_hidden, str) or not fully_hidden):
        die("fully_hidden_service must be a non-empty string")
    return order


def signature_for(kind, callee_published, caller_published):
    """Canonical order-scoped identity of an omitted segment."""
    if kind == KIND_ALL_HIDDEN:
        return KIND_ALL_HIDDEN
    if kind == KIND_LEAF:
        return "%s:%s" % (KIND_LEAF, caller_published)
    if kind == KIND_TAIL:
        return "%s:%s" % (KIND_TAIL, callee_published)
    return "%s:%s->%s" % (KIND_BRIDGE, callee_published, caller_published)


def placeholder_publish_name(order, signature, kind):
    names = order.get("placeholder_names", {})
    if signature in names:
        return names[signature]
    if signature == KIND_ALL_HIDDEN and order.get("fully_hidden_service"):
        return order["fully_hidden_service"]
    team_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", order["team"])
    digest = hashlib.sha1(signature.encode("utf-8")).hexdigest()[:8]
    return "%s.placeholder.%s-%s" % (team_slug, kind, digest)


# ---------------------------------------------------------------------------
# gprof2dot JSON profile validation (subset of schema.json, enforced locally)
# ---------------------------------------------------------------------------

def validate_profile(obj, where):
    if not isinstance(obj, dict):
        die("%s: profile must be a JSON object" % where)
    required = ("version", "costs", "functions", "events")
    for key in required:
        if key not in obj:
            die("%s: profile missing %r" % (where, key))
    if set(obj.keys()) != set(required):
        die("%s: profile has unexpected top-level keys %s"
            % (where, sorted(set(obj.keys()) - set(required))))
    if obj["version"] != 0:
        die("%s: only JSON profile version 0 is supported" % where)
    costs = obj["costs"]
    if not isinstance(costs, list) or not costs:
        die("%s: costs must be a non-empty array" % where)
    for cost_meta in costs:
        if not isinstance(cost_meta, dict) or set(cost_meta.keys()) - {"description", "unit"}:
            die("%s: invalid costs entry %r" % (where, cost_meta))
    functions = obj["functions"]
    if not isinstance(functions, list):
        die("%s: functions must be an array" % where)
    for index, function in enumerate(functions):
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            die("%s: functions[%d] must have a string name" % (where, index))
        if set(function.keys()) - {"name", "module", "process"}:
            die("%s: functions[%d] has unsupported keys" % (where, index))
    for event_index, event in enumerate(obj["events"]):
        if not isinstance(event, dict) or set(event.keys()) != {"callchain", "cost"}:
            die("%s: events[%d] must have exactly callchain and cost"
                % (where, event_index))
        chain = event["callchain"]
        if not isinstance(chain, list) or not chain:
            die("%s: events[%d] callchain must be a non-empty array"
                % (where, event_index))
        for position, function_index in enumerate(chain):
            if isinstance(function_index, bool) or not isinstance(function_index, int):
                die("%s: events[%d] callchain[%d] is not an integer index"
                    % (where, event_index, position))
            if not 0 <= function_index < len(functions):
                die("%s: events[%d] callchain[%d] index %d out of range"
                    % (where, event_index, position, function_index))
        cost = event["cost"]
        if not isinstance(cost, list) or not cost:
            die("%s: events[%d] cost must be a non-empty array" % (where, event_index))
        for value in cost:
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                die("%s: events[%d] cost entries must be finite numbers"
                    % (where, event_index))
    return True


def collect_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from collect_strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from collect_strings(value)


# ---------------------------------------------------------------------------
# Distribution transform
# ---------------------------------------------------------------------------

def account(volume):
    """Mirror JsonParser bookkeeping: head of chain gets self cost; every
    adjacent pair gets the full event cost as the call edge weight."""
    function_count = len(volume["functions"])
    self_cost = [0.0] * function_count
    called = [0] * function_count
    edge_weight = {}
    total = 0.0
    for event in volume["events"]:
        chain = event["callchain"]
        cost = event["cost"][0]
        total += cost
        self_cost[chain[0]] += cost
        called[chain[0]] += 1
        for position in range(len(chain) - 1):
            callee_id = chain[position]
            caller_id = chain[position + 1]
            key = (caller_id, callee_id)
            edge_weight[key] = edge_weight.get(key, 0.0) + cost
    return {"self_cost": self_cost, "called": called, "edges": edge_weight,
            "total": total}


def distribute_volume(source, order):
    """Return (outgoing_volume, transformation_ledger) for one order."""
    validate_order(order)
    validate_profile(source, "source volume")

    source_functions = source["functions"]
    source_names = [function["name"] for function in source_functions]
    approved = order["service_names"]

    # One outgoing service node per approved SOURCE function record.  Using
    # the source record id (not the name) keeps same-named recursion frames
    # as distinct frames; every approved record is renamed to the order's
    # publishable service name.
    visible_output_id = {}
    out_functions = []
    for source_id, original_name in enumerate(source_names):
        if original_name in approved:
            visible_output_id[source_id] = len(out_functions)
            out_functions.append({"name": approved[original_name]})

    placeholder_id = {}
    placeholder_identities = []
    event_rewrites = []
    out_events = []

    for event_index, event in enumerate(source["events"]):
        chain = list(event["callchain"])
        cost = event["cost"][0]
        hidden = [source_names[function_id] not in approved for function_id in chain]

        rewritten = []
        run_records = []
        position = 0
        while position < len(chain):
            if not hidden[position]:
                source_id = chain[position]
                rewritten.append(visible_output_id[source_id])
                position += 1
                continue

            run_start = position
            while position < len(chain) and hidden[position]:
                position += 1
            run_end = position - 1  # inclusive, callee-first chain positions

            reaches_leaf = run_start == 0
            whole_chain_hidden = run_start == 0 and run_end == len(chain) - 1

            callee_published = None
            caller_published = None
            if run_start > 0:
                neighbor_source_id = chain[run_start - 1]
                callee_published = approved[source_names[neighbor_source_id]]
            if run_end + 1 < len(chain):
                neighbor_source_id = chain[run_end + 1]
                caller_published = approved[source_names[neighbor_source_id]]

            if whole_chain_hidden:
                kind = KIND_ALL_HIDDEN
            elif reaches_leaf:
                kind = KIND_LEAF
            elif run_end == len(chain) - 1:
                kind = KIND_TAIL
            else:
                kind = KIND_BRIDGE

            signature = signature_for(kind, callee_published, caller_published)
            if signature not in placeholder_id:
                node_id = len(out_functions)
                published = placeholder_publish_name(order, signature, kind)
                placeholder_id[signature] = node_id
                out_functions.append({"name": published})
                placeholder_identities.append({
                    "signature": signature,
                    "kind": kind,
                    "node_index": node_id,
                    "published_name": published,
                    "reaches_leaf": reaches_leaf,
                    "adjacent_callee_service": callee_published,
                    "adjacent_caller_service": caller_published,
                })

            node_id = placeholder_id[signature]
            rewritten.append(node_id)
            run_records.append({
                "signature": signature,
                "kind": kind,
                "node_index": node_id,
                "chain_positions": [run_start, run_end],
                "source_function_ids": [chain[i] for i in range(run_start, run_end + 1)],
                "original_names": [source_names[chain[i]]
                                   for i in range(run_start, run_end + 1)],
                "reaches_leaf": reaches_leaf,
                "adjacent_callee_service": callee_published,
                "adjacent_caller_service": caller_published,
            })

        out_events.append({"callchain": rewritten, "cost": list(event["cost"])})
        event_rewrites.append({
            "event_index": event_index,
            "cost": cost,
            "source_callchain": chain,
            "source_call_direction": [
                "%s#%d" % (source_names[chain[i]], chain[i])
                for i in range(len(chain) - 1, -1, -1)
            ],
            "rewritten_callchain": rewritten,
            "runs": run_records,
        })

    volume = {
        "version": 0,
        "costs": source.get("costs", [{"description": "samples"}]),
        "functions": out_functions,
        "events": out_events,
    }
    validate_profile(volume, "distributed volume for order %s" % order["order_id"])

    accounting = account(volume)
    node_ledger = []
    for output_id, function in enumerate(out_functions):
        source_ids = [sid for sid, oid in visible_output_id.items() if oid == output_id]
        signature = next((item["signature"] for item in placeholder_identities
                          if item["node_index"] == output_id), None)
        node_ledger.append({
            "output_index": output_id,
            "published_name": function["name"],
            "identity": "placeholder" if signature is not None else "approved-service",
            "signature": signature,
            "source_function_ids": sorted(source_ids),
            "original_names": sorted({source_names[sid] for sid in source_ids}),
            "self_cost": accounting["self_cost"][output_id],
            "called_events": accounting["called"][output_id],
        })

    edge_ledger = []
    for (caller_id, callee_id), weight in sorted(accounting["edges"].items()):
        edge_ledger.append({
            "caller_index": caller_id,
            "callee_index": callee_id,
            "caller_published": out_functions[caller_id]["name"],
            "callee_published": out_functions[callee_id]["name"],
            "weight": weight,
        })

    ledger = {
        "order": {
            "order_format": ORDER_FORMAT,
            "order_id": order["order_id"],
            "team": order["team"],
            "team_title": order.get("team_title", ""),
        },
        "source_total_cost": sum(event["cost"][0] for event in source["events"]),
        "volume_total_cost": accounting["total"],
        "functions": node_ledger,
        "edges": edge_ledger,
        "placeholder_identities": placeholder_identities,
        "event_rewrites": event_rewrites,
    }
    return volume, ledger


# ---------------------------------------------------------------------------
# gprof2dot re-open cross check
# ---------------------------------------------------------------------------

def parse_with_gprof2dot(volume_path):
    sys.path.insert(0, str(REPO_ROOT))
    import gprof2dot  # noqa: E402  (workspace root is the distribution port's home)
    text = Path(volume_path).read_text(encoding="utf-8")
    parser = gprof2dot.JsonParser(io.StringIO(text))
    return gprof2dot, parser.parse()


def gprof_accounting(profile, gprof2dot_module):
    self_event = gprof2dot_module.SAMPLES
    edge_event = gprof2dot_module.SAMPLES2
    self_cost = {}
    called = {}
    for function_id, function in profile.functions.items():
        self_cost[function_id] = function[self_event]
        called[function_id] = function.called if function.called is not None else 0
    edges = {}
    for function in profile.functions.values():
        for callee_id, call in function.calls.items():
            edges[(function.id, callee_id)] = call[edge_event]
    return {"self_cost": self_cost, "called": called, "edges": edges,
            "total": profile[self_event]}


# ---------------------------------------------------------------------------
# Markdown reconciliation rendering
# ---------------------------------------------------------------------------

def md_table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def render_reconciliation_md(recon):
    out = []
    out.append("# 原样本核对（本机档案员专用）")
    out.append("")
    out.append("> **密级：仅本机档案员留存，禁止随签单外发。** 本文件含原始函数键与"
               "签单别名映射；两个团队拿到的只有 `volumes/*.json` 外发卷与图例。")
    out.append("")
    out.append("- 生成工具：`gprof2dot_json_distribute.py reconcile`")
    out.append("- 生成时间（UTC）：%s" % recon["generated_at"])
    out.append("- 源采样卷：`%s`" % recon["source"]["path"])
    out.append("- 源总成本：**%s %s**（%d 条样本事件）"
               % (format_cost(recon["source"]["total_cost"]),
                  recon["source"].get("cost_unit", "samples"),
                  recon["source"]["event_count"]))
    out.append("")
    out.append("## 1. 原始样本账（成本只记一次）")
    out.append("")
    source_rows = []
    for event in recon["source"]["events"]:
        direction = " → ".join(event["call_direction"])
        source_rows.append([
            event["index"],
            format_cost(event["cost"]),
            "`%s`" % direction,
            "`%s`" % event["leaf_frame"],
            ", ".join("`%s→%s` w=%s" % (e["caller"], e["callee"], format_cost(e["weight"]))
                      for e in event["edges"]),
        ])
    out.append(md_table(["#", "原成本", "真实调用方向（含被隐去帧）", "叶自耗时归属", "栈边权重"],
                        source_rows))
    out.append("")
    out.append("每条事件的成本在源卷中只进入链首叶帧的自耗时一次；沿栈各边携带同额"
               "权重是 gprof2dot JSON 栈档的既有记账方式，不构成第二条成本账。")
    out.append("")

    for dist in recon["distributions"]:
        out.append("## 2. 签单 %s（团队 `%s`）" % (dist["order_id"], dist["team"]))
        out.append("")
        if dist.get("team_title"):
            out.append("签单说明：%s" % dist["team_title"])
            out.append("")
        out.append("- 签单文件：`%s`" % dist["order_path"])
        out.append("- 外发样本卷：`%s`" % dist["volume_path"])
        out.append("- 总成本核对：源 %s ＝ 外发事件合计 %s ＝ 普通 gprof2dot 解析总量 %s：**%s**"
                   % (format_cost(dist["source_total"]),
                      format_cost(dist["volume_event_total"]),
                      format_cost(dist["gprof_total"]),
                      "一致" if dist["totals_match"] else "不一致！"))
        out.append("- 重跑分发与已交付卷逐字节语义一致：**%s**"
                   % ("是" if dist["fresh_build_matches_shipped"] else "否"))
        out.append("- schema.json 校验：**%s**；普通 gprof2dot 可读：**%s**"
                   % ("通过" if dist["schema_valid"] else "失败",
                      "通过" if dist["gprof_readable"] else "失败"))
        leaked = dist["hidden_keys_leaked"]
        out.append("- 外发卷残留被隐去函数键：**%s**"
                   % ("无" if not leaked else ", ".join("`%s`" % name for name in leaked)))
        out.append("")
        out.append("### 2.1 节点账（采样自耗时）")
        out.append("")
        node_rows = []
        for node in dist["nodes"]:
            original = ", ".join("`%s`" % name for name in node["original_names"]) or "—"
            identity = "批准服务" if node["identity"] == "approved-service" else "占位节点"
            node_rows.append([
                node["output_index"],
                "`%s`" % node["published_name"],
                identity,
                original,
                format_cost(node["self_cost"]),
                node["called_events"],
            ])
        out.append(md_table(["外发索引", "卷内服务名", "身份", "对应原始帧", "自耗时", "链首计数"],
                            node_rows))
        out.append("")
        out.append("### 2.2 直调与占位边账（权重）")
        out.append("")
        edge_rows = []
        for edge in dist["edges"]:
            edge_rows.append([
                "`%s`" % edge["caller_published"],
                "`%s`" % edge["callee_published"],
                format_cost(edge["weight"]),
                "%d→%d" % (edge["caller_index"], edge["callee_index"]),
            ])
        out.append(md_table(["调用方（外发名）", "被调方（外发名）", "边权重", "索引对"],
                            edge_rows))
        out.append("")
        out.append("### 2.3 占位节点身份（签单身份不同即不同节点）")
        out.append("")
        ph_rows = []
        for item in dist["placeholder_identities"]:
            ph_rows.append([
                item["node_index"],
                "`%s`" % item["published_name"],
                item["kind"],
                "是" if item["reaches_leaf"] else "否",
                "`%s`" % (item["adjacent_callee_service"] or "∅"),
                "`%s`" % (item["adjacent_caller_service"] or "∅"),
                "`%s`" % item["signature"],
            ])
        out.append(md_table(["索引", "占位公开服务名", "段类型", "到叶",
                             "可见被调邻端", "可见主调邻端", "身份签名"], ph_rows))
        out.append("")
        out.append("### 2.4 逐条样本改写")
        out.append("")
        rewrite_rows = []
        for rewrite in dist["event_rewrites"]:
            runs = "; ".join(
                "%s→节点%d（%s）" % (",".join(run["original_names"]), run["node_index"], run["kind"])
                for run in rewrite["runs"]) or "无省略段（全可见）"
            rewrite_rows.append([
                rewrite["event_index"],
                format_cost(rewrite["cost"]),
                " → ".join(rewrite["source_call_direction"]),
                rewrite["rewritten_callchain"],
                runs,
            ])
        out.append(md_table(["#", "成本", "原始调用方向", "外发 callchain（被调→主调）", "省略段归并"],
                            rewrite_rows))
        out.append("")
        failed_checks = [check for check in dist["checks"] if not check["ok"]]
        out.append("### 2.5 本机核对项")
        out.append("")
        for check in dist["checks"]:
            out.append("- [%s] %s%s"
                       % ("x" if check["ok"] else " ", check["name"],
                          (" — " + check["detail"]) if check.get("detail") else ""))
        out.append("")
        if failed_checks:
            out.append("**存在未通过核对项，禁止分发该卷。**")
            out.append("")

    out.append("## 3. 跨团队归一化总量")
    out.append("")
    total_rows = [[item["team"], "`%s`" % item["volume_path"],
                   format_cost(item["gprof_total"])]
                  for item in recon["distributions"]]
    out.append(md_table(["签单团队", "外发卷", "gprof2dot 解析 SAMPLES 总量"], total_rows))
    out.append("")
    out.append("源总成本为 **%s**；两份外发卷（含全隐节点承接的全不批准样本）解析总量均为 "
               "**%s**。两个团队的百分比都以同一源总量归一化，不会各自按可见部分除。"
               % (format_cost(recon["source"]["total_cost"]),
                  format_cost(recon["source"]["total_cost"])))
    out.append("")
    out.append("## 4. 题面锚点（甲签单 `%s`，F/R 均可见）"
               % recon["anchor_order_id"])
    out.append("")
    anchor_rows = []
    for item in recon.get("anchor_checks", []):
        anchor_rows.append(["PASS" if item["ok"] else "FAIL", item["name"], item.get("detail", "")])
    if anchor_rows:
        out.append(md_table(["结果", "锚点", "实测"], anchor_rows))
        out.append("")
    out.append("## 5. 全局核对")
    out.append("")
    global_rows = [["PASS" if item["ok"] else "FAIL", item["name"], item.get("detail", "")]
                   for item in recon.get("global_checks", [])
                   if not item["name"].startswith("锚点:")]
    if global_rows:
        out.append(md_table(["结果", "核对项", "实测"], global_rows))
        out.append("")
    out.append("## 6. 普通 gprof2dot 重开方式")
    out.append("")
    out.append("```bash")
    out.append("# 全量节点/边并显示原始自耗时计数（证据 DOT 已生成在 evidence/）")
    out.append(".venv/bin/python gprof2dot.py -f json -n0 -e0 --show-samples \\")
    out.append("    -o distribution/evidence/alpha.full.dot distribution/volumes/alpha.json")
    out.append("# 默认阈值的普通打开方式同样可用")
    out.append(".venv/bin/python gprof2dot.py -f json distribution/volumes/alpha.json | head")
    out.append("```")
    out.append("")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# reconcile command
# ---------------------------------------------------------------------------

def run_gprof2dot_dot(volume_path, dot_path, extra_args=None):
    command = [sys.executable, str(REPO_ROOT / "gprof2dot.py"), "-f", "json"]
    command += extra_args or ["-n", "0", "-e", "0", "--show-samples"]
    command += ["-o", str(dot_path), str(volume_path)]
    proc = subprocess.run(command, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr, command


def cmd_reconcile(args):
    root = Path(args.root).resolve()
    source_path = root / "source" / "sampling-volume.json"
    orders_dir = root / "orders"
    volumes_dir = root / "volumes"
    archive_dir = root / "archive"
    evidence_dir = root / "evidence"
    archive_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    report_lines = []
    all_ok = True
    global_checks = []

    def log(line=""):
        report_lines.append(line)
        print(line)

    def global_check(name, ok, detail=""):
        global_checks.append({"name": name, "ok": bool(ok), "detail": detail})
        nonlocal all_ok
        if not ok:
            all_ok = False
        log("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           (" — " + detail) if detail else ""))

    log("== gprof2dot JSON distribution reconcile ==")
    log("root: %s" % root)
    log("time (UTC): %s" % datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    source = load_json(source_path)
    validate_profile(source, str(source_path))
    source_account = account(source)
    log("source volume: %s" % source_path.relative_to(REPO_ROOT))
    log("source total cost: %s; events: %d; functions: %d"
        % (format_cost(source_account["total"]), len(source["events"]),
           len(source["functions"])))

    # Archivist source ledger with original keys.
    source_events = []
    for event_index, event in enumerate(source["events"]):
        chain = event["callchain"]
        cost = event["cost"][0]
        names = [source["functions"][i]["name"] for i in chain]
        edges = []
        for position in range(len(chain) - 1):
            edges.append({
                "caller": "%s#%d" % (names[position + 1], chain[position + 1]),
                "callee": "%s#%d" % (names[position], chain[position]),
                "weight": cost,
            })
        source_events.append({
            "index": event_index,
            "cost": cost,
            "callchain_indices": chain,
            "call_direction": ["%s#%d" % (names[i], chain[i])
                               for i in range(len(chain) - 1, -1, -1)],
            "leaf_frame": "%s#%d" % (names[0], chain[0]),
            "self_charge": {"frame": "%s#%d" % (names[0], chain[0]), "cost": cost},
            "edges": edges,
        })

    order_paths = sorted(orders_dir.glob("order-*.json"))
    if not order_paths:
        die("no order files (order-*.json) found in %s" % orders_dir)

    distributions = []
    for order_path in order_paths:
        order = load_json(order_path)
        validate_order(order)
        team = order["team"]
        volume_path = volumes_dir / ("%s.json" % team)
        if order.get("volume"):
            volume_path = (root / order["volume"]).resolve()
        log("")
        log("-- order %s (team=%s) --" % (order["order_id"], team))
        log("order: %s" % order_path.relative_to(REPO_ROOT))
        log("volume: %s" % volume_path.relative_to(REPO_ROOT))

        checks = []

        def check(name, ok, detail=""):
            checks.append({"name": name, "ok": bool(ok), "detail": detail})
            nonlocal all_ok
            if not ok:
                all_ok = False
            log("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                               (" — " + detail) if detail else ""))

        shipped = load_json(volume_path)
        schema_ok = True
        try:
            validate_profile(shipped, str(volume_path))
        except SystemExit:
            schema_ok = False
        check("外发卷符合 schema.json 结构", schema_ok)

        fresh_volume, ledger = distribute_volume(source, order)
        fresh_matches = fresh_volume == shipped
        check("按签单重跑生成的卷与已交付卷一致", fresh_matches,
              "" if fresh_matches else "run distribute to regenerate")

        order_source_names = [f["name"] for f in source["functions"]]
        hidden_names = {name for name in order_source_names
                        if name not in order["service_names"]}
        leaked = sorted({string for string in collect_strings(shipped)
                         if string in hidden_names})
        check("外发卷不含被隐去的原始函数键", not leaked,
              "leaked: %s" % ", ".join(leaked) if leaked else "%d hidden keys withheld"
              % len(hidden_names))

        allowed_names = set(order["service_names"].values())
        allowed_names.update(item["published_name"]
                             for item in ledger["placeholder_identities"])
        bad_names = [f["name"] for f in shipped["functions"] if f["name"] not in allowed_names]
        check("卷内所有服务名均由签单授权", not bad_names,
              ", ".join(bad_names) if bad_names else "%d published nodes"
              % len(shipped["functions"]))

        my_account = account(shipped)
        totals_match = my_account["total"] == source_account["total"]
        check("每条样本成本只记一次且总量等于源总成本", totals_match,
              "volume total=%s source total=%s"
              % (format_cost(my_account["total"]), format_cost(source_account["total"])))

        gprof_readable = True
        gprof_total = None
        gprof_self = {}
        gprof_edges = {}
        gprof_error = ""
        try:
            gprof_module, profile = parse_with_gprof2dot(volume_path)
            gaccount = gprof_accounting(profile, gprof_module)
            gprof_total = gaccount["total"]
            gprof_self = gaccount["self_cost"]
            gprof_edges = {("%d->%d" % (c, e)): w for (c, e), w in gaccount["edges"].items()}
            if gprof_total != my_account["total"]:
                gprof_readable = False
                gprof_error = "gprof total %s != accounting %s" % (gprof_total, my_account["total"])
            for node in ledger["functions"]:
                oid = node["output_index"]
                if gprof_self.get(oid) != node["self_cost"]:
                    gprof_readable = False
                    gprof_error = "node %d self mismatch gprof=%s ledger=%s" % (
                        oid, gprof_self.get(oid), node["self_cost"])
            for edge in ledger["edges"]:
                key = (edge["caller_index"], edge["callee_index"])
                if gaccount["edges"].get(key) != edge["weight"]:
                    gprof_readable = False
                    gprof_error = "edge %s mismatch" % (key,)
        except Exception as exc:  # noqa: BLE001 - report any reopen failure
            gprof_readable = False
            gprof_error = repr(exc)
        check("普通 gprof2dot -f json 可重读且账目一致", gprof_readable, gprof_error)

        # Distinct placeholder signatures must map to distinct nodes; same
        # signature must share one node.
        signature_nodes = {}
        identity_collision = False
        for item in ledger["placeholder_identities"]:
            previous = signature_nodes.get(item["signature"])
            if previous is not None and previous != item["node_index"]:
                identity_collision = True
            signature_nodes[item["signature"]] = item["node_index"]
        node_to_signatures = {}
        for signature, node_id in signature_nodes.items():
            node_to_signatures.setdefault(node_id, []).append(signature)
        merged_distinct = all(len(sigs) == 1 for sigs in node_to_signatures.values())
        check("占位身份与节点一一对应（不同签单身份分节点）",
              not identity_collision and merged_distinct,
              "%d distinct placeholder identities -> %d placeholder nodes"
              % (len(signature_nodes), len(node_to_signatures)))

        # Recursion guard: same approved original name backed by distinct
        # source records must survive as distinct output frames.
        duplicate_name_source_ids = {}
        for sid, name in enumerate(order_source_names):
            if name in order["service_names"]:
                duplicate_name_source_ids.setdefault(name, []).append(sid)
        recursion_preserved = True
        recursion_detail = "no duplicate approved symbol records in source"
        for name, sids in duplicate_name_source_ids.items():
            if len(sids) >= 2:
                mapped_out = []
                for node in ledger["functions"]:
                    if node["identity"] == "approved-service" and \
                            any(sid in node["source_function_ids"] for sid in sids):
                        mapped_out.append(node["output_index"])
                if len(set(mapped_out)) != len(mapped_out):
                    recursion_preserved = False
                recursion_detail = "symbol %r source records %s -> output frames %s" % (
                    name, sids, mapped_out)
                # There must be an edge connecting two distinct same-label
                # frames when a recursive chain uses both depths.
                same_label_edges = [e for e in ledger["edges"]
                                    if e["caller_published"] == order["service_names"][name]
                                    and e["callee_published"] == order["service_names"][name]
                                    and e["caller_index"] != e["callee_index"]]
                if sids and any(True for ev in source["events"]
                                if name in [source_source_name for source_source_name in
                                            [source["functions"][i]["name"] for i in ev["callchain"]]]
                                and len([i for i in ev["callchain"]
                                         if source["functions"][i]["name"] == name]) >= 2):
                    if not same_label_edges:
                        recursion_preserved = False
                        recursion_detail += "; missing same-name recursion edge"
        check("同名递归符号保留为不同栈帧（不按名并帧）", recursion_preserved, recursion_detail)

        # Produce ordinary-gprof2dot DOT evidence (full and default thresholds).
        dot_full = evidence_dir / ("%s.full.dot" % team)
        rc, out_err, err_err, command = run_gprof2dot_dot(volume_path, dot_full)
        check("gprof2dot 导出全量 DOT 证据 (%s)" % dot_full.name, rc == 0,
              (err_err.strip().splitlines()[-1] if err_err.strip() and rc != 0
               else "returncode=0, %d nodes / %d edges"
               % (len(shipped["functions"]), len(shipped["events"]))))
        dot_default = evidence_dir / ("%s.default.dot" % team)
        rc_default, _, err_default, command_default = run_gprof2dot_dot(
            volume_path, dot_default, extra_args=[])
        check("gprof2dot 默认参数普通打开成功 (%s)" % dot_default.name, rc_default == 0,
              err_default.strip().splitlines()[-1] if rc_default != 0 else "default thresholds")

        distributions.append({
            "order": ledger["order"],
            "order_id": order["order_id"],
            "team": team,
            "team_title": order.get("team_title", ""),
            "order_path": str(order_path.relative_to(root)),
            "volume_path": str(volume_path.relative_to(root)),
            "source_total": ledger["source_total_cost"],
            "volume_event_total": ledger["volume_total_cost"],
            "gprof_total": gprof_total if gprof_total is not None else None,
            "totals_match": totals_match and gprof_total == source_account["total"],
            "fresh_build_matches_shipped": fresh_matches,
            "schema_valid": schema_ok,
            "gprof_readable": gprof_readable,
            "hidden_keys_leaked": leaked,
            "nodes": ledger["functions"],
            "edges": ledger["edges"],
            "placeholder_identities": ledger["placeholder_identities"],
            "event_rewrites": ledger["event_rewrites"],
            "checks": checks,
            "gprof_edge_index": gprof_edges,
        })

    # Source baseline DOT, exported once for the archivist comparison.
    source_dot = evidence_dir / "source.full.dot"
    rc_source, _, err_source, _ = run_gprof2dot_dot(source_path, source_dot)
    global_check("源卷 gprof2dot 导出基线 DOT (%s)" % source_dot.name, rc_source == 0,
                 err_source.strip().splitlines()[-1] if rc_source != 0 else "source baseline")

    # Headline anchors for the canonical F/R scenario (alpha order).
    anchor_order_id = "SIGN-59389-ALPHA"
    alpha = next((d for d in distributions if d["order_id"] == anchor_order_id), None)
    anchor_checks = []
    anchor_lines = []
    if alpha is not None:
        nodes_by_original = {}
        for node in alpha["nodes"]:
            for sid in node["source_function_ids"]:
                nodes_by_original[sid] = node
        r_core = nodes_by_original.get(1)  # source function id 1 = canonical R
        f_node = nodes_by_original.get(0)  # source function id 0 = F
        leaf_ph = next((n for n in alpha["nodes"]
                        if n["identity"] == "placeholder" and n["signature"] == "leaf:alpha.service.entry"), None)
        bridge_ph = next((n for n in alpha["nodes"]
                          if n["identity"] == "placeholder"
                          and n["signature"].startswith(KIND_BRIDGE + ":")), None)
        direct_fr = next((e for e in alpha["edges"]
                          if f_node is not None and r_core is not None
                          and e["caller_index"] == f_node["output_index"]
                          and e["callee_index"] == r_core["output_index"]), None)
        bridge_f = next((e for e in alpha["edges"]
                         if bridge_ph is not None and f_node is not None
                         and e["caller_index"] == f_node["output_index"]
                         and e["callee_index"] == bridge_ph["output_index"]), None)
        bridge_r = next((e for e in alpha["edges"]
                         if bridge_ph is not None and r_core is not None
                         and e["caller_index"] == bridge_ph["output_index"]
                         and e["callee_index"] == r_core["output_index"]), None)
        rec_edge = next((e for e in alpha["edges"]
                        if e["caller_published"] == "alpha.service.handler"
                        and e["callee_published"] == "alpha.service.handler"
                        and e["caller_index"] != e["callee_index"]), None)
        anchor_specs = [
            ("成本 3 的样本 F 直连 R，直连边权重恰为 3",
             direct_fr is not None and direct_fr["weight"] == 3,
             "F→R weight=%s" % (direct_fr["weight"] if direct_fr else "missing")),
            ("成本 3+5 两份样本计入 R 自耗时 = 8",
             r_core is not None and r_core["self_cost"] == 8,
             "R core self=%s" % (r_core["self_cost"] if r_core else "missing")),
            ("成本 5 的两不可见帧归并为桥接占位，F→占位 与 占位→R 各 5",
             bridge_f is not None and bridge_r is not None
             and bridge_f["weight"] == 5 and bridge_r["weight"] == 5,
             "F→P=%s, P→R=%s" % (bridge_f["weight"] if bridge_f else None,
                                  bridge_r["weight"] if bridge_r else None)),
            ("成本 2 的不可见叶归并为叶占位，其自耗时=2，F 自耗时=0",
             leaf_ph is not None and leaf_ph["self_cost"] == 2
             and f_node is not None and f_node["self_cost"] == 0,
             "leaf P self=%s, F self=%s" % (leaf_ph["self_cost"] if leaf_ph else None,
                                             f_node["self_cost"] if f_node else None)),
            ("桥接占位与叶占位身份不同、节点不同",
             bridge_ph is not None and leaf_ph is not None
             and bridge_ph["output_index"] != leaf_ph["output_index"],
             "bridge node=%s leaf node=%s" % (bridge_ph["output_index"] if bridge_ph else None,
                                               leaf_ph["output_index"] if leaf_ph else None)),
            ("递归：两个同名 R 源帧保留为两个不同服务节点并有同名边",
             rec_edge is not None and rec_edge["weight"] == 4,
             "same-name recursion edge weight=%s" % (rec_edge["weight"] if rec_edge else "missing")),
            ("甲卷总量等于源总成本 20（含递归 4 与全隐样本 6）",
             alpha["gprof_total"] == 20 and alpha["totals_match"],
             "alpha gprof total=%s" % alpha["gprof_total"]),
        ]
        for name, ok, detail in anchor_specs:
            anchor_checks.append({"name": name, "ok": bool(ok), "detail": detail})
            global_check("锚点: " + name, ok, detail)
            anchor_lines.append("%s %s（%s）" % ("PASS" if ok else "FAIL", name, detail))

    cross_total_ok = all(d["gprof_total"] == source_account["total"] for d in distributions)
    global_check("两份外发卷与源卷归一化总量一致（全隐样本经全隐节点核入）", cross_total_ok,
                 "source=%s; volumes=%s" % (
                     format_cost(source_account["total"]),
                     {d["team"]: format_cost(d["gprof_total"]) for d in distributions}))

    recon = {
        "document": "original-sample-reconciliation",
        "classification": "ARCHIVIST-ONLY - do not distribute",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": "gprof2dot_json_distribute.py",
        "source": {
            "path": str(source_path.relative_to(root)),
            "total_cost": source_account["total"],
            "cost_unit": (source.get("costs") or [{}])[0].get("unit", "samples"),
            "event_count": len(source["events"]),
            "function_count": len(source["functions"]),
            "functions": [{"id": i, "name": f["name"]}
                          for i, f in enumerate(source["functions"])],
            "events": source_events,
        },
        "distributions": [{k: v for k, v in d.items() if k != "gprof_edge_index"}
                          for d in distributions],
        "global_checks": global_checks,
        "anchor_checks": anchor_checks,
        "cross_team_totals": {
            "source": source_account["total"],
            **{d["team"]: d["gprof_total"] for d in distributions},
            "all_match": cross_total_ok,
        },
        "anchor_order_id": anchor_order_id,
        "anchor_lines": anchor_lines,
    }
    recon_json_path = archive_dir / "original-reconciliation.json"
    dump_json(recon_json_path, recon)
    recon_md_path = archive_dir / "original-reconciliation.md"
    recon_md_path.write_text(render_reconciliation_md(recon), encoding="utf-8")
    report_path = evidence_dir / "verification-report.txt"
    log("")
    log("archivist reconciliation written:")
    log("  %s" % recon_json_path.relative_to(REPO_ROOT))
    log("  %s" % recon_md_path.relative_to(REPO_ROOT))

    log("")
    log("report: %s" % report_path.relative_to(REPO_ROOT))
    log("RESULT: %s" % ("ALL CHECKS PASSED" if all_ok else "CHECKS FAILED"))
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    if not all_ok:
        sys.exit(1)


def cmd_distribute(args):
    source = load_json(args.source)
    order = load_json(args.order)
    volume, ledger = distribute_volume(source, order)
    dump_json(args.output, volume)
    if args.ledger:
        dump_json(args.ledger, ledger)
    accounting = account(volume)
    summary = {
        "order_id": order["order_id"],
        "team": order["team"],
        "output": str(args.output),
        "function_count": len(volume["functions"]),
        "event_count": len(volume["events"]),
        "total_cost": accounting["total"],
        "placeholder_nodes": [
            {"index": item["node_index"], "name": item["published_name"],
             "signature": item["signature"]}
            for item in ledger["placeholder_identities"]
        ],
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="gprof2dot_json_distribute.py",
        description="Local distribution port for gprof2dot JSON stack volumes.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_dist = sub.add_parser("distribute", help="build one team volume from one order")
    p_dist.add_argument("--source", required=True, help="source gprof2dot JSON volume")
    p_dist.add_argument("--order", required=True, help="signed distribution order JSON")
    p_dist.add_argument("--output", required=True, help="outgoing gprof2dot JSON volume")
    p_dist.add_argument("--ledger", help="optional transformation ledger JSON path")
    p_dist.set_defaults(func=cmd_distribute)

    p_rec = sub.add_parser("reconcile", help="verify distribution tree and write archive")
    p_rec.add_argument("--root", default=str(TOOL_DIR / "distribution"),
                       help="distribution tree root [default: %(default)s]")
    p_rec.set_defaults(func=cmd_reconcile)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
