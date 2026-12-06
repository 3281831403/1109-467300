# 交割记号 · 两个读端的实测取数台账

> 本题的“交割列”：`settle.delivery_order.signed_qty_lots`（已签数量，**旧单位＝手**，1 手 = 100 股）。
> 新单位列：`signed_qty_shares`（**股**），换算 `signed_qty_lots * 100`。
>
> 本台账不是推演，而是在**真实 PostgreSQL 16.2**（`aarch64-apple-darwin23.5.0`，pgserver 0.1.4 自带二进制）上
> 按 `example/verify_demo.py` 逐阶段执行 SQL 的原始回执转录。运行环境沙箱禁止绑定/连接任何 socket
> （AF_UNIX、loopback TCP 均 `Operation not permitted`），故验证器用 `postgres --single` 单用户后端
> （stdin 执行、同一套 ACL/依赖/事务代码路径），以 `SET ROLE rd_old / rd_new` 切换两个固定读角色。
> 结果：**26/26 阶段断言全部 PASS**（`example/logs/verification_summary.json`、`results.json`），
> 每个阶段的完整 stdout/stderr 原始日志在 `example/logs/`。

## 0. 小例拓扑（同范围两角色 + 一个默认权限 + 一份待刷新 MV）

-  schema `settle`，属主 `settle_owner`；两个读角色 `rd_old`（旧班/晚一班切换的报表群）、`rd_new`（新班）
   **同范围**：都只有 `GRANT USAGE ON SCHEMA settle`，对基表无直接授权。
-  小表 `settle.delivery_order` 3 行种子：

| delivery_id | contract_code | signed_qty_lots（旧·手） | signed_qty_shares（新·股，R1 回填） | settled_amount_cny（无关列） |
|---|---|---:|---:|---:|
| 1 | IF2512 | 12.0000 | 1200.0000 | 12,000,000.00 |
| 2 | IF2512 | 7.5000 | 750.0000 | 7,500,000.00 |
| 3 | IC2512 | 3.0000 | 300.0000 | 3,000,000.00 |

-  第一版普通视图（临时旧名）`settle.v_signed_qty__old_unit_tmp`，旧接口列名 `signed_qty = signed_qty_lots`；
   遗留授权 `GRANT SELECT ON ..._old_unit_tmp TO rd_old`（整视图）。
-  旧单位物化视图 `settle.mv_signed_qty_old_unit` 依赖该普通视图，建时 `WITH NO DATA`（必须 REFRESH 才完整），并授 `rd_old` SELECT。
-  一个默认权限：`ALTER DEFAULT PRIVILEGES FOR ROLE settle_owner IN SCHEMA settle GRANT SELECT ON TABLES TO rd_old;`

## 1. 版本 A —— 第一版基线（任何发布提交之前）

| 读端 | 查询 | 后端真实返回 | 日志 |
|---|---|---|---|
| `rd_old` | `SELECT delivery_id, contract_code, signed_qty FROM settle.v_signed_qty__old_unit_tmp ORDER BY 1;` | **3 行可取**：`(1, IF2512, 12.0000)`、`(2, IF2512, 7.5000)`、`(3, IC2512, 3.0000)` | `02_A_旧端查临时旧名视图.log` |
| `rd_old` | `SELECT contract_code, signed_qty_old_lots, delivery_lines FROM settle.mv_signed_qty_old_unit;` | **取不到数据行，直接报错**：`ERROR: materialized view "mv_signed_qty_old_unit" has not been populated` / `HINT: Use the REFRESH MATERIALIZED VIEW command.` | `03_A_旧端查未刷新MV(未填充报错).log` |
| `rd_new` | `SELECT delivery_id, signed_qty_lots FROM settle.delivery_order;` | **被拒**：`ERROR: permission denied for table delivery_order`（新读者尚未启用） | `04_A_新端未启用被拒.log` |

记号解读：基线里旧端的**行级旧列路径完好**（这正是每轮提交后必须保住的底线）；但旧单位 MV 在未刷新时连查询都会失败，
所以“刷新 MV”必须放进发布一的同一事务，不能留到提交之后。

## 2. 两个关键机制的诊断实测（发布前，事务内探测后 ROLLBACK，不改变基线）

**2a. 写在临时旧名称上的授权，改名后是否还在？——在。**
`05_诊断_改名保权(回滚).log`：在一个事务里 `ALTER VIEW ..._old_unit_tmp RENAME TO v_delivery_signed_qty_transition`
并 `CREATE OR REPLACE` 追加新列（此时新列用 `signed_qty_lots*100` 表达式），**不做任何 REVOKE/GRANT**，直接 `SET ROLE rd_old`：

