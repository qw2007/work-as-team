"""规划结果的校验与预算切分（P4）。

这里只做一件事：**一条 plan 合不合法**。谁写进来（模型、人、测试）不管，
过了这里才允许变成 `tasks.plan` 与子任务行——因为「父预算 = 子预算之和 ≤ 任务预算」
这条如果只写在提示词里，模型多写一个 0 就没人拦得住。

三个来源的数字要对得上：

    task.budget_usd            ← 父任务的总预算（建任务时定）
    task.spent_usd             ← 父任务自己已经花掉的（规划会话本身也算）
    Σ subtask.budget_usd       ← 这次要分出去的

要求 `spent + planner_cost + Σsubtask ≤ budget_usd`。超过就拒，并把三个数字
原样回给调用者（模型看到数字才知道该往下压多少，看到「超预算」只会瞎猜）。
"""

from __future__ import annotations

MAX_SUBTASKS = 3
# 单块下限不是「不是零」的意思，是「够跑一轮」的意思。#657 的教训：design 分到
# $0.01，一次 reasoner 调用就 $0.0108，子任务开局即超支。按实测：goal $0.002、
# design $0.008、dev $0.02、eng $0.003、deliver $0.003 —— 单阶段最少也要 0.02。
MIN_SUBTASK_USD = 0.02
MAX_TITLE = 120
MAX_BRIEF = 4000


class PlanError(ValueError):
    """规划结果不合法。文本直接回给模型/人，所以要说清是哪个数字不对。"""


def stage_ids(template: dict) -> list[str]:
    """模板允许的阶段 id，按模板顺序。`replaces` 之类的合并此时已经做完了。"""
    return [str(s["id"]) for s in (template.get("stages") or [])]


def _num(value, what: str) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise PlanError(f"{what} 必须是数字（收到 {value!r}）")
    if out != out or out in (float("inf"), float("-inf")):
        raise PlanError(f"{what} 不是有效数字（收到 {value!r}）")
    return out


def _stages(raw, allowed: list[str], idx: int) -> list[str]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise PlanError(f"subtasks[{idx}].stages 必须是非空数组（模板允许：{'、'.join(allowed)}）")
    picked = [str(x) for x in raw]
    unknown = [x for x in picked if x not in allowed]
    if unknown:
        raise PlanError(
            f"subtasks[{idx}].stages 里有模板没有的阶段：{'、'.join(unknown)}"
            f"（允许：{'、'.join(allowed)}）"
        )
    # 顺序必须跟着模板走：子任务是按顺序跑阶段的，乱序等于让 worker 往回跳。
    ordered = [s for s in allowed if s in picked]
    if ordered != picked:
        raise PlanError(
            f"subtasks[{idx}].stages 的顺序必须是模板顺序：期望 {'→'.join(ordered)}，收到 {'→'.join(picked)}"
        )
    return ordered


def validate(
    plan,
    *,
    template: dict,
    budget_usd: float,
    spent_usd: float = 0.0,
    planner_cost: float = 0.0,
    allocated_usd: float = 0.0,
) -> dict:
    """校验并规范化一条 plan。不合法抛 `PlanError`，合法返回补全后的 dict。

    `allocated_usd` 是父任务下**已经存在**的子任务预算之和（重规划时会用到）：
    新的一份 plan 不能把已经分出去的钱再算一遍，否则重规划一次就超一次。
    """
    if not isinstance(plan, dict):
        raise PlanError("plan 必须是对象，形如 {subtasks: [...], notes: '...'}")
    raw_subs = plan.get("subtasks")
    if not isinstance(raw_subs, (list, tuple)) or not raw_subs:
        raise PlanError("plan.subtasks 必须是非空数组")

    allowed = stage_ids(template)
    if not allowed:
        raise PlanError("模板里没有任何阶段，无法规划")

    subs: list[dict] = []
    for idx, item in enumerate(raw_subs):
        if not isinstance(item, dict):
            raise PlanError(f"subtasks[{idx}] 必须是对象")
        title = str(item.get("title") or "").strip()
        if not title:
            raise PlanError(f"subtasks[{idx}].title 不能为空")
        if len(title) > MAX_TITLE:
            raise PlanError(f"subtasks[{idx}].title 太长（{len(title)} > {MAX_TITLE}）")
        brief = str(item.get("brief") or "").strip()
        if len(brief) > MAX_BRIEF:
            raise PlanError(f"subtasks[{idx}].brief 太长（{len(brief)} > {MAX_BRIEF}）")
        stages = _stages(item.get("stages"), allowed, idx)
        budget = _num(item.get("budget"), f"subtasks[{idx}].budget")
        if budget < MIN_SUBTASK_USD:
            raise PlanError(
                f"subtasks[{idx}].budget 太小：${budget:.4f} < 下限 ${MIN_SUBTASK_USD:.3f}"
            )
        subs.append({"title": title, "brief": brief, "stages": stages, "budget": round(budget, 6)})

    if len(subs) > MAX_SUBTASKS:
        raise PlanError(
            f"子任务最多 {MAX_SUBTASKS} 个（收到 {len(subs)} 个）；再多请走 ask_human 让人拆"
        )
    if not isinstance(allocated_usd, (int, float)) or allocated_usd < 0:
        raise PlanError(f"allocated_usd 非法：{allocated_usd!r}")

    task_budget = _num(budget_usd, "任务预算")
    already = _num(spent_usd, "父任务已花") + _num(planner_cost, "规划花费") + float(allocated_usd)
    wanted = round(sum(s["budget"] for s in subs), 6)
    pool = round(task_budget - already, 6)
    if task_budget <= 0:
        raise PlanError(f"任务没有预算（budget_usd={task_budget}），不能按预算拆分")
    if wanted > pool + 1e-9:
        raise PlanError(
            f"预算超了：任务预算 ${task_budget:.4f}，已占用 ${already:.4f}"
            f"（父任务已花 + 规划花费 + 已分出去），这次还要分 ${wanted:.4f}，"
            f"只剩 ${max(pool, 0):.4f}。请把子任务预算压到总和 ≤ ${max(pool, 0):.4f}。"
        )

    notes = str(plan.get("notes") or "").strip()
    return {
        "subtasks": subs,
        "notes": notes,
        "budget": {
            "task_budget": round(task_budget, 6),
            "allocated": wanted,
            "reserved_before": round(already, 6),
            "left_after": round(pool - wanted, 6),
        },
        "template_stages": allowed,
    }


def summarize(plan: dict) -> str:
    """一句人能读懂的摘要，给决策账本与页面用。"""
    subs = plan.get("subtasks") or []
    budget = plan.get("budget") or {}
    parts = "、".join(
        f'{s["title"]}（{"→".join(s["stages"])}，${s["budget"]:.3f}）' for s in subs
    )
    return (
        f'{len(subs)} 个子任务：{parts}；分掉 ${budget.get("allocated", 0):.4f}，'
        f'任务预算 ${budget.get("task_budget", 0):.4f}'
    )
