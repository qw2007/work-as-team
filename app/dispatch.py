"""拆分派发（P4）：什么时候先规划、规划出来的子任务怎么变成可执行的队列。

这里只做三件事，且每件都能单独关掉：

1. `should_plan(task)` —— 这一单要不要先花 `≤$0.02` 让规划者看一眼；
2. `is_parent(task)` —— 这条任务是「容器任务」（自身不跑阶段，只等子任务）；
3. `settle(task_id)` —— 子任务都收尾了，父任务跟着收口。

为什么不把这套逻辑写进 `worker.run_task`：worker 的职责是「跑一个阶段」，而这里
的每一步都是**在阶段之外**发生的（规划会话、建子任务、父任务收口）。混在一起，
一个 if 写错就会让「父任务也去跑 goal 阶段」——那是最难查的一类错。
"""

from __future__ import annotations

import logging
import os

from . import db, planner

log = logging.getLogger(__name__)

PLANNER_ENV = "PLANNER_ENABLED"


def planner_enabled() -> bool:
    return (os.environ.get(PLANNER_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


def is_parent(task: dict) -> bool:
    """「容器任务」：有计划（至少一个子任务）、且没有 stage_scope（子任务才有）。

    注意 `plan` 也可能是 `{"skipped": true}`——规划失败时落的那一份，它表示
    「这一单试过规划、没拆」，那种任务**仍然是普通任务**，要自己去跑阶段。
    """
    plan = task.get("plan") or {}
    return bool(plan.get("subtasks")) and not task.get("stage_scope")


def should_plan(task: dict) -> bool:
    """要满足四条才值得开一次规划会话。

    `planner.allowed()` 管「该不该由规划者介入」；这里再叠三个运行期条件：
    开关开着、预算够付得起规划、任务还没有子任务（重跑不重复拆）。
    """
    if not planner_enabled():
        return False
    if not planner.allowed(task):
        return False
    if planner.budget_for(task) <= 0:
        return False
    return not db.children(int(task["id"]))


def settle(task_id: int | None) -> dict | None:
    """某个任务收尾后，尝试收口它的父任务。

    只在子任务真的落到终态时才会改动父任务（`db.settle_parent` 内部判断还有
    没有在跑的），所以重复调用是安全的：走到这里说明「这一条刚结束」，
    而父任务这边只是重新算一次「齐了没」。
    """
    if not task_id:
        return None
    row = db.get_task(int(task_id))
    if not row:
        return None
    out = db.settle_parent(int(task_id))
    if not out:
        return None
    if out["status"] in ("done", "failed"):
        db.add_event("task.children.settled", task_id=int(task_id),
                     status=out["status"], children=out.get("children"),
                     total=out.get("total"))
        db.add_decision(
            "planner", "auto",
            f'父任务 #{task_id} 收口：{out["status"]}'
            + (f'（{out.get("note")}）' if out.get("note") else ""),
            task_id=int(task_id),
        )
    return out
