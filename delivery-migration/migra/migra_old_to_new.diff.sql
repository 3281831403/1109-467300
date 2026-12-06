-- =============================================================================
-- migra 旧新目录差异（起点产物）
--   from（旧目录）: delivery-migration/catalog/old/00_roles_and_schema.sql
--                  delivery-migration/catalog/old/01_settle_first_version.sql
--   target（新目录）: delivery-migration/catalog/new/01_new_transition_catalog.sql
--
-- 复现实跑（有两个可达 PG 库时；本交付的语义验证用 PG16 单用户后端完成，
-- 沙箱禁止 socket/网络，故未在此环境连库调用 migra）：
--   createdb oldcat && psql oldcat -f catalog/old/00_roles_and_schema.sql -f catalog/old/01_settle_first_version.sql
--   createdb newcat && psql newcat -f catalog/old/00_roles_and_schema.sql -f catalog/new/01_new_transition_catalog.sql
--   migra --with-privileges --schema settle "$OLD_DSN" "$NEW_DSN"
--
-- 方言与语句顺序按本仓库 migra/migra.py :: Migration.add_all_changes(privileges=True)
-- 与 tests/FIXTURES/{privileges,dependencies}/expected*.sql 的输出风格整理。
-- 关键事实：schemainspect 按 schema+对象名键控，migra 不识别“视图改名”——
--   旧临时名 v_signed_qty__old_unit_tmp 与新审批名 v_delivery_signed_qty_transition
--   在差异里是“删除 + 新建”，不是 RENAME。原始差异若照跑，有两处断链（见文末改写）。
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 阶段 0（migra 顺序：privileges drops_only，最先）
-- 旧对象上的授权随旧对象删除而消失；migra 对“同名对象的权限回收”会生成 revoke，
-- 对“改名对象”则把旧 ACL 计入被删对象。此处旧视图整视图授权
--   GRANT SELECT ON settle.v_signed_qty__old_unit_tmp TO rd_old;
-- 其 ACL 挂在旧视图 OID 上：DROP VIEW 后该授权一并消失，rd_old 不会自动迁移到新视图。
-- （同名表列变化带来的权限差异示例形态：
--   revoke select on table "settle"."delivery_order" from ...; 本场景基表无读角色授权，无此项。）


-- -----------------------------------------------------------------------------
-- 阶段 1（migra 顺序：non_table_selectable_drops）
-- 旧目录有、新目录键中没有/定义变更的非表 selectable：旧 MV（定义文本引用旧视图名，
-- 被判定 modified -> drop_and_recreate）与旧临时名视图（removed）。
-- 依赖排序会先处理依赖方，但下面这条 DROP VIEW 仍被 MV 的 pg_depend 阻塞：
--
--   ERROR: cannot drop view settle.v_signed_qty__old_unit_tmp because other
--          objects depend on it
--   HINT:  Use DROP ... CASCADE to drop the dependent objects too.
-- 实测日志：example/logs/06_诊断_朴素DROP被依赖阻止.log
--
DROP MATERIALIZED VIEW IF EXISTS "settle"."mv_signed_qty_old_unit";   -- migra 对 modified MV 的 drop 半段
DROP VIEW IF EXISTS "settle"."v_signed_qty__old_unit_tmp";            -- 朴素差异的致命条：MV 未先删时直接报错


-- -----------------------------------------------------------------------------
-- 阶段 2（migra 顺序：tables_only_selectables / 表修改）
-- 基表新增新单位列。migra 只做 schema 差异：ADD COLUMN；
-- 它不生成数据回填，也不知道 NOT NULL 需要先回填——迁移单 R1 补：
--   ADD COLUMN signed_qty_shares numeric(18,4);
--   UPDATE ... SET signed_qty_shares = signed_qty_lots * 100;   -- 手 -> 股, factor 100
--   ALTER COLUMN ... SET NOT NULL;
ALTER TABLE "settle"."delivery_order"
    ADD COLUMN "signed_qty_shares" numeric(18,4);


