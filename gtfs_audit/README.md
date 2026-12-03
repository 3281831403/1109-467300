# `gtfs_audit` — GTFS 空白到离时刻可行性核对

在给定一份标准 GTFS（`stop_times.txt`，可由 Partridge 正常读取，`24:` 之后的时刻按运营日秒数处理）、
一张按 `trip_id` + `stop_sequence` 给出的行驶/停留边界表，以及一张同车接续的交班规则表时，
本工具对每一处空白的到达/出发时刻计算**在全部约束下真正可实现的最早/最晚值**，
并产出**一份彼此一致**的补全时刻表（不会把不同可行解的边界拼成假表），
同时报告无法消解的冲突，并附上规则原行与两边 GTFS 原行（文件名 + 行号 + 原始内容）。

## 算法

- 每个到/离时刻是一个变量；每条规则是差分约束 `lo <= x_j - x_i <= hi`，
  编码为两条带权边（`x_v - x_u <= w`）。
- 已登记时刻用锚点 `Z=0` 双向钉死（硬约束，输出时原样保留字符串）。
- Floyd–Warshall 求最短路径：`latest(v) = dist[Z][v]`，`earliest(v) = -dist[v][Z]`。
- 最短路径势向量 `x[v] = dist[Z][v]` 天然满足全部边，作为唯一一份补全时刻表；
  另有独立的暴力枚举测试核对小实例的可行域与边界。
- 交班冲突先按各车次自身可行区间做端点间隔判定（缺口 = `next_start - prev_end`），
  冲突边从核心求解中剔除并单独报告；最后用 `validate_assignment` 复核所有边。

## 用法

```bash
python -m gtfs_audit.cli \
  --gtfs   /path/to/gtfs-dir-or-feed.zip \
  --rules  travel_rules.csv \
  --handover handover_rules.csv \
  --out    audit-output \
  [--rule-index upstream|downstream] \
  [--handover-end auto|arrival|departure] \
  [--handover-start auto|arrival|departure]
```

产物：

- `ranges.json`：每处空白字段的最早/最晚（`HH:MM:SS` 与秒）。
- `stop_times_filled.csv`：补全后的 `stop_times.txt`；已登记单元格保持原字符串，仅填空白。
- `conflicts.json`：冲突类型、缺口/要求/短缺秒数、规则原行、两边 GTFS 原行引用。
- `audit_result.json`：完整机器可读结果。
- `audit_summary.md`：人读报告。

CLI 会在可用时用 `partridge.load_feed` 回读 GTFS 做兼容性确认（本仓库 `.venv` 已装 Partridge 1.1.2）。
核心引擎仅用 Python 标准库，可在 Python 3.8+ 运行。

## 输入表约定（列名兼容常见别名与中文列名）

行驶/停留规则表每行按 `trip_id` + `stop_sequence` 定位：

- `min_travel_seconds` / `max_travel_seconds`：该站到下一站（`--rule-index upstream`，默认）
  或上一站到该站（`downstream`）的运行秒数边界。
- `min_dwell_seconds` / `max_dwell_seconds`：该站站内停留秒数边界。

交班规则表每行：`handover_id`、`prev_trip_id`、`next_trip_id`、
`min_handover_seconds`（可选 `max_handover_seconds`）。交班终点默认取上一趟末站的到达时刻
（缺则取出发）、下一趟首站的出发时刻（缺则取到达），可用参数强制。

若交班行与行驶规则在同一张 CSV（含 `prev_trip_id`/`next_trip_id` 列），也会自动识别。

## 自检实例

`example/` 是任务说明中 A/B 情形的完整最小实例（A：23:58 离开首站、第二站全空、
24:13 到末站；两段运行 240–360 秒、中途停留 120–240 秒；A 末站与 B 首站同在 `HANDOFF`；
交班 ≥240 秒；B 24:16 发车）。运行：

```bash
./.venv/bin/python -m gtfs_audit.cli \
  --gtfs gtfs_audit/example/gtfs \
  --rules gtfs_audit/example/travel_rules.csv \
  --handover gtfs_audit/example/handover_rules.csv \
  --out gtfs_audit/output/example

./.venv/bin/python -m pytest gtfs_audit/test_audit.py -q
```

结果：A 第二站到达可行域 `24:03:00–24:04:00`（`24:02:00` 被排除：
24:02 + 最大停留 240s + 最大运行 360s 只能到 24:12），出发可行域 `24:07:00–24:08:00`；
A→B 交班实际间隔 180s < 240s，短缺 60s，报告 `H-AB` 规则行与 `stop_times.txt` 第 4、5 行。
