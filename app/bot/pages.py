"""bot 自己的页面：`/bot`（以及旧入口 `/groups` 的 302）。

页面跟着 bot 走：装了这个包才有这两个路由，没装就是 404——不是主系统
「注册了再在前端藏起来」。渲染用的是同一批模板（`web/`），导航由
`nav.items()` 汇总，页面里不写死别的页面链接。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import nav
from . import bot_panel, health

#: bot 容器不持库凭据：`config.get_settings()` 一进 `_required("DATABASE_URL")` 就抛。
#: 页面只要一个版本号，直接读环境变量即可。
VERSION = (os.environ.get("APP_VERSION") or "0.1.0-d1")

WEB_DIR = Path(__file__).resolve().parents[2] / "web"

web = Jinja2Templates(directory=str(WEB_DIR))
web.env.globals["nav_items"] = nav.items


def _shortdt(value: object) -> str:
    """把 ISO 时间戳显示成 `11-15 21:24`。

    为什么要在服务端做：面板与 bot 都往 `/bot` 送时间，格式各不相同
    （`2026-11-15T13:24:25.514250+00:00`、`2026-11-15 13:24:25+00`、epoch 秒）。
    让模板去认三种格式必然漏一种，统一在一处吃掉。
    """
    if value is None or value == "":
        return "—"
    text = str(value)
    if text.isdigit():  # epoch 秒
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(int(text)))
        except (OverflowError, OSError, ValueError):
            return text
    # `2026-11-15T13:24:25.514250+00:00` / `2026-11-15 13:24:25+00` / `2026-11-15`
    head = text.replace("T", " ")
    if len(head) >= 16 and head[4] == "-" and head[7] == "-":
        return f"{head[5:10]} {head[11:16]}"
    return text


web.env.filters["shortdt"] = _shortdt

#: 拆成独立容器之后（`app/bot/serve.py`），页面里不能再 include 面板的
#: `_nav.html`：那份模板在面板的镜像里，这个容器读不到。改成模板自己判断，
#: 这样同一份 `web/bot.html` 在两种部署下都对——不拆时用面板导航，
#: 拆了以后用「← 面板」一个链接（见 `docs/bot-panel-decouple.md` §4.2 第 1 种）。
STANDALONE = (os.environ.get("BOT_STANDALONE") or "").strip().lower() in {"1", "true", "yes", "on"}

router = APIRouter()


@router.get("/bot", response_class=HTMLResponse)
def bot_page(request: Request):
    """Bot 的页面：通道状态、开关清单、群设置、最近事件。

    为什么要有这一页：bot 的开关原来一个都不在面板上（`/config` 只认
    `app/settings.py` 那五个系统键），NapCat 掉登录态只能 SSH 看日志。

    存在性由部署形态决定：没装 bot 的部署里这个 router 不会注册，
    这里自然 404；`/groups` 是它的旧入口，见下一个函数。
    """
    state = bot_panel.state()
    channel = _channel()
    # 只有「通道不通」时才发现二维码：走 sandboxd 读 NapCat 容器里那张图，
    # app 自己不握 docker.sock（A 步上线时定下的边界）。
    qr_age = None
    if not channel.get("ok"):
        png, mtime, detail = bot_panel.napcat_qr()
        if png is None:
            channel = dict(channel, qr_detail=detail)
        else:
            qr_age = int(max(0.0, time.time() - mtime))
    resp = web.TemplateResponse(request, "bot.html", {
        "version": VERSION,
        "standalone": STANDALONE,
        # 页面本身不许被缓存：它随 state 变（开关、白名单、事件），
        # 缓存住会让「我改了怎么没变」和「明明已上线还是旧版」反复出现。
        "cache_bust": VERSION,
        "enabled": state["enabled"],
        "muted": bool(state.get("muted")),
        "channel": channel,
        "approvals": state.get("approvals") or {"count": 0, "ids": []},
        "qr_age": qr_age,
        "switches": state["switches"],
        "wl": state.get("whitelist") or {},
        "groups": state.get("groups") or [],
        "master": state.get("master") or {},
        "degraded": state.get("degraded") or [],
        "people": state.get("people") or [],
        "promises": state.get("promises") or [],
        "events": state["events"],
    })
    resp.headers["cache-control"] = "no-store"
    return resp


#: 页面自己的两个静态文件。为什么不交给面板的 `/app.css` 那一套路由：
#: 反代只透传 `/bot*` 与 `/api/bot/*`，而面板的镜像里也没有这两个文件——
#: 放在 bot 的路由下，拆不拆部署都能取到。路径带 `/api/bot/` 前缀是
#: 因为反代规则那样写（`docs/v1-step1-proxy.md`）。
_STATIC = {
    "/api/bot/bot.css": ("bot.css", "text/css; charset=utf-8"),
    "/api/bot/bot.js": ("bot.js", "application/javascript; charset=utf-8"),
}


def _static(name: str) -> FileResponse:
    path = WEB_DIR / name
    # 不给缓存加长时间：页面与样式还在改，缓存住会让「改了没生效」变成谜。
    return FileResponse(path, headers={"cache-control": "no-cache"})


@router.get("/api/bot/bot.css", include_in_schema=False)
def bot_css():
    return _static("bot.css")


@router.get("/api/bot/bot.js", include_in_schema=False)
def bot_js():
    return _static("bot.js")


@router.get("/app.css", include_in_schema=False)
def app_css():
    """面板的全站样式表，bot 自己也出同一份文件。

    为什么不是「等面板出」：反代模式下 `/app.css` 命中的是面板，这条路由用不上；
    但**独立部署**（直接开 `http://bot:8010/bot`）时面板不在，没有 token 与基础组件，
    页面会退化成「黑条 + 白底」。同一份 `web/app.css` 在同一个镜像里，出两份不产生漂移。
    """
    return _static("app.css")


@router.get("/groups")
def groups_page():
    """旧入口：群设置并进 `/bot` 了，这里只留一个 302。

    为什么不是删掉：`/groups` 进过文档、进过书签；但真相只剩一处（`/bot#groups`），
    所以是重定向而不是再画一遍同一张表。
    """
    return RedirectResponse("/bot#groups", status_code=302)


def _channel() -> dict:
    """通道探针，包一层把异常收成 detail——与主系统的 `_probe` 同义。"""
    try:
        return health.napcat()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
