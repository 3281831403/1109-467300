# 两版日报方法同站日校对报告（pyet）

- 数据状态：`current`（`current`=按撤回台账后的现表；`pre_withdrawal`=恢复台账原值）
- 旧式（旧刊日报口径）：**FAO56 Penman-Monteith** → `pyet.pm_fao56`，仅用实测湿度求水汽压，无另报 ea、无估算回退
- 新式：**Priestley-Taylor** → `pyet.priestley_taylor`（直接净辐射 `rn`，按登记补测/一日沿用规则备料）
- 差值约定：`new_minus_old`（报告中 Δ = 新式 − 旧式，除非策略另有声明）
- 可比判定：交接入口按本次输入规则逐站逐日核验，两式均实际参与且交付值有限；函数裁零得到的 `0.0` 计为真实结果

## 1. 总览

- 共同可比站日数：**4**；共同天 pooled 均差：**0.1128 mm/d**
- 逐站均差的简单平均：**0.1128 mm/d**
- 按法定站权合并（仅在仍有共同日的站间归一）：**0.1068 mm/d**
- 归一后权重：`DB-01`=0.6000，`DB-02`=0.4000
- 共同日为零、单列不参与权重合并的站：`DB-03`

## 2. 共同天配对明细（按原时间索引）

| 站 | 日期 | 旧 FAO56 | 新 PT | Δ(新−旧) | 新是否裁零 | rn 来源 |
|---|---|---:|---:|---:|:---:|---|
| DB-01 | 2026-01-05 | 2.9075 | 3.1409 | 0.2334 | 否 | routine |
| DB-01 | 2026-01-06 | 0.0677 | 0.0000 | -0.0677 | 是(原值-0.0445) | routine |
| DB-02 | 2026-01-05 | 2.5534 | 2.8669 | 0.3136 | 否 | routine |
| DB-02 | 2026-01-08 | 2.7357 | 2.7075 | -0.0282 | 否 | routine |

## 3. 逐站可比覆盖与均差

| 站 | 法定权重 | 表内天数 | 旧式可算 | 新式可算 | 共同天数 | 共同日期 | 逐站均差 | 旧式共同均值 | 旧式自有覆盖均值 | 旧刊刊印均值 | 与旧刊差 |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| DB-01 | 0.600 | 4 | 2 | 4 | **2** | 2026-01-05, 2026-01-06 | 0.0829 | 1.4876 | 1.4876 | 1.97 | -0.4824 |
| DB-02 | 0.400 | 6 | 2 | 5 | **2** | 2026-01-05, 2026-01-08 | 0.1427 | 2.6445 | 2.6445 | 2.65 | -0.0055 |
| DB-03 | — | 3 | 0 | 2 | **0** | — | — | — | — | — | — |

### 3.1 各公式可算日数与缺件说明

- **旧式 FAO56**：可算 4/13 站日；拒因计数：missing:rh×2, missing:rn×2, missing:tmean×1, missing:wind×2, non_finite:rn×1, out_of_range:rh×2, out_of_range:rn×1, out_of_range:wind×1, withdrawn:rh×1
- **新式 PT**：可算 11/13 站日；拒因计数：missing:tmean×1, rn_breakpoint_unresolved:rn×1

逐站缺件明细见 `crosscheck_daily_audit.csv` 的 `old_reasons` / `new_reasons` 列。

## 4. 交付值配对台账与出窗查询

下表登记所有“两侧都有交付数”的站日（含已退出共同窗口的日子）；可用 `report.pair_lookup(station_id, date)` 按原时间索引查到被放在一对的两个交付值。

