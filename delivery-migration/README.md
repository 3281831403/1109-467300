# 交割列换单位迁移单（可拆 2 次发布 · 最小过渡件安排）

- 题号：GSB1109-PERSONAL-62772
- 范围 schema：`settle`（两轮都只改这一个 schema；角色为集群级固定身份，预先存在，不占发布轮次）
- 迁移对象：交割已签数量列由**旧单位「手」**（`signed_qty_lots`，1 手 = 100 股）换到**新单位「股」**（`signed_qty_shares`）
- 硬不变量：**每一轮提交后，旧班读角色 `rd_old` 都能继续查到已签数量（旧接口列名 `signed_qty`）**；新班 `rd_new` 启用时只拿到自己的列名与列级权限；**旧接口只在最后一轮撤除**。
- 结论先行：**批准过渡件最少 1 个（`settle.v_delivery_signed_qty_transition`，由临时旧名视图 RENAME 原地转正）；实际提交最少 2 次（发布一过渡并启用新端，发布二撤旧）。** 该安排已在真实 PostgreSQL 16.2 上用同范围两角色 + 一个默认权限 + 待刷新 MV 的小例全量实测，26/26 断言通过，两端每个查询的真实取数见 [`DELIVERY_NOTE.md`](./DELIVERY_NOTE.md)。

---

## 1. 输入与对象台账（题面给定项如何落位）

| 题面输入 | 本单落位 |
|---|---|
| migra 旧新目录差异 | 旧目录 [`catalog/old/`](./catalog/old)（第一版现状，可直接装载）；新目录 [`catalog/new/01_new_transition_catalog.sql`](./catalog/new/01_new_transition_catalog.sql)（审批过渡目标）；按 migra 3.0 顺序/方言整理的差异 [`migra/migra_old_to_new.diff.sql`](./migra/migra_old_to_new.diff.sql)；安全闸实测 [`migra/migra_safety_check.txt`](./migra/migra_safety_check.txt) |
| 审批过的过渡视图 | 唯一批准件 `settle.v_delivery_signed_qty_transition`（双列：旧名 `signed_qty`/手 + 新名 `signed_qty_shares`/股）。不按读端各建一个视图 |
| 各轮可改的 schema | 仅 `settle`。R1、R2 的全部 DDL/DCL 都限定在 `settle`；角色与默认权限是 `settle` 内/属主级既有配置 |
| 两班固定读角色 | `rd_old`（旧班：现网旧单位报表，含“晚一班切换”的报表群）、`rd_new`（新班：新单位报表）。两角色**同范围**：`USAGE ON SCHEMA settle`，无基表直接授权 |
| 小表 | `settle.delivery_order`（示例 3 行；生产替换为真实交割明细表，脚本不变） |
| 第一版老依赖 | 旧单位 MV `settle.mv_signed_qty_old_unit`（`WITH NO DATA` 示例）依赖普通视图 `settle.v_signed_qty__old_unit_tmp` |
| 写在临时旧名称上的授予 | `GRANT SELECT ON settle.v_signed_qty__old_unit_tmp TO rd_old`（整视图，ACL 挂对象 OID） |
| 一个默认权限 | `ALTER DEFAULT PRIVILEGES FOR ROLE settle_owner IN SCHEMA settle GRANT SELECT ON TABLES TO rd_old;` |

种子数据与预期数值（因子 100）：

| id | 合约 | 旧 `signed_qty`（手） | 新 `signed_qty_shares`（股） |
|---|---|---:|---:|
| 1 | IF2512 | 12.0000 | 1200.0000 |
| 2 | IF2512 | 7.5000 | 750.0000 |
| 3 | IC2512 | 3.0000 | 300.0000 |

旧单位 MV 刷新后按合约聚合：`IF2512 = 19.5000 手 / 2 行`，`IC2512 = 3.0000 手 / 1 行`。

## 2. 为什么不能照跑 migra 原始差异（起点差异的解读）

`migra --with-privileges --schema settle old new` 按“schema + 对象名”键控，**不识别视图改名**：旧临时名视图与新审批名视图在差异里是 `DROP VIEW` + `CREATE VIEW`，旧 MV 因定义文本引用旧视图名被判 modified 而 drop+recreate，权限段再生成新视图上的 GRANT。该原始序列有两处实测断链（证据见 `DELIVERY_NOTE.md` §2）：

1. **老依赖堵 DROP**：`DROP VIEW settle.v_signed_qty__old_unit_tmp` 实测报
   `cannot drop view ... because other objects depend on it`（依赖者即旧 MV）；`CASCADE` 会连带删掉旧端在用的 MV。日志 `example/logs/06_诊断_朴素DROP被依赖阻止.log`。
