# 原样本核对（本机档案员专用）

> **密级：仅本机档案员留存，禁止随签单外发。** 本文件含原始函数键与签单别名映射；两个团队拿到的只有 `volumes/*.json` 外发卷与图例。

- 生成工具：`gprof2dot_json_distribute.py reconcile`
- 生成时间（UTC）：2026-12-02T19:54:03Z
- 源采样卷：`source/sampling-volume.json`
- 源总成本：**20 samples**（5 条样本事件）

## 1. 原始样本账（成本只记一次）

| # | 原成本 | 真实调用方向（含被隐去帧） | 叶自耗时归属 | 栈边权重 |
| --- | --- | --- | --- | --- |
| 0 | 3 | `F#0 → R#1` | `R#1` | `F#0→R#1` w=3 |
| 1 | 5 | `F#0 → redacted.middle.outer#2 → redacted.middle.inner#3 → R#1` | `R#1` | `redacted.middle.inner#3→R#1` w=5, `redacted.middle.outer#2→redacted.middle.inner#3` w=5, `F#0→redacted.middle.outer#2` w=5 |
| 2 | 2 | `F#0 → redacted.leaf.cache#4` | `redacted.leaf.cache#4` | `F#0→redacted.leaf.cache#4` w=2 |
| 3 | 4 | `F#0 → R#5 → R#6` | `R#6` | `R#5→R#6` w=4, `F#0→R#5` w=4 |
| 4 | 6 | `background.scrub.dispatch#7 → background.scrub.work#8` | `background.scrub.work#8` | `background.scrub.dispatch#7→background.scrub.work#8` w=6 |

每条事件的成本在源卷中只进入链首叶帧的自耗时一次；沿栈各边携带同额权重是 gprof2dot JSON 栈档的既有记账方式，不构成第二条成本账。

## 2. 签单 SIGN-59389-ALPHA（团队 `alpha`）

签单说明：甲团队签单：入口 F 与可见处理器 R 均批准，按甲侧服务名外发

- 签单文件：`orders/order-alpha.json`
- 外发样本卷：`volumes/alpha.json`
- 总成本核对：源 20 ＝ 外发事件合计 20 ＝ 普通 gprof2dot 解析总量 20：**一致**
- 重跑分发与已交付卷逐字节语义一致：**是**
- schema.json 校验：**通过**；普通 gprof2dot 可读：**通过**
- 外发卷残留被隐去函数键：**无**

### 2.1 节点账（采样自耗时）

| 外发索引 | 卷内服务名 | 身份 | 对应原始帧 | 自耗时 | 链首计数 |
| --- | --- | --- | --- | --- | --- |
| 0 | `alpha.service.entry` | 批准服务 | `F` | 0 | 0 |
| 1 | `alpha.service.handler` | 批准服务 | `R` | 8 | 2 |
| 2 | `alpha.service.handler` | 批准服务 | `R` | 0 | 0 |
| 3 | `alpha.service.handler` | 批准服务 | `R` | 4 | 1 |
| 4 | `alpha.placeholder.hidden-middle-bridge` | 占位节点 | — | 0 | 0 |
| 5 | `alpha.placeholder.hidden-leaf` | 占位节点 | — | 2 | 1 |
| 6 | `alpha.placeholder.fully-hidden` | 占位节点 | — | 6 | 1 |

### 2.2 直调与占位边账（权重）

| 调用方（外发名） | 被调方（外发名） | 边权重 | 索引对 |
| --- | --- | --- | --- |
| `alpha.service.entry` | `alpha.service.handler` | 3 | 0→1 |
| `alpha.service.entry` | `alpha.service.handler` | 4 | 0→2 |
| `alpha.service.entry` | `alpha.placeholder.hidden-middle-bridge` | 5 | 0→4 |
| `alpha.service.entry` | `alpha.placeholder.hidden-leaf` | 2 | 0→5 |
| `alpha.service.handler` | `alpha.service.handler` | 4 | 2→3 |
| `alpha.placeholder.hidden-middle-bridge` | `alpha.service.handler` | 5 | 4→1 |

### 2.3 占位节点身份（签单身份不同即不同节点）

