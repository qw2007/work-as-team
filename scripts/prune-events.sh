#!/usr/bin/env bash
# 事件保留：按 app/event_retention.py 的策略删 events 表里过期的那部分。
#
# 为什么要单独一个脚本（而不是塞在 healthcheck 里）：保留策略是**每天**的事，
# 而且删之前要先知道删的是什么——脚本把每个 kind 的条数打进日志。
set -euo pipefail
cd "$(dirname "$0")/.."

DRY=""
if [ "${1:-}" = "--dry-run" ]; then
  DRY="--dry-run"
fi

# `--no-deps`：只借 app 镜像跑一段 python，不起依赖、不碰正在跑的容器。
docker compose run --rm -T --no-deps app python -m app.event_retention $DRY