| 探测 | 真实返回 |
|---|---|
| 旧列 `signed_qty`（改名后对象） | `(1, 12.0000)`、`(2, 7.5000)`、`(3, 3.0000)` —— 遗留 GRANT 按对象 OID 随 RENAME 保留 |
| 新列 `signed_qty_shares`（经原“整视图”授权覆盖追加列） | `(1, 1200.0000)`、`(2, 750.0000)`、`(3, 300.0000)` |

随后 `ROLLBACK`，基线临时旧名与原定义恢复（正式发布在阶段 B 用同一 RENAME 动作提交）。

**2b. 照 migra 原始差异直接 DROP 旧视图，有没有过渡路径？——被老依赖堵死。**
`06_诊断_朴素DROP被依赖阻止.log`：以属主身份 `BEGIN; DROP VIEW settle.v_signed_qty__old_unit_tmp;`：

```
ERROR: cannot drop view settle.v_signed_qty__old_unit_tmp because other objects depend on it
HINT:  Use DROP ... CASCADE to drop the dependent objects too.
```

依赖者就是 `settle.mv_signed_qty_old_unit`（按 OID 的 `pg_depend`）。`CASCADE` 会连带删掉旧端正在用的旧单位 MV；
而 migra 把“改名”识别为 DROP 旧视图 + CREATE 新视图，旧名上的 `rd_old` GRANT 也随旧 OID 消失。
**结论：朴素 migra 差异在本场景不是可执行的过渡路径；必须用 RENAME 原地改名（保 ACL、保依赖）。**

**2c. 默认权限向前生效。** `23_诊断_默认权限向前生效.log`：`settle_owner` 新建探针小表 `settle.zz_default_probe`
后，`rd_old` 无需额外授权即可 `SELECT` 到 `(99, 'default-priv-forward-effect')`，随后清理。
另经独立实验确认：`ALTER DEFAULT PRIVILEGES ... GRANT SELECT ON TABLES` **对之后新建的视图同样生效**
（`has_table_privilege('rd_old', 新视图, 'SELECT') = t`），且 **列级默认权限不被支持**
（`ERROR: default privileges cannot be set for columns`）。

## 3. 版本 B —— 发布一（`rounds/round1_transition_enable_new_reader.sql`）提交后

发布一为**单个事务、一次提交**：加新列并回填 → RENAME 临时视图为审批过渡视图 → `CREATE OR REPLACE` 末尾追加新列
→ 旧端授权收口为旧列级 → 新端列级授权 → `REFRESH MV`。脚本日志 `07_发布一_R1_事务.log` **零 ERROR**。

| 读端 | 查询（实际执行） | 后端真实返回 | 结论 / 日志 |
|---|---|---|---|
| `rd_old` | 过渡视图旧接口列 `SELECT delivery_id, contract_code, signed_qty ...` | **3 行**：`(1,IF2512,12.0000)`、`(2,IF2512,7.5000)`、`(3,IC2512,3.0000)` | 旧读者提交后继续查到已签数量（旧单位）✅ `08_...log` |
| `rd_old` | 旧单位 MV 聚合 `... GROUP BY contract_code` | **2 行且完整**：`(IC2512, 3.0000, 1)`、`(IF2512, 19.5000, 2)`（IF 合计 12+7.5=19.5 手） | REFRESH 生效 ✅ `10_...log` |
| `rd_old` | 试探新列 `SELECT signed_qty_shares ...` | **被拒**：`ERROR: permission denied for view v_delivery_signed_qty_transition` | 旧端已收口到旧列，看不到新列 ✅ `09_...log` |
| `rd_new` | 自己的列名 `SELECT delivery_id, contract_code, signed_qty_shares ...` | **3 行**：`(1,IF2512,1200.0000)`、`(2,IF2512,750.0000)`、`(3,IC2512,300.0000)`（股） | 新读者按自有列名取数成功 ✅ `11_...log` |
| `rd_new` | 试探旧列 `SELECT signed_qty ...` | **被拒**：`permission denied for view ...` | 新端拿不到旧单位列 ✅ `12_...log` |
| `rd_new` | 试探无关资料列 `SELECT settled_amount_cny FROM settle.delivery_order` | **被拒**：`permission denied for table delivery_order` | 没有误授金额列/基表 ✅ `13_...log` |
| `rd_new` | `SELECT * FROM 过渡视图` | **被拒**：`permission denied for view ...`（`*` 展开含未授权旧列） | 列级隔离有效 ✅ `14_...log` |
| `rd_new` | 查旧单位 MV | **被拒**：`permission denied for materialized view mv_signed_qty_old_unit` | 新端不碰旧聚合件 ✅ `15_...log` |

