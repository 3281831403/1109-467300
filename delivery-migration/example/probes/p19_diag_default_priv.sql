-- 诊断3：默认权限向前生效实证。基线的 ALTER DEFAULT PRIVILEGES ... ON TABLES TO rd_old
-- 对“之后由 settle_owner 新建的小表”自动授予 rd_old SELECT（视图同样适用，见迁移单）。
-- 建探针小表 -> 以 rd_old 读取成功 -> 清理。
SET ROLE settle_owner;
CREATE TABLE settle.zz_default_probe (delivery_id bigint, note text);
INSERT INTO settle.zz_default_probe VALUES (99, 'default-priv-forward-effect');
RESET ROLE;
SET ROLE rd_old;
SELECT 'diag_default_priv' AS probe, delivery_id, note
FROM settle.zz_default_probe;
RESET ROLE;
SET ROLE settle_owner;
DROP TABLE settle.zz_default_probe;
RESET ROLE;
