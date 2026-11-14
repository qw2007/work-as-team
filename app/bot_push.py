"""app → bot 的推送桥：任务进展的「送」这一半。

为什么需要它：拆进程之后 worker 在 app 里跑，而「推给建任务的人」要读任务、
要发 QQ，那些都在 bot 里。事件总线 `bus.publish` 是进程内的（订阅方是
`app/bot/task_notify.py`，它跟着 bot 包走），app 不再 install bot 之后就没有订阅方了——
于是推送会「静默变成只落库」。

所以这里补一条单向 HTTP：`POST {bot}/api/bot/task-push`，带 `X-Bot-Token`。
只走「有 bot 容器地址」的部署（`BOT_HEALTH_URL` / `PANEL_BOT_UPSTREAM`），
没拆的部署完全不经过这里（`forward()` 返回 None，调用方照旧走进程内总线）。
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import urllib.error
import urllib.request

from . import bot_probe

log = logging.getLogger("uvicorn.error")

TIMEOUT = 3.0


def _token() -> str:
    return (os.environ.get("BOT_TOKEN") or "").strip()


def forward(task_id: int, push_kind: str, *, stage: str = "", note: str = "",
            attempt: int = 0) -> bool | None:
    """把一条推送交给 bot 容器。返回 True/False 表示送没送到，None 表示「不该我来送」。"""
    base = bot_probe.upstream()
    if not base:
        return None
    body = {"task_id": int(task_id), "kind": str(push_kind)}
    if stage:
        body["stage"] = str(stage)
    if note:
        body["note"] = str(note)[:500]
    if attempt:
        body["attempt"] = int(attempt)
    req = urllib.request.Request(
        base + "/api/bot/task-push",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Bot-Token": _token()},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        # 401/404 这种是「我们两边版本不一致」，值得让日志难看一点；
        # 不重试：推送晚一条没意义，重试只会在面板半死时拖住 worker。
        log.warning("推送给 bot 失败（HTTP %s）：%s", exc.code, str(exc.read()[:200]))
        return False
    except Exception as exc:  # noqa: BLE001
        log.warning("推送给 bot 失败（%s）：%s", type(exc).__name__, exc)
        return False
    log.info("推送已交给 bot：任务 #%s %s -> %s", task_id, push_kind, data.get("sent"))
    return bool(data.get("sent"))


def token_ok(given: str) -> bool:
    """bot 侧校验：只有拿着 BOT_TOKEN 的调用方才配推。"""
    want = _token()
    if not want:
        return False
    return hmac.compare_digest(str(given or ""), want)
