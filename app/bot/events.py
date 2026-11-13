"""bot 的事件总线：**先落表，再派发**。

两件事必须分开做，顺序不能反：

1. `db.add_event(...)` —— 落库并提交。重启之后还能查到，这是 `/v1/events` 与面板
   「最近事件」读的东西。
2. 派发给进程内订阅者 —— 只负责「不丢实时性」。订阅者可能立刻回读数据库，所以
   必须**先提交再派发**，否则它查不到刚发生的这件事。

派发失败只记日志、不往上抛：一件事已经落库了，订阅者写错代码不该把发事件的人弄挂。

今天只有一个后端（`inproc`）：bot 与生产者（`worker` 线程、`ingress`）在同一个进程里。
哪天 bot 拆成独立容器，这里要加 `poll` 后端——按 `since_id` 拉 `/v1/events` 续读，
接口不变。现在不写它：没有跨进程的消费者，写了也是死代码。
"""

from __future__ import annotations

import logging

from .. import db

log = logging.getLogger("uvicorn.error")

MODE = "inproc"

# (kinds 或 None 表示全部, 回调)。回调签名：`fn(kind: str, event_id: int, payload: dict)`。
_SUBSCRIBERS: list[tuple[tuple[str, ...] | None, object]] = []


def subscribe(fn, kinds: tuple[str, ...] | None = None) -> None:
    """订阅事件。`kinds` 是前缀白名单（`("bot.",)` 表示所有 bot 事件）。"""
    _SUBSCRIBERS.append((tuple(kinds) if kinds else None, fn))


def reset() -> None:
    """清空订阅者。只在测试里用。"""
    _SUBSCRIBERS.clear()


def _wanted(kinds: tuple[str, ...] | None, kind: str) -> bool:
    return kinds is None or any(kind.startswith(prefix) for prefix in kinds)


def publish(kind: str, **payload) -> int:
    """落一条事件并派发，返回事件 id（就是 `/v1/events` 的游标）。"""
    event_id = db.add_event(kind, **payload)
    for kinds, fn in list(_SUBSCRIBERS):
        if not _wanted(kinds, kind):
            continue
        try:
            fn(kind, event_id, payload)
        except Exception as exc:  # noqa: BLE001
            log.warning("事件派发失败（%s -> %s）：%s: %s", kind,
                        getattr(fn, "__qualname__", fn), type(exc).__name__, exc)
    return event_id


def state() -> dict:
    """给面板/健康看的一行：后端是什么、有几个订阅者。"""
    return {"mode": MODE, "subscribers": len(_SUBSCRIBERS)}
