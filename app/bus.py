"""事件总线：先落表，再派发到进程内订阅方。

为什么不是纯内存队列：`events` 表已经是唯一事实来源，`/v1/events?since_id=` 就是
「按游标重放」。把「派发」建在它上面，进程重启后订阅方只要带游标回来，不会漏事件；
纯内存队列一重启就丢，还得另做持久化。

约定（对应 `docs/decoupling-bot-web.md` §11.5）：
- `publish(kind, **payload) -> event_id`：**先** `db.add_event` 拿到 id，**再**同步派发给
  订阅方。派发失败只记日志，不回滚事件——事件是账，派发是通知。
- 订阅方自己记游标、自己按 id 去重；这里的进程内订阅只是「同一进程里少查一次库」的优化，
  不是唯一的接法。
"""

from __future__ import annotations

import logging
from typing import Callable

from . import db

# 本项目约定：root 没有 handler，模块名 logger 的 info/warning 会被吞（见 app/main.py）。
log = logging.getLogger("uvicorn.error")

#: 进程内订阅方。签名 `(event_id, kind, payload)`；返回值忽略。
_SUBSCRIBERS: list[Callable[[int, str, dict], None]] = []

#: 计数（给 /health 与冒烟看）：派发失败不能只留在日志里。
_STATS = {"published": 0, "delivered": 0, "failed": 0}


def subscribe(fn: Callable[[int, str, dict], None]) -> None:
    if fn not in _SUBSCRIBERS:
        _SUBSCRIBERS.append(fn)


def unsubscribe(fn: Callable[[int, str, dict], None]) -> None:
    if fn in _SUBSCRIBERS:
        _SUBSCRIBERS.remove(fn)


def clear() -> None:
    """只给测试用。"""
    _SUBSCRIBERS.clear()


def publish(kind: str, **payload) -> int:
    """落一条事件并派发。返回事件 id（订阅方的天然游标）。"""
    event_id = db.add_event(kind, **payload)
    _STATS["published"] += 1
    for fn in list(_SUBSCRIBERS):
        try:
            fn(event_id, kind, dict(payload))
            _STATS["delivered"] += 1
        except Exception:  # noqa: BLE001
            _STATS["failed"] += 1
            log.warning("事件订阅方处理 %s 失败", kind, exc_info=True)
    return event_id


def stats() -> dict:
    """发布/送达/失败的累计。`failed` 长期不为 0 就说明订阅方在坏。"""
    return dict(_STATS, subscribers=len(_SUBSCRIBERS))