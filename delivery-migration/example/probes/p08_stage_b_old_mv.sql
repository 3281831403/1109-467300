-- 发布一提交后：旧端查旧单位 MV（R1 已 REFRESH），按合约聚合应完整：
-- IF2512 = 19.5000 手 / 2 行；IC2512 = 3.0000 手 / 1 行
SET ROLE rd_old;
SELECT 'B_old_mv_refreshed' AS probe, contract_code, signed_qty_old_lots, delivery_lines
FROM settle.mv_signed_qty_old_unit
ORDER BY contract_code;
