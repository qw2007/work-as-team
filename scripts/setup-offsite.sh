#!/usr/bin/env bash
# 一次性配置：把 OSS 异地备份接上，并装 cron。
#
# 用法（在 VPS 上，凭据只在这条命令里出现一次，随后落到 /root/.ossutilconfig）：
#   scripts/setup-offsite.sh <bucket> <endpoint> <access-key-id> <access-key-secret>
# 例：
#   scripts/setup-offsite.sh wat-backup-abc123 oss-cn-hangzhou-internal.aliyuncs.com \
#       LTAI5tXXXXsecretid XXXXsecretvalueXXXX
#
# 要求：RAM 子账号只有该 bucket 的 PutObject / ListObjects / DeleteObject 权限。
set -euo pipefail

BUCKET="${1:?bucket}"; ENDPOINT="${2:?endpoint}"; AK_ID="${3:?AccessKeyId}"; AK_SECRET="${4:?AccessKeySecret}"
cd "$(dirname "$0")/.." || exit 1
OSSUtil="ossutil"

if ! command -v "$OSSUtil" >/dev/null 2>&1; then
  echo "[setup] 装 ossutil …"
  curl -fsSL -o /tmp/ossutil https://gosspublic.alicdn.com/ossutil/1.7.18/ossutil64
  chmod +x /tmp/ossutil
  mv /tmp/ossutil /usr/local/bin/ossutil
fi

cat >/root/.ossutilconfig <<EOF
[Credentials]
language=CH
endpoint=$ENDPOINT
accessKeyID=$AK_ID
accessKeySecret=$AK_SECRET
EOF
chmod 600 /root/.ossutilconfig

echo "[setup] 试传一个文件验证权限 …"
echo "probe $(date -Is)" >/tmp/oss-probe.txt
if ! ossutil cp /tmp/oss-probe.txt "oss://$BUCKET/wat/" -f >/dev/null; then
  echo "[setup] 失败：检查 endpoint 是否用内网地址、bucket 名、RAM 权限（PutObject/ListObjects/DeleteObject）" >&2
  exit 1
fi
ossutil rm "oss://$BUCKET/wat/oss-probe.txt" -f >/dev/null && rm -f /tmp/oss-probe.txt
echo "[setup] 权限 OK"

grep -q 'offsite-backup.sh' /etc/cron.d/wat-backup 2>/dev/null && {
  echo "[setup] cron 已存在，未重复安装"; exit 0; }
cat >>/etc/cron.d/wat-backup <<EOF
30 3 * * * root BUCKET=$BUCKET /root/work-as-team/scripts/offsite-backup.sh >> /var/log/wat-backup.log 2>&1
EOF
chmod 644 /etc/cron.d/wat-backup
echo "[setup] 已装 cron：每天 03:15 本地备份 → 03:30 传 OSS，远端保留 30 天"
echo "[setup] 手动验一次：BUCKET=$BUCKET /root/work-as-team/scripts/offsite-backup.sh"
