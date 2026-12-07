#!/usr/bin/env bash
# 轮换三把钥匙。**它们不该是一把**（并成一把的代价：换「脚本调 API 的身份」也得重启
# NapCat，而重启 NapCat 会掉登录态、要重新扫码）：
#
#   BOT_TOKEN           app 的 bot 身份（X-Bot-Token）。只在 `.env` 里，换它**零重启**。
#   NAPCAT_TOKEN        app → NapCat（NapCat `httpServers[0].token`）
#   NAPCAT_REPORT_TOKEN NapCat → app 的上报签名（NapCat `httpClients[0].token`）
#
# 后两把写在 NapCat 的配置里（`onebot11_<账号号>.json`，脚本会自动找那唯一一份），它只在启动时读那份文件；
# app 也只在进程启动时读 `.env`。所以换后两把 = 改两处 + 重启两个容器。
#
# 默认**不动手**：只打印计划、影响面、备份位置。加 `--apply` 才真换。
#
#   用法：
#     bash scripts/rotate-token.sh                    # 看一眼计划（不改任何东西）
#     bash scripts/rotate-token.sh --apply            # 换 NAPCAT_TOKEN + NAPCAT_REPORT_TOKEN
#     bash scripts/rotate-token.sh --apply --bot      # 只换 BOT_TOKEN（不用重启 napcat）
#     bash scripts/rotate-token.sh --apply --napcat   # 只换 NAPCAT_TOKEN
#     bash scripts/rotate-token.sh --apply --report   # 只换 NAPCAT_REPORT_TOKEN
#     bash scripts/rotate-token.sh --verify           # 换完/扫完码后验一次（会发一条真告警）
#     bash scripts/rotate-token.sh --rollback /root/wat-rotate-20261026-0930   # 回滚
#
# 换完之后的三种结果要分清，否则会把「要扫码」误当成「token 换错了」：
#   ok   = 新 token 被接受（HTTP 200）—— 成功
#   auth = 新 token 被拒（HTTP 401/403）—— 真失败，自动回滚
#   down = NapCat 没应答（连接被拒）—— 未登录时它根本不监听 3000，与 token 无关，**不回滚**
#
# 重启 napcat 之后如果日志出现「请扫描下面的二维码」，说明登录态也过期了——那不是轮换
# 造成的，扫码即可（见 work-as-team-plan-design/docs/runbook-token-rotation.md）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO" || exit 1

# NapCat 的配置文件名带账号号（`onebot11_<账号号>.json`），这里不写死：
#   1. 显式给了 NAP_CONFIG_PATH 就用它；
#   2. 给了 NAPCAT_ACCOUNT 就用 `onebot11_<账号>.json`；
#   3. 否则在容器里找唯一一份 `onebot11_*.json`，多于一份就要求指定。
NAP_CONFIG_PATH="${NAP_CONFIG_PATH:-}"

# NapCat 拆仓后不一定还在 main compose 里（bot 栈是 `docker-compose.bot.yml`）。
# NAP_COMPOSE_FILE 显式指定；否则先看 main，再看 bot 栈，都没有就用默认（让报错更直白）。
detect_nap_compose() {
    [ -n "${NAP_COMPOSE_FILE:-}" ] && return 0
    if docker compose ps --format '{{.Service}}' 2>/dev/null | grep -qx napcat; then
        NAP_COMPOSE_FILE="docker-compose.yml"
    elif [ -f docker-compose.bot.yml ] && \
         docker compose -f docker-compose.bot.yml ps --format '{{.Service}}' 2>/dev/null | grep -qx napcat; then
        NAP_COMPOSE_FILE="docker-compose.bot.yml"
    else
        NAP_COMPOSE_FILE=""
    fi
}
napc() {
    if [ -n "${NAP_COMPOSE_FILE:-}" ]; then
        docker compose -f "$NAP_COMPOSE_FILE" "$@"
    else
        docker compose "$@"
    fi
}
resolve_nap_config() {
    [ -n "$NAP_CONFIG_PATH" ] && return 0
    detect_nap_compose
    if [ -n "${NAPCAT_ACCOUNT:-}" ]; then
        NAP_CONFIG_PATH="/app/napcat/config/onebot11_${NAPCAT_ACCOUNT}.json"
        return 0
    fi
    local found n
    found="$(napc exec -T napcat sh -c \
        'ls /app/napcat/config/onebot11_*.json 2>/dev/null' | tr -d '\r' | sed '/^$/d')" || true
    n="$(printf '%s\n' "$found" | sed '/^$/d' | wc -l | tr -d ' ')"
    case "$n" in
        1) NAP_CONFIG_PATH="$found" ;;
        0) echo "容器里没有 onebot11_*.json：先让 NapCat 登录一次（扫码），或设 NAPCAT_ACCOUNT=账号号" >&2; return 1 ;;
        *) echo "找到多份 NapCat 配置，用 NAPCAT_ACCOUNT 指定账号号：" >&2
           printf '  %s\n' $found >&2; return 1 ;;
    esac
}
ENV_FILE="$REPO/.env"
ACTION="plan"
# 三把钥匙分开控制。默认换「要动 NapCat 的那两把」；BOT_TOKEN 要显式点名才换，
# 因为它能零重启换、不该被顺带牵连进一次 NapCat 重启。
DO_NAPCAT=1
DO_REPORT=1
DO_BOT=0
ONLY=""
BACKUP=""

