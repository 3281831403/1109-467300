-- 发布一提交后：旧端经审批过渡视图查旧接口列 signed_qty（旧单位手），应得 3 行
SET ROLE rd_old;
SELECT 'B_old_line_old_unit' AS probe, delivery_id, contract_code, signed_qty
FROM settle.v_delivery_signed_qty_transition
ORDER BY delivery_id;
