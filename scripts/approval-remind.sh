#!/usr/bin/env bash
# 在等审批超 48 小时的，每小时提醒一次（09–23 点）。
# 提醒 ≠ 驳回：这里绝不改任务状态，只把「还在等」再送到人手上。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
LOG="${APPROVAL_REMIND_LOG:-/var/log/wat-approval-remind.log}"
{
  echo "=== $(date -Is) 提醒检查 ==="
  docker compose run --rm -T --no-deps app python -m app.bot.approval_remind </dev/null
} >>"$LOG" 2>&1
