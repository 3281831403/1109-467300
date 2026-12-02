# CKAN 批次下架安全清单与核对依据

任务编号：GSB1109-PERSONAL-59358
适用批次：批准下架包 `a`、`b`（样例代号；执行时替换为审批单上的真实包 ID `<A_ID>`、`<B_ID>`），保留包 `c`
涉及对象：共享资源 `R`、组织 `X`、保留组织 `Y`（`c` 所属/关联）、词表 `V` 及其标签 `t_a`（a 使用）、`t_b`（b 使用）、疑似孤儿资源 `S`

> 本清单只做计划与核对依据，不包含对 CKAN 的实际写操作。代码依据来自本工作区的 ckanapi 4.11 源码；删除链路已用真实 `delete_things`/`delete_things_worker` 代码配合假 CKAN 跑通验证（沙箱禁止绑定端口，故未起真实 HTTP 服务）。

---

## 1. 现有 `ckanapi delete datasets` 的实际输入与返回

### 1.1 本批次的两条输入（等价写法，二选一）

写法一：审批 ID 直接作为位置参数（两条输入 = 两个参数）

```bash
ckanapi delete datasets <A_ID> <B_ID> \
  -r https://<CKAN_HOST> -a <APIKEY> -p 1 \
  -l delete-a-b.log
```

写法二：团队现行的 ID 清单文件（JSONL，每行一个带 `id` 的对象）

`delist-input.jsonl`（恰好两行，ID 用 CKAN 包 ID，不用显示名）：

```json
{"id": "<A_ID>"}
{"id": "<B_ID>"}
```

执行：

```bash
ckanapi delete datasets -I delist-input.jsonl \
  -r https://<CKAN_HOST> -a <APIKEY> -p 1 \
  -l delete-a-b.log
```

输入解析对多种格式都宽容（`ckanapi/cli/delete.py:114` `extract_ids_or_names`）：带 `id`/`name` 的 JSON 对象、`package_search` 的 `results[].id`、JSON 字符串、字符串 ID 列表、纯文本一行一个 ID 均可；但父进程最终只把每个提取出的 ID 重编码为 JSON 标量行交给 worker（`ckanapi/cli/delete.py:63`、`ckanapi/cli/delete.py:77`）。

### 1.2 每个输入实际发出的 CKAN 调用

worker 对每行只做一次动作调用（`ckanapi/cli/delete.py:177`、`ckanapi/cli/delete.py:206`）：

| 输入行 | 实际 HTTP 调用 | 请求体 |
|---|---|---|
| 第 1 条 `{"id":"<A_ID>"}` | `POST /api/action/package_delete` | `{"id": "<A_ID>"}` |
| 第 2 条 `{"id":"<B_ID>"}` | `POST /api/action/package_delete` | `{"id": "<B_ID>"}` |

没有任何级联参数：该命令不会调用 `resource_delete`、`organization_delete`、`vocabulary_delete` 或 `tag_delete`。

### 1.3 返回/日志长什么样（核对依据）

worker 成功时**不使用服务端返回体**，直接把输入的 ID 作为响应回传（`ckanapi/cli/delete.py:213` `reply(None, name)`）。worker 标准输出每行一个三元组：

```json
["2026-12-03T10:00:00.123456", null, "<A_ID>"]
```

- 成功：`[时间戳, null, "<ID>"]`；父进程进度行形如 `1 [1] --- None "<A_ID>"`、`2 [2] 0.00s None "<B_ID>"`（`ckanapi/cli/delete.py:92`）。
- 加 `--log delete-a-b.log` 后，日志每行是四元组 `[时间戳, 完成序号, error, response]`（`ckanapi/cli/delete.py:100`），本批次成功应为：

```json
["2026-12-03T10:00:00.123456", 1, null, "<A_ID>"]
["2026-12-03T10:00:00.123789", 2, null, "<B_ID>"]
```

- 授权失败：`["<ts>", "NotAuthorized", "<错误消息>"]`（`ckanapi/cli/delete.py:208`；HTTP `Authorization Error` 的映射见 `ckanapi/common.py:139`）。
- 目标不存在：`["<ts>", "NotFound", "<ID>"]`（`ckanapi/cli/delete.py:210`；映射见 `ckanapi/common.py:137`）。
- 注意：逐条业务错误不会改变父进程退出码；必须逐条读日志的 `error` 列。未被 worker 捕获的异常（如 `ValidationError`）会使 worker 子进程 traceback 退出、父进程拿到空结果并返回 1（`ckanapi/cli/delete.py:85`）。

### 1.4 服务端语义边界（计划前提）