| 站 | 日期 | 旧交付值(来源) | 新交付值 | 交付差 | 当前是否可比 | 排除原因 |
|---|---|---:|---:|---:|:---:|---|
| DB-01 | 2026-01-05 | 2.9100(archived_report) | 3.1409 | 0.2309 | 是 | — |
| DB-01 | 2026-01-06 | 0.0700(archived_report) | 0.0000 | -0.0700 | 是 | — |
| DB-01 | 2026-01-08 | 2.9200(archived_report) | 2.8485 | -0.0715 | 否 | old_archived_final_without_current_input_basis;withdrawn_measurement;old_gate:withdrawn:rh |
| DB-02 | 2026-01-05 | 2.5500(archived_report) | 2.8669 | 0.3169 | 是 | — |
| DB-02 | 2026-01-08 | 2.7400(archived_report) | 2.7075 | -0.0325 | 是 | — |

## 5. 之前打印均值误差的来源

- 旧打印记录的均值差：**0.030 mm/d**，范围站：DB-01
- 用交付台账按“有两个产物即配对”的旧规则重算：**0.029807 mm/d**（3 对）；能否复现旧打印值：是
- 同一范围按本次输入规则的正确共同天均差：**0.082865 mm/d**，共同日：DB-01|2026-01-05, DB-01|2026-01-06
- 混入旧打印、但当前不具备可比依据的配对：
  - `DB-01|2026-01-08`：旧交付 2.9200 / 新交付 2.8485，差 -0.0715；原因：old_archived_final_without_current_input_basis;withdrawn_measurement;old_gate:withdrawn:rh
- 溯源结论：之前打印的均值误差来自旧日报归档列的“按产物存在即配对”口径：它把已撤回实测湿度、不再具备确认依据的站日（DB-01 2026-01-08，旧归档最终数 2.92）仍与新式当日交付值配对，且旧值用刊印/归档的两位小数；校正入口只保留按本次输入规则两式均实际可算的共同站日，并严格按原时间索引配对、按法定站权合并。

## 6. 撤回前后查询与受影响输入/结果

| 状态 | 法定加权均差 | 站 | 共同日期 | 共同数 | 逐站均差 | 旧式可算日 | 与旧刊差 |
|---|---:|---|---|---:|---:|---:|---:|
| 撤回后(当前) | 0.1068 | DB-01 | 2026-01-05, 2026-01-06 | 2 | 0.0829 | 2 | -0.4824 |
| 撤回后(当前) | 0.1068 | DB-02 | 2026-01-05, 2026-01-08 | 2 | 0.1427 | 2 | -0.0055 |
| 撤回后(当前) | 0.1068 | DB-03 | — | 0 | — | 0 | — |
| 撤回前(恢复原值) | 0.0755 | DB-01 | 2026-01-05, 2026-01-06, 2026-01-08 | 3 | 0.0308 | 3 | -0.0043 |
| 撤回前(恢复原值) | 0.0755 | DB-02 | 2026-01-05, 2026-01-08 | 2 | 0.1427 | 2 | -0.0055 |
| 撤回前(恢复原值) | 0.0755 | DB-03 | — | 0 | — | 0 | — |

### 受影响的原输入与结果

- `DB-01 2026-01-08 rh`（台账原值 64.0000，来源 routine，事由 humidity_measurement_withdrawn_no_confirmation_basis）
  - 原输入 `rh`：当前值 — → 撤回前恢复 64.0000
  - 结果：旧式 — → 2.9220；新式 2.8485 → 2.8485
  - 可比状态：当前 否；撤回前 是；变化的结果项：old_fao56
- `DB-02 2026-01-06 rn`（台账原值 9.6000，来源 supplement:bureau_qc，事由 approved_supplemental_net_radiation_revoked）
  - 原输入 `rn`：当前表值 — → 撤回前恢复 9.6000；有效辐射料：当前 `carryforward:2026-01-05:routine`（rn=9.5000） vs 撤回前 `supplement:bureau_qc`（rn=9.6000）
  - 结果：旧式 — → —；新式 2.8810 → 2.9113
  - 可比状态：当前 否；撤回前 否；变化的结果项：new_pt, rn_effective

