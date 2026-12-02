#!/usr/bin/env python3
"""核对两卷 VCD 之间的可换线名单。

前提：两卷已在同一时基上（timescale 一致），本工具不改写波形。

规则：
- 同一卷内共用同一 identifier 的声明就是同一根线，换名后仍须共用一根。
- 原来不同的 identifier 即使波形相同，也不许顶同一个新 identifier。
- 短 identifier 只在本卷内有意义，跨卷不比 identifier，只比变更明细。
- 比对按原观察明细（完整 (time, value) 变更序列），不是每拍末电平。
- 同值线路按 identifier 去重，不逐对重读采集正文。

用法：check_renames.py OLD.vcd NEW.vcd ALLOW.json [--tick NS]
"""

import json
import sys

from vcdvcd import VCDVCD

MAX_SOLUTIONS = 1000


def load_dump(path):
    vcd = VCDVCD(path)
    groups = {}
    for ref, idc in vcd.references_to_ids.items():
        groups.setdefault(idc, []).append(ref)
    for refs in groups.values():
        refs.sort()
    # vcdvcd 按 identifier 只存一份 Signal，同线声明共用同一条 tv，
    # 这里再按 identifier 取一次即可，无需逐对重读。
    waves = {idc: tuple(vcd.data[idc].tv) for idc in groups}
    return vcd, groups, waves


def sample_at(wave, times):
    """按时刻表取样（每拍末电平）。仅用于诊断说明，不作判定依据。"""
    out = []
    idx = -1
    for t in times:
        while idx + 1 < len(wave) and wave[idx + 1][0] <= t:
            idx += 1
        out.append(wave[idx][1] if idx >= 0 else "x")
    return tuple(out)


def main(argv):
    if len(argv) < 4:
        sys.exit("usage: check_renames.py OLD.vcd NEW.vcd ALLOW.json [--tick NS]")
    old_path, new_path, allow_path = argv[1], argv[2], argv[3]
    tick = 10
    if "--tick" in argv:
        tick = int(argv[argv.index("--tick") + 1])

    with open(allow_path) as fh:
        allow = json.load(fh)

    old_vcd, old_groups, old_waves = load_dump(old_path)
    new_vcd, new_groups, new_waves = load_dump(new_path)

    if old_vcd.timescale != new_vcd.timescale:
        sys.exit("两卷 timescale 不一致；输入须附精确同一时基，本工具不改写波形。")

    old_idc_of = {ref: idc for idc, refs in old_groups.items() for ref in refs}
    new_idc_of = {ref: idc for idc, refs in new_groups.items() for ref in refs}

    endtime = max(old_vcd.endtime, new_vcd.endtime)
    grid = list(range(0, endtime + 1, tick))

    # 按变更明细筛候选：每个旧声明的允许新名，先过精确波形比对。
    decl_options = {}  # 旧声明 -> {新 identifier: [可用新名]}
    rejected = []      # (旧声明, 候选新名, 驳回原因)
    for decl, allowed in allow.items():
        if decl not in old_idc_of:
            rejected.append((decl, "-", "旧卷无此声明"))
            continue
        old_wave = old_waves[old_idc_of[decl]]
        options = {}
        for ref in allowed:
            if ref not in new_idc_of:
                rejected.append((decl, ref, "新卷无此声明"))
                continue
            new_wave = new_waves[new_idc_of[ref]]
            if new_wave != old_wave:
                note = "变更明细不一致"
                if sample_at(old_wave, grid) == sample_at(new_wave, grid):
                    note += "（每拍末电平相同，仍按原观察明细驳回）"
                rejected.append((decl, ref, note))
                continue
            options.setdefault(new_idc_of[ref], []).append(ref)
        decl_options[decl] = options

    # 旧卷按 identifier 分组：同组声明必须一起落到同一个新 identifier。
    involved = {}
    for decl in allow:
        if decl in old_idc_of:
            involved.setdefault(old_idc_of[decl], []).append(decl)

    group_candidates = {}
    blocked = []
    for idc, decls in sorted(involved.items()):
        common = None
        for decl in decls:
            ids = set(decl_options.get(decl, ()))
            common = ids if common is None else common & ids
        if common:
            group_candidates[idc] = sorted(common)
        else:
            blocked.extend(decls)

    # 回溯枚举整表：不同旧 identifier 不得共用同一个新 identifier。
    solutions = []

    def backtrack(groups, used, assign):
        if len(solutions) >= MAX_SOLUTIONS:
            return
        if not groups:
            solutions.append(dict(assign))
            return
        idc = groups[0]
        for new_idc in group_candidates[idc]:
            if new_idc in used:
                continue
            assign[idc] = new_idc
            backtrack(groups[1:], used | {new_idc}, assign)
            del assign[idc]

    backtrack(sorted(group_candidates), set(), {})

    # 汇总每个旧声明在所有整表里的可能落点。
    possible = {decl: set() for decl in allow if decl in old_idc_of}
    for sol in solutions:
        for idc, new_idc in sol.items():
            for decl in involved[idc]:
                possible[decl].update(decl_options[decl][new_idc])
    for decl in blocked:
        possible.pop(decl, None)

    confirmed = {d: sorted(r)[0] for d, r in possible.items() if len(r) == 1}
    ambiguous = {d: sorted(r) for d, r in possible.items() if len(r) > 1}
    no_solution = sorted(d for d, r in possible.items() if not r)

    print("== 已确认的换名 ==")
    for decl, ref in sorted(confirmed.items()):
        print("  %s -> %s  (旧 identifier '%s' -> 新 identifier '%s')"
              % (decl, ref, old_idc_of[decl], new_idc_of[ref]))
    if not confirmed:
        print("  （无）")

    print("== 多种合法交法的候选 ==")
    for decl, refs in sorted(ambiguous.items()):
        print("  %s -> %s" % (decl, " | ".join(refs)))
    if not ambiguous:
        print("  （无）")

    print("== 被挡住的原声明 ==")
    for decl in sorted(blocked):
        idc = old_idc_of[decl]
        mates = [r for r in old_groups[idc] if r != decl]
        note = ("（同线声明：%s）" % ", ".join(mates)) if mates else ""
        print("  %s: 所在旧 identifier '%s' 没有能整组落地的新 identifier%s"
              % (decl, idc, note))
    for decl in no_solution:
        print("  %s: 单看合法，但没有任何一套整表能同时满足全部约束" % decl)
    if not blocked and not no_solution:
        print("  （无）")

    if rejected:
        print("== 驳回的候选新名 ==")
        for decl, ref, why in rejected:
            print("  %s ~ %s: %s" % (decl, ref, why))

    if not solutions:
        print("!! 没有共同交法：任何整表都无法同时满足同线共用与异线不并。")
    elif len(solutions) > 1:
        print("== 未完全定案，%d 套整表均可按各自 identifier 与原变更验证 =="
              % len(solutions))
        for i, sol in enumerate(solutions, 1):
            parts = []
            for idc in sorted(sol):
                for decl in sorted(involved[idc]):
                    refs = sorted(decl_options[decl][sol[idc]])
                    parts.append("%s->%s" % (decl, "/".join(refs)))
            print("  方案 %d: %s" % (i, "  ".join(parts)))

    return 0 if solutions and not blocked and not no_solution else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