R1 后目录核对（`16_目录_ACL_依赖核对(R1后).log`）：基表 5 列（含 `signed_qty_lots` 与 `signed_qty_shares`）；
过渡视图 4 列，顺序为 `delivery_id, contract_code, signed_qty, signed_qty_shares`（旧列 attnum 不变，MV 依赖未断）；
视图 `relacl = {settle_owner=arwdDxt/settle_owner}`（两个读角色的授权都在列级 `pg_attribute.attacl`，故不在整视图 ACL 中）；
MV 的 ACL 仍为 `{...,rd_old=r/settle_owner}`。

## 4. 版本 C —— 发布二（`rounds/round2_retire_old_interface.sql`）提交后（旧接口已撤）

发布二为**单个事务、第 2 次也是最后 1 次提交**：删 MV → 删双列视图 → 重建“仅新单位”视图 →
`REVOKE ... FROM rd_old`（撤掉默认权限给新视图自动落上的整视图授权）→ 按同列名重授 `rd_new` → 删旧基列。
脚本日志 `17_发布二_R2_事务.log` **零 ERROR**（以 `settle_owner` 身份执行，默认权限陷阱在本流程中真实触发并被收口）。

| 读端 | 查询 | 后端真实返回 | 结论 / 日志 |
|---|---|---|---|
| `rd_old` | `SELECT signed_qty FROM 过渡视图`（旧列名） | **旧接口已不存在**：`ERROR: column "signed_qty" does not exist at character 56` | 旧列名随视图重建消失 ✅ `18_...log` |
| `rd_old` | `SELECT delivery_id FROM 过渡视图`（新视图里仍存在的列） | **授权已撤**：`ERROR: permission denied for view v_delivery_signed_qty_transition` | R2 的 REVOKE 挡住默认权限自动授权 ✅ `18b_...log` |
| `rd_old` | `SELECT * FROM settle.mv_signed_qty_old_unit` | **旧 MV 已删**：`ERROR: relation "settle.mv_signed_qty_old_unit" does not exist` | 旧聚合件下线 ✅ `19_...log` |
| `rd_new` | `SELECT delivery_id, contract_code, signed_qty_shares ... ORDER BY 1` | **仍得 3 行**：`(1,IF2512,1200.0000)`、`(2,IF2512,750.0000)`、`(3,IC2512,300.0000)` | 视图重建+重授后新端报表 SQL 零改动 ✅ `20_...log` |
| `rd_new` | 再试金额列 | 仍 `permission denied for table delivery_order` | 最小授权不变 ✅ `21_...log` |

终态目录（`22_C_目录终态核对.log`）：基表列 = `delivery_id, contract_code, settled_amount_cny, signed_qty_shares`
（旧列 `signed_qty_lots` 已删）；过渡视图列 = `delivery_id, contract_code, signed_qty_shares`（仅新接口）；
`settle` 内仅剩基表 `delivery_order`（relkind `r`）与视图 `v_delivery_signed_qty_transition`（relkind `v`，属主 `settle_owner`）。

## 5. 新目录规格独立校验

`catalog/new/01_new_transition_catalog.sql` 在第二个全新集群独立装载（`90_target_roles.log`、`91_target_catalog.log` 无 ERROR），
并以超级用户查询审批过渡视图（`92_target_query.log`）返回双列齐全的 3 行：
`signed_qty = 12.0000/7.5000/3.0000`（旧·手）与 `signed_qty_shares = 1200.0000/750.0000/300.0000`（新·股），
与发布一提交后的主集群状态一致。

## 6. 一句话记号

- **发布一提交点**：旧班 `rd_old` 经审批过渡视图仍取到 `已签数量(手) = 12.0000 / 7.5000 / 3.0000`，MV 刷新后聚合 `IF2512=19.5000、IC2512=3.0000`；新班 `rd_new` 经自己的列名取到 `已签数量(股) = 1200 / 750 / 300`；所有跨列/跨对象试探均被 PostgreSQL 拒绝。
- **发布二提交点**：旧班三条旧路径（旧列名、新视图现存列、旧 MV）全部失效（列不存在 / 权限拒绝 / 关系不存在）；新班取数与发布一完全相同。
- **过渡路径存在且仅需 2 次提交、1 个批准过渡件**；若坚持 migra 原始的 DROP 旧视图+CREATE 新视图，则无解点有二：
  老依赖 `mv_signed_qty_old_unit → v_signed_qty__old_unit_tmp` 阻止 DROP（`06` 日志），
  以及写在临时旧名上的 `rd_old` GRANT 随旧 OID 消亡、新视图无授权（权限断链）。RENAME 原地改名同时解开两者。
