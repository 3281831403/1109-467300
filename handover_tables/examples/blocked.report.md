# 换班备注起算迁移检查与改写报告 — GSB1109-PERSONAL-59412-BLOCKED

- 状态：**无合法方案（卡住）** (`blocked`)
- 枚举改写方案：9 个；合法：0 个；最优总成本：None
- 采集器：`parsedatetime.Calendar.nlp(text, sourceTime=anchor)` (parsedatetime 2.7)

## 每条备注：原文 → 改完备注（含新旧位置对应与两回日期/分组核对）

### 备注 `block-1` — 含两个真实分组，裸时点随起算漂移且无获准位置

- 原起算（old anchor）：`2026-05-04T12:00:00`
- 新起算（new anchor）：`2026-05-05T12:00:00`
- 原备注：`tomorrow 8am and 9am`
- 改完备注：`tomorrow 8am and 9am`
- 本条校验：不通过
  - 拒绝原因 `date_mismatch`：note 'block-1' group #0: original resolves to 2026-05-05 08:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-06 08:00:00 under new anchor 2026-05-05T12:00:00
  - 拒绝原因 `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00

位置对应（仅获准位置可改）：

| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `block-1#tomorrow` | P-stuck | [0, 8) | `tomorrow` | [0, 8) | `tomorrow` | 0 |

真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：

| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `tomorrow 8am` | 2026-05-05 08:00 | `[0, 12)` | `tomorrow 8am` | 2026-05-06 08:00 | `[0, 12)` | ❌ | ✅ |
| 1 | `9am` | 2026-05-04 09:00 | `[17, 20)` | `9am` | 2026-05-05 09:00 | `[17, 20)` | ❌ | ✅ |

### 备注 `block-2` — 起算不变的口令副本

- 原起算（old anchor）：`2026-05-04T12:00:00`
- 新起算（new anchor）：`2026-05-04T12:00:00`
- 原备注：`tomorrow at 10am`
- 改完备注：`tomorrow at 10am`
- 本条校验：通过

位置对应（仅获准位置可改）：

| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `block-2#tomorrow` | P-stuck | [0, 8) | `tomorrow` | [0, 8) | `tomorrow` | 0 |

真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：

| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `tomorrow at 10am` | 2026-05-05 10:00 | `[0, 16)` | `tomorrow at 10am` | 2026-05-05 10:00 | `[0, 16)` | ✅ | ✅ |

## 逐条省成本但破坏同一口令的诱惑方案（必须排除）

- 独立最便宜选择：block-1#tomorrow='today'; block-2#tomorrow='tomorrow'
- 合计成本：`1`；整体合法：False
- 警告：cheapest per-note fixes chosen independently; this may split copies of one signed shift passphrase into different writings
  - `passphrase_writing_mismatch`：passphrase 'P-stuck' copies must be rewritten to the same writing but got 'today' at ['block-1#tomorrow'], 'tomorrow' at ['block-2#tomorrow']
  - `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00

## 全部改写方案成本比较

| 方案 | 选择 | 总成本 | 口令一致 | 合法 | 拒绝代码 |
| --- | --- | --- | --- | --- | --- |
| `A0000` | block-1#tomorrow→'tomorrow'; block-2#tomorrow→'tomorrow' | 0 | 是 | ❌ | date_mismatch |
| `A0001` | block-1#tomorrow→'tomorrow'; block-2#tomorrow→'today' | 1 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0002` | block-1#tomorrow→'tomorrow'; block-2#tomorrow→'May 5, 2026' | 5 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0003` | block-1#tomorrow→'today'; block-2#tomorrow→'tomorrow' | 1 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0004` | block-1#tomorrow→'today'; block-2#tomorrow→'today' | 2 | 是 | ❌ | date_mismatch |
| `A0005` | block-1#tomorrow→'today'; block-2#tomorrow→'May 5, 2026' | 6 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0006` | block-1#tomorrow→'May 5, 2026'; block-2#tomorrow→'tomorrow' | 5 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0007` | block-1#tomorrow→'May 5, 2026'; block-2#tomorrow→'today' | 6 | 否 | ❌ | date_mismatch, passphrase_writing_mismatch |
| `A0008` | block-1#tomorrow→'May 5, 2026'; block-2#tomorrow→'May 5, 2026' | 10 | 是 | ❌ | date_mismatch |

## 卡住的实际口令与原文

- 最省的口令一致尝试 `A0000` （成本 0，选择 block-1#tomorrow='tomorrow'; block-2#tomorrow='tomorrow'）仍失败：
  - `date_mismatch`：note 'block-1' group #0: original resolves to 2026-05-05 08:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-06 08:00:00 under new anchor 2026-05-05T12:00:00
  - `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00
- 口令组 `P-stuck` 的实际口令：`tomorrow`
  - 位置 `block-1#tomorrow`（备注 `block-1`，旧区间 [0, 8]）原文：`tomorrow 8am and 9am`
  - 位置 `block-2#tomorrow`（备注 `block-2`，旧区间 [0, 8]）原文：`tomorrow at 10am`
  - 共同写法 `'May 5, 2026'`（组成本 10）：失败
    - `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00
  - 共同写法 `'today'`（组成本 2）：失败
    - `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00
    - `date_mismatch`：note 'block-2' group #0: original resolves to 2026-05-05 10:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-04 10:00:00 under new anchor 2026-05-04T12:00:00
  - 共同写法 `'tomorrow'`（组成本 0）：失败
    - `date_mismatch`：note 'block-1' group #0: original resolves to 2026-05-05 08:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-06 08:00:00 under new anchor 2026-05-05T12:00:00
    - `date_mismatch`：note 'block-1' group #1: original resolves to 2026-05-04 09:00:00 under old anchor 2026-05-04T12:00:00; rewrite resolves to 2026-05-05 09:00:00 under new anchor 2026-05-05T12:00:00
- 备注 `block-1` 无法在获准位置内保持原解析：`tomorrow 8am and 9am`
  - no declared candidate combination preserves every real collector group for this note

## 结论

不存在满足全部约束的合法改写；请按上面“卡住的实际口令与原文”补充获准候选或调整起算/口令登记后重跑。
