# 稀疏库存双终端收口查询报告（GSB1109-PERSONAL-59346）

- 生成时间：2026-12-03T00:28:41+08:00
- 场景：V8 序列化稀疏库存双终端收口：长度声明与跨终端偏序
- 编号约定：题面格号 = V8 数组 0 基下标（下标即实物货架）
- 交付版本目录：`deliverables/v1/`（旧版本保留，不覆盖；重跑请升版本号）

## 1. V8 解码事实（用现有 `v8serialize` 解出真正的空洞和值）

- 解码库：`v8serialize 0.4.0`（Python 3.12.13），入口 `v8serialize.loads`。
- 编号约定：题面“下标是实物货架”，本报告格号即 V8 数组的 0 基下标；`JSArray.array.length` 为启用长度，`element_indexes()` 之外的下标是真正的洞。

### 原件快照 `data/GSB1109-PERSONAL-59346/fixtures/original.node.v8.bin`
- sha256 `9448613c2cb4b92c…`；解码长度 `6`（清单声明 6）；显式占用下标 `[1, 4, 5]`。

| 货架下标 | 解码结果 | 原始表示 |
| --- | --- | --- |
| 1 | 有库存 `item-A1` | 'item-A1' |
| 4 | 有库存 `item-B4` | 'item-B4' |
| 5 | 有库存 `item-C5` | 'item-C5' |

### 原增量 `store.increment-01`（`data/GSB1109-PERSONAL-59346/fixtures/increment-store-01.node.v8.bin`）
- 引用：原增量 store.increment-01（fixtures/increment-store-01.node.v8.bin）
- sha256 `1b3f3f8c58f40362…`；解码长度 `6`；显式写入下标 `[4, 5]`；洞下标（本次没写）`[0, 1, 2, 3]`。

| 货架下标 | 解码语义 | 原始表示 |
| --- | --- | --- |
| 4 | 已查空(null) | None |
| 5 | 已撤回(undefined) | JSUndefined |

普通数组属性（只附在原件对象上，不占货架）：

| 属性键 | 解码值 | 处置 |
| --- | --- | --- |
| 01 | 'named-property-01' | 保留为 `JSArray.properties` 命名属性，不计入任何下标货架 |

## 2. 终端原记与交接约束

| 事件 | 类型 | 所属终端 | 记录/引用 |
| --- | --- | --- | --- |
| admin.length-shrink-6-to-3 | 整张长度声明 | admin | 管理员长度声明 #1：整张长度 6 -> 3；变短时移去范围外（下标 >= 3）的旧格；格 4、5 的旧值因此被移走。 |
| admin.length-expand-3-to-6 | 整张长度声明 | admin | 管理员长度声明 #2：整张长度 3 -> 6（扩回不恢复）；扩回只把启用长度恢复为 6，缩短时移去的格不恢复，下标 3、4、5 为洞。 |
| store.increment-01 | 原子增量 | store | 原增量 store.increment-01（fixtures/increment-store-01.node.v8.bin）；整份增量同时生效：格 1 留洞=本次没写；格 4 显式 null=已检查无库存；格 5 显式 undefined=撤销；携带普通数组属性 "01"=named-property-01，仅附在原件对象上，不占格 1。 |

各终端各自的发生顺序（原记，构成同终端链约束）：

- 管理员终端（`admin`）：`admin.length-shrink-6-to-3` → `admin.length-expand-3-to-6`
- 另一台终端（`store`）：`store.increment-01`

本情景的交接记录没有钉住增量 `store.increment-01` 与两条管理员长度声明之间的跨终端先后；可枚举的合法顺序必须覆盖两种位置。

追加确认记录（叠加后生效的约束）：

| 先 | 后 | 来源/说明 |
| --- | --- | --- |
| admin.length-expand-3-to-6 | store.increment-01 | 确认记录（事后拿到的一条确认）；确认这份增量在扩回后才生效；叠加后格 4、格 5 同时确认。 |

生效规则：整份增量同时生效，其全部格共享同一顺序位置；若增量落地时某写入下标不在当前启用长度 `[0, length)` 内，则该次落地不成立，对应交错顺序判为非法。

## 3. 指定原格范围在全部合法顺序下的结果（确认前）

查询范围：原格 `[0, 6)`（半开区间，即格 0..5）；记录变体：`base`；合法顺序 2 套，被规则排除 1 套。

