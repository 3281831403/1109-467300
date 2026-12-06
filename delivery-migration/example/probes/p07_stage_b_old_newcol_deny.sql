-- 发布一提交后：旧端尝试新列 signed_qty_shares。R1 已把旧端收口为旧列级授权，
-- 预期拒绝（column-level grant 不含该列）。
SET ROLE rd_old;
SELECT 'B_old_try_new_col' AS probe, delivery_id, signed_qty_shares
FROM settle.v_delivery_signed_qty_transition;
