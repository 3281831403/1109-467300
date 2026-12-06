-- 诊断1：改名保权实证。在事务内把临时旧名视图 RENAME 为审批正式名并追加新列，
-- 然后以 rd_old 身份探测（不做任何 REVOKE/GRANT），最后 ROLLBACK 恢复基线。
-- 预期：旧列查询成功（写在旧名上的 GRANT 按 OID 随改名保留）；
--       旧端经“整视图 GRANT”还能读到追加的新列（用于如实记录最小路径的可见范围）。
BEGIN;
ALTER VIEW settle.v_signed_qty__old_unit_tmp RENAME TO v_delivery_signed_qty_transition;
CREATE OR REPLACE VIEW settle.v_delivery_signed_qty_transition AS
SELECT delivery_id,
       contract_code,
       signed_qty_lots AS signed_qty,
       signed_qty_lots * 100 AS signed_qty_shares
FROM settle.delivery_order;
SET ROLE rd_old;
SELECT 'diag_rename_old_col' AS probe, delivery_id, signed_qty
FROM settle.v_delivery_signed_qty_transition ORDER BY delivery_id;
SELECT 'diag_rename_new_col_via_legacy_grant' AS probe, delivery_id, signed_qty_shares
FROM settle.v_delivery_signed_qty_transition ORDER BY delivery_id;
RESET ROLE;
ROLLBACK;
