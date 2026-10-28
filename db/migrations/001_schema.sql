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
    -- 任务内容（要求原文）与标题分开。title 是列表里一列能扫完的一句话；
    -- brief 是交给模型的原文，可以是一整段需求、带小标题和换行。
    -- 合成一列的后果很具体：总览页那一列被撑爆，而字段叫「标题」却装着需求，
    -- 模型收到的东西与它得到的名字不符。
    brief            TEXT        NOT NULL DEFAULT '',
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

-- 上面的 CREATE TABLE IF NOT EXISTS 对**已经存在的**表是空操作，所以给旧库补列
-- 只能靠这一句。整份文件因此对空卷和已有卷都幂等，`psql -f` 可以随时重跑。
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS brief TEXT NOT NULL DEFAULT '';
-- D11（第 ⑧ 页）：任务可以是被哪条日程触发的。不加反查表：一条日程只看它的
-- 最近一次触发就够了，而「这个任务是哪条日程建的」是调试时第一个要问的问题。
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS schedule_id BIGINT;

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

-- ---------------------------------------------------------------- submissions
-- E2：把 `submission.csv` 真交到比赛平台（当前只有 Kaggle）。这张表回答三件事：
-- 交了没有、交了什么（文件指纹与行数）、谁让它交的（配额是人给的）。
--
-- `status` 三种结局：ok（平台受理）、failed（平台拒绝或命令非零）、dry_run
-- （开关没开或没配上传命令，只登记不发送）。配额只数 ok/failed —— dry_run 不花钱，
-- 不该占掉当天的次数。
CREATE TABLE IF NOT EXISTS submissions (
    id          BIGSERIAL PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id     BIGINT      NOT NULL,
    competition TEXT        NOT NULL,
    file        TEXT        NOT NULL,
    sha256      TEXT        NOT NULL,
    rows        INTEGER     NOT NULL,
    status      TEXT        NOT NULL,       -- ok | failed | dry_run
    message     TEXT,
    lb_score    DOUBLE PRECISION,           -- 平台回给的分数；dry_run/failed 为空
    ref         BIGINT,                     -- 平台回执里的提交号；拉分数靠它对上
    actor       TEXT        NOT NULL,
    reason      TEXT,
    CONSTRAINT submissions_status_ck CHECK (status IN ('ok', 'failed', 'dry_run'))
);
-- 老库补列：CREATE TABLE IF NOT EXISTS 不会改已存在的表。
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS ref BIGINT;
CREATE INDEX IF NOT EXISTS submissions_day_idx ON submissions (competition, ts);
CREATE INDEX IF NOT EXISTS submissions_task_idx ON submissions (task_id, id);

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

-- ---------------------------------------------------------------- alerts（D7）
-- MON5 的存储形态。规格 §3.4 的实现形态写的是「events 表 ＋ 4 个视图 ＋ 一分钟
-- cron ＋ alerts/notifications 表」，所以这里只有存储，探测逻辑在 app/monitor.py。
--
-- `count` / `last_ts` 就是「告警去重与合并」：同一个 dedup_key 在静默窗口内再响一次，
-- 不新增一行，而是把 count +1、last_ts 推后。这样「一个死循环循环了 500 次」在页面上
-- 是一行 ×500，而不是 500 行——告警风暴会把真正的告警淹掉，不是「更详细」。
--
-- 为什么 severity 是 TEXT 有 CHECK 而不是枚举：加一档不用改类型；写错会在插入时炸，
-- 而不是在页面上显示成一个没人认识的字符串。
CREATE TABLE IF NOT EXISTS alerts (
    id        BIGSERIAL   PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_ts   TIMESTAMPTZ NOT NULL DEFAULT now(),
    count     INTEGER     NOT NULL DEFAULT 1,
    kind      TEXT        NOT NULL,              -- loop | failures | slow | stalled | cost | gateway
    severity  TEXT        NOT NULL DEFAULT 'warn',
    task_id   BIGINT,
    stage     TEXT,
    dedup_key TEXT        NOT NULL,
    detail    JSONB       NOT NULL DEFAULT '{}'::jsonb,
    state     TEXT        NOT NULL DEFAULT 'open',
    CONSTRAINT alerts_severity_ck CHECK (severity IN ('info', 'warn', 'high')),
    CONSTRAINT alerts_state_ck CHECK (state IN ('open', 'acked', 'closed'))
);
CREATE INDEX IF NOT EXISTS alerts_dedup_idx ON alerts (dedup_key, last_ts DESC);
CREATE INDEX IF NOT EXISTS alerts_ts_idx ON alerts (ts DESC);

