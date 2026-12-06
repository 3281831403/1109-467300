-- 发布二提交后：新端经重建的仅新单位视图仍按自己的列名取数 => 应得 1200/750/300
SET ROLE rd_new;
SELECT 'C_new_still_works' AS probe, delivery_id, contract_code, signed_qty_shares
FROM settle.v_delivery_signed_qty_transition
ORDER BY delivery_id;
