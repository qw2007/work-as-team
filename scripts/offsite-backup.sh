#!/usr/bin/env bash
# 把 /root/backups 传到 OSS，并删掉 30 天前的远端副本。
#
# 由 cron 在每日本地备份（scripts/backup.sh，03:15）之后调用。也可手动跑：
#   BUCKET=wat-backup-xxxx scripts/offsite-backup.sh
#
# 依赖：/root/.ossutilconfig（由 setup-offsite.sh 生成）。凭据只落在服务器上。
set -euo pipefail

BUCKET="${BUCKET:-}"
if [ -z "$BUCKET" ]; then
  echo "[offsite] 跳过：没配 BUCKET（本地备份照常）"
  exit 0
fi
SRC="${SRC:-/root/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
OSSUtil="${OSSUtil:-ossutil}"
PREFIX="wat/"

[ -f /root/.ossutilconfig ] || { echo "[offsite] 缺 /root/.ossutilconfig，先跑 setup-offsite.sh" >&2; exit 1; }
[ -d "$SRC" ] || { echo "[offsite] 源目录不存在：$SRC" >&2; exit 1; }

# 1) 上传（--update 只传比远端新的，重跑不重传）
"$OSSUtil" cp -r "$SRC/" "oss://$BUCKET/$PREFIX" --update -f
echo "[offsite] uploaded $(date -Is)"

# 2) 远端只留 KEEP_DAYS 天：文件名里的 YYYYMMDD 拿来和截止日比字符串
CUTOFF="$(date -d "-${KEEP_DAYS} days" +%Y%m%d)"
"$OSSUtil" ls "oss://$BUCKET/$PREFIX" 2>/dev/null | awk -v cutoff="$CUTOFF" '
  /oss:\/\/.*\/[^/]+$/ {
    url = $NF
    n = split(url, parts, "/")
    name = parts[n]
    # name 形如 wat-20260101-000000.dump / config-20261025-210427.tgz
    if (match(name, /-[0-9]{8}-/)) {
      stamp = substr(name, RSTART + 1, 8)
      if (stamp != "" && stamp < cutoff) print url
    }
  }' | while read -r url; do
  [ -n "$url" ] || continue
  "$OSSUtil" rm "$url" -f >/dev/null
  echo "[offsite] removed old: $url"
done

echo "[offsite] ok $(date -Is) (keep ${KEEP_DAYS}d)"
