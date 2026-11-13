"""`/bot` 页面的数据层：开关清单、通道状态、最近事件。

设计上的三条边界（依据 `docs/bot-panel-decouple.md` §9 的决定）：

1. **存在性 = 部署形态**：有没有 NapCat 配置、bot 模块在不在。它启动时算一次就缓存，
   不在请求里反复读 env——否则改 `.env` 会半生效（同一个进程里有的请求算「装了」、
   有的算「没装」）。没装时 `/bot` 就该 404，不是前端藏一项。
2. **运行开关 = `BOT_ENABLED`**：settings 优先、env 兜底，写完立即失效缓存
   （不沿用 `group_settings` 的 300 秒 TTL：「点了停用还在回消息」比「不生效」更伤人）。
3. **写口只有四个**（B 步）：白名单、开关、静音、重签。四条规矩一样：
   ① 每次写都落一条 `events`（谁、改了什么、改前改后）；② 写完立刻生效——不许留
   300 秒那种 TTL；③ 参数只收白名单里那几种形状，别的直接 400；
   ④ **重签是一次性的**：要先拿到 6 位确认码，码只能用一次、三分钟过期，
   因为那一步会让 QQ 掉线。

页面本身（`web/bot.html`）只管渲染，不自己判断「装没装」。
"""

from __future__ import annotations

import hmac
import importlib.util
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .. import auth, bus, db, settings
from . import whitelist

log = logging.getLogger("uvicorn.error")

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
        has_module = importlib.util.find_spec("app.bot.bot_onebot") is not None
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


def _set_setting(key: str, value: str, actor: str) -> None:
    """写开关：`v1`/`auto` 走 `POST /v1/bot/settings`，`db` 或兜底时写本地库。

    写是低频动作（页面上点一下），退回直读库不会像入站闸那样放大成热路径；
    但 `v1` 档失败必须抛出去——「点了没生效却显示成功」比报错难查一万倍。
    """
    source = (os.environ.get("BOT_DATA_SOURCE") or "auto").strip().lower()
    if source in ("v1", "auto"):
        try:
            from . import api_client

            api_client.post("/v1/bot/settings",
                            {"key": key, "value": value, "actor": actor})
            return
        except Exception as exc:  # noqa: BLE001
            if source == "v1":
                raise
            log.warning("改开关走 /v1 失败，退回直读库：%s: %s", type(exc).__name__, exc)
    db.set_setting(key, value, actor=actor)


def _settings_via_v1() -> dict[str, tuple[str, str]]:
    """开关的远端读口：`GET /v1/bot/settings` → `{key: (值, db|env|default)}`。

    来源在 `/v1` 那边是中文名（库/env/默认），页面只认 `db`/`env`/`default`，必须映射回来。
    读不到返回空 dict = 退回本地读；`auto` 档失败记一条 warning，`v1` 档也退回本地（页面不该白屏）。
    """
    source = (os.environ.get("BOT_DATA_SOURCE") or "auto").strip().lower()
    if source not in ("v1", "auto"):
        return {}
    try:
        from . import api_client

        data = api_client.get("/v1/bot/settings")
        items = data.get("items") or []
    except Exception as exc:  # noqa: BLE001
        if source == "auto":
            log.warning("读 /v1/bot/settings 失败，退回本地：%s", exc)
        return {}
    mapped = {"库": "db", "env": "env", "默认": "default"}
    out: dict[str, tuple[str, str]] = {}
    for row in items:
        key = str((row or {}).get("key") or "")
        if not key:
            continue
        out[key] = (str(row.get("value") or ""),
                    mapped.get(str(row.get("source") or ""), "default"))
    return out


