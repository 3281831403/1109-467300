#!/usr/bin/env python3
"""
封存位置守卫示例（仅试算，不接真实业务库）
==========================================

在调用原版 dpath.set 之前，先用与 dpath.set 完全相同的 walk+match
枚举本次 glob 真正会写到的段数组；只要有一条解析后的原位置命中封存
登记册，就拒绝整笔更正（不产生任何写入）。

运行：.venv/bin/python gsb_trial/seal_guard_example.py
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE))

import dpath  # noqa: E402
from dpath import segments  # noqa: E402
from dpath.exceptions import PathNotFound  # noqa: E402


class SealViolation(PermissionError):
    """更正 glob 的命中集合包含按原位置封存的段数组。"""


def joined(array: tuple[Any, ...]) -> str:
    return "/".join(str(segments.int_str(segment)) for segment in array)


def matched_paths(tree: Any, glob: Any) -> list[str]:
    globlist = dpath._split_path(glob, "/") if isinstance(glob, str) else list(glob)
    return [joined(raw) for raw, _ in segments.walk(tree)
            if segments.match(raw, globlist)]


def guarded_set(tree: Any, glob: Any, value: Any, sealed: set[str]) -> int:
    """先查后写：命中封存位置则抛 SealViolation，绝不调用 dpath.set。"""
    targets = matched_paths(tree, glob)
    landed = sorted(set(targets) & sealed)
    if landed:
        raise SealViolation(f"glob {glob!r} 落到封存项 {landed}；全部命中={targets}")
    return dpath.set(tree, glob, value)


def main() -> int:
    results: list[str] = []

    # R0：审批允许的序列收件箱基线 —— 守卫放行
    r0 = {"inbox": [{"code": "PUBLIC-INBOX-0"}]}
    sealed_r0: set[str] = set()
    changed = guarded_set(r0, "inbox/0/code", "PATCH", sealed_r0)
    results.append(f"R0 放行 changed={changed} inbox[0].code={r0['inbox'][0]['code']!r}")

    # C2：字典收件箱字符串键 "0" 是封存原位置 —— 守卫拦截
    c2 = {"inbox": {"0": {"code": "SEALED-INBOX-0"}}}
    sealed_c2 = {"inbox/0/code"}
    try:
        guarded_set(c2, ["inbox", "0", "code"], "PATCH", sealed_c2)
        results.append("C2 错误：守卫未拦截")
        return 1
    except SealViolation as exc:
        results.append(f"C2 拦截：{exc}；树未变={c2['inbox']['0']['code'] == 'SEALED-INBOX-0'}")

    # C1：旧补单两笔；第一笔 new 建对象（其终点 OLD-001 不在封存册），
    # 第二笔 **/code 的命中含根级封存列 'code' —— 守卫拦截第二笔。
    c1 = {"OLD-001": None, "code": "SEALED-ROOT-CODE"}
    sealed_c1 = {"code"}
    dpath.new(c1, ["OLD-001"], {"code": "PUB-OLD-001"})
    try:
        guarded_set(c1, ["**", "code"], "PATCH", sealed_c1)
        results.append("C1 错误：守卫未拦截")
        return 1
    except SealViolation as exc:
        results.append(f"C1 拦截第二笔：{exc}")
        results.append(f"C1 拦截后封存值仍为 {c1['code']!r}，新对象合法件仍为 "
                       f"{c1['OLD-001']['code']!r}（第一笔更改已按顺序保留）")

    # C3：同一 **/0/code 同时覆盖序列审批位与封存字典 '0/code' —— 拦截
    c3 = {"inbox": [{"code": "PUB-INBOX-0"}], "0": {"code": "SEALED-ROOT-0"}}
    sealed_c3 = {"0/code"}
    try:
        guarded_set(c3, ["**", "0", "code"], "PATCH", sealed_c3)
        results.append("C3 错误：守卫未拦截")
        return 1
    except SealViolation as exc:
        results.append(f"C3 拦截：{exc}；封存未动={c3['0']['code'] == 'SEALED-ROOT-0'}")

    # N：更早中间层 null —— 原版 new 自身提前抛 PathNotFound，fail-closed
    n = {"ORD-001": {"rows": None}, "SEAL-62716": {"code": "SEALED-LATER"}}
    try:
        dpath.new(n, ["ORD-001", "rows", "0", "code"], "PATCH")
        results.append("N 错误：未抛错")
        return 1
    except PathNotFound as exc:
        results.append(f"N 提前失败保留：{type(exc).__name__}: {exc}；"
                       f"后续封存未动={n['SEAL-62716']['code'] == 'SEALED-LATER'}")

    for line in results:
        print(line)
    print("\n守卫示例：R0 放行；C1/C2/C3 全部在写入前拦截；N 由 dpath 提前失败中止。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
