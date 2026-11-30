# -*- coding: utf-8 -*-
"""小样提取与最小化求解。

流程：
  1. 全表跑验收，拿到真实差异对象，选定报错签名（A1 的 Extra('RCV-1001')）。
  2. 在获准提取名单（第 1-5 行）上枚举子集，按字节数找最小可行小样：
     可行 = 单次普通 validate 重跑后 A1 仍有目标签名，且 A2/A3 无差异
     （被遮去的 Invalid 不出现；完整性要求未收窄、原样通过）。
  3. 对选中小样整包重跑 validate 留证（不是把逐行缩减的差异并在一起）。
  4. 反证：去掉副本行重复告警消失；换回签收联登记行则 Invalid 泄漏。
"""
import itertools

from acceptance import (
    load_rows,
    sample_bytes,
    attachment_bytes,
    run_acceptance,
    is_feasible,
    TARGET_SIGNATURE,
    MASKED_SIGNATURE,
)


def show(title, results):
    print(title)
    for key in ('A1', 'A2', 'A3'):
        diffs = results[key]
        if diffs:
            print('  {0}: FAIL {1}'.format(key, diffs))
        else:
            print('  {0}: pass'.format(key))


def main():
    rows = load_rows()
    all_ids = [r['row'] for r in rows]

    print('=' * 64)
    print('第 1 步：全表验收 —— 真实差异对象')
    print('=' * 64)
    full = run_acceptance(rows)
    show('全表（第 {0} 行）:'.format(','.join(map(str, all_ids))), full)
    print('  -> 选定报错签名: {0}'.format(TARGET_SIGNATURE))
    print('  -> 本次遮去的告警: {0}'.format(MASKED_SIGNATURE))

    print()
    print('=' * 64)
    print('第 2 步：枚举获准子集，找字节最省的可行小样')
    print('=' * 64)
    feasible = []
    for size in range(1, len(all_ids) + 1):
        for combo in itertools.combinations(all_ids, size):
            subset = [r for r in rows if r['row'] in combo]
            results = run_acceptance(subset)
            if is_feasible(results):
                feasible.append((sample_bytes(combo, rows), combo))
    if not feasible:
        print('无可行小样：目标签名无法在允许的小样里单独重现。')
        print('抵触关系：A1 重复收件告警 与 随件限制（收件行须连同附件、')
        print('且获准附件只交一份）相抵触，请上报验收组。')
        return
    feasible.sort()
    for nbytes, combo in feasible:
        print('  可行: 行 {0}  共 {1} 字节'.format(combo, nbytes))
    best_bytes, best = feasible[0]
    print('  -> 字节最省小样: 原行号 {0}，共 {1} 字节（含附件 S1.sig 一份）'
          .format(best, best_bytes))

    print()
    print('=' * 64)
    print('第 3 步：选中小样整包重跑普通 validate（证据）')
    print('=' * 64)
    chosen = [r for r in rows if r['row'] in best]
    results = run_acceptance(chosen)
    show('小样（第 {0} 行）:'.format(','.join(map(str, best))), results)
    a1 = results['A1']
    assert len(a1) == 1 and (type(a1[0]).__name__,) + tuple(a1[0].args) == TARGET_SIGNATURE
    assert not results['A2'] and not results['A3']
    print('  证据：A1 单次 validate 抛出 {0!r} —— 重复收件告警仍在；'.format(a1[0]))
    print('        A2 完整性（未收窄）通过；A3 无 Invalid —— 遮去告警未出现。')

    print()
    print('=' * 64)
    print('第 4 步：反证')
    print('=' * 64)
    without_copy = [r for r in rows if r['row'] in (1, 4, 5)]
    results = run_acceptance(without_copy)
    show('拿掉副本（第 2 行）后的小样（第 1,4,5 行）:', results)
    assert not results['A1'], '副本拿掉后 A1 不应再有差异'
    print('  -> 同号收件只剩一个，Extra 重复告警消失，故第 2 行必须保留。')

    with_slip = [r for r in rows if r['row'] in (1, 2, 3, 5)]
    results = run_acceptance(with_slip)
    show('用签收联登记行（第 3 行）顶替补签联的小样（第 1,2,3,5 行）:', results)
    assert (type(results['A3'][0]).__name__,) + tuple(results['A3'][0].args) == MASKED_SIGNATURE
    print('  -> 被遮去的 Invalid 泄漏，故完整性改用费用较低的补签联（第 4 行）满足。')

    print()
    print('结论：交付原行号 {0} 及附件 S1.sig 一份，共 {1} 字节。'
          .format(best, best_bytes))


if __name__ == '__main__':
    main()
