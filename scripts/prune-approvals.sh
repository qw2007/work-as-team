#!/usr/bin/env bash
# 把放了太久的 waiting_approval 任务标停（默认干跑）。
#
#   bash scripts/prune-approvals.sh              # 干跑，只列出来
#   bash scripts/prune-approvals.sh --apply      # 真的标停
#   bash scripts/prune-approvals.sh --apply --days 30
#
# 为什么在容器里跑：库凭据只在 app 容器里（宿主机上没有 DATABASE_URL）。
set -euo pipefail
cd "$(dirname "$0")/.."
exec docker compose run --rm -T --no-deps app python -m app.prune_approvals "$@"
