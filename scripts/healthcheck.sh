#!/usr/bin/env bash
# 外部自检：每 5 分钟由 cron 调一次（/etc/cron.d/wat-health）。
#
# 为什么要有它：/health 是 app 自己的说法，「app 自己说自己挂了」这件事
# 只有外部来问才算数。这里只做三件事——问一次、超时就记 DOWN、
# degraded 非空就记 DEGRADED（有 ALERT_WEBHOOK_URL 时顺手推一条）。
#
# 退出码：0 正常；1 打不通或 status 不是 ok。cron 只把它记成日志，
# 真正的「有人知道」靠日志 + webhook，不靠退出码。
set -uo pipefail

BASE="${HEALTH_URL:-http://127.0.0.1:8010/health}"
LOG="${HEALTH_LOG:-/root/work-as-team/logs/healthcheck.log}"
KEEP="${HEALTH_LOG_KEEP:-2000}"

mkdir -p "$(dirname "$LOG")"

body=$(curl -fsS -m 8 "$BASE" 2>/dev/null)
if [ -z "$body" ]; then
    echo "$(date -Is) DOWN 连不上 $BASE" >>"$LOG"
    tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
    exit 1
fi

degraded=$(printf '%s' "$body" | python3 -c \
    'import json,sys; d=json.load(sys.stdin).get("degraded") or []; print("; ".join(map(str,d)))' 2>/dev/null)
status=$(printf '%s' "$body" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("status") or "")' 2>/dev/null)

if [ -n "$degraded" ]; then
    echo "$(date -Is) DEGRADED $degraded" >>"$LOG"
    if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
        payload=$(printf '{"text":"wat degraded: %s"}' "$degraded")
        curl -fsS -m 8 -X POST -H 'content-type: application/json' \
            -d "$payload" "$ALERT_WEBHOOK_URL" >/dev/null 2>&1 || true
    fi
    rc=1
elif [ "$status" != "ok" ]; then
    echo "$(date -Is) BAD status=${status:-空} $body" >>"$LOG"
    rc=1
else
    rc=0
fi

tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit "$rc"
