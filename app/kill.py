"""紧急终止（规格 L79：分层终止 ＋ 检查点保存 ＋ 恢复入口）。

三个事实决定了这个模块的形状：

1. `cancels` 是**人的决定**，不是流水线的状态。所以它是一张只追加的旗子表，
   `active=false` 才是撤销，行永远不删 —— 急停之后第一个问题永远是「当时谁停的」。
2. 判据必须能在**每次 LLM / 容器调用之前**廉价地问一遍（规格原文）。所以它是
   一条 SELECT ＋ 几行内存比较，而且**不缓存**：缓存唯一的作用是让「点了急停、
   但它还在跑」变成可能，而那时候人正在盯着屏幕等它停。
3. 四层作用域里 `project` 与 `system` 不需要目标（所有东西都停），
   `task` 与 `branch` 必须有 —— 一个没有目标的 `task` 级急停是「停了零个任务」，
   那比报错更糟：它会让人以为已经停了。而且 `task` 级停的是**这棵子树**
   （父任务被拆成子任务之后，只停父行等于没停）。

这个模块只回答「该不该停」。停在哪、停下时记什么账，由 worker 决定。
"""

from __future__ import annotations

from . import db

SCOPES = ("task", "branch", "project", "system")

SCOPE_HELP = {
    "task": "一个任务（目标 = 任务 id）",
    "branch": "一个阶段（目标 = 阶段名，如 dev）",
    "project": "整个项目（本项目只有一个，等于全系统）",
    "system": "全系统",
}


def _matches(row: dict, task_id: int, stage: str | None, chain: set[int] | None = None) -> bool:
    """一条旗子管不管得到这个任务的这个阶段。

    纯内存比较，不改任何东西 —— 这样它能被测试直接调用，不用起数据库。

    `chain` 是这个任务的上级链（见 `db.ancestor_ids`）。task 级旗子默认只管
    目标那一行；传了 chain 就是「管这棵子树」——因为父任务的急停必须让已经在
    跑的子任务也停下（#4006 现场：只停父行，子任务继续烧预算）。
    """
    scope = row.get("scope")
    if scope in ("project", "system"):
        return True
    if scope == "task":
        target = str(row.get("target"))
        if target == str(task_id):
            return True
        return bool(chain) and target.isdigit() and int(target) in chain
    if scope == "branch":
        return stage is not None and row.get("target") == stage
    return False


def stop_reason(task_id: int, stage: str | None = None) -> str | None:
    """现在有没有一条生效的旗子管得到它。有就返回一句人话，没有返回 None。

    worker 在每次 `agent.run_stage` 与 `gates.run` 之前调一次。一次 SELECT 读全表
    （这张表最多几行，都是人手点出来的），再在内存里比较。只有存在 task 级旗子时
    才多查一次上级链——没有旗子的时候一次查询都不多。
    """
    rows = db.active_cancels()
    chain = None
    if any(r.get("scope") == "task" for r in rows):
        chain = set(db.ancestor_ids(task_id))
    for row in rows:
        if _matches(row, task_id, stage, chain):
            who = row.get("actor") or "?"
            why = f"：{row['reason']}" if row.get("reason") else ""
            return f"被急停（{row['scope']} {row.get('target') or '全部'}，{who}{why}）"
    return None


def cancel(*, scope: str, target: str | None, actor: str, reason: str = "") -> dict:
    """插一条旗子，并把**还没在跑**的任务立刻标成 cancelled。

    只标 `queued` 与 `waiting_approval`：在跑的那一个在 worker 手里，它会在下一次
    调用前自己看见旗子并收尾（只有那里知道这个阶段已经花了多少钱）。在这里替它
    改状态，worker 的收尾会写回一个不一致的账。

    `task` 级停的是**整棵子树**：父任务被拆成子任务之后，只停父行等于没停
    （#4006 现场：`stopped 0`、父任务卡在 `waiting_children`、子任务还在烧预算）。
    先把旗子插进去（在跑的子任务靠它在下一次检查点自己收尾），再顺手把祖先的
    `waiting_children` 收口——否则那条父任务永远停在「等孩子」。
    """
    scope = (scope or "").strip()
    target = None if target is None else (str(target).strip() or None)
    actor = (actor or "").strip()
    if scope not in SCOPES:
        raise ValueError(f"作用域只能是 {' / '.join(SCOPES)}，收到 {scope!r}")
    if not actor:
        raise ValueError("必须写清楚是谁停的：账本里要有『谁决定的』")
    if scope in ("task", "branch") and not target:
        raise ValueError(f"{scope} 级急停必须有目标（{SCOPE_HELP[scope]}）")
    if scope == "task" and not str(target).isdigit():
        raise ValueError(f"task 级急停的目标必须是任务 id，收到 {target!r}")

    tree = None
    if scope == "task":
        tree = len(db.subtree_ids(int(target)))

    cancel_id = db.add_cancel(scope=scope, target=target, actor=actor, reason=reason)
    stopped = db.stop_tasks(scope=scope, target=target)
    if scope == "task":
        # 子任务被停掉之后，父任务该有结论了（全部 cancelled → failed），
        # 更上层也一样，所以从自己开始沿上级链收一遍。
        for pid in [int(target), *db.ancestor_ids(int(target))]:
            db.settle_parent(pid)
    db.add_decision(
        "kill", actor, reason or f"{scope} {target or '全部'} 急停",
        cancel_id=cancel_id, scope=scope, target=target, stopped=stopped,
    )
    db.add_event("kill", box="KS", cancel_id=cancel_id, scope=scope,
                 target=target, stopped=stopped, subtree=tree)
    return {"cancel_id": cancel_id, "scope": scope, "target": target,
            "stopped": stopped, "subtree": tree}