def switches() -> list[dict[str, Any]]:
    """给页面用的开关清单，逐项带来源。"""
    remote = _settings_via_v1()
    out = []
    for item in SWITCHES:
        if item["key"] in remote:
            value, source = remote[item["key"]]
        else:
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
    """白名单只读视图。写入口在 B 步，读口按 `BOT_DATA_SOURCE` 选腿。

    `/v1/bot/whitelist` 回的是 `{qq, groups, state}`，`state` 就是我们这份形状。
    `auto` 档失败退回本地 `whitelist.state()` 并记一条 warning。
    """
    source = (os.environ.get("BOT_DATA_SOURCE") or "db").strip().lower()
    if source in ("v1", "auto"):
        try:
            from . import api_client

            data = api_client.get("/v1/bot/whitelist")
            if isinstance(data.get("state"), dict):
                return data["state"]
            return {"qq": data.get("qq") or [], "groups": data.get("groups") or []}
        except Exception as exc:  # noqa: BLE001
            if source == "v1":
                return {"error": f"{type(exc).__name__}: {exc}"[:200]}
            log.warning("读 /v1/bot/whitelist 失败，退回本地：%s", exc)
    try:
        return whitelist.state()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def recent_events(limit: int = 20) -> list[dict[str, Any]]:
    """最近的事件（按 id 倒序）。读不到不算错：页面少一块而已。

    `BOT_DATA_SOURCE` 决定走哪条腿：`db`（默认，现状）/ `v1`（数据面解耦后）/
    `auto`（先试 `/v1`，失败退回 `db` 并记一条 warning——迁移期的安全网）。
    """
    source = (os.environ.get("BOT_DATA_SOURCE") or "db").strip().lower()
    if source in ("v1", "auto"):
        try:
            from . import api_client

            # `/v1/events` 按 id 正序（给订阅方追），页面要最近的在上
            rows = api_client.events(limit=limit)
            return list(reversed(rows))
        except Exception as exc:  # noqa: BLE001
            if source == "v1":
                return [{"error": f"{type(exc).__name__}: {exc}"[:200]}]
            log.warning("读 /v1/events 失败，退回直读库：%s", exc)
    try:
        return db.recent_events(limit=limit)
    except Exception as exc:  # noqa: BLE001
        return [{"error": f"{type(exc).__name__}: {exc}"[:200]}]


def muted() -> bool:
    """现在是不是静音（读 `proactive.MUTE_KEY`）。Redis 连不上就当「没静音」。"""
    try:
        from . import proactive  # 延后导入：proactive 会拉起 bot_chat，链路很长

        return bool(proactive.muted())
    except Exception:  # noqa: BLE001
        return False


