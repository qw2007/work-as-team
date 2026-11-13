"""任务通知：订阅 `task.progress` 事件，把它变成一条 QQ 消息。

为什么是订阅而不是 `worker` 直接调 `task_push.push()`：worker 只该陈述「这件事发生了」，
「要不要发、什么时候发、发完要不要补文件」是 bot 这一侧的决策。`push()` 里的去重键、
免打扰攒批、`sent` 之后才发 handoff，全都留在订阅方——**决策不进总线，只有事实进总线**。

同步订阅：`bus.publish` 在 worker 线程里同步派发，所以消息顺序与事件顺序一致；
同一个任务从「阶段过了」到「跑完了」不会倒着到。代价是订阅方慢一点就拖慢发布者，
但这里只是发一条 QQ，比 `stage` 事件本身的落库还便宜。

重放不用于推送：`/v1/events?since_id=` 能按游标重放，但把上周的「阶段过了」再发一遍
是灾难。所以这里只订阅进程内实时派发，不做补偿。
"""

from __future__ import annotations

import logging

from .. import bus
from . import task_push

log = logging.getLogger("uvicorn.error")

KIND = "task.progress"
_installed = False


def _on_progress(event_id: int, kind: str, payload: dict) -> None:
    if kind != KIND:
        # bus 的订阅是「全部事件」，这里按 kind 自己筛：早报发的是 bot.push，
        # 不该被当成任务进展去调 push()（否则会对着 task_id=0 打一行警告）。
        return
    task_id = payload.get("task_id")
    push_kind = payload.get("push_kind")
    if not task_id or not push_kind:
        log.warning("task.progress 缺字段，跳过：%s", payload)
        return
    try:
        task_push.push(
            int(task_id), str(push_kind),
            stage=str(payload.get("stage") or ""),
            note=str(payload.get("note") or ""),
            attempt=int(payload.get("attempt") or 0),
        )
    except ValueError as exc:  # 未知类别：是发布方写错了，记下来别炸
        log.warning("task.progress 的类别不认识（%s）：%s", event_id, exc)


def install() -> None:
    """注册订阅方。重复调用只注册一次（bot 每次启动都会走 install）。"""
    global _installed
    if _installed:
        return
    bus.subscribe(_on_progress)
    _installed = True
    log.info("任务通知改成订阅式：task.progress -> task_push.push")


def reset() -> None:
    """只给测试用：允许重新注册。"""
    global _installed
    _installed = False