for arg in "$@"; do
    case "$arg" in
        --apply) ACTION="apply" ;;
        --napcat) ONLY="napcat" ;;
        --report) ONLY="report" ;;
        --bot) ONLY="bot" ;;
        --rollback) ACTION="rollback" ;;
        --verify) ACTION="verify" ;;
        /root/wat-rotate-*) BACKUP="$arg" ;;
        *) echo "不认识的参数：$arg" >&2; exit 2 ;;
    esac
done

case "$ONLY" in
    napcat) DO_NAPCAT=1; DO_REPORT=0; DO_BOT=0 ;;
    report) DO_NAPCAT=0; DO_REPORT=1; DO_BOT=0 ;;
    bot)    DO_NAPCAT=0; DO_REPORT=0; DO_BOT=1 ;;
    "")     : ;;
esac
TOUCH_NAPCAT=$(( DO_NAPCAT || DO_REPORT ))

say() { printf '%s\n' "$*"; }
new_token() {
    if command -v openssl >/dev/null 2>&1; then openssl rand -hex 32
    else python3 -c 'import secrets; print(secrets.token_hex(32))'; fi
}

# 用容器里当前 .env 的 token 探一次 NapCat，只回三种话之一：ok / auth / down。
probe_napcat() {
    local out
    out="$(docker compose exec -T app python -c '
import os, urllib.error as e, urllib.request as u
url = os.environ["NAPCAT_API_URL"].rstrip("/") + "/get_login_info"
req = u.Request(url, headers={"Authorization": "Bearer " + os.environ.get("NAPCAT_TOKEN", "")})
try:
    u.urlopen(req, timeout=5)
    print("ok")
except e.HTTPError as exc:
    print("auth" if exc.code in (401, 403) else "down")
except Exception:
    print("down")
' 2>/dev/null | tr -d '\r')"
    case "$out" in
        ok|auth|down) printf '%s' "$out" ;;
        *) printf 'down' ;;
    esac
}

# ---- 回滚 --------------------------------------------------------------------
if [ "$ACTION" = "rollback" ]; then
    [ -d "$BACKUP" ] || { echo "备份目录不存在：$BACKUP" >&2; exit 2; }
    [ -f "$BACKUP/.env" ] || { echo "$BACKUP/.env 不在，没法回滚" >&2; exit 2; }
    say "回滚 .env ← $BACKUP/.env"
    cp "$BACKUP/.env" "$ENV_FILE" || exit 1
    if [ -f "$BACKUP/onebot11.json" ]; then
        say "回滚 NapCat 配置 ← $BACKUP/onebot11.json"
        napc cp "$BACKUP/onebot11.json" "napcat:$NAP_CONFIG_PATH" || exit 1
    fi
    docker compose up -d --force-recreate app >/dev/null 2>&1
    napc restart napcat >/dev/null 2>&1
    say "回滚完成（容器已重启）。若 napcat 日志要二维码，扫一次即可。"
    exit 0
fi

