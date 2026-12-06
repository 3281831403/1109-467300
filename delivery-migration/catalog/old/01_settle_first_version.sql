-- =============================================================================
-- 旧目录（migra from / 第一版现状） 01：交割小表 + 旧单位普通视图(临时旧名)
--         + 写在临时旧名称上的 GRANT + 依赖该视图的旧单位物化视图(未刷新)
-- 单位约定：旧单位 = 手（1 手 = 100 股）；新单位 = 股。换算因子 100，numeric 精确。
-- =============================================================================

SET ROLE settle_owner;

-- 小表：交割已签数量明细。被迁移的“交割列”是 signed_qty_lots（旧单位）。
CREATE TABLE settle.delivery_order (
    delivery_id        bigint        PRIMARY KEY,
    contract_code      text          NOT NULL,
    signed_qty_lots    numeric(18,4) NOT NULL,   -- 已签数量，旧单位：手
    settled_amount_cny numeric(18,2) NOT NULL     -- 交割金额：无关资料列，严禁误授新端
);

INSERT INTO settle.delivery_order (delivery_id, contract_code, signed_qty_lots, settled_amount_cny) VALUES
    (1, 'IF2512', 12.0000, 12000000.00),
    (2, 'IF2512',  7.5000,  7500000.00),
    (3, 'IC2512',  3.0000,  3000000.00);

-- 第一版普通视图：按旧单位对外，旧接口列名固定为 signed_qty。
-- 对象名是“临时旧名称” __old_unit_tmp（迁移时要改到审批过渡件的正式名）。
CREATE VIEW settle.v_signed_qty__old_unit_tmp AS
SELECT delivery_id,
       contract_code,
       signed_qty_lots AS signed_qty
FROM settle.delivery_order;

-- 关键遗留授权：GRANT 语句把授权写在“临时旧名称”上（整视图 SELECT）。
-- PostgreSQL 的 ACL 挂在对象 OID 上：只要对象是 RENAME 而非 DROP+CREATE，
-- 这条授权与视图名无关，改名后依然有效。
GRANT SELECT ON settle.v_signed_qty__old_unit_tmp TO rd_old;

-- 第一版物化视图：按旧单位聚合，依赖上面的普通视图（pg_depend 按 OID 绑定）。
-- WITH NO DATA：建完是空的，必须 REFRESH MATERIALIZED VIEW 后才完整。
CREATE MATERIALIZED VIEW settle.mv_signed_qty_old_unit AS
SELECT contract_code,
       sum(signed_qty)  AS signed_qty_old_lots,
       count(*)         AS delivery_lines
FROM settle.v_signed_qty__old_unit_tmp
GROUP BY contract_code
WITH NO DATA;

GRANT SELECT ON settle.mv_signed_qty_old_unit TO rd_old;

-- 给定的“一个默认权限”：属主未来在 settle  schema 新建的 TABLES（含视图，见实测）
-- 默认对旧班读角色授予 SELECT。它只向前生效，不追溯已存在对象；
-- 且 PostgreSQL 不支持列级 ALTER DEFAULT PRIVILEGES（实测报错）。
ALTER DEFAULT PRIVILEGES FOR ROLE settle_owner IN SCHEMA settle
    GRANT SELECT ON TABLES TO rd_old;

RESET ROLE;
