#!/usr/bin/env bash
# 宿主 CI：这台机器上真跑一遍「能部署吗」，结果三行落日志。
#
# 为什么在宿主而不是 GitHub Actions：Actions 免费额度按分钟计，私有仓
# 2000 分钟/月，一次镜像验证就把一个月烧掉（2026-11-27 实测：工作流直接
# 未启动，annotation 是 spending limit）；而「没跑」在页面上和「通过」一样。
# 放宿主 cron，跑没跑、过没过都能读日志和 /health 看见。
#
# 用法：scripts/host-ci.sh [--no-build]
#   --no-build  只复用现有镜像跑冒烟（改的是 Python 时用；改了依赖/镜像别用）
# 退出码：0 全绿；1 有失败；2 环境不对（不在 repo 根、docker 不可用）。
#
# 日志三行（机器可读，前后不要加东西）：
#   RESULT: PASS|FAIL
#   checks=<n>
#   at=<ISO8601>
set -uo pipefail

HERE=$(cd "$(dirname "$0")/.." && pwd)
cd "$HERE" || exit 2
LOG="${HOST_CI_LOG:-/var/log/wat-ci.log}"
BUILD=1
[ "${1:-}" = "--no-build" ] && BUILD=0

mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
exec > >(tee -a "$LOG") 2>&1

checks=0
fail=0
step() { checks=$((checks + 1)); printf '[ci] %s ... ' "$1"; }
ok() { printf 'ok\n'; }
bad() { printf 'FAIL\n     %s\n' "$1"; fail=$((fail + 1)); }

step "docker 可用"
if docker info >/dev/null 2>&1; then ok; else bad "docker info 失败"; fi

step "compose 能解析"
if docker compose config -q; then ok; else bad "docker compose config 报错"; fi

if [ "$BUILD" = "1" ]; then
  step "构建 app 镜像"
  if docker compose build -q app; then ok; else bad "docker compose build app 失败"; fi
  step "重建 app 容器"
  if docker compose up -d app >/dev/null 2>&1; then ok; else bad "docker compose up -d app 失败"; fi
fi

step "等 /health 起来"
ready=0
for _ in $(seq 1 30); do
  if curl -fsS -o /dev/null http://127.0.0.1:8010/health 2>/dev/null; then ready=1; break; fi
  sleep 2
done
if [ "$ready" = "1" ]; then ok; else bad "30 次轮询内 /health 没起来"; fi

step "冒烟（镜像内）"
# BOT_BRAIN_URL 指向一个关着的口：冒烟只验「拿不到 brain 时不崩」，真连 brain 会慢十倍
smoke_out=$(docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app \
  python tests/test_smoke.py 2>&1)
smoke_rc=$?
if [ "$smoke_rc" -eq 0 ]; then
  ok
else
  bad "$(printf '%s\n' "$smoke_out" | grep -E '^(FAIL|Traceback)' | head -3 | tr '\n' ' ')"
fi

step "守卫（pii + 历史逐值）"
if bash scripts/guard.sh >/dev/null 2>&1; then ok; else bad "scripts/guard.sh 退出码非 0，看 workspaces/.guard/state.json"; fi

# 末尾三行：不要在这之后再加输出，解析方按「倒数第三行」读
echo
if [ "$fail" -eq 0 ]; then echo "RESULT: PASS"; else echo "RESULT: FAIL"; fi
echo "checks=$checks"
echo "at=$(date -Iseconds)"
[ "$fail" -eq 0 ] || exit 1
