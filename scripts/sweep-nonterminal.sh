#!/usr/bin/env bash
# 清理实验残渣：把非终态任务标停（走 /v1/kill，落 cancels 记录，不删行）。
#
# 用法：
#   bash scripts/sweep-nonterminal.sh            # 干跑：只列清单
#   bash scripts/sweep-nonterminal.sh --apply    # 真停
#
# 口径：
#   - queued / waiting_approval 一律停（它们要么会被 worker 捡起来烧钱，要么只是挂着脏列表）
#   - waiting_children 只在「子任务已全部终态」时停（否则停父任务会让在跑的子任务失去收口人）
#   - 一行都不删：tasks 是账本，只标 cancelled
set -uo pipefail
cd "$(dirname "$0")/.."

APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

T=$(grep -m1 '^SERVICE_TOKEN=' .env | cut -d= -f2- | tr -d '\r')
A="http://127.0.0.1:8010"
PSQL="docker compose exec -T postgres psql -U wat -d wat -At -c"

echo "== 现状 =="
$PSQL "select status, count(*) from tasks where status not in ('done','failed','cancelled') group by 1 order by 2 desc"

ids_queued=$($PSQL "select id from tasks where status='queued' order by id")
ids_wa=$($PSQL "select id from tasks where status='waiting_approval' order by id")
echo "-- queued: $(echo "$ids_queued" | wc -l) 个"
echo "$ids_queued" | tr '\n' ' '; echo
echo "-- waiting_approval: $(echo "$ids_wa" | wc -l) 个"
echo "$ids_wa" | tr '\n' ' '; echo

# 只跑 --apply 才真停
[ "$APPLY" = "0" ] && { echo "（干跑，未改动。加 --apply 真停）"; exit 0; }

kill_one() {
  code=$(curl -s -o /tmp/k.json -w '%{http_code}' -X POST "$A/v1/kill" \
    -H "Authorization: Bearer $T" -H 'Content-Type: application/json' \
    -d "{\"scope\":\"task\",\"target\":\"$1\",\"actor\":\"sweep\",\"reason\":\"$2\"}")
  echo "kill $1 -> $code $(head -c 120 /tmp/k.json)"
}

for id in $ids_queued; do kill_one "$id" "清理非终态残渣"; done
for id in $ids_wa; do kill_one "$id" "清理非终态残渣"; done

for id in $($PSQL "select id from tasks where status='waiting_children' order by id"); do
  open=$($PSQL "select count(*) from tasks where parent_id=$id and status not in ('done','failed','cancelled')")
  tot=$($PSQL "select count(*) from tasks where parent_id=$id")
  if [ "$open" = "0" ] && [ "$tot" != "0" ]; then kill_one "$id" "子任务已全部终态，收口"; fi
done

echo "== 结果 =="
$PSQL "select status, count(*) from tasks group by 1 order by 2 desc"
