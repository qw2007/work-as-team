"""降级要冒出来：bot 内部这些「兜底」不许再悄悄发生在日志里。

为什么需要一张表：`whitelist` 读不到就退成空表（fail closed）、群设置的
`used_today` 读不到就按 0 算（配额看着像满的）——两者都是**正确的兜底**，但
如果只有一行 warning，页面上一切正常，直到有人发现「她谁都不理」或「语音永远
发不完」。所以凡是「用降级值继续跑」的地方，都往这里记一条；`/health` 与
`/api/bot/state` 把它们当故障报出来。

同族的另一笔：面板 `POST /voice-sent` 在 Redis 不可用时返回 `degraded: true`，
这边收不到 `used_today` 也算降级（账在面板那边，bot 只搬运）。
"""

from __future__ import annotations

import time

_NOTES: dict[str, dict] = {}


def note(key: str, detail: str) -> None:
    """记一条降级（同一 key 只保留最新原因与起始时间）。"""
    now = time.time()
    slot = _NOTES.get(key)
    if not slot:
        slot = {"key": key, "since": now, "count": 0}
        _NOTES[key] = slot
    slot["detail"] = str(detail)[:300]
    slot["at"] = now
    slot["count"] = int(slot.get("count") or 0) + 1


def clear(key: str) -> None:
    _NOTES.pop(key, None)


def reset() -> None:
    _NOTES.clear()


def degraded() -> list[dict]:
    """当前还挂着的降级项（按起始时间排序）。"""
    now = time.time()
    out = []
    for slot in sorted(_NOTES.values(), key=lambda s: s.get("since") or 0):
        out.append({
            "key": slot["key"],
            "detail": slot.get("detail") or "",
            "minutes": round((now - (slot.get("since") or now)) / 60.0, 1),
            "count": int(slot.get("count") or 0),
        })
    return out


def summary() -> dict:
    """给 `/health` 用的一句话（没有降级时 ok=True）。"""
    items = degraded()
    if not items:
        return {"ok": True, "detail": "没有用到降级值"}
    return {
        "ok": False,
        "detail": "；".join("%s：%s" % (i["key"], i["detail"]) for i in items)[:400],
    }
