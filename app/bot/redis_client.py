"""bot 自己的 Redis 连接。

为什么不用 `app.config.get_settings()`：那个函数第一件事就是
`_required("DATABASE_URL")`——bot 容器自 A4b 起不持库凭据，于是它一抛就被
`except` 兜住，结果**聊天记忆、去重、每日额度、醒着态、戳一戳计数全部静默关闭**
（2026-11-14 发现：bot 里 `_client()` 一直是 None）。

所以这里只认 Redis 自己的变量：`BOT_REDIS_URL` → `REDIS_URL` → compose 里的服务名。
拆进程之后 bot 连自己那个实例，不跟面板共用。
"""

from __future__ import annotations

import os

import redis

DEFAULT = "redis://redis-bot:6379/0"

_cache: redis.Redis | None = None


def url() -> str:
    return (os.environ.get("BOT_REDIS_URL") or os.environ.get("REDIS_URL") or DEFAULT).strip()


def client() -> redis.Redis | None:
    """连不上返回 None——聊天与推送是加菜，不该把命令也一起带崩。"""
    global _cache
    if _cache is None:
        try:
            _cache = redis.Redis.from_url(
                url(), decode_responses=True,
                socket_connect_timeout=3, socket_timeout=3)
        except Exception:  # noqa: BLE001
            return None
    return _cache


def reset() -> None:
    global _cache
    _cache = None
