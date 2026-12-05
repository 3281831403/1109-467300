# 不能共同办理的原码 × 读端清册

共 24 笔对照记录，其中 20 笔为不能用同一份参数共同办理的原码×读端（每笔均附边际代价）；另有 4 笔 SEG-05 pydicom 读端记录为批准候选侧对照。

## 边际结论（保住哪笔旧临界查验 ⇒ 最省方案加几份）

| 冲突组 | 被保住的旧临界查验类 | 增加的附件 | 计数变化 |
|---|---|---|---|
| CG-SLOPE-REWRITE | SEG-05 线性读端在 4 个临界码上的旧台查验 `OLDCHK-S05-G-*`（ATT-D 既有斜率） | `ATT-D` | 候选闭包 7 → 全量最省 8（+1） |
| CG-NEG-SHARED | SEG-06/SEG-07 在共用负码段 N 上的补验旧查验 `OLDCHK-S06-M1-*` / `OLDCHK-S07-M2-*` | `ATT-M1` 与 `ATT-M2` 各保留一份 | 合并设想 1 → 可行拆分 2（+1） |
| （旧签强制，非冲突笔） | SEG-03 序列标签旧签 `OLD-SIGN-7` → `OLDCHK-S03-*` | `ATT-O` | 禁令禁止新建附件改读他参，`ATT-O` 为 8 份基线强制成员 |

## 不能共同办理明细（20 笔，逐笔边际）

