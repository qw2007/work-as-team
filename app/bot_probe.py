"""app 侧看 bot 的两条健康探针（`/health` 里的 `napcat` 与 `bot`）。

为什么要这一层：这两条组件的判据是 QQ 通道语义，逻辑本来就写在 `app/bot/health.py`
里。可是主系统不该为了报这两条而 import bot——拆镜像之后 app 里没有 bot 包，
`/health` 就会静默少两行，面板上看起来像「看不到 QQ 状态了」。

所以这里只做一件事：**能走 HTTP 就走 HTTP**（问 bot 容器的 `/health`，它已经报
`napcat`/`bot`/`ingress`/`deps` 四条），走不到再退回进程内（不拆的部署仍然一样）。
组件名、`ok`、`detail` 的形状一个字都不变。

另外把 bot 自己的**守卫读数**转录一份到 `bot` 这一条的 detail 里（`guard` 组件）：
两边各扫自己仓，面板只负责让人在一个页面上看见，不合并判断逻辑。契约按
「四个字段 `{at, ok, hits, took_seconds}` 是契约，其余是扩展，未知键一律忽略」——
bot 以后加 `first` 之类的字段，这里不会因为多一个键而报错。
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


def guard_note(components: dict) -> tuple[bool | None, str]:
    """bot 自己的 `guard` 读数：返回 `(ok, detail)`，没有就 `(None, "")`。

    只认 `ok` 与 `detail` 两个键；`at`/`hits`/`took_seconds`/`first` 之类一律不解析——
    bot 侧多写字段不该让面板这边坏掉（反之亦然）。
    """
    comp = components.get("guard")
    if not isinstance(comp, dict) or "ok" not in comp:
        return None, ""
    detail = str(comp.get("detail") or "").strip()
    return bool(comp.get("ok")), detail


def _from_bot(name: str, bot_mod, health: dict | None = None) -> dict:
    """先问 bot 容器；问不到且进程内有 bot 包时退回进程内探针。"""
    health = _health() if health is None else health
    comp = health.get(name)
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


def _with_guard(comp: dict, health: dict) -> dict:
    """把 bot 的守卫读数并进 `bot` 那一条：detail 追加一句，`ok` 取与运算。

    为什么 `ok` 要跟着降：`guard` 是「扫自己的仓有没有真值」，红了代表有东西要处理，
    这时候 `/health` 还全绿就是在骗人。没有 `guard` 组件（bot 没装守卫脚本）时不动。
    """
    g_ok, g_detail = guard_note(health)
    if g_ok is None:
        return comp
    out = dict(comp)
    base = str(out.get("detail") or "").strip()
    note = g_detail or ("干净" if g_ok else "有命中")
    out["detail"] = f"{base}；bot 守卫：{note}" if base else f"bot 守卫：{note}"
    out["ok"] = bool(out.get("ok")) and g_ok
    return out


def components(bot_mod=None) -> dict:
    """`/health` 里那两条。顺序与从前一致，方便对照旧读数。"""
    return {
        "napcat": lambda: _from_bot("napcat", bot_mod),
        "bot": lambda: _with_guard(_from_bot("bot", bot_mod), _health()),
    }
