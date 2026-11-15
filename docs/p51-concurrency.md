# P5.1 并行池：真并发压测（2026-11-15）

> 目的：证明 `WORKER_THREADS` 不是摆设——同一进程里的两个 worker 线程能**同时**领走两个任务，各自独立跑完、互不串写。

## 配置

| 位置 | 值 |
| --- | --- |
| VPS `.env:67` | `WORKER_THREADS=2` |
| `docker-compose.yml:319` | `WORKER_THREADS: ${WORKER_THREADS:-1}` |
| 容器内读回 | `from app import worker; worker.WORKER_THREADS` → **2** |

## 压测方式

同一 ssh 会话里并发起两个 `p4-run.py`（模板 `default`，预算 `$0.05`，`BOT_BRAIN_URL=http://127.0.0.1:9/v1`）：

```bash
( app python /tmp/p4-run.py "并发A" "只回一句 A。" default 0.05 > /tmp/a.log 2>&1 &
  app python /tmp/p4-run.py "并发B" "只回一句 B。" default 0.05 > /tmp/b.log 2>&1 &
  wait )
```

## 实测结果

| 任务 | worker | 状态 | 花费 | 创建 | 结束 | 产物 |
| --- | --- | --- | --- | --- | --- | --- |
| #3669 | `wat-worker-1` | done | $0.0003 | 12:23:25 | 12:23:34 | 1 × goal.md |
| #3670 | `wat-worker-2` | done | $0.0004 | 12:23:29 | 12:23:49 | 1 × goal.md |

**时间重叠窗口 12:23:29–12:23:34**：两个任务同时处于 running，分别落在两个不同线程上——这是「真并发」，不是「排队轮流跑」。

两条补充：

1. **没有串写**：两次运行各自写入 `workspaces/task-3669/` 与 `workspaces/task-3670/`，`artifacts` 各 1 行、`notes/` 各自有 `contract.md` 与 `handoff-goal.md`。
2. **花费未放大**：合计 `$0.0007`，与串行单任务同量级（并发不改变单任务成本）。

## 边界（这次没覆盖的）

- **只测了 2 并发**：`WORKER_THREADS` 上限是 8（`app/worker.py:102` 的 `min(..., 8)`），8 并发的内存与 SQLite/PG 连接数压力没测；
- **没测冲突路径**：两个任务都被急停、或两个任务同时命中同一门禁配置时，`claim_task` 的行锁行为没单独验证（本次是自然并发）；
- **4C8G 上限**：4 核机器上 2 线程已经占满半数核心，3+ 线程的收益要另测（dsh 阶段是子进程 + 沙箱容器，压的是 CPU 和内存不是线程数）。

## 复现

```bash
ssh -p 2222 -i ~/.ssh/id_ed25519 root@203.0.113.10
cd /root/work-as-team
docker cp p4-run.py work-as-team-app-1:/tmp/p4-run.py
( docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app \
    python /tmp/p4-run.py "并发A" "只回一句 A。" default 0.05 > /tmp/a.log 2>&1 &
  docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app \
    python /tmp/p4-run.py "并发B" "只回一句 B。" default 0.05 > /tmp/b.log 2>&1 &
  wait )
docker compose exec -T postgres psql -U wat -d wat -At \
  -c "select id, worker_id, status, round(spent_usd::numeric,4) from tasks order by id desc limit 4"
```
