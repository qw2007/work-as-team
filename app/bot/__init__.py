"""QQ bot（妲霏雨）的全部代码，也是主系统认识它的唯一一层。

主系统只做一件事：按**名字**（`importlib.import_module("app.bot")`）找这个包，
找得到就调 `install(app, nav)`，找不到就当没装。所以「没装 bot」= 删掉这个
目录 + 删掉 compose 里的 `profile: bot`，主面板不受影响，`/bot` 与 `/groups`
自然 404；主系统里没有一处 `from .bot import ...` 需要跟着改。

C 步只做搬移与接线，文件名保持原样（`bot_chat.py` 而不是 `chat.py`），
避免把 4.9k 行的引用面一次性摊开——改名可以以后单独做。
"""

from __future__ import annotations

import importlib.util
import os


def installed() -> bool:
    """这个部署里到底有没有 bot。

    判据只看部署形态：模块在不在、通道配没配。**不看**运行开关
    （`BOT_ENABLED`）——那个只决定「现在开不开」，不能让页面消失，
    否则在页面上关掉自己就再也点不回来了。
    """
    if importlib.util.find_spec("app.bot.bot_onebot") is None:
        return False
    return bool(os.environ.get("NAPCAT_API_URL") or os.environ.get("NAPCAT_WS_URL"))


def enabled() -> bool:
    """运行开关，读库优先、`.env` 兜底；不缓存（写口改完立刻生效）。"""
    from . import bot_panel

    return bot_panel.enabled()


def tick_enabled() -> bool:
    """主动说话归谁：**收消息的那个进程**。

    步 2 之后 NapCat 上报给 bot 容器，app 拿 `BOT_TICK=0` 就不再轮询；
    不拆的部署（没有 bot 容器）保持默认 1，行为与以前一样。
    """
    return (os.environ.get("BOT_TICK") or "1").strip().lower() not in {"0", "false", "no", "off"}


def probes() -> dict:
    """主系统 `/health` 里属于 bot 的组件（名字 → 无参函数）。"""
    from . import health

    return {"napcat": health.napcat, "bot": health.report}


# ---------------------------------------------------------------- 主系统用得着的几个薄接口
# 这些是「主系统的页面要显示 bot 的现状」必须跨过去的那几条线。把它们写在
# `__init__` 里、而不是让 main 直接 import 内部模块，是为了让「删掉这个目录」
# 真的只影响 `/bot` 与 `/api/bot/*`：主系统侧的每一处都已经有 `BOT is None` 分支。

def voice_ready() -> bool:
    """千夏音色此刻可用不可用（主系统启动预热前先问一句）。"""
    from . import bot_media

    return bot_media.voice_enabled()


def warm_voice() -> None:
    """合成一句最短的话，把模型提前装进内存。"""
    from . import bot_media

    bot_media.speak("嗯")


def brain_state() -> dict:
    from . import brain

    return brain.state()


def timing(days: int = 1) -> dict:
    from . import brain

    return brain.timing(days)


def daily_limit() -> int:
    """主动开口一天最多几条（来自人格包的 `proactive.perDay`）。"""
    from . import proactive

    return proactive.daily_limit()


def groups_state() -> dict:
    """群设置的全部行 + 出厂上限（面板那张表要显示的东西）。"""
    from . import group_settings

    import os

    source = (os.environ.get("BOT_DATA_SOURCE") or "db").strip().lower()
    if source in ("v1", "auto"):
        try:
            from . import api_client

            data = api_client.get("/v1/bot/groups")
            return {"groups": data.get("groups") or [], "master": group_settings.master()}
        except Exception:  # noqa: BLE001
            if source == "v1":
                return {"groups": [], "master": group_settings.master()}
    return {"groups": group_settings.all_rows(), "master": group_settings.master()}


def set_group(gid: int, **kwargs) -> dict:
    from . import group_settings

    return group_settings.set(gid, **kwargs)


def state() -> dict:
    """`/v1/bot/state` 要的那份只读快照。"""
    from . import bot_panel

    return bot_panel.state()


def tick() -> None:
    """主动说话的那一趟（挂在主系统监控线程上）。"""
    from . import proactive

    proactive.tick()


def whitelist_qqs() -> list[str]:
    from . import whitelist

    return whitelist.qqs()


def send_qq(qq: str, text: str) -> None:
    """发一条 QQ 私聊；失败抛异常（由调用方决定记什么）。"""
    from . import bot_onebot

    bot_onebot.send(
        os.environ["NAPCAT_API_URL"],
        os.environ.get("NAPCAT_TOKEN", ""),
        {"kind": "private", "qq": qq, "group": ""},
        text,
    )


def tell(chat: str, text: str) -> bool:
    """给某个人/某个群推一条（建任务入口与阶段推送都走它）。"""
    from . import tasks_entry

    return tasks_entry.tell(chat, text)


def panel_link(task_id: int) -> str:
    from . import tasks_entry

    return tasks_entry.panel_link(task_id)


def remind_approvals(**kwargs) -> list[dict]:
    """审批等太久的提醒（`approval_remind.remind` 的薄壳）。"""
    from . import approval_remind

    return approval_remind.remind(**kwargs)


def install(app, nav_module) -> None:
    """把 bot 的路由与导航项挂到主系统上。

    只做两件事：注册路由（`/api/bot/*`、`/bot`、`/groups`）、给导航加一项。
    页面模板由本包自己的 `Jinja2Templates` 渲染，主系统不需要把模板环境传进来。
    """
    from . import bot_panel, ingress, pages, task_notify

    if not installed():
        return
    # 订阅方在装路由之前注册：worker 随时可能发布 task.progress，
    # 晚一步注册就会漏掉启动那一瞬间的通知（幂等，重复调用只注册一次）。
    task_notify.install()
    app.include_router(bot_panel.router)
    app.include_router(ingress.router)
    app.include_router(pages.router)
    nav_module.register(lambda: ({"href": "/bot", "label": "Bot", "order": 90}
                                 if installed() else None))
