-- 发布二提交后：新端仍不能碰基表金额列（无基表授权）=> permission denied for table
SET ROLE rd_new;
SELECT 'C_new_amount_still_denied' AS probe, delivery_id, settled_amount_cny
FROM settle.delivery_order;
