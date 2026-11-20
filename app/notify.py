"""通知分发（MON6）。

D7 只有 `web` 一个渠道——页面本身就是通知：告警落在 `alerts` 表里，第 ④ 页显示它。
D8 加了第二个渠道：Telegram。它和 `web` 的区别只有一个——**人不在页面前的时候，
它还能找到人**。

M3 之后加了第三个渠道：`qq`（NapCat 私聊）。它不是新机制，是把同一段「找到人」
的代码换一个出口——`bot_onebot.send` 已经在那儿了，retcode 也已经校验过。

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

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db
from . import optional

TELEGRAM_TIMEOUT_S = 10.0
# webhook 也走 10 秒：告警要的是「尽快到人手里」，卡住比发不出去更糟。
WEBHOOK_TIMEOUT_S = 10.0
TEXT_LIMIT = 3500
API = "https://api.telegram.org/bot%s/sendMessage"

# 系统认识的全部渠道。**不是**「能用的渠道」——能用的那个由 `enabled()` 回答。
CHANNELS = ("web", "telegram", "qq", "webhook")


def _telegram_ready() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def _qq_target() -> str:
    """告警推给谁：白名单里的**第一个** QQ 号。

    只推私聊、只推一个人——告警是「叫你」用的，不是广播。群里必须 @ 机器人才回，
    告警不该反过来打破那条纪律（一次告警在群里 @ 你，和广告没区别）。
    `ponytail:` 不按人轮换也不看在线状态，多号需求出现时再说。
    """
    bot = optional.bot()
    qqs = bot.whitelist_qqs() if bot is not None else []
    return qqs[0] if qqs else ""


def _webhook_ready() -> bool:
    """能投递的条件：配了 `ALERT_WEBHOOK_URL`。形状由 `ALERT_WEBHOOK_STYLE` 定，
    `json` 之外的两种（企业微信 / Server酱）只是同一件事的三种壳。
    """
    return bool(_webhook_url())


def _qq_ready() -> bool:
    """能推 QQ 的条件：

    - 拆仓后：`BOT_SAY_URL` 指向 bot 的 `/api/bot/say` 就算就绪（收件人由 bot 定）；
    - 拆仓前：有人可推 ＋ NapCat 的 HTTP 地址在。token 可以空（内网无鉴权）。
    """
    if _bot_say_url():
        return True
    return bool(_qq_target() and os.environ.get("NAPCAT_API_URL"))


def channels() -> list[str]:
    """系统认识的全部渠道，顺序固定。"""
    return list(CHANNELS)


def enabled() -> list[str]:
    """真的能投递的渠道。`web` 永远在——它不需要任何凭据。"""
    return (
        ["web"]
        + (["telegram"] if _telegram_ready() else [])
        + (["qq"] if _qq_ready() else [])
        + (["webhook"] if _webhook_ready() else [])
    )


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
    qq = _qq_target()
    if _qq_ready():
        qq_detail = "已配置（走 bot 的 /api/bot/say，收件人由 bot 定）"
    elif qq:
        qq_detail = "缺 NAPCAT_API_URL"
    else:
        qq_detail = "没配 BOT_ALLOWED_QQ，告警不会推到 QQ"
    hook = _webhook_url()
    hook_host = urllib.parse.urlsplit(hook).hostname if hook else ""
    if _webhook_ready():
        hook_detail = f"已配置（{hook_host}，{_webhook_style()} 形状）"
    else:
        hook_detail = "没配 ALERT_WEBHOOK_URL，掉线时除了面板没有第二条路"
    return {
        "channels": channels(),
        "enabled": enabled(),
        "telegram": {
            "ok": token and bool(chat),
            "detail": detail,
            "target": ("…" + chat[-4:]) if chat else None,
        },
        "qq": {
            "ok": _qq_ready(),
            "detail": qq_detail,
            "target": ("…" + qq[-4:]) if qq else None,
        },
        "webhook": {
            "ok": _webhook_ready(),
            "detail": hook_detail,
            "target": hook_host or None,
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


def _webhook_url() -> str:
    return (os.environ.get("ALERT_WEBHOOK_URL") or "").strip()


def _webhook_style() -> str:
    """四种形状：`json`（默认，`{"text": …}`）、`wecom`（企业微信机器人）、`serverchan`（Server酱）、
    `feishu`（飞书群自定义机器人）。"""
    style = (os.environ.get("ALERT_WEBHOOK_STYLE") or "json").strip().lower()
    return style if style in ("json", "wecom", "serverchan", "feishu") else "json"


def _feishu_sign(secret: str, ts: int) -> str:
    """飞书「加签」：`HMAC-SHA256(key=f"{ts}\\n{secret}", msg="")` 再 base64。

    机器人若勾了「签名校验」，不带 timestamp/sign 会直接被拒（code=19021）；
    这条分支就是为那个开关写的——不填 secret 就按「关键词校验/无校验」发。
    """
    key = f"{ts}\n{secret}".encode("utf-8")
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("utf-8")


def _feishu_code(body: bytes) -> tuple[object, str]:
    """飞书的「HTTP 200 也可能失败」：正文里 `code`/`StatusCode` 才是结论。

    和 NapCat 的 retcode 是同一个坑——只看 HTTP 状态码会把「没送到」记成 `sent`，
    而那正是这张表最没用的一种谎。
    """
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return None, ""
    if not isinstance(data, dict):
        return None, ""
    code = data.get("code")
    if code is None:
        code = data.get("StatusCode")
    msg = str(data.get("msg") or data.get("StatusMessage") or "")
    return code, msg


def _post_webhook(text: str) -> tuple[str, str]:
    """发一条到外部 webhook。返回 (status, note)。

    这是**唯一不经过 QQ、也不经过 NapCat** 的送达路径——掉的就是 QQ 那条腿时，
    它还能把人叫起来。地址里通常带 token，所以 note 只写主机名，绝不复述 URL
    （和 Telegram 那条一样：凭据不进日志、不进账本）。
    """
    url = _webhook_url()
    style = _webhook_style()
    if style == "wecom":
        body = json.dumps({"msgtype": "text", "text": {"content": text[:TEXT_LIMIT]}}).encode()
        ctype = "application/json"
    elif style == "serverchan":
        title = text.strip().splitlines()[0][:32] if text.strip() else "告警"
        body = urllib.parse.urlencode({"title": title, "desp": text[:TEXT_LIMIT]}).encode()
        ctype = "application/x-www-form-urlencoded"
    elif style == "feishu":
        payload = {"msg_type": "text", "content": {"text": text[:TEXT_LIMIT]}}
        secret = (os.environ.get("ALERT_WEBHOOK_SECRET") or "").strip()
        if secret:
            ts = int(time.time())
            payload["timestamp"] = str(ts)
            payload["sign"] = _feishu_sign(secret, ts)
        body = json.dumps(payload).encode("utf-8")
        ctype = "application/json"
    else:
        body = json.dumps({"text": text[:TEXT_LIMIT]}).encode("utf-8")
        ctype = "application/json"
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype}, method="POST")
    host = urllib.parse.urlsplit(url).hostname or "?"
    try:
        with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT_S) as resp:
            status = resp.status
            raw = resp.read() if style == "feishu" and hasattr(resp, "read") else b""
    except urllib.error.HTTPError as exc:
        return "failed", f"{host} HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return "failed", f"{host} {type(exc).__name__}: {str(exc)[:160]}"
    if not 200 <= status < 300:
        return "failed", f"{host} HTTP {status}"
    if style == "feishu":
        code, msg = _feishu_code(raw)
        if code not in (0, None):
            return "failed", f"{host} code={code} {msg[:80]}"
    return "sent", f"{host} HTTP {status}"


def _bot_say_url() -> str:
    """拆仓后的新路径：QQ 腿由 bot 仓提供，面板只发不选人。"""
    return (os.environ.get("BOT_SAY_URL") or "").rstrip("/")


def _post_qq(text: str) -> tuple[str, str]:
    """发一条 QQ 私聊。返回 (status, note)。

    两条路：
    1. 拆仓后（`BOT_SAY_URL` 有值）→ `POST {BOT_SAY_URL}` 带 `X-Bot-Token`，**收件人由 bot 定**
       （白名单第一个私聊），面板连号码都不用知道——这样面板手里没有「能给任意 QQ 发消息」的能力；
    2. 拆仓前（单仓跑）→ `bot_onebot.send`，它会校验 `retcode`。NapCat 是「HTTP 200 ＋ retcode≠0」
       报错，自己拼一份就会把「没发出去」记成 `sent`，而那正是这张表最没用的一种谎。
    """
    url = _bot_say_url()
    try:
        if url:
            body = json.dumps({"text": text[:TEXT_LIMIT]}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": "application/json; charset=utf-8",
                "X-Bot-Token": os.environ.get("NAPCAT_REPORT_TOKEN") or "",
            }, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8") or "{}")
                    code = resp.status
            except urllib.error.HTTPError as exc:
                return "failed", f"bot HTTP {exc.code}"
            if code // 100 == 2 and payload.get("sent"):
                return "sent", f"bot HTTP {code}"
            return "failed", f"bot HTTP {code} sent={bool(payload.get('sent'))}"
        bot = optional.bot()
        if bot is None:
            return "skipped", "既没有 BOT_SAY_URL 也没装 bot"
        bot.send_qq(_qq_target(), text[:TEXT_LIMIT])
    except Exception as exc:  # noqa: BLE001 —— 投递失败只写一行，不影响告警成立
        return "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
    return "sent", "NapCat retcode 0"


def dispatch(alert_id: int, message: str, *, severity: str = "warn") -> list[dict]:
    """把一个告警投递到所有渠道，每个渠道写一行 `notifications`。

    返回写下的行，供调用方记事件。`web` 那一行永远 `sent`：页面就是它自己。
    """
    text = f"[{severity}] {message}"
    target = (os.environ.get("TELEGRAM_CHAT_ID") or "")[-4:] or None
    qq = _qq_target()
    hook = _webhook_url()
    targets = {
        "telegram": target,
        "qq": (qq[-4:] if qq else None),
        "webhook": (urllib.parse.urlsplit(hook).hostname if hook else None),
    }
    ready = _telegram_ready()
    qq_ready = _qq_ready()
    rows = []
    for channel in channels():
        if channel == "web":
            status, note = "sent", message
        elif channel == "telegram":
            if not ready:
                status, note = ("skipped", "没配 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
            else:
                status, note = _post(text)
        elif channel == "qq":
            if not qq_ready:
                status, note = ("skipped", "没配 BOT_ALLOWED_QQ / NAPCAT_API_URL")
            else:
                status, note = _post_qq(text)
        else:  # webhook
            if not _webhook_ready():
                status, note = ("skipped", "没配 ALERT_WEBHOOK_URL")
            else:
                status, note = _post_webhook(text)
        db.add_notification(
            alert_id=alert_id,
            channel=channel,
            status=status,
            note=note,
            target=targets.get(channel),
        )
        rows.append({"channel": channel, "status": status, "note": note})
    return rows
