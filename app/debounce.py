"""把连发的几句话合成一段再回答（防抖，2026-11-10）。

她连着收到「在吗」「那个报错」「修好了没」三条时，现在会答三遍——每一遍只看自己那一句，
读起来就像记不住上一句（真机上被当成「没有记忆」投诉过一次，其实那次是会话映射坏了，
但连发确实是同一个观感）。这个模块把窗口内的几句并成一段：**新消息重置静默计时**，
静默到点（私聊 5 秒、群里 3 秒，避开群聊 5 秒限速）或总等待到上限（20 秒）就只回答一次。

只合并文字：带图/文件/语音的那条不进窗口——它本来要先下载再单独反应，等 5 秒只会更晚。
命令与固定话术也不进窗口（在调用处就分走了，那些必须确定性、必须不花钱）。

单进程部署（`uvicorn --workers 1`），所以状态放在进程内的字典里：
窗口只有几秒，重启丢掉最多少合并一次，不值得为它引入 Redis 往返。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

# 跟 monitor/worker 一路：root 没有 handler，info 会被吞（app/main.py:56 同一个坑）。
log = logging.getLogger("uvicorn.error")

# 每个窗口一个等待任务；留着引用，免得 CPython 在它跑完前回收掉（与 main._spawn 同理）。
_TASKS: set[asyncio.Task] = set()

# key 由调用方给：私聊是 chat，群聊是「chat:qq」——两个人的话并成一段会 @ 错人。
_WINDOWS: dict[str, dict] = {}

_POLL = 0.1


def _num(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name) or default))
    except (TypeError, ValueError):
        log.warning("%s 不是数字，用默认值 %s", name, default)
        return default


def windows(group: bool) -> tuple[float, float]:
    """返回 (静默秒数, 总等待上限)。群聊静默不超过 3 秒：群聊回复有 5 秒限速。"""
    silence = _num("BOT_BATCH_SILENCE", 5.0)
    cap = _num("BOT_BATCH_MAX", 20.0)
    if group:
        silence = min(silence, 3.0)
    return silence, cap


def push(key: str, ev: dict, *, group: bool, deliver) -> bool:
    """把这一句放进窗口。

    返回 True：已收下，到点会调用 `deliver(merged_ev)`（别在调用方再回一遍）；
    返回 False：立刻自己回（窗口关了，或者调用方判定这条不该合并）。
    """
    silence, _cap = windows(group)
    if silence <= 0:
        return False

    now = time.monotonic()
    st = _WINDOWS.get(key)
    if st is None:
        st = {"texts": [], "first": now, "last": now, "ev": ev, "task": None}
        _WINDOWS[key] = st
    st["texts"].append(ev.get("text") or "")
    st["last"] = now
    st["ev"] = ev
    if st["task"] is None or st["task"].done():
        task = asyncio.create_task(_wait(key, group, deliver))
        st["task"] = task
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    return True


async def _wait(key: str, group: bool, deliver) -> None:
    """等到「静默够久」或「总共等够久」，然后把整段交出去。"""
    silence, cap = windows(group)
    while True:
        await asyncio.sleep(_POLL)
        st = _WINDOWS.get(key)
        if st is None:          # 已经有人把它取走了（另一个任务先到点）
            return
        now = time.monotonic()
        if now - st["first"] >= cap:
            log.info("窗口等到上限（%gs），先答已经收到的 %d 句", cap, len(st["texts"]))
            break
        if now - st["last"] >= silence:
            break

    st = _WINDOWS.pop(key, None)
    if not st:
        return
    texts = [t for t in st["texts"] if t.strip()]
    if not texts:              # 全是空的（只剩媒体标记之类），没什么可答的
        return
    merged = dict(st["ev"])
    merged["text"] = "\n".join(texts)
    if len(texts) > 1:
        log.info("合并了 %d 句一起答：%s", len(texts),
                 " / ".join(t[:20] for t in texts))
    deliver(merged)


def reset() -> None:
    """清空窗口（测试用：不动全局状态，下一节就受上一节的时间影响）。"""
    for st in _WINDOWS.values():
        task = st.get("task")
        if task and not task.done():
            task.cancel()
    _WINDOWS.clear()
