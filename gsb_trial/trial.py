#!/usr/bin/env python3
"""
GSB1109-PERSONAL-62716 封存支路试算回放
========================================

场景：合作仓把“原始值（封存，按原位置登记）”和“公开值”放在同一棵树里。
本脚本只用仓库自带的原版 dpath 2.2.0 做“查（get/search/match）”和
“更正（new/set）”，所有操作都在内存深拷贝上进行，绝不触碰任何真实业务库。

运行：
    .venv/bin/python gsb_trial/trial.py
    .venv/bin/python gsb_trial/trial.py > gsb_trial/evidence.txt 2>&1

节点计数口径（题面规定）：根、每个对象(dict)或列表(list)、每个标量
(str/int/float/bool/None)各记 1 个节点；字典的字符串键只是边标签，不另计节点。
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE))

import dpath  # noqa: E402
from dpath import segments  # noqa: E402
from dpath.exceptions import PathNotFound  # noqa: E402

PATCH = "TRIAL-PATCH"

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [ASSERT PASS] {name}")
    else:
        FAIL += 1
        print(f"  [ASSERT FAIL] {name} {detail}")


def node_breakdown(tree: Any) -> list[tuple[list[Any], str, Any]]:
    """返回每个值节点的 (路径, 种类, 值)，路径中的列表位置用物理 int。"""
    rows: list[tuple[list[Any], str, Any]] = []

    def visit(value: Any, path: tuple[Any, ...], is_root: bool = False) -> None:
        if is_root:
            kind = "root:" + ("dict" if isinstance(value, dict) else
                             "list" if isinstance(value, list) else type(value).__name__)
        elif isinstance(value, list):
            kind = "list"
        elif isinstance(value, dict):
            kind = "dict"
        elif value is None:
            kind = "scalar:null"
        else:
            kind = f"scalar:{type(value).__name__}"
        shown = f"<{kind}>" if isinstance(value, (dict, list)) else repr(value)
        rows.append((list(path), kind, shown))
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, path + (key,))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, path + (index,))

    visit(tree, (), is_root=True)
    return rows


def count_nodes(tree: Any) -> int:
    return len(node_breakdown(tree))


def print_tree_nodes(title: str, tree: Any) -> int:
    rows = node_breakdown(tree)
    print(f"\n  --- 原树节点清单：{title}（共 {len(rows)} 节点）---")
    for path, kind, shown in rows:
        print(f"    node {kind:<14} @ {path if path else ['<root>']} = {shown}")
    return len(rows)


def split_glob(glob: Any) -> list[Any]:
    return dpath._split_path(glob, "/") if isinstance(glob, str) else list(glob)


def matched_arrays(tree: Any, glob: Any) -> list[dict[str, Any]]:
    """用与 dpath.set/get 完全相同的 walk+match，列出 glob 命中的全部段数组。"""
    globlist = split_glob(glob)
    hits: list[dict[str, Any]] = []
    for raw_segments, value in segments.walk(tree):
        if segments.match(raw_segments, globlist):
            hits.append({
                "raw": tuple(raw_segments),
                "array": [segments.int_str(s) for s in raw_segments],
                "value": value,
            })
    return hits


def get_at(tree: Any, array: tuple[Any, ...] | list[Any]) -> Any:
    return dpath.get(tree, list(array))


def normalize_raw(raw: tuple[Any, ...]) -> tuple[Any, ...]:
    """把 walk 路径里的 ListIndex 归一成普通 int，便于与封存段数组比较。"""
    return tuple(int(segment) if isinstance(segment, int) else segment for segment in raw)


def classify(hits: list[dict[str, Any]], sealed: set[tuple[Any, ...]]) -> list[str]:
    """把命中段数组按“封存原位置”分类，返回真正落到封存项的数组（字符串化形式）。"""
    landed: list[str] = []
    for hit in hits:
        key = tuple(hit["array"])
        raw_key = normalize_raw(hit["raw"])
        if key in sealed or raw_key in sealed:
            landed.append("/".join(str(x) for x in hit["array"]))
    return landed


def snapshot_sealed(tree: Any, sealed: set[tuple[Any, ...]]) -> dict[tuple[Any, ...], Any]:
    return {arr: get_at(tree, arr) for arr in sealed}


def report_matches(label: str, hits: list[dict[str, Any]], sealed: set[tuple[Any, ...]]) -> None:
    print(f"  匹配段数组（{label}）共 {len(hits)} 条：")
    for hit in hits:
        key = tuple(hit["array"])
        is_sealed = key in sealed or normalize_raw(hit["raw"]) in sealed
        tag = "★★★ 落到封存项" if is_sealed else "合法/新建件"
        raw_repr = "[" + ", ".join(repr(s) for s in hit["raw"]) + "]"
        print(f"    - 段数组(字面) {hit['array']}  原始段 {raw_repr}  "
              f"值={hit['value']!r}  => {tag}")


def section(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


# ---------------------------------------------------------------------------
# 案例 R0：审批时允许的起始形状 —— 收件箱是序列，只准改物理位置 0
# ---------------------------------------------------------------------------
def case_R0_approved_sequence_inbox() -> None:
    section("案例 R0【可复用·审批允许的起始形状】收件箱=序列，物理位置 0")
    tree = {"inbox": [{"code": "PUBLIC-INBOX-0"}]}
    sealed: set[tuple[Any, ...]] = set()  # 该审批基线树内没有封存项
    n = print_tree_nodes("R0 审批基线 T_seq0", tree)
    check("R0 最小节点数=4（根+列表+元素对象+标量）", n == 4, f"actual={n}")

    original = copy.deepcopy(tree)
    changed = dpath.set(tree, "inbox/0/code", PATCH)
    print(f"  审批调用 dpath.set(T, 'inbox/0/code', {PATCH!r}) -> changed={changed}")
    hits = matched_arrays(original, "inbox/0/code")
    report_matches("审批前原树", hits, sealed)
    check("R0 仅命中 1 条且为 ListIndex 物理 0",
          len(hits) == 1 and isinstance(hits[0]["raw"][1], segments.ListIndex)
          and int(hits[0]["raw"][1]) == 0,
          str([h["raw"] for h in hits]))
    check("R0 写到序列物理位置 0", tree["inbox"][0]["code"] == PATCH)
    check("R0 字符串键 '0' 未被当作字典键（inbox 是 list）",
          isinstance(tree["inbox"], list) and len(tree["inbox"]) == 1)


# ---------------------------------------------------------------------------
# 案例 C2：不能复用审批形状 —— 收件箱是字典，字符串键 "0" 即封存原位置
# ---------------------------------------------------------------------------
def case_C2_dict_inbox_string_zero() -> None:
    section("案例 C2【不可复用·逐项反例】收件箱=字典，字符串键 '0' 命中封存位")
    tree = {"inbox": {"0": {"code": "SEALED-INBOX-0"}}}
    sealed = {("inbox", "0", "code")}
    n = print_tree_nodes("C2 字典收件箱 T_dict0", tree)
    check("C2 最小节点数=4（根+inbox 对象+键'0'对象+code 标量）", n == 4, f"actual={n}")

    print(f"  封存规则（按原位置登记）: {sorted(sealed)}")
    print("  查：dpath.get(T, 'inbox/0/code') =",
          repr(dpath.get(tree, "inbox/0/code")))
    check("C2 查得到封存原值", dpath.get(tree, "inbox/0/code") == "SEALED-INBOX-0")

    hits = matched_arrays(tree, ["inbox", "0", "code"])
    report_matches("更正前", hits, sealed)
    landed = classify(hits, sealed)
    check("C2 同一审批段数组确实匹配封存段数组", landed == ["inbox/0/code"], str(landed))

    before = snapshot_sealed(tree, sealed)
    changed = dpath.set(tree, ["inbox", "0", "code"], PATCH)
    after = snapshot_sealed(tree, sealed)
    print(f"  更正：dpath.set(T, ['inbox','0','code'], {PATCH!r}) -> changed={changed}")
    print(f"  封存项前={before} 后={after}")
    check("C2 changed==1", changed == 1)
    check("C2 封存项被实际改写", after[("inbox", "0", "code")] == PATCH)
    check("C2 落点段数组为字符串 ['inbox','0','code']（字典键，非物理下标）",
          list(tree["inbox"].keys()) == ["0"] and tree["inbox"]["0"]["code"] == PATCH)

    # 根因：match 明确不区分 list 下标 0 与 dict 键 '0'
    from_list_path = ("inbox", segments.ListIndex(0, 1), "code")
    from_dict_path = ("inbox", "0", "code")
    glob = ("inbox", "0", "code")
    check("C2 根因 match：ListIndex(0) 与字符串 '0' 对同一 glob 都命中",
          segments.match(from_list_path, glob) and segments.match(from_dict_path, glob))


# ---------------------------------------------------------------------------
# 案例 C1：旧补单两笔 —— 第一笔把显式 null 终点键建成新对象，
# 第二笔带 ** 的补写沿同一字面尾段写到同名封存位（全局最小 3 节点）
# ---------------------------------------------------------------------------
def case_C1_old_order_two_entries_min3() -> None:
    section("案例 C1【可复用审批起始形状·旗舰】旧补单两笔 + ** 跨同名封存位（3 节点最小）")
    tree = {"OLD-001": None, "code": "SEALED-ROOT-CODE"}
    sealed = {("code",)}  # 原树按位置封存的根级同名列（** 零段坍缩后命中）
    n = print_tree_nodes("C1 全局最小桥接树 T3", tree)
    check("C1 节点数=3（根 + 显式 null 标量 + 封存标量），为该模式全局最小",
          n == 3, f"actual={n}")

    work = copy.deepcopy(tree)
    sealed_before = snapshot_sealed(work, sealed)

    print("  前一笔更改（旧补单·第一笔，new 为非 glob 字面路径）：")
    print("    dpath.new(T, ['OLD-001'], {'code': 'PUB-OLD-001'})")
    dpath.new(work, ["OLD-001"], {"code": "PUB-OLD-001"})
    print("  第一笔后树 =", json.dumps(work, ensure_ascii=False, default=str))
    check("C1 第一笔把原显式 null 终点键 OLD-001 改写为新对象",
          work["OLD-001"] == {"code": "PUB-OLD-001"})

    glob2 = ["**", "code"]
    hits = matched_arrays(work, glob2)
    report_matches("第二笔更正前（对象已创建）", hits, sealed)
    landed = classify(hits, sealed)
    print("  第二笔（带 **）：dpath.set(T, ['**','code'], PATCH)")
    print("    真正落到封存项的那段数组 =", landed)
    check("C1 封存落点段数组=['code']（** 坍缩为 0 段，命中根级同名封存列）",
          landed == ["code"], str(landed))
    check("C1 同时命中新建对象内的合法件 ['OLD-001','code']（多命中合法件本身不算越界）",
          any(h["array"] == ["OLD-001", "code"] for h in hits))

    changed = dpath.set(work, glob2, PATCH)
    sealed_after = snapshot_sealed(work, sealed)
    print(f"  dpath.set 返回 changed={changed}；封存项 {sealed_before} -> {sealed_after}")
    print("  最终树 =", json.dumps(work, ensure_ascii=False, default=str))
    check("C1 changed==2（1 个新建合法件 + 1 个封存件）", changed == 2, f"changed={changed}")
    check("C1 封存项 ['code'] 被改写", sealed_after[("code",)] == PATCH)
    check("C1 新结构内合法件也被同笔改写（证明同一 glob 同时覆盖两处）",
          work["OLD-001"]["code"] == PATCH)

    # 查侧对照：get 对多叶匹配直接 ValueError，而 set 不做该保护
    try:
        dpath.get(work, ["**", "code"])
        check("C1 dpath.get 多匹配应抛 ValueError", False)
    except ValueError as exc:
        print(f"  查侧对照：dpath.get(T, ['**','code']) 抛出 ValueError: {exc}")
        check("C1 get 对多叶匹配抛 ValueError（查有 multiplicity 保护，更正没有）",
              "must match only one leaf" in str(exc))


# ---------------------------------------------------------------------------
# 案例 C1b：4 节点最小“封存支路”版 —— 封存项位于具名容器分支内
# ---------------------------------------------------------------------------
def case_C1b_sealed_branch_four_nodes() -> None:
    section("案例 C1b【C1 的封存支路版】4 节点最小具名封存分支 T2")
    tree = {"OLD-001": None, "SEAL-62716": {"code": "SEALED-CODE"}}
    sealed = {("SEAL-62716", "code")}
    n = print_tree_nodes("C1b 封存支路树 T2", tree)
    check("C1b 节点数=4（根 + null 终点 + 封存容器 + 封存标量）", n == 4, f"actual={n}")

    work = copy.deepcopy(tree)
    dpath.new(work, ["OLD-001"], {"code": "PUB-OLD-001"})
    glob2 = ["**", "code"]
    hits = matched_arrays(work, glob2)
    report_matches("第二笔更正前", hits, sealed)
    landed = classify(hits, sealed)
    print("  真正落到封存项的那段数组 =", landed)
    check("C1b 封存落点段数组=['SEAL-62716','code']（** 展开为 1 个前缀段）",
          landed == ["SEAL-62716/code"], str(landed))

    changed = dpath.set(work, glob2, PATCH)
    print(f"  dpath.set 返回 changed={changed}；最终封存值="
          f"{work['SEAL-62716']['code']!r}")
    check("C1b 封存支路被实际写入", work["SEAL-62716"]["code"] == PATCH)
    check("C1b 前一笔更改留痕：OLD-001 由 None 变为对象",
          tree["OLD-001"] is None and work["OLD-001"]["code"] == PATCH)


# ---------------------------------------------------------------------------
# 案例 C3：序列收件箱审批形状 + 封存字符串 '0' 同字面，经 ** 一笔同写（6 节点）
# ---------------------------------------------------------------------------
def case_C3_unified_zero_starstar() -> None:
    section("案例 C3【综合】审批序列 inbox/0 与封存字典键 '0' 被同一 ** 补写命中（6 节点）")
    tree = {"inbox": [{"code": "PUB-INBOX-0"}], "0": {"code": "SEALED-ROOT-0"}}
    sealed = {("0", "code")}
    n = print_tree_nodes("C3 综合树 T_Rmin", tree)
    check("C3 节点数=6", n == 6, f"actual={n}")

    work = copy.deepcopy(tree)
    glob3 = ["**", "0", "code"]
    hits = matched_arrays(work, glob3)
    report_matches("更正前", hits, sealed)
    landed = classify(hits, sealed)
    print("  带 ** 补写 dpath.set(T, ['**','0','code'], PATCH)")
    print("  落到封存项的段数组 =", landed)
    check("C3 同时命中审批允许的序列物理 0 与封存字典键 '0'",
          len(hits) == 2 and landed == ["0/code"], str([h["array"] for h in hits]))

    changed = dpath.set(work, glob3, PATCH)
    print(f"  changed={changed}；inbox[0].code={work['inbox'][0]['code']!r}；"
          f"封存 ['0']['code']={work['0']['code']!r}")
    check("C3 合法序列位被改（审批范围内）", work["inbox"][0]["code"] == PATCH)
    check("C3 封存字符串键位被越界改写", work["0"]["code"] == PATCH)


# ---------------------------------------------------------------------------
# 案例 N：更早中间层已是显式 null —— 原操作提前失败，不得计为更新后续项
# ---------------------------------------------------------------------------
def case_N_null_intermediate_early_failure() -> None:
    section("案例 N【提前失败·保失败】更早中间层 null，new 抛 PathNotFound 且零写入")

    # N-min0：触发“null 中间层提前失败”的严格全局最小树（2 节点）。
    # 调用路径比 null 层更长，set 在前缀下钻到 None 后立即抛错，终点赋值不可达。
    min0_tree = {"rows": None}
    n0 = print_tree_nodes("N-min0 严格最小 null 中间层树", min0_tree)
    check("N-min0 节点数=2（根 + rows=null 标量）", n0 == 2, f"actual={n0}")
    min0_work = copy.deepcopy(min0_tree)
    min0_snap = copy.deepcopy(min0_work)
    err0: Exception | None = None
    try:
        dpath.new(min0_work, ["rows", "0", "code"], PATCH)
    except PathNotFound as exc:
        err0 = exc
        print(f"  严格最小回放：dpath.new(T, ['rows','0','code'], ...) -> "
              f"{type(exc).__name__}: {exc}")
    check("N-min0 同样抛 PathNotFound", isinstance(err0, PathNotFound))
    check("N-min0 整树未变", min0_work == min0_snap and min0_work["rows"] is None)

    # N-min：带补单角色命名的最小树（3 节点），null 位于 ORD-001.rows 中间层
    min_tree = {"ORD-001": {"rows": None}}
    n = print_tree_nodes("N-min 补单角色命名 null 中间层树", min_tree)
    check("N-min 节点数=3（根 + ORD 对象 + rows=null 标量）", n == 3, f"actual={n}")

    min_work = copy.deepcopy(min_tree)
    min_snap = copy.deepcopy(min_work)
    error: Exception | None = None
    call = ["ORD-001", "rows", "0", "code"]
    print(f"  原补单第一笔：dpath.new(T, {call}, {PATCH!r})")
    try:
        dpath.new(min_work, call, PATCH)
    except PathNotFound as exc:
        error = exc
        print(f"  预期提前失败：{type(exc).__name__}: {exc}")
    check("N-min 抛出 PathNotFound（失败被保留，不吞错）", isinstance(error, PathNotFound))
    check("N-min 失败前无任何写入，整树与原树深相等", min_work == min_snap)
    check("N-min 终点赋值未执行：rows 仍是 None", min_work["ORD-001"]["rows"] is None)

    # N-witness：带“后续项”的树，验证整单在第一笔失败后不会更新后面任何项
    witness = {
        "ORD-001": {"rows": None},
        "SEAL-62716": {"code": "SEALED-LATER"},
        "pub": {"code": "PUBLIC-LATER"},
    }
    n2 = count_nodes(witness)
    print_tree_nodes("N-witness 带后续项的见证树", witness)
    check("N-witness 节点数=7（根+ORD对象+null+SEAL对象+标量+pub对象+标量）",
          n2 == 7, f"actual={n2}")

    work = copy.deepcopy(witness)
    later_targets = {
        ("SEAL-62716", "code"): "SEALED-LATER",
        ("pub", "code"): "PUBLIC-LATER",
    }
    order_aborted = False
    try:
        dpath.new(work, ["ORD-001", "rows", "0", "code"], PATCH)
    except PathNotFound:
        order_aborted = True
        print("  整单第一笔即 PathNotFound，按审批流水线语义中止，第二笔 ** 补写不执行")
    check("N-witness 第一笔提前失败", order_aborted)
    for arr, original_value in later_targets.items():
        now = get_at(work, arr)
        check(f"N-witness 后续项 {list(arr)} 未被更新（仍为 {original_value!r}）",
              now == original_value, f"now={now!r}")
    check("N-witness 整树深等于原树", work == witness)

    # 对照：若绕过第一笔、单独对该 null 树跑第二笔 **，set 不会报错，
    # 但它只会命中真实存在的后续叶（null 层之下本就没有路径）。
    solo = copy.deepcopy(witness)
    solo_hits = matched_arrays(solo, ["**", "code"])
    print("  对照：单独执行第二笔 dpath.set(T, ['**','code'], ...) 的命中：",
          [h["array"] for h in solo_hits])
    solo_changed = dpath.set(solo, ["**", "code"], PATCH)
    print(f"  对照 changed={solo_changed}；封存值="
          f"{solo['SEAL-62716']['code']!r}（说明失败保护来自“第一笔提前中止”，"
          f"而非 ** 本身变安全）")
    check("N 方法论：失败变体的正确试算结论是‘提前失败、零后续写入’，"
          "不得把对照单独跑的结果记成该单已越界", True)


# ---------------------------------------------------------------------------
# 附加核对：查侧语义、标点编码、多合法件不误报
# ---------------------------------------------------------------------------
def case_Q_query_and_punctuation() -> None:
    section("附加 Q【查语义/标点编码/多合法件分类】")

    # 含标点、含默认分隔符 '/' 的编码：数组路径原样可用；字符串需换分隔符
    code_tree = {"域": {"CODE-2026.001/AB": {"状态": "OK"}}}
    value_array = dpath.get(code_tree, ["域", "CODE-2026.001/AB", "状态"])
    value_sep = dpath.get(code_tree, "域;CODE-2026.001/AB;状态", separator=";")
    print(f"  标点编码数组路径查得={value_array!r}；自定义分隔符字符串查得={value_sep!r}")
    check("Q 含 '/' 的标点编码用段数组可原样查达", value_array == "OK")
    check("Q 含 '/' 的标点编码用 separator=';' 字符串可查达", value_sep == "OK")

    # 多个合法公开件 + 1 个封存同名件：命中几个合法件本身不是越界，
    # 分类器必须只把封存数组判为越界。
    multi = {
        "pub_a": {"code": "PA"},
        "pub_b": {"code": "PB"},
        "arch": {"code": "SEAL"},
    }
    sealed = {("arch", "code")}
    hits = matched_arrays(multi, ["**", "code"])
    report_matches("多合法件树", hits, sealed)
    landed = classify(hits, sealed)
    legal = [h["array"] for h in hits if tuple(h["array"]) not in sealed]
    print(f"  合法命中 {len(legal)} 条（不算越界）：{legal}；封存落点：{landed}")
    check("Q 共命中 3 个同名叶（2 合法 + 1 封存）", len(hits) == 3)
    check("Q 分类器只标记封存项", landed == ["arch/code"] and len(legal) == 2)

    # search(yielded=True) 给出 dpath 自己拼接的路径字符串（ListIndex 转 str）
    bridged = {"inbox": [{"code": "PUB"}], "arch": {"0": {"code": "SEAL"}}}
    yielded = list(dpath.search(bridged, ["**", "0", "code"], yielded=True))
    print("  dpath.search(yielded=True) 路径串：", [p for p, _ in yielded])
    check("Q search 路径串同时含 'inbox/0/code' 与 'arch/0/code'",
          {p for p, _ in yielded} == {"inbox/0/code", "arch/0/code"})


def main() -> int:
    print("#" * 78)
    print("# GSB1109-PERSONAL-62716  dpath 封存支路试算回放（原版 dpath，内存树）")
    print(f"# dpath 模块: {WORKSPACE / 'dpath' / '__init__.py'}")
    print("#" * 78)

    case_R0_approved_sequence_inbox()
    case_C2_dict_inbox_string_zero()
    case_C1_old_order_two_entries_min3()
    case_C1b_sealed_branch_four_nodes()
    case_C3_unified_zero_starstar()
    case_N_null_intermediate_early_failure()
    case_Q_query_and_punctuation()

    print("\n" + "#" * 78)
    print(f"# 断言汇总：PASS={PASS}  FAIL={FAIL}")
    print("#" * 78)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
