# reading 多源合表：固定公众表与签单换算管线

三支勘察队的 KML 都把扩展表命名为 `reading`，各自的 `schemaUrl="#reading"`
只在本文件内有效。本方案在 simplekml 的 `SchemaData` 写入层之上实现了一套
来源隔离、签单批准、数组对齐、冲突/替换票裁决与顺序无关的合表管线，并附带
可直接用普通 KML/XML 复核的成品、夹具和 120 项断言的验收脚本。

## 交付物

- `simplekml/schema.py`（修改，向后兼容）
  - `Schema(..., id=...)` 支持固定的文档内 schema id（公众成品表 id 不再依赖
    进程内自增计数器）。
  - `SchemaData` 规范化 `schemaUrl`（`reading` 与 `#reading` 等价，杜绝 `##`）；
    `SimpleData` / `GxSimpleArrayData` 写出值做 XML 转义，原始等级文本等不会
    破坏 XML。
  - `ExtendedData` 支持同一 Feature 携带多个 `SchemaData`：原 `schemadata`
    主块行为不变，新增 `newschemadata()` / `add_schemadata()` 与
    `schemadatas` 列表，用于“一张固定公众表 + 每来源私有表”并存。
- `simplekml/reading.py`（新增，核心管线，纯标准库 + simplekml）
  - 普通 XML 读源：`read_source()` / `read_sources()`，命名空间无关，按文件
    隔离解析 `<Schema>`、`SimpleField`/`gx:SimpleArrayField`、
    `SchemaData`、`SimpleData`、`gx:SimpleArrayData`、`gx:Track` 的
    `when`/`gx:coord`、Point/LineString 坐标与 Folder 层级。
  - 契约与签单模型：`PublicContract`/`ColumnSpec`（固定列名、KML 类型、
    数组标记、位置）、`PolicySet`/`SourcePolicy`/`FieldPolicy`（每来源允许
    字段、类型、单位、转换）、`Ticket`（签单、`seq`、`replaces` 替换链、
    `effective`/`status`）。
  - 裁决：`reconcile()` 实现批准口径、类型词法校验、数组长度对齐
    （数组项数必须等于该轨迹 `gx:coord` 点数）、多份已签换算冲突检测、
    后一张生效替换票覆盖旧签单、缺失字段 `absent` 与数据缺陷 `withheld`
    之分；输出确定性按稳定 `source_id` 排序。
  - 写入：`build_merged_kml()` 经 simplekml 生成唯一公众 Schema
    （固定 id `reading_public`，列按契约位置声明）与每来源私有 Schema
    （id `reading_private_<source>`，原样镜像来源声明）；每个要素先写引用
    公众表的主 `SchemaData`（仅批准列，标量按声明类型规范化词法，数组按点序
    对齐），再写引用私有表的 `SchemaData`（全部原始字段与原值）。原文件夹
    名称、图层顺序、坐标、轨迹 when/coord 均按源树重建，不靠改名合表。
  - CLI：`python -m simplekml.reading` 或根目录 `solve.py` / `main.py` /
    `merge_readings.py` / `reading_merge.py`。
- `verify_reading_merge.py`（新增）：用 `xml.etree` 读成品执行 120 项检查，
  覆盖固定声明、全部 `schemaUrl` 解析、schema id 唯一、每条轨迹真实数组与
  点数、公众/私有字段内容、冲突与替换两种票态、顺序互换内容与字节一致、CLI
  子进程路径。退出码 0/1。
- `tests/test_reading_merge.py`（新增，`unittest`，12 个用例，含调用上述
  验收脚本）。
- `fixtures/`（新增）：`contract.json`、`policies.json`、
  `tickets.json`（含替换票）、`tickets_before_replacement.json`（替换前）、
  `sources/team_jia.kml`、`team_yi.kml`、`team_bing.kml`、
  `team_ding_cf.kml` 与 `fixtures/README.md` 的场景对照。
- `output/`：生成的成品与报告
  （`merged.kml`、`merged_swapped.kml`、`merged_conflict.kml`、
  `*.report.json`、验收日志）；根目录另有一份 `merged.kml` 副本。

## 运行

```bash
# 完整验收（构建三种成品 + 跑 120 项 XML 断言 + CLI 子进程）
.venv/bin/python verify_reading_merge.py

# 单元测试
.venv/bin/python -m unittest discover -s tests -v

# 默认用 fixtures/ 生成 output/merged.kml 与 output/merged.report.json
.venv/bin/python solve.py

# 对外部来件使用自己的契约/签单/策略
.venv/bin/python solve.py /path/to/source_dir /path/to/merged.kml \
    --contract contract.json --tickets tickets.json --policies policies.json \
    [--source a.kml --source b.kml ...] [--report report.json] [--no-report]
```

