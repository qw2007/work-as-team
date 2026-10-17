-- D1 建表。所有语句幂等：容器第一次拿到空数据目录时由
-- /docker-entrypoint-initdb.d 执行一遍。
--
-- ⚠️ 这个目录**只在数据卷为空时**执行。D1–D9 期间改了这份 schema，
--    要么手动 psql 跑一段，要么 docker compose down -v 重建（现在没有真数据，
--    重建是划算的）。等有真数据了再上迁移工具，现在上就是提前优化。
--
-- 事实来源分工（规格 §4 冻结修正）：
--   PostgreSQL = 查询副本；JSONL 文件 = 账本。两者双写。
--   events / spans **只 INSERT 不 UPDATE**，90 天清理由 app 的 cron 做。
--   不引 Loki / ClickHouse —— 8 GiB 上它们是负资产。

-- ---------------------------------------------------------------- tasks
-- 生长缝 1：一个 task = 一个大阶段。阶段之间靠这一行的 stage 列推进队列，
-- LangGraph 图只活在单个阶段内部。这张表因此是「控制权在确定性代码手里」
-- 的物理形态：进程重启、换模型、换机器，进度都在这一个格子里。
CREATE TABLE IF NOT EXISTS tasks (
    id               BIGSERIAL PRIMARY KEY,
    title            TEXT        NOT NULL,
    template         TEXT        NOT NULL DEFAULT 'default',
    stage            TEXT,                                  -- 当前阶段 id，见 templates/default.yaml
    status           TEXT        NOT NULL DEFAULT 'queued',  -- queued|running|waiting_approval|done|failed|cancelled
    priority         INTEGER     NOT NULL DEFAULT 100,       -- 小的先跑
    deps             BIGINT[]    NOT NULL DEFAULT '{}',
    budget_usd       NUMERIC(10,4) NOT NULL DEFAULT 0,
    spent_usd        NUMERIC(10,4) NOT NULL DEFAULT 0,
    -- 规格 §3.6：跨阶段审批用状态行等待，**不挂图**，所以能挂 8 小时不超时。
    -- 阶段内审批才用 LangGraph interrupt ＋ PostgresSaver。
    waiting_approval TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tasks_queue_idx ON tasks (status, priority, id);

-- ---------------------------------------------------------------- runs
-- 一次「阶段执行」一行。决策 C（规格 §8）：human_minutes / human_cost_usd
-- 从 D1 就带着，从第一个真实任务起持续收集，D9 才做 A/B 与裁判。
-- 没有这两列，评测集永远攒不出来——这就是它们现在就存在的原因。
CREATE TABLE IF NOT EXISTS runs (
    id              BIGSERIAL PRIMARY KEY,
    task_id         BIGINT REFERENCES tasks(id) ON DELETE CASCADE,
    stage           TEXT        NOT NULL,
    template        TEXT        NOT NULL DEFAULT 'default',
    tier            TEXT        NOT NULL,
    -- 这四个值就是 StageResult.status，已冻结（app/contract.py）
    status          TEXT        NOT NULL CHECK (status IN ('pass', 'fail', 'need_human', 'blocked')),
    loops           INTEGER     NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(10,4) NOT NULL DEFAULT 0,
    human_minutes   NUMERIC(10,2),
    human_cost_usd  NUMERIC(10,4),
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS runs_task_idx ON runs (task_id, started_at DESC);

-- ---------------------------------------------------------------- events
-- append-only 事件流。**故意不加外键**：任务删掉以后事件必须还在，
-- 否则审计和 eval 的原料会跟着任务一起消失。
CREATE TABLE IF NOT EXISTS events (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id   BIGINT,
    run_id    BIGINT,
    kind      TEXT        NOT NULL,
    payload   JSONB       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS events_ts_idx ON events (ts DESC);
CREATE INDEX IF NOT EXISTS events_task_idx ON events (task_id, ts DESC);

-- ---------------------------------------------------------------- spans
-- 每次 LLM / 容器调用一行。prompt_sha256 是规格 §8 第 12 条的落点：
-- prompt 当代码管理，改了必须能查出「哪几次调用用的是旧版本」。
CREATE TABLE IF NOT EXISTS spans (
    id              BIGSERIAL PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id         BIGINT,
    run_id          BIGINT,
    stage           TEXT,
    tier            TEXT,
    provider        TEXT,
    model           TEXT,
    prompt_version  TEXT,
    prompt_sha256   TEXT,
    tokens_in       INTEGER,
    tokens_out      INTEGER,
    cost_usd        NUMERIC(10,4) NOT NULL DEFAULT 0,
    latency_ms      INTEGER,
    status          TEXT,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS spans_task_idx ON spans (task_id, ts DESC);
CREATE INDEX IF NOT EXISTS spans_prompt_idx ON spans (prompt_sha256);

-- ---------------------------------------------------------------- artifacts
-- D4 起：阶段产出的东西有了第一个落点。契约（app/contract.py）里 Artifact 的
-- content 是文本，所以正文落这一列——「任意时刻换模型」的前提是所有产出都是文本，
-- 而不是某个模型的私有格式。
--
-- 和其它几张表一样**故意不加外键**：交付物是这个任务存在过的证据，
-- 任务行删掉不该把它一起带走（runs 可以级联，交付物不行）。
CREATE TABLE IF NOT EXISTS artifacts (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id   BIGINT,
    run_id    BIGINT,
    stage     TEXT,
    kind      TEXT        NOT NULL,
    name      TEXT        NOT NULL,
    format    TEXT        NOT NULL DEFAULT 'md',
    path      TEXT,
    content   TEXT
);
CREATE INDEX IF NOT EXISTS artifacts_task_idx ON artifacts (task_id, id);

-- ---------------------------------------------------------------- gate_runs
-- D5 起：门禁的每一次执行都留证（规格 §3.3「落 gate_runs 留证」）。
--
-- 为什么 result 是 TEXT 而不是 BOOLEAN：门禁有**三种**结局 —— 通过、失败、不适用。
-- 「不适用」不是失败（一个还没有 src 的任务不该因为 ruff 跑不起来就判定质量不合格），
-- 也不是通过（它什么都没证明）。用一个布尔会把它压成两者之一，而两种压缩都是错的：
-- 压成 pass 会让「门禁全过」这句话在没有任何检查时也成立，压成 fail 会让人去修一个
-- 根本不存在的问题。第三种结局必须是显式的，所以它有一列，而不是靠 exit_code IS NULL 猜。
--
-- 和其它几张表一样故意不加外键：门禁记录是任务质量的历史证据。
CREATE TABLE IF NOT EXISTS gate_runs (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id   BIGINT,
    run_id    BIGINT,
    stage     TEXT,
    gate      TEXT        NOT NULL,
    kind      TEXT        NOT NULL,      -- command | llm | threshold
    command   TEXT,
    exit_code INTEGER,
    result    TEXT        NOT NULL,      -- pass | fail | skip
    output    TEXT,
    seconds   DOUBLE PRECISION,
    iteration INTEGER     NOT NULL DEFAULT 0,
    CONSTRAINT gate_runs_result_ck CHECK (result IN ('pass', 'fail', 'skip'))
);
CREATE INDEX IF NOT EXISTS gate_runs_task_idx ON gate_runs (task_id, id);

-- ---------------------------------------------------------------- decisions
-- 生长缝 4：判定 / 路由 / 升级 / 熔断 / 审批 **同一本账**。
-- 同表是刻意的——控制台的「最近决策」、审计、eval 的输入都是同一份数据，
-- 不需要三处各自解释「为什么这么做」。
CREATE TABLE IF NOT EXISTS decisions (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id   BIGINT,
    run_id    BIGINT,
    kind      TEXT        NOT NULL,   -- assess|route|escalate|circuit|approve|policy|template
    actor     TEXT        NOT NULL,   -- human|auto|model
    reason    TEXT        NOT NULL DEFAULT '',
    payload   JSONB       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS decisions_task_idx ON decisions (task_id, ts DESC);
CREATE INDEX IF NOT EXISTS decisions_kind_idx ON decisions (kind, ts DESC);
