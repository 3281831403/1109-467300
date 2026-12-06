-- 发布一提交后：新端尝试基表无关资料列 settled_amount_cny => 预期 permission denied for table
SET ROLE rd_new;
SELECT 'B_new_try_amount' AS probe, delivery_id, settled_amount_cny
FROM settle.delivery_order;
