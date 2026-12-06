-- 发布一提交后：新端尝试旧单位 MV => 预期 permission denied for materialized view
SET ROLE rd_new;
SELECT 'B_new_try_mv' AS probe, *
FROM settle.mv_signed_qty_old_unit;
