# 换班备注起算迁移检查与改写报告 — GSB1109-PERSONAL-59412

- 状态：**有合法方案（已按最小成本改写）** (`solved`)
- 枚举改写方案：9 个；合法：1 个；最优总成本：10
- 采集器：`parsedatetime.Calendar.nlp(text, sourceTime=anchor)` (parsedatetime 2.7)

## 最优改写（全部方案成本比较后的最小合法成本）

- 方案：`A0008`，总成本 `10`
- 选择：shift-1#tomorrow='May 5, 2026'; shift-2#tomorrow='May 5, 2026'

## 每条备注：原文 → 改完备注（含新旧位置对应与两回日期/分组核对）

### 备注 `shift-1` — 第一班（新起算改为 2026-05-05 中午）

- 原起算（old anchor）：`2026-05-04T12:00:00`
- 新起算（new anchor）：`2026-05-05T12:00:00`
- 原备注：`tomorrow at 8am`
- 改完备注：`May 5, 2026 at 8am`
- 本条校验：通过

位置对应（仅获准位置可改）：

| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `shift-1#tomorrow` | P-tomorrow-shift | [0, 8) | `tomorrow` | [0, 11) | `May 5, 2026` | 5 |

真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：

| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `tomorrow at 8am` | 2026-05-05 08:00 | `[0, 15)` | `May 5, 2026 at 8am` | 2026-05-05 08:00 | `[0, 18)` | ✅ | ✅ |

### 备注 `shift-2` — 第二班（新起算仍为 2026-05-04 中午）

- 原起算（old anchor）：`2026-05-04T12:00:00`
- 新起算（new anchor）：`2026-05-04T12:00:00`
- 原备注：`tomorrow at 9am`
- 改完备注：`May 5, 2026 at 9am`
- 本条校验：通过

位置对应（仅获准位置可改）：

| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `shift-2#tomorrow` | P-tomorrow-shift | [0, 8) | `tomorrow` | [0, 11) | `May 5, 2026` | 5 |

真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：

| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `tomorrow at 9am` | 2026-05-05 09:00 | `[0, 15)` | `May 5, 2026 at 9am` | 2026-05-05 09:00 | `[0, 18)` | ✅ | ✅ |

## 逐条省成本但破坏同一口令的诱惑方案（必须排除）

- 独立最便宜选择：shift-1#tomorrow='today'; shift-2#tomorrow='tomorrow'
- 合计成本：`1`；整体合法：False
- 警告：cheapest per-note fixes chosen independently; this may split copies of one signed shift passphrase into different writings
  - `passphrase_writing_mismatch`：passphrase 'P-tomorrow-shift' copies must be rewritten to the same writing but got 'today' at ['shift-1#tomorrow'], 'tomorrow' at ['shift-2#tomorrow']

## 全部改写方案成本比较

| 方案 | 选择 | 总成本 | 口令一致 | 合法 | 拒绝代码 |
| --- | --- | --- | --- | --- | --- |
| `A0000` | shift-1#tomorrow→'tomorrow'; shift-2#tomorrow→'tomorrow' | 0 | 是 | ❌ | date_mismatch |
| `A0001` | shift-1#tomorrow→'tomorrow'; shift-2#tomorrow→'today' | 1 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0002` | shift-1#tomorrow→'tomorrow'; shift-2#tomorrow→'May 5, 2026' | 5 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0003` | shift-1#tomorrow→'today'; shift-2#tomorrow→'tomorrow' | 1 | 否 | ❌ | passphrase_writing_mismatch |
| `A0004` | shift-1#tomorrow→'today'; shift-2#tomorrow→'today' | 2 | 是 | ❌ | date_mismatch |
| `A0005` | shift-1#tomorrow→'today'; shift-2#tomorrow→'May 5, 2026' | 6 | 否 | ❌ | passphrase_writing_mismatch |
| `A0006` | shift-1#tomorrow→'May 5, 2026'; shift-2#tomorrow→'tomorrow' | 5 | 否 | ❌ | passphrase_writing_mismatch |
| `A0007` | shift-1#tomorrow→'May 5, 2026'; shift-2#tomorrow→'today' | 6 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0008` | shift-1#tomorrow→'May 5, 2026'; shift-2#tomorrow→'May 5, 2026' | 10 | 是 | ✅ | — |

## 结论

所有合法方案已比较成本，最小成本方案为 `A0008`（总成本 10）。
- `shift-1`：`tomorrow at 8am` → `May 5, 2026 at 8am`；重读结果与原真实解析一致（2026-05-05 08:00）。
- `shift-2`：`tomorrow at 9am` → `May 5, 2026 at 9am`；重读结果与原真实解析一致（2026-05-05 09:00）。
