# 离线核年样例包（GSB1109-PERSONAL-59324）

同一出版社两批书（甲、乙）的离线核年演示。关系（初版 / 译本 / 重印）已按
确切馆号（MARC `001`）和字段出现位置对好；本包用 Ruby MARC 读取真实
ISO 2709 原票，结合按版本收到的散页日期勘误，求解每组相关册一起可行的
发行年，并产出可按勘误版本打开的报告与盖章表。

## 一键复现

```bash
# 生成 data/records.mrc（已随包提供，可跳过）
BUNDLE_GEMFILE=../../.gsb/Gemfile bundle exec ruby build_fixtures.rb

# 跑两组 scenario 的 v1/v2 并写 reports/（含断言）
BUNDLE_GEMFILE=../../.gsb/Gemfile bundle exec ruby run_demo.rb

# 或直接用入口
../../bin/yearcheck check --dir . --version 1 --out reports
../../bin/yearcheck check --dir . --all --apply --out reports
../../bin/yearcheck dc --marc data/records.mrc --out reports/dublin-core.json
```

不依赖 bundle 时，`ruby ../../bin/yearcheck ...` 也可直接运行（核年引擎
只依赖标准库与仓库内的 MARC 核心）。

## 场景与预期

| 版本 | 收到的勘误 | 结果 |
| --- | --- | --- |
| v1 | `KS-59324-E1`：掩码 `19u5`，允许贴 `GSB1109-A-REP`（甲重印 008 日期2，原读 `199u`）或 `GSB1109-B-REP`（乙重印，原读 `198u`） | 两组各自都能靠 E1 通过：甲→**1985**（E1 贴甲）、乙→**1975**（E1 贴乙）；但 E1 每份只可应用一处，两组**不能同时盖章**。最小受影响册组 = 两册重印票；独立卷 `GSB1109-C-SOLO` 照常盖 **1992**。 |
| v2 | 追加 `KS-59324-E2`：掩码 `197u`，只允许贴 `GSB1109-B-REP` | E2 必须贴乙重印（`198u`→`197u`，解析 1975）；E1 因此实际贴甲重印（`199u`→`19u5`，解析 1985）。甲 **1985**、乙 **1975**、独立卷 **1992** 全部出数；`--apply` 另写 `reports/records.stamped-v2.mrc`（回读日期2 为 `1985`/`1975`，源票不变）。 |

年份锁定链条（关键算术）：

- 甲初版 008 日期1 `19u5` 的候选为 1905/1915/…/1995；已证范围 1980–1999
  剩 {1985, 1995}；1990 译本满足“译本不早于原版”，即原版 ≤ 1990，排除
  1995 → 唯一 **1985**。甲重印日期2 误写 `199u`（1990–1999）与 1985 冲突，
  须由勘误改掩码后对齐。
- 乙初版 `19u5` ∩ 1970–1989 = {1975, 1985}；1980 译本（原版 ≤ 1980）排除
  1985 → 唯一 **1975**。乙重印误写 `198u`（1980–1989）与之冲突。

## 目录

```
alignment.json          组、角色、已证范围、日期字段定位、关系方向与链接字段、独立卷、方向未知关系、勘误版本清单
data/records.mrc        build_fixtures.rb 用 MARC::Writer 生成的 8 条真实 MARC21 原票
errata/v1.json          第 1 次收到的勘误（1 张）
errata/v2.json          第 2 次收到的勘误全集（E1 + E2）
build_fixtures.rb       重新生成 data/records.mrc
run_demo.rb             端到端断言演示，写出 reports/
reports/                运行后生成：year-check-report-vN.{md,json}、stamps-vN.{md,json}、
                        dublin-core.json、records.stamped-v2.mrc（仅 --apply / demo v2）
```

## 输入格式

### `alignment.json`