def _find(cancel_id: int) -> dict:
    row = next((r for r in db.recent_cancels(500) if int(r["id"]) == int(cancel_id)), None)
    if row is None:
        raise LookupError(f"没有 id 为 {cancel_id} 的终止记录")
    return row


def _scope_requeue(row: dict) -> int:
    """把一条旗子作用域内被停下的任务放回队列。

    恢复**不重跑失败过的**（`failed` / `done` 不动）：恢复的意思是「继续之前被我叫停
    的事」。把失败过的也放回去，会让一次手滑的急停变成一串重试账单。
    """
    back = db.requeue_cancelled(scope=row["scope"], target=row["target"], since=row["ts"])
    if row["scope"] == "task" and back and row.get("target"):
        # 停的时候整棵子树一起停、父任务被收口成 failed；回队也得成对——否则
        # 孩子回到队列、父亲还躺在 failed 里。
        for pid in [int(row["target"]), *db.ancestor_ids(int(row["target"]))]:
            db.reopen_parent(pid)
    return back


def _actor(actor: str) -> str:
    actor = (actor or "").strip()
    if not actor:
        raise ValueError("actor_required")
    return actor


def resume(cancel_id: int, *, actor: str, also_requeue: bool = False) -> dict:
    """撤销一条旗子。

    v0.4.2 起**默认只撤旗、不碰任何任务状态**——要让被停下的任务重新跑，得另外调
    `requeue()`。这么拆是因为旧版把两件事揉在一起：想「只是别拦了」的调用会把
    cancelled 的任务全部放回队列，一次误操作就是一笔重试账单。

    `also_requeue=True` 是过渡用的：一条调用完成旧行为。原计划 v0.5.0 删，但 0.5.0 是**基线冻结**、
    不改行为，所以留到之后的第一个 MINOR（删它要一起改 main/api_v1/冒烟与 bot 侧，见 docs/baseline.md §6）。
    """
    actor = _actor(actor)
    row = _find(cancel_id)
    resumed = db.resume_cancel(cancel_id, actor=actor)
    back = _scope_requeue(row) if (resumed and also_requeue) else 0
    label = f"{row['scope']} {row['target'] or '全部'}"
    db.add_decision(
        "resume", actor, f"撤旗 {label}" + ("（并回队）" if also_requeue else ""),
        cancel_id=cancel_id, requeued=back,
    )
    db.add_event("kill.resume", box="KS", cancel_id=cancel_id, requeued=back,
                 also_requeue=bool(also_requeue))
    return {"resumed": bool(resumed), "already_resumed": not resumed,
            "requeued": back, "cancel_id": cancel_id, "scope": row["scope"],
            "target": row["target"]}


def requeue(cancel_id: int, *, actor: str) -> dict:
    """把一条**已经撤销**的旗子停下的任务放回队列。

    旗子还生效时拒绝（400 `kill_still_active`）：这时候回队，worker 的下一次检查点
    会立刻再把任务停掉，等于白回一次队、账单照付。
    """
    actor = _actor(actor)
    row = _find(cancel_id)
    if int(row.get("active") or 0):
        raise PermissionError("kill_still_active")
    back = _scope_requeue(row)
    db.add_decision(
        "requeue", actor, f"回队 {row['scope']} {row['target'] or '全部'}",
        cancel_id=cancel_id, requeued=back,
    )
    db.add_event("kill.requeue", box="KS", cancel_id=cancel_id, requeued=back)
    return {"requeued": back, "cancel_id": cancel_id, "scope": row["scope"],
            "target": row["target"]}


def state() -> dict:
    """页面 ⑦ 要的一份快照：生效中的旗子 ＋ 历史。"""
    return {"active": db.active_cancels(), "history": db.recent_cancels(20)}
