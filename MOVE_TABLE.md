# 移库表联动下拉 · 同批更正核稿器（Creek MoveTable）

移库表里的下拉名单由同一行其它格的值决定（典型如 `F6` 的名单是 `INDIRECT($G6)`，
`G6` 的名单是 `INDIRECT(F6)`）。更正员若拿**原表当前值**算出的旧名单逐个筛候选，
会把一对本可一起通过的班别/线路更正分别退回。本工具用 Creek 只读解析原 XLSX 的
数据验证与名字定义，把一整批拟签格放在**同一份拟稿赋值**下联合核稿，在供应方给出的
有限候选与改单成本中，求代价最低的一份同批可收更正，并产出可审计的更正单。

原 XLSX 永远以只读方式打开，不会被改写（有测试校验 SHA-256 不变）。

## 运行

在仓库根目录（本仓库已用 `.gsb/Gemfile` 配置好 creek / rspec / nokogiri / rubyzip）：

```bash
# 主场景：F6=PlantAlpha、G6=LineRed 的联动对，强制 G6 改 LineBlue
bundle exec bin/move_table_review \
  --xlsx spec/fixtures/move_table/transfer_batch.xlsx \
  --draft spec/fixtures/move_table/draft_batch.json \
  --json reports/correction_order.json \
  --markdown reports/更正单.md

# 无解诊断样例（缺少 PlantBeta 协同候选）
bundle exec bin/move_table_review \
  --xlsx spec/fixtures/move_table/transfer_batch.xlsx \
  --draft spec/fixtures/move_table/draft_blocked.json \
  --json reports/blocked_correction_order.json \
  --markdown reports/更正单-无合法组合示例.md
```

退出码：分析成功并写出更正单为 `0`；`--strict` 时找不到合法组合返回 `2`；
用法或读文件错误返回 `1`。不加 `--json/--markdown` 时只在 stdout 打印结论。

也可以直接用库 API：

```ruby
require 'creek'
order = Creek::MoveTable.review(xlsx_path: '表.xlsx', draft_path: '拟稿.json')
puts order.status                 # "accepted" 或 "no_legal_combination"
puts Creek::MoveTable::Report.render_markdown(order)
File.write('更正单.json', order.to_json)
```

## 拟稿 JSON 格式

```json
{
  "title": "批次说明",
  "xlsx": "spec/fixtures/move_table/transfer_batch.xlsx",
  "sheet": "移库表",
  "check": "all_validations",
  "check_sheets": ["移库表"],
  "variables": {
    "F6": {
      "original": "PlantAlpha",
      "candidates": [
        { "value": "PlantAlpha", "cost": 0, "label": "维持原值" },
        { "value": "PlantBeta", "cost": 5, "label": "协同改 PlantBeta" }
      ]
    },
    "G6": {
      "original": "LineRed",
      "candidates": [
        { "value": "LineRed", "cost": 0 },
        { "value": "LineBlue", "cost": 3 }
      ]
    }
  },
  "must": [{ "cell": "G6", "value": "LineBlue", "note": "必须达到的变更" }],
  "must_change": ["G6"],
  "overrides": { "移库表!D6": "MenuB" }
}
```

- `variables`：每个待决格的有限候选与实际改单成本；键可用 `F6`（相对 `sheet`）或 `移库表!F6`。
- `must`：必须达到的取值（如 `G6=LineBlue`）；`must_change`：必须相对原值发生变化的格。
- `overrides`：拟稿中已固定、但没有候选/成本的格（例如被同批拟稿改动的选择器格）。
- `check`：`all_validations`（默认，复核整本工作簿所有带列表验证的格）或 `sheet`（仅 `sheet`）；
  也可用 `check_sheets` 限定工作表。

## 核稿语义

- **名单来源**：直接名单（`"是,否"`）、静态范围（`Lists!$D$2:$D$3`、本表 `$D$7:$D$8`、
  多区域逗号联合）、表内/全局定义名字（`PlantAlpha`）、`INDIRECT($G6)` / `INDIRECT(F6)`
  这类引用同一行某格的用法；`INDIRECT` 的参数也支持 `"名字"` 字面量。
- **名字间接指名单**：名字的定义可以是范围（`LineRed -> Lists!$B$2`），也可以是另一个名字
  （`RedAlias -> LineRed -> Lists!$B$2`），沿链解析到具体单元格取值。
- **表内名字优先于全局**：在某工作表的验证里解析裸名字时，先取 `localSheetId` 指向该表的
  表内定义，再取工作簿全局定义。更正单的轨迹会写明名字作用域与它**实际关联的原工作表和位置**
  （例如表内 `PlantAlpha -> 名单副本!$A$1`，而全局 `PlantAlpha -> Lists!$A$2:$A$4`）。
- **多片段适用范围按原起点平移**：一条验证的 `sqref` 可为 `G6 G20` 这类多片段。公式按原定义
  锚点（首个片段的首格，此处 `G6`）保存相对引用；对 `G20` 求值时把相对引用平移同样的行/列
  偏移，`INDIRECT(F6)` 即变为 `INDIRECT(F20)`；带 `$` 的绝对行列不移动，跨表引用不动。
