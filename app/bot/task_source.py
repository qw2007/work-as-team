"""任务取数口：bot 侧读任务只走 `/v1`（A4 之后 bot 不持数据库凭据）。

`auto` 与 `v1` 现在是同一件事——**都只走 `/v1`**，失败就抛（A4 之前 `auto` 会悄悄
退回直读库，那让「bot 碰不到库」永远只是说法）。`auto` 这个名字保留，是因为
`BOT_DATA_SOURCE` 在 `.env` 里还写着它，改了会让旧部署白屏。

四个口：
- `recent(limit)`       最近任务（`ORDER BY id DESC`）
- `since(hours, limit)` 最近 N 小时有动作的任务
- `detail(task_id)`     单任务快照（含 events/gates/decisions），404 → None
- `one(task_id)`        任务主行（`created_by` 在这里），404 → None
"""

from __future__ import annotations

import logging
import os

from . import api_client

log = logging.getLogger("uvicorn.error")

SOURCES = ("auto", "v1")


def source() -> str:
    raw = (os.environ.get("BOT_DATA_SOURCE") or "auto").strip().lower()
    return raw if raw in SOURCES else "auto"


def _miss(exc: Exception, what: str) -> None:
    """读不到就抛——调用方决定要不要降级，别在这里悄悄换数据源。"""
    log.warning("%s 读 /v1 失败（%s 档）：%s: %s", what, source(), type(exc).__name__, exc)
    raise exc


def recent(limit: int = 10) -> list[dict]:
    """最近的任务。"""
    try:
        return api_client.tasks(limit=limit)
    except (api_client.ApiError, ValueError) as exc:
        _miss(exc, "最近任务")


def since(hours: int, limit: int = 200) -> list[dict]:
    """最近 N 小时里有动作的任务。"""
    try:
        return api_client.tasks(limit=limit, since_hours=hours)
    except (api_client.ApiError, ValueError) as exc:
        _miss(exc, "按时间窗口查任务")


def detail(task_id: int) -> dict | None:
    """单任务快照；任务号不存在返回 None（不是错误）。"""
    try:
        return api_client.task(int(task_id))
    except api_client.ApiError as exc:
        if getattr(exc, "code", 0) == 404:
            return None
        _miss(exc, "任务详情")


def one(task_id: int) -> dict | None:
    """任务主行；不存在返回 None。"""
    data = detail(task_id)
    task = data.get("task") if isinstance(data, dict) else None
    return task if isinstance(task, dict) else None