标准 CKAN 的 `package_delete` 是**软删除**：包 `state` 置为 `deleted`，默认活跃视图（`package_list`/`package_search`/普通 `package_show`）不再返回它；包行、`resources` 记录、包-标签关联、`owner_org` 均保留。物理清除属于管理员的 `package_purge`，存储文件/旧目录清理另需流程——都不在本命令内。本工作区只有 ckanapi 源码（venv 未装 CKAN 服务端、无网络），这一点需在目标实例上用只读回应复核（见第 5 节）。

**对批次能力的判定**：这个批次能做、且只能做的动作，是对批准清单上两个 ID 的两次 `package_delete`；返回日志只能证明每个 ID 的删除调用成功或报错，不能证明资源/组织/词表的后续状态。下游对象的去留必须靠删除前后的只读 CKAN 回应另行核对。

---

## 2. 引用关系与处置判定（样例图）

```
包 a（待退）── org X            包 b（待退）── org X
  │  └─ resource R（共享）        │  └─ resource R（共享）
  │  └─ tag t_a ∈ vocabulary V    │  └─ tag t_b ∈ vocabulary V
  │
包 c（保留）── resource R（与 a 共用）
  └─ 关联保留组织 Y ── Y 的保留资料使用 V 的标签（间接引用 V）

资源 S：无保留包引用；仅在一份清退前组织导出里出现同名（名字相同 ≠ 引用证据）
```

| 对象 | 本 delete 批次是否触碰 | a、b 下架后的状态 | 处置结论 | 依据强度 |
|---|---|---|---|---|
| 包 `a`、`b` | 是，各一次 `package_delete` | 软删除，退出活跃查询 | 本批次唯一执行对象；逐条核日志 | 确有依据（审批 ID + 代码路径 + 本地实测） |
| 资源 `R` | 否 | 保留包 `c` 仍以**资源 ID** 引用 `R`；`c` 的 `package_show.resources` 仍含 `R`，下载入口（经 c 的资源下载路径/`url`）仍可用 | **保留，仍可从 c 下载**；不得随旧目录清退 | 题设规则 + 删前/删后 `package_show c` 的 ID 级证据 |
| 词表 `V` 及标签 `t_a`、`t_b` | 否 | 保留组织 `Y` 的活跃资料仍引用 `V` 中标签；`vocabulary_show V` 与标签查询仍可返回 | **V 保留、仍可查询，不提请词表清退**；`t_a/t_b` 是否在 a/b 之外仍被使用登记为待核 | 题设 + 需把“间接采用”落成 ID 链（见第 5 节） |
| 组织 `X` | 否（`delete datasets` 不调 `organization_delete`） | 样例中 `X` 仅被 a、b 接入；去掉两个待退包后无保留项引用 | **可向管理员提请单独清退的组织对象**；正式提请前以删后 `organization_show` 复核活跃成员为 0 | 结构上确有依据；“当前确无其他成员”尚未确认 |
| 资源 `S`（无名资源） | 否 | 无保留包引用时，a/b 软删后它不再被任何活跃包引用；但组织导出里只有同名字符串 | **暂不处置，列为待核候选**；ID 级补查确认孤儿身份后，才可提请管理员清理资源记录与文件 | 尚未确认（同名不是证据） |
| 组织 `Y` | 否 | 保留且持续引用 `V` | 不动 | 确有依据（题设） |

CKAN 数据模型备注：标准 CKAN 中一条 Resource 记录只属于一个 `package_id`。业务上“多包共用同一下载资源”通常表现为多份资源记录指向同一文件/URL，或团队台账中的规范资源 `R`。因此“共用”的核对必须落在资源 ID（或 ID + 存储路径）上，不能只比 `name`/URL 字符串。

---

## 3. 仍可查询的资源与词表（核对命令）

以下命令均用与批次相同的站点和凭据（只读动作，不会改动数据）：

```bash
# R：确认保留包 c 的资源列表里仍有 R_ID，且 url/下载链接有效
ckanapi action package_show id=<C_ID> -r https://<CKAN_HOST> -a <APIKEY> -j
ckanapi action resource_show id=<R_ID> -r https://<CKAN_HOST> -a <APIKEY> -j

# V：词表及其标签名册仍可查询
ckanapi action vocabulary_show id=<V_ID> -r https://<CKAN_HOST> -a <APIKEY> -j
ckanapi action tag_show id=<T_A_ID> -r https://<CKAN_HOST> -a <APIKEY> -j
ckanapi action tag_show id=<T_B_ID> -r https://<CKAN_HOST> -a <APIKEY> -j

# V 的保留引用落点：按标签名搜活跃包，或全量活跃包导出后扫 tags[].vocabulary_id
ckanapi action package_search fq=tags:<TAG_NAME_OF_V> -r https://<CKAN_HOST> -a <APIKEY> -j
```

预期判定：

