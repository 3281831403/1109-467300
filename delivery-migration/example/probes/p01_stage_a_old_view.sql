-- 阶段A（基线第一版）旧端经临时旧名视图查旧列 signed_qty（旧单位：手）
SET ROLE rd_old;
SELECT 'A_old_view_tmp' AS probe, delivery_id, contract_code, signed_qty
FROM settle.v_signed_qty__old_unit_tmp
ORDER BY delivery_id;