- `records_file`：MARC21 二进制文件（`MARC::Reader` 读取，按 `001` 建票号索引）。
- `errata_versions`：版本号 → 勘误 JSON 相对路径；也会自动扫描 `errata/v*.json`。
- `groups[]`：
  - `id` / `label` / `original_ticket`（初版 001）。
  - `proven_ranges[]`：`{ticket, min, max, note}`，离线已证范围约束。
  - `volumes[]`，每个册：
    - `role`：`original` / `translation` / `reprint`。
    - `ticket`：该册 001。
    - `date_refs[]`：本册自身出版日期字段定位（见下）。
    - 重印册另给 `original_date_ref`：008 中“原版年”窗口（`slot: "date2"`），
      这是勘误通常要贴的原字段。
    - `relation`：`{kind: translation_of|reprint_of, direction: known,
      target_ticket, ref: FieldRef}`；引擎会回读链接字段 `$w` 核对馆号，
      且仅对方向已知的关系施加“后出事件年 ≥ 原发行年”约束。
- `standalone[]`：无关系独立卷，`{id?, label, ticket, date_refs[]}`，照常核年。
- `relations[]`：包级关系；`direction: "unknown"` 的关系只核对、记录，绝不作年款。

### `FieldRef`（原字段定位，精确到馆号 + 字段出现）

```json
{ "ticket": "GSB1109-A-REP", "tag": "008", "slot": "date2" }
```

- `tag` 为 `008` 时：`slot` 取 `date1`（字节 7–10）或 `date2`（字节 11–14）。
  日期类型 `r`（008 第 6 位）下，date1 是本次重印年、date2 是原版年。
- 可变字段：`{ "tag": "264", "ind2": "1", "subfield": "c", "occurrence": 1 }`。
  264 只认第二指示符 `1` 的出版项；`ind2=4` 版权项与 `0/2/3` 生产/发行/制作项
  会被扫描进报告的“未作为年款的证据”，不参与盖章约束。
- `occurrence` 为同 tag（及指示符过滤后）的 1 基出现序号。

### 勘误 `errata/vN.json`

勘误数组，每张：

```json
{
  "sheet_id": "KS-59324-E1",
  "source_ticket": "PUB-SAMEPRESS-ERRATA-001",
  "wording": "散页原文词形（仅展示；身份不按词形去重）",
  "mask": "19u5",
  "targets": [
    { "ticket": "GSB1109-A-REP", "tag": "008", "slot": "date2" },
    { "ticket": "GSB1109-B-REP", "tag": "008", "slot": "date2" }
  ]
}
```

- `mask` 为 4 字符日期掩码；`u` 只允许替换它所在的那一个数字位置
  （`19u5` → 1905,1915,…,1995），字面数字必须与候选年逐位相符。
- `targets` 是该勘误**有限几处允许对应的原字段**；引擎逐处回读真实日期字符，
  报告列出全部真实对应（≥2 时显式“举两份”）。
- 每份真实勘误在分配中至多应用于一个目标字段，每个目标字段至多接受一张勘误。
  两张词形完全相同的勘误仍是不同对象：身份由版本 + `sheet_id` + `source_ticket`
  （实际原件号）区分，各自独立分配、分别出现在报告中。

## 报告产物

- `year-check-report-vN.md` / `.json`：按勘误版本打开的完整报告
  （结论、盖章表、各组相关册联合可行日期与证据链、每张勘误的实际使用字段、
  多种真实对应、分组单独可行方案、冲突最小册组与冲突原票、独立卷、
  被忽略的版权/方向未知证据、Dublin Core 说明）。
- `stamps-vN.md` / `.json`：签发年盖章表。
- `dublin-core.json`：例行 `MARC::DublinCore` 映射全表（逻辑保持照旧）。
- `records.stamped-vN.mrc`（`--apply` 且可同时盖章时）：从源文件全新读取后，
  把分配到的日期窗口写成解析后的四位年（如 `1985`），另存副本；源原票不改。

## 库 API 速览

```ruby
require "marc" # 已自动加载 MARC::YearCheck

package = MARC::YearCheck::Package.from_directory("examples/yearcheck")
report  = MARC::YearCheck::Checker.new(package).run("2")
report.verdict          # "can_stamp_all" / "cannot_stamp_all"
report.stamps           # [{group_id:, year:, assignment:, ...}]
report.data             # 完整结构化报告 Hash
report.markdown         # 中文 Markdown
report.write("reports", apply: true, package: package)
```

测试：`test/tc_year_check.rb`（test-unit，14 例 / 102 断言）与
`spec/year_check_spec.rb`（rspec，5 例）覆盖掩码规则、题设 v1/v2 全链条、
同词形勘误分别查、译本时序、264 指示符/版权、方向未知关系、报告与盖章副本。