-- ------------------------------------------------------------ notifications
-- MON6 的存储形态。D7 只有 `web` 一个渠道（页面就是通知），IM/Telegram 在 D8。
-- 保留 queued/sent/failed/skipped 四态而不是一个布尔：将来接 IM 时，「没发出去」
-- 和「发出去但对方拒收」要能分开，否则重试逻辑会盲发。
CREATE TABLE IF NOT EXISTS notifications (
    id       BIGSERIAL   PRIMARY KEY,
    ts       TIMESTAMPTZ NOT NULL DEFAULT now(),
    alert_id BIGINT,
    channel  TEXT        NOT NULL,               -- web | telegram | email | webhook
    target   TEXT,
    status   TEXT        NOT NULL DEFAULT 'queued',
    note     TEXT,
    CONSTRAINT notifications_status_ck CHECK (status IN ('queued', 'sent', 'failed', 'skipped'))
);
CREATE INDEX IF NOT EXISTS notifications_ts_idx ON notifications (ts DESC);

-- ---------------------------------------------------------------- cancels（D7）
-- 紧急终止器（KS）的存储形态。规格 §2 的「紧急终止器」一行写的是
-- 「`cancels` 表 ＋ **每次 LLM/容器调用前检查 flag**」。
--
-- 四层作用域用 scope 一列表示，而不是四张表：单任务、单分支、整个项目、全系统
-- 是同一个动作作用在不同范围上，判定只需「取最宽的那条生效记录」。
-- active 而不是删除：终止是一次事件，「什么时候被人停掉的」必须留痕（DOC8 要它）。
--
-- 为什么要有 resumed_* 两列而不是把 active 改成 false 了事：恢复也是人的决定，
-- 谁恢复的、什么时候，和谁停了它一样要能回答。
CREATE TABLE IF NOT EXISTS cancels (
    id            BIGSERIAL   PRIMARY KEY,
    ts            TIMESTAMPTZ NOT NULL DEFAULT now(),
    scope         TEXT        NOT NULL,
    target        TEXT        NOT NULL DEFAULT '*',
    actor         TEXT        NOT NULL,
    reason        TEXT        NOT NULL DEFAULT '',
    active        BOOLEAN     NOT NULL DEFAULT true,
    resumed_at    TIMESTAMPTZ,
    resume_actor  TEXT,
    CONSTRAINT cancels_scope_ck CHECK (scope IN ('task', 'branch', 'project', 'system'))
);
CREATE INDEX IF NOT EXISTS cancels_active_idx ON cancels (active, scope, target);

