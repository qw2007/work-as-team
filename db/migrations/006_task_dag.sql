-- 006: 任务图（父/子、依赖、规划结果、阶段子集）
--
-- 这一迁移只为 P4 服务：讨论里的契约可以被拆成几块活，每块是一条 tasks 行，
-- 子任务继承父任务的模板与工作目录，但只跑 stage_scope 里那几段。
-- 四列都可空——旧任务不需要回填，取值为 NULL 就等于「不是子任务、没依赖、没规划」。

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS parent_id    BIGINT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS depends_on   BIGINT[] NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS plan         JSONB;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS stage_scope  TEXT[];

CREATE INDEX IF NOT EXISTS tasks_parent_idx ON tasks (parent_id);

-- 依赖用一个 GIN 索引：worker 每轮都会问「这条的其他依赖都 done 了吗」。
CREATE INDEX IF NOT EXISTS tasks_depends_idx ON tasks USING GIN (depends_on);
