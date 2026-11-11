#!/usr/bin/env bash
# 每小时一次只备数据库（RPO 从 24h 降到 1h）。
#
# 为什么与 backup.sh 分开：
#   - 日备要连 .env 与 config 一起打包（几 MB，且那些东西一天变不了几次）；
#   - 小时级要的是「数据少丢」，只有 pg_dump 值得这么勤。
# 文件名用 hourly- 前缀，**故意不匹配** backup.sh 的 'wat-*.dump' 清理规则，
# 两套保留策略互不干扰（日备 14 份、小时备 48 份 ≈ 3 天 ≈ 70 MB）。
#
# 用法：
#   scripts/backup-hourly.sh              # 正常跑
#   KEEP_HOURLY=24 scripts/backup-hourly.sh
set -euo pipefail

cd "$(dirname "$0")/.." || exit 1
KEEP_HOURLY="${KEEP_HOURLY:-48}"
DEST="${DEST:-/root/backups}"
STAMP="$(date +%Y%m%d-%H)"
DB_USER="${POSTGRES_USER:-wat}"
DB_NAME="${POSTGRES_DB:-wat}"

mkdir -p "$DEST"

tmp="$DEST/.hourly-$STAMP.dump.part"
out="$DEST/hourly-$STAMP.dump"

# 先写临时名再改名：中途失败不会留下一个「看起来是备份」的半个文件。
if ! docker compose exec -T postgres pg_dump -U "$DB_USER" -Fc "$DB_NAME" > "$tmp"; then
  rm -f "$tmp"
  echo "[hourly] pg_dump 失败 $(date -Is)" >&2
  exit 1
fi
chmod 600 "$tmp"
mv -f "$tmp" "$out"

# 只留最近 KEEP_HOURLY 份（末尾 || true：没有可删文件时 ls 返回 2，
# set -e + pipefail 会把「清理这一步」判成整次失败）
ls -1t "$DEST"/hourly-*.dump 2>/dev/null | tail -n +$((KEEP_HOURLY + 1)) | xargs -r rm -f || true

echo "[hourly] ok $(date -Is) -> $out ($(stat -c %s "$out") bytes, keep $KEEP_HOURLY)"
