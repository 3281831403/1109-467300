# 交付物目录（GSB1109-PERSONAL-59346）

本目录保存“V8 序列化稀疏库存双终端收口”任务的查询端交付物。

## 版本保留约定

- `v1/` 是第一版正式交付，内容由 `inventory_query` 查询端从
  `data/GSB1109-PERSONAL-59346/manifest.json` 与真实 V8 夹具复现生成。
- 版本目录只增不改：`run-scenario --version v1` 在目标文件已存在时会拒绝覆盖；
  需要修订时使用 `--version v2`（或更高），旧版本目录原样保留。
- 工作区上游 `v8serialize` 库源码与既有测试未被修改，新增能力全部位于
  `inventory_query/`、`test/inventory_query/`、`data/GSB1109-PERSONAL-59346/`
  与本目录。

## `v1/` 文件

- `answer.md`：完整中文报告——V8 解码事实、终端原记与交接约束、全部合法顺序下的
  范围结论、两套真实顺序复核、确认后的同时确认、复现命令与结论摘要。
- `query-result.json`：机器可读的完整结果包（base 与 confirmed 两个变体、
  全部顺序、压缩行、逐格判定、命名属性、解码表）。
- `crosscheck-two-orders.json`：两套真实顺序的逐步重放账本（含每步压缩区间）。
- `decoded-tables.json`：Node `v8.serialize` 真实字节与 Python 编码夹具的
  sha256、长度、孔洞/值表、`"01"` 命名属性表。
- `run-info.json`：本次运行的变体计数与库版本。

## 一键复现

```bash
.venv/bin/python -m inventory_query run-scenario --version v1
.venv/bin/python -m pytest test/inventory_query -o addopts="" -q
```
