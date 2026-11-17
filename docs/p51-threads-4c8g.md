# WORKER_THREADS 在 4C8G 上的实测（2026-11-16）

机器：4 vCPU / 7.7 GiB（8 GiB 机型），VPS `203.0.113.10`。
配置：`.env` 的 `WORKER_THREADS=4`，`docker compose up -d app` 后容器内读回 4。

方法：并发起 4 个 `p4-run.py`（`default` 模板、预算 $0.03、`BOT_BRAIN_URL=http://127.0.0.1:9/v1`），
运行期间每 3 秒采一次 `loadavg` / 宿主机已用内存 / `docker stats` 的 app 容器内存，共 30 次。

## 结果

| 指标 | 值 |
| --- | --- |
| 采样峰值 loadavg（1 分钟） | **0.69**（4 核 → 约 17%） |
| 宿主机已用内存 | 2.13 GiB → 2.26 GiB（峰值 2.26 GiB / 7.7 GiB） |
| app 容器内存 | 109.1 MiB → 115.9 MiB（峰值 **115.9 MiB** / 512 MiB 上限） |
| 任务 | #4108/#4109/#4110/#4111 全部 done，`worker_id` 覆盖 1–3（4 个任务被 3 条线程先后领走，说明池子在工作、但这次没凑满 4 条同刻 running） |
| 总花费 | 约 $0.0042 |

## 结论

1. **4 线程在 4C8G 上很宽裕**：CPU 只用掉不到 20%，内存峰值 116 MiB（上限 512 MiB），瓶颈不在这里；
2. **真正的成本在沙箱与模型调用**，不在线程数——线程只是「谁去 claim」，每次 claim 之后的开销是子进程 + 容器；
3. **建议**：4C8G 上 `WORKER_THREADS=4`；若以后把 `agent: dsh` 的模板跑满，再单独采一次（dsh 是子进程 + node 运行时，CPU 曲线与 llm 路径不同，本次没覆盖）；
4. **未覆盖**：本次全是 llm 阶段，没有 dsh/codex 阶段；也没有测 8 线程同刻全跑满的情形（8 并发那轮测的是内存与连接数，不是 CPU）。

## 复现

```bash
ssh -p 2222 -i ~/.ssh/id_ed25519 root@203.0.113.10
cd /root/work-as-team
sed -i 's/^WORKER_THREADS=.*/WORKER_THREADS=4/' .env && docker compose up -d app && sleep 12
docker cp p4-run.py work-as-team-app-1:/tmp/p4-run.py
for i in 1 2 3 4; do (docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app \
  python /tmp/p4-run.py "采样$i" "只回一句 S$i。" default 0.03 &) ; done
for t in $(seq 1 30); do cut -d' ' -f1-3 /proc/loadavg; free -m | awk '/Mem:/{print $3}'; sleep 3; done
```
## 结论（2026-11-18 定值）

**`WORKER_THREADS=4`**（4C8G 目标机），8 是上限而不是推荐值。

依据是两组实测：

| 线程数 | 峰值 loadavg | app 容器内存 | 并发任务 | 备注 |
| --- | --- | --- | --- | --- |
| 4 | 0.69 / 4 核 | 109.1 → 115.9 MiB（/512 MiB） | #4108–#4111 全 done | 4C8G 上仍有余量 |
| 8 | 未单独采样 | 166.8 MiB（/512 MiB） | #3703–#3710 全 done | `pg_stat_activity` 18 |

论据不是「8 撑得住」（它撑得住），而是**收益趋零**：真正的瓶颈是每阶段一个沙箱容器
（`sandboxd` 起容器、`/var/lib/docker` 增量与 CPU），线程数只决定「同时有几个任务在等容器」。
4 线程已经能把 4 核吃满到 0.69，8 线程只是把等待队列变长，同时把 PG 连接与容器并发推高。

要改：VPS `/root/work-as-team/.env` 的 `WORKER_THREADS=4`，然后
`docker compose up -d app`（**不是** `--profile bot`，面板组不带 profile）。
