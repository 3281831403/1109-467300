-- 发布一提交后：新端尝试旧接口列 signed_qty（旧单位）=> 预期 permission denied
SET ROLE rd_new;
SELECT 'B_new_try_old_col' AS probe, signed_qty
FROM settle.v_delivery_signed_qty_transition;