# ---- 事后验证 ----------------------------------------------------------------
if [ "$ACTION" = "verify" ]; then
    say "用容器里当前 .env 的 token 探一次 NapCat…"
    case "$(probe_napcat)" in
        ok)
            say "ok：新 token 被接受，NapCat 已登录。"
            docker compose exec -T app python -m app.alerts --kind health --severity info \
                --detail "token 轮换验证：新 token 已被 NapCat 接受，两个容器都读到了新值" \
                || say "（端到端告警没发出去，看 /api/monitor 的 notify 一栏）"
            exit 0 ;;
        auth)
            say "auth：新 token 被拒（HTTP 403）。说明 .env 与 NapCat 配置不一致，检查或回滚。" >&2
            exit 1 ;;
        *)
            say "down：NapCat 没应答。未登录时 OneBot 端口不监听，与 token 无关 —— 扫码后再跑一次 --verify。"
            exit 3 ;;
    esac
fi

# ---- 计划 --------------------------------------------------------------------
if [ "$ACTION" = "plan" ]; then
    if [ "$TOUCH_NAPCAT" = 1 ]; then
        resolve_nap_config || NAP_CONFIG_PATH="（--apply 时自动找 onebot11_*.json，找不到会中止）"
    fi
    cat <<EOF
计划（现在什么都没改）：
  会改 .env：$( [ "$DO_NAPCAT" = 1 ] && printf ' NAPCAT_TOKEN' )$( [ "$DO_REPORT" = 1 ] && printf ' NAPCAT_REPORT_TOKEN' )$( [ "$DO_BOT" = 1 ] && printf ' BOT_TOKEN' )
$( [ "$TOUCH_NAPCAT" = 1 ] && printf '  会改 NapCat：%s（httpServers / httpClients）\n' "$NAP_CONFIG_PATH" )
  会重启：app$( [ "$TOUCH_NAPCAT" = 1 ] && printf '、napcat（要重读配置）' )
  备份到：/root/wat-rotate-<时间戳>/（.env + onebot11.json）
