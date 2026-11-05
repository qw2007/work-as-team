-- 群级开关：这个群能不能收到「她发的图」与「她发的语音」。
--
-- 为什么落库而不是环境变量：开关要能在 QQ 里当场改（口令 → 短码 → 命令），
-- 环境变量改一次就得重建容器；而且「哪个群开着」是会被反复调整的状态，
-- 不是部署参数。环境变量保留为**总闸**：设 0 时无论表里写什么都关。
--
-- 没有行 = 关。默认拒绝，开是件显式的事。
CREATE TABLE IF NOT EXISTS group_settings (
    gid         BIGINT      PRIMARY KEY,
    images      BOOLEAN     NOT NULL DEFAULT false,
    voice       BOOLEAN     NOT NULL DEFAULT false,
    voice_daily INT         NOT NULL DEFAULT 3,
    updated_by  TEXT        NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
