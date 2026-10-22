"""日程到点真触发的端到端：真由调度线程建出任务，而不是只测纯函数。

    docker compose exec -T app python tests/e2e_schedule.py

**它会花钱**（约 $0.001：任务被建出来后 worker 可能已经开始跑第一个阶段，
脚本随即把任务急停；不进自动化）。它证明四件事：

  1. 到点的日程真的建出了任务：`tasks.schedule_id` 指回日程，事件里有一条
     `schedule.fire`，决策账本里有一条 `kind='schedule'`；
  2. **只建一条**：两个调度线程（本进程之外还有 live 的那个）抢租约，
     同一条 due 行不会被各建一次——这是多实例闸门的现场证据；
  3. 超出宽限的一轮**只记 `schedule.skip`、不建任务**，`last_run_at` 不动
     （「上次真的跑了」和「上次该跑但被跳过」不是一回事）；
  4. 触发后 `next_run_at` 推进到未来。

不证明的：重启后 `interval` 相位、多进程同时抢租约的时序（那需要真起两个调度器，
脚本只顺手验证 live 进程持有租约时这条路径仍然只建一条）。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

BASE = "http://127.0.0.1:8010"
ACTOR = "e2e"


def call(path: str, body: dict | None = None, method: str | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    method = method or ("POST" if data is not None else "GET")
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


fails: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)


def one(sql: str, params: tuple = ()):
    with db.get_pool().connection(timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone() if cur.description else None


def schedule_row(schedule_id: int) -> dict:
    rows = {r["id"]: r for r in db.list_schedules()}
    return rows.get(schedule_id) or {}


def wait_for(fn, what: str, limit_s: float = 90.0, step: float = 1.0):
    deadline = time.time() + limit_s
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(step)
    check(False, what + f"（等了 {limit_s:.0f} 秒）")
    return None


def make_schedule(name: str, title: str, grace: int) -> int:
    # 表达式必须是「最近这一分钟不会到点的」：`* * * * *` 会在 60 秒内自然触发一次，
    # 那样 force_due 就不是唯一原因，脚本会分不清「它自己走了」和「我拨过去的」。
    status, body = call("/api/schedules", {
        "name": name, "title": title, "brief": "", "template": "default",
        "trigger": "cron", "expr": "0 0 1 1 *", "timezone": "Asia/Shanghai",
        "enabled": True, "max_concurrent": 1, "misfire_grace_sec": grace,
        "actor": ACTOR,
    })
    check(status == 200 and body.get("ok"), f"建成日程「{name}」")
    return int(body.get("id") or 0)


def force_due(schedule_id: int, late_seconds: int) -> None:
    """把 next_run_at 拨到过去：不靠等下一分钟，也顺带决定「晚多久」。"""
    one("UPDATE schedules SET next_run_at = now() - make_interval(secs => %s) WHERE id = %s",
        (late_seconds, schedule_id))


stamp = int(time.time())
skip_id = make_schedule(f"e2e-skip-{stamp}", "e2e 跳过路径", grace=0)
fire_id = make_schedule(f"e2e-fire-{stamp}", "e2e 触发路径", grace=300)

# ---- A) 错过就跳过：晚了 1 小时、宽限 0 秒 ---------------------------------
force_due(skip_id, 3600)
skipped = wait_for(
    lambda: one("SELECT count(*) FROM events WHERE kind = 'schedule.skip' "
                "AND payload->>'schedule_id' = %s", (str(skip_id),))[0],
    "超宽限的一轮记下了 schedule.skip",
)
row = schedule_row(skip_id)
check(bool(skipped), "错过被记成事件，不是悄悄跳过")
check(row.get("last_task_id") is None, "跳过不建任务")
check(row.get("last_run_at") is None, "跳过不动「上次真的跑了」")
check(bool(row.get("next_run_at")) and row.get("next_run_at", "") > "",
      "跳过之后下一次照样在算")

# ---- B) 到点真触发：只建一条任务 -------------------------------------------
force_due(fire_id, 2)
fired = wait_for(lambda: schedule_row(fire_id).get("last_task_id"),
                 "调度线程真的建出了任务")
task_id = int(schedule_row(fire_id).get("last_task_id") or 0) if fired else 0
print("     task id:", task_id)
check(task_id > 0, "日程的 last_task_id 指向刚建的任务")
count = one("SELECT count(*) FROM tasks WHERE schedule_id = %s", (fire_id,))[0]
check(count == 1, f"只建了一条任务（实际 {count}）：闸门挡住第二个调度线程")
task = one("SELECT id, status, stage, budget_usd FROM tasks WHERE id = %s", (task_id,))
check(bool(task) and task[0] == task_id, "任务真的在库里，不是只写了个指针")
check(one("SELECT count(*) FROM events WHERE kind = 'schedule.fire' "
          "AND payload->>'schedule_id' = %s", (str(fire_id),))[0] >= 1,
      "事件账本里有 schedule.fire")
check(one("SELECT count(*) FROM decisions WHERE kind = 'schedule' AND task_id = %s",
          (task_id,))[0] >= 1,
      "决策账本里有一条「谁让这条日程跑」")
check(bool(one("SELECT next_run_at > now() FROM schedules WHERE id = %s", (fire_id,))[0]),
      "触发后下一次排在未来")

# ---- 收尾：把花掉的钱止住，删掉两条日程 ------------------------------------
if task_id:
    status, body = call("/api/kill", {
        "scope": "task", "target": str(task_id), "actor": ACTOR,
        "reason": "e2e 日程触发后收尾",
    })
    check(status == 200 and body.get("ok"), "急停能按住刚建出来的任务")
    cancelled = wait_for(
        lambda: one("SELECT status FROM tasks WHERE id = %s", (task_id,))[0] == "cancelled",
        "任务在急停之后变成 cancelled", limit_s=40,
    )
    check(bool(cancelled), "任务确实停在 cancelled（旗子留在库里，和急停 e2e 一样）")

for sid in (skip_id, fire_id):
    status, body = call(f"/api/schedules/{sid}?actor={ACTOR}", method="DELETE")
    check(status == 200 and body.get("ok"), f"删掉日程 #{sid}")

print()
if fails:
    print(f"FAIL  {len(fails)} 项没过：")
    for item in fails:
        print("  -", item)
    sys.exit(1)
print("PASS  日程到点真建任务（只建一条）、超宽限只跳过、触发后有事件与决策")