2. **权限随旧 OID 消亡**：写在临时旧名上的 `rd_old` GRANT 属于被删视图的 ACL；DROP+CREATE 后新视图是新 OID、新 ACL，旧端不会自动获得受批路径，除非在同轮显式重授——而这正是本单要用 RENAME 一步保下的东西。

此外 migra 是 schema 差异工具：不生成新列回填、不 REFRESH MV、不管 `ALTER DEFAULT PRIVILEGES` 对“重建视图”的自动授权。本迁移单在两轮脚本里补齐。migra 自身的安全闸也会把含 DROP 的原始差异判为 `UnsafeMigrationException`（CLI 退出 3，需 `--unsafe`）；R1 脚本无 DROP（安全），R2 的 DROP 是最后撤旧轮的有序编排。

## 3. 最小性论证（为什么是 1 个过渡件、2 次提交）

- **过渡件下界 = 1**：两套列名必须在某个审批过的过渡契约里同时存在，才能让旧报表不改 SQL、新报表用新列名；题面已给定审批过渡视图，复用它即可。若为两班各建一个视图则过渡件变 2，且要维护两份定义/授权。本单把既有临时旧名视图 **RENAME 成唯一审批视图并原地扩列**，过渡件计数为 1，且不新增视图 OID。
- **提交次数下界 = 2**：
  - 至少 1 次提交完成“加新列+回填+过渡视图+启用 `rd_new`+刷新 MV”，且该提交后的状态必须让 `rd_old` 照常查旧列（发布一）。
  - “旧接口最后才准撤”要求撤旧发生在**另一个更晚的提交**；若把撤旧并进发布一，发布一提交后旧端立即失去 `signed_qty`/旧 MV，直接违反“各轮提交后旧读者继续能查”。故 ≥2。
  - 本单恰好 2 次。同轮内允许任意多个中间动作且提交前对读班不可见（PostgreSQL 事务性 DDL），所以“改名→扩视图→收口授权→刷新”全部并入 R1 一个事务；班次切换是报表侧配置动作，发生在两次 DB 发布之间的运维窗口，不额外产生 DB 提交。

## 4. 发布一（Round 1）：双单位过渡并启用新读端

脚本：[`rounds/round1_transition_enable_new_reader.sql`](./rounds/round1_transition_enable_new_reader.sql)（以 `settle_owner` 执行，单事务）。

**执行前检查**

- 备份/快照 `settle` schema；确认 `rd_old`、`rd_new`、`settle_owner` 与 `USAGE ON SCHEMA settle` 已就绪（角色由 [`catalog/old/00_roles_and_schema.sql`](./catalog/old/00_roles_and_schema.sql) 的环境基线提供，生产由 DBA 固定）。
- 确认换算因子（示例 100）与业务一致；大表回填建议在低峰，`ADD COLUMN ... numeric` 无默认值在 PG11+ 仅元数据，`UPDATE` 回填按批提交或在事务内完成（示例小表单事务）。

**事务内动作顺序（顺序本身就是正确性的一部分）**

1. `ALTER TABLE settle.delivery_order ADD COLUMN signed_qty_shares numeric(18,4);`
2. `UPDATE ... SET signed_qty_shares = signed_qty_lots * 100;`（numeric 精确）
3. `ALTER COLUMN signed_qty_shares SET NOT NULL;` 并补列注释。
4. **`ALTER VIEW settle.v_signed_qty__old_unit_tmp RENAME TO v_delivery_signed_qty_transition;`** —— 核心：OID 不变，旧名上的 `rd_old` GRANT 与 MV→视图依赖同时保留（诊断实测：改名后未重授权，`rd_old` 即读到旧列 12/7.5/3，见 `DELIVERY_NOTE.md` §2a）。
5. `CREATE OR REPLACE VIEW ...`：前三列与旧视图逐字一致（`delivery_id, contract_code, signed_qty`），**仅末尾追加** `signed_qty_shares`（满足 OR REPLACE 只能末尾加列、不改既有列名/类型的限制；MV 依赖的列 attnum 稳定，无需重建 MV）。
6. 权限收口：`REVOKE ALL ... FROM rd_old`（撤掉随改名继承的整视图授权，它会覆盖新追加列）→ `GRANT SELECT (delivery_id, contract_code, signed_qty) ... TO rd_old`。
7. 新端启用：`GRANT SELECT (delivery_id, contract_code, signed_qty_shares) ... TO rd_new;` —— 只含键列与新列；不授旧列、不授 `settled_amount_cny`、不授基表、不授旧 MV。
8. `REFRESH MATERIALIZED VIEW settle.mv_signed_qty_old_unit;`（基线 MV 为 `WITH NO DATA`/或生产中可能陈旧；同事务刷新，提交即完整）。
9. `COMMIT`。任一步失败整个事务回滚，不存在半发布状态。