| 索引 | 占位公开服务名 | 段类型 | 到叶 | 可见被调邻端 | 可见主调邻端 | 身份签名 |
| --- | --- | --- | --- | --- | --- | --- |
| 4 | `alpha.placeholder.hidden-middle-bridge` | bridge | 否 | `alpha.service.handler` | `alpha.service.entry` | `bridge:alpha.service.handler->alpha.service.entry` |
| 5 | `alpha.placeholder.hidden-leaf` | leaf | 是 | `∅` | `alpha.service.entry` | `leaf:alpha.service.entry` |
| 6 | `alpha.placeholder.fully-hidden` | all-hidden | 是 | `∅` | `∅` | `all-hidden` |

### 2.4 逐条样本改写

| # | 成本 | 原始调用方向 | 外发 callchain（被调→主调） | 省略段归并 |
| --- | --- | --- | --- | --- |
| 0 | 3 | F#0 → R#1 | [1, 0] | 无省略段（全可见） |
| 1 | 5 | F#0 → redacted.middle.outer#2 → redacted.middle.inner#3 → R#1 | [1, 4, 0] | redacted.middle.inner,redacted.middle.outer→节点4（bridge） |
| 2 | 2 | F#0 → redacted.leaf.cache#4 | [5, 0] | redacted.leaf.cache→节点5（leaf） |
| 3 | 4 | F#0 → R#5 → R#6 | [3, 2, 0] | 无省略段（全可见） |
| 4 | 6 | background.scrub.dispatch#7 → background.scrub.work#8 | [6] | background.scrub.work,background.scrub.dispatch→节点6（all-hidden） |

### 2.5 本机核对项

- [x] 外发卷符合 schema.json 结构
- [x] 按签单重跑生成的卷与已交付卷一致
- [x] 外发卷不含被隐去的原始函数键 — 5 hidden keys withheld
- [x] 卷内所有服务名均由签单授权 — 7 published nodes
- [x] 每条样本成本只记一次且总量等于源总成本 — volume total=20 source total=20
- [x] 普通 gprof2dot -f json 可重读且账目一致
- [x] 占位身份与节点一一对应（不同签单身份分节点） — 3 distinct placeholder identities -> 3 placeholder nodes
- [x] 同名递归符号保留为不同栈帧（不按名并帧） — symbol 'R' source records [1, 5, 6] -> output frames [1, 2, 3]
- [x] gprof2dot 导出全量 DOT 证据 (alpha.full.dot) — returncode=0, 7 nodes / 5 edges
- [x] gprof2dot 默认参数普通打开成功 (alpha.default.dot) — default thresholds

## 2. 签单 SIGN-59389-BETA（团队 `beta`）

签单说明：乙团队签单：仅批准可见处理器 R；入口键 F 及其余帧全部隐去

- 签单文件：`orders/order-beta.json`
- 外发样本卷：`volumes/beta.json`
- 总成本核对：源 20 ＝ 外发事件合计 20 ＝ 普通 gprof2dot 解析总量 20：**一致**
- 重跑分发与已交付卷逐字节语义一致：**是**
- schema.json 校验：**通过**；普通 gprof2dot 可读：**通过**
- 外发卷残留被隐去函数键：**无**

### 2.1 节点账（采样自耗时）

| 外发索引 | 卷内服务名 | 身份 | 对应原始帧 | 自耗时 | 链首计数 |
| --- | --- | --- | --- | --- | --- |
| 0 | `beta.service.handler` | 批准服务 | `R` | 8 | 2 |
| 1 | `beta.service.handler` | 批准服务 | `R` | 0 | 0 |
| 2 | `beta.service.handler` | 批准服务 | `R` | 4 | 1 |
| 3 | `beta.placeholder.entry-side-opaque` | 占位节点 | — | 0 | 0 |
| 4 | `beta.placeholder.fully-hidden` | 占位节点 | — | 8 | 2 |

### 2.2 直调与占位边账（权重）

| 调用方（外发名） | 被调方（外发名） | 边权重 | 索引对 |
| --- | --- | --- | --- |
| `beta.service.handler` | `beta.service.handler` | 4 | 1→2 |
| `beta.placeholder.entry-side-opaque` | `beta.service.handler` | 8 | 3→0 |
| `beta.placeholder.entry-side-opaque` | `beta.service.handler` | 4 | 3→1 |

### 2.3 占位节点身份（签单身份不同即不同节点）

| 索引 | 占位公开服务名 | 段类型 | 到叶 | 可见被调邻端 | 可见主调邻端 | 身份签名 |
| --- | --- | --- | --- | --- | --- | --- |
| 3 | `beta.placeholder.entry-side-opaque` | tail | 否 | `beta.service.handler` | `∅` | `tail:beta.service.handler` |
| 4 | `beta.placeholder.fully-hidden` | all-hidden | 是 | `∅` | `∅` | `all-hidden` |

