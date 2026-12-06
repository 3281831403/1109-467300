# 碰撞波形核查报告（GSB1109-PERSONAL-62807）

生成时间：2026-12-07T05:50:48+08:00
核查工具：`collision_audit`（解析层使用 **vcdvcd** `VCDVCD`/`Signal[time]`）
单据根目录：`/Users/guo/Documents/GSB/1109/batches/personal-116-20261207/control/questions/GSB1109-PERSONAL-62807/retry-2/workspace/fixtures`；产物目录：`/Users/guo/Documents/GSB/1109/batches/personal-116-20261207/control/questions/GSB1109-PERSONAL-62807/retry-2/workspace/output`

## 结论速览

| 题面情形 | 核查结论 |
| --- | --- |
| 回执 RCV-A-001（S、T 均无碰撞） | 唯一匹配第一版 `WO-V1`：B 原位稳定 0，S/T 直连均不撞；封存 `SEAL-RCV-A` 可签 |
| 回执 RCV-B-002（S 无、T 有） | 唯一匹配第二版 `WO-V2`：T 取反 B 得 1 顶住固定 0；封存 `SEAL-RCV-B` 可签 |
| 两张回执同装一版 | 拒绝：两回执要求 V1/V2 不同版本，一段一版，**两份同装不能签**（`SEAL-BAD-COMBINED` 已记冲突） |
| 实测碰撞 [10,12)+[12,14)，12 换线不解绑，门槛 3 | 连续区间合并为 [10,14) 共 4 拍，换线不重计；**首次告警在 tick 13**，仅报一次，连续起点 10 |
| [12,13) 明确高阻解除 | 已证段 [10,12)=2 拍、[13,14)=1 拍，均不足 3；**两个短段都不报** |
| [12,13) 换缺录，后段 [13,15) 仍撞 | 已证前段 2 拍、后段 2 拍均不达标，无确认告警；桥接假设的**可能首报范围 [13,13]（时刻 13）单列待复核**，不确认 13、不宣称未报 |
| 后续补上 [12,13) 高阻 | 补片证明该拍高阻解除，PE-001 核销为 `cleared_supplemented_highz`，不再作为可能告警 |

## 一、接线版本与两张回执核对

规则：每个封存段只装一版接线工单；工单逐路径记录视图引用的VCD 原位、位段方向与取反。稳定段 `STABLE-B0` 中 `bench.B[3:0]=b1010` 全程稳定，工单按 `[3:0] desc` 取原位 bit0（dump 串最右字符）得稳定有效驱动 **0**（其余位为活动位，不被该视图引用；高阻/未知不算有效驱动）。

| 回执 | 签 S | 签 T | 所属封存 | 封存实装版本 | 唯一需要版本 | 同一波形套各版本重算（tick=10 落定） | 封存内核对 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| RCV-A-001 | no_collision | no_collision | SEAL-RCV-A | WO-V1 | WO-V1 | WO-V1: S=no_collision/T=no_collision ✓匹配<br>WO-V2: S=no_collision/T=collision ✗ | 一致，可签 |
| RCV-B-002 | no_collision | collision | SEAL-RCV-B | WO-V2 | WO-V2 | WO-V1: S=no_collision/T=no_collision ✗<br>WO-V2: S=no_collision/T=collision ✓匹配 | 一致，可签 |

- 回执 RCV-A-001 的签认在同一稳定波形下唯一匹配工单版本 WO-V1
- 回执与封存 SEAL-RCV-A 绑定版本 WO-V1、原波形三方一致，可签
- 回执 RCV-B-002 的签认在同一稳定波形下唯一匹配工单版本 WO-V2
- 回执与封存 SEAL-RCV-B 绑定版本 WO-V2、原波形三方一致，可签

**同装冲突反例（`SEAL-BAD-COMBINED`）**

- 封存 `SEAL-BAD-COMBINED`：封存段只能装一版接线工单；该封存尝试同时装入 ['WO-V1', 'WO-V2']，且两张回执分别要求不同版本，不存在能同时满足两份签认的单一版本
  - 回执 `RCV-A-001` 在尝试版本下的满足情况：WO-V1=满足, WO-V2=不满足
  - 回执 `RCV-B-002` 在尝试版本下的满足情况：WO-V1=不满足, WO-V2=满足