def state() -> dict[str, Any]:
    """`GET /api/bot/state` 的全部内容：一次给齐，前端不再逐个问。"""
    return {
        "installed": installed(),
        "enabled": enabled(),
        "muted": muted(),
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
    而 `app` 在 `sandboxd` 上线后已经不挂那个套接字了。把读一张图的活交给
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


# ---------------------------------------------------------------- 写口（B 步）

#: 开关取值只收两类：`BOT_ENABLED` 认布尔词，「其它键」认数字（空 = 回退到 env/出厂）。
_NUM = re.compile(r"^\d+(\.\d+)?$")
_TRUTHY = {"1", "true", "on", "yes", "开"}
_FALSY = {"0", "false", "off", "no", "关"}
_SWITCH_KEYS = {item["key"] for item in SWITCHES}


def _actor_of(request: Request, claimed: str) -> str:
    """面板写口的身份：认证过就以认证身份为准，没登录直接 401。

    与 `main._actor` 同一个判据（那边是 `auth.actor_for` 的薄壳）——这里不重复实现，
    只把 `PermissionError` 翻成 401，免得页面拿到一个 500 看不懂。
    """
    try:
        ident = auth.identify(request)
    except Exception:  # noqa: BLE001 —— 身份解析失败照旧走下面的 401
        ident = None
    # 面板转发（带 X-Bot-Token）时信任它给的名字：令牌说明它是自己人，
    # 而「谁点的」只有面板知道。没有这一条，面板的写口在审计里会全变成 bot。
    if ident is not None and getattr(ident, "kind", "") == "bot" and (claimed or "").strip():
        return claimed.strip()[:64]
    try:
        return auth.actor_for(request, claimed)
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc


def _clean_switch(key: str, value: str) -> str:
    """校验并归一化一个开关值。空串是合法的——意思是「回退到 env / 出厂」。"""
    if key not in _SWITCH_KEYS:
        raise HTTPException(400, f"不认识这个键：{key}（只收页面清单里的 {len(SWITCHES)} 个）")
    raw = (value or "").strip()
    if raw == "":
        return ""
    if key == ENABLED_KEY:
        low = raw.lower()
        if low in _TRUTHY:
            return "1"
        if low in _FALSY:
            return "0"
        raise HTTPException(400, "总开关只认 1/0（或 true/false、开/关）")
    if not _NUM.match(raw):
        raise HTTPException(400, f"{key} 只收数字（现在是 {raw!r}）；清空=回退到 env/出厂")
    return raw


class SwitchIn(BaseModel):
    key: str = Field(..., description="SWITCHES 里的键")
    value: str = Field("", description="新值；空串=回退到 env/出厂")
    actor: str = Field("", description="谁改的（本机才作数，其余以认证身份为准）")


class WhitelistIn(BaseModel):
    list: str = Field("qq", description="qq 或 group")
    action: str = Field(..., description="add 或 remove")
    number: str = Field(..., description="5–12 位数字")
    actor: str = Field("", description="谁改的")


class MuteIn(BaseModel):
    on: bool = Field(..., description="true=闭嘴上锁，false=解开")
    actor: str = Field("", description="谁改的")


class RestartConfirmIn(BaseModel):
    code: str = Field(..., min_length=4, max_length=12, description="先取码再交回来")
    actor: str = Field("", description="谁点的")


@router.post("/api/bot/switch")
def api_switch(body: SwitchIn, request: Request) -> dict[str, Any]:
    """改一个 bot 开关。库优先、env 兜底——所以写库之后 `.env` 就不作数了。

    完全不缓存：`enabled()` 每次现读，改完这一下对下一个请求就生效。
    """
    actor = _actor_of(request, body.actor)
    value = _clean_switch(body.key, body.value)
    before, _src = _value(body.key, "")
    _set_setting(body.key, value, actor)
    try:
        bus.publish("bot.switch", key=body.key, before=before, after=value, actor=actor)
    except Exception:  # noqa: BLE001 — 记账失败不回滚开关
        pass
    return {"ok": True, "key": body.key, "value": value, "switches": switches(), "enabled": enabled()}


@router.post("/api/bot/whitelist")
def api_whitelist(body: WhitelistIn, request: Request) -> dict[str, Any]:
    """加 / 删一个号。真活儿全在 `app/whitelist.py`——它自己写 `whitelist.change` 审计，
    那三条拒绝（删自己、清空私聊、号不在名单）也都在那边，这里不复制一遍。"""
    actor = _actor_of(request, body.actor)
    kind = "qq" if (body.list or "").strip().lower() in {"qq", "私聊", "private"} else "group"
    action = (body.action or "").strip().lower()
    try:
        if action in {"add", "加", "添加"}:
            detail = whitelist.add(kind, body.number, actor)
        elif action in {"remove", "del", "删", "删除", "去掉"}:
            detail = whitelist.remove(kind, body.number, actor)
        else:
            raise HTTPException(400, f"action 只认 add / remove（收到 {body.action!r}）")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "detail": detail, "whitelist": whitelist_state()}


@router.post("/api/bot/mute")
def api_mute(body: MuteIn, request: Request) -> dict[str, Any]:
    """静音开关。写失败要报错（503），不能假装关上了——那是最容易骗到自己的地方。"""
    actor = _actor_of(request, body.actor)
    from . import proactive

    if not proactive.set_muted(bool(body.on)):
        raise HTTPException(503, "Redis 没连上，静音没改成功（她可能还会开口）")
    try:
        bus.publish("bot.mute", on=bool(body.on), actor=actor)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "muted": muted()}


