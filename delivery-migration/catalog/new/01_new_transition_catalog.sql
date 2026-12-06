-- =============================================================================
-- 新目录（migra target / 审批过的过渡目标态 = 发布一提交后的目录）
-- 审批过渡件只有 1 个：settle.v_delivery_signed_qty_transition
--   同一个过渡视图同时承载两套接口列名，靠“列级 GRANT”区分两班读者：
--     rd_old -> (delivery_id, contract_code, signed_qty)         旧列名/旧单位(手)
--     rd_new -> (delivery_id, contract_code, signed_qty_shares) 新列名/新单位(股)
-- 旧单位列 signed_qty_lots 与旧单位 MV 在本过渡态保留；发布二才撤旧接口。
-- 本文件是“目标目录”的规格，供 migra 旧新差异与人工核对；
-- 实际发布由 rounds/round1_transition_enable_new_reader.sql 以 RENAME 原地达成，
-- 而不是 DROP 临时视图再 CREATE 新视图（那样会断掉遗留 GRANT 与 MV 依赖）。
-- =============================================================================

SET ROLE settle_owner;

CREATE TABLE settle.delivery_order (
    delivery_id        bigint        PRIMARY KEY,
    contract_code      text          NOT NULL,
    signed_qty_lots    numeric(18,4) NOT NULL,   -- 旧单位列(手)：过渡期保留，发布二删除
    signed_qty_shares  numeric(18,4) NOT NULL,   -- 新单位列(股)：signed_qty_lots * 100 回填
    settled_amount_cny numeric(18,2) NOT NULL    -- 金额列：不进入任何读角色授权
);

INSERT INTO settle.delivery_order (delivery_id, contract_code, signed_qty_lots, signed_qty_shares, settled_amount_cny) VALUES
    (1, 'IF2512', 12.0000, 1200.0000, 12000000.00),
    (2, 'IF2512',  7.5000,  750.0000,  7500000.00),
    (3, 'IC2512',  3.0000,  300.0000,  3000000.00);

-- 审批过的唯一过渡视图（正式名）：旧列名 signed_qty 保持不变（MV 依赖的列 attnum 稳定），
-- 末尾追加新列 signed_qty_shares（CREATE OR REPLACE VIEW 只允许末尾加列）。
CREATE VIEW settle.v_delivery_signed_qty_transition AS
SELECT delivery_id,
       contract_code,
       signed_qty_lots          AS signed_qty,
       signed_qty_shares        AS signed_qty_shares
FROM settle.delivery_order;

-- 旧班：列级收口到旧接口三列（键 + 旧已签数量）。
GRANT SELECT (delivery_id, contract_code, signed_qty)
    ON settle.v_delivery_signed_qty_transition TO rd_old;

-- 新班：只给它自己的列名与键列；旧单位列、金额列、基表均不授权。
GRANT SELECT (delivery_id, contract_code, signed_qty_shares)
    ON settle.v_delivery_signed_qty_transition TO rd_new;

-- 旧单位物化视图：定义不变（仍按旧列 signed_qty 聚合），其视图引用经 RENAME
-- 自动指向正式过渡视图名；目标态为已 REFRESH 的完整数据。
CREATE MATERIALIZED VIEW settle.mv_signed_qty_old_unit AS
SELECT contract_code,
       sum(signed_qty)  AS signed_qty_old_lots,
       count(*)         AS delivery_lines
FROM settle.v_delivery_signed_qty_transition
GROUP BY contract_code;

GRANT SELECT ON settle.mv_signed_qty_old_unit TO rd_old;

ALTER DEFAULT PRIVILEGES FOR ROLE settle_owner IN SCHEMA settle
    GRANT SELECT ON TABLES TO rd_old;

RESET ROLE;
