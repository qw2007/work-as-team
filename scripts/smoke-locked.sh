#!/usr/bin/env bash
# 串行跑冒烟：两个人/两个会话同时跑会互相清 Redis 键、抢每日额度，
# 结果不可信（还会让别人以为自己的改动坏了）。用一把文件锁排好队。
#
# 用法：
#   bash scripts/smoke-locked.sh                  # 跑全量
#   WAIT=60 bash scripts/smoke-locked.sh          # 最多等 60 秒，超时就放弃
#
# 退出码：0 冒烟通过；1 冒烟失败；2 拿不到锁（别人正在跑）；3 环境问题（没有 flock）。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 3

LOCK=${SMOKE_LOCK:-/tmp/wat-smoke.lock}
WAIT=${WAIT:-900}

if ! command -v flock >/dev/null 2>&1; then
  echo "没有 flock（这是宿主脚本，要在 Linux 上跑；Windows 侧请直接跑 docker compose exec）" >&2
  exit 3
fi

# 在锁里跑：-w 等待秒数，-n 不等待（WAIT=0 时用）
{
  if [ "$WAIT" = "0" ]; then
    flock -n 9 || { echo "另一个冒烟正在跑（$LOCK），这次跳过" >&2; exit 2; }
  else
    flock -w "$WAIT" 9 || { echo "等锁超时（${WAIT}s，$LOCK），另一个冒烟还没跑完" >&2; exit 2; }
  fi

  echo "[smoke] 拿到锁开始：$(date '+%F %T')"
  code=0
  docker compose exec -T app python tests/test_smoke.py || code=$?
  docker compose exec -T app python tests/test_smoke_bot.py || code=$?
  echo "[smoke] 结束：$(date '+%F %T')，退出码 $code"
  exit "$code"
} 9>"$LOCK"
