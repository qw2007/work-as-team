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
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import nav
from . import bot_panel, health

#: bot 容器不持库凭据：`config.get_settings()` 一进 `_required("DATABASE_URL")` 就抛。
#: 页面只要一个版本号，直接读环境变量即可。
VERSION = (os.environ.get("APP_VERSION") or "0.1.0-d1")

WEB_DIR = Path(__file__).resolve().parents[2] / "web"

web = Jinja2Templates(directory=str(WEB_DIR))
web.env.globals["nav_items"] = nav.items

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
    return web.TemplateResponse(request, "bot.html", {
        "version": VERSION,
        "standalone": STANDALONE,
        "enabled": state["enabled"],
        "muted": bool(state.get("muted")),
        "channel": channel,
        "qr_age": qr_age,
        "switches": state["switches"],
        "wl": state.get("whitelist") or {},
        "events": state["events"],
    })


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