- **同一份拟稿**：每个候选组合构造一份扁平赋值（候选值 + `overrides` + 原表存储值），
  所有受核格都从这份赋值取值后再判名单。因此原来合格、但因同行/同批其它格改动而菜单变化的
  未改格（如副本行 `G20`）也会照拟稿重核。
- **相互读取不等于循环**：`F6` 读 `G6`、`G6` 读 `F6` 只是在同一份赋值上各取一个值，
  两个格当前值互相一致时可以同时合法（主场景原状态 `PlantAlpha/LineRed` 即联合合法）。
  只有**名字解析图**沿定义链真正回到自身（如 `PlantCyc -> CycA -> CycB -> PlantCyc`）
  才判为回指循环；循环在解析到该候选时才触发，记为该组合的逐格错误，不影响其它组合与最优解。
- **优化**：枚举全部候选组合，先过强制变更，再要求所有受核格在各自有效名单内且名单可解析；
  在可收组合中取总成本最低（平局按改动格数、组合签名确定）。找不到时输出
  `status=no_legal_combination` 与 `blocked`：卡住的格、诊断组合中各失败格实际解析出的
  两份（及更多）名单与完整查格/查名轨迹。

## 主场景结论（题面 F6/G6）

原表 `spec/fixtures/move_table/transfer_batch.xlsx` 按题面构造：

- `移库表!F6=PlantAlpha`、`移库表!G6=LineRed`；
- `F6` 验证 `INDIRECT($G6)`：`LineRed` 名单只含 `PlantAlpha`（全局名 → `Lists!$B$2`），
  `LineBlue` 名单只含 `PlantBeta`（→ `Lists!$B$3`）；
- `G6` 验证 `INDIRECT(F6)`：`PlantAlpha`/`PlantBeta` 有**移库表表内同名定义**，
  分别实际指向 `名单副本!$A$1=[LineRed]`、`名单副本!$A$2=[LineBlue]`（全局同名名单在
  `Lists!$A$2:$A$4`，含过期项 `LineStale`，用于验证作用域优先）；
- 第二条规则以 `sqref="G6 G20"` 复制到第 20 行，平移为 `INDIRECT(F20)` 并照表内名字核到
  `名单副本` 的实际位置；
- 便宜候选 `F6=PlantCyc`（成本 1）只在解析 `G6` 名单时撞上名字环
  `PlantCyc→CycA→CycB→PlantCyc`。

核稿结果（见 `reports/更正单.md`、`reports/correction_order.json`）：

- 单改 `G6=LineBlue`（F6 仍 PlantAlpha）：F6 名单随拟稿 `G6=LineBlue` 变为 `[PlantBeta]`，
  F6 不合格；G6 名单随 `F6=PlantAlpha` 为 `[LineRed]`，G6 也不合格——单改全退。
- 单改 `F6=PlantBeta`（G6 仍 LineRed）：两份名单分别为 `[PlantAlpha]`、`[LineBlue]`，同样全退。
- **同批 `F6=PlantBeta`（成本 5）+ `G6=LineBlue`（成本 3）联合通过，总成本 8，是唯一可收组合。**
- 便宜的 `PlantCyc` 组合（成本 1 或 4）因名字回指循环/不在名单被拒，不挡合法方案。

无解样例 `spec/fixtures/move_table/draft_blocked.json` 去掉 `PlantBeta` 协同候选后，
更正单 `reports/更正单-无合法组合示例.md` 指出卡住格 `移库表!F6`、`移库表!G6`，
以及强制 `G6=LineBlue` 下的两份名单：F6 的名单 `[PlantBeta]`（查 `G6=LineBlue` → 名 `LineBlue`
→ `Lists!B3`）与 G6 的名单 `[LineRed]`（查 `F6=PlantAlpha` → 表内名 `PlantAlpha`
→ `名单副本!A1`）。

## 测试与夹具

```bash
bundle exec rspec                     # 全部 84 个示例（含原 creek 47 个）
bundle exec rspec spec/move_table     # 仅核稿器 37 个示例
bundle exec ruby tools/build_move_table_fixtures.rb   # 重新生成场景 XLSX
```

> 本环境的 `.gsb/Gemfile` 只装了 rspec，用 `bundle exec rspec` 运行；
> 在含 rake 的完整开发 Gemfile 下，`bundle exec rake` 的默认任务也是 rspec。

新增测试位于 `spec/move_table/`：

- `cell_ref_spec.rb`：引用解析、平移、范围展开、多片段锚点；
- `scenario_spec.rb`：题面主场景的完整验收（最优解、单改失败名单、轨迹、表内优先、
  行平移、循环候选不挡解、原文件不变、Markdown 内容）；
- `blocked_cli_spec.rb`：无解诊断与 CLI（含 `--strict` 退出码）；
- `draft_recheck_spec.rb`：未改格随拟稿菜单变化再核、字面量 INDIRECT、不可解析名字；
- `solver_spec.rb`：多合法组合下的最低成本选择与无解诊断。

夹具生成器 `spec/support/move_table_fixture_builder.rb` 是一个最小 OOXML 写入器
（共享字符串、样式、工作簿/表内定义名、list 数据验证），既可生成提交的场景工作簿，
也供测试在 `Dir.mktmpdir` 中构造任意小工作簿。
