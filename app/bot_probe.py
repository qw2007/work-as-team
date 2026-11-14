"""app 侧看 bot 的两条健康探针（`/health` 里的 `napcat` 与 `bot`）。

为什么要这一层：这两条组件的判据是 QQ 通道语义，逻辑本来就写在 `app/bot/health.py`
里。可是主系统不该为了报这两条而 import bot——拆镜像之后 app 里没有 bot 包，
`/health` 就会静默少两行，面板上看起来像「看不到 QQ 状态了」。

所以这里只做一件事：**能走 HTTP 就走 HTTP**（问 bot 容器的 `/health`，它已经报
`napcat`/`bot`/`ingress`/`deps` 四条），走不到再退回进程内（不拆的部署仍然一样）。
组件名、`ok`、`detail` 的形状一个字都不变。
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger("uvicorn.error")


def upstream() -> str:
    """bot 容器地址。`BOT_HEALTH_URL` 是方向性变量（只在 app 侧配）。"""
    return (os.environ.get("BOT_HEALTH_URL") or os.environ.get("PANEL_BOT_UPSTREAM") or "").strip().rstrip("/")


def _health() -> dict:
    base = upstream()
    if not base:
        return {}
    req = urllib.request.Request(base + "/health")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001
        log.warning("问 bot 容器 /health 失败：%s: %s", type(exc).__name__, exc)
        return {}
    return data.get("components") or {}


def _from_bot(name: str, bot_mod) -> dict:
    """先问 bot 容器；问不到且进程内有 bot 包时退回进程内探针。"""
    comp = _health().get(name)
    if isinstance(comp, dict) and "ok" in comp:
        return comp
    if bot_mod is not None:
        try:
            return bot_mod.probes()[name]()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": "进程内探针坏了（%s: %s）" % (type(exc).__name__, exc)}
    if upstream():
        return {"ok": False, "detail": "连不上 bot 容器（%s）" % upstream()}
    return {"ok": True, "detail": "没装 bot（QQ 通道没开，不算故障）"}


def components(bot_mod=None) -> dict:
    """`/health` 里那两条。顺序与从前一致，方便对照旧读数。"""
    return {
        "napcat": lambda: _from_bot("napcat", bot_mod),
        "bot": lambda: _from_bot("bot", bot_mod),
    }
