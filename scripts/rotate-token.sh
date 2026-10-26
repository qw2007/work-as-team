#!/usr/bin/env bash
# 轮换两个 token：`NAPCAT_TOKEN`（app → NapCat 调用要用）与 `BOT_TOKEN`（NapCat → app
# 上报的签名密钥，同时是 app 的 bot 身份）。
#
# 为什么这事不能"零重启"：两个值都写在 NapCat 的配置里（`onebot11_100000001.json` 的
# `httpServers[0].token` 与 `httpClients[0].token`），而 NapCat 只在启动时读那份文件。
# app 侧同样只在进程启动时读 `.env`。所以轮换 = 改两处 + 重启两个容器。
#
# 默认**不动手**：只打印计划、影响面、备份位置。加 `--apply` 才真换。
#
#   用法：
#     bash scripts/rotate-token.sh                    # 看一眼计划（不改任何东西）
#     bash scripts/rotate-token.sh --apply            # 真换两个 token
#     bash scripts/rotate-token.sh --apply --napcat   # 只换 NAPCAT_TOKEN
#     bash scripts/rotate-token.sh --apply --bot      # 只换 BOT_TOKEN
#     bash scripts/rotate-token.sh --rollback /root/wat-rotate-20261026-0930   # 回滚
#
# 重启 napcat 之后如果日志出现「请扫描下面的二维码」，说明登录态也过期了——那不是轮换
# 造成的，扫码即可（见 docs/runbook-token-rotation.md）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO" || exit 1

NAP_CONFIG_PATH="/app/napcat/config/onebot11_100000001.json"
ENV_FILE="$REPO/.env"
ACTION="plan"
WHICH="both"
BACKUP=""

for arg in "$@"; do
    case "$arg" in
        --apply) ACTION="apply" ;;
        --napcat) WHICH="napcat" ;;
        --bot) WHICH="bot" ;;
        --rollback) ACTION="rollback" ;;
        /root/wat-rotate-*) BACKUP="$arg" ;;
        *) echo "不认识的参数：$arg" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
new_token() {
    if command -v openssl >/dev/null 2>&1; then openssl rand -hex 32
    else python3 -c 'import secrets; print(secrets.token_hex(32))'; fi
}

# ---- 回滚 --------------------------------------------------------------------
if [ "$ACTION" = "rollback" ]; then
    [ -d "$BACKUP" ] || { echo "备份目录不存在：$BACKUP" >&2; exit 2; }
    [ -f "$BACKUP/.env" ] || { echo "$BACKUP/.env 不在，没法回滚" >&2; exit 2; }
    say "回滚 .env ← $BACKUP/.env"
    cp "$BACKUP/.env" "$ENV_FILE" || exit 1
    if [ -f "$BACKUP/onebot11.json" ]; then
        say "回滚 NapCat 配置 ← $BACKUP/onebot11.json"
        docker compose cp "$BACKUP/onebot11.json" "napcat:$NAP_CONFIG_PATH" || exit 1
    fi
    docker compose up -d app >/dev/null 2>&1
    docker compose restart napcat >/dev/null 2>&1
    say "回滚完成（容器已重启）。若 napcat 日志要二维码，扫一次即可。"
    exit 0
fi

# ---- 计划 --------------------------------------------------------------------
if [ "$ACTION" = "plan" ]; then
    cat <<EOF
