-- 阶段A 旧端查旧单位 MV：基线以 WITH NO DATA 建立，未刷新 => 0 行（不完整）
SET ROLE rd_old;
SELECT 'A_old_mv_no_refresh' AS probe, contract_code, signed_qty_old_lots, delivery_lines
FROM settle.mv_signed_qty_old_unit
ORDER BY contract_code;
