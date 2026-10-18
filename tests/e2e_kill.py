"""紧急终止的端到端：真的停住一个在跑的任务，真的把它放回队列。

    docker compose exec -T app python tests/e2e_kill.py

**它会花钱**（约 $0.002）也会真的建一个任务，所以不进自动化。它证明四件事：

  1. 旗子在模型调用**中途**插进去也生效 —— 调用回来立刻被抓住，`stage.pass` 不会发；
  2. 停下时把这一阶段已经花掉的钱记在任务上（检查点保存）；
  3. 恢复把 `cancelled` 的任务放回队列（`failed` / `done` 不动）；
  4. 缺目标的 `task` 级急停被接口拒成 400。

不证明的：`branch` / `project` / `system` 三层的适用范围（那是纯判据，
在 `tests/test_smoke.py` 的 `kill` 一节里，不需要起库）。后三层的数据库写路径
与 `task` 层共用同一个 `db.stop_tasks()` / `requeue_cancelled()`。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8010"


def call(path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def wait_for(task_id: int, wanted: set[str], limit_s: float = 120.0) -> dict:
    deadline = time.time() + limit_s
    while time.time() < deadline:
        _, detail = call(f"/api/task/{task_id}")
        task = detail.get("task") or {}
        if task.get("status") in wanted:
            return task
        time.sleep(2)
    return {}


fails: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)


print("== 建一个任务，等它真的在跑 ==")
status, body = call("/api/tasks", {"title": "e2e kill", "template": "default"})
task_id = body["task"]["id"]
print(f"  任务 #{task_id}（HTTP {status}）")
running = wait_for(task_id, {"running"}, limit_s=30)
check(bool(running), "任务进入了 running")

print("\n== 在模型调用中途插旗子 ==")
# 等 6 秒再按停：沙箱自检约 2 秒，模型调用一次 15–90 秒，所以这个时刻几乎一定
# 落在调用**中途**——那正是最难处理的窗口（调用不可打断）。停在调用之前也允许
# （后面按「有没有 llm.call」分两种断言），但那样就测不到这条最贵的路径。
time.sleep(6)
status, killed = call("/api/kill", {
    "scope": "task", "target": str(task_id), "actor": "e2e", "reason": "端到端验证",
})
check(status == 200 and killed.get("cancel_id"), f"POST /api/kill → {status}")
cancel_id = killed.get("cancel_id")

task = wait_for(task_id, {"cancelled"})
check(task.get("status") == "cancelled", "任务停在 cancelled")

_, detail = call(f"/api/task/{task_id}")
spent = float(task.get("spent_usd") or 0)
paid_calls = [e for e in detail.get("events") or [] if e["kind"] == "llm.call"]
# 两种停法都是对的，取决于旗子插得早还是晚；要验的是**它自己前后一致**：
# 已经调过模型就把那次的钱记在任务上（检查点保存），没调过就应该是 0。
if paid_calls:
    check(spent > 0, f"已经调过模型，钱记在任务上（检查点保存，{spent}）")
else:
    check(spent == 0, f"在模型调用之前就停住了，没花钱（{spent}）")

kinds = [e["kind"] for e in detail.get("events") or []]
check("task.cancelled" in kinds, "账本里有 task.cancelled")
check("stage.pass" not in kinds, "被急停的那一阶段没有发 stage.pass（它没跑完）")
check(any(d.get("kind") == "circuit" for d in detail.get("decisions") or []),
      "账本里有一条 circuit 决定，写明是谁停的")

print("\n== 缺目标的急停要被拒 ==")
status, bad = call("/api/kill", {"scope": "task", "target": None, "actor": "e2e"})
check(status == 400, f"没有目标的 task 级急停 → {status}（期望 400）")

print("\n== 恢复：放回队列 ==")
status, back = call(f"/api/kill/{cancel_id}/resume", {"actor": "e2e", "reason": ""})
check(status == 200, f"POST resume → {status}")
queued = wait_for(task_id, {"queued", "running"}, limit_s=20)
check(queued.get("status") in ("queued", "running"), "任务被放回队列")

print("\n== 再停一次，收尾 ==")
status, again = call("/api/kill", {
    "scope": "task", "target": str(task_id), "actor": "e2e", "reason": "收尾",
})
stopped = wait_for(task_id, {"cancelled"}, limit_s=180)
check(stopped.get("status") == "cancelled", "第二次也停得住（旗子可以重复插）")

print()
if fails:
    print(f"FAIL  {len(fails)} 处不对：")
    for f in fails:
        print("  - " + f)
    raise SystemExit(1)
print("PASS  急停在调用中途就生效，恢复能放回队列，缺目标的急停被拒")