CLI 也会自动在输入目录及其父目录、`fixtures/` 等处查找
`contract.json`/`tickets.json`/`policies.json`；无参数时回落到仓库自带
夹具。仅依赖 Python 标准库与本仓库的 simplekml（`.venv` 已通过
`gsb-pinned-source.pth` 把仓库根加入 `sys.path`；系统 Python 3.14 亦可运行）。

## 库 API

```python
import json
from simplekml.reading import (
    PublicContract, PolicySet, load_tickets, merge_reading_sources,
)

contract = PublicContract.from_dict(json.load(open("contract.json", encoding="utf-8")))
policies = PolicySet.load("policies.json")
tickets = load_tickets("tickets.json")

outcome = merge_reading_sources(
    ["team_jia.kml", "team_yi.kml", "team_bing.kml", "team_ding_cf.kml"],
    contract=contract, tickets=tickets, policies=policies,
    output_path="merged.kml", report_path="report.json",
)
print(outcome.result.public_content())   # 按稳定要素键的已批准公众列
```

也可分步使用 `read_source()` → `reconcile()` → `build_merged_kml()`。

## 裁决规则（与题面逐条对应）

1. **`#reading` 不跨文件混用**：源文件逐个独立解析；成品中公众表只有一张
   `reading_public`，每个来源一张 `reading_private_<id>`；所有 `schemaUrl`
   都指向同文档内真实声明，id 唯一。
2. **固定公众表**：列名/类型/数组性/位置完全来自 `contract.json`，管线不
   增删公众列；写出值按声明类型规范化（`float`/`int`/`string`），校验器按
   声明取值。
3. **甲/乙/丙的 `load`**：甲 `3.5` 小数吨凭 `T-JIA-LOAD`（×1000）→
   `load_kg=3500.0`；丙 `3500` 整数千克凭 `T-BING-LOAD`（×1）→
   `load_kg=3500`，数值同列一致；乙的 `"3.5"` 是 `string` 等级文字且策略
   `conversion: null`、无数值签单，只写入 `reading_private_yi`，公众
   `load_kg` 上不出现乙的任何值。
4. **乙的两条轨迹**：共用同一 `reading` schema 组。`YI-TRK-OK` 温度数组
   5 项 == 5 个点，公开 `temp_c` 照常；`YI-TRK-SHORT` 数组 5 项 != 6 个点，
   该数组 `withheld: array_length_mismatch`，公开块只保留已批准的
   `observer`；私有表仍原样保存 5 项数组供补数。
5. **摄氏/华氏冲突与替换票**：`DING-TRK-CF` 的 `temp_c` 与 `temp_f` 各有
   有效签单换算到同一 `temp_c`，逐点比较冲突（华氏取整复制回算不等）。
   无替换票时该列 `withheld: conflicting_conversions`，不从任一版本写公众列
   （`output/merged_conflict.kml` 中该要素公众块无 `temp_c`）；后一张
   `T-DING-REPL`（`seq` 更大、`effective`、`replaces` 两张旧票）生效后，
   旧候选被剔除，只采用替换指定的摄氏正本
   `[10.0, 12.5, 14.0, 15.5]`。两个票态下 `reading_public` 的 Schema XML
   逐字相同——早先成品的声明与摄氏读取口径保持不变。
6. **顺序无关**：来源按稳定 `source_id` 规范排序，要素键为
   `<source_id>__<原 Placemark id>`，写入前重置 simplekml 自增 id；
   反转四个来件路径、同一组签单，`merged_swapped.kml` 与 `merged.kml`
   字节一致，引擎 `public_content()` 完全相等。

## 外部夹具格式约定

- `contract.json`：`{"schema_id": ..., "schema_name": ..., "columns":
  [{"name", "type"（KML 类型）, "array"（gx 数组）, "displayname", "unit",
  "position"}]}`。
- `policies.json`：`{"sources": {"<source_id>": {"label", "file",
  "allowed_fields": [{"name", "type", "array", "unit", "conversion":
  {"kind": "scale"|"identity"|"affine"|"fahrenheit_to_celsius", ...},
  "ticket"}]}}}`；`conversion: null` 表示仅私有。
- `tickets.json`：`{"tickets": [{"ticket_id", "seq", "status", "effective",
  "source", "field", "column", "conversion", "replaces": [...],
  "feature"（可选，限定要素键）}]}`。
- 源 KML 为标准 KML/gx 轨迹方言即可；读取器对 `<ExtendedData>` 位于
  `<Placemark>` 下或 `<gx:Track>` 内（simplekml 写出位置）都兼容。

## 验证证据

- `.venv/bin/python verify_reading_merge.py` → `120 checks run, 0 failures`
  （日志 `output/verify_run.log`；Python 3.14 下
  `output/verify_run_py314.log` 同样 120/0）。
- `.venv/bin/python -m unittest discover -s tests` → `Ran 12 tests ... OK`。
- 验收脚本同时以子进程运行 `solve.py` 的反转 `--source` 列表，覆盖真实入口。
