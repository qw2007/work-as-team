"""通知分发（MON6）。

D7 只有 `web` 一个渠道——页面本身就是通知：告警落在 `alerts` 表里，第 ④ 页显示它。
D8 加了第二个渠道：Telegram。它和 `web` 的区别只有一个——**人不在页面前的时候，
它还能找到人**。

三条纪律：

1. **没配也留一行，状态是 `skipped`。** 一张只写「已发送」的通知表，和一个根本
   没建的通知表，在出事的时候给人完全相同的证据。「我们本来打算发 Telegram」
   这件事本身是要留痕的：它包括「配了但没发出去」和「压根没配」两种，而这两种
   在账本上是两个不同的状态。
2. **凭据不进日志、不进账本。** `note` 里只出现错误类型与 HTTP 状态码；bot token
   连截断形式都不写（它是完整的读写权限），chat id 只留后四位。
3. **通知失败不影响告警成立。** 告警已经落库了，通知只是它的一次投递尝试；投递
   不上就投不上，不会把 `alerts` 里那条撤回，也不会让扫描线程停下来。

Telegram 用 `urllib` 而不是 `python-telegram-bot`：一次 POST 一个 JSON，
装一个框架只为了让一行变成三段。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from . import db

TELEGRAM_TIMEOUT_S = 10.0
TEXT_LIMIT = 3500
API = "https://api.telegram.org/bot%s/sendMessage"

# 系统认识的全部渠道。**不是**「能用的渠道」——能用的那个由 `enabled()` 回答。
CHANNELS = ("web", "telegram")


def _telegram_ready() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def channels() -> list[str]:
    """系统认识的全部渠道，顺序固定。"""
    return list(CHANNELS)


def enabled() -> list[str]:
    """真的能投递的渠道。`web` 永远在——它不需要任何凭据。"""
    return ["web"] + (["telegram"] if _telegram_ready() else [])


def state() -> dict:
    """给页面看的一份说明。**不含凭据**，只说什么配了、什么没配。"""
    token = bool(os.environ.get("TELEGRAM_BOT_TOKEN"))
    chat = os.environ.get("TELEGRAM_CHAT_ID") or ""
    if token and chat:
        detail = "已配置"
    elif token or chat:
        detail = "只配了一半：" + ("缺 TELEGRAM_CHAT_ID" if token else "缺 TELEGRAM_BOT_TOKEN")
    else:
        detail = "没配 Telegram，告警只落在第 ④ 页"
    return {
        "channels": channels(),
        "enabled": enabled(),
        "telegram": {
            "ok": token and bool(chat),
            "detail": detail,
            "target": ("…" + chat[-4:]) if chat else None,
        },
    }


def _post(text: str) -> tuple[str, str]:
    """发一条 Telegram 消息。返回 (status, note)，`status` 是 sent/failed。"""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    body = json.dumps(
        {"chat_id": chat, "text": text[:TEXT_LIMIT], "disable_web_page_preview": True}
    ).encode("utf-8")
    req = urllib.request.Request(
        API % token,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TELEGRAM_TIMEOUT_S) as resp:
            return ("sent", "HTTP 200") if resp.status == 200 else ("failed", f"HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        # 401 = token 失效，400 = chat_id 不对，429 = 限流。带上状态码就够了，
        # 响应体里可能回显 token，不要它。
        return "failed", f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return "failed", f"{type(exc).__name__}: {exc}"


def dispatch(alert_id: int, message: str, *, severity: str = "warn") -> list[dict]:
    """把一个告警投递到所有渠道，每个渠道写一行 `notifications`。

    返回写下的行，供调用方记事件。`web` 那一行永远 `sent`：页面就是它自己。
    """
    text = f"[{severity}] {message}"
    target = (os.environ.get("TELEGRAM_CHAT_ID") or "")[-4:] or None
    ready = _telegram_ready()
    rows = []
    for channel in channels():
        if channel == "web":
            status, note = "sent", message
        elif not ready:
            status, note = "skipped", "没配 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID"
        else:
            status, note = _post(text)
        db.add_notification(
            alert_id=alert_id,
            channel=channel,
            status=status,
            note=note,
            target=target if channel == "telegram" else None,
        )
        rows.append({"channel": channel, "status": status, "note": note})
    return rows
