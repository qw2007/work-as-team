#!/usr/bin/env bash
# 把放了太久的 waiting_approval 任务标停（默认干跑）。
#
#   bash scripts/prune-approvals.sh              # 干跑，只列出来
#   bash scripts/prune-approvals.sh --apply      # 真的标停
#   bash scripts/prune-approvals.sh --apply --days 30
#
# 为什么在容器里跑：库凭据只在 app 容器里（宿主机上没有 DATABASE_URL）。
#
# 失败要叫得响：这条挂在 cron 上（`/etc/cron.d/wat-prune-approvals`，每天 04:20），
# 失败时只往日志里写一行——而日志没有人看。所以非零退出时补一条告警，
# 与 observe.sh 同一套：按天去重（`prune-approvals/<日期>`）+ 12 小时静默。
# 注意 `-e` 去掉了：要把子进程的退出码接住再决定要不要叫，而不是让 shell 直接退出。
set -uo pipefail
cd "$(dirname "$0")/.."

status=0
docker compose run --rm -T --no-deps app python -m app.prune_approvals "$@" || status=$?

if [ "$status" -ne 0 ]; then
  echo "[prune-approvals] 退出码 $status，要查" >&2
  # 告警本身也可能失败（docker 起不来、库连不上）——那种情况下面这行会再报一次，
  # 但**不能让告警失败覆盖原来的退出码**：cron 想知道的是「清理失败了」。
  docker compose run --rm -T --no-deps app python -m app.alerts \
      --kind prune.failed \
      --detail "审批清理失败（退出码 $status）：bash scripts/prune-approvals.sh 看输出" \
      --severity warn \
      --dedup-key "prune-approvals/$(date '+%F')" \
      --silence 720 >/dev/null 2>&1 \
    || echo "[prune-approvals] 告警也没送出去（app 容器或库不可用）——这一条本身也要查" >&2
fi

exit "$status"