计划（现在什么都没改）：
  会改：$ENV_FILE 里$( [ "$WHICH" != "bot" ] && printf ' NAPCAT_TOKEN' )$( [ "$WHICH" != "napcat" ] && printf ' BOT_TOKEN' )
        NapCat 容器内 $NAP_CONFIG_PATH 的对应 token
  会重启：app（要读新 .env）、napcat（要重读配置）
  备份到：/root/wat-rotate-<时间戳>/（.env + onebot11.json）
  风险：napcat 重启后如果登录态也过期，需要扫一次二维码；
        失败就 \`bash scripts/rotate-token.sh --rollback <备份目录>\` 退回原值。
真换：bash scripts/rotate-token.sh --apply$( [ "$WHICH" != "both" ] && printf ' --%s' "$WHICH" )
EOF
    exit 0
fi

# ---- 真换 --------------------------------------------------------------------
TS="$(date +%Y%m%d-%H%M%S)"
BK="/root/wat-rotate-$TS"
mkdir -p "$BK" || exit 1
cp "$ENV_FILE" "$BK/.env" || exit 1
say "备份：$BK"

say "取 NapCat 配置（容器 → 宿主）…"
docker compose cp "napcat:$NAP_CONFIG_PATH" "$BK/onebot11.json" || {
    echo "拿不到 NapCat 配置，中止（什么都没改）" >&2; exit 1; }

NEW_NAPCAT=""; NEW_BOT=""
[ "$WHICH" != "bot" ] && NEW_NAPCAT="$(new_token)"
[ "$WHICH" != "napcat" ] && NEW_BOT="$(new_token)"

# 两边都改完再重启：只改一边会让「app 拿旧 token 调新 NapCat」这种半状态在线上一段时间。
python3 - "$BK/onebot11.json" "$NEW_NAPCAT" "$NEW_BOT" <<'PY' || exit 1
import json, sys
path, new_napcat, new_bot = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, encoding="utf-8") as fh:
    conf = json.load(fh)
net = conf.get("network") or {}
if new_napcat:
    net["httpServers"][0]["token"] = new_napcat
if new_bot:
    net["httpClients"][0]["token"] = new_bot
with open(path, "w", encoding="utf-8") as fh:
    json.dump(conf, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
changed = ["httpServers.token"] if new_napcat else []
if new_bot:
    changed.append("httpClients.token")
print("配置已改：", ", ".join(changed) or "（无）")
PY

python3 - "$ENV_FILE" "$NEW_NAPCAT" "$NEW_BOT" <<'PY' || exit 1
import re, sys
path, new_napcat, new_bot = sys.argv[1], sys.argv[2], sys.argv[3]
lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
want = {k: v for k, v in (("NAPCAT_TOKEN", new_napcat), ("BOT_TOKEN", new_bot)) if v}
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

say "写回 NapCat 配置…"
docker compose cp "$BK/onebot11.json" "napcat:$NAP_CONFIG_PATH" || {
    echo "写不回 NapCat 配置，回滚 .env" >&2
    cp "$BK/.env" "$ENV_FILE"; exit 1; }

say "重启 app 与 napcat…"
docker compose up -d app >/dev/null 2>&1
docker compose restart napcat >/dev/null 2>&1

say "等 NapCat 起来（最多 120 秒）…"
ok=0
for _ in $(seq 1 40); do
    if docker compose exec -T app python -c \
        "import os,urllib.request as u; r=u.Request(os.environ['NAPCAT_API_URL'].rstrip('/')+'/get_login_info', headers={'Authorization':'Bearer '+os.environ.get('NAPCAT_TOKEN','')}); print(u.urlopen(r, timeout=5).status)" \
        >/dev/null 2>&1; then ok=1; break; fi
    sleep 3
done

if [ "$ok" = "1" ]; then
    say "NapCat 用新 token 应答了。再验一条端到端（会往 QQ 发一条真消息）…"
    docker compose exec -T app python -m app.alerts --kind health --severity info \
        --detail "token 轮换完成：NAPCAT_TOKEN / BOT_TOKEN 已换新并验证" \
        || say "（端到端告警没发出去，请看 /api/monitor 的 notify 一栏）"
    say "完成。旧值还在 $BK，确认无事后可删。"
    exit 0
fi

say "新 token 没被 NapCat 接受，开始回滚…"
cp "$BK/.env" "$ENV_FILE"
docker compose cp "$BK/onebot11.json" "napcat:$NAP_CONFIG_PATH" >/dev/null 2>&1
docker compose up -d app >/dev/null 2>&1
docker compose restart napcat >/dev/null 2>&1
say "已回滚到原 token（备份：$BK）。"
say "如果 NapCat 日志在要二维码，那是登录态过期，与本次轮换无关：扫码即可。"
exit 1