| 压缩货架段 | 长度 | 全部合法顺序下成立的结果 |
| --- | --- | --- |
| 格0 | 1 | 确定（所有合法顺序一致） | 无值(洞/移去) |
| 格1 | 1 | 确定（所有合法顺序一致） | 有库存 `item-A1` |
| 格2..3（2 个货架） | 2 | 确定（所有合法顺序一致） | 无值(洞/移去) |
| 格4 | 1 | 不确定（存在多套合法顺序） | 增量 store.increment-01 在缩短声明 admin.length-shrink-6-to-3（长度 6→3）之前生效 → 无值(洞/移去)；增量 store.increment-01 在扩回声明 admin.length-expand-3-to-6（长度 3→6，不恢复）之后生效 → 已查空(null) |
| 格5 | 1 | 不确定（存在多套合法顺序） | 增量 store.increment-01 在缩短声明 admin.length-shrink-6-to-3（长度 6→3）之前生效 → 无值(洞/移去)；增量 store.increment-01 在扩回声明 admin.length-expand-3-to-6（长度 3→6，不恢复）之后生效 → 已撤回(undefined) |

结论：格4, 格5 不能在现有记录下唯一确定；其每种可能都对应一套真实顺序，见下节两套顺序复核；拿到“增量在扩回后才生效”的确认后可同时确认。

## 4. 不确定范围的两套真实顺序复核

对基础记录（不含追加确认）枚举全部线性扩展，并逐套用 `v8serialize` 解码出的同一份原增量重放；下列两套即仅有的合法顺序（按题面叙述次序排列：缩短前先发、扩回后生效）。每一步都注明具体长度声明与原增量。

### 顺序1：增量 store.increment-01 在缩短声明 admin.length-shrink-6-to-3（长度 6→3）之前生效

事件链：`store.increment-01` → `admin.length-shrink-6-to-3` → `admin.length-expand-3-to-6`

| 步骤事件 | 动作 | 长度变化 | 账本变化/说明 |
| --- | --- | --- | --- |
| snapshot.original | snapshot | 0 → 6 | 原长度 6；格 1、4、5 有值（item-A1 / item-B4 / item-C5），格 0、2、3 为真洞。 |
| store.increment-01 | increment_apply | 6 → 6 | 整份增量同时生效：显式写入 [4, 5]；洞格（本次没写）[0, 1, 2, 3]；命名属性不占货架。 |
| admin.length-shrink-6-to-3 | length_shrink | 6 → 3 | 长度声明 6 -> 3；移去范围外旧格 ['格4..5']；之后扩回也不恢复。 |
| admin.length-expand-3-to-6 | length_expand | 3 → 6 | 长度声明 3 -> 6；新启用格均为洞，缩短时移去的旧格不恢复。 |

该顺序最终账本（压缩区间，不逐格铺满空槽）：

| 货架段 | 状态 |
| --- | --- |
| 格0 | 无值(洞/移去) |
| 格1 | 有库存 `item-A1` |
| 格2..5 | 无值(洞/移去) |

### 顺序2：增量 store.increment-01 在扩回声明 admin.length-expand-3-to-6（长度 3→6，不恢复）之后生效

事件链：`admin.length-shrink-6-to-3` → `admin.length-expand-3-to-6` → `store.increment-01`

| 步骤事件 | 动作 | 长度变化 | 账本变化/说明 |
| --- | --- | --- | --- |
| snapshot.original | snapshot | 0 → 6 | 原长度 6；格 1、4、5 有值（item-A1 / item-B4 / item-C5），格 0、2、3 为真洞。 |
| admin.length-shrink-6-to-3 | length_shrink | 6 → 3 | 长度声明 6 -> 3；移去范围外旧格 ['格4..5']；之后扩回也不恢复。 |
| admin.length-expand-3-to-6 | length_expand | 3 → 6 | 长度声明 3 -> 6；新启用格均为洞，缩短时移去的旧格不恢复。 |
| store.increment-01 | increment_apply | 6 → 6 | 整份增量同时生效：显式写入 [4, 5]；洞格（本次没写）[0, 1, 2, 3]；命名属性不占货架。 |

该顺序最终账本（压缩区间，不逐格铺满空槽）：

| 货架段 | 状态 |
| --- | --- |
| 格0 | 无值(洞/移去) |
| 格1 | 有库存 `item-A1` |
| 格2..3 | 无值(洞/移去) |
| 格4 | 已查空(null) |
| 格5 | 已撤回(undefined) |

复核对照（针对待核两格，状态直接取自上面两套真实重放的最终账本）：