| 笔ID | 组 | 段/帧 | 原码 | 读端 | 已通过读数 | 算出参数 | 旧临界查验 | 边际代价 |
|---|---|---|---:|---|---:|---|---|---|
| `LED-MUT-c-6-linear` | CG-SLOPE-REW | SEG-05/S05-G | -6 | linear | 188 | `ATT-D` | `OLDCHK-S05-G-00-c-6` | +1 份 → `ATT-D` |
| `LED-MUT-c-2-linear` | CG-SLOPE-REW | SEG-05/S05-G | -2 | linear | 196 | `ATT-D` | `OLDCHK-S05-G-01-c-2` | +1 份 → `ATT-D` |
| `LED-MUT-c+0-linear` | CG-SLOPE-REW | SEG-05/S05-G | 0 | linear | 200 | `ATT-D` | `OLDCHK-S05-G-02-c+0` | +1 份 → `ATT-D` |
| `LED-MUT-c+4-linear` | CG-SLOPE-REW | SEG-05/S05-G | 4 | linear | 208 | `ATT-D` | `OLDCHK-S05-G-03-c+4` | +1 份 → `ATT-D` |
| `LED-NEG-c-4-SEG-06-linear` | CG-NEG-SHARE | SEG-06/S06-M1 | -4 | linear | 380 | `ATT-M1` | `OLDCHK-S06-M1-04-c-4` | +1 份 → `ATT-M1` |
| `LED-NEG-c-4-SEG-06-pydicom_lut` | CG-NEG-SHARE | SEG-06/S06-M1 | -4 | pydicom_lut | 380 | `ATT-M1` | `OLDCHK-S06-M1-04-c-4` | +1 份 → `ATT-M1` |
| `LED-NEG-c-4-SEG-07-linear` | CG-NEG-SHARE | SEG-07/S07-M2 | -4 | linear | 322 | `ATT-M2` | `OLDCHK-S07-M2-04-c-4` | +1 份 → `ATT-M2` |
| `LED-NEG-c-4-SEG-07-pydicom_lut` | CG-NEG-SHARE | SEG-07/S07-M2 | -4 | pydicom_lut | 322 | `ATT-M2` | `OLDCHK-S07-M2-04-c-4` | +1 份 → `ATT-M2` |
| `LED-NEG-c-3-SEG-06-linear` | CG-NEG-SHARE | SEG-06/S06-M1 | -3 | linear | 385 | `ATT-M1` | `OLDCHK-S06-M1-05-c-3` | +1 份 → `ATT-M1` |
| `LED-NEG-c-3-SEG-06-pydicom_lut` | CG-NEG-SHARE | SEG-06/S06-M1 | -3 | pydicom_lut | 385 | `ATT-M1` | `OLDCHK-S06-M1-05-c-3` | +1 份 → `ATT-M1` |
| `LED-NEG-c-3-SEG-07-linear` | CG-NEG-SHARE | SEG-07/S07-M2 | -3 | linear | 329 | `ATT-M2` | `OLDCHK-S07-M2-05-c-3` | +1 份 → `ATT-M2` |
| `LED-NEG-c-3-SEG-07-pydicom_lut` | CG-NEG-SHARE | SEG-07/S07-M2 | -3 | pydicom_lut | 329 | `ATT-M2` | `OLDCHK-S07-M2-05-c-3` | +1 份 → `ATT-M2` |
| `LED-NEG-c-2-SEG-06-linear` | CG-NEG-SHARE | SEG-06/S06-M1 | -2 | linear | 390 | `ATT-M1` | `OLDCHK-S06-M1-06-c-2` | +1 份 → `ATT-M1` |
| `LED-NEG-c-2-SEG-06-pydicom_lut` | CG-NEG-SHARE | SEG-06/S06-M1 | -2 | pydicom_lut | 390 | `ATT-M1` | `OLDCHK-S06-M1-06-c-2` | +1 份 → `ATT-M1` |
| `LED-NEG-c-2-SEG-07-linear` | CG-NEG-SHARE | SEG-07/S07-M2 | -2 | linear | 336 | `ATT-M2` | `OLDCHK-S07-M2-06-c-2` | +1 份 → `ATT-M2` |
| `LED-NEG-c-2-SEG-07-pydicom_lut` | CG-NEG-SHARE | SEG-07/S07-M2 | -2 | pydicom_lut | 336 | `ATT-M2` | `OLDCHK-S07-M2-06-c-2` | +1 份 → `ATT-M2` |
| `LED-NEG-c-1-SEG-06-linear` | CG-NEG-SHARE | SEG-06/S06-M1 | -1 | linear | 395 | `ATT-M1` | `OLDCHK-S06-M1-07-c-1` | +1 份 → `ATT-M1` |
| `LED-NEG-c-1-SEG-06-pydicom_lut` | CG-NEG-SHARE | SEG-06/S06-M1 | -1 | pydicom_lut | 395 | `ATT-M1` | `OLDCHK-S06-M1-07-c-1` | +1 份 → `ATT-M1` |
| `LED-NEG-c-1-SEG-07-linear` | CG-NEG-SHARE | SEG-07/S07-M2 | -1 | linear | 343 | `ATT-M2` | `OLDCHK-S07-M2-07-c-1` | +1 份 → `ATT-M2` |
| `LED-NEG-c-1-SEG-07-pydicom_lut` | CG-NEG-SHARE | SEG-07/S07-M2 | -1 | pydicom_lut | 343 | `ATT-M2` | `OLDCHK-S07-M2-07-c-1` | +1 份 → `ATT-M2` |

## 分组完整对照（含批准候选侧）

### 一、突变组 SEG-05：改成既有斜率后两读端分叉（+ATT-D）

| 笔ID | 段/帧 | 原码 | 读端 | 已通过读数 | 算出参数 | 批准候选 | 可单份共同办理 | 旧临界查验 | 边际 |
|---|---|---:|---|---:|---|---|:---:|---|---|
| `LED-MUT-c-6-linear` | SEG-05/S05-G | -6 | linear | 188 | `ATT-D` | `ATT-G` | 否 | `OLDCHK-S05-G-00-c-6` | +1 份 → `ATT-D`（approved_candidate_only_closure） |
| `LED-MUT-c-6-pydicom_lut` | SEG-05/S05-G | -6 | pydicom_lut | 282 | `ATT-G` | `ATT-G` | 是 | `OLDCHK-S05-G-00-c-6` | 批准候选通道，无额外份 |
| `LED-MUT-c-2-linear` | SEG-05/S05-G | -2 | linear | 196 | `ATT-D` | `ATT-G` | 否 | `OLDCHK-S05-G-01-c-2` | +1 份 → `ATT-D`（approved_candidate_only_closure） |
| `LED-MUT-c-2-pydicom_lut` | SEG-05/S05-G | -2 | pydicom_lut | 294 | `ATT-G` | `ATT-G` | 是 | `OLDCHK-S05-G-01-c-2` | 批准候选通道，无额外份 |
| `LED-MUT-c+0-linear` | SEG-05/S05-G | 0 | linear | 200 | `ATT-D` | `ATT-G` | 否 | `OLDCHK-S05-G-02-c+0` | +1 份 → `ATT-D`（approved_candidate_only_closure） |
| `LED-MUT-c+0-pydicom_lut` | SEG-05/S05-G | 0 | pydicom_lut | 300 | `ATT-G` | `ATT-G` | 是 | `OLDCHK-S05-G-02-c+0` | 批准候选通道，无额外份 |
| `LED-MUT-c+4-linear` | SEG-05/S05-G | 4 | linear | 208 | `ATT-D` | `ATT-G` | 否 | `OLDCHK-S05-G-03-c+4` | +1 份 → `ATT-D`（approved_candidate_only_closure） |
| `LED-MUT-c+4-pydicom_lut` | SEG-05/S05-G | 4 | pydicom_lut | 312 | `ATT-G` | `ATT-G` | 是 | `OLDCHK-S05-G-03-c+4` | 批准候选通道，无额外份 |

