# GSB1109-PERSONAL-59507 — 跨档 GraphQL 迁移查询与 Relay 原单分页

本目录在 apischema 快照上交付了一个**仅依赖 Python 标准库**的可运行实现，
完整复述题目中的迁移排查场景；另附基于 apischema + graphql-core 的可选
GraphQL 适配器（`solution.build_graphql_schema`，未安装 `graphql-core` 时自动跳过）。

## 运行

```shell
.venv/bin/python solution.py                 # 跑完整叙事场景并自检，退出码 0/1
.venv/bin/pytest test_migration_relay_59507.py -v
.venv/bin/python test_migration_relay_59507.py   # 无 pytest 也可直接跑
python3 solution.py                          # 系统 Python 3.14 同样通过
```

`python solution.py` 会在脚本目录写出 `scenario_report.json` 与 `result.json`
（同一份结构化报告），stdout 同时打印中文过程、21 项自检与
`JSON_REPORT_BEGIN/END` 包裹的报告。

兼容入口：`main.py`、`answer.py`（运行场景）；`migration_relay.py`、
`migration_query.py`（重新导出 `solution` 的全部公共 API）。

## 题目条款 → 实现位置

- 旧档整数业务键 / 现行档原样文本键：`Archive.decode_token`
  （`"007" -> 7` vs `"007" -> "007"`），`solution.py` 的 `Archive`、`Item`。
- 同一 `Item:007` 按关系自身来源分别落到旧 `7` 与新 `"007"`：
  `MigrationService.resolve_relation` + `_route`；每条边输出
  `route/sourceArchive/key/keyKind` 出处。
- 两边借用同一展示对象：fixture 中旧 `Item(7)` 与新 `Item("007")` 共享同一个
  `DisplayObject("DISP-007")` 实例（测试断言 `is`）。
- 按每条关系确认来源；普通子关系沿原档，仅跨档签字改指定档：
  `Relation.cross_signature`（`CrossArchiveSignature.issue/verify`，HMAC-SHA256，
  绑定 `relation_id` 与目标档/线标）；签名无效或绑定不符抛 `SignedRelationError`。
- 旧断链即使新档有同号仍待核：目标缺失时返回
  `status="pending_verification"`、`migrationNumber=None`，并标注
  `sameTokenPresentInOtherArchive=true`，**不做**跨档兜底；见
  `build_broken_link_world` 与 `test_old_broken_link_with_new_same_number_remains_pending`。
- 只有名录明确合并才共用迁移编号：`MigrationDirectory.declare_merge`；
  未合并的 `old:7` 与 `current:007` 得到 `MIG-OLD-7` / `MIG-CURRENT-007`；
  显式合并 `MIG-0007` 后二者同节点（`build_merged_world`）。
- 同一旧实物只记一个迁移节点：账本以 `ItemRef` 为键幂等建节点
  （`record_physical_item`），R1/R3 两次指向旧 7 只产生一个 `MIG-OLD-7`。
- 旧批次原单三条按 Relay 分页：`MigrationService.page` 返回
  `Connection(edges=[Edge(node,cursor)], pageInfo={hasNextPage,startCursor,endCursor})`；
  游标为签名的自包含 token（`RC1.<b64url canonical payload>.<hmac>`），
  载荷绑定 `batch_id`、`manifest_id`、清单指纹、`next_index` 与钉住的
  `relation_ids`。
- 先领一条并保存继续位置：场景以 `first=1` 取 R1，保存 `pageInfo.endCursor`；
  首页响应携带 `SignedManifest`（对三条原单 id 清单签名）。
- 暂停期间另一别名下新批次先读完、现行档补一条关系：`run_scenario` 中
  `read_all(new_batch, page_size=1, alias=...)` 读完 N1/N2，随后追加 `REL-NEW-03`，
  新鲜读取可见三条；旧会话仍按封存清单分页。
- 带原继续位置回来交第二、第三条且不略第三条：用原游标 `after` 续页返回
  `[REL-OLD-02, REL-OLD-03]`；边按关系保留、**不按目标节点去重**，
  故首尾同节点的 R3 照常返回（`test_resume_with_original_cursor_delivers_second_and_third`）。
- 换 GraphQL 别名不换原单：游标编码不含别名且确定性，`aliasA/aliasB` 首页游标
  完全相同；别名仅回显在 `Connection.alias`。真实 GraphQL 别名等价性见
  `graphql_alias_demo`（需 graphql-core）。
- 拿另一份批次的继续位置要指出不匹配：用新批次游标续旧批次抛
  `CursorBatchMismatch`，消息同时给出 `BATCH-NEW-59507` 与 `BATCH-OLD-59507`；
  篡改游标抛 `InvalidCursor`。
- 日后同一旧实物仍只一个迁移节点、三条原单关系都能找回：
  `MigrationService.recover_relations` 按原顺序返回三条（位置 0/1/2），
  账本节点去重与关系留存是两个独立层次。

## 可选真实 GraphQL 层

`solution.build_graphql_schema(world)` 用 apischema 生成包含
`migrationBatch(batchId, first, after)` 的 schema（默认 camelCase 别名），
`execute_graphql(document, variables)` 走 `graphql.graphql_sync`；
`graphql_alias_demo` 在真实 GraphQL 上验证双别名同序同游标、跨批游标报错、
原游标续出 R2/R3。当前 agent 虚拟环境未安装 `graphql-core`（离线无法安装），
这两项测试在本环境自动 skip；核心 Relay 语义由纯 Python 引擎与 24 项测试覆盖。
