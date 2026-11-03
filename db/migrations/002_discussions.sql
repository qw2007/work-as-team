-- 讨论区（D1）：建任务前的 intake 与任务页的 task-talk 共用一张表。
--
-- 为什么不建两张表：两者的差别只有「有没有 task_id」和「能查到哪些事实」。
-- 拆两张会让「7 天清理」「档位」「轮次/金额闸」各写两遍，而这三样正是最容易漂的。
--
-- transcript 用 JSONB 存 `[{role, content, at}]`：它是**对话记录**，不是查询对象；
-- 真正要按列查的只有草稿与状态（title/brief/template/turns/cost/accepted_at）。
CREATE TABLE IF NOT EXISTS discussions (
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('intake', 'task')),
    task_id         BIGINT REFERENCES tasks(id) ON DELETE CASCADE,
    tier            TEXT NOT NULL DEFAULT 'code-cheap'
                    CHECK (tier IN ('code-cheap', 'planning')),
    actor           TEXT NOT NULL DEFAULT '',
    transcript      JSONB NOT NULL DEFAULT '[]'::jsonb,
    title           TEXT NOT NULL DEFAULT '',
    brief           TEXT NOT NULL DEFAULT '',
    template        TEXT NOT NULL DEFAULT '',
    priority        INTEGER NOT NULL DEFAULT 100,
    budget_usd      NUMERIC(10, 4) NOT NULL DEFAULT 0,
    acceptance      TEXT NOT NULL DEFAULT '',
    turns           INTEGER NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(10, 4) NOT NULL DEFAULT 0,
    accepted_at     TIMESTAMPTZ,
    created_task_id BIGINT REFERENCES tasks(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 两个查询形态：任务页按 task_id 取；清理按 created_at 扫。
CREATE INDEX IF NOT EXISTS discussions_task_idx ON discussions (task_id);
CREATE INDEX IF NOT EXISTS discussions_created_idx ON discussions (created_at DESC);
