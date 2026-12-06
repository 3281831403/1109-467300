-- 阶段A 新端尚未启用：rd_new 对基表无任何对象授权 => 拒绝
SET ROLE rd_new;
SELECT 'A_new_not_enabled' AS probe, delivery_id, signed_qty_lots
FROM settle.delivery_order;