$( [ "$TOUCH_NAPCAT" = 1 ] && printf '  风险：napcat 重启后如果登录态也过期，需要扫一次二维码；\n' )
  失败就 \`bash scripts/rotate-token.sh --rollback <备份目录>\` 退回原值。
真换：bash scripts/rotate-token.sh --apply$( [ "$ONLY" = "napcat" ] && printf ' --napcat' )$( [ "$ONLY" = "report" ] && printf ' --report' )$( [ "$ONLY" = "bot" ] && printf ' --bot' )
EOF
    exit 0
fi

# ---- 真换 --------------------------------------------------------------------
TS="$(date +%Y%m%d-%H%M%S)"
BK="/root/wat-rotate-$TS"
mkdir -p "$BK" || exit 1
cp "$ENV_FILE" "$BK/.env" || exit 1
say "备份：$BK"

if [ "$TOUCH_NAPCAT" = 1 ]; then
    resolve_nap_config || exit 1
    say "取 NapCat 配置（$NAP_CONFIG_PATH，容器 → 宿主）…"
    napc cp "napcat:$NAP_CONFIG_PATH" "$BK/onebot11.json" || {
        echo "拿不到 NapCat 配置，中止（什么都没改）" >&2; exit 1; }
fi

NEW_NAPCAT=""; NEW_REPORT=""; NEW_BOT=""
[ "$DO_NAPCAT" = 1 ] && NEW_NAPCAT="$(new_token)"
[ "$DO_REPORT" = 1 ] && NEW_REPORT="$(new_token)"
[ "$DO_BOT" = 1 ] && NEW_BOT="$(new_token)"

# 两边都改完再重启：只改一边会让「app 拿旧 token 调新 NapCat」这种半状态在线上一段时间。
# 只换 BOT_TOKEN 时这里整段跳过——NapCat 的配置一个字节都不该动。
if [ "$TOUCH_NAPCAT" = 1 ]; then
python3 - "$BK/onebot11.json" "$NEW_NAPCAT" "$NEW_REPORT" <<'PY' || exit 1
import json, sys
path, new_napcat, new_report = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, encoding="utf-8") as fh:
    conf = json.load(fh)
net = conf.get("network") or {}
if new_napcat:
    net["httpServers"][0]["token"] = new_napcat
if new_report:
    net["httpClients"][0]["token"] = new_report
with open(path, "w", encoding="utf-8") as fh:
    json.dump(conf, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
changed = ["httpServers.token"] if new_napcat else []
if new_report:
    changed.append("httpClients.token")
print("配置已改：", ", ".join(changed) or "（无）")
PY
fi

python3 - "$ENV_FILE" "$NEW_NAPCAT" "$NEW_REPORT" "$NEW_BOT" <<'PY' || exit 1
import re, sys
path, new_napcat, new_report, new_bot = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
want = {k: v for k, v in (
    ("NAPCAT_TOKEN", new_napcat),
    ("NAPCAT_REPORT_TOKEN", new_report),
    ("BOT_TOKEN", new_bot),
) if v}
seen = set()
out = []
for line in lines:
    m = re.match(r"^([A-Z0-9_]+)=", line)
    if m and m.group(1) in want:
        out.append(f"{m.group(1)}={want[m.group(1)]}\n")
        seen.add(m.group(1))
    else:
        out.append(line)
missing = [k for k in want if k not in seen]
if missing:
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out.extend(f"{k}={want[k]}\n" for k in missing)
open(path, "w", encoding="utf-8").write("".join(out))
print("已写回 .env：", ", ".join(want) or "（无）")
PY

if [ "$TOUCH_NAPCAT" = 1 ]; then
    say "写回 NapCat 配置…"
    napc cp "$BK/onebot11.json" "napcat:$NAP_CONFIG_PATH" || {
        echo "写不回 NapCat 配置，回滚 .env" >&2
        cp "$BK/.env" "$ENV_FILE"; exit 1; }

    say "重启 app 与 napcat…"
    docker compose up -d --force-recreate app >/dev/null 2>&1
    napc restart napcat >/dev/null 2>&1
else
    say "只换了 BOT_TOKEN：重启 app，不碰 NapCat（登录态与上报密钥都不受影响）…"
    docker compose up -d --force-recreate app >/dev/null 2>&1
fi

if [ "$TOUCH_NAPCAT" = 0 ]; then
    # 只换 BOT_TOKEN：这一步完全不碰 NapCat，所以没有「要不要扫码」这个问题。
    say "BOT_TOKEN 已换新（app 已重启）。NapCat 没动过，登录态与上报密钥都不受影响。"
    say "旧值在 $BK，确认无事后可删。"
    exit 0
fi

say "等 NapCat 起来（最多 120 秒）…"
state="down"
for _ in $(seq 1 40); do
    state="$(probe_napcat)"
    [ "$state" = "auth" ] && break
    [ "$state" = "ok" ] && break
    sleep 3
done

if [ "$state" = "ok" ]; then
    say "NapCat 用新 token 应答了。再验一条端到端（会往 QQ 发一条真消息）…"
    docker compose exec -T app python -m app.alerts --kind health --severity info \
        --detail "token 轮换完成：NAPCAT_TOKEN / NAPCAT_REPORT_TOKEN 已换新并验证" \
        || say "（端到端告警没发出去，请看 /api/monitor 的 notify 一栏）"
    say "完成。旧值还在 $BK，确认无事后可删。"
    exit 0
fi

if [ "$state" = "down" ]; then
    say "新 token 已写进 .env 与 NapCat 配置，但 NapCat 还在等扫码登录。"
    say "未登录时 OneBot 端口根本不监听，所以这不是 token 的问题，不回滚。"
    say "扫完码再跑：bash scripts/rotate-token.sh --verify   （通了会发一条真告警）"
    say "旧值在 $BK，确认无事后可删。"
    exit 0
fi

say "新 token 被 NapCat 拒绝（HTTP 403），开始回滚…"
cp "$BK/.env" "$ENV_FILE"
napc cp "$BK/onebot11.json" "napcat:$NAP_CONFIG_PATH" >/dev/null 2>&1
docker compose up -d --force-recreate app >/dev/null 2>&1
napc restart napcat >/dev/null 2>&1
say "已回滚到原 token（备份：$BK）。"
say "如果 NapCat 日志在要二维码，那是登录态过期，与本次轮换无关：扫码即可。"
exit 1
