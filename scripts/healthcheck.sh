#!/usr/bin/env bash
# 外部自检：每 5 分钟由 cron 调一次（/etc/cron.d/wat-health）。
#
# 为什么要有它：/health 是 app 自己的说法，「app 自己说自己挂了」这件事
# 只有外部来问才算数。这里只做三件事——问一次、超时就记 DOWN、
# degraded 非空就记 DEGRADED，两种情况都把告警送进 app 的告警管道：
# 面板第 ④ 页亮、QQ 收到私聊（`docker compose run` 用同一个镜像，
# 所以 app 容器自己躺着也能发——这条链最要紧的场景恰恰是「app 不太对」）。
#
# 退出码：0 正常；1 打不通或 status 不是 ok。cron 只把它记成日志，
# 真正的「有人知道」靠日志 + 告警管道，不靠退出码。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${HEALTH_URL:-http://127.0.0.1:8010/health}"
LOG="${HEALTH_LOG:-$REPO/logs/healthcheck.log}"
KEEP="${HEALTH_LOG_KEEP:-2000}"
SILENCE="${HEALTH_SILENCE_MINUTES:-10}"

mkdir -p "$(dirname "$LOG")"

# 一条告警 → 面板 + QQ。只用 `app.alerts`，不在这里另写一套投递：
# 两套投递最后一定长出两种行为，而出事的时候没人分得清哪套在说真话。
notify_alert() {
    local severity="$1" detail="$2"
    ( cd "$REPO" && timeout 60 docker compose run --rm -T --no-deps app \
        python -m app.alerts --kind health --severity "$severity" \
        --detail "$detail" --silence "$SILENCE" ) >>"$LOG" 2>&1 \
        || echo "$(date -Is) ALERT-FAILED 告警没送出去：$detail" >>"$LOG"
}

body=$(curl -fsS -m 8 "$BASE" 2>/dev/null)
if [ -z "$body" ]; then
    msg="DOWN 连不上 $BASE"
    echo "$(date -Is) $msg" >>"$LOG"
    notify_alert error "$msg"
    tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
    exit 1
fi

degraded=$(printf '%s' "$body" | python3 -c \
    'import json,sys; d=json.load(sys.stdin).get("degraded") or []; print("; ".join(map(str,d)))' 2>/dev/null)
# 下降级的**原因**：光有名字，收到告警的人还得自己再去查一遍才知道该干什么。
# 例如 napcat 挂掉那条自带「用哪条命令开隧道扫码」，这才是能照着做的信息。
degraded_why=$(printf '%s' "$body" | python3 -c \
    'import json,sys
d=json.load(sys.stdin)
names=d.get("degraded") or []
comps=d.get("components") or {}
out=[]
for n in names:
    why=str((comps.get(n) or {}).get("detail") or "").strip()
    out.append(f"{n}：{why}" if why else str(n))
print(" | ".join(out))' 2>/dev/null)
status=$(printf '%s' "$body" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("status") or "")' 2>/dev/null)

if [ -n "$degraded" ]; then
    msg="DEGRADED ${degraded_why:-$degraded}"
    echo "$(date -Is) $msg" >>"$LOG"
    notify_alert warn "$msg"
    rc=1
elif [ "$status" != "ok" ]; then
    msg="BAD status=${status:-空}"
    echo "$(date -Is) $msg $body" >>"$LOG"
    notify_alert error "$msg"
    rc=1
else
    rc=0
fi

tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit "$rc"
