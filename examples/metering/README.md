# 本地换表充电核算小样

这套小样在没有现场设备的情况下，用原始 OCPP 消息结构复刻同一个场站的
一次离线换表，覆盖 OCPP 1.6 旧柜与 OCPP 2.0.1 新柜两路上报。

## 文件

- `maintenance_book.json` — 维护簿：旧/新电表表号、是否共表、真正离线换表
  时点与确认的接续读数、事务到充电会话的映射。
- `frames_v16.json` — 旧柜 OCPP 1.6 帧（`StartTransaction` / `MeterValues`
  / `StopTransaction`），每条都是线上 OCPP Call 结构
  `[2, uniqueId, action, payload]`。
- `frames_v201.json` — 新柜 OCPP 2.0.1 帧（`TransactionEvent` 的
  Started/Updated/Ended），结构与 `TransactionEventRequest.json` 一致。
- `group_caps.json` — 原档里覆盖整组（不是单辆车）的电量上限。

## 场景要点

- 连接器 1：换表不共表，换表已确认，旧表终读 1200 Wh、新表新零点 0 Wh。
- 连接器 2：旧新柜共用同一只电表，读数应在同一寄存器上单调延续。
- 连接器 3：换表未确认，10:08–10:12 为离线区间，后段同号电表实际是新零点；
  区间内电量只给最小 0 Wh、最大 180 Wh（整组上限，不得用各车最大值相加）。
- 同一物理采样在同一时刻同时给总表与 L1/L2 两个完整分相，下一班只报其中
  一相；分相只做交叉核验，不并入账单。
- 帧里混入 `Power.Active.Import` 等瞬时量，以及重复/冲突上报。

## 运行

```
.venv/bin/python -m ocpp.contrib.metering \
  --maintenance examples/metering/maintenance_book.json \
  --frames examples/metering/frames_v16.json examples/metering/frames_v201.json \
  --caps examples/metering/group_caps.json
```

加 `--format json` 取机读报告，加 `--out report.json` 落盘。

## 预期核算结果（Wh）

| 会话 | 入账累计增量 | 说明 |
| --- | --- | --- |
| S-A | 330 | 旧表 200 + 新表 130，换表由维护簿锚定 |
| S-B | 250 | 共表单调增长，无换表缺口 |
| S-C | 190 | 旧表 90 + 新表 100，另开 0–180 Wh 缺口 |
| 场站合计 | 770（确定入账）.. 950（含整组上限） | |

分钟汇总保留原采样时间边界；瞬时量不补差，同一物理采样的两路报告不重复相加。

## 复验

```
.venv/bin/pytest ocpp/contrib/metering/tests -q
```

测试会先用本库自带的 OCPP 1.6 / 2.0.1 JSON Schema 校验小样帧，再逐条复验
去重、分相核验、换表接续、新零点、组上限与分钟边界等计费规则。
