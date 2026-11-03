#!/usr/bin/env bash
# 外部自检：每 5 分钟由 cron 调一次（/etc/cron.d/wat-health）。
#
# 为什么要有它：/health 是 app 自己的说法，「app 自己说自己挂了」这件事
# 只有外部来问才算数。这里只做五件事——问一次、超时就记 DOWN、
# degraded 非空就记 DEGRADED、仓库有未提交改动或落后远端就记 DRIFT、
# NapCat 掉线恢复的那一刻补报一条（掉了多久、几次检查失败），
# 前四种情况都把告警送进 app 的告警管道：
# 面板第 ④ 页亮、QQ 收到私聊（`docker compose run` 用同一个镜像，
# 所以 app 容器自己躺着也能发——这条链最要紧的场景恰恰是「app 不太对」）。
#
# 第五件是 #10 的答案：NapCat 掉线时「QQ 收到私聊」这条渠道必然失败，
# 掉的就是它。恢复补报把「这次掉线有多久」这条信息放回唯一保证能送达的窗口。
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
    # 2026-11-03：(a) 脱敏。组件 detail 会带隧道命令、机器参数这类系统信息，而「系统相关内容」
    # 已被要求不主动推送。所以发出去的正文只说「哪个组件不通、共几个、去面板看」；
    # 完整原因仍写进日志与 /health（面板照旧一眼可读，排查能力没丢）。
    count=$(printf '%s' "$degraded" | awk -F'; ' '{print NF}')
    msg="有个组件不通：${degraded}（${count} 个）。详情看面板 https://panel.example.com/health"
    # NapCat 掉线时，这条告警的 QQ 渠道必然是 failed——掉的就是它。
    # 写明「这条只在面板和日志里」，比发一条看起来正常、实际没人收到的通知诚实。
    case "$degraded" in
        *napcat*) msg="$msg（QQ 掉的就是它：这条只在面板与 logs/healthcheck.log 里）" ;;
    esac
    echo "$(date -Is) DEGRADED ${degraded_why:-$degraded}" >>"$LOG"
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

# 掉线告警的送达问题（#10）：NapCat 掉的时候 qq 渠道必然 failed、telegram 没配就 skipped，
# 只剩「面板第 ④ 页」——即「有人知道」依赖有人正好在页面前。补一条不依赖即时送达的路子：
# **恢复那一刻主动补报**（掉了多久、几次检查失败、期间告警落在哪）。发送时机天然可用——
# 那一刻 QQ 刚回来，正是唯一保证能送达的窗口。
#
# 状态放在宿主文件里而不是库里：healthcheck 跑在宿主 cron 上，且 app 自己躺着时这条也要成立。
NAPCAT_STATE="${HEALTH_NAPCAT_STATE:-/var/lib/wat-napcat.state}"
if printf '%s' "$degraded" | grep -q napcat; then
    now=$(date +%s)
    if [ -f "$NAPCAT_STATE" ]; then
        read -r since count <"$NAPCAT_STATE" || { since=$now; count=0; }
        case "$since" in ''|*[!0-9]*) since=$now ;; esac
        case "$count" in ''|*[!0-9]*) count=0 ;; esac
        count=$((count + 1))
    else
        since=$now
        count=1
    fi
    printf '%s %s\n' "$since" "$count" >"$NAPCAT_STATE"
else
    if [ -f "$NAPCAT_STATE" ]; then
        now=$(date +%s)
        read -r since count <"$NAPCAT_STATE" || { since=$now; count=0; }
        case "$since" in ''|*[!0-9]*) since=$now ;; esac
        case "$count" in ''|*[!0-9]*) count=0 ;; esac
        [ "$since" -gt "$now" ] && since=$now
        down_m=$(( (now - since) / 60 ))
        msg="NapCat 掉线恢复了：$(date -d "@$since" '+%m-%d %H:%M') → $(date -d "@$now" '+%H:%M')，约 ${down_m} 分钟、${count} 次检查失败。刚才掉线期间你发的消息我多半没收到（NapCat 不落地、QQ 那边也不重投），要紧的话再说一遍；掉线那几条告警只在面板与 logs/healthcheck.log 里——QQ 掉的就是它，所以现在才送到。"
        echo "$(date -Is) RECOVERED $msg" >>"$LOG"
        # 静默 1 分钟即可：恢复只该说一次，但下一次真掉线必须还能再说。
        notify_alert info "$msg" health/napcat-recovered 1
        rm -f "$NAPCAT_STATE"
    fi
fi

tail -n "$KEEP" "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit "$rc"
