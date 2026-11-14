"""建任务前的讨论区（D1）：把「要做什么」谈清楚，再把草稿提交成任务。

为什么单独一个模块、而不是在 `main.py` 里写一个路由：这段逻辑要同时守住三件事——
事实从哪来（模板/比赛/账本）、草稿到什么程度算够、以及每轮花多少钱。
放进路由之后，这三件事会分别漂：事实口径埋进 SQL、完整度判断散成手写 if、
花费只在响应里露一次。

只读写 `discussions` 表；**任务行只在 `accept()` 里建一次**，且仍走 `db.create_task`。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

from . import agent, competitions, db, prompts, settings, templates

KEEP_DAYS = 7
MIN_BRIEF = 40
MIN_BUDGET = 0.5
MAX_TOKENS = 2048
MAX_TOOL_ROUNDS = 3
SYSTEM_PROMPT = "prompts/00-intake.md"
TASK_PROMPT = "prompts/00-task-talk.md"
TIERS = ("code-cheap", "planning")
KINDS = ("intake", "task")

_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.MULTILINE)


class IntakeError(RuntimeError):
    """讨论区拒绝服务：开关关着、轮次用完、钱花完了、草稿没齐。"""


def _flag(name: str, default: str) -> str:
    # 库优先、env 兜底：面板上改开关不必重启容器（见 app/settings.py）。
    return settings.get(name, default)


def enabled() -> bool:
    return _flag("INTAKE_ENABLED", "1").lower() not in {"0", "false", "no", "off"}


def max_turns() -> int:
    try:
        return max(2, int(_flag("INTAKE_MAX_TURNS", "8")))
    except ValueError:
        return 8


def max_cost() -> float:
    try:
        return max(0.0, float(_flag("INTAKE_MAX_COST_USD", "0.02")))
    except ValueError:
        return 0.02


# ---- 事实 -----------------------------------------------------------------

def _template_facts() -> list[dict]:
    """每个模板一行：id、名字、阶段名、门禁总数、默认总预算。

    门禁数而不列门禁名：列表要给模型看「这个模板严不严」，不需要它背 Q 编号；
    真要细节时它会调 `show_template`。
    """
    out: list[dict] = []
    for tid in templates.list_templates():
        try:
            doc = templates.load_template(tid)
        except Exception:  # noqa: BLE001 —— 坏模板不该把整个讨论区打挂
            continue
        stages = doc.get("stages") or []
        budgets = doc.get("budget") or {}
        out.append(
            {
                "id": tid,
                "name": doc.get("name") or tid,
                "stages": [s.get("name") or s.get("id") or "" for s in stages],
                "gates": sum(len(s.get("gates") or []) for s in stages),
                "total_usd": budgets.get("usd"),
            }
        )
    return out


def _competition_facts() -> dict:
    try:
        cur = competitions.current()
        return {
            "current": cur["competition"],
            "metric": cur.get("metric") or "",
            "acceptance": cur.get("acceptance") or "",
            "daily_submits": competitions.daily_submits(),
            "all": competitions.ids(),
        }
    except Exception:  # noqa: BLE001
        return {"current": "", "metric": "", "acceptance": "", "daily_submits": 0, "all": []}


def _ledger_facts(days: int = 7) -> list[dict]:
    """近 N 天按状态计数。给讨论提供「这个系统最近跑成什么样」的底。"""
    try:
        with db.get_pool().connection(timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT status, count(*) FROM tasks
                     WHERE created_at > now() - make_interval(days => %s)
                     GROUP BY status ORDER BY count(*) DESC
                    """,
                    (days,),
                )
                return [{"status": row[0], "tasks": int(row[1])} for row in cur.fetchall()]
    except Exception:  # noqa: BLE001
        return []


def facts() -> dict:
    return {
        "templates": _template_facts(),
        "competition": _competition_facts(),
        "recent": _ledger_facts(),
    }


def fact_text() -> str:
    """把事实渲染成给模型看的一小段。只放它做决定所需的字段。"""
    f = facts()
    lines = ["## 系统事实（来自代码与账本，不要改写成别的说法）", ""]
    lines.append("### 可用模板")
    for t in f["templates"]:
        lines.append(
            f"- `{t['id']}`：{t['name']}；阶段 {', '.join(t['stages']) or '无'}；"
            f"门禁 {t['gates']} 个；默认总预算 {t['total_usd'] or '未设'} 美元"
        )
    comp = f["competition"]
    if comp["current"]:
        lines.append("")
        lines.append("### 当前比赛")
        lines.append(
            f"- `{comp['current']}`；主指标 {comp['metric'] or '未设'}；"
            f"验收线 {comp['acceptance'] or '未设'}；平台每日提交上限 {comp['daily_submits']}"
        )
        others = [c for c in comp["all"] if c != comp["current"]]
        if others:
            lines.append(f"- 已登记的其他比赛：{', '.join(others)}")
    if f["recent"]:
        lines.append("")
        lines.append("### 近 7 天任务")
        lines.append("- " + "、".join(f"{r['status']} {r['tasks']}" for r in f["recent"]))
    return "\n".join(lines)


