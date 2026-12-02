# Readings 迁移工作台

把两个 CKAN 数据源（站甲整数分、站乙固定两位小数元）的旧 Data Package
迁到接收方格式，并对单位歧义资源做留旧处理。仅依赖标准库
（`csv`、`decimal`、`json`），数值计算全程 `Decimal`。

## 目录

- `sources/` 旧包：`datapackage.json`（含各站 scale、舍入、缺测占位、
  哨兵与值域声明、字段 `x-declaration`）+ `data/*.csv`。
- `migrate.py` 迁移引擎：状态分类、定标舍入、P1/P2/推荐包生成、
  强制单列撞值、全域枚举、schema 路线读回、血缘导出。
- `ci_gate.py` 放行闸门：全域无损 + 逐行读回 + 留旧登记，并显式演示
  两行样本的覆盖盲区。
- `target/` 方案 P1：decimal + 既有 `qflag`，无额外列。
- `target-plan2-raw/` 方案 P2：再加一个可选逐字 `reading_raw`。
- `target-recommended/` 推荐：站乙 P1（不加列）、站甲 P2（加一列）、
  aux-log 留旧。
- `lineage/` 报告与 `field-lineage.csv`（末端字段→原声明/生效版）。
- `checklists/` 数据与 schema 两份迁移清单。
- `tests/test_migration.py` pytest，13 项，锁定全部关键性质。

## 运行

```
.venv/bin/python migration/migrate.py
.venv/bin/python migration/ci_gate.py        # 退出码 0 才放行
.venv/bin/python -m pytest migration/tests -q
```

## 必须保持可区分的单元格状态

`measured`、`missing:placeholder`（NA）、`missing:sentinel`（站甲缺测 0）、
`instrument-status`（站乙 -0.00）、`absent`（空）。

## 核心结论

- 站甲：实测 0 与缺测 0 同为字面 `0`，NA 与缺测 0 又共用 `qflag=M`；
  无旁列时这两组在末端不可区分，故加 `reading_raw`。
- 站乙：qflag 与状态一一对应，不加列即可完全读回；`-0.00` 不进数值列，
  由 `qflag=STATUS` 承载（数值类型会把负零归一到零）。
- aux-log：同名字段跨批次承接 point/yuan，单一 decimal 无法表达全部
  有效值，整体留旧，其余资源先换。
- 放行以**声明值域全域枚举**（站甲 1000 值、站乙 10000 值）为准，
  不接受小样本签核。
