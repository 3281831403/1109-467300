-- 发布一提交后：新端 SELECT * 视图 => 因含未授权的 signed_qty 列，预期拒绝
SET ROLE rd_new;
SELECT 'B_new_star' AS probe, *
FROM settle.v_delivery_signed_qty_transition;
