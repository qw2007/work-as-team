"""bot 自己的进程入口（把 `/bot` 交给独立容器的第一步）。

启动：`uvicorn app.bot.serve:app --host 0.0.0.0 --port 8010`
（compose 里就是 `bot` 服务；镜像与 app 同一个，只换 command）。

只装三组路由：页面（`/bot`、`/groups` 302）、bot 面板 API（`/api/bot/*`）、
以及**可关**的入站口（`/api/bot/onebot`）。主系统的任务/审批/日程/`/v1`
一个都不在这里——这就是「装了这个容器才有这一页」的另一半。

两个开关都是环境变量，默认值保证「不拆也能用」：

- `BOT_INGRESS=0`：不注册入站口。步 1 期间 NapCat 仍上报给 app，bot 容器
  只负责渲染页面；步 2 把 NapCat 的 `httpClients.url` 指过来才置 1。
  这样「页面换人渲染」与「消息换人收」是两次可独立回滚的改动。
- `BOT_STANDALONE=1`：页面用 bot 自己的极简导航（一个「← 面板」链接），
  不 include 面板的 `_nav.html`——反代之后那份模板这个容器读不到。

不装 `worker`、不装 `/v1`：它们留在主系统。

**主动说话（`proactive.tick()`）跟着入站口走**：谁在收消息，谁就在说话。步 1 期间
`BOT_INGRESS=0`，tick 留在 app 的监控线程里；步 2 把入站口指过来之后，这里自己起
一个 60 秒的线程（`BOT_TICK=0` 可关），app 那份同时被 `BOT_TICK=0` 关掉——
**两个进程各推一遍**是这一步最容易犯的错。
"""

from __future__ import annotations

import os
import threading

from fastapi import FastAPI

from . import bot_panel, degraded, health, ingress, pages, telegram

#: 入站口要不要开。默认开（跟 app 一致），拆开的容器里显式设 0。
INGRESS = (os.environ.get("BOT_INGRESS") or "1").strip().lower() not in {"0", "false", "no", "off"}

#: 主动说话要不要轮询。跟着入站口走：收消息的进程才说话。
TICK = (os.environ.get("BOT_TICK") or "1").strip().lower() not in {"0", "false", "no", "off"}
TICK_SECONDS = float(os.environ.get("BOT_TICK_SECONDS") or 60)


def _tick_loop(stop: threading.Event) -> None:
    """每 60 秒问一句「有没有刚落地、还没说过的任务」。

    先用 `Event.wait` 睡 10 秒再跑第一轮：容器刚起来时数据库/Redis 可能还没就绪，
    上来就扫会留下一条毫无意义的告警（跟 app 监控线程同样的理由）。
    """
    from . import proactive  # 延迟导入：页面容器不需要它

    if stop.wait(10.0):
        return
    while not stop.is_set():
        try:
            proactive.tick()
        except Exception as exc:  # noqa: BLE001 —— 一轮失败不该让线程退出
            import logging

            logging.getLogger("uvicorn.error").warning(
                "主动说话这一轮失败：%s: %s", type(exc).__name__, exc)
        if stop.wait(TICK_SECONDS):
            return


def start_tick() -> threading.Event | None:
    """起主动说话线程（幂等）。返回 stop 事件，调用方不用时必须能停。"""
    if not (INGRESS and TICK):
        return None
    stop = threading.Event()
    threading.Thread(target=_tick_loop, args=(stop,), name="bot-tick", daemon=True).start()
    return stop


def create_app() -> FastAPI:
    app = FastAPI(
        title="Work as Team · Bot",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(pages.router)
    app.include_router(bot_panel.router)
    if INGRESS:
        app.include_router(ingress.router)

    @app.get("/health")
    def _health() -> dict:
        """只报 bot 自己的三条腿：NapCat 通道、上报心跳、入站口状态。

        注意它**不报** memory/digest/sandboxd——那些是主系统与 brain 的，
        这个容器说不了实话的部分就不要挂在它的健康上。
        """
        probes: dict[str, dict] = {}
        for name, fn in (("napcat", health.napcat), ("bot", health.report),
                         ("telegram", telegram.state)):
            try:
                probes[name] = fn()
            except Exception as exc:  # noqa: BLE001 —— 探针不许把 /health 弄成 500
                probes[name] = {
                    "ok": False,
                    "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                }
        probes["ingress"] = {
            "ok": True,
            "detail": "入站口开着" if INGRESS else "BOT_INGRESS=0：NapCat 仍上报给 app",
        }
        # 白名单空表、群设置沿用旧值这些「正确的兜底」必须单独报一条：
        # 兜底本身没错，但它意味着有人在按过期/空的数据做事。
        probes["deps"] = degraded.summary()
        return {"ok": all(bool(p.get("ok")) for p in probes.values()), "components": probes}

    return app


app = create_app()
_STOP = start_tick()
# Telegram 第二条入口：没配 token 时 `start()` 返回 None，一行线程都不起。
_TG_STOP = telegram.start()
