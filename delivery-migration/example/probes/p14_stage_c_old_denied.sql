-- 发布二提交后：旧端再查旧列 signed_qty => 预期拒绝（视图已重建且 REVOKE 了默认继承授权）
SET ROLE rd_old;
SELECT 'C_old_after_retire' AS probe, signed_qty
FROM settle.v_delivery_signed_qty_transition;
