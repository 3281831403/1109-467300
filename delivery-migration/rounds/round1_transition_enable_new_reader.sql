-- =============================================================================
-- 发布一 / Round 1：双单位过渡并启用新读端（1 次实际提交 = 1 个事务）
-- 执行身份：settle_owner（schema 属主）。整脚本在单个事务内；
--           提交前所有中间状态对两班读角色不可见（PostgreSQL 事务 DDL）。
-- 达成状态（= catalog/new/01_new_transition_catalog.sql）：
--   * 基表新增新单位列 signed_qty_shares 并按因子 100 回填、置 NOT NULL
--   * 临时旧名视图 RENAME 为审批过渡视图正式名（OID 不变：遗留 GRANT 与
--     MV->视图 依赖随对象保留；避免 migra 原始差异里的 DROP+CREATE 断链）
--   * CREATE OR REPLACE 仅在末尾追加新列，旧列名/类型/attnum 不变
--   * 旧端授权收口为旧接口列；新端获自有列名的列级 SELECT
--   * 旧单位 MV REFRESH 至完整
-- 最小性：批准过渡件 1 个（复用被改名的既有视图，不新建第二个过渡视图）；
--         发布次数 2 次中的第 1 次。
-- =============================================================================

\set ON_ERROR_STOP on
BEGIN;

-- 1) Expand：新单位列（股）。小表、因子固定 100，numeric 乘法精确无浮点误差。
ALTER TABLE settle.delivery_order
    ADD COLUMN signed_qty_shares numeric(18,4);

UPDATE settle.delivery_order
   SET signed_qty_shares = signed_qty_lots * 100;

ALTER TABLE settle.delivery_order
    ALTER COLUMN signed_qty_shares SET NOT NULL;

COMMENT ON COLUMN settle.delivery_order.signed_qty_lots
    IS '已签数量（旧单位：手，1手=100股）；旧接口列，发布二撤旧接口时删除';
COMMENT ON COLUMN settle.delivery_order.signed_qty_shares
    IS '已签数量（新单位：股）；新接口列，供 rd_new 按列名读取';

-- 2) 关键动作：把写着遗留 GRANT 的“临时旧名称”视图原地改名为审批过渡件正式名。
--    不 DROP、不 CREATE 新 OID：
--      - GRANT ... ON settle.v_signed_qty__old_unit_tmp TO rd_old 的 ACL 挂在
--        该视图 OID 上，RENAME 后自动落在 settle.v_delivery_signed_qty_transition；
--      - mv_signed_qty_old_unit 对该视图的 pg_depend 依赖按 OID 保持有效。
ALTER VIEW settle.v_signed_qty__old_unit_tmp
    RENAME TO v_delivery_signed_qty_transition;

-- 3) 按审批定义扩展过渡视图：前 three 列与旧视图逐字一致（含列名 signed_qty），
--    仅在末尾追加新单位列。CREATE OR REPLACE VIEW 不允许改动既有列名/类型，
--    这里正好满足；依赖该视图的 MV 无需重建。
CREATE OR REPLACE VIEW settle.v_delivery_signed_qty_transition AS
SELECT delivery_id,
       contract_code,
       signed_qty_lots          AS signed_qty,          -- 旧接口列名：已签数量(手)
       signed_qty_shares        AS signed_qty_shares    -- 新接口列名：已签数量(股)
FROM settle.delivery_order;

-- 4) 旧读端权限收口：先撤销随 RENAME 继承下来的“整视图 SELECT”（它会覆盖
--    新增的第 4 列），再按旧接口列做列级授权。同事务内完成，提交后旧端路径
--    连续不断，且只能取旧接口列 + 键列。
REVOKE ALL ON settle.v_delivery_signed_qty_transition FROM rd_old;
GRANT SELECT (delivery_id, contract_code, signed_qty)
    ON settle.v_delivery_signed_qty_transition TO rd_old;

-- 5) 新读端启用：只授予它自己的列名（新单位）与必要键列。
--    不授予 signed_qty（旧单位列）、不授予 settled_amount_cny（金额列）、
--    不授予基表 delivery_order、不授予旧 MV —— 从权限上杜绝误授别的资料列。
GRANT SELECT (delivery_id, contract_code, signed_qty_shares)
    ON settle.v_delivery_signed_qty_transition TO rd_new;

-- 6) 旧单位物化视图重新刷新：视图只追加了列，MV 的旧聚合定义不变；
--    基线以 WITH NO DATA 建立，必须在此 REFRESH 后旧端聚合查询才完整。
REFRESH MATERIALIZED VIEW settle.mv_signed_qty_old_unit;

COMMIT;

-- 提交后自检（由验证脚本/人工执行；失败应回滚或在监控告警）：
--   SET ROLE rd_old; SELECT contract_code, signed_qty_old_lots FROM settle.mv_signed_qty_old_unit ORDER BY 1;
--   SET ROLE rd_new; SELECT delivery_id, signed_qty_shares FROM settle.v_delivery_signed_qty_transition ORDER BY 1;
