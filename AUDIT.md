# 碰撞波形核查交付说明（GSB1109-PERSONAL-62807）

用随仓 **vcdvcd** 解析 VCD，按题面规则实现的碰撞核查工具与证据产物。
完整中文报告见 [`output/audit_report.md`](output/audit_report.md)，
机器可读结果见 [`output/audit_result.json`](output/audit_result.json)，
缺录证据台账见 [`output/continuity_ledger.json`](output/continuity_ledger.json)，
待复核证据原件见 [`output/continuity_evidence_PE-001_pending.json`](output/continuity_evidence_PE-001_pending.json)，
缺录未补时的冻结快照见 [`output/report_gap_pending.md`](output/report_gap_pending.md)。

## 题面结论（全部由测试与自检断言锁定）

- **回执版本归因**：`RCV-A-001`（S、T 都无碰撞）唯一匹配第一版 `WO-V1`
  （S、T 均直连稳定 B；B 视图原位 bit0 稳定为 0，两路同 0 不顶）；
  `RCV-B-002`（S 无、T 有）唯一匹配第二版 `WO-V2`（S 直连仍不撞，
  T 对 B 取反得 1，顶住固定 0 路）。两张回执要求不同版本，而
  **一个封存段只装一版，两份同装不能签**；反例封存 `SEAL-BAD-COMBINED`
  已被工具拒绝（`ONE_WORK_ORDER_VERSION_PER_SEAL`）。
- **换线判例**：实测碰撞 `[10,12)` 与 `[12,14)` 在 t=12 切换实际驱动
  `DRV_A→DRV_B` 但总线未解开，连续段合并为 `[10,14)`（4 拍），
  换线不重计；三拍门槛下**首次告警在 tick 13**（连续起点 10），
  同一连续段只报一次。
- **高阻判例**：`[12,13)` 明确高阻（`X[1:0]=b0z`，被引用原位为 `z`，
  非有效驱动）即真实恢复；已证段 `[10,12)`=2 拍、`[13,14)`=1 拍，
  **两个短段都不报**。
- **缺录判例**：`[12,13)` 换成缺录、后段 `[13,15)` 仍撞时，已证前段
  2 拍、后段 2 拍均不达标，**无确认告警**；桥接假设单列
  **可能首报范围 `[13,13]`（时刻 13）**，既不确认首报在 13，也不宣布
  肯定未报。台账保留唯一一条待复核证据 `PE-001`；后续补入
  `case_gap_supplement_highz.vcd`（缺口拍明确高阻）后，`PE-001` 核销为
  `cleared_supplemented_highz` 并移出可能告警清单。

## 规则 → 实现位置

| 题面规则 | 实现 |
| --- | --- |
| 工单写视图引用原位、位段方向、取反 | [`collision_audit/wiring.py`](collision_audit/wiring.py) `PathMapping`（`in_place_bit`/`segment`/`direction`/`invert`，desc/asc 字符下标换算）；单据 [`fixtures/work_orders.json`](fixtures/work_orders.json) |
| 整个封存段只装一版 | [`collision_audit/manifest.py`](collision_audit/manifest.py) `SealSpec.has_version_conflict`；[`collision_audit/receipts.py`](collision_audit/receipts.py) `CombinedSealRejection` |
| 每 tick 事件落定后，两路有效 0/1 顶住才算碰撞；高阻非有效驱动 | [`collision_audit/engine.py`](collision_audit/engine.py) `evaluate_paths`（仅 `0/1` 为有效驱动，`z/x` 解除）；波形取数走 vcdvcd `Signal[time]` 保持语义，[`collision_audit/waveform.py`](collision_audit/waveform.py) |
| 同总线连续碰撞达时长才报一次；真实恢复才重计；换另一根线不重计 | `engine.analyze_segment` 紧凑跨度合并 + `Alarm`（`alarm_time=start+threshold`，每段一条）+ `find_driver_handoffs`（换线标注 `resets_continuity=False`） |
| 停录未知段不能证实连续/恢复；缺口内可能达标则单列可能首报范围；前后段各自核算、不用缺口补时长 | `GapCandidate`（[`engine.py`](collision_audit/engine.py)）与 [`collision_audit/ledger.py`](collision_audit/ledger.py) 幂等证据台账 |
| 核查按实际时间段交，不把长停录铺成格子 | `intervals.Span` + 变化边界驱动的 `build_timeline`（输出 `[start,end)` 紧凑跨度；长缺口测试断言单段 108 拍不展开） |
| 从第一次告警落回原波形、真正连续开始点、实际接线 | 每条 `Alarm` 的 `start_evidence`/`threshold_evidence`/`trace`（VCD 文件、引用、原始值→映射值、工单版本与映射），见 `output/audit_result.json` |

## 复现

```bash
# 一键：重建 VCD 夹具 → 核查（9 项题面自检）→ 14 个单元测试
bash scripts/run_verification.sh

# 或分步（使用仓内 .venv，已可编辑安装 vcdvcd）
.venv/bin/python tools/build_fixtures.py
.venv/bin/python run_audit.py
.venv/bin/python -m unittest discover -s tests -v
# 也可用 pytest：.venv/bin/pytest tests/ -q
```

`run_audit.py` 任一题面自检失败时退出码为 1；当前 9/9 自检与 14/14
测试均通过。

## 数据说明

工作区随题只有 vcdvcd 库快照，未附带本题原始波形/工单文件。
[`fixtures/`](fixtures/) 下的三份单据（工单/回执/录制台账）与五份 VCD
由 [`tools/build_fixtures.py`](tools/build_fixtures.py) 严格按题面给出的
时间段与数值重建（例如碰撞区间端点 10/12/13/14/15、高阻拍 `[12,13)`、
缺录 `[12,13)` 且主 VCD 刻意无 `#12`）。工具本身面向同结构的真实
工单 JSON、台账 JSON 与 VCD，替换 `fixtures/` 即可核旧波形，无需改代码。
