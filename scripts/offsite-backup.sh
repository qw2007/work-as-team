#!/usr/bin/env bash
# 把 /root/backups 传到 OSS，并删掉 30 天前的远端副本。
#
# 由 systemd 在每日本地备份（scripts/backup.sh，03:15）之后调用。也可手动跑：
#   BUCKET=wat-backup-xxxx scripts/offsite-backup.sh
#
# 依赖：/root/.ossutilconfig（由 setup-offsite.sh 生成）。凭据只落在服务器上。
#
# 为什么无论如何都写一份状态戳 `${SRC}/.offsite.json`：
#   「没配 BUCKET 就跳过、还返回 0」意味着 `systemctl status wat-backup` 永远是绿的，
#   而异地那份从来没存在过。这种「静默成功」只有把它变成一条可读的状态，
#   `/health` 的 offsite 组件才有东西可看（见 app/main.py 的 `_offsite()`）。
set -euo pipefail

SRC="${SRC:-/root/backups}"
BUCKET="${BUCKET:-}"
KEEP_DAYS="${KEEP_DAYS:-30}"
OSSUtil="${OSSUtil:-ossutil}"
PREFIX="wat/"
STAMP="${SRC}/.offsite.json"

# 手动跑（`bash scripts/offsite-backup.sh`）时 systemd 不会替我们加载 EnvironmentFile，
# BUCKET 因此为空、状态戳被写成「没配」——2026-11-12 就这么把一份好好的异地备份
# 记成了「只有本机一份」（/health 跟着 degraded）。状态戳只能反映真实状态，
# 所以这里回落到 env 文件。
ENVFILE="${ENVFILE:-/etc/wat-backup.env}"
_hint() {  # 从 EnvironmentFile 读回一个值
  [ -r "$ENVFILE" ] || return 0
  sed -n "s/^$1=//p" "$ENVFILE" | tail -1 | tr -d '\r' | sed "s/^[\"']//; s/[\"']$//"
}
if [ "$BUCKET" = "" ]; then
  BUCKET="$(_hint BUCKET)"
  if [ "$BUCKET" != "" ]; then
    KEEP_DAYS="$(_hint KEEP_DAYS)"
    KEEP_DAYS="${KEEP_DAYS:-30}"
    echo "[offsite] BUCKET 取自 $ENVFILE（手动跑没带环境变量）"
  fi
fi

# 状态戳只写本机、不进备份包（文件名带点，backup.sh 的清理 glob 也不认它）。
stamp() {  # $1=state  $2=detail  $3=ok(true/false)
  python3 - "$STAMP" "$1" "$2" "$3" <<'PY' || echo "[offsite] 状态戳写不进去：$STAMP" >&2
import json, sys, time
path, state, detail, ok = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "true"
payload = {"state": state, "detail": detail, "ok": ok, "at": int(time.time())}
with open(path + ".tmp", "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
    fh.write("\n")
import os
os.replace(path + ".tmp", path)
PY
}

if [ "$BUCKET" = "" ]; then
  echo "[offsite] 跳过：没配 BUCKET（本地备份照常）—— 这就是「只有一份备份」的状态"
  # 返回 0：本地那一半是好的，不该让 systemd 把整个 wat-backup 判红。
  # 「异地没做」这件事由 /health 的 offsite 组件负责说出来。
  stamp unconfigured "没配 BUCKET（$ENVFILE 里也没有）：备份只在本机 /root/backups 一份" false
  exit 0
fi

[ -f /root/.ossutilconfig ] || {
  echo "[offsite] 缺 /root/.ossutilconfig，先跑 setup-offsite.sh" >&2
  stamp failed "缺 /root/.ossutilconfig" false
  exit 1
}
[ -d "$SRC" ] || {
  echo "[offsite] 源目录不存在：$SRC" >&2
  stamp failed "源目录不存在：$SRC" false
  exit 1
}

# 1) 上传（--update 只传比远端新的，重跑不重传）
#    hourly-* 排除在外：它们每小时一份，全推的话 30 天 ≈ 720 个对象，
#    而小时级快照的价值只在「当天最早那一份」。下面单独推每天的第一份。
if ! "$OSSUtil" cp -r "$SRC/" "oss://$BUCKET/$PREFIX" --update -f --exclude "hourly-*"; then
  echo "[offsite] 上传失败" >&2
  stamp failed "ossutil cp 失败（看日志）" false
  exit 1
fi
echo "[offsite] uploaded $(date -Is)"

# 1b) hourly：每天只推最早的一份（00 点那份可能不存在，取当天最小 HH）
for day in $(ls -1 "$SRC" | grep -oE '^hourly-[0-9]{8}' | cut -d- -f2 | sort -u); do
  first="$(ls -1 "$SRC"/hourly-"$day"-*.dump 2>/dev/null | sort | head -1)"
  [ -n "$first" ] || continue
  if "$OSSUtil" cp -f "$first" "oss://$BUCKET/$PREFIX" >/dev/null 2>&1; then
    echo "[offsite] hourly first-of-day: $(basename "$first")"
  else
    echo "[offsite] hourly 上传失败：$first" >&2
  fi
done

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

FILES="$(ls -1 "$SRC" | grep -vc '^\.' || true)"

# 3) 远端同一天里除「本机保留的第一份」外的 hourly 删掉
#    判据用**本机**的文件名，不用远端最小值：远端可能还留着更早小时的陈旧对象，
#    拿远端算最小值会把刚上传的「本机第一份」当成多余的删掉（2026-11-24 踩过一次）。
KEEP_LIST="$(mktemp)"
trap 'rm -f "$KEEP_LIST"' EXIT
for day in $(ls -1 "$SRC" | grep -oE '^hourly-[0-9]{8}' | cut -d- -f2 | sort -u); do
  ls -1 "$SRC"/hourly-"$day"-*.dump 2>/dev/null | sort | head -1 | xargs -r -n1 basename >> "$KEEP_LIST"
done
"$OSSUtil" ls "oss://$BUCKET/$PREFIX" 2>/dev/null | awk -v keepfile="$KEEP_LIST" '
  BEGIN { while ((getline line < keepfile) > 0) keep[line] = 1 }
  /oss:\/\/.*\/hourly-[0-9]{8}-[0-9]{2}\.dump$/ {
    url = $NF
    n = split(url, parts, "/")
    if (!(parts[n] in keep)) print url
  }' | while read -r url; do
  [ -n "$url" ] || continue
  "$OSSUtil" rm "$url" -f >/dev/null 2>&1
  echo "[offsite] removed extra hourly: $url"
done

stamp ok "已上传到 oss://$BUCKET/$PREFIX（本机 $FILES 个文件，远端留 ${KEEP_DAYS} 天）" true
echo "[offsite] ok $(date -Is) (keep ${KEEP_DAYS}d)"
