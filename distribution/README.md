# gprof2dot JSON 栈档 · 本机分发口

运维从**同一个采样卷**向两个团队各发一张性能图，但两张签单（签单）批准可见的
函数不同。直接把未批准函数从栈里删掉，会把
`F → 隐帧 → 隐帧 → R` 伪造成一条 `F → R` 直调。本目录提供给
`gprof2dot` JSON 栈档（`../schema.json`）的本机分发口：按每张签单把源卷
改写为**能用未修改的普通 gprof2dot 读取**的外发样本卷，连续不可见段用一个
身份确定的占位节点桥接，每条样本成本只记一次，所有外发卷的归一化总量与源卷一致。

## 交付物

| 交付 | 路径 | 说明 |
| --- | --- | --- |
| 外发样本卷 ×2 | `volumes/alpha.json`、`volumes/beta.json` | 两份实际 JSON 样本卷，符合 `../schema.json`，`gprof2dot -f json` 可直接读 |
| 直调与占位图例 | `legend/LEGEND.md`、`legend/direct-and-placeholder.dot` | ASCII 图、符号约定、锚点数字对照表、可渲染 Graphviz 源 |
| 原样本核对（档案员专用） | `archive/original-reconciliation.md`、`archive/original-reconciliation.json`、`archive/ledger-*.json`、`archive/READ-ME-ARCHIVIST.txt` | 含全部原始函数键与别名映射，**禁止外发** |
| 重开证据 | `evidence/*.full.dot`、`evidence/*.default.dot`、`evidence/verification-report.txt`、`evidence/unittest-report.txt`、`evidence/reconcile-run.log` | 普通 gprof2dot 导出的 DOT 与全部自动核对结果 |
| 分发口工具 | `../gprof2dot_json_distribute.py` | 通用 CLI：`distribute`（单签单转换）与 `reconcile`（整树核对+档案生成） |
| 规格测试 | `../tests/test_json_distribute.py` | 15 项不变量测试，锁定题面全部数字锚点 |
| 签单契约 | `orders/order-alpha.json`、`orders/order-beta.json`、`orders/order.schema.json` | 两张实际签单与 JSON Schema |
| 源母本（本机） | `source/sampling-volume.json` | 9 个函数记录、5 条实样本，含全部真实帧名与递归 |

## 场景与账本（题面锚点）

源卷 5 条样本，总成本 **20**（样本计数）：

| # | 成本 | 真实栈（调用方向） | 要点 |
| --- | --- | --- | --- |
| E1 | 3 | `F#0 → R#1` | 唯一真实的 F 直连 R |
| E2 | 5 | `F#0 → redacted.middle.outer#2 → redacted.middle.inner#3 → R#1` | 两个不可见帧夹在 F、R 之间 |
| E3 | 2 | `F#0 → redacted.leaf.cache#4` | F 到一个不可见叶 |
| E4 | 4 | `F#0 → R#5 → R#6` | 递归：同名 R 在两个栈深，两条独立函数记录 |
| E5 | 6 | `background.scrub.dispatch#7 → background.scrub.work#8` | 整栈全不批准（两签单均不可见） |

甲签单 `SIGN-59389-ALPHA` 批准 `F`、`R`（服务名前缀 `alpha.service.`）：

- 核心 R（输出索引 1）自耗时 **8** = E1 的 3 + E2 的 5；
- 真实直连边 `alpha.service.entry(0) → alpha.service.handler(1)` 权重 **3**；
- E2 的两隐帧折叠为桥接占位 `hidden-middle-bridge(4)`：`0→4` 权 5、`4→1` 权 5，
  不产生权重 5 的 F→R；
- E3 折叠为叶占位 `hidden-leaf(5)`：自耗时 **2**，边 `0→5` 权 2，F（索引 0）自耗时 **0**；
- E4 保留为三个同名 `alpha.service.handler` 节点中的递归对 `2→3`（边权 4，内帧自耗时 4），
  与核心 R（索引 1）互不合并；
