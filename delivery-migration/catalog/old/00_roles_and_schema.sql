-- =============================================================================
-- 旧目录（migra from / 生产第一版现状） 00：固定角色与 schema
-- 两班读角色是“固定”身份，由 DBA 预先创建，不随某次发布增删；
-- 两个角色同范围：都只拥有 settle schema 的 USAGE，不直接拥有基表权限。
-- 演示库用 initdb 超级用户 postgres 装载；生产中迁移以 settle_owner 执行。
-- =============================================================================

CREATE ROLE settle_owner NOLOGIN;   -- settle schema 属主 / 迁移执行角色
CREATE ROLE rd_old      NOLOGIN;    -- 旧班读角色：现网旧单位报表（含“晚一班切换”的报表群）
CREATE ROLE rd_new      NOLOGIN;    -- 新班读角色：新单位报表（发布一启用）

CREATE SCHEMA settle AUTHORIZATION settle_owner;

GRANT USAGE ON SCHEMA settle TO rd_old;
GRANT USAGE ON SCHEMA settle TO rd_new;
