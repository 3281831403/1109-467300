#!/usr/bin/env python3
"""双票合签：在 conllu 解析出的增强依存（DEPS）图上为两张抽查单找见证链。

规则：
- 只用 DEPS 栏（增强依存）逐条核原边，基本 HEAD/DEPREL 不参与。
- 每张票：起止词号 + 可接受的关系顺序（可给多个备选顺序）。
  模式元素："rel" 恰好一条；"rel+" 一至多条；"rel*" 零至多条；
  ["a", "b"] 表示该位置可二选一。
- 一条链内同一条原边不得重复走（即使存在反向边，也不许绕回去
  给同一条原边发两个证明）；两条链用到的 DEPS 原边互不重叠，
  经过同一个词或空节点没关系。
- 同一对词号之间分别声明的多个关系算不同的原边，逐条核对。
- 可合签的组合里取总边数最短；平手先按票一、再按票二的
  原标注边次序（边在句中 DEPS 栏出现的先后）比较。
- 不能合签时，保留各票单独可查的凭据，并指出冲突的原边。

用法：python cosign.py SENTENCE.conllu TICKETS.json
"""

from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

try:
    from conllu import parse
except ImportError:  # 直接在本仓库里运行时
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from conllu import parse


def parse_node_id(text):
    text = str(text)
    if "." in text:
        left, right = text.split(".", 1)
        return (int(left), ".", int(right))
    return int(text)


def fmt_id(node_id):
    if isinstance(node_id, tuple):
        return "".join(str(part) for part in node_id)
    return str(node_id)


@dataclass(frozen=True)
class Edge:
    """一条 DEPS 原边：在某个词的 DEPS 栏里声明的一次 head:rel。"""

    order: int  # 原标注边次序：按句中词序、DEPS 栏内从左到右编号
    dep: object  # 声明该边的词（DEPS 栏所在行）
    head: object  # 增强依存指向的头
    rel: str

    def citation(self):
        return '边#{}: 词 {} 的 DEPS 栏 "{}"'.format(
            self.order, fmt_id(self.dep), "{}:{}".format(fmt_id(self.head), self.rel)
        )


def build_edges(sentence):
    edges = []
    for token in sentence:
        deps = token.get("deps")
        if not isinstance(deps, list):
            continue
        for rel, head in deps:
            edges.append(Edge(order=len(edges), dep=token["id"], head=head, rel=rel))
    return edges


def _step_options(item):
    """返回 (允许的关系集合, 最少条数, 最多条数或 None)。"""
    if isinstance(item, (list, tuple, set)):
        return set(item), 1, 1
    if item.endswith("+"):
        return {item[:-1]}, 1, None
    if item.endswith("*"):
        return {item[:-1]}, 0, None
    return {item}, 1, 1


def match_pattern(rels, pattern):
    @lru_cache(maxsize=None)
    def rec(i, j):
        if j == len(pattern):
            return i == len(rels)
        options, lo, hi = _step_options(pattern[j])
        k, count = i, 0
        while True:
            if count >= lo and rec(k, j + 1):
                return True
            if k < len(rels) and rels[k] in options and (hi is None or count < hi):
                k += 1
                count += 1
            else:
                return False

    return rec(0, 0)


def find_witnesses(edges, start, end, patterns):
    """枚举 start→end 的所有见证链：原边不重复，关系序列匹配任一备选顺序。"""
    adjacency = defaultdict(list)
    for edge in edges:
        adjacency[edge.dep].append(edge)
    found = []

    def dfs(node, used, path):
        if node == end:
            if path:
                rels = tuple(edge.rel for edge in path)
                if any(match_pattern(rels, pattern) for pattern in patterns):
                    found.append(tuple(path))
            return
        for edge in adjacency.get(node, ()):
            if edge in used:
                continue  # 同一条原边在一条链里只能用一次
            used.add(edge)
            path.append(edge)
            dfs(edge.head, used, path)
            path.pop()
            used.discard(edge)

    dfs(start, set(), [])
    found.sort(key=lambda w: (len(w), tuple(e.order for e in w)))
    return found


def show_witness(witness, indent="  "):
    nodes = [fmt_id(witness[0].dep)]
    for edge in witness:
        nodes.append("-{}->".format(edge.rel))
        nodes.append(fmt_id(edge.head))
    print(indent + " ".join(nodes) + "（{} 条原边）".format(len(witness)))
    for edge in witness:
        print(indent + "  " + edge.citation())


def fmt_pattern(pattern):
    parts = []
    for item in pattern:
        parts.append("/".join(item) if isinstance(item, (list, tuple)) else item)
    return " ".join(parts)


def main(argv):
    if len(argv) != 3:
        sys.exit("用法: python cosign.py SENTENCE.conllu TICKETS.json")
    with open(argv[1], encoding="utf-8") as fh:
        sentences = parse(fh.read())
    with open(argv[2], encoding="utf-8") as fh:
        spec = json.load(fh)
    sentence = sentences[spec.get("sentence", 0)]

    edges = build_edges(sentence)
    print("== DEPS 原边清单（仅增强栏，不用基本 HEAD）==")
    for edge in edges:
        print("  " + edge.citation())

    tickets = spec["tickets"]
    all_witnesses = []
    for index, t in enumerate(tickets, 1):
        name = t.get("name", "票{}".format(index))
        start, end = parse_node_id(t["start"]), parse_node_id(t["end"])
        patterns = [tuple(p) for p in t["patterns"]]
        witnesses = find_witnesses(edges, start, end, patterns)
        all_witnesses.append((name, start, end, patterns, witnesses))
        print("\n== {}：{} → {}，可接受顺序：{} ==".format(
            name, fmt_id(start), fmt_id(end),
            "；或 ".join(fmt_pattern(p) for p in patterns)))
        if witnesses:
            print("  单独可查见证 {} 条：".format(len(witnesses)))
            for w in witnesses:
                show_witness(w)
        else:
            print("  单独也查不到见证。")

    (name1, _, _, _, ws1), (name2, _, _, _, ws2) = all_witnesses

    best = None
    for w1 in ws1:
        for w2 in ws2:
            if set(w1) & set(w2):
                continue  # 两条链的 DEPS 原边必须互不重叠
            key = (len(w1) + len(w2),
                   tuple(e.order for e in w1),
                   tuple(e.order for e in w2))
            if best is None or key < best[0]:
                best = (key, w1, w2)

    print()
    if best:
        total, w1, w2 = best[0][0], best[1], best[2]
        print("== 合签通过：总边数 {}（取最短，平手按原标注边次序）==".format(total))
        print(name1 + "：")
        show_witness(w1)
        print(name2 + "：")
        show_witness(w2)
        shared = set(w1) & set(w2)
        assert not shared
    else:
        print("== 不能合签：两票没有原边互不重叠的见证组合 ==")
        mandatory = []
        for name, _, _, _, ws in all_witnesses:
            if ws:
                common = set(ws[0])
                for w in ws[1:]:
                    common &= set(w)
                mandatory.append(common)
                print("{} 单独可查的最佳凭据：".format(name))
                show_witness(ws[0])
            else:
                mandatory.append(set())
                print("{} 单独也查不到见证。".format(name))
        conflict = sorted(mandatory[0] & mandatory[1], key=lambda e: e.order)
        if conflict:
            print("冲突原边（两票的所有见证都绕不开）：")
            for edge in conflict:
                print("  " + edge.citation())
        elif ws1 and ws2:
            print("两票各自有见证，但任意组合都共享原边，无法合签。")


if __name__ == "__main__":
    main(sys.argv)
