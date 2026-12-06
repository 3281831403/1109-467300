-- =============================================================================
-- 发布二 / Round 2：撤回旧接口（第 2 次、也是最后 1 次实际提交）
-- 前置运维门禁（不在数据库脚本内）：
--   * “晚一班切换”的报表群已全部改查新列 signed_qty_shares 并完成一个班的核对；
--   * 两班固定读角色 rd_old / rd_new 的报表配置均已指向新接口；
--   * 已确认无任何对象依赖旧单位 MV 与过渡视图旧列（本脚本按依赖顺序处理）。
-- 执行身份：settle_owner；整脚本单事务。提交后旧接口（旧列名 signed_qty、
--   旧单位基列 signed_qty_lots、旧单位 MV、rd_old 的对象授权）全部撤除，
--   新读端 rd_new 经重建后的“仅新单位”视图继续取数，列名不变。
-- 最小性：这是满足“旧接口最后才准撤”的必要第 2 次提交（发布一必须先让
--   旧读者在提交后仍可查已签数量，并启用新读者；撤旧不能与启用合并到同一提交，
--   否则发布一提交后旧读者立即失去旧路径，违反硬不变量）。
-- =============================================================================

\set ON_ERROR_STOP on
BEGIN;

-- 依赖顺序 1/4：先删依赖过渡视图的旧单位物化视图。
-- 若先 DROP VIEW，PostgreSQL 会报 “cannot drop view ... because other objects
-- depend on it”（依赖者正是 mv_signed_qty_old_unit）；CASCADE 会连带删掉
-- 旧端仍在用的聚合件，故这里显式先删 MV。
DROP MATERIALIZED VIEW IF EXISTS settle.mv_signed_qty_old_unit;

-- 依赖顺序 2/4：删除双列过渡视图。此时已无 MV 依赖；
-- CREATE OR REPLACE VIEW 不能删除既有列，要把视图收敛为“仅新单位”，
-- 只能 DROP 后按新接口定义重建（新 OID、新 ACL）。
DROP VIEW IF EXISTS settle.v_delivery_signed_qty_transition;

-- 依赖顺序 3/4：重建为新接口视图：只暴露新列名 signed_qty_shares（新单位股）。
CREATE VIEW settle.v_delivery_signed_qty_transition AS
SELECT delivery_id,
       contract_code,
       signed_qty_shares
FROM settle.delivery_order;

-- 权限收口（关键，实测陷阱）：基线存在
--   ALTER DEFAULT PRIVILEGES ... GRANT SELECT ON TABLES TO rd_old;
-- 而 PostgreSQL 的 TABLES 默认权限对“之后新建的视图”同样生效（实测
-- has_table_privilege(rd_old, 新视图, SELECT) = t）。因此上面 CREATE VIEW
-- 会自动给 rd_old 落一条整视图 SELECT；必须在重建后显式 REVOKE，
-- 旧端才真正与新接口脱钩。rd_old 角色本身作为“固定读角色”保留（USAGE 仍在），
-- 只是不再拥有 settle 内任何交割对象的 SELECT。
REVOKE ALL ON settle.v_delivery_signed_qty_transition FROM rd_old;

-- 新视图是新 OID，发布一的列级 GRANT 随旧视图消失，需按相同列名重新授予；
-- 新端报表 SQL（SELECT delivery_id, contract_code, signed_qty_shares ...）无需改动。
GRANT SELECT (delivery_id, contract_code, signed_qty_shares)
    ON settle.v_delivery_signed_qty_transition TO rd_new;

-- 依赖顺序 4/4：旧单位基列下线。此时视图已不引用 signed_qty_lots，
-- 旧 MV 已删，无依赖；金额列 settled_amount_cny 等其他列保持不动。
ALTER TABLE settle.delivery_order
    DROP COLUMN signed_qty_lots;

COMMIT;

-- 提交后验证：
--   SET ROLE rd_new; SELECT * FROM settle.v_delivery_signed_qty_transition ORDER BY 1;  -- 3 行新单位
--   SET ROLE rd_old; SELECT signed_qty FROM settle.v_delivery_signed_qty_transition;   -- 预期 permission denied / column does not exist
--   SELECT count(*) FROM settle.mv_signed_qty_old_unit;                                 -- 预期 relation does not exist
