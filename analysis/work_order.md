# 工单 WO-2026-1205-CP1：复合排班复算规则

站点：CP-1（EVSE 1、EVSE 2 两个实际端口，evseId=0 为站级）。
复算对象：本次只复算**接到的日表**——归档中实际收到的 SetChargingProfile /
ClearChargingProfile 报文所覆盖的 2026-12-05 日表（含跨零点溢出到
2026-12-06 的仍有效部分），不推演未收到的计划。

## 1. 用途（chargingProfilePurpose）叠加次序

每个 EVSE 每个时刻的有效上限 = 以下各层同时取 min（单位统一到 W 后比较）：

1. `ChargingStationExternalConstraints`（站级，evseId=0，外部约束）
2. `ChargingStationMaxProfile`（站级上限，evseId=0）
3. 端口级事务层：`TxProfile`（仅在其 transactionId 事务存续期内）；
   无有效 TxProfile 时落到 `TxDefaultProfile`。
   `TxProfile` 在事务期间**覆盖** `TxDefaultProfile`，事务结束即失效。
   evseId>0 的 TxDefaultProfile 只覆盖该端口；evseId=0 的
   TxDefaultProfile 对每个端口单独生效，且会被同用途、同端口、
   更高 stackLevel 的端口级 profile 取代（只取代该端口）。

## 2. 同用途 stack 规则

- 同一用途、同一作用域（站级或同一 evseId）内，**只有 stackLevel 最高
  且当前有效** 的一条 profile 参与合成；低 stackLevel 的被遮蔽而非叠加。
- 新 profile 与已有 profile 同 id 或同（用途, 作用域, stackLevel）时，
  按后到的 Accepted 替换。
- 只有回执为 `Accepted` 的 Set 才入库；`Rejected` 的 Set 不改变任何状态，
  端口继续沿用旧版本 profile。
- 回执为 `Accepted` 的 Clear 按 chargingProfileId / chargingProfileCriteria
  （evseId、用途、stackLevel）删除匹配项；`Unknown` 不改变状态。

## 3. 单位统一

- 统一输出单位为 W。
- 限额从电流（A）换入 W 时，采用**已签电压 230 V**（合同签署值，
  不用实测电压）：`limit_W = limit_A × 230`。
- W 报文原样采用，不做换算。

## 4. 相对起点（Relative / startSchedule）规则

- `Relative` 类型 profile 的相对起点以其报文中声明的 `startSchedule`
  锚定，**只锚定一次**。该起点被消费后即作废：
  跨日重放、窗口滚动、重复复算时，禁止把同一旧 profile 从该已用过的
  相对起点重新做起（禁止二次锚定/反复起表）。
- 起点已消费且有效期（duration）已过的 Relative profile，在另一天
  不得再次生效；有效期跨零点的，按原锚点时间轴自然延续到结束。

## 5. 回执缺失的处理

- 只有 CALL 没有 CALLRESULT 的 Set，按两种历史分别复算：
  H1 视为 Accepted、H2 视为 Rejected；两版都给出逐时段结果，
  并标注两版**共有的已证时间段**（两版有效上限完全一致的时段）。
- 缺失回执的报文不得在任何一版中被静默丢弃或静默接受。

## 6. 旧仪表粗表

- 旧仪表归档的 GetCompositeSchedule 结果只按整分钟对齐报粗结果；
  复算以原始 profile 的真实 startPeriod（秒级）为准。粗表与真实切换
  不一致的，以原始报文为准并记录差异。
