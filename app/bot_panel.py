"""`/bot` 页面的数据层：开关清单、通道状态、最近事件。

设计上的三条边界（依据 `docs/bot-panel-decouple.md` §9 的决定）：

1. **存在性 = 部署形态**：有没有 NapCat 配置、bot 模块在不在。它启动时算一次就缓存，
   不在请求里反复读 env——否则改 `.env` 会半生效（同一个进程里有的请求算「装了」、
   有的算「没装」）。没装时 `/bot` 就该 404，不是前端藏一项。
2. **运行开关 = `BOT_ENABLED`**：settings 优先、env 兜底，写完立即失效缓存
   （不沿用 `group_settings` 的 300 秒 TTL：「点了停用还在回消息」比「不生效」更伤人）。
3. **只读**：这一层一个写口都没有。可写（白名单、群设置、静音、重签）是 B 步的事，
   每一处都要二次确认，见文书 §4「B 步」。

页面本身（`web/bot.html`）只管渲染，不自己判断「装没装」。
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from . import db, settings, whitelist

#: 部署形态：只算一次。`None` 表示还没算过。
_INSTALLED: bool | None = None

#: 运行开关的键。`BOT_ENABLED` 不在这里的「env 兜底」之外还有第二层语义：
#: 它关掉只是不干活，不能让页面消失（否则关了再也点不回来）。
ENABLED_KEY = "BOT_ENABLED"

#: 只读展示的开关清单：键、出厂值、改完要不要重启、一句话说明。
#: 这个清单是给「点开页面就能看懂现在什么状态」用的，不是配置源——
#: 真正的读取仍然走 `settings.get()`（库 → env → 出厂）。
SWITCHES: tuple[dict[str, Any], ...] = (
    {"key": ENABLED_KEY, "default": "1", "restart": False,
     "note": "总开关。关掉只是不干活，页面还在，随时能开回来"},
    {"key": "BOT_CHAT_DAILY_USD", "default": "0.5", "restart": False, "note": "聊天每日花费上限（美元）"},
    {"key": "BOT_CHAT_RATE_SECONDS", "default": "5", "restart": False, "note": "同一个人两次聊天的最小间隔"},
    {"key": "BOT_DUP_SECONDS", "default": "5", "restart": False, "note": "同一条命令重复发的去重窗口"},
    {"key": "BOT_UNLOCK_MINUTES", "default": "10", "restart": False, "note": "口令解锁后保持「活跃态」的分钟数"},
    {"key": "BOT_BATCH_SILENCE", "default": "5", "restart": False, "note": "连发合并：静默多久就一起答（0=关）"},
    {"key": "BOT_BATCH_MAX", "default": "20", "restart": False, "note": "连发合并：最多等多久"},
    {"key": "BOT_GROUP_TURNS", "default": "5", "restart": False, "note": "群里被叫起来时最多跟几轮"},
    {"key": "BOT_POKE_MAX", "default": "5", "restart": False, "note": "连戳几下之后回「不理你了」"},
    {"key": "BOT_POKE_WINDOW_SECONDS", "default": "120", "restart": False, "note": "连戳计数的窗口"},
    {"key": "BOT_VOICE_MAX_CHARS", "default": "25", "restart": False, "note": "超过多少字就不发语音"},
    {"key": "BOT_PROACTIVE_DAILY", "default": "", "restart": False,
     "note": "每天主动开口上限；留空=用她包里那个数（目前 6）"},
    {"key": "BOT_TASK_DAILY", "default": "5", "restart": False, "note": "每人每天能建几个任务"},
    {"key": "BOT_TASK_QUEUE_MAX", "default": "20", "restart": False, "note": "队列里最多排几个"},
    {"key": "BOT_TASK_BUDGET_CAP", "default": "25.0", "restart": False, "note": "单个任务的预算上限（美元）"},
)


def installed() -> bool:
    """这个部署里有没有 bot（决定 `/bot` 存不存在，不是决定它开不开）。

    启动时算一次就缓存：`find_spec` 与 env 都是进程级事实，没有「运行中忽然装上」这种
    正常情况；反复算只会让改 `.env` 变成半生效。

    与 `app/nav.py` 的 `bot_installed()` 同义——那份是面板侧的入口（导航项用），
    这份是 bot 侧的入口；两边判据一致是刻意的，改一处要改另一处。
    """
    global _INSTALLED
    if _INSTALLED is None:
        has_module = importlib.util.find_spec("app.bot_onebot") is not None
        has_channel = bool(os.environ.get("NAPCAT_API_URL") or os.environ.get("NAPCAT_WS_URL"))
        _INSTALLED = has_module and has_channel
    return bool(_INSTALLED)


def _reset_for_tests() -> None:
    """只给测试用：把「算过一次」的记忆清掉。"""
    global _INSTALLED
    _INSTALLED = None


def enabled() -> bool:
    """运行开关。库优先、env 兜底；**不缓存**——写后要立刻生效。"""
    raw = (settings.get(ENABLED_KEY, "1") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _value(key: str, default: str) -> tuple[str, str]:
    """(值, 来源)。来源只有三种：`db` / `env` / `default`，页面上要能看出来。"""
    try:
        row = db.get_setting(key)
    except Exception:  # noqa: BLE001
        row = None
    if row and str(row.get("value") or "").strip():
        return str(row["value"]), "db"
    env = (os.environ.get(key) or "").strip()
    if env:
        return env, "env"
    return default, "default"


def switches() -> list[dict[str, Any]]:
    """给页面用的开关清单，逐项带来源。"""
    out = []
    for item in SWITCHES:
        value, source = _value(item["key"], item["default"])
        out.append({
            "key": item["key"],
            "value": value,
            "source": source,
            "default": item["default"],
            "restart": bool(item["restart"]),
            "note": item["note"],
        })
    return out


def whitelist_state() -> dict[str, Any]:
    """白名单只读视图（写入口在 B 步，走 `whitelist` 那套审计）。"""
    try:
        return whitelist.state()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def recent_events(limit: int = 20) -> list[dict[str, Any]]:
    """最近的事件（`events` 表按 id 倒序）。读不到不算错：页面少一块而已。"""
    try:
        return db.recent_events(limit=limit)
    except Exception as exc:  # noqa: BLE001
        return [{"error": f"{type(exc).__name__}: {exc}"[:200]}]


def state() -> dict[str, Any]:
    """`GET /api/bot/state` 的全部内容：一次给齐，前端不再逐个问。"""
    return {
        "installed": installed(),
        "enabled": enabled(),
        "switches": switches(),
        "whitelist": whitelist_state(),
        "events": recent_events(),
    }


router = APIRouter()


@router.get("/api/bot/state")
def api_state() -> dict[str, Any]:
    """只读。**没有** POST：写操作进 B 步，且必须走二次确认。"""
    return state()


def napcat_qr() -> tuple[bytes | None, float, str]:
    """去 sandboxd 要一张 NapCat 登录二维码（不回落到 app 自己握套接字）。

    为什么要绕这一下：登录二维码在 NapCat 容器的 `/app/napcat/cache/qrcode.png`，
    而 `app` 在 `sandboxd` 上线后已经不挂 `docker.sock` 了。把读一张图的活交给
    sandboxd（那边本来就有 docker API），比为了让 app 能 `docker cp` 而把宿主 root
    还给「跑模型输出」的进程划算得多。

    返回 `(png, 生成时刻, 说明)`；读不到时 `png is None`，说明里写清楚下一步该做什么。
    """
    base = (os.environ.get("SANDBOX_URL") or "http://sandboxd:8091").rstrip("/")
    token = os.environ.get("SANDBOX_TOKEN") or ""
    req = urllib.request.Request(
        base + "/napcat-qr",
        headers={"X-Sandbox-Token": token} if token else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            png = resp.read()
            mtime = float(resp.headers.get("X-Qr-Mtime") or 0)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("detail") or ""
        except Exception:  # noqa: BLE001
            detail = ""
        return None, 0.0, detail or f"sandboxd 说 HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return None, 0.0, (
            "连不上 sandboxd（%s: %s）——compose 里那个容器起了吗？"
            % (type(exc).__name__, str(exc)[:120])
        )
    if not png.startswith(b"\x89PNG"):
        return None, 0.0, "sandboxd 给回来的不是 PNG（NapCat 那边可能还没生成码）"
    return png, mtime, ""


@router.get("/api/bot/napcat-qr")
def api_napcat_qr() -> Response:
    """二维码图片。页面直接当 `<img src>` 用，所以失败也得给一个能看懂的东西。"""
    png, mtime, detail = napcat_qr()
    if png is None:
        return JSONResponse({"ok": False, "detail": detail}, status_code=404)
    headers = {"Cache-Control": "no-store"}
    if mtime:
        headers["X-Qr-Mtime"] = f"{mtime:.0f}"
        headers["X-Qr-Age"] = f"{max(0.0, time.time() - mtime):.0f}"
    return Response(content=png, media_type="image/png", headers=headers)