**撤回前后全部发生变化的站日（含 D+1 沿用级联）：**
- `DB-01 2026-01-08` 变化字段：old_value, old_eligible, comparable, old_reasons, pair_status
  - `old_value`：当前 — → 撤回前 2.9220
  - `old_eligible`：当前 否 → 撤回前 是
  - `comparable`：当前 否 → 撤回前 是
  - `old_reasons`：当前 withdrawn:rh → 撤回前 （空）
  - `pair_status`：当前 archived_old_without_current_basis → 撤回前 common
- `DB-02 2026-01-06` 变化字段：rn_effective, rn_kind, rn_provenance, new_value, old_reasons
  - `rn_effective`：当前 9.5000 → 撤回前 9.6000
  - `rn_kind`：当前 carryforward → 撤回前 supplement
  - `rn_provenance`：当前 carryforward:2026-01-05:routine → 撤回前 supplement:bureau_qc
  - `new_value`：当前 2.8810 → 撤回前 2.9113
  - `old_reasons`：当前 missing:rn → 撤回前 source_not_accepted:rn[kind=supplement]
- `DB-02 2026-01-07` 变化字段：rn_effective, rn_kind, rn_provenance, new_value, new_eligible, new_reasons, pair_status
  - `rn_effective`：当前 — → 撤回前 9.6000
  - `rn_kind`：当前 none → 撤回前 carryforward
  - `rn_provenance`：当前 （空） → 撤回前 carryforward:2026-01-06:supplement:bureau_qc
  - `new_value`：当前 — → 撤回前 2.8829
  - `new_eligible`：当前 否 → 撤回前 是
  - `new_reasons`：当前 rn_breakpoint_unresolved:rn → 撤回前 （空）
  - `pair_status`：当前 neither → 撤回前 new_only

> 辐射补测纪律：补单日断点只取过去最近一次合格实测净辐射且最多沿用一天；派生沿用值不得再作为实测捐赠源；撤回日 D 的实测/补测在当前状态下被移除后，D+1 不得把 D 的值再次当作实测（若 D 与 D+1 间无其他合格实测且超出一天沿用，则 D+1 新式亦缺件，见上表 `DB-02 2026-01-07`）。另一公式同日若有独立数据，仍计该公式自己的覆盖。

## 7. 旧刊逐站刊印均值对照

- `DB-01`：旧刊刊印 1.97 mm/d；本次旧式自有覆盖均值 1.4876 mm/d；差（本次重算−刊印）= -0.4824 mm/d；旧式当前可算日期覆盖 2 天。
- `DB-02`：旧刊刊印 2.65 mm/d；本次旧式自有覆盖均值 2.6445 mm/d；差（本次重算−刊印）= -0.0055 mm/d；旧式当前可算日期覆盖 2 天。
- `DB-03`：调用方未提供旧刊刊印均值（且共同日 0 天，单列）。

## 8. 原结果层（calculate_all 照用）

已对 3 个站调用 `pyet.calculate_all` 生成全部 18 个方法的原结果矩阵（保留 pyet 原样，未改公式）；逐站逐日的 `FAO-56` / `Priestley-Taylor` 原结果已按原时间索引并入 `crosscheck_daily_audit.csv` 的 `ca_fao56_original` / `ca_pt_original` 列。校对配对的权威值来自交接入口按本次输入规则备料后调用的 `pyet.pm_fao56` / `pyet.priestley_taylor`；`calculate_all` 层使用表内 `rs/tmax/tmin` 走 pyet 原有辐射估算路径，仅作原结果留存与对照，不参与可比判定。

## 输出文件
- `crosscheck_common_pairs.csv`：共同可比站日配对与 Δ
- `crosscheck_daily_audit.csv`：逐站逐日输入、QC、rn 来源、两式原始/交付值与拒因
- `crosscheck_delivered_pairs.csv`：全部交付配对台账（含出窗日）
- `crosscheck_station_summary.csv`：逐站覆盖、均差、权重与旧刊差
- `crosscheck_results.json`：上述结果的结构化 JSON