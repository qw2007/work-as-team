#!/usr/bin/env bash
# 把每日备份从 cron 换成 systemd timer —— 为什么换，见 docs/backup-drill.md。
#
# cron 在机器关机时**不会补跑**：VPS 夜里关机，03:15 那次就永远消失了，
# 而 `crontab -l` 看着一切正常（2026-10-30 实测：cron 两行都在、日志从未生成）。
# systemd timer 的 `Persistent=true` 会在开机后把错过的那次补上。
#
# 幂等：重复执行只会覆盖 unit 文件并重新 enable。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR=/etc/systemd/system
ON_CALENDAR="${ON_CALENDAR:-*-*-* 03:15:00}"

if [ "$(id -u)" -ne 0 ]; then
  echo "[timer] 需要 root（要写 /etc/systemd/system）" >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "[timer] 这台机器没有 systemd，保持 cron 不动" >&2
  exit 1
fi

cat >"$UNIT_DIR/wat-backup.service" <<EOF
[Unit]
Description=Work as Team: 每日备份（pg_dump + 配置包）
After=docker.service
Wants=docker.service

[Service]
Type=oneshot
WorkingDirectory=$APP_DIR
ExecStart=/usr/bin/env bash $APP_DIR/scripts/backup.sh
# 异地副本是同一个作业的一部分：本地成功、异地失败也算这次没跑完
ExecStart=/usr/bin/env bash $APP_DIR/scripts/offsite-backup.sh
TimeoutStartSec=1800
EOF

cat >"$UNIT_DIR/wat-backup.timer" <<EOF
[Unit]
Description=Work as Team: 每天 03:15 备份（关机时开机补跑）

[Timer]
OnCalendar=$ON_CALENDAR
# 关键一行：错过的那次在开机后补跑，而不是跳过
Persistent=true
# 开机 10 分钟内也补一次：机器整天开关机时，仍能保证每天至少一份
OnBootSec=10min
RandomizedDelaySec=0
Unit=wat-backup.service

[Install]
WantedBy=timers.target
EOF

# cron 那份要撤掉，否则同一时刻跑两遍（pg_dump 并发不是坏事，但「两套调度」会让
# 排查时说不清到底谁在跑）。文件改名留档，不删除。
if [ -f /etc/cron.d/wat-backup ]; then
  mv /etc/cron.d/wat-backup "/etc/cron.d/wat-backup.disabled-$(date +%Y%m%d%H%M)"
  echo "[timer] 已停用 /etc/cron.d/wat-backup"
fi

systemctl daemon-reload
systemctl enable --now wat-backup.timer
echo "[timer] 已装 wat-backup.timer（$ON_CALENDAR，Persistent=true + OnBootSec=10min）"
systemctl list-timers wat-backup.timer --no-pager || true

# 立刻跑一次当自检：失败会以非零退出，不要吞掉
echo "[timer] 立刻跑一次自检…"
systemctl start wat-backup.service
sleep 1
systemctl is-active wat-backup.service >/dev/null 2>&1 && echo "[timer] 自检任务还在跑（正常，等 backup.sh 结束）"
ls -la "${BACKUP_HOST_DIR:-/root/backups}" 2>/dev/null | tail -3 || true
