"""妲霏雨 的大脑：一个跑着 DSH headless 的 sidecar，替掉 app 内那个单轮接口。

为什么是一个 HTTP 客户端而不是把 DSH 拉进进程：DSH 是 Node 程序，app 是 Python。
这一层只做「发一句话、收一段话」，会话、记忆、工具全在对面。

灰度：`BOT_BRAIN_URL` 留空 = 没接（聊天走老路 `agent.ask`）；填了才转。
出事就把那一行清空再 `docker compose up -d app`——**记忆文件不会丢**，它们本来就在仓库里。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

PROFILE = "headless"
DEFAULT_TIMEOUT = 100.0


def url() -> str:
    return (os.environ.get("BOT_BRAIN_URL") or "").strip().rstrip("/")


def ready() -> bool:
    return bool(url())


def timeout() -> float:
    raw = os.environ.get("BOT_BRAIN_TIMEOUT")
    try:
        return max(5.0, float(raw)) if raw else DEFAULT_TIMEOUT
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT


def ask(chat: str, text: str) -> dict:
    """把一句话交给大脑，返回 {"reply", "ms", "usage"}。失败抛 RuntimeError。"""
    base = url()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    body = json.dumps({"chat": str(chat), "text": text}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/ask",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout()) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(raw).get("detail") or raw
        except ValueError:
            detail = raw
        raise RuntimeError(f"大脑回了 {exc.code}：{str(detail)[:200]}") from exc
    except Exception as exc:  # noqa: BLE001 —— 连不上就是连不上，别伪装成回答
        raise RuntimeError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc

    if not data.get("ok"):
        raise RuntimeError(str(data.get("detail") or "大脑没给出 ok")[:200])
    reply = (data.get("reply") or "").strip()
    if not reply:
        raise RuntimeError("大脑回了空话")
    return {
        "reply": reply,
        "ms": data.get("ms"),
        "usage": data.get("usage") or {},
        "timing": data.get("timing") or {},
    }


def persona(timeout: float | None = None) -> dict:
    """人格包的生效数值（`GET /persona`）。读不到就返回 {}——主动开口退回出厂值，不影响聊天。

    为什么是 HTTP 而不是直接读文件：app 只挂了 `./config` 与 `./workspaces`，看不见 `/brain`；
    包里的数值由 brain 那边解析（它自己就是读 `brain/persona/pack.json` 的那一方）。
    """
    base = url()
    if not base:
        return {}
    try:
        with urllib.request.urlopen(base + "/persona", timeout=timeout or 5) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 —— 人格包读不到不是故障，退回出厂值继续跑
        return {}


def state() -> dict:
    """给 /api/monitor 用：大脑接没接、超时多少。不探活（探活会把 3 秒冷启动摊到页面上）。"""
    base = url()
    if not base:
        return {"ok": False, "detail": "没接（BOT_BRAIN_URL 空着，聊天走 app 内老路）", "url": None}
    return {"ok": True, "detail": f"已接（{base}，profile {PROFILE}）", "url": base}
