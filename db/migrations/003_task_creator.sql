-- 谁建的（B1）：此前只有 `schedule_id`，于是「人从 QQ 建的」与「cron 建的」
-- 在库里长得一模一样——推送要发给谁、这个人今天建了几个、出了事找谁，
-- 三个问题都只能靠猜。
--
-- 存字符串而不是外键：`created_by` 的值是 `qq:100000000` / `web:王谦` / `cron`
-- 这类**身份别名**，人不在库里也没有表可比。真正要按列查的只有
-- 「这个人最近建了几个」和「这个任务是谁的」，两条都只要这一个列。
--
-- NOT NULL DEFAULT '' 是为了让旧行合法：不写 DEFAULT 就得先回填再 ALTER，
-- 而回填什么都是编的（那时候根本没人记）。
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS created_by TEXT NOT NULL DEFAULT '';

-- 限额查询是 `WHERE created_by = %s AND created_at > now() - interval`，
-- 正是这个复合索引的形状；反过来的顺序（created_at 在前）用不上它。
CREATE INDEX IF NOT EXISTS tasks_created_by_idx ON tasks (created_by, created_at);
