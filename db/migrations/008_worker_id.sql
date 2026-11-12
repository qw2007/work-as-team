-- P5.1 并行 worker：任务上记下「是谁在跑它」。
--
-- 为什么要有这一列：并行之后，「这个任务卡在 running，是 worker 崩了还是正在跑」
-- 不能再靠「进程只有一个」去推断。worker_id 让看板与日志能对上号；
-- 它不参与领取逻辑（领取靠 FOR UPDATE SKIP LOCKED），只是账。
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS worker_id TEXT;

COMMENT ON COLUMN tasks.worker_id IS
  'claim 它的 worker 线程名（wat-worker-N）；只用于「谁在跑」的追溯，不参与调度';