# ---- 工具（模型可调） ------------------------------------------------------

_TOOL_SPECS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "list_templates",
            "description": "列出可用模板（id、阶段、门禁数、默认总预算）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_template",
            "description": "看一个模板的阶段、门禁、档位与工作区读写矩阵。",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "模板 id"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_competitions",
            "description": "列出已登记的 Kaggle 比赛与当前生效的那个（指标/验收线/提交上限）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recent_stats",
            "description": "近 7 天任务按状态的数量。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


_TASK_TOOL_SPECS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "task_summary",
            "description": "这个任务的标题/内容/模板/状态/当前阶段/预算与已花/等待的人工确认。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recent_events",
            "description": "这个任务最近 20 条事件（类型、时间、载荷摘要）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gate_history",
            "description": "这个任务的门禁记录：阶段、门禁、第几轮、结果、退出码、输出尾部。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_costs",
            "description": "按阶段列执行记录：档位、循环次数、状态、花费、人工耗时与成本。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "artifact_list",
            "description": "这个任务的交付物清单：阶段、名字、格式、字数。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decisions",
            "description": "这个任务的决策账本：时间、类型、是谁、理由。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _short(value: Any, limit: int = 300) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[:limit] + "…"


def _task_facts_text(task_id: int) -> str:
    """任务问答的系统事实：一行任务摘要 + 计数。细节让模型调工具去拿。"""
    detail = db.task_detail(task_id) or {}
    task = detail.get("task") or {}
    if not task:
        return "## 任务事实\n\n- 任务不存在或已被清理"
    runs = detail.get("runs") or []
    gates = detail.get("gates") or []
    artifacts = detail.get("artifacts") or []
    return "\n".join(
        [
            "## 任务事实（来自账本，不要改写成别的说法）",
            "",
            f"- 任务 #{task['id']}：{task.get('title') or '(无标题)'}；状态 {task.get('status')}；"
            f"当前阶段 {task.get('stage') or '—'}；模板 `{task.get('template')}`",
            f"- 预算 ${float(task.get('budget_usd') or 0):.2f}，已花 ${float(task.get('spent_usd') or 0):.4f}；"
            f"等待确认 {task.get('waiting_approval') or '无'}",
            f"- 执行记录 {len(runs)} 次，门禁 {len(gates)} 条，交付物 {len(artifacts)} 份",
            "",
            "需要细节时调工具（task_summary / recent_events / gate_history / run_costs / artifact_list / decisions）；"
            "这些工具都只读，且只覆盖这一个任务。",
        ]
    )


