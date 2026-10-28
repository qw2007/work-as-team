-- 只在数据卷为空的第一次启动时执行（/docker-entrypoint-initdb.d 的语义）。
-- 这里只建「迁移台账」；建表、加列、改约束全部交给 app 启动时的 app/migrate.py。
--
-- 为什么不再把整份 schema 放这里：它只在空卷时跑，升级时没人记得手动 psql，
-- 于是「第一次碰到新表」变成 500（2026-10-28 升级演练实测）。台账 + 启动自愈
-- 把「记得跑一条命令」从人的记忆里拿掉了。
CREATE TABLE IF NOT EXISTS schema_version (
    version    TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);