- 顺序1（增量 store.increment-01 在缩短声明 admin.length-shrink-6-to-3（长度 6→3）之前生效）：最终格 4 = 无值(洞/移去)；格 5 = 无值(洞/移去)；格 1 始终为 有库存 `item-A1`。
- 顺序2（增量 store.increment-01 在扩回声明 admin.length-expand-3-to-6（长度 3→6，不恢复）之后生效）：最终格 4 = 已查空(null)；格 5 = 已撤回(undefined)；格 1 始终为 有库存 `item-A1`。
- 顺序 1（增量在缩短前发）中，增量先在长度 6 下原子写入格 4=null、格 5=undefined（格 1 为洞不动原值）；随后长度声明 `admin.length-shrink-6-to-3`（6→3）移去下标 ≥3 的旧格，把格 4 的 null 与格 5 的撤销态一并移走；`admin.length-expand-3-to-6`（3→6，不恢复）后，扩回的格 4、5 都没有值（洞）。
- 顺序 2（增量在扩回后生效）中，先缩短 6→3 移去原格 4、5 的旧值，再扩回 3→6 只得到洞；此时同一份原增量在长度 6 下原子生效，格 4 落为 `null`（已查空），格 5 落为 `undefined`（已撤回）。
- 两种解释不可能拆分同一份增量：格 4 与格 5 共享同一事件位置，不能把格 4 按扩回后、格 5 按缩短前解释；中间交错 `缩短 → 增量 → 扩回` 因增量落地时长度仅 3、格 4/5 未启用而不合法。

## 5. 叠加“扩回后才生效”确认后的全顺序结果

查询范围：原格 `[0, 6)`（半开区间，即格 0..5）；记录变体：`confirmed`；合法顺序 1 套，被规则排除 0 套。

| 压缩货架段 | 长度 | 全部合法顺序下成立的结果 |
| --- | --- | --- |
| 格0 | 1 | 确定（所有合法顺序一致） | 无值(洞/移去) |
| 格1 | 1 | 确定（所有合法顺序一致） | 有库存 `item-A1` |
| 格2..3（2 个货架） | 2 | 确定（所有合法顺序一致） | 无值(洞/移去) |
| 格4 | 1 | 确定（所有合法顺序一致） | 已查空(null) |
| 格5 | 1 | 确定（所有合法顺序一致） | 已撤回(undefined) |

结论：范围 `[0, 6)` 内每一格的状态在全部合法顺序下都一致，可直接入账。

## 6. 确认结论：待核两格同时确认

加入确认记录 `confirm.increment-after-expand`：`admin.length-expand-3-to-6 < store.increment-01`（这份增量在扩回后才生效）。结合管理员终端原记 `shrink < expand`，唯一合法顺序为：

`admin.length-shrink-6-to-3` → `admin.length-expand-3-to-6` → `store.increment-01`

| 货架 | 确认结果 | 依据 |
| --- | --- | --- |
| 格1（下标1） | 有库存 `item-A1` | 增量在格1留洞=本次没写；缩短到3保留下标1；全程原值不变 |
| 格4（下标4） | 已查空(null) | 缩短已移去旧值；扩回后增量原子写入显式 null → 已查空 |
| 格5（下标5） | 已撤回(undefined) | 缩短已移去旧值；扩回后增量原子写入显式 undefined → 已撤回 |
| 格0/2/3 | 无值(洞/移去) | 原件即为洞且无任何写入；缩短到 3 时格2 保留、格3 本就是洞 |

因此拿到该确认后，原来待核的格 4、格 5 同时确认：格 4 = 已查空（`null`），格 5 = 已撤回（显式 `undefined`）。

## 7. 复现方式

```bash
# 解码任一 V8 载荷，查看真正的洞/值与命名属性
.venv/bin/python -m inventory_query decode data/GSB1109-PERSONAL-59346/fixtures/increment-store-01.node.v8.bin

# 按指定原格范围查询（默认读取 manifest 的 query.range）
.venv/bin/python -m inventory_query query --manifest data/GSB1109-PERSONAL-59346/manifest.json --range 0:6

# 叠加确认约束（增量在扩回后才生效）
.venv/bin/python -m inventory_query query --manifest data/GSB1109-PERSONAL-59346/manifest.json --range 0:6 --confirm

# 重新生成全部交付物到 deliverables/v1（已存在则拒绝覆盖，旧版本保留）
.venv/bin/python -m inventory_query run-scenario --version v1
```

## 8. 结论摘要

- 确认前，范围 `[0,6)` 内格 0、1、2、3 的结果对所有合法顺序一致：格 1 保留原库存值 `item-A1`，格 0/2/3 为真洞。
- 格 4 在两套合法顺序下分别为“扩回后无值（洞）”与“已查空 `null`”；格 5 分别为“扩回后无值（洞）”与“已撤回 `undefined`”，均不能唯一确定。
- 中间交错 `缩短 → 增量 → 扩回` 因增量落地时长度仅 3、格 4/5 未启用而不成立。
- 追加确认 `扩回 < 增量` 后，唯一顺序为缩短→扩回→增量，格 4 同时确认已查空、格 5 同时确认已撤回，格 1 仍为原库存。
- 名为 `"01"` 的属性是普通字符串键（前导零使其不是规范数组下标），只附在原件数组的 `properties` 上，不占用格 1。
