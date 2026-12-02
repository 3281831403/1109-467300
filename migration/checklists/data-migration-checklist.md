# 数据迁移清单（readings-legacy-v1 → readings-receiver 2026.12.0）

本清单只讲**数据值怎么搬、哪些会丢、怎么放行**。字段类型与血缘见
`schema-migration-checklist.md`。所有结论由 `migrate.py` 用
`decimal.Decimal` 计算，证据落在 `lineage/migration-report-plan{1,2}.json`。

## 0. 适用范围与放行原则

- 接收方十进制列 `reading` 固定 **2 位小数**，只放实测值；缺测、占位、
  仪器状态一律不得占用该列。
- 放行必须同时满足：① 声明值域**全域枚举**无撞值；② 每行经末端 schema
  路线读回后原值可重建。两行样本只覆盖 2 种状态，不能作为签核依据
  （见 `ci_gate.py` 的 `sample_only_check`，CI 会显式打印该盲区）。
- 方案优先级：能用既有列表达就**不加列**；加列时也保留旧字段名
  `reading` / `qflag`。

## 1. 站甲 station-a（整数分 → 元，factor 0.1，ROUND_HALF_UP）

源文件 `sources/data/station-a.csv`，原声明 `DS-A-reading` v3，
2026-01-01 生效，域 0..999 整数分。

| 行 | 原值 | qflag | 源状态 | 十进制列 | 旁列 reading_raw(P2) | 读回结论 |
|----|------|-------|--------|----------|----------------------|----------|
| 2 | `0` | OK | measured | `0.00` | `0` | 实测 0，可重建 |
| 3 | `0` | M | missing:sentinel（明示缺测的 0） | 空 | `0` | 仅 P2 可与行2区分 |
| 4 | `NA` | M | missing:placeholder | 空 | `NA` | 占位，仅 P2 可与行3区分 |
| 5 | 空 | 空 | absent | 空 | 空 | 缺席，三态里唯一“两列皆空” |
| 6 | `15` | OK | measured | `1.50` | `15` | 15×0.1，半入，可逆 |
| 7 | `12` | OK | measured | `1.20` | `12` | 可逆 |
| 8 | `17` | OK | measured | `1.70` | `17` | 可逆 |

- 全域：1000 个整数分映射到 2 位小数元 **0 撞值**；逆变换 `÷0.1` 取整
  逐一同原值。
- **方案 1（不加列）不达标**：行3 与行4 在末端都是“十进制列空 + qflag=M”，
  读回无法区分缺测 `0` 与占位 `NA`，报告里这两行 `roundtrip_ok=false`。
- 放行决定：站甲采用 **方案 2**，加可选 `reading_raw`。

## 2. 站乙 station-b（元，固定 2 位，ROUND_HALF_EVEN）

源文件 `sources/data/station-b.csv`，原声明 `DS-B-reading` v2，
2026-04-01 生效，域 0.00..99.99（步长 0.01，共 10000 值）。

| 行 | 原值 | qflag | 源状态 | 十进制列 | 读回结论 |
|----|------|-------|--------|----------|----------|
| 2 | `0.00` | OK | measured | `0.00` | 实测零，Decimal 可验 |
| 3 | `-0.00` | STATUS | instrument-status | 空 | 仪器状态，由 qflag=STATUS 承载 |
| 4 | `NA` | M | missing:placeholder | 空 | 占位，qflag=M 在本站唯一指 NA |
| 5 | 空 | 空 | absent | 空 | 缺席，qflag 也为空 |
| 6-8 | `1.50/1.25/2.00` | OK | measured | 同值 | factor=1，可逆 |

- 全域 10000 值在 2 位小数下 **0 撞值**。
- 本站 qflag 取值与状态一一对应（M 只可能是 NA，无数字哨兵），
  **方案 1 即可完全读回**，故不加旁列。

## 3. 若接收方只给一个十进制位置且不允许旁列：具体撞值清单

下列是把所有数值令牌强制投影进唯一十进制列、缺测/缺席归 null 后，
末端值相同但原输入不同的具体行（`forced_single_decimal_column`）：

- station-a → 接收值 `0.00`：行2 实测 `0`(measured) 与 行3 缺测 `0`
  (missing:sentinel) 相撞。
- station-a → 接收值 `<null>`：行4 `NA`(missing:placeholder) 与 行5 空
  (absent) 相撞。
- station-b → 接收值 `0.00`：行2 `0.00`(measured) 与 行3 `-0.00`
  (instrument-status) 相撞；十进制数值类型会把负零归一到零。
- station-b → 接收值 `<null>`：行4 `NA` 与 行5 空 相撞。

十进制位再收窄时的全域撞值（`domain_check.by_scale`，非抽样）：

| 资源 | scale 2（接收方） | scale 1 | scale 0 |
|------|------------------|---------|---------|
| station-a（1000 值） | 0 | 0 | 899 |
| station-b（10000 值） | 0 | 8999 | 9899 |

结论：两位小数是两站当前因子下的无损位置；任何更粗位置都不得放行。

## 4. 暂留旧格式的资源（其他资源可先换）

- `aux-log`（`sources/data/aux-log.csv`，声明 `DS-C-reading` v1）：
  `reading` 原说可选，但同名实物列在不同批次分别承接 **point 与 yuan**
  （如同值 `10` 与 `10.00` 单位不同），不存在单一十进制换算能保留全部
  有效值。
- 处理：该资源**整体留在旧包**，不进 `readings-receiver`，在新包
  `x-holdback` 登记原因、旧路径与原声明；站甲、站乙照常切换。
- 解锁条件：先按批次补单位口径或拆列，再重新走全域+读回闸门。

## 5. 执行与验收命令

```
.venv/bin/python migration/migrate.py     # 生成 P1/P2/推荐包与报告
.venv/bin/python migration/ci_gate.py     # 全域+读回闸门，退出码 0 才放行
.venv/bin/python -m pytest migration/tests -q
```

- 推荐包 `target-recommended/`：station-b 用 P1（无旁列）、station-a 用
  P2（带 `reading_raw`），aux-log 留旧。
- 任何闸门失败都禁止合并；不得因样本行数少而跳过全域检查。
