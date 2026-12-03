# 地籍批量撤件入口（Cadastral Batch Withdrawal）

在 `rtree` 旧磁盘目录之上，按批准的撤件单（收件单）撤下**指定的一条物理原地块记录**。
实现位于 `rtree/cadastral.py`，测试见 `tests/test_cadastral_withdraw.py`，
可运行的场景演示见 `scripts/cadastral_withdraw_demo.py`。

## 为什么不能直接 `Index.delete(公开号, 边框)`

老目录用公开宗地号作 Rtree 条目 `id`，多条已登记物理记录（各自的原记录号，如
`R101/R102/R103`）可能拥有完全相同的 `id=7` 和完全相同的边框，保存对象里才读得到
真实原记录号。`Index.delete(id, coordinates)` 对 `(id, 边框)` 相同的多条目只按空间
索引遍历结果删除其中一条（与插入顺序相关），无法指定原记录号。

本入口的匹配是严格三因子：

1. 撤单行给出的**原记录号**，从 `intersection(objects=True)` 取回的保存对象中读取
   （默认识别 `record_no`/`original_record_no`/`物理记录号`/`原记录号` 等字段，
   也会在嵌套 JSON 中按值精确兜底）；
2. **公开号**等于 Rtree 条目 `id`（整数）；
3. **边框**与条目 `bbox` 完全相等（默认零容差，坐标顺序为 Rtree 默认交错序
   `[xmin, ymin, xmax, ymax]`）。

只有三因子同时命中唯一一条时才撤；同 `id` 同边框的其他有效记录（即使显示摘要也相同）
一律保留。

## 命令行入口（本机）

```bash
# 撤件单 JSON 见下方 schema；--catalog 与 rtree.index.Index 的基名参数一致
python -m rtree.cadastral withdraw \
    --catalog /path/to/old_catalog \
    --order  /path/to/撤件单.json \
    --report /path/to/result.json

# 用现有 intersection(objects=True) 核验实际留下的物件
python -m rtree.cadastral inspect \
    --catalog /path/to/old_catalog \
    --window=-5,-5,35,35 --json
```

也可以用根目录启动脚本：`python cadastral_withdraw.py withdraw ...`
（等价于 `python -m rtree.cadastral`）。

退出码：批处理正常完成返回 `0`（部分行未核收是正常结果，见报告）；
加 `--strict` 时存在未核收行返回 `3`；操作性错误返回非零。

## 撤件单格式

```json
{
  "order_id": "WS-2026-1204-001",
  "receipt_no": "收件单号",
  "items": [
    {"record_no": "R102", "public_no": 7, "border": [0.0, 0.0, 10.0, 10.0],
     "summary": "可选显示摘要"},
    {"record_no": "R104", "public_no": 7, "border": [20.0, 20.0, 30.0, 30.0]}
  ]
}
```

字段也接受中文键（`原记录号`/`公开号`/`边框`/`撤件单号` 等）与常见别名
（`record_number`、`parcel_no`、`bbox`、`coordinates`）。`border` 支持四元组、
min/max 映射或 GeoJSON Polygon 信封。订单也可以直接作为 Python dict / list 传入
`withdraw_batch`；缺少 `order_id` 时按订单内容 SHA-256 生成稳定单号，因此同一单
重复提交可被台账识别。

## Python API

```python
from rtree.cadastral import withdraw_batch

result = withdraw_batch("/path/to/old_catalog", "撤件单.json")

result.withdrawn              # 本次实际撤下的原条号，如 ["R102", "R104"]
result.already_withdrawn      # 同一撤件单此前已正式撤下的原条号
result.unconfirmed            # 未核收行（UnconfirmedItem 是 str 子类，值为原条号）
for item in result.unconfirmed:
    item.record_no            # 撤单要求的原记录号
    item.reason               # 见下方原因码
    item.detail               # 中文说明
result.committed              # 是否发布了新目录版本
result.generation             # 版本号
result.to_dict()              # 完整报告（含每行状态 lines）
result.write_report("result.json")
```

