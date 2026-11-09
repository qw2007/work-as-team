"""规划者会话（P4）：读简报 → 选阶段/拆子任务/分预算 → `set_plan` 落库。

为什么放在 `app/` 而不是 sidecar：规划只读文件、只写数据库，没有 shell、不碰任务
代码。它能做的每件事都有对应的工具函数，工具函数又都过 `app/plan.py` 的校验——
所以不需要一个「隔离得更好」的容器，需要的是**每一步都能被审计**。

一次规划会话最多花 `min(0.02, 任务预算 × 5%)`：规划是为了省钱，不是为了烧钱。
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import agent, db, notes, plan as plan_mod, templates, tools
from .contract import StageIO

log = logging.getLogger(__name__)

PROMPT = "prompts/planner.md"
TIER = "planning"
PLANNER_MAX_USD = 0.02
PLANNER_SHARE = 0.05
ROUNDS = 4


def allowed(task: dict) -> bool:
    """这一单要不要先规划。

    只有「给了预算、还没拆过、也不是子任务」的任务才进规划：子任务不再拆，
    没预算的任务拆不出有意义的数字（`plan.validate` 也会拒），已经拆过的重跑
    不应该再花一次规划钱。
    """
    return (
        task.get("parent_id") is None
        and not task.get("plan")
        and float(task.get("budget_usd") or 0) > 0
    )


def budget_for(task: dict) -> float:
    total = float(task.get("budget_usd") or 0.0)
    return round(max(min(PLANNER_MAX_USD, total * PLANNER_SHARE), 0.001), 6)


def _persist(task: dict, template: dict) -> callable:
    """把一套 plan 变成子任务行。只在 `set_plan` 里被调用一次。"""

    def _run(plan: dict) -> list[int]:
        parent_id = int(task["id"])
        template_id = task.get("template") or "default"
        created: list[int] = []
        previous: int | None = None
        for item in plan["subtasks"]:
            row = db.create_task(
                title=item["title"],
                brief=item["brief"] or f'父任务 #{parent_id} 的第 {len(created) + 1} 块',
                template=template_id,
                stage=item["stages"][0],
                budget_usd=item["budget"],
                created_by=task.get("created_by") or "planner",
                parent_id=parent_id,
                depends_on=[previous] if previous else [],
                stage_scope=item["stages"],
            )
            created.append(int(row["id"]))
            previous = int(row["id"])
        db.set_plan(parent_id, plan)
        if task.get("task_dir"):
            notes.write_plan(task["task_dir"], plan)
        db.add_decision(
            "planner", "auto",
            f"任务 {parent_id} 的规划：{plan_mod.summarize(plan)}",
            task_id=parent_id,
        )
        db.add_event("planner.plan", task_id=parent_id, subtasks=created,
                     allocated=plan["budget"]["allocated"])
        plan["created"] = created
        return created

    return _run


def run(task: dict, *, api_key: str | None = None) -> dict:
    """跑一次规划会话。返回 `{ok, plan, cost, note, created}`。

    不抛异常：规划失败不该把任务打挂——调用方（worker）按 `ok=False` 继续按
    老路跑，只是没有拆分。
    """
    task_id = int(task["id"])
    task_dir = Path(task.get("task_dir") or "/srv/workspaces") / f"task-{task_id}"
    template_id = task.get("template") or "default"
    template = templates.load_template(template_id)
    cap = budget_for(task)
    state: dict = {
        "task": {**task, "task_dir": task_dir},
        "template": template,
        "task_dir": task_dir,
        "budget_usd": float(task.get("budget_usd") or 0),
        "spent_usd": float(task.get("spent_usd") or 0),
        "planner_cost": 0.0,
        "allocated_usd": db.children_budget(task_id),
        "drafts": [],
        "saved": False,
        "asked": "",
        "finished": False,
        "note": "",
    }
    state["persist"] = _persist({**task, "task_dir": task_dir}, template)

    io = StageIO(
        task_id=str(task_id),
        stage="planner",
        template=template_id,
        tier=TIER,
        budget_usd=float(task.get("budget_usd") or 0),
        spent_usd=float(task.get("spent_usd") or 0),
        inputs={"title": task.get("title") or "", "brief": task.get("brief") or "",
                "template": template_id},
    )

    def before_round() -> str | None:
        if state["planner_cost"] >= cap:
            return f"规划预算 ${cap:.4f} 已用完"
        if state["asked"]:
            return "已经问过人了，等人回答"
        if state["finished"]:
            return "已声明规划结束"
        return None

    try:
        result, calls = agent.run_stage_agent(
            io, PROMPT,
            tool_names=tools.PLANNER_TOOLS,
            root=task_dir,
            rounds=ROUNDS,
            api_key=api_key,
            before_round=before_round,
            ctx={"plan": state},
        )
    except Exception as exc:  # noqa: BLE001 —— 规划失败退化成不拆，不打断任务
        log.warning("任务 %s 规划抛异常：%s", task_id, exc)
        return {"ok": False, "plan": None, "cost": 0.0, "note": f"{type(exc).__name__}: {exc}",
                "created": []}

    cost = round(sum(c.cost_usd for c in calls), 6)
    state["planner_cost"] = cost
    saved = bool(state.get("saved"))
    note = state.get("note") or state.get("asked") or result.note or ""
    if cost >= cap and not saved:
        note = f"{note}（规划花费 ${cost:.4f} 已到上限 ${cap:.4f}）"
    db.add_event("planner.cost", task_id=task_id, box="PL", cost_usd=cost, cap_usd=cap,
                 saved=saved)
    if state.get("asked"):
        db.add_decision("planner", "auto", f"规划者提问：{state['asked']}", task_id=task_id)
    return {
        "ok": saved,
        "plan": state.get("plan") if saved else None,
        "cost": cost,
        "note": note,
        "created": list((state.get("plan") or {}).get("created") or []),
        "asked": state.get("asked") or "",
    }
