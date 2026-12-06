-- 发布一提交后：新端用自己的列名 signed_qty_shares（新单位股）查询，应得 1200/750/300
SET ROLE rd_new;
SELECT 'B_new_own_columns' AS probe, delivery_id, contract_code, signed_qty_shares
FROM settle.v_delivery_signed_qty_transition
ORDER BY delivery_id;
