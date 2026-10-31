"""群聊的「醒着」状态（群聊 B 批 #6）。

群里有人 @ 了她，这个群就醒 `group.awakeSeconds` 秒（默认 600）。醒来之后可以在这个群里接着
说话，不用每一句都 @；时间一到自己睡——Redis 键自己过期，不需要谁去清。

三个刻意的选择：

1. **状态放 Redis 不放库**。这是「刚才还在聊」的临时态，重启丢了无所谓（下次被 @ 就回来）；
   为了一行 TTL 建一张表，是拿迁移成本换一个不需要持久的东西。
2. **秒数从人格包读**（`persona/pack.json` 的 `group.awakeSeconds`），和主动开口那套一个路数：
   换人格就换「聊起来能连多久」，执行仍留在 app。读不到就用出厂 600 秒——包坏了不该把群聊弄哑。
3. **按群记，不按人**。群里是「这个群现在在聊」，不是「某个人在聊」；按人记等于
   「张三 @ 完，李四再说话她不理」，那是私聊的形状。
"""

from __future__ import annotations

import time

from . import bot_chat, brain

TTL_DEFAULT = 600
TTL_MIN, TTL_MAX = 60, 7200
_TTL_TTL = 300  # 自己的缓存：300 秒内只问一次 brain，别每句群消息都打一次 /persona
_cache = {"at": float("-inf"), "value": TTL_DEFAULT}


def _key(group: str) -> str:
    return f"wat:bot:awake:{group}"


def awake_seconds() -> int:
    """这个群被 @ 之后醒多久。包读不到 / 值不合理都退回出厂值。"""
    now = time.monotonic()
    if now - _cache["at"] > _TTL_TTL:
        _cache["at"] = now
        try:
            raw = (brain.persona() or {}).get("group") or {}
            value = int(raw.get("awakeSeconds", TTL_DEFAULT))
        except Exception:  # noqa: BLE001 - 包坏了不该把群聊弄哑
            value = TTL_DEFAULT
        _cache["value"] = max(TTL_MIN, min(TTL_MAX, value))
    return _cache["value"]


def wake(group: str) -> int:
    """有人 @ 了她 → 这个群醒一会儿。返回实际用的秒数（0 = Redis 不可用，当没醒）。"""
    if not group:
        return 0
    client = bot_chat._client()
    if client is None:
        return 0
    seconds = awake_seconds()
    try:
        client.setex(_key(group), seconds, "1")
    except Exception:  # noqa: BLE001 - 醒不醒都是加菜，别把回话带崩
        return 0
    return seconds


def awake(group: str) -> bool:
    """这个群现在醒着吗。Redis 不可用时返回 False（#7 的过滤会因此按「只能 @」走，是保守的一边）。"""
    if not group:
        return False
    client = bot_chat._client()
    if client is None:
        return False
    try:
        return bool(client.exists(_key(group)))
    except Exception:  # noqa: BLE001
        return False


def sleep(group: str) -> None:
    """立刻让它睡（群里聊崩了、或者人让她别说了）。"""
    if not group:
        return
    client = bot_chat._client()
    if client is None:
        return
    try:
        client.delete(_key(group))
    except Exception:  # noqa: BLE001
        pass
