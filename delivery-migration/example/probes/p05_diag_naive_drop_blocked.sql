-- 诊断2：反事实——照 migra 原始差异直接 DROP 临时旧名视图（不先处理 MV）。
-- 预期：ERROR: cannot drop view ... because other objects depend on it
--       （依赖者：materialized view settle.mv_signed_qty_old_unit）。
-- 这正是“哪个老依赖导致 naive 路径无解”的实测证据；事务最后 ROLLBACK。
SET ROLE settle_owner;
BEGIN;
DROP VIEW settle.v_signed_qty__old_unit_tmp;
ROLLBACK;