**提交后验收（已在示例中实测，日志见 `example/logs/08`–`15`）**

- `rd_old` 查过渡视图 `signed_qty` → 3 行旧单位值；查 MV → `IF2512=19.5000`、`IC2512=3.0000`。
- `rd_new` 查 `signed_qty_shares` → 1200/750/300；其对旧列、金额列、`SELECT *`、旧 MV 的访问全部 `permission denied`。
- 建议生产把上述探针做成发布后自动校验（`example/probes/p06`–`p15` 可直接改连接角色使用）。

**班次配合**：R1 提交后，先行切换的报表班即可把查询从旧视图名切到审批视图的新列 `signed_qty_shares`（用 `rd_new`）；晚一班报表继续用 `rd_old` + `signed_qty`，不受影响。新角色授权在 R1 已就位，“启用”是权限与列名就绪，报表切换是配置发布，二者解耦。

## 5. 发布二（Round 2）：旧接口撤场（最后一次提交）

脚本：[`rounds/round2_retire_old_interface.sql`](./rounds/round2_retire_old_interface.sql)（以 `settle_owner` 执行，单事务）。

**执行门禁（运维/班次条件，全部满足才允许执行）**

- “晚一班切换”的报表群已全部改查 `signed_qty_shares`，并完成至少一个班的新旧数值对账（示例对账：旧 19.5 手 ↔ 新 1950 股）。
- 所有报表连接串/账号已从 `rd_old` 旧路径迁走；`pg_stat_statements`/审计确认 `rd_old` 近期无对 `signed_qty`、旧 MV 的查询。
- 已做 `settle`  schema 备份或可回滚快照。

**事务内依赖顺序**

1. `DROP MATERIALIZED VIEW IF EXISTS settle.mv_signed_qty_old_unit;`（先删依赖视图的旧聚合件，避免 DROP VIEW 被依赖阻止或被迫 CASCADE）。
2. `DROP VIEW IF EXISTS settle.v_delivery_signed_qty_transition;`（此时无 MV 依赖）。
3. 重建为**仅新单位**视图：`CREATE VIEW ... AS SELECT delivery_id, contract_code, signed_qty_shares FROM settle.delivery_order;`
4. **`REVOKE ALL ON ... FROM rd_old;`（重建后必须执行）**：基线默认权限 `... GRANT SELECT ON TABLES TO rd_old` 对“之后新建的视图”同样生效（实测 `has_table_privilege= t`），第 3 步的新视图会自动给 `rd_old` 落一条整视图 SELECT；此 REVOKE 把它收回。`rd_old` 角色本身作为固定身份与 schema USAGE 保留，但不再有 `settle` 内任何交割对象 SELECT（实测 `18b` 日志）。
5. 新视图是新 OID/新 ACL：按**相同列名**重新 `GRANT SELECT (delivery_id, contract_code, signed_qty_shares) ... TO rd_new;`，新端报表 SQL 零改动（实测 `20` 日志取值与 R1 完全一致）。
6. `ALTER TABLE settle.delivery_order DROP COLUMN signed_qty_lots;`（视图已不引用、MV 已删，无依赖；金额等其他列不动）。
7. `COMMIT`。

**提交后验收（实测日志 `18`–`22`）**：`rd_old` 查旧列 → `column "signed_qty" does not exist`；查新视图现存列 → `permission denied for view`；查旧 MV → `relation ... does not exist`。`rd_new` 仍取 1200/750/300，金额列仍被拒。

**回滚**：R2 为单事务，执行中报错自动回滚；提交后如需回退，用备份恢复 `settle` 或按逆序重建旧 MV/双列视图并恢复旧列（旧列数据若已 DROP 且无备份不可恢复——所以门禁中的备份是硬前提）。

## 6. 权限设计要点（防止误授）

- 新端只走审批过渡视图的**列级 GRANT**，授权清单显式枚举 `(delivery_id, contract_code, signed_qty_shares)`；不使用 `GRANT SELECT ON VIEW`（整视图会覆盖全部列），不授基表、不授金额列、不授旧 MV。
- PostgreSQL 不支持列级 `ALTER DEFAULT PRIVILEGES`（实测报错 `default privileges cannot be set for columns`），所以“新端只看自己的列”只能靠 R1 的显式列授；默认权限只用于 `rd_old` 对未来小表的既有整表读，且 R2 重建视图后必须显式 REVOKE 其自动继承。
- 改名保权的原理：GRANT/ACL 与 `pg_depend` 都按对象 OID；`ALTER ... RENAME` 不改 OID，而 `DROP+CREATE` 会换 OID。这是本单把 migra 的“删除+新建”改写为“原地改名”的根因。

