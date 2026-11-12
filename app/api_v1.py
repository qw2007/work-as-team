"""`/v1`：给程序与 bot 用的版本化契约。

和 `/api/*` 的区别不是路径，是**承诺**：

- `/v1/*`：字段只增不改；改要升 `/v2`。鉴权用服务令牌（`Authorization: Bearer`），
  不认会话 cookie；`/api/*` 反过来只认 cookie。两条门互不降级（见
  `docs/decoupling-bot-web.md` §5）。
- 这里只放**只读**端点；写操作（approve/reject/kill/resume）等 bot 侧切完读口再接，
  一次只动一层，出问题时知道是哪一层。
"""

from __future__ import annotations

import os
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import db
from . import settings as settingsmod

router = APIRouter(prefix="/v1")


def _tokens() -> list[str]:
    out = [os.environ.get("SERVICE_TOKEN") or "", os.environ.get("SERVICE_TOKEN_PREV") or ""]
    return [t.strip() for t in out if t and t.strip()]


def enabled() -> bool:
    """没有配服务令牌时 `/v1` 整体不注册——不给一个「谁都能进」的口子。"""
    return bool(_tokens())


def _authorised(request: Request) -> bool:
    got = (request.headers.get("authorization") or "").strip()
    if not got.lower().startswith("bearer "):
        return False
    value = got[7:].strip()
    return any(secrets.compare_digest(value, t) for t in _tokens())


def _guard(request: Request) -> None:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌（Authorization: Bearer）")


def _money(value) -> str | None:
    """金额一律十进制字符串：float 在跨语言时会出现 0.30000000000000004。"""
    if value is None:
        return None
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return None


@router.get("/health")
def health(request: Request) -> JSONResponse:
    _guard(request)
    from .config import get_settings

    snapshot = {"status": "ok", "version": get_settings().version}
    return JSONResponse(
        {
            "status": snapshot.get("status"),
            "degraded": snapshot.get("degraded") or [],
            "version": snapshot.get("version"),
        }
    )


@router.get("/tasks")
def tasks(request: Request, status: str | None = None, limit: int = 20) -> JSONResponse:
    _guard(request)
    rows = db.recent_tasks(limit=max(1, min(int(limit), 100)))
    if status:
        rows = [r for r in rows if r.get("status") == status]
    return JSONResponse(
        {
            "tasks": [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                    "stage": r["stage"],
                    "template": r.get("template"),
                    "spent_usd": _money(r.get("spent_usd")),
                    "updated_at": r.get("updated_at"),
                }
                for r in rows
            ]
        }
    )


@router.get("/tasks/{task_id}")
def task_detail(request: Request, task_id: int) -> JSONResponse:
    _guard(request)
    detail = db.task_detail(task_id)
    if not detail:
        raise HTTPException(status_code=404, detail="task_not_found")
    task = dict(detail["task"])
    task["spent_usd"] = _money(task.get("spent_usd"))
    task["budget_usd"] = _money(task.get("budget_usd"))
    return JSONResponse(
        {
            "task": task,
            "artifacts": detail.get("artifacts") or [],
            "gates": detail.get("gates") or [],
            "decisions": detail.get("decisions") or [],
        }
    )


@router.get("/approvals")
def approvals(request: Request) -> JSONResponse:
    _guard(request)
    rows = db.waiting_tasks()
    return JSONResponse(
        {
            "approvals": [
                {
                    "task_id": r["id"],
                    "title": r["title"],
                    "stage": r["stage"],
                    "gate": r.get("waiting_approval"),
                    "asked_at": r.get("updated_at"),
                }
                for r in rows
            ]
        }
    )


@router.get("/bot/state")
def bot_state(request: Request) -> JSONResponse:
    _guard(request)
    try:
        from . import bot_panel
    except ImportError:
        raise HTTPException(status_code=404, detail="bot_not_installed") from None
    if not bot_panel.installed():
        raise HTTPException(status_code=404, detail="bot_not_installed")
    state = bot_panel.state()
    state["switches"] = [
        {**row, "source": settingsmod.source(row["key"])} for row in state.get("switches") or []
    ]
    return JSONResponse(state)