- `package_show c` 的 `resources[].id` 包含 `R_ID` → `R` 可查询、可经 c 下载，结论成立。
- `vocabulary_show V` 返回标签列表，且 `Y` 名下活跃包（或 `package_search fq=organization:<Y>` 命中的包）的 `tags[].vocabulary_id == <V_ID>` → `V` 仍有保留引用，结论成立。
- a、b 删除后读回：默认 `package_list`/`package_search` 不含 `<A_ID>/<B_ID>`；以执行账号 `package_show id=<A_ID>` 预期得到 `NotFound`/`NotAuthorized` 类回应（ckanapi README 将“访问已删除项”归入 `NotAuthorized`）。

---

## 4. 可向管理员提请清退的具体对象（申请单）

### 4.1 组织 `X` —— 可起草提请（附删后复核条件）

- 对象：organization，标识 `X_ID`（以两份包导出中 `organization.id` 一致为准；名称 `X` 仅作展示）。
- 提请动作：管理员执行 `organization_delete`（对应 ckanapi：`ckanapi delete organizations <X_ID>`）或管理后台删除；该动作同样是软删除，不级联删除包。
- 附证材料：
  1. 审批下架单含 `<A_ID>`、`<B_ID>`；删批日志两行 `error=null`。
  2. 删后补查 `ckanapi action organization_show id=<X_ID> include_datasets:true -j`：返回的 `packages` 中没有 `state=active` 的保留包（a、b 已软删，默认不计活跃）。
  3. 顺带用 `include_users:true` 检查组织成员账号、logo/上传附件是否需要单独处置。
- 放行条件：第 2 条确认活跃保留成员为 0；若仍有 c 之外的保留包挂在 X，撤回提请并重新分级。

### 4.2 资源 `S` —— 仅在 ID 级补查确认后提请

- 对象：resource，标识 `S_ID`（不是导出里看到的资源名字符串）；申请单写明 `name`、`url`、`format`、所属包历史、存储位置（来自包含它的包的 `resources[]` 与 `resource_show`）。
- 提请动作：管理员按 CKAN 资源删除/存储清理流程处理（`resource_delete` 及服务器上对应文件/旧目录）；若目标是物理清除旧目录，需与 `package_purge`、存储目录删除、备份顺序一起由管理员安排。
- 放行条件：所有**保留包**（至少 c 与 Y 下全部活跃包）的 `package_show.resources[].id` 扫描均不含 `S_ID`；并且能解释组织导出中那个同名条目为何不构成引用（同名不同 ID，或只是导出快照里的名称字段）。
- 反证原则：组织导出里“能看到这份资源的名字”只证明某个文本字段出现过该名字；名字相同不提供引用证据。引用证据必须是响应中的 ID 关联（`resources[].id`、`tags[].vocabulary_id`、`organization.id`/`packages[].id`）。

### 4.3 明确不提请清退的对象

- 资源 `R`：保留包 c 仍引用，继续从 c 下载。
- 词表 `V`：保留组织 Y 的资料仍引用；`t_a`、`t_b` 随 a/b 退出活跃标签关联，但词表整体保留。可把两个标签 ID 作为“可能失去活跃引用的标签”附注给管理员，由其用 `tag_show`/标签搜索研判是否单独 `tag_delete`；这不属于本批次，也不阻塞下架。
- 组织 `Y` 及其资料：保留对象，不动。

---

## 5. 记录缺关联列时的补查对照（补哪种 CKAN 回应）

随附导出若被整理成扁平表/CSV，缺少关联 ID 列（只有组织名、标签名、资源名），一律用下列动作的**完整回应**补证，禁止用名字 join 下结论：

| 缺失的关联列 | 补查的 CKAN 回应 | 关键字段与判定 |
|---|---|---|
| 包→组织（无 `organization.id`/`owner_org`） | `package_show id=<包ID>`；反向 `organization_show id=<X_ID> include_datasets:true` | 包回应的 `organization.id`；组织回应的 `packages[].id` 即权威成员清单 |
| 包→资源/关联文件（无资源 ID，只有文件名） | `package_show id=<包ID>`（等价于 `ckanapi dump datasets <ID>` 的 JSONL）；对疑似资源再 `resource_show id=<S_ID>` | `resources[].id` 是引用键；`name/url` 仅作辅助；用 ID 判定 R/S 的真实引用方 |
| 标签→词表（无 `vocabulary_id`/词表列） | `package_show id=<包ID>` 看 `tags[]`；`vocabulary_show id=<V_ID>`；`tag_show id=<tagID>`；`package_search fq=tags:<标签名>` | 标签对象的 `vocabulary_id == <V_ID>` 才属于 V；`null` 为自由标签；词表回应的 `tags[]` 给名册 |
| 组织是否还有保留项 | `organization_show id=<X_ID> include_datasets:true`（必要时 `include_users:true`） | 统计 `packages` 中活跃保留包；注意 ckanapi 的 `dump organizations` 固定传 `include_datasets:false`（`ckanapi/cli/dump.py:190`），所以**随附的组织导出本身不含包清单**，必须显式补这个参数 |
| 删除是否生效/当前状态 | 删批 `--log` 日志 + `package_list`（默认活跃）+ `package_show id=<A/B_ID>` | 日志 `error=null` 为调用成功；活跃列表不含 A/B；show 回 NotFound/NotAuthorized 或管理员视角 `state=deleted` 为软删佐证 |
| 词表保留引用是否成立 | `vocabulary_show id=<V_ID>` + 对 V 内标签逐一 `package_search fq=tags:<name>`，或全量活跃包导出扫描 `tags[].vocabulary_id` | 任一活跃保留包命中即满足“仍有保留项引用”，V 不得清退 |

