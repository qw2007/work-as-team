"""bot 的两条健康探针（`/health` 里叫 `napcat` 与 `bot`）。

为什么这两条必须属于 bot 而不是主系统：它们的判据完全是 QQ 通道的语义
（`get_login_info` 的 retcode、最后一次 OneBot 上报的时间），主系统只需要
知道「有个组件叫 napcat」——名字与探测逻辑跟着 bot 走，拆包后一起消失。
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.request


log = logging.getLogger("uvicorn.error")


def napcat() -> dict:
    """QQ 通道到底能不能收消息。

    为什么必须单独一条：NapCat 掉登录态时，它的 OneBot HTTP 服务**根本不监听**，
    app 的 /health 却照样是 ok（依赖都在），容器 `Up`、`docker compose ps` 也漂亮。
    结果就是「bot 不理人」永远不会被发现——2026-10-26、10-28、10-30 三次重启都这样。

    判据只看 `get_login_info` 的 retcode 与 user_id：能返回这两个值才叫登录着。
    """
    base = (os.environ.get("NAPCAT_API_URL") or "").strip()
    if not base:
        return {"ok": True, "detail": "没配 NAPCAT_API_URL（QQ 通道没开，不算故障）"}
    token = os.environ.get("NAPCAT_TOKEN") or ""
    req = urllib.request.Request(
        base.rstrip("/") + "/get_login_info",
        headers={"Authorization": "Bearer " + token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": (
            "连不上/没登录（%s: %s）。恢复：ssh -N -L 6099:127.0.0.1:6099 开 WebUI 扫码，"
            "或从 `docker compose logs napcat | grep 二维码解码URL` 取那张码"
            % (type(exc).__name__, str(exc)[:120]))}
    info = data.get("data") or {}
    if int(data.get("retcode") or 0) != 0 or not info.get("user_id"):
        return {"ok": False, "detail": "NapCat 说没登录：retcode=%s %s" % (
            data.get("retcode"), str(data.get("message") or "")[:100])}
    return {"ok": True, "detail": "已登录 %s（%s）" % (
        info.get("user_id"), info.get("nickname") or "")}


def _ts_of(value):
    """`events.ts` 从 `/v1` 过来是字符串；库里直读是 datetime。两种都认。"""
    if value is None:
        return None
    if hasattr(value, "timestamp"):
        return value
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def report() -> dict:
    """最后一次 QQ 上报距今多久 +（拆进程后）bot 容器有没有降级。

    只走 `/v1/events`：A4 之后 bot 不再持有数据库凭据，读不到就如实说读不到。

    两件事必须都做：**自己的心跳**与**看一眼 bot 容器的 `deps`**。早先写成
    「没有上报就 return」，于是容器整个没起来 / 白名单空表这些更严重的情况
    反而看不见——「没有坏消息」不等于「好消息」。
    """
    ok = True
    detail = "还没收到过上报（通道没开过）"
    try:
        from . import api_client

        rows = api_client.events(limit=500, kind="bot.report")
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = "读不到上报记录（/v1）：%s" % str(exc)[:120]
    else:
        stamps = [_ts_of(r.get("ts")) for r in rows]
        stamps = [t for t in stamps if t]
        last = max(stamps) if stamps else None
        if last is not None:
            age_h = (time.time() - last.timestamp()) / 3600.0
            limit = float(os.environ.get("BOT_REPORT_MAX_AGE_H") or 48)
            ok = age_h <= limit
            detail = "最后一次上报 %.1f 小时前" % age_h

    # 拆进程之后，主系统的 /health 还要替人看一眼 bot 容器：它的 /health 里
    # 有 `deps`（白名单空表、群设置沿用旧值）。这里只做「读一眼、并进 detail」，
    # 判据留在 bot 容器自己那边，免得两份判定各说各话。
    base = (os.environ.get("BOT_HEALTH_URL") or "").strip()
    if base:
        try:
            with urllib.request.urlopen(base.rstrip("/") + "/health", timeout=3) as resp:
                remote = json.load(resp)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": "%s；连不上 bot 容器（%s: %s）" % (
                detail, type(exc).__name__, str(exc)[:100])}
        comps = remote.get("components") or {}
        deps = comps.get("deps") or {}
        if deps.get("ok") is False:
            ok = False
            detail = "%s；bot 容器降级：%s" % (detail, str(deps.get("detail") or "")[:200])
        if remote.get("ok") is False:
            ok = False
    return {"ok": ok, "detail": detail}
