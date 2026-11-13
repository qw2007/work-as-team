"""任务数据的取数口：优先走 `/v1`，`BOT_DATA_SOURCE=db` 时直读库。

为什么留两条腿：拆进程之前 bot 与主系统同库，直读是最短路径；拆完之后 bot 不持库凭据，
`auto` 会自然走 `/v1`。留 `db` 只为过渡期出故障时能一键退回去（`docs/v1-bot-data.md`）。

三条规矩：
1. `v1` 模式下失败**就失败**，不许悄悄退回直读——那样「已经解耦」会变成一句没人验证的话。
2. `auto` 模式下失败退回直读，但必须留一行 warning：这个 500 曾经藏了一整天。
3. 返回形状与 `db` 那一侧保持一致，调用方不用分叉。

**唯一没搬的读口是交接文档**（`db.task_docs`）：`/v1/tasks/{id}` 只给 `{name, chars}`，
而 zip 里的文件名要用 `kind`（`docs/v1-step0-plan.md` §8 已向版面线要批量端点，落地后再搬）。
"""
from __future__ import annotations

import logging
import os

from .. import db
from . import api_client

log = logging.getLogger("uvicorn.error")

SOURCES = ("auto", "v1", "db")


def source() -> str:
    raw = (os.environ.get("BOT_DATA_SOURCE") or "auto").strip().lower()
    return raw if raw in SOURCES else "auto"


def _use_v1() -> bool:
    return source() in ("auto", "v1")


def _miss(exc: Exception, what: str) -> None:
    """`auto` 记一行日志后退回直读；`v1` 原样抛给调用方。"""
    if source() == "auto":
        log.warning("%s 走 /v1 失败，退回直读库：%s: %s", what, type(exc).__name__, exc)
        return
    raise exc


def recent(limit: int = 10) -> list[dict]:
    """最近的任务（`ORDER BY id DESC`），形状同 `db.recent_tasks`。"""
    if _use_v1():
        try:
            return api_client.tasks(limit=limit)
        except (api_client.ApiError, ValueError) as exc:
            _miss(exc, "最近任务")
    return db.recent_tasks(limit=limit)


def since(hours: int, limit: int = 200) -> list[dict]:
    """最近 N 小时里有动作的任务，形状同 `db.tasks_since`。"""
    if _use_v1():
        try:
            return api_client.tasks(limit=limit, since_hours=hours)
        except (api_client.ApiError, ValueError) as exc:
            _miss(exc, "按时间窗口查任务")
    return db.tasks_since(hours=hours)


def detail(task_id: int) -> dict | None:
    """单任务详情（含 `events`/`gates`/`decisions`），形状同 `db.task_detail`。"""
    if _use_v1():
        try:
            return api_client.task(int(task_id))
        except api_client.ApiError as exc:
            if getattr(exc, "code", 0) == 404:
                return None
            _miss(exc, "任务详情")
    return db.task_detail(task_id)


def one(task_id: int) -> dict | None:
    """任务主行（`created_by` 在这里），形状同 `db.get_task`。"""
    if _use_v1():
        try:
            data = api_client.task(int(task_id))
        except api_client.ApiError as exc:
            if getattr(exc, "code", 0) == 404:
                return None
            _miss(exc, "任务主行")
        else:
            task = data.get("task") if isinstance(data, dict) else None
            return task if isinstance(task, dict) else None
    return db.get_task(task_id)
