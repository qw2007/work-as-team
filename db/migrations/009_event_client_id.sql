CREATE TABLE IF NOT EXISTS schema_version (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now());

-- 事件幂等键：调用方（bot 的 bus 兜底路径）生成 client_id，
-- 同一个 client_id 重复投递只落一行。部分唯一索引而不是唯一列：
-- 大量内部事件没有 client_id，NULL 不该互相冲突。
ALTER TABLE events ADD COLUMN IF NOT EXISTS client_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS events_client_id_uniq
    ON events (kind, client_id) WHERE client_id IS NOT NULL;
