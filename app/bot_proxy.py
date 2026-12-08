"""步 1：把 `/bot` 与 `/api/bot/*` 交给 bot 容器自己渲染（面板只做反代）。

为什么是应用内代理而不是 nginx 侧车：这一步只搬「页面由谁渲染」，全是短请求、
无 SSE/WS；`PANEL_BOT_UPSTREAM` 为空时**完全不注册**，现在的进程内渲染一个字不改。
等它长出长连接，再换侧车（换的时候只删这个模块）。

红线（与 work-as-team-plan-design/docs/archive/v1-step1-proxy.md 一致）：
- `/app.css` 不进反代（浏览器直接找面板要，两边共用一张脸）；
- `/api/bot/onebot` 不进反代（NapCat 上报仍打 app，步 2 才切）；
- `/bot/` → 301 `/bot`（页面里 `href="app.css"` 是相对路径，带斜杠会白屏）。
"""

from __future__ import annotations

import os

import anyio
import urllib.error
import urllib.request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import RedirectResponse, Response

PREFIXES = ("/bot", "/api/bot")
# NapCat 上报走 app，不被代理截走（步 2 才切到 bot）
EXCLUDE = ("/api/bot/onebot",)


def upstream() -> str:
    """`PANEL_BOT_UPSTREAM`，形如 `http://bot:8010`。空 = 不启用代理。"""
    return (os.environ.get("PANEL_BOT_UPSTREAM") or "").strip().rstrip("/")


def enabled() -> bool:
    return bool(upstream())


def matches(path: str) -> bool:
    if not path.startswith(PREFIXES):
        return False
    return not path.startswith(EXCLUDE)


def _fetch(method: str, url: str, headers: dict, body: bytes):
    """一次同步转发。放线程里跑（urllib 是阻塞的，别把事件循环堵死）。"""
    req = urllib.request.Request(url, data=body or None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, list(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:  # 上游的 4xx/5xx 是正常响应，不是代理失败
        return exc.code, list(exc.headers.items()), exc.read()


class BotProxyMiddleware(BaseHTTPMiddleware):
    """把命中的请求原样转给 bot 容器，响应原样回给浏览器。"""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if not matches(path):
            return await call_next(request)
        if path == "/bot/":
            return RedirectResponse("/bot", status_code=301)
        url = upstream() + path
        if request.url.query:
            url += "?" + request.url.query
        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in ("host", "content-length")
        }
        body = await request.body()
        try:
            status, raw_headers, content = await anyio.to_thread.run_sync(
                lambda: _fetch(request.method, url, headers, body)
            )
        except OSError as exc:
            # 上游挂了要说清楚是「谁的错」，别把 502 伪装成页面 500
            return Response(
                content=f"bot 容器不可达（PANEL_BOT_UPSTREAM={upstream()}）：{exc}",
                status_code=502,
                media_type="text/plain; charset=utf-8",
            )
        passthrough = {
            k: v for k, v in raw_headers
            if k.lower() not in ("content-length", "transfer-encoding", "connection", "content-encoding")
        }
        return Response(content=content, status_code=status, headers=passthrough)


def install(app) -> None:
    """`PANEL_BOT_UPSTREAM` 为空时什么都不做——默认部署的行为与步 0 之前完全一致。"""
    if not enabled():
        return
    app.add_middleware(BotProxyMiddleware)