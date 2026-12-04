# 855 分拨确认与交货批次还原

- 采购订单：`PO-59488`
- 原始 PO1 行数：2
- 有效确认量：24 件
- 已实际发车：0 件
- 仍可改份额：24 件
- 初始共同超量：12 件
- 未确定原行待核：3 件

## 有效确认项

| 确认项 / ACK | 修订 | 原 PO1 行 | 货品 | 原批号 | 外包装 | 计量与许可 | 确认量(件) | 已交货(件) | 仍可改(件) | 状态 |
|---|---:|---:|---|---|---|---|---:|---:|---:|---|
| `PO-59488-R2-L1-A1` | 2 | 1 | RED-BUCKLE | `X` | `OUTER-X` | 12 PC directly confirmed | 12 | 0 | 12 | 已签新 ACK |
| `PO-59488-R1-L2-A1` | 1 | 2 | BLUE-BUCKLE | `X` | `OUTER-X` | 2 CA × 6 PC/CA = 12 PC | 12 | 0 | 12 | 原许可继续有效 |

## 已交货关联

| 发车签单 | 发运单 | PO1 行 | 确认项 | 原批号 | 外包装 | 数量(件) | 状态 | 时间 |
|---|---|---:|---|---|---|---:|---|---|
| `DSP-59488-L1-X-001` | `SHP-59488-RED-001` | 1 | `PO-59488-R2-L1-A1` | `X` | `OUTER-X` | 6 | 已撤回 | 2026-12-05T10:15:00+08:00 |

## 实物批次共用台账

| 批号 | 外包装 | 库房签收总件数 | 多行确认合计 | 已发车 | 待交货 | 发车后实物结存 | 确认后容量余额 | 共用 PO1 行 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `X` | `OUTER-X` | 24 | 24 | 0 | 24 | 24 | 0 | L1, L2 |

同一外包装号 `OUTER-X` 被两行 ACK 读到，但批次 `X` 的 24 实件只按库房签收计数一次。

## 初始共同超量

- 来源修订：`PO-59488-855-revision-01.edi` / REV-1
- 批次：`X`；外包装：`OUTER-X`
- ACK 外推毛量：36 件；库房实签：24 件；共同超量：12 件
- 涉及原行：L1, L2
- 处理：list_common_excess_and_await_line_level_signature；不得自动签成 36 件。

## 两份 855 修订的 PO1/ACK 还原

### REV-01 — `PO-59488-855-revision-01.edi`

- BAK：purpose=`00`，ack=`AC`，日期=`2026-12-01`，ST=`0001`
- 批次 `X`：ACK 毛量 36 件；库房签收 24 件；超量 12 件；行 L1, L2
  - `PO-59488-R1-L1-A1` PO1 L1 RED-BUCKLE：2 CA × 12 PC/CA = 24 PC
  - `PO-59488-R1-L2-A1` PO1 L2 BLUE-BUCKLE：2 CA × 6 PC/CA = 12 PC

### REV-02 — `PO-59488-855-revision-02.edi`

- BAK：purpose=`04`，ack=`AC`，日期=`2026-12-04`，ST=`0002`
- 批次 `X`：ACK 毛量 12 件；库房签收 24 件；超量 0 件；行 L1
  - `PO-59488-R2-L1-A1` PO1 L1 RED-BUCKLE：12 PC directly confirmed

## 换外包装修订份额

- `CHG-59488-L1-OUTER-Y`：L1 从 `X`/`OUTER-X` 换到 `Y`/`OUTER-Y`
- 请求全量 24 件；保留在原批次的已发车锁定份额 0 件；新目标份额 24 件。
- 新份额构成：未交确认份额移动 12 件 + 订单未确认余额 12 件。
- 状态：pending_target_warehouse_confirmation；原发车关联仍在原仓：否。

## 待核确认

| 确认号 | 批次 | 外包装 | 申报量(件) | 缺失信息 | 保留的可证实部分 |
|---|---|---|---:|---|---|
| `WH-CONF-59488-U1` | `X` | `OUTER-X` | 3 | original-PO1-line-not-determinable | `X/OUTER-X/3 PC` |

## 修订回执与迟到处理

| 文件 | 修订 | 到达时间 | 迟到 | 处置 | 分行结果 |
|---|---:|---|---|---|---|
| `PO-59488-855-revision-01.edi` | R1 | 2026-12-01T09:05:00+08:00 | 否 | 按修订顺序接收 | L1: 被更新行 ACK 取代; L2: 保留为有效原回执 |
| `PO-59488-855-revision-02.edi` | R2 | 2026-12-04T16:05:00+08:00 | 否 | 按修订顺序接收 | L1: 保留为有效原回执 |

## 发布前不变量

- **PASS** `shared_physical_batch_counted_once`：Batch X warehouse signature is 24 pieces and is shared by PO1 lines 1 and 2; the same OUTER-X label does not create a second physical count.
- **PASS** `initial_common_excess_not_signed_as_36`：Revision 1 extrapolates 24 pieces for line 1 and 12 for line 2; the 12-piece common excess is published as an exception.
- **PASS** `new_line1_confirmation_is_effective`：Line 1 uses the signed REV-02 ACK for 12 pieces; line 2 retains its REV-01 allowance of 2 boxes × 6 pieces = 12.
- **PASS** `six_shipped_pieces_remain_linked_to_original_batch`：Withdrawal WD-59488-L1-X-001 marks DSP-59488-L1-X-001 withdrawn while retaining the original PO1/batch/outer association; line 1 modifiable share returns to 12.
- **PASS** `relocation_new_share_excludes_locked_delivery`：After the withdrawal signoff is received, the 6 pieces are no longer locked and the full 24-piece line balance is recalculated for the new outer package.
- **PASS** `unresolved_shared_batch_confirmation_is_separated`：WH-CONF-59488-U1 is listed as pending review while its batch X, OUTER-X and 3-piece provable claim are retained.
- **PASS** `late_old_revision_does_not_replace_new_confirmation`：Revision selection is line-aware; a reversed arrival order is covered by the late-arrival specification.
- **PASS** `withdrawal_signoff_recalculates_available_quantity`：The withdrawn departure signoff removes the 6-piece delivery lock; batch X available/modifiable shares are recalculated from 18 to 24 pieces.

