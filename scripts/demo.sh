#!/usr/bin/env bash
# 一条命令跑一遍演示：建任务 → 等它走完 → 打印「给看的人看什么」。
#
# 为什么要有它：作品集里最有说服力的不是截图，是「我按一条命令，它自己跑完，这是账单」。
# 这条脚本只做三件事，别的都留在面板上——演示的价值在于**可重复**，不在于功能多。
#
# 用法：
#   scripts/demo.sh                 # 用 default 模板跑「写一个 hello 程序」（约 $0.02–0.05）
#   scripts/demo.sh kaggle          # 用 kaggle 模板（要真数据，先看 work-as-team-plan-design/docs/demo.md）
#
# 前置：栈已经起来（docker compose ps 全 healthy）。脚本自己不 build、不 recreate——
# 那些动作会让演示中途断在一个跟演示无关的地方。
set -euo pipefail

TEMPLATE="${1:-default}"
TITLE="${DEMO_TITLE:-演示：写一个 hello 程序}"
BRIEF="${DEMO_BRIEF:-用 Python 写一个 hello.py：运行时在标准输出打印 helloworld，退出码 0。不要联网、不要读外部数据。}"
WAIT_SECONDS="${DEMO_WAIT_SECONDS:-1800}"

cd "$(dirname "$0")/.."

echo "[demo] 检查健康…"
health="$(docker compose exec -T app python -c 'import urllib.request,json;print(urllib.request.urlopen("http://127.0.0.1:8010/health",timeout=5).read().decode())')"
case "$health" in
  *'"status":"ok"'*) echo "[demo] /health ok" ;;
  *) echo "[demo] /health 不是 ok，先修栈：$health" >&2; exit 1 ;;
esac

echo "[demo] 建任务（模板 $TEMPLATE）…"
TASK_ID="$(docker compose exec -T app python - "$TEMPLATE" "$TITLE" "$BRIEF" <<'PY'
import sys
from app import db

template, title, brief = sys.argv[1], sys.argv[2], sys.argv[3]
task = db.create_task(title=title, brief=brief, template=template)
print(task["id"])
PY
)"
echo "[demo] 任务 #$TASK_ID 已入队"

echo "[demo] 等它走完（最长 ${WAIT_SECONDS}s）…"
docker compose exec -T app python - "$TASK_ID" "$WAIT_SECONDS" <<'PY'
import sys
import time

from app import db

task_id, limit = int(sys.argv[1]), int(sys.argv[2])
deadline = time.time() + limit
last = None
while time.time() < deadline:
    row = db.get_task(task_id)
    if row is None:
        raise SystemExit(f"任务 {task_id} 不见了")
    state = (row["status"], row["stage"])
    if state != last:
        print(f"  {time.strftime('%H:%M:%S')} {row['status']:<18} stage={row['stage'] or '-':<10} "
              f"spent=${row['spent_usd']:.4f}")
        last = state
    if row["status"] in {"done", "failed", "cancelled", "blocked"}:
        break
    time.sleep(3)

row = db.get_task(task_id)
print(f"\n[demo] 结果：{row['status']}，花了 ${row['spent_usd']:.4f}，"
      f"当前阶段 {row['stage'] or '-'}")
PY

echo
echo "[demo] 面板（演示时按这个顺序讲）："
echo "   http://127.0.0.1:8010/           总览：任务队列 + 最近决策"
echo "   http://127.0.0.1:8010/task/$TASK_ID  这一单：阶段 / 调用 / 门禁 / 交付物 / 人工投入"
echo "   http://127.0.0.1:8010/deliverables  交付物：机器成本与人工成本并排"
echo "   http://127.0.0.1:8010/monitor      监控：八个探测器、四道线"
echo
echo "[demo] 讲完这一单，去看 work-as-team-plan-design/docs/demo.md 里的「三句话」——不念功能，只讲约束。"
