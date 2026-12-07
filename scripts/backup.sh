#!/usr/bin/env bash
# 服务器每日备份：数据库 + 配置/密钥 +（可选）工作区。
#
# 用法（在 /root/work-as-team 下或任意位置，脚本会自己 cd 过去）：
#   scripts/backup.sh                     # 只备份数据库与配置
#   INCLUDE_WORKSPACES=1 scripts/backup.sh  # 连工作区一起打（可能几百 MB）
#   KEEP=30 scripts/backup.sh             # 改保留份数（默认 14）
#
# 恢复命令写在 work-as-team-plan-design/docs/runbook-m4.md，别凭记忆还原。
set -euo pipefail

cd "$(dirname "$0")/.." || exit 1
KEEP="${KEEP:-14}"
DEST="${DEST:-/root/backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
DB_USER="${POSTGRES_USER:-wat}"
DB_NAME="${POSTGRES_DB:-wat}"

mkdir -p "$DEST"

# 1) 数据库：custom format，恢复时可以只挑一张表
docker compose exec -T postgres pg_dump -U "$DB_USER" -Fc "$DB_NAME" > "$DEST/wat-$STAMP.dump"

# 2) 配置与密钥。.env 只有服务器这一份，丢了等于 Key 与登录口令一起丢。
tar -czf "$DEST/config-$STAMP.tgz" .env docker-compose.yml config docs prompts templates

# 3) 工作区（产物与日志，体积随任务增长；默认不备，按需打开）
if [ "${INCLUDE_WORKSPACES:-0}" = "1" ]; then
  tar -czf "$DEST/workspaces-$STAMP.tgz" workspaces
fi

chmod 600 "$DEST"/*-"$STAMP".*

# 4) 只留最近 KEEP 份
for pattern in 'wat-*.dump' 'config-*.tgz' 'workspaces-*.tgz'; do
  # 末尾的 `|| true` 是必需的：没有这个模式的文件时 `ls` 返回 2，而 set -e + pipefail
  # 会让整次备份在「清理」这一步以 2 收场——dump 明明已经成功，systemd 却报失败。
  ls -1t "$DEST"/$pattern 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f || true
done

echo "[backup] ok $(date -Is) -> $DEST (keep $KEEP)"