def _run_tool(name: str, args: dict[str, Any], *, task_id: int | None = None) -> str:
    """工具只读、只返回文本。任何异常都变成给模型看的错误文本，不向上抛。"""
    try:
        if task_id is not None:
            detail = db.task_detail(task_id) or {}
            task = detail.get("task") or {}
            if not task:
                return f"任务 #{task_id} 不存在或已被清理"
            if name == "task_summary":
                return json.dumps(
                    {
                        "task": {
                            key: task.get(key)
                            for key in ("id", "title", "brief", "template", "stage", "status",
                                        "budget_usd", "spent_usd", "waiting_approval",
                                        "created_at", "updated_at")
                        },
                        "runs": len(detail.get("runs") or []),
                        "gates": len(detail.get("gates") or []),
                        "artifacts": len(detail.get("artifacts") or []),
                    },
                    ensure_ascii=False,
                    default=str,
                )
            if name == "recent_events":
                rows = (detail.get("events") or [])[-20:]
                return json.dumps(
                    [{"ts": e.get("ts"), "kind": e.get("kind"), "payload": _short(e.get("payload"), 200)} for e in rows],
                    ensure_ascii=False,
                    default=str,
                )
            if name == "gate_history":
                rows = (detail.get("gates") or [])[-40:]
                return json.dumps(
                    [
                        {
                            "ts": g.get("ts"), "stage": g.get("stage"), "gate": g.get("gate"),
                            "iteration": g.get("iteration"), "result": g.get("result"),
                            "exit_code": g.get("exit_code"), "output": _short(g.get("output"), 300),
                        }
                        for g in rows
                    ],
                    ensure_ascii=False,
                    default=str,
                )
            if name == "run_costs":
                return json.dumps(
                    [
                        {
                            "stage": r.get("stage"), "tier": r.get("tier"), "status": r.get("status"),
                            "loops": r.get("loops"), "cost_usd": r.get("cost_usd"),
                            "human_minutes": r.get("human_minutes"),
                        }
                        for r in (detail.get("runs") or [])
                    ],
                    ensure_ascii=False,
                    default=str,
                )
            if name == "artifact_list":
                return json.dumps(
                    [
                        {"stage": a.get("stage"), "name": a.get("name"), "format": a.get("format"), "chars": a.get("chars")}
                        for a in (detail.get("artifacts") or [])
                    ],
                    ensure_ascii=False,
                    default=str,
                )
            if name == "decisions":
                return json.dumps(
                    [
                        {"ts": d.get("ts"), "kind": d.get("kind"), "actor": d.get("actor"), "reason": _short(d.get("reason"), 200)}
                        for d in (detail.get("decisions") or [])
                    ],
                    ensure_ascii=False,
                    default=str,
                )
            return f"未知工具：{name}"
        if name == "list_templates":
            return json.dumps(_template_facts(), ensure_ascii=False)
        if name == "show_template":
            doc = templates.load_template(str(args.get("name") or ""))
            return json.dumps(
                {
                    "id": doc.get("id"),
                    "name": doc.get("name"),
                    "stages": [
                        {
                            "id": s.get("id"),
                            "name": s.get("name"),
                            "tier": s.get("tier"),
                            "gates": s.get("gates") or [],
                            "workspace": s.get("workspace"),
                        }
                        for s in (doc.get("stages") or [])
                    ],
                    "budget": doc.get("budget"),
                },
                ensure_ascii=False,
            )
        if name == "list_competitions":
            return json.dumps(_competition_facts(), ensure_ascii=False)
        if name == "recent_stats":
            return json.dumps(_ledger_facts(), ensure_ascii=False)
        return f"未知工具：{name}"
    except Exception as exc:  # noqa: BLE001
        return f"工具 {name} 失败：{type(exc).__name__}: {exc}"


# ---- 草稿与完整度 ----------------------------------------------------------