- E5 由签单批准的全隐节点 `fully-hidden(6)` 承接，自耗时 6；卷总量 20。

乙签单 `SIGN-59389-BETA` 只批准 `R`（`beta.service.handler`），连 F 键也隐去：

- 核心 R（索引 0）自耗时仍为 **8**；卷内不存在 `F` 键，也没有任何 F→R 直连边；
- E1/E2 中 F 所在的外侧连续隐段按身份 `tail:beta.service.handler` 归并为
  `entry-side-opaque(3)`，其到核心 R 的边聚合权重 8（3+5），到递归外帧（索引 1）权 4；
- E3 对乙签单整栈皆隐，与 E5 一同进入 `fully-hidden(4)`，自耗时 2+6 = **8**；
- 递归同名 R 仍为两个不同节点（索引 1、2）与同名边 `1→2` 权 4；卷总量 20。

## 占位身份规则

每个最大连续隐帧段计算一个签单内签名：

- `bridge:<被调侧可见服务>-><主调侧可见服务>`：段两侧都有可见帧；
- `leaf:<主调侧可见服务>`：段包含采样叶（`callchain[0]`）；
- `tail:<被调侧可见服务>`：段位于最外侧主调端；
- `all-hidden`：整条事件所有帧都不批准，落到签单的 `fully_hidden_service`。

签名不同 → 不同占位节点；签名相同 → 聚合到同一节点。占位的公开服务名由签单
`placeholder_names` / `fully_hidden_service` 显式授予；工具在缺省时按
`team.placeholder.<kind>-<hash>` 确定性生成。外发卷的 `functions[].name`
只可能是签单授权的服务名或占位名；工具会递归扫描整份外发 JSON，确认不含任何
被隐去的原始函数键。

## 用法

```bash
# 1) 按一张签单生成一份外发卷（分发口本体）
.venv/bin/python gprof2dot_json_distribute.py distribute \
  --source distribution/source/sampling-volume.json \
  --order  distribution/orders/order-alpha.json \
  --output distribution/volumes/alpha.json \
  --ledger distribution/archive/ledger-alpha.json

# 2) 整树核对：schema、gprof2dot 重读、锚点、泄漏、总量，并再生档案与证据
.venv/bin/python gprof2dot_json_distribute.py reconcile --root distribution

# 3) 规格测试（15 项，含端到端 reconcile）
.venv/bin/python -m unittest tests.test_json_distribute -v

# 4) 用普通 gprof2dot 重开外发卷对比数字（无需 graphviz）
.venv/bin/python gprof2dot.py -f json -n0 -e0 --show-samples \
  -o distribution/evidence/alpha.full.dot distribution/volumes/alpha.json
```

`reconcile` 全部通过时输出 `RESULT: ALL CHECKS PASSED` 并以 0 退出；
当前结果见 `evidence/verification-report.txt` 与 `evidence/unittest-report.txt`。

## 设计要点

- **成本一次记账**：每条源事件恰好改写为一条输出事件、`cost[0]` 原样保留；
  gprof2dot JSON 栈档把事件成本记在链首叶帧自耗时、并给每条相邻边记同额权重，
  分发严格沿用该语义，不复制事件、不重复计入总量。
- **按源帧记录保帧**：输出节点按源函数**记录 id** 一一对应批准帧（同名 `R` 的
  三条记录得到三个独立输出索引），绝不按函数名去重并帧；递归边因此真实保留。
- **总量归一化不分裂**：全不批准样本由签单批准的全隐节点承接，两份外发卷与源卷
  的 gprof2dot `SAMPLES` 总量都是 20，团队看到的百分比与源图同一分母。
- **外发卷是纯 gprof2dot JSON**：顶层仅 `version/costs/functions/events`，
  无任何签单元数据或原始隐键；签单、映射、核对总账只存在于本机档案目录。
- **不修改 gprof2dot 库代码**：分发口是仓库根目录的独立脚本，复用
  `gprof2dot.JsonParser` 做重读核对；上游 `tests/json` 夹具不受影响。
