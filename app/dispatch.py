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
    # 终态任务不再规划：否则会派出一批「父任务已死」的子任务，
    # 之后每条子任务的批准都撞上 `_resolve()` 的 409 守卫（2026-11-16 实测的 409 潮）。
    # 把判定前移到派发口，409 就只在真正并发竞态时出现。
    if (task.get("status") or "") in ("done", "failed", "cancelled"):
        print(f"[plan] 任务 #{task.get('id')} 已 {task.get('status')}，不规划", flush=True)
        return False
    return not db.children(int(task["id"]))


def _propagate() -> None:
    """上游失败 → 下游别等：把不可达的排队子任务标 cancelled，并顺手收口它们的父任务。

    `db.abandon_unreachable()` 只改状态，收口还得再走一次 `settle_parent`，
    否则「子任务全 cancelled」的父任务会停在 running（#656 就是这么卡住的）。
    """
    for _ in range(3):
        killed = db.abandon_unreachable()
        if not killed:
            return
        parents: set[int] = set()
        for row in killed:
            db.add_event("task.depends.abandoned", task_id=row["id"],
                         title=row["title"], parent_id=row["parent_id"])
            if row["parent_id"]:
                parents.add(int(row["parent_id"]))
        for pid in parents:
            out = db.settle_parent(pid)
            if out and out["status"] in ("done", "failed"):
                db.add_event("task.children.settled", task_id=pid,
                             status=out["status"], children=out.get("children"),
                             total=out.get("total"))


def settle_child(child_id: int | None) -> dict | None:
    """子任务刚落地时收口它的父任务。

    与 `settle()` 的区别只有一处：入口参数是**孩子自己的 id**，父任务 id 在这里现查。
    #3890/#3901 的教训：调用方传 `task.get("parent_id")`，一旦那个 dict 里这一格
    是 None（重构时被 dict 复制丢掉），`settle()` 会静默 return，父任务永远停在
    `waiting_children`，而且一行日志都不会有——查了两轮才定位。
    把「查爹」这一步放在这里，调用方只要保证自己是不是子任务。
    """
    if not child_id:
        return None
    child = db.get_task(int(child_id)) or {}
    parent_id = child.get("parent_id")
    print(f"[settle] child={child_id} parent={parent_id} status={child.get('status')}",
          flush=True)
    if not parent_id:
        return None
    kids = db.children(int(parent_id))
    print(f"[settle] parent={parent_id} kids={[(k['id'], k['status']) for k in kids]}", flush=True)
    out = db.settle_parent(int(parent_id))
    print(f"[settle] parent={parent_id} out={out}", flush=True)
    return out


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
    _propagate()
    # 诊断（临时）：父任务收口这一步一直是黑盒——#3890 的子任务都 done 了，
    # 父任务却停在 waiting_children。把「看到什么」和「决定成什么」都打出来，
    # 一次跑完就能分清是时机早了一拍、parent_id 丢了，还是异常被吞。
    try:
        _kids = db.children(int(task_id))
        print(f"[settle] parent={task_id} kids={[(k['id'], k['status']) for k in _kids]}",
              flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[settle] parent={task_id} children() 失败：{type(exc).__name__}: {exc}",
              flush=True)
    out = db.settle_parent(int(task_id))
    print(f"[settle] parent={task_id} out={out}", flush=True)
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
