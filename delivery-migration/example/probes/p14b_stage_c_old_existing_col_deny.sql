-- 发布二提交后：旧端改查新视图中“仍存在”的列 delivery_id，验证 R2 在重建视图后
-- 显式 REVOKE 掉了默认权限自动落上的整视图授权 => 预期 permission denied for view
SET ROLE rd_old;
SELECT 'C_old_existing_col' AS probe, delivery_id
FROM settle.v_delivery_signed_qty_transition;