#: 重签确认码：只活 3 分钟、用一次就烧掉。存在 Redis 里而不是表里——
#: 它是一次性的短命令牌，不该进任何「配置」的语义。
RESTART_CODE_KEY = "wat:bot:panel:restart-code"
RESTART_CODE_TTL = 180


def _ask_restart_code() -> str:
    """签发一次性确认码。Redis 不可用时直接 503：宁可不重启，也不要「点一下就掉线」。"""
    from . import bot_chat

    client = bot_chat._client()
    if client is None:
        raise HTTPException(503, "Redis 没连上，签发不了确认码（重启会让 QQ 掉线，不能盲点）")
    code = secrets.token_hex(3).upper()
    client.set(RESTART_CODE_KEY, code, ex=RESTART_CODE_TTL)
    return code


class GroupIn(BaseModel):
    gid: int = Field(..., ge=10000, description="群号")
    images: bool | None = Field(None, description="能不能发图；不传=不改这一项")
    voice: bool | None = Field(None, description="能不能发语音；不传=不改这一项")
    voice_daily: int | None = Field(None, ge=1, le=50, description="这个群每天最多几条语音")
    actor: str = Field("", description="谁改的")


@router.post("/api/bot/groups")
def api_groups(body: GroupIn, request: Request) -> dict[str, Any]:
    """改某个群的发图/语音设置（`/v1/bot/groups` 的转发目标）。

    真活儿在 `app/bot/group_settings.py`：upsert + `voice_daily` 的边界 + 事件
    `group.setting`（`via="panel"` 与 `via="bot:group"` 分得开）。这里不复制判断。
    """
    actor = _actor_of(request, body.actor)
    from . import group_settings

    row = group_settings.set(body.gid, images=body.images, voice=body.voice,
                             voice_daily=body.voice_daily, actor=actor, via="panel")
    return {"ok": True, "group": row}


@router.post("/api/bot/napcat-restart/ask")
def api_restart_ask() -> dict[str, Any]:
    """第一步：要一个确认码。页面把它显示出来，让人打字交回来——防误点。"""
    code = _ask_restart_code()
    return {"ok": True, "code": code, "expires_in": RESTART_CODE_TTL}


@router.post("/api/bot/napcat-restart")
def api_restart(body: RestartConfirmIn, request: Request) -> dict[str, Any]:
    """第二步：核销确认码再重启 NapCat。

    为什么必须二次确认：重启 = 立刻掉线，要重新扫码才能收发。这条不该一键生效。
    确认码只是**防误点**，不是安全边界——安全边界是面板的登录门与 `SANDBOX_TOKEN`。
    """
    actor = _actor_of(request, body.actor)
    from . import bot_chat

    client = bot_chat._client()
    if client is None:
        raise HTTPException(503, "Redis 没连上，核销不了确认码")
    stored = client.get(RESTART_CODE_KEY)
    stored = stored.decode() if isinstance(stored, bytes) else (stored or "")
    if not stored or not hmac.compare_digest(str(stored), body.code.strip().upper()):
        raise HTTPException(400, "确认码不对或已过期（要在三分钟内、且只能用一次）")
    client.delete(RESTART_CODE_KEY)

    base = (os.environ.get("SANDBOX_URL") or "http://sandboxd:8091").rstrip("/")
    token = os.environ.get("SANDBOX_TOKEN") or ""
    req = urllib.request.Request(base + "/napcat-restart", data=b"{}", method="POST",
                                 headers={"X-Sandbox-Token": token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        raise HTTPException(502, f"sandboxd 拒绝重启（HTTP {exc.code}）：{exc.read()[:200]!r}") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"连不上 sandboxd（{type(exc).__name__}: {str(exc)[:120]}）") from exc
    try:
        bus.publish("bot.napcat.restart", actor=actor, sandbox=data.get("status", ""))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "detail": "已让 NapCat 重启：它起来后会签一张新码，本页刷新即可看到", **data}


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
