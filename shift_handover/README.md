# shift_handover — 换班导出起算迁移的检查与改写

换班导出使用了新的起算日期后，旧班备注里的相对日期词（如 `tomorrow`）会按新起算
解析，导致原来真实解析到的时点漂移。本包给迁移程序加了一道**检查 + 改写** pass：

1. 读取交接表（哪些日期词/短语位于获准位置、每处可用的改写原文与成本、哪些位置
   是同一班口令的副本）。
2. 用仓库自带的 `parsedatetime.Calendar.nlp` 作为采集器，对每条原备注在**原起算**
   下的真实解析（有序分组：解析时点、跨度、匹配原文）建立基准。
3. 枚举每个获准位置的全部候选写法组合；对每个组合装配新备注（只改获准跨度，并记录
   旧→新位置对应），再用采集器在**新起算**下重读。
4. 合法性判定同时要求：
   - 口令组内所有副本使用**同一改写写法**（签单一致性）；
   - 分组数量与真实分组一致——被 `Calendar.nlp` 合成一组（merge）或多出可被采集器
     理解的新时间（split/extra）都判非法；
   - 每个对应分组的绝对解析时点与原真实解析逐一相等（两回日期核对）；
   - 新分组跨度经位置映射后与原分组对应（真实分组位置核对）。
5. 在全部合法方案中取**总成本最小**者；报告包含全部方案的成本与拒绝原因、诱惑性的
   逐条独立最省方案、每条备注的改写文与新旧位置对应。
6. 无合法方案时，`status=blocked`，`blockers` 给出卡住的实际口令字面量、每个副本的
   位置与原文、每种共同写法的具体失败原因。

## 运行

```bash
# 主案例（GSB1109-PERSONAL-59412 给定的两班 tomorrow 口令）
python3 -m shift_handover handover_tables/GSB1109-PERSONAL-59412.json

# 指定输出
python3 -m shift_handover table.json --out report.json --markdown report.md
python3 migrate_shift_notes.py table.json          # 等价的根入口
```

退出码：`0` 有合法方案；`3` 无解（blocked）；`1` 表格式/枚举上限错误。

## 交接表 schema（`shift-handover/v1`）

```json
{
  "schema": "shift-handover/v1",
  "task_id": "GSB1109-PERSONAL-59412",
  "passphrases": { "P1": { "label": "同一班口令副本" } },
  "notes": [
    {
      "id": "shift-1",
      "original": "tomorrow at 8am",
      "old_anchor": "2026-05-04T12:00:00",
      "new_anchor": "2026-05-05T12:00:00",
      "occurrences": [
        {
          "id": "shift-1#tomorrow",
          "span": [0, 8],
          "text": "tomorrow",
          "passphrase": "P1",
          "candidates": [
            { "text": "tomorrow", "cost": 0 },
            { "text": "today", "cost": 1 },
            { "text": "May 5, 2026", "cost": 5 }
          ]
        }
      ]
    }
  ]
}
```

约束：`span` 为半开区间且 `original[start:end] == text`；同一备注内跨度不得重叠；
候选 `text` 在一个位置内唯一、成本非负；共享 `passphrase` id 的出现必须改写成同一
写法（枚举全组合时该约束作为硬条件校验，因此“只改第一份成 today”的省成本方案会以
`passphrase_writing_mismatch` 被拒）。

## 库 API

```python
from shift_handover import solve_table

report = solve_table("handover_tables/GSB1109-PERSONAL-59412.json")
report["status"]            # "solved" | "blocked"
report["best_assignment"]   # 最小成本合法选择
for note in report["notes"]:
    note["original"]        # 原备注
    note["rewritten"]       # 改完备注
    note["position_map"]    # segments + edits：旧区间 -> 新区间 + 成本
    note["correspondence"]  # 每次真实原出现：原 nlp 分组 vs 改写 nlp 分组
report["cost_comparison"]   # 全部枚举方案：选择/成本/合法/拒绝代码
report["naive_independent_plan"]  # 无视口令一致性的逐条最省（陷阱对照）
report["blockers"]          # 无解时的卡住口令与原文
```

`solve_table` 接受路径、`dict`、JSON 字符串或文件对象。

## 主案例结论

两班原起算均为 `2026-05-04 12:00`，原备注 `tomorrow at 8am` / `tomorrow at 9am`
被采集器真实解析为 `2026-05-05 08:00` / `09:00`（各一个合成分组）。第一班新起算
改为 `2026-05-05 12:00`，第二班不变。9 个候选组合中唯一合法的是两份口令副本同时
改写为明确日期 `May 5, 2026`（总成本 10）：

- `tomorrow at 8am` → `May 5, 2026 at 8am` → 新起算下重读仍为 `2026-05-05 08:00`
- `tomorrow at 9am` → `May 5, 2026 at 9am` → 新起算下重读仍为 `2026-05-05 09:00`

“只改第一份为 today”（成本 1）虽然让第一班日期正确、第二班保持 `tomorrow` 也正确，
但破坏了签单认定的同一口令写法，被硬约束拒绝；两份都改 `today`（成本 2）则让第二班
漂到 `2026-05-04 09:00`；两份都保 `tomorrow`（成本 0）则第一班漂到 5 月 6 日。

## 测试与示例

- `tests/TestShiftHandover.py`：19 个用例，覆盖主案例、短语贴时点的 nlp 合成陷阱、
  无解口令诊断、merge/split 分组守卫、位置映射与表校验。
- `tests/fixtures/handover_phrase_merge.json`：短语 `the day after tomorrow` 紧贴
  `at 8am 9am`，采集器把相邻时点合成一组（取 9 时）；只有明确日期方案保住真实分组。
- `tests/fixtures/handover_blocked.json`：裸 `9am` 分组的日期上下文随起算漂移且无获准
  位置，任何共同口令写法都无解；报告给出卡住的 `tomorrow` 与两条原文。
- 生成的报告样例：`handover_tables/GSB1109-PERSONAL-59412.report.json` / `.md`，
  `handover_tables/examples/`。
