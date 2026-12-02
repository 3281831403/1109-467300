# Schema 迁移清单（字段定义与血缘）

数据值层面的逐行撞值与放行见 `data-migration-checklist.md`。本清单覆盖
字段类型、缺测口径、命名兼容，以及“末端每个字段能查到原资源站哪个声明、
哪个生效版”的查询方式。机器可读血缘见
`lineage/field-lineage.csv` 与各末端字段的 `x-lineage`。

## 1. 接收方字段约束（统一）

- `reading`：`type=number`、`format=decimal`、`decimalChar="."`，固定
  2 位小数字符串；**只承载实测值**。非实测单元格留空。
- `qflag`：`string`，沿用旧字段名与取值 `OK/M/STATUS`，缺席为空。
- 方案 2 增加 `reading_raw`：`string`、可选（`constraints.required=false`），
  逐字保存原令牌（含 `NA`、缺测 `0`、`-0.00`），仅缺席为空。
- 末端 `missingValues:[""]`：空串统一解析为 null；`NA` 不是末端缺测值，
  它作为字面量保存在 `reading_raw`（方案 2）或由 `qflag=M` 指代。
- 旧读端兼容：`reading`、`qflag` 名称不变；新增列对旧读端是可选附加列。

## 2. 逐字段迁移与口径保留

### station-a（整数分，DS-A-reading v3，2026-01-01 生效）

| 末端字段 | 类型 | 来源字段/声明 | 变换与口径 |
|----------|------|----------------|------------|
| timestamp | datetime | station-a.timestamp / DS-A-timestamp v1 | 原样 |
| reading | number(decimal,2) | station-a.reading / DS-A-reading v3 | ×0.1 point→yuan，ROUND_HALF_UP，仅实测 |
| reading_raw（仅 P2/推荐） | string 可选 | station-a.reading / DS-A-reading v3 | 逐字原值 |
| qflag | string | station-a.qflag / DS-A-qflag v1 | 原样 |

- 原口径“整数分、半入”显式写入字段描述与 `x-lineage.transform`，
  不被浮点吸收；逆变换 ÷0.1 取整可回到整数分。
- 缺测口径：`missingValues=["NA"]` 保留为站元数据；实测 0 与缺测 0
  靠 qflag 区分，P1 下二者之一（相对 NA）不可区分，故强制 P2。

### station-b（固定 2 位元，DS-B-reading v2，2026-04-01 生效）

| 末端字段 | 类型 | 来源字段/声明 | 变换与口径 |
|----------|------|----------------|------------|
| timestamp | datetime | station-b.timestamp / DS-B-timestamp v1 | 原样 |
| reading | number(decimal,2) | station-b.reading / DS-B-reading v2 | factor 1，ROUND_HALF_EVEN，仅实测 |
| qflag | string | station-b.qflag / DS-B-qflag v1 | 原样 |

- `-0.00` 的“仪器状态”口径不进十进制列（数值类型会归一负零），
  由 `qflag=STATUS` 明确承载；推荐包对本站不加旁列。
- 固定 2 位登记口径保留在站元数据 `fixed_decimal_places=2` 与字段描述。

### aux-log（留旧，DS-C-reading v1，2025-11-15 生效）

- 不生成末端字段；旧 `reading`（string、可选）与 `unit` 列整体保留在
  `sources/data/aux-log.csv`，原声明与“按行单位、同名异单位”口径登记在
  末端包 `x-holdback`。禁止在未统一单位前给它套 decimal 定义。

## 3. 末端字段 → 原资源站声明/生效版（可查询）

每个末端字段都带 `x-lineage`，含 `source_resource`、`source_field`、
`declaration_id`、`declaration_version`、`effective_from`、`source_ref`、
`transform`。查询示例：

```
# 查 station-a.reading 的原声明与生效版
python -c "import json;[print(f['name'],f['x-lineage']['declaration_id'],f['x-lineage']['declaration_version'],f['x-lineage']['effective_from']) for r in json.load(open('migration/target-recommended/datapackage.json'))['resources'] if r['name']=='station-a' for f in r['schema']['fields']]"
```

或直接读扁平对照表 `lineage/field-lineage.csv`
（列：target_resource, target_field, source_resource, source_field,
declaration_id, declaration_version, effective_from, source_ref, transform）。

当前血缘要点：

- 任一端 `reading` → 站甲 `DS-A-reading` **v3 / 2026-01-01**，或站乙
  `DS-B-reading` **v2 / 2026-04-01**。
- `reading_raw` 与 `reading` 指向同一原声明版本，保证原值与换算值同源。
- `timestamp`、`qflag` 指向各自 DS-* v1 / 2025-11-15。

## 4. 方案选型规则（已固化进 CI 与测试）

1. 若既有列（decimal + qflag）即可全域无损读回 → 不加列（station-b，P1）。
2. 否则只加一个可选 `reading_raw`，并保留旧字段名（station-a，P2）。
3. 单位歧义无法用任何单列/单旁列消除的资源整体留旧（aux-log）。
4. 闸门只对接收方实际授予的 scale=2 要求 0 撞值；scale 0/1 的撞值仅作
   位置敏感性证据，不阻断，但必须在报告可见。