其他入口：`CadastralCatalog(catalog).withdraw(order)`（带 `.inspect()` /
`.read_view()` / `.assign_record_number()`）、`BatchTransaction`（显式
`plan()` → `stage()` → `apply_group()` → `verify_stage()` → `commit()` /
`abort()` 阶段控制），以及别名 `batch_withdraw`、`withdraw_order`、
`withdraw_records`；顶层 `import cadastral` / `from cadastral_withdraw import main`
同样可用。

未核收原因码：

- `order_line_missing_record_no`：撤单行自身没有原记录号，无法按物理记录核收；
- `exact_border_group_not_found`：没有公开号与确切边框都相同的记录组；
- `target_record_number_unregistered`：命中的同号同框旧项在保存对象中没有可读取的
  原登记号（题面“没有原登记号的旧项”）。给该旧项补登可核原号后，用**同一撤件单**
  重跑即可撤对；补登可用 `assign_record_number(...)`，或直接用既有 rtree 写入；
- `record_number_mismatch`：同组现有原条号都不等于撤单要求，拒绝误撤同边框下一条；
- `ambiguous_record_no`：同组内多条对象携带同一原记录号，数据异常，拒绝猜测。

## 事务、版本与跨进程可见性

- 每次批处理先对当前目录做严格匹配与分组计划；每个唯一的
  `(公开号, 确切边框)` 组只做一次 `intersection(border, objects=True)` 候选遍历。
- 写入在私有暂存目录复制出**下一版**索引（`.<prefix>.cadastral/staging/run-*`），
  组内改写采用“清空该命中组 → 按原 `id/边框/对象` 重插幸存成员”的方式，因此能
  精确删除指定原记录号，且改动仅限命中的逻辑记录组；相邻边框、其他街区不被触碰。
- 暂存版通过校验后，用 `os.replace` 原子替换正式 `.idx/.dat` 路径并做提交后
  `intersection(objects=True)` 核验；失败自动回滚到提交前备份。
- 正式提交前，线上目录文件保持不变：在两个分组之间中断/杀进程后按同一撤件单重开，
  所有旧记录都在；提交后重跑同一单，已撤条号记为 `already_withdrawn`，严格匹配保证
  不会撤同边框的下一条。
- 跨进程读者：提交前新开的 `rtree.index.Index(catalog)` 与批次之间打开的读视图都
  看到完整旧组；提交前已打开的 intersection 读视图因 POSIX inode 语义继续看到旧版；
  提交后新开视图同时看到两处均已撤对。
- 同目录批次用 `fcntl.flock` 串行化；审计台账、订单归档与历史版本在
  `.<prefix>.cadastral/`（`ledger.jsonl`、`orders/`、`versions/`、`state.json`）。

## 兼容性

- 未修改 `rtree/index.py` 的既有行为；原先直接按公开 id 与边框的
  `Index.delete(id, coordinates)` 调用保持可用（重复 `(id, 边框)` 的删除语义仍由
  libspatialindex 决定，这正是本模块在其上增加原记录号级精确撤件的原因）。
- 新增文件：`rtree/cadastral.py`、`tests/test_cadastral_withdraw.py`、
  `scripts/cadastral_withdraw_demo.py`、根目录 `cadastral.py` 与
  `cadastral_withdraw.py` 启动垫片；`rtree/__init__.py` 仅增加惰性导出。

## 验证

```bash
.venv/bin/python -m pytest tests/test_cadastral_withdraw.py -q   # 16 项场景/跨进程测试
.venv/bin/python -m pytest tests/ -q                             # 全量 72 passed
.venv/bin/python scripts/cadastral_withdraw_demo.py               # 题面三幕场景演示
```

本机运行 rtree 需要 `libspatialindex_c` 共享库；当前工作区已在
`rtree/lib/libspatialindex_c.dylib`（与 `libspatialindex.dylib`，arm64）放置
官方 rtree 1.4.1 macOS wheel 内附带的库，`rtree/finder.py` 会自动从该目录加载。
其他环境可用 `scripts/install_libspatialindex.sh` 从源码构建到 `rtree/lib`。
