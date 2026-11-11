#!/usr/bin/env bash
# 装每小时数据库备份（scripts/backup-hourly.sh）。
#
# 为什么另立一个 timer，而不是把日备改成每小时：
#   - 日备还打包 .env / config / prompts（几 MB），那些东西一天变不了几次；
#   - 数据真正会丢的是库里的行，pg_dump 每小时一次才值这个价（1.4 MB/份）。
# 两者的保留策略互不干扰：日备按 'wat-*.dump' 留 14 份，小时备按 'hourly-*.dump' 留 48 份。
#
# 幂等：重复执行只覆盖 unit 文件并重新 enable。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR=/etc/systemd/system
ON_CALENDAR="${ON_CALENDAR:-hourly}"
KEEP_HOURLY="${KEEP_HOURLY:-48}"

if [ "$(id -u)" -ne 0 ]; then
  echo "[hourly] 需要 root（要写 /etc/systemd/system）" >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "[hourly] 这台机器没有 systemd，别装" >&2
  exit 1
fi

cat >"$UNIT_DIR/wat-backup-hourly.service" <<EOF
[Unit]
Description=Work as Team: 每小时数据库备份（只 pg_dump）
After=docker.service
Wants=docker.service

[Service]
Type=oneshot
WorkingDirectory=$APP_DIR
Environment=KEEP_HOURLY=$KEEP_HOURLY
ExecStart=/usr/bin/env bash $APP_DIR/scripts/backup-hourly.sh
TimeoutStartSec=600
EOF

cat >"$UNIT_DIR/wat-backup-hourly.timer" <<EOF
[Unit]
Description=Work as Team: 每小时数据库备份（关机时开机补跑一次）

[Timer]
OnCalendar=$ON_CALENDAR
# 与日备同样的理由：VPS 夜里会关机，错过的点在开机后补
Persistent=true
# 打散一分钟，免得正好撞上整点的健康检查与 digest
RandomizedDelaySec=60
Unit=wat-backup-hourly.service

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now wat-backup-hourly.timer
echo "[hourly] 已装 wat-backup-hourly.timer（$ON_CALENDAR，保留 $KEEP_HOURLY 份）"
systemctl list-timers wat-backup-hourly.timer --no-pager || true

echo "[hourly] 立刻跑一次自检…"
systemctl start wat-backup-hourly.service
sleep 2
systemctl status wat-backup-hourly.service --no-pager --lines=5 || true
ls -lht /root/backups/hourly-*.dump 2>/dev/null | head -3 || true