def _clean_draft(raw: Any) -> dict:
    """只接受已知字段并做类型收敛。模型多给的键静默丢弃（它们不会进任务行）。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(raw.get("title"), str):
        out["title"] = raw["title"].strip()[:120]
    if isinstance(raw.get("brief"), str):
        out["brief"] = raw["brief"].strip()
    if isinstance(raw.get("template"), str):
        out["template"] = raw["template"].strip()
    if isinstance(raw.get("acceptance"), str):
        out["acceptance"] = raw["acceptance"].strip()
    if "priority" in raw:
        try:
            out["priority"] = min(100, max(1, int(raw["priority"])))
        except (TypeError, ValueError):
            pass
    if "budget_usd" in raw:
        try:
            out["budget_usd"] = max(0.0, float(raw["budget_usd"]))
        except (TypeError, ValueError):
            pass
    return out


def _priority(raw: Any) -> int | None:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return min(100, max(1, value))


def _parse_reply(text: str) -> dict:
    """从模型输出里取那个 JSON 对象。取不到就把整段当 `say`，不让讨论卡死。"""
    cleaned = _FENCE.sub("", text or "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            questions = data.get("questions")
            return {
                "say": str(data.get("say") or "").strip(),
                "questions": [str(q).strip() for q in questions if str(q).strip()][:2]
                if isinstance(questions, list)
                else [],
                "draft": _clean_draft(data.get("draft")),
            }
    return {"say": cleaned.strip()[:2000], "questions": [], "draft": {}}


def _complete(row: dict) -> tuple[bool, list[str]]:
    """草稿完整度。返回 (是否齐全, 缺什么)。

    缺什么要写成人话——它会显示在界面上，也会进下一轮提示；
    只回一个 false 等于让人自己猜。
    """
    missing: list[str] = []
    if not (row.get("title") or "").strip():
        missing.append("标题")
    if len((row.get("brief") or "").strip()) < MIN_BRIEF:
        missing.append(f"任务内容（至少 {MIN_BRIEF} 字）")
    tid = (row.get("template") or "").strip()
    if tid:
        try:
            templates.load_template(tid)
        except Exception:  # noqa: BLE001
            missing.append(f"模板 `{tid}` 不存在")
    if not (row.get("acceptance") or "").strip():
        missing.append("验收标准")
    # 还有没答的疑问就不算齐：模型在末尾写了「想先确认：…」，说明它自己认为
    # 有东西没定下来；此时允许采纳 = 让用户跳过问题直接建任务，任务里那几条会被当成已知。
    turns = row.get('transcript') or []
    for t in reversed(turns):
        if (t.get('role') or '') != 'assistant':
            continue
        text = _assistant_turn_text(str(t.get('content') or ''))
        if '想先确认：' in text:
            missing.append('还有没答的疑问（见对话末尾）')
        break
    return (not missing, missing)


# ---- 对外接口 -------------------------------------------------------------

def create(*, kind: str = "intake", actor: str = "", tier: str = "code-cheap",
           task_id: int | None = None) -> dict:
    if not enabled():
        raise IntakeError("讨论区没开（INTAKE_ENABLED=0）")
    if kind not in KINDS:
        raise IntakeError(f"kind 只能是 {'/'.join(KINDS)}")
    if kind == "task" and not task_id:
        raise IntakeError("task 讨论必须带 task_id")
    if kind == "task":
        if not db.get_task(int(task_id)):
            raise IntakeError(f"任务 #{task_id} 不存在")
    if tier not in TIERS:
        raise IntakeError(f"档位只能是 {'/'.join(TIERS)}")
    row = db.create_discussion(kind, actor=actor, tier=tier, task_id=task_id)
    return {"id": row["id"], "kind": kind, "tier": tier, "created_at": row["created_at"]}


def get(discussion_id: int) -> dict:
    row = db.get_discussion(discussion_id)
    if not row:
        raise IntakeError(f"讨论 {discussion_id} 不存在")
    ok, missing = _complete(row)
    return {**row, "complete": ok, "missing": missing}


def _history(row: dict) -> list[dict]:
    turns = row.get("transcript") or []
    keep = turns[-10:]
    out = []
    for t in keep:
        role = t.get("role") or "user"
        if role not in ("user", "assistant"):
            continue
        content = str(t.get("content") or "")
        # 历史上 assistant 存的是模型原文 JSON；喂回模型前先洗成人话，
        # 否则它会把「自己上一条 JSON」当范例继续输出 JSON。
        if role == "assistant":
            content = _assistant_turn_text(content)
        out.append({"role": role, "content": content})
    return out


def _assistant_turn_text(content: str) -> str:
    """写进 transcript 的那一句（人话），而不是模型原文。

    模型回的是 JSON（{"say","questions","draft"}），原文进 transcript 会让回放/历史上下
    都看到一坨转义 JSON：人读不懂，模型下一轮还会把它当"自己刚说过的话"再学一遍。
    所以落库前拆成 say + 想先确认，draft 本来就有独立的列。
    """
    text = str(content or "")
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001 —— 不是 JSON 就是纯文本，原样返回
        return text
    if not isinstance(parsed, dict) or "say" not in parsed:
        return text
    out = str(parsed.get("say") or "")
    questions = parsed.get("questions") or []
    if questions:
        out += "\n想先确认：" + "；".join(str(q) for q in questions)
    return out


def say(discussion_id: int, text: str, *, actor: str = "") -> dict:
    """用户说一句，模型回一句，草稿跟着更新。

    闸门顺序：轮次 → 金额。轮次先查是因为它免费；金额要先把这一轮的钱花出去才知道。
    """
    if not enabled():
        raise IntakeError("讨论区没开（INTAKE_ENABLED=0）")
    user_text = (text or "").strip()
    if not user_text:
        raise IntakeError("说点什么再发")

    row = get(discussion_id)
    if row.get("accepted_at"):
        raise IntakeError("这条讨论已经建过任务了")
    if int(row.get("turns") or 0) >= max_turns():
        raise IntakeError(f"这条讨论的轮次用完了（上限 {max_turns()} 轮）")
    if float(row.get("cost_usd") or 0) >= max_cost():
        raise IntakeError(f"这条讨论的钱花完了（上限 ${max_cost():.2f}）")

    transcript_text = prompts.load(SYSTEM_PROMPT)[0]
    if (row.get("kind") or "intake") == "task":
        system_prompt = prompts.load(TASK_PROMPT)[0]
        system = system_prompt + "\n\n" + _task_facts_text(int(row.get("task_id") or 0))
        tool_specs = _TASK_TOOL_SPECS
        task_scope = int(row.get("task_id") or 0)
    else:
        system = transcript_text + "\n\n" + fact_text()
        tool_specs = _TOOL_SPECS
        task_scope = None
    messages = [{"role": "system", "content": system}]
    messages.extend(_history(row))
    messages.append({"role": "user", "content": user_text})

    db.append_turn(discussion_id, "user", user_text)
    tier = row.get("tier") or "code-cheap"

    total = 0.0
    content = ""
    for _round in range(MAX_TOOL_ROUNDS + 1):
        use_tools = _round < MAX_TOOL_ROUNDS and len(messages) < 40
        try:
            body, headers, _latency = agent._post(
                tier, messages, MAX_TOKENS, tools=tool_specs if use_tools else None
            )
        except Exception as exc:  # noqa: BLE001
            raise IntakeError(f"模型调用失败：{type(exc).__name__}: {exc}") from exc
        total += float(agent._cost(body, headers) or 0)
        message = ((body.get("choices") or [{}])[0].get("message") or {})
        calls = message.get("tool_calls") or []
        if not calls:
            content = str(message.get("content") or "")
            break
        messages.append(
            {
                "role": "assistant",
                "content": str(message.get("content") or ""),
                "tool_calls": calls,
            }
        )
        for index, call in enumerate(calls[:4]):
            fn = call.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or f"call_{_round}_{index}",
                    "content": _run_tool(str(fn.get("name") or ""), args if isinstance(args, dict) else {}, task_id=task_scope),
                }
            )
    else:
        messages.append({"role": "user", "content": "工具轮次用完。只输出那个 JSON 对象。"})
        body, headers, _latency = agent._post(tier, messages, MAX_TOKENS)
        total += float(agent._cost(body, headers) or 0)
        content = str(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")

    parsed = _parse_reply(content)
    if task_scope:
        db.update_discussion(discussion_id, cost_usd=total)
        db.append_turn(discussion_id, "assistant", _assistant_turn_text(content))
        row = get(discussion_id)
        return {
            "id": discussion_id,
            "kind": "task",
            "task_id": task_scope,
            "reply": parsed["say"],
            "turns": row.get("turns"),
            "cost_usd": row.get("cost_usd"),
            "tier": row.get("tier"),
        }
    merged = {
        key: row.get(key)
        for key in ("title", "brief", "template", "priority", "budget_usd", "acceptance")
    }
    merged.update(parsed["draft"])
    if parsed["draft"].get("priority") is not None:
        merged["priority"] = _priority(parsed["draft"]["priority"]) or merged.get("priority")
    db.update_discussion(discussion_id, draft=parsed["draft"], cost_usd=total)
    db.append_turn(discussion_id, "assistant", _assistant_turn_text(content))

    row = get(discussion_id)
    ok, missing = _complete(row)
    return {
        "id": discussion_id,
        "reply": parsed["say"],
        "questions": parsed["questions"],
        "draft": {k: row.get(k) for k in ("title", "brief", "template", "priority", "budget_usd", "acceptance")},
        "missing": missing,
        "complete": ok,
        "turns": row.get("turns"),
        "cost_usd": row.get("cost_usd"),
        "tier": row.get("tier"),
    }


def accept(discussion_id: int, *, actor: str = "") -> dict:
    """把草稿建成任务。重复采纳、草稿不齐都拒绝——队列里不写半成品。"""
    row = get(discussion_id)
    if (row.get("kind") or "intake") == "task":
        raise IntakeError("任务问答不建任务")
    if row.get("accepted_at"):
        raise IntakeError(f"这条讨论已经建过任务 #{row.get('created_task_id')}")
    ok, missing = _complete(row)
    if not ok:
        raise IntakeError("草稿还没齐：" + "、".join(missing))

    template = (row.get("template") or "default").strip() or "default"
    doc = templates.load_template(template)
    budget = float(row.get("budget_usd") or 0)
    if budget <= 0:
        budget = float((doc.get("budget") or {}).get("usd") or 0)
    task = db.create_task(
        str(row.get("title") or "").strip()[:120] or "hello",
        brief=str(row.get("brief") or ""),
        template=template,
        budget_usd=budget,
    )
    if not db.accept_discussion(discussion_id, task_id=int(task["id"])):
        raise IntakeError("这条讨论刚刚被另一处采纳了")
    db.add_event("discussion.accept", task_id=int(task["id"]), discussion_id=discussion_id)
    db.add_decision(
        "intake",
        actor or "human",
        f"讨论 #{discussion_id} 建任务 #{task['id']}：{row.get('title')}",
        task_id=int(task["id"]),
        discussion_id=discussion_id,
    )
    return {"ok": True, "discussion_id": discussion_id, "task_id": int(task["id"])}


def prune(days: int = KEEP_DAYS) -> int:
    """清理旧讨论。返回删了几行；调用方负责记事件。"""
    return db.prune_discussions(days)