### 2.4 逐条样本改写

| # | 成本 | 原始调用方向 | 外发 callchain（被调→主调） | 省略段归并 |
| --- | --- | --- | --- | --- |
| 0 | 3 | F#0 → R#1 | [0, 3] | F→节点3（tail） |
| 1 | 5 | F#0 → redacted.middle.outer#2 → redacted.middle.inner#3 → R#1 | [0, 3] | redacted.middle.inner,redacted.middle.outer,F→节点3（tail） |
| 2 | 2 | F#0 → redacted.leaf.cache#4 | [4] | redacted.leaf.cache,F→节点4（all-hidden） |
| 3 | 4 | F#0 → R#5 → R#6 | [2, 1, 3] | F→节点3（tail） |
| 4 | 6 | background.scrub.dispatch#7 → background.scrub.work#8 | [4] | background.scrub.work,background.scrub.dispatch→节点4（all-hidden） |

### 2.5 本机核对项

- [x] 外发卷符合 schema.json 结构
- [x] 按签单重跑生成的卷与已交付卷一致
- [x] 外发卷不含被隐去的原始函数键 — 6 hidden keys withheld
- [x] 卷内所有服务名均由签单授权 — 5 published nodes
- [x] 每条样本成本只记一次且总量等于源总成本 — volume total=20 source total=20
- [x] 普通 gprof2dot -f json 可重读且账目一致
- [x] 占位身份与节点一一对应（不同签单身份分节点） — 2 distinct placeholder identities -> 2 placeholder nodes
- [x] 同名递归符号保留为不同栈帧（不按名并帧） — symbol 'R' source records [1, 5, 6] -> output frames [0, 1, 2]
- [x] gprof2dot 导出全量 DOT 证据 (beta.full.dot) — returncode=0, 5 nodes / 5 edges
- [x] gprof2dot 默认参数普通打开成功 (beta.default.dot) — default thresholds

## 3. 跨团队归一化总量

| 签单团队 | 外发卷 | gprof2dot 解析 SAMPLES 总量 |
| --- | --- | --- |
| alpha | `volumes/alpha.json` | 20 |
| beta | `volumes/beta.json` | 20 |

源总成本为 **20**；两份外发卷（含全隐节点承接的全不批准样本）解析总量均为 **20**。两个团队的百分比都以同一源总量归一化，不会各自按可见部分除。

## 4. 题面锚点（甲签单 `SIGN-59389-ALPHA`，F/R 均可见）

| 结果 | 锚点 | 实测 |
| --- | --- | --- |
| PASS | 成本 3 的样本 F 直连 R，直连边权重恰为 3 | F→R weight=3.0 |
| PASS | 成本 3+5 两份样本计入 R 自耗时 = 8 | R core self=8.0 |
| PASS | 成本 5 的两不可见帧归并为桥接占位，F→占位 与 占位→R 各 5 | F→P=5.0, P→R=5.0 |
| PASS | 成本 2 的不可见叶归并为叶占位，其自耗时=2，F 自耗时=0 | leaf P self=2.0, F self=0.0 |
| PASS | 桥接占位与叶占位身份不同、节点不同 | bridge node=4 leaf node=5 |
| PASS | 递归：两个同名 R 源帧保留为两个不同服务节点并有同名边 | same-name recursion edge weight=4.0 |
| PASS | 甲卷总量等于源总成本 20（含递归 4 与全隐样本 6） | alpha gprof total=20 |

## 5. 全局核对

| 结果 | 核对项 | 实测 |
| --- | --- | --- |
| PASS | 源卷 gprof2dot 导出基线 DOT (source.full.dot) | source baseline |
| PASS | 两份外发卷与源卷归一化总量一致（全隐样本经全隐节点核入） | source=20; volumes={'alpha': '20', 'beta': '20'} |

## 6. 普通 gprof2dot 重开方式

```bash
# 全量节点/边并显示原始自耗时计数（证据 DOT 已生成在 evidence/）
.venv/bin/python gprof2dot.py -f json -n0 -e0 --show-samples \
    -o distribution/evidence/alpha.full.dot distribution/volumes/alpha.json
# 默认阈值的普通打开方式同样可用
.venv/bin/python gprof2dot.py -f json distribution/volumes/alpha.json | head
```