说明：逐笔完整边际理由见 `reports/conflict_ledger.json` 中各笔的 `marginal_attachment_cost.rule` 与 `reports/min_attachments.json` 的反事实求解。

### 二、SEG-06/SEG-07 共用负码段证伪共享（M1/M2 必须各带一份）

| 笔ID | 段/帧 | 原码 | 读端 | 已通过读数 | 算出参数 | 批准候选 | 可单份共同办理 | 旧临界查验 | 边际 |
|---|---|---:|---|---:|---|---|:---:|---|---|
| `LED-NEG-c-4-SEG-06-linear` | SEG-06/S06-M1 | -4 | linear | 380 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-04-c-4` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-4-SEG-06-pydicom_lut` | SEG-06/S06-M1 | -4 | pydicom_lut | 380 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-04-c-4` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-4-SEG-07-linear` | SEG-07/S07-M2 | -4 | linear | 322 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-04-c-4` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-4-SEG-07-pydicom_lut` | SEG-07/S07-M2 | -4 | pydicom_lut | 322 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-04-c-4` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-3-SEG-06-linear` | SEG-06/S06-M1 | -3 | linear | 385 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-05-c-3` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-3-SEG-06-pydicom_lut` | SEG-06/S06-M1 | -3 | pydicom_lut | 385 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-05-c-3` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-3-SEG-07-linear` | SEG-07/S07-M2 | -3 | linear | 329 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-05-c-3` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-3-SEG-07-pydicom_lut` | SEG-07/S07-M2 | -3 | pydicom_lut | 329 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-05-c-3` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-2-SEG-06-linear` | SEG-06/S06-M1 | -2 | linear | 390 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-06-c-2` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-2-SEG-06-pydicom_lut` | SEG-06/S06-M1 | -2 | pydicom_lut | 390 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-06-c-2` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-2-SEG-07-linear` | SEG-07/S07-M2 | -2 | linear | 336 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-06-c-2` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-2-SEG-07-pydicom_lut` | SEG-07/S07-M2 | -2 | pydicom_lut | 336 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-06-c-2` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-1-SEG-06-linear` | SEG-06/S06-M1 | -1 | linear | 395 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-07-c-1` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-1-SEG-06-pydicom_lut` | SEG-06/S06-M1 | -1 | pydicom_lut | 395 | `ATT-M1` | `ATT-M1` | 否 | `OLDCHK-S06-M1-07-c-1` | +1 份 → `ATT-M1`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-1-SEG-07-linear` | SEG-07/S07-M2 | -1 | linear | 343 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-07-c-1` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |
| `LED-NEG-c-1-SEG-07-pydicom_lut` | SEG-07/S07-M2 | -1 | pydicom_lut | 343 | `ATT-M2` | `ATT-M2` | 否 | `OLDCHK-S07-M2-07-c-1` | +1 份 → `ATT-M2`（attempted_single_shared_mid_attachment_ATT-MID-SHARED） |

说明：逐笔完整边际理由见 `reports/conflict_ledger.json` 中各笔的 `marginal_attachment_cost.rule` 与 `reports/min_attachments.json` 的反事实求解。