-- ------------------------------------------------------------ 日程（D11 §3.7 ⑧）
-- 规格 §3.7 冻结的是 `APScheduler(SQLAlchemyJobStore) ＋ schedules 表`。这里只保留
-- 后半句：**表是唯一事实来源**，APScheduler 退化成 cron/时区的计算器（见
-- app/scheduler.py 顶部的注释）。理由与 cancels 那次同源——同一个事实存两份账本，
-- 早晚要回答「以哪份为准」，而 JobStore 那份还藏在另一张表里、页面看不见。
--
-- 三个语义写在这里，因为它们决定了「重启之后会发生什么」：
--   * 错过就跳过（`misfire_grace_sec` 之内算准时）：不补跑。一次重启后补跑十条日程
--     会让预算熔断在几秒内连续拒绝十次，而它挡住的其实是一次意外。
--   * `max_concurrent`：同一条日程同时在跑的任务上限，到了就跳过本次，不排队。
--   * `enabled=false` 只停止触发，不删记录：日程的历史和任务的一样要能回答。
CREATE TABLE IF NOT EXISTS schedules (
    id             BIGSERIAL   PRIMARY KEY,
    name           TEXT        NOT NULL,
    title          TEXT        NOT NULL,
    brief          TEXT        NOT NULL DEFAULT '',
    template       TEXT        NOT NULL DEFAULT 'default',
    -- cron 用 5 段 crontab；interval 用 "90s" / "30m" / "2h"
    trigger        TEXT        NOT NULL CHECK (trigger IN ('cron', 'interval')),
    expr           TEXT        NOT NULL,
    timezone       TEXT        NOT NULL DEFAULT 'Asia/Shanghai',
    enabled        BOOLEAN     NOT NULL DEFAULT true,
    misfire_grace_sec INTEGER  NOT NULL DEFAULT 300,
    max_concurrent INTEGER     NOT NULL DEFAULT 1,
    created_by     TEXT        NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    next_run_at    TIMESTAMPTZ,
    last_run_at    TIMESTAMPTZ,
    last_task_id   BIGINT,
    last_error     TEXT,
    CONSTRAINT schedules_name_ck CHECK (length(btrim(name)) > 0),
    CONSTRAINT schedules_expr_ck CHECK (length(btrim(expr)) > 0),
    -- 名字进 URL 参数、进页面按钮，重复了页面就分不清是哪一条；
    -- 约束放在库里，因为 `POST /api/schedules` 的 409 就是靠它兜的。
    CONSTRAINT schedules_name_uq UNIQUE (name),
    -- 「关着的没有下次、开着的一定有」：这条一致性由 app 维护，
    -- 但库里也钉一遍——手工 psql 改错时，出错在写入那一刻而不是在调度那一轮。
    CONSTRAINT schedules_next_run_ck CHECK (
        (enabled AND next_run_at IS NOT NULL) OR (NOT enabled AND next_run_at IS NULL)
    ),
    -- 日程被删时保留它建过的任务：任务的历史不该跟着日程一起消失。
    CONSTRAINT schedules_last_task_fk FOREIGN KEY (last_task_id)
        REFERENCES tasks(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS schedules_due_idx ON schedules (enabled, next_run_at);
-- 上面整张 CREATE TABLE IF NOT EXISTS 对已有表是空操作；给旧库补列靠这一句。
ALTER TABLE schedules ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

-- ⑧ 页的「下次 / 上次 / 正在跑几条」一眼看完的那一列。
CREATE OR REPLACE VIEW mon_schedule_state AS
SELECT s.id, s.name, s.enabled, s.next_run_at, s.last_run_at,
       (s.enabled AND s.next_run_at IS NOT NULL AND s.next_run_at <= now()) AS overdue,
       (SELECT count(*) FROM tasks t
         WHERE t.schedule_id = s.id AND t.status = 'running') AS running_tasks
FROM schedules s;

-- 任务上的外键与反向索引要等 schedules 建好才能加；用 DO 块让整份文件对空卷和
-- 已有卷都幂等（`ADD CONSTRAINT IF NOT EXISTS` 在 PostgreSQL 里没有这个写法）。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tasks_schedule_fk') THEN
        ALTER TABLE tasks ADD CONSTRAINT tasks_schedule_fk FOREIGN KEY (schedule_id)
            REFERENCES schedules(id) ON DELETE SET NULL;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS tasks_schedule_idx ON tasks (schedule_id) WHERE schedule_id IS NOT NULL;

-- ---------------------------------------------------- 调度租约（D11 · 多实例闸门）
-- 只允许一个进程真正触发日程。同一条 due 行被两个调度线程各建一次任务，是「重复执行」
-- 里最贵的一种（两条任务各跑整套模型调用），而 `/schedule` 页上看是两条一模一样的任务。
-- 两实例之间只靠这一行达成共识：持有者每轮把 `expires_at` 推到 now()+两个扫描周期，
-- 另一个实例拿不到租约就只报「备用」，不扫描、不触发。进程崩了也不用手动清：
-- 租约自然过期，活着的实例下一轮就能接手（这是选租约而不是内存锁的原因）。
CREATE TABLE IF NOT EXISTS scheduler_lease (
    id          SMALLINT    PRIMARY KEY CHECK (id = 1),
    holder      TEXT        NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL
);

-- ------------------------------------------------------------ 监控视图（D7）
-- 规格 §3.4：「MON1–MON8 不是 8 个 Agent，而是 events 表 ＋ 4 个 SQL 视图 ＋
-- 一个 1 分钟 cron ＋ alerts/notifications 表」。这四个视图就是那四个。
-- 用 CREATE OR REPLACE 保证整份 schema 可以重复执行（它同时是迁移脚本）。

-- 1) 每个任务现在的健康度：跑了几次、几次没通过、门禁最多转了几轮。
CREATE OR REPLACE VIEW mon_task_health AS
SELECT t.id AS task_id, t.title, t.status, t.stage, t.waiting_approval,
       t.spent_usd, t.budget_usd, t.updated_at,
       (SELECT count(*) FROM runs r WHERE r.task_id = t.id) AS runs,
       (SELECT count(*) FROM runs r WHERE r.task_id = t.id AND r.status <> 'pass') AS bad_runs,
       (SELECT max(g.iteration) FROM gate_runs g WHERE g.task_id = t.id) AS max_iteration
FROM tasks t;

-- 2) 每天的花费。MON4 的成本监控读它。
CREATE OR REPLACE VIEW mon_cost_daily AS
SELECT date_trunc('day', ts) AS day,
       count(*) AS calls,
       coalesce(sum(cost_usd), 0) AS cost_usd,
       coalesce(sum(tokens_in), 0) AS tokens_in,
       coalesce(sum(tokens_out), 0) AS tokens_out,
       avg(latency_ms)::int AS avg_ms,
       max(latency_ms) AS max_ms
FROM spans
GROUP BY 1;

-- 3) 门禁循环的轮次分布。MON3 的「同一循环 ≥8 次」读它。
CREATE OR REPLACE VIEW mon_gate_loops AS
SELECT task_id, stage, iteration,
       count(*) AS runs,
       count(*) FILTER (WHERE result = 'fail') AS fails
FROM gate_runs
GROUP BY 1, 2, 3;

-- 4) 连续失败：按 id 倒序数「最后一次通过之后又跑了几次」。没有窗口函数的话这段
-- 逻辑要写成代码里的循环，而它是纯计数——放 SQL 里短得多，也快得不是一点。
CREATE OR REPLACE VIEW mon_fail_streak AS
SELECT task_id, count(*) AS streak
FROM (
    SELECT task_id, id, status,
           sum(CASE WHEN status = 'pass' THEN 1 ELSE 0 END)
               OVER (PARTITION BY task_id ORDER BY id DESC) AS pass_seen
    FROM runs
) s
WHERE pass_seen = 0
GROUP BY task_id;