**判定**：回执 `RCV-A-001`（S、T 均无碰撞）只可能由第一版 `WO-V1`（S、T 均直连 B；B 原位稳定 0，两路均为 0，不顶）满足；回执 `RCV-B-002`（S 无、T 有）只可能由第二版 `WO-V2`（S 直连 B=0 不撞；T 对 B 取反得 1，顶住固定 0 路）满足。两张回执要求不同版本，而整个封存段只会装一版，因此**两份同装不能签**；正确归档是两个封存段各装一版、各自核对签认。

## 二、三拍门槛判例：换线不重计（CASE-SWITCH-12）

### 波形时间段与告警回溯

| 实际时间段 | 拍数 | 状态 | 依据 | 覆盖 | 采样 tick | 路径取值（落定后） |
| --- | --- | --- | --- | --- | --- | --- |
| [0, 10) | 10 | 已解除 | 两路有效电平一致 | known | 0 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |
| [10, 14) | 4 | 碰撞 | 两路有效 0/1 顶住 | known | 10 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [14, 16) | 2 | 已解除 | 两路有效电平一致 | known | 14 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |

- 🚨 告警 `ALM-SW-CASE-SWITCH-12-M1-001`：表 `M1` / 总线 `BUS-X`，门槛 3 拍；**首次告警时刻 = tick 13**（连续开始点 10，连续区间 [10, 14)，段长 4 拍）。
  - 落回波形：`waveforms/case_switch.vcd`；连续起点证据 tick 10：`M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary）
  - 第 3 拍（`[12, 13)`，边界 13 达成）证据：`M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary）
  - 实际接线：工单版本 `WO-DIRECT`（路径原位/方向/取反见上）；可从告警时间经 `alarm_time → VCD tick → 信号引用 → 工单映射` 全程回溯。
  - 换线证据 t=12（[12, 13)）：活动驱动 ['bench.DRV_A'] → ['bench.DRV_B']，原始值 {'bench.DRV_A': 'z', 'bench.DRV_B': '1'}；`resets_continuity=False`，按规则换成另一根线继续顶住不重计。
- 本段无缺录未知段，全部时间段均有记录支撑（或缺口已被补片落为明确记录）。

## 三、明确高阻即真实恢复（CASE-HIGHZ-12）

### 高阻拍 [12,13) 切断连续

| 实际时间段 | 拍数 | 状态 | 依据 | 覆盖 | 采样 tick | 路径取值（落定后） |
| --- | --- | --- | --- | --- | --- | --- |
| [0, 10) | 10 | 已解除 | 两路有效电平一致 | known | 0 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |
| [10, 12) | 2 | 碰撞 | 两路有效 0/1 顶住 | known | 10 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [12, 13) | 1 | 已解除 | 存在高阻/未知，非有效驱动 | known | 12 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `0z`→映射 `z`（primary） |
| [13, 14) | 1 | 碰撞 | 两路有效 0/1 顶住 | known | 13 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [14, 16) | 2 | 已解除 | 两路有效电平一致 | known | 14 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |

- 已证连续区间内**没有**达到门槛的告警。
- 未达门槛连续段 [10, 12)（2 拍 < 3）：已证连续碰撞仅 2 拍，不足门槛 3 拍，不报警
- 未达门槛连续段 [13, 14)（1 拍 < 3）：已证连续碰撞仅 1 拍，不足门槛 3 拍，不报警
- 本段无缺录未知段，全部时间段均有记录支撑（或缺口已被补片落为明确记录）。

## 四、缺录缺口与待复核证据（CASE-GAP-12）

### 4.1 仅主记录（缺录未补）：不能确认、不能否认

### 缺录基线分析

| 实际时间段 | 拍数 | 状态 | 依据 | 覆盖 | 采样 tick | 路径取值（落定后） |
| --- | --- | --- | --- | --- | --- | --- |
| [0, 10) | 10 | 已解除 | 两路有效电平一致 | known | 0 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |
| [10, 12) | 2 | 碰撞 | 两路有效 0/1 顶住 | known | 10 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [12, 13) | 1 | 缺录未知 | 停录缺口，无记录可证 | gap | 12 | — |
| [13, 15) | 2 | 碰撞 | 两路有效 0/1 顶住 | known | 13 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [15, 16) | 1 | 已解除 | 两路有效电平一致 | known | 15 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |

- 已证连续区间内**没有**达到门槛的告警。
- 未达门槛连续段 [10, 12)（2 拍 < 3）：已证连续碰撞仅 2 拍，不足门槛 3 拍，不报警
- 未达门槛连续段 [13, 15)（2 拍 < 3）：已证连续碰撞仅 2 拍，不足门槛 3 拍，不报警
- ⚠️ 缺录候选（单列，不计入已证结论）：缺口 [12, 13) （1 拍）；已证前段 [10, 12) （2 拍）、后段 [13, 15) （2 拍）各自按原区间核算均不足门槛。
  - 若缺口内碰撞持续，桥接后最早/唯一可能首报时刻 = **13**，可能首报范围（tick 时刻集）= **[13, 13]**；条件：若缺口 [12, 13) 内碰撞持续（t=12 的换线不解除），则前段 [10, 12) 的 2 拍 + 缺口 1 拍达到 3 拍门槛，首报时刻为 13
  - 结论边界：**不能确认首报在 13**（缺口未证连续），也**不能宣布肯定未报**（缺口内可能已凑满三拍）；缺口时长不得用来补前段/后段。

### 4.2 后续补入高阻补片：证据核销

### 补片叠加后的同段分析

| 实际时间段 | 拍数 | 状态 | 依据 | 覆盖 | 采样 tick | 路径取值（落定后） |
| --- | --- | --- | --- | --- | --- | --- |
| [0, 10) | 10 | 已解除 | 两路有效电平一致 | known | 0 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |
| [10, 12) | 2 | 碰撞 | 两路有效 0/1 顶住 | known | 10 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [12, 13) | 1 | 已解除 | 补片明确高阻，碰撞解除 | supplemented_gap | 12 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（supplement:case_gap_supplement_highz.vcd）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `0z`→映射 `z`（supplement:case_gap_supplement_highz.vcd） |
| [13, 15) | 2 | 碰撞 | 两路有效 0/1 顶住 | known | 13 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `01`→映射 `1`（primary） |
| [15, 16) | 1 | 已解除 | 两路有效电平一致 | known | 15 | `M1.zero`←`bench.ZERO`：原始 `0`→映射 `0`（primary）<br>`M1.x`←`bench.X[1:0]` [1:0]/desc 原位bit0：原始 `00`→映射 `0`（primary） |

- 已证连续区间内**没有**达到门槛的告警。
- 未达门槛连续段 [10, 12)（2 拍 < 3）：已证连续碰撞仅 2 拍，不足门槛 3 拍，不报警
- 未达门槛连续段 [13, 15)（2 拍 < 3）：已证连续碰撞仅 2 拍，不足门槛 3 拍，不报警
- 本段无缺录未知段，全部时间段均有记录支撑（或缺口已被补片落为明确记录）。

## 五、缺录连续性证据台账（待复核 → 补高阻核销）

台账文件 `output/continuity_ledger.json`；当前记录 1 条，待复核 0 条，当前可能告警 0 条。

| 证据号 | 段 | 缺口 | 状态 | 可能首报 | 核销方式 |
| --- | --- | --- | --- | --- | --- |
| PE-001 | CASE-GAP-12 | [12, 13) | cleared_supplemented_highz | 13 | supplemented_explicit_highz |

**PE-001**（`CASE-GAP-12`，缺口 [12, 13)）
- 2026-12-07T05:50:48+08:00 `opened_due_to_missing_recording`（run=phase1-gap-baseline（主记录缺录，未补片））：缺口无法证实连续或恢复；按规则单列可能首报，保留待复核证据
- 2026-12-07T05:50:48+08:00 `cleared_after_supplement_highz`（run=phase2-supplement-highz（后续补上高阻））：补片 fixtures/waveforms/case_gap_supplement_highz.vcd 显示缺口拍 [12,13) 的 bench.X[1:0]=b0z，工单原位 bit0 为高阻 z，碰撞条件不成立（真实恢复）；后段 [13,15) 仍为 2 拍，不足门槛。
- 核销结论：缺口拍被补片证明为明确高阻、碰撞解除；桥接假设不成立，不再作为可能告警

按题面要求，台账始终保留这一条证据的完整轨迹；补上高阻后它状态为 `cleared_supplemented_highz`，并从 `possible_alarms` 中移除，不再作为可能告警。

## 六、机器自检（题面断言）