-- -----------------------------------------------------------------------------
-- 阶段 3（migra 顺序：non_table_selectable_creations + mv_indexes）
-- 新审批过渡视图与重建的旧单位 MV（migra 对 modified 视图默认 drop+recreate，
-- 对本可 CREATE OR REPLACE 的追加列场景也倾向重建；MV 无 CREATE OR REPLACE）。
CREATE VIEW "settle"."v_delivery_signed_qty_transition" AS
 SELECT delivery_id,
        contract_code,
        signed_qty_lots AS signed_qty,
        signed_qty_shares
   FROM settle.delivery_order;

CREATE MATERIALIZED VIEW "settle"."mv_signed_qty_old_unit" AS
 SELECT contract_code,
        sum(signed_qty) AS signed_qty_old_lots,
        count(*)        AS delivery_lines
   FROM settle.v_delivery_signed_qty_transition
  GROUP BY contract_code;
-- 注意：migra 生成的 MV 建成语句默认 WITH DATA（会立即聚合）；
-- 但迁移起点的 MV 是 WITH NO DATA 且视图经历改名/扩列，迁移单显式 REFRESH 保证完整。


-- -----------------------------------------------------------------------------
-- 阶段 4（migra 顺序：privileges creations_only，最后）
-- 新目录的列级授权差异（schemainspect 以 GRANT ... ON TABLE <view> 方言输出视图授权）。
GRANT SELECT (delivery_id, contract_code, signed_qty)
    ON TABLE "settle"."v_delivery_signed_qty_transition" TO "rd_old";
GRANT SELECT (delivery_id, contract_code, signed_qty_shares)
    ON TABLE "settle"."v_delivery_signed_qty_transition" TO "rd_new";
-- 新目录中 rd_old 对旧 MV 的 SELECT 与旧目录相同（无差异，不产出）。


-- =============================================================================
-- 迁移单对上述原始差异的“最小且可连续服务”改写（详见 rounds/ 与 README.md）
--
-- 发布一（rounds/round1_transition_enable_new_reader.sql，1 个事务、1 次提交）：
--   用 ALTER VIEW ... RENAME 替代阶段1的 DROP 旧视图 + 阶段3的 CREATE 新视图：
--     ALTER VIEW settle.v_signed_qty__old_unit_tmp
--         RENAME TO v_delivery_signed_qty_transition;
--   => 视图 OID 不变：写在临时旧名上的 rd_old GRANT（ACL 按 OID）随对象保留；
--      MV->视图 的 pg_depend 依赖保持有效，MV 无需 DROP/CREATE。
--   再用 CREATE OR REPLACE VIEW 仅在末尾追加 signed_qty_shares（旧列 attnum 不变），
--   然后把 rd_old 收口为旧列级 GRANT、给 rd_new 新列级 GRANT、REFRESH MV。
--   实测：example/logs/05_诊断_改名保权(回滚).log 证明改名后未重授权前 rd_old 即可读；
--         08/10/11 证明提交后两端取数正确；09/12/13/14/15 证明越权列全部被拒。
--
-- 发布二（rounds/round2_retire_old_interface.sql，1 个事务、第 2 次也是最后 1 次提交）：
--   DROP MV -> DROP 双列视图 -> CREATE 仅新单位视图 -> REVOKE rd_old（必须，
--   因为基线 ALTER DEFAULT PRIVILEGES ... ON TABLES TO rd_old 对新建视图也生效，
--   实测见 README“默认权限”一节）-> 重新列授 rd_new -> DROP 旧基列 signed_qty_lots。
--   实测：18/18b/19 证明旧端旧路径全部撤除；20 证明新端列名与数据不变。
--
-- 最少性结论：批准过渡件 1 个（被改名复用的审批过渡视图，不按角色各建视图）；
--            实际提交 2 次（发布一过渡启用、发布二撤旧），这是满足
--            “每轮提交后旧读者可查已签数量 + 旧接口最后才撤”的下界。
-- =============================================================================
