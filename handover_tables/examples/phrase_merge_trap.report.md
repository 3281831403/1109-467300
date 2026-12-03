# 换班备注起算迁移检查与改写报告 — GSB1109-PERSONAL-59412-MERGE-TRAP

- 状态：**有合法方案（已按最小成本改写）** (`solved`)
- 枚举改写方案：3 个；合法：1 个；最优总成本：5
- 采集器：`parsedatetime.Calendar.nlp(text, sourceTime=anchor)` (parsedatetime 2.7)

## 最优改写（全部方案成本比较后的最小合法成本）

- 方案：`A0002`，总成本 `5`
- 选择：phrase-merge-1#day-phrase='May 5, 2026'

## 每条备注：原文 → 改完备注（含新旧位置对应与两回日期/分组核对）

### 备注 `phrase-merge-1` — 短语贴时点 + nlp 合成陷阱

- 原起算（old anchor）：`2026-05-04T12:00:00`
- 新起算（new anchor）：`2026-05-05T12:00:00`
- 原备注：`handover the day after tomorrow at 8am 9am`
- 改完备注：`handover May 5, 2026 at 8am 9am`
- 本条校验：通过

位置对应（仅获准位置可改）：

| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `phrase-merge-1#day-phrase` | — | [9, 31) | `the day after tomorrow` | [9, 20) | `May 5, 2026` | 5 |

真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：

| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `after tomorrow at 8am 9am` | 2026-05-05 09:00 | `[17, 42)` | ` May 5, 2026 at 8am 9am` | 2026-05-05 09:00 | `[8, 31)` | ✅ | ✅ |

## 逐条省成本但破坏同一口令的诱惑方案（必须排除）

- 独立最便宜选择：phrase-merge-1#day-phrase='May 5, 2026'
- 合计成本：`5`；整体合法：True
- 警告：cheapest per-note fixes chosen independently; this may split copies of one signed shift passphrase into different writings

## 全部改写方案成本比较

| 方案 | 选择 | 总成本 | 口令一致 | 合法 | 拒绝代码 |
| --- | --- | --- | --- | --- | --- |
| `A0000` | phrase-merge-1#day-phrase→'the day after tomorrow' | 0 | 是 | ❌ | date_mismatch |
| `A0001` | phrase-merge-1#day-phrase→'tomorrow' | 1 | 是 | ❌ | date_mismatch |
| `A0002` | phrase-merge-1#day-phrase→'May 5, 2026' | 5 | 是 | ✅ | — |

## 结论

所有合法方案已比较成本，最小成本方案为 `A0002`（总成本 5）。
- `phrase-merge-1`：`handover the day after tomorrow at 8am 9am` → `handover May 5, 2026 at 8am 9am`；重读结果与原真实解析一致（2026-05-05 09:00）。