命令示例（`KEY:JSON` 会按 JSON 布尔传参，见 `ckanapi/cli/action.py:33`）：

```bash
ckanapi action organization_show id=X include_datasets:true -r <URL> -a <KEY> -j
ckanapi action package_show id=c -r <URL> -a <KEY> -j > package-c.before.json
ckanapi action vocabulary_show id=V -r <URL> -a <KEY> -j
```

---

## 6. 建议执行顺序（计划）

1. **固化输入**：审批单两个包 ID 落为 `delist-input.jsonl` 两行；与审批记录核对条数=2、ID 形态正确（UUID/ slug，而非显示名）。
2. **删前取证（只读）**：对 a、b、c 各存一份 `package_show` 完整回应；对 X、Y 存 `organization_show(include_datasets:true)`；对 V 存 `vocabulary_show`；对 R、S 存 `resource_show`。整理“ID↔ID”引用证据表。
3. **执行批次**：`ckanapi delete datasets -I delist-input.jsonl -r <URL> -a <KEY> -p 1 -l delete-a-b.log`（单进程顺序执行，便于逐条核对）。
4. **逐条验收日志**：两条记录 `error` 均为 `null`；若出现 `NotAuthorized`/`NotFound`，按日志里的 ID 和消息处理（换有权限账号或订正 ID），不盲目重跑整批。
5. **删后复核**：a/b 不在活跃列表；c 的 `package_show` 仍含 R 且下载可访问；V 可查且 Y 资料仍引用；X 活跃成员为 0；S 在保留包中无资源 ID 引用。
6. **分流提请**：向管理员提交 X 的组织清退申请（附 4.1 材料）；S 在补查确认后提交资源/文件清理申请（附 4.2 材料）；R、V、Y 标注“保留”并在旧目录清理范围中排除。
7. **旧目录/存储清理**：物理文件与目录删除放在管理员动作、备份与 purge 流程之后；本 ckanapi 批次不产生任何物理删除。

---

## 7. 确有依据 vs 尚未确认（决定分档）

### 7.1 确有依据，可直接据此计划

- 本批次的写动作集合**恰好**是两条 `package_delete`：输入为批准的 `<A_ID>`、`<B_ID>`；载荷 `{"id": ...}`；成功日志回显该 ID、`error=null`。已用仓库真实代码在本地跑通父进程→worker 协议验证。
- `delete datasets` 不包含任何资源/组织/词表/标签动作，不存在隐式级联删除。
- `R` 仍被保留包 c 引用 → 按既定规则仍可从 c 查询和下载；删除 a/b 不影响 c 上的 R 入口。
- `V` 仍被保留组织 Y 的资料引用 → 不满足“去掉待退包后无保留项引用”的词表清退条件，V 及其标签保持可查。
- `X` 在样例关系中只承接 a、b，是唯一符合“去待退包后无保留项”结构的组织，可进入管理员清退提请流程。
- 同名资源条目（S 的名字出现在组织导出）不构成引用证据；引用以 CKAN 回应中的 ID 关联为准。

### 7.2 尚未确认，必须补查后才能落地的决定

- `S` 的真实身份与引用方：需用 `package_show`/`resource_show` 的资源 ID 扫描全部保留包；确认前不得列入清理/清退对象。
- `X` 在真实站点是否除 a、b 外还有活跃包、成员用户或附件：以删后 `organization_show include_datasets:true` 为准（随附组织导出由 `dump organizations` 生成时不带数据集清单）。
- `V` 的保留引用具体链到 Y 的哪些包、哪些标签 ID：把“间接采用”落成 `tags[].vocabulary_id` 证据。
- 两条删除在目标站点的真实结果：以执行时 `delete-a-b.log` 为准；本环境无法联调目标 CKAN。
- 目标站点 CKAN 版本与服务端语义（软删、`organization_delete`/`vocabulary_delete`/`resource_delete`/`package_purge` 的权限与级联、存储文件回收行为）：用第 5 节只读回应和管理员确认；本工作区未包含 CKAN 服务端源码。
