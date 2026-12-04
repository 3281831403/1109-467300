# reading 合表示例夹具

本目录是 `simplekml.reading` 合表管线的自包含样件，逐字对应题面的验收场景。
所有 KML 都是普通 KML/XML，可用任意 XML 解析器读取。

## 固定公众表（已下发，不可由来源改动）

- `contract.json` — 公众成品表声明：固定 schema id `reading_public`，列名、KML
  类型与位置依次为
  `load_kg` (`float`, 位置 0)、`observer` (`string`, 位置 1)、
  `temp_c` (`gx:SimpleArrayField`/`float`, 位置 2)。
  校验器按这份声明读取每个实际字段。

## 来源表策略与签单

- `policies.json` — 每张来源表允许的字段名、声明类型、单位与转换口径；
  `conversion: null` 表示没有获准换算（乙的 `load` 等级文字）。
- `tickets.json` — 同一组有效签单，**包含**后一张替换票 `T-DING-REPL`
  （`replaces: [T-DING-C, T-DING-F]`，`seq: 50`，生效）。顺序互换来件测试用它。
- `tickets_before_replacement.json` — 替换票生效前的签单集合（缺
  `T-DING-REPL`），用于复现摄氏/华氏冲突时整条待补。

## 三份勘察队 KML 与另一条源表（`sources/`）

四个文件各自声明 `<Schema id="reading" name="reading">`，文件内
`schemaUrl="#reading"` 只解析到本文件声明；合表时由管线分配
`reading_private_<source>` 唯一私有 schema id，绝不混用。

| 文件 | 来源 | 关键数据 | 期望结果（替换票生效后） |
|---|---|---|---|
| `team_jia.kml` | 甲 | `JIA-PT-LOAD`：`load=3.5` 小数吨；`JIA-TRK-TEMP`：3 点、`temp` 数组 3 项 `[20.1,21.4,22.0]` 摄氏 | `load_kg=3500.0`；公开 `temp_c` 原样对齐 |
| `team_yi.kml` | 乙 | 单一 `reading` schema 组（`load` 为 `string` 等级、`observer`、`temp` 数组）；`YI-PT-GRADE` 的 `load="3.5"` 等级文字；`YI-TRK-OK` 5 点/数组 5 项；`YI-TRK-SHORT` 6 点但数组仅 5 项 | 等级 `3.5` 只进私有表；OK 轨迹公开 `observer`+`temp_c`；SHORT 轨迹公开仅 `observer`，`temp_c` 因长度不符 withheld，私有表保留 5 项原数组 |
| `team_bing.kml` | 丙 | `BING-PT-LOAD`：`load=3500` 整数千克；`BING-TRK-LOAD`：`load=1200` 整数千克 | 按 kg 已签口径进同一公开 `load_kg`（数值与甲换算结果一致） |
| `team_ding_cf.kml` | 另给的上游复制源表 | `DING-TRK-CF` 4 点；同一序列双发：`temp_c=[10,12.5,14,15.5]` 与 `temp_f=[50,54,57,60]`（F→C 回算冲突） | 替换票前：公开 `temp_c` withheld（冲突）；替换票后：只取摄氏正本 `[10,12.5,14,15.5]`，公众声明与摄氏口径不变；私有表保留两个原始数组 |

## 复现

```bash
# 生成全部成品到 ../output/（含顺序互换与冲突两种状态）并执行 120 项 XML 断言
../.venv/bin/python ../verify_reading_merge.py

# 或直接用 CLI（默认读取本目录、写出 ../output/merged.kml）
../.venv/bin/python ../solve.py
```

成品文件：

- `../output/merged.kml` / `../merged.kml` — 替换票生效、规范来源顺序的成品；
- `../output/merged_swapped.kml` — 来件顺序反转、同一组签单（与 `merged.kml` 字节一致）；
- `../output/merged_conflict.kml` — 替换票生效前（丁轨迹公开温度待补）；
- `../output/*.report.json` — 每个字段的批准/缺席/扣留决定与审计候选。
