# 备份恢复演练：怎么做、怎么判、实测数字

`scripts/backup.sh` 每天 03:15 跑一次（**systemd timer `wat-backup.timer`**，见文末「为什么从 cron 换成 timer」），产出
`/root/backups/wat-<stamp>.dump`（`pg_dump -Fc`）与 `config-<stamp>.tgz`（`.env`、
`docker-compose.yml`、`config/*.yaml`），本地保留 30 天；03:30 的
`scripts/upload-offsite.sh` 再把这两份传到 OSS（bucket `wat-backup-<你的bucket>`，前缀
`offsite/wat/`，远端保留 30 天）。

**「备份脚本退出码 0」不等于「备份能恢复」**。`scripts/restore-drill.sh` 补的就是这一段：

```bash
ssh root@<vps-ip>
cd /root/work-as-team
scripts/restore-drill.sh            # 缺省用 /root/backups 里最新的 dump
scripts/restore-drill.sh /root/backups/wat-20260101-000000.dump   # 或指定某一份
```

它做四件事，任何一步不通过都该停下来查：

1. 建一个临时库 `wat_drill_<epoch>`（不碰线上 `wat`），`pg_restore --no-owner` 恢复进去；
2. 逐表对账行数（`tasks runs decisions gate_runs alerts schedules`）；
3. 用 app 镜像、以 `DATABASE_URL` 指向**恢复库**读一遍（`db.recent_tasks()` / `db.queue_depth()`），
   证明 app 自己的 SQL 能在恢复库上跑通，而不只是 `psql` 能连；
4. 用 `trap` 删掉临时库，并列出 config 包里的路径（`.env` / compose / `config/*.yaml`）。

## 实测（2026-10-26，121.41.195.96）

```
tasks      live=6      restored=6
runs       live=54     restored=54
decisions  live=47     restored=47
gate_runs  live=223    restored=223
alerts     live=6      restored=1      ← 备份后新产生的 5 条，属预期
schedules  live=0      restored=0
tables: alerts, artifacts, cancels, decisions, events, gate_runs, notifications, runs
最近任务: [(6, 'done'), (5, 'cancelled'), (4, 'failed')]
队列深度: {'waiting_approval': 1, 'failed': 3, 'cancelled': 1, 'done': 1}
config 包可解: .env / docker-compose.yml / config/{tiers,litellm,providers.env,policies,gates}.yaml
```

`alerts` 差 5 条是时间差，不是丢失；其余五张表逐行相等。

## 顺手修掉的三处「只在 Linux 上失败」

1. 容器里 `psql` 输出是 `\r\n`，`grep -qv '^$'` 永远成立 → 缺表时照样查，把结尾变成失败。
   现在统一 `tr -d '\r'`。
2. 缺表时 `count(*)` 返回的是报错文字，喂给 `max()` 会崩。现在先 `grep -oE '^[0-9]+$'`
   判断是不是数字，不是就打印「缺表」而不是假失败。
3. `pg_restore --if-exists` 必须配 `--clean`，否则直接退出。这里目标是空库，两个都不需要。

## 判读口径

- 只要有一张表 `restored` 明显小于 `live`，先看是不是**备份之后新写的数据**（看 stamp 与
  `live` 行的时间戳），再怀疑备份完整性。
- 「配置包可解」只证明 tar 能列目录；真要演练配置恢复，是把包解到另一台机器再 `compose up`，
  那属于换机演练，不在本脚本范围。
- 恢复库名带 epoch，脚本失败时可能残留 `wat_drill_*`；`psql -d postgres -c '\l'` 看一眼再删。

## 为什么从 cron 换成 timer（2026-10-30 实测）

VPS 夜里关机，`/etc/cron.d/wat-backup` 里两行明明都在（03:15 本地、03:30 异地），
但 `/var/log/wat-backup.log` **从来没生成过**——cron 在机器关着的那段时间不会补跑，
而 `crontab -l` 看着一切正常。这就是「有 cron ≠ 有备份」。

换法（幂等，`scripts/install-backup-timer.sh`）：

```bash
sudo bash scripts/install-backup-timer.sh
```

- `wat-backup.service`：`backup.sh` 与 `offsite-backup.sh` 顺序执行，任一失败都算这次没跑完；
- `wat-backup.timer`：`OnCalendar=*-*-* 03:15:00` + **`Persistent=true`**（关机错过的那次开机补跑）
  + `OnBootSec=10min`（机器整天开关机时每天仍至少一份）；
- 原来的 `/etc/cron.d/wat-backup` 被改名成 `.disabled-<时间戳>` 留档，不删。

**怎么验**：`systemctl list-timers wat-backup.timer` 有下次触发；`/health` 里的
`components.backup` 会报「最新 wat-*.dump，X 小时前」，超过 `BACKUP_MAX_AGE_H`（默认 26）就 degraded。