## 7. 若不存在过渡路径：无解点判定（本小例已验证有解；以下为反事实边界）

本安排在题面给定状态下**存在过渡路径且已实测通过**。但若实际环境落入以下任一条件，则最小两轮方案无解，需先补审批/改造：

- **老依赖无解**：旧 MV（或其他对象）依赖临时旧名视图，而审批要求过渡视图必须是全新对象名/新定义、且 R1 内不允许重建或刷新该 MV、又不允许 `CASCADE` 删除旧 MV —— 则 migra 式 `DROP VIEW` 被依赖阻止（实测报错点名 `mv_signed_qty_old_unit`），旧读者的聚合路径在 R1 提交后无法保留。解法只能是先把 MV 改挂到新视图/基表并刷新，或把 MV 纳入同轮显式 DROP+重建（增加动作但不增加提交）。
- **权限无解**：`rd_old` 对旧路径的唯一授权是写在临时旧名上的 GRANT，而迁移采用 DROP+CREATE 且不在同轮重授，或审批新视图定义把旧列改名/移除导致旧报表的 `signed_qty` 无法映射 —— 则 R1 提交后旧端 `permission denied`/`column does not exist`，违反硬不变量。解法是 RENAME 保 OID 或在同事务对审批视图补列级 GRANT。
- **刷新缺口无解（数据完整性）**：旧端读 MV 而 R1 未 REFRESH：`WITH NO DATA` 的 MV 直接报 `has not been populated`（实测 `03` 日志），已填充但陈旧的 MV 会给出过期聚合。必须把 REFRESH 纳入 R1 提交前；生产大 MV 若用 `REFRESH CONCURRENTLY`（需唯一索引、不能在事务块内），则作为 R1 提交后的独立维护动作安排在班次窗口，并在其完成前对旧端保留旧 MV 读路径。

## 8. 复现与验证

**离线一键复现（本环境方式，仅需 Python 标准库 + PostgreSQL 二进制）**

```bash
cd delivery-migration
python3 example/verify_demo.py            # 自动 initdb 一个演示集群并跑完全部 26 个阶段
REINIT=1 python3 example/verify_demo.py   # 删集群重建，得到全新证据日志
PG_BIN=/path/to/pg/bin python3 example/verify_demo.py
```

验证器自动发现 uv 缓存中的 pgserver PG16.2 二进制；沙箱禁止 socket 时使用 `postgres --single`（真实后端、真实 ACL/依赖/事务），每个阶段原始回执写入 `example/logs/`，断言汇总在 `example/logs/verification_summary.json`（本次 **26/26 PASS**）。

**常规有服务器环境（psql + migra）**

```bash
createdb oldcat && psql -d oldcat -f catalog/old/00_roles_and_schema.sql -f catalog/old/01_settle_first_version.sql
createdb newcat && psql -d newcat -f catalog/old/00_roles_and_schema.sql -f catalog/new/01_new_transition_catalog.sql
migra --with-privileges --schema settle "$OLD_DSN" "$NEW_DSN"   # 起点差异，见 migra/migra_old_to_new.diff.sql
psql -d oldprod -v ON_ERROR_STOP=1 -f rounds/round1_transition_enable_new_reader.sql   # 发布一
# 用 example/probes/p06..p15 以 rd_old / rd_new 分别验收
psql -d oldprod -v ON_ERROR_STOP=1 -f rounds/round2_retire_old_interface.sql           # 发布二（门禁后）
# 用 example/probes/p14..p17 验收终态
```

## 9. 交付物清单

- `README.md` —— 本迁移单（发布拆分、顺序、门禁、最小性论证、无解判定）。
- `DELIVERY_NOTE.md` —— 交割记号：两读端在 A/B/C 三版本的真实查询取数台账与原始日志索引。
- `catalog/old/` —— 旧新目录之旧目录（第一版现状，可执行）。
- `catalog/new/01_new_transition_catalog.sql` —— 新目录（审批过渡目标态，已独立装载校验）。
- `migra/migra_old_to_new.diff.sql` —— 从 migra 旧新目录差异整理的原始差异与改写对照。
- `migra/migra_safety_check.txt` —— 用仓库 migra 3.0 实测安全闸与自带单测的回执。
- `rounds/round1_transition_enable_new_reader.sql` —— 发布一脚本（1 事务）。
- `rounds/round2_retire_old_interface.sql` —— 发布二脚本（1 事务，撤旧）。
- `example/verify_demo.py` —— 端到端验证器（26 阶段断言）。
- `example/probes/p01..p19*.sql` —— 两端查询/越权/诊断探针。
- `example/logs/` —— 本次真实运行的全部原始日志与 `results.json`、`verification_summary.json`。
