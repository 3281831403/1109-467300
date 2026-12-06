-- 发布二提交后：旧单位 MV 已删除 => 预期 relation does not exist
SET ROLE rd_old;
SELECT 'C_old_mv_dropped' AS probe, *
FROM settle.mv_signed_qty_old_unit;
