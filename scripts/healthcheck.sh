#!/usr/bin/env bash
# 外部自检：每 5 分钟由 cron 调一次（/etc/cron.d/wat-health）。
#
# 为什么要有它：/health 是 app 自己的说法，「app 自己说自己挂了」这件事
# 只有外部来问才算数。这里只做四件事——问一次、超时就记 DOWN、
# degraded 非空就记 DEGRADED、仓库有未提交改动或落后远端就记 DRIFT，
# 四种情况都把告警送进 app 的告警管道：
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
# 第 3、4 个参数给「和健康无关、但不能天天喊」的检查用（例如仓库漂移）：
# 独立的 dedup_key + 更长的静默期，免得一个常驻的告警把真正的掉线淹掉。
#
# `</dev/null` 不是装饰：`docker compose run` 会读 stdin，而本脚本常被
# `... | ssh host 'bash -s'` 这样喂进去——没有它，compose 会把后面还没执行的
# 脚本内容当输入吃掉，脚本跑到一半就静默结束（2026-10-30 实测踩到）。
notify_alert() {
    local severity="$1" detail="$2" dedup="${3:-}" silence="${4:-$SILENCE}" extra=()
    [ -n "$dedup" ] && extra+=(--dedup-key "$dedup")
    [ "${HEALTH_ALERT_DRY:-0}" = "1" ] && extra+=(--dry-run)
    ( cd "$REPO" && timeout 60 docker compose run --rm -T --no-deps app \
        python -m app.alerts --kind health --severity "$severity" \
        --detail "$detail" --silence "$silence" ${extra[@]+"${extra[@]}"} </dev/null ) >>"$LOG" 2>&1 \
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

# 仓库漂移：VPS 上被人手改过被跟踪的文件，或者本地落后远端。
# 为什么值得每 5 分钟看一眼：今天已经付过两次代价——`merge --ff-only` 被 `scp`
# 覆盖过的文件挡住。挡住是好事，**悄悄改了而且没人知道**才是要防的。
# 只看被跟踪文件（`--untracked-files=no`）：`.env`、`config/providers.env`、
# `rotate-keys.py`、`/root/gsv` 这些本来就不该进 git，把它们当违规只会把告警
# 训练成噪音，然后真正的那条没人看。
drift=""
if [ -d "$REPO/.git" ]; then
    dirty=$( cd "$REPO" && git status --porcelain --untracked-files=no 2>/dev/null | head -6 )
    [ -n "$dirty" ] && drift="工作树有未提交改动：$(printf '%s' "$dirty" | tr '\n' ';' | sed 's/; */; /g')"
    behind=$( cd "$REPO" && git rev-list --count HEAD..@{u} 2>/dev/null || true )
    if [ -n "${behind:-}" ] && [ "${behind:-0}" -gt 0 ] 2>/dev/null; then
        drift="${drift:+$drift | }落后远端 ${behind} 个提交"
    fi
fi
if [ -n "$drift" ]; then
    echo "$(date -Is) DRIFT $drift" >>"$LOG"
    notify_alert warn "DRIFT $drift" health/drift "${HEALTH_DRIFT_SILENCE_MINUTES:-360}"
fi

tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit "$rc"
