-- 运行时开关：库优先、env 兜底。
--
-- 为什么要有这张表：`INTAKE_ENABLED` / `SUBMIT_ENABLED` / 日配额这些值以前只活在 `.env`，
-- 想改就得 ssh 上去编辑文件再 `up -d`（重启 app 会把正在跑的任务判成「进程重启中断」）。
-- 把它们搬进库：改一行、下一次读就生效，不碰 `.env`、不重启容器。
--
-- 只放**非密钥**的开关。`.env` 里的密钥（BOT_TOKEN / LITELLM_MASTER_KEY / WEB_PASSWORD）
-- 永远不进这张表，面板只显示「已设置」。
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by TEXT NOT NULL DEFAULT '*'
);