| 编号 | 结果 | 断言 | 实测 |
| --- | --- | --- | --- |
| C1 | 通过 | 回执 RCV-A-001（S、T 均无碰撞）唯一匹配第一版 WO-V1，且与封存 SEAL-RCV-A 一致 | required=WO-V1; seal_match=True; V1 S=no_collision,T=no_collision; V2 T=collision |
| C2 | 通过 | 回执 RCV-B-002（S 无、T 有）唯一匹配第二版 WO-V2，且与封存 SEAL-RCV-B 一致 | required=WO-V2; seal_match=True; V2 S=no_collision,T=collision; V1 T=no_collision |
| C3 | 通过 | 两回执同装两版被拒绝：不存在同时满足两者的单一版本 | rejection=ONE_WORK_ORDER_VERSION_PER_SEAL; satisfaction={'RCV-A-001': {'WO-V1': True, 'WO-V2': False}, 'RCV-B-002': {'WO-V1': False, 'WO-V2': True}} |
| C4 | 通过 | 换线判例：[10,14) 连续 4 拍、12 换线不重计，三拍门槛在 13 报一次，起点 10 | alarms=[(13, '[10, 14)')]; handoffs=[(12, ['bench.DRV_A'], ['bench.DRV_B'])] |
| C5 | 通过 | 高阻判例：[12,13) 明确高阻解除，[10,12)=2 拍与 [13,14)=1 拍均不报 | alarms=0; subthreshold=[(10, 12, 2), (13, 14, 1)]; span12=released/invalid_drive; x=0z->z |
| C6 | 通过 | 缺录基线：无确认告警；前段 [10,12)、后段 [13,15) 各 2 拍；可能首报范围 [13,13] 待复核 | runs=[(10, 12, 2), (13, 15, 2)]; candidate={'meter_id': 'M1', 'bus_id': 'BUS-X', 'gap_interval': '[12, 13)', 'gap_start': 12, 'gap_end': 13, 'gap_length_ticks': 1, 'proven_prefix': '[10, 12)', 'proven_suffix': '[13, 15)', 'prefix_length_ticks': 2, 'suffix_length_ticks': 2, 'threshold_ticks': 3, 'bridge_reachable': True, 'earliest_possible_first_report': 13, 'possible_first_report_range': {'start': 13, 'end': 13}, 'possible_first_report_instances': [13], 'condition': '若缺口 [12, 13) 内碰撞持续（t=12 的换线不解除），则前段 [10, 12) 的 2 拍 + 缺口 1 拍达到 3 拍门槛，首报时刻为 13', 'cannot_confirm_first_report_at_13': True, 'cannot_declare_definitely_no_report': True, 'rule': '缺口不能用于补已证连续时长；仅单列假设性可能首报'}; ledger_pending=1 |
| C7 | 通过 | 补高阻后：[12,13) 落为补片高阻解除，无候选、无告警；PE-001 核销且不再列为可能告警 | supp_span12=released/supplemented_highz coverage=supplemented_gap; pe_status=cleared_supplemented_highz; possible=[] |
| C8 | 通过 | 告警可回溯到原波形、真实连续开始点与实际接线 | trace={'alarm_time': 13, 'vcd': 'waveforms/case_switch.vcd', 'continuity_start_tick': 10, 'wiring_version': 'WO-DIRECT', 'can_trace_to_waveform': True} |
| C9 | 通过 | 全部工单 VCD 引用均能在波形中解析（vcdvcd） | 所有 path.vcd_reference 均命中 references_to_ids |

全部通过：**True**

## 七、复现与追溯入口

- 一键复现：`scripts/run_verification.sh`（生成夹具 → 核查 → 单元测试）；或 `.venv/bin/python run_audit.py`。
- 机器可读结果：`output/audit_result.json`；证据台账：`output/continuity_ledger.json`；缺录待复核证据原件：`output/continuity_evidence_PE-001_pending.json`；缺录待复核快照：`output/report_gap_pending.md`。
- 回溯链：报告中每条告警的 `trace`/证据路径给出 `告警时刻 → VCD 文件与 tick → vcdvcd 信号引用（含位段）→ 工单版本与原位/方向/取反映射 → 连续开始点`。
- 时间段交付：时间线以 `[start,end)` 紧凑跨度呈现；长停录只保留一个缺口区间，不展开为逐 tick 网格。

> 说明：工作区随题提供的是 vcdvcd 库快照，未附带本题原始波形/工单文件；`fixtures/` 下的 VCD 与单据由 `tools/build_fixtures.py` 按题面逐段数值重建，用于以 vcdvcd 端到端验证本核查方法；工具本身读取同结构的真实工单/台账/VCD 即可直接用于旧波形核档。
