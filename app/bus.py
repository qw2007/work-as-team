"""事件总线：先落表，再派发到进程内订阅方。

为什么不是纯内存队列：`events` 表已经是唯一事实来源，`/v1/events?since_id=` 就是
「按游标重放」。把「派发」建在它上面，进程重启后订阅方只要带游标回来，不会漏事件；
纯内存队列一重启就丢，还得另做持久化。

约定（对应 `work-as-team-plan-design/docs/decoupling-bot-web.md` §11.5）：
- `publish(kind, **payload) -> event_id`：**先** `db.add_event` 拿到 id，**再**同步派发给
  订阅方。派发失败只记日志，不回滚事件——事件是账，派发是通知。
- 没有库凭据的进程（A4b 之后的 bot 容器）写不了表：这一版退到 `POST /v1/events`，
  由面板代写。返回的 id 是面板给的；连 /v1 也不通时返回 0 并记一条 warning
  （**不抛**——事件写不进去也不该把这条消息的处理弄崩）。
- 订阅方自己记游标、自己按 id 去重；这里的进程内订阅只是「同一进程里少查一次库」的优化，
  不是唯一的接法。
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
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


#: 走 /v1 写事件的总预算（秒）——这段代码在收消息的路径上，不能被面板拖死。
REMOTE_BUDGET = 3.0
#: 单次请求超时。加起来最多 3 次尝试，但受上面的总预算约束。
REMOTE_TIMEOUT = 1.5


def _remote(kind: str, payload: dict) -> int:
    """没有库凭据时让面板代写。`/v1/events` 的契约见 work-as-team-plan-design/docs/archive/v1-step0-plan.md。

    `client_id` 在**重试之外**生成一次：第一次可能其实写进去了（回包丢了），
    重试带同一个 id，面板按 `(kind, client_id)` 幂等命中、回同一个事件 id。
    没有它，重试就会变成「同一件事记两遍」。
    """
    base = (os.environ.get("API_BASE_URL") or "").rstrip("/")
    token = (os.environ.get("SERVICE_TOKEN") or "").strip()
    if not base or not token:
        log.warning("事件 %s 没写进去：没有库凭据，也没有 API_BASE_URL/SERVICE_TOKEN", kind)
        return 0
    client_id = "%s.%s" % (kind, uuid.uuid4().hex[:16])
    body = json.dumps({"kind": kind, "payload": payload, "client_id": client_id}).encode()
    req = urllib.request.Request(
        base + "/v1/events", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    deadline = time.monotonic() + REMOTE_BUDGET
    last: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=REMOTE_TIMEOUT) as resp:
                got = json.loads(resp.read().decode() or "{}")
            return int(got.get("id") or 0)
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500:
                # 请求本身不对（kind 前缀、client_id 太长…），重试一百次也一样
                log.warning("事件 %s 被面板拒了（HTTP %s），不重试", kind, exc.code)
                return 0
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2 * (attempt + 1))
    log.warning("事件 %s 走 /v1/events 没写进去：%s: %s", kind, type(last).__name__, last)
    return 0


def publish(kind: str, **payload) -> int:
    """落一条事件并派发。返回事件 id（订阅方的天然游标）。"""
    try:
        event_id = db.add_event(kind, **payload)
    except Exception as exc:  # noqa: BLE001
        # 没有 DATABASE_URL（bot 容器）时 db 会在这里炸；不抛，交给面板代写。
        log.warning("事件 %s 直写库失败，改走 /v1/events：%s: %s", kind, type(exc).__name__, exc)
        event_id = _remote(kind, payload)
    _STATS["published"] += 1
    for fn in list(_SUBSCRIBERS):
        try:
            fn(event_id, kind, dict(payload))
            _STATS["delivered"] += 1
        except Exception:  # noqa: BLE001
            _STATS["failed"] += 1
            log.warning("事件订阅方处理 %s 失败", kind, exc_info=True)
    return event_id


def fanout(kind: str, payload: dict, event_id: int) -> None:
    """把一条**已经落库**的事件派发给进程内订阅方（`publish` 与幂等写入共用）。"""
    for fn in list(_SUBSCRIBERS):
        try:
            fn(event_id, kind, dict(payload))
            _STATS["delivered"] += 1
        except Exception:  # noqa: BLE001
            _STATS["failed"] += 1
            log.warning("事件订阅方处理 %s 失败", kind, exc_info=True)



def stats() -> dict:
    """发布/送达/失败的累计。`failed` 长期不为 0 就说明订阅方在坏。"""
    return dict(_STATS, subscribers=len(_SUBSCRIBERS))