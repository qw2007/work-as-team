-- 007：升级信号（signals）。
--
-- 为什么另起一张表，而不是复用 `alerts`：
-- `alerts` 是「人看的告警」（去重、静默窗口、UI 列表），而这里是「机器要消费的
-- 升级输入」——同一条告警可能被 L0 自动重试掉，也可能升到 L2 重规划，两者的
-- 生命周期、责任方、可审计字段都不一样。混在一张表里，迟早出现「告警被当成已
-- 处理」而升级链完全没走的情况。
--
-- 一行 = 一个待处理的判断。`layer`/`action`/`handled_at` 为空 = 还没人管。

CREATE TABLE IF NOT EXISTS signals (
    id          BIGSERIAL PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id     BIGINT,
    stage       TEXT,
    source      TEXT NOT NULL DEFAULT 'monitor',
    kind        TEXT NOT NULL,
    severity    TEXT NOT NULL DEFAULT 'warn',
    dedup_key   TEXT NOT NULL,
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    layer       SMALLINT,
    action      TEXT,
    note        TEXT,
    handled_at  TIMESTAMPTZ
);

-- 未处理队列：扫描只看这一小撮，别让历史把索引拖长。
CREATE INDEX IF NOT EXISTS signals_open_idx
    ON signals (ts) WHERE handled_at IS NULL;

CREATE INDEX IF NOT EXISTS signals_task_idx ON signals (task_id, ts DESC);

-- 同一个 dedup_key 同时只留一条**未处理**的：巡检每轮都会看到同一个停滞任务，
-- 不去重的话升级链会被同一件事刷屏。
-- 
-- 不用 (dedup_key, date_trunc('minute', ts)) 那种唯一索引：date_trunc(timestamptz) 
-- 不是 IMMUTABLE，Postgres 直接拒（unctions in index expression must be marked IMMUTABLE）。
-- 而「同时只有一条未处理」本来就是我们真正想要的语义，处理完的重复记录留着正好是历史。
CREATE UNIQUE INDEX IF NOT EXISTS signals_dedup_idx
    ON signals (dedup_key) WHERE handled_at IS NULL;
