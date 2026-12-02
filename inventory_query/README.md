# `inventory_query`

稀疏库存 V8 序列化数据的双终端收口查询端。它用仓库现有的 `v8serialize`
解码真实 V8 线格式中的空洞与值，按终端原记顺序与交接记录的偏序约束枚举全部
合法跨终端顺序，对指定原格范围给出“在所有合法顺序下都成立”的压缩结果；
对仍不确定的范围提供两套真实顺序的逐步复核。

## 领域语义

- 数组下标即实物货架（V8 的 0 基索引）。
- 增量中的真洞（`JSArray.array.element_indexes()` 之外）= 本次没写，原值保留。
- 显式 `undefined`（`JSUndefined`）= 撤销；显式 `null` = 已检查但无库存。
- 管理员整张长度声明：缩短时移除下标超出新长度的旧格；扩回只恢复长度，不恢复旧格。
- 每份增量原子生效，所有格共享一个跨终端顺序位置；落地时写入未启用货架
  （下标 ≥ 当前长度）的交错顺序判为非法。
- 非规范数字字符串键（如 `"01"`，前导零使其不是数组下标）保留为
  `JSArray.properties` 命名属性，绝不占用货架。
- 输出按相邻同状态区间压缩；一大片空槽只表示为一个区间，不逐格铺开。

## 模块

- `core.py`：`v8serialize.loads` 解码、`CellState` 状态模型、`compressed_regions`
  稀疏区间压缩。
- `ledger.py`：清单加载与校验、偏序边（终端原记链 + 交接钉 + 确认钉）、
  拓扑序枚举、长度声明/原子增量的账本重放与合法性判定。
- `query.py`：指定范围的全顺序不变量查询、压缩行、逐格可能性、两套顺序复核数据。
- `report.py`：中文 Markdown/JSON 报告渲染与解码表。
- `cli.py` / `__main__.py`：命令行入口。
- `fixtures.py`：用 `v8serialize.dumps` 生成 Python 交叉校验夹具，并可调用
  `data/GSB1109-PERSONAL-59346/fixtures/generate_node_fixtures.mjs`
  生成真实 Node `v8.serialize` 字节。

## 命令

```bash
# 解码单个 V8 载荷
.venv/bin/python -m inventory_query decode \
  data/GSB1109-PERSONAL-59346/fixtures/increment-store-01.node.v8.bin

# 全合法顺序查询（Markdown 到 stdout；--json 输出结构化结果；--confirm 叠加确认钉）
.venv/bin/python -m inventory_query query \
  --manifest data/GSB1109-PERSONAL-59346/manifest.json --range 0:6

# 生成版本化交付物到 deliverables/v1（已存在则拒绝覆盖）
.venv/bin/python -m inventory_query run-scenario --version v1
```

## 程序化 API

```python
from inventory_query.ledger import load_manifest
from inventory_query.query import build_range_report

manifest = load_manifest("data/GSB1109-PERSONAL-59346/manifest.json")
report = build_range_report(manifest, range_start=0, range_end=6)
for row in report.rows:
    print(row.range_label(), row.guaranteed, row.state)

confirmed = build_range_report(manifest, include_confirmations=True)
```

## 测试

```bash
.venv/bin/python -m pytest test/inventory_query -o addopts="" -q
```

覆盖：真实 Node V8 夹具的洞/null/undefined/`"01"` 解码、场景全顺序不变量、
确认钉同时消歧、交接钉选序、循环约束拒绝、千万级空槽的区间压缩、
CLI JSON 输出与版本化交付保留。
