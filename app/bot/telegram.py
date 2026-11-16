"""Telegram 作为第二个聊天入口（M3.26）。

为什么要有它：QQ 那条腿的可用性绑在 NapCat 的登录态上——整机重启必掉、掉完只能人工
扫码（`docs/deploy-vps.md` §9）。Telegram 的 token 是一个静态字符串，进程起来就能收，
所以它是「NapCat 挂了还能不能跟她说话」的那条备份路，而不是又一个玩具渠道。

**这一版只做私聊文字**，理由分别是：

- 群：Telegram 群要 @、要回复串，判据（`group_gate`）整套是照着 OneBot 的字段写的；
  先不给 Telegram 开群，少一条「两种平台的语义混在一个判据里」的路。
- 图片/文件/语音：`bot_media` 走的是 NapCat 的 `get_msg`/`get_image`，Telegram 的
  file_id 要另取一遍再下载。先只收文字，媒体消息回一句「这边还看不了，QQ 上发我」。
- 表情/引用/分条：`bot_segments` 产出的是 OneBot 的段。发出去前用 `bot_segments.strip`
  把标记摘掉——摘掉以后是纯文字，不会被当成内容念出来。

**实现是同步的**：`bot_chat` / `tasks_entry` / `bot_onebot` 全是同步 urllib 函数，
把它们逐个改 async 的风险远大于收益。所以两个线程：一个长轮询 `getUpdates`，
一个按顺序处理队列（顺序很重要——聊天要连贯）。线程失败只记日志，不影响 `/health`
的其它组件。

配置（都对 bot 容器生效，见 `docker-compose.yml` 的 bot 服务）：

- `TELEGRAM_BOT_TOKEN`：@BotFather 给的 token。留空 = 这条路不启动。
- `TELEGRAM_CHAT_ID`：主人自己的 chat id（第一条消息发出后从 `getUpdates` 里读）。
- `BOT_TELEGRAM_ALLOWED`：额外允许的 chat id，逗号分隔；不填就只有 `TELEGRAM_CHAT_ID`。
- `BOT_TELEGRAM=0`：显式关掉（配了 token 也不启动）。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.request

from .. import bus
from . import bot_chat, bot_onebot, bot_segments, tasks_entry

log = logging.getLogger("uvicorn.error")

API = "https://api.telegram.org/bot%s/%s"
TIMEOUT_S = 12.0
#: Telegram 单条消息上限 4096，留出余量（一个汉字占 3 字节，但限制按字符计）。
SEND_CHARS = 3800
#: 长轮询的等待秒数。太长会让关闭变慢，太短则空转。
POLL_SECONDS = 25
#: 网络抖动时的退避上限。
BACKOFF_MAX = 30.0

_STOP: threading.Event | None = None
_THREADS: list[threading.Thread] = []
_STATS = {"updates": 0, "handled": 0, "ignored": 0, "failed": 0, "last_ok": 0.0}


def token() -> str:
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


def ready() -> bool:
    """有 token 就够收发；`TELEGRAM_CHAT_ID` 空着也能启动，只是要等第一条消息读出来。"""
    return bool(token())


def enabled() -> bool:
    """开关：显式 `BOT_TELEGRAM=0` 关掉，其余情况「有 token 就算开」。"""
    flag = (os.environ.get("BOT_TELEGRAM") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    return ready()


def _ids(raw: str) -> list[str]:
    return [x.strip() for x in (raw or "").replace("，", ",").split(",") if x.strip()]


def allowed(chat_id: str) -> bool:
    """谁能跟她说：主人 chat id + 额外名单。名单空且没配主人 = 谁都不理。

    **默认拒绝**是刻意的：Telegram 的 bot 是公开可搜的，任何人拿到地址都能给你发消息；
    「配了 token 就谁都能聊」等于把私聊机器人变成公开客服。
    """
    who = str(chat_id or "").strip()
    if not who:
        return False
    allowed_ids = set(_ids(os.environ.get("BOT_TELEGRAM_ALLOWED") or ""))
    owner = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if owner:
        allowed_ids.add(owner)
    return who in allowed_ids


def owner() -> str:
    return (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()


def _call(method: str, payload: dict, timeout: float = TIMEOUT_S) -> dict:
    """一次 API 调用。返回 `result`；`ok=false` 或网络错误抛异常（调用方决定退避）。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API % (token(), method), data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8") or "{}")
    if not data.get("ok"):
        raise RuntimeError("telegram %s: %s" % (method, data.get("description") or data))
    return data.get("result") or {}


def send(chat_id: str, text: str) -> None:
    """发一条文字。超长按 `SEND_CHARS` 切开（Telegram 自己也会拒 4096 以上的）。"""
    body = (text or "").strip()
    if not body:
        return
    while body:
        piece, body = body[:SEND_CHARS], body[SEND_CHARS:]
        _call("sendMessage", {"chat_id": chat_id, "text": piece,
                              "disable_web_page_preview": True})


def normalise(update: dict) -> dict | None:
    """Telegram 的 update → 内部事件（与 OneBot 的 `parse_event` 同形）。

    只认私聊文字。`message_id` 用 update_id 而不是 Telegram 的 message_id：
    去重关心的是「这条更新处理过没有」，update_id 是全局递增且稳定的那个。
    """
    update_id = update.get("update_id")
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    if not chat or chat.get("type") != "private":
        return None
    text = (msg.get("text") or "").strip()
    quoted = (msg.get("reply_to_message") or {}).get("text") or ""
    if quoted and text:
        # 引用拼进文本而不是另开字段：模型读的是「一段话」，与 QQ 那条一致
        # （`bot_media.quote_note` 在那边做的也是这件事）。
        text = "%s\n[回复: %s]" % (text, quoted[:500])
    ev = {
        "kind": "private",
        "qq": str(chat.get("id") or ""),
        "chat": "telegram:%s" % (chat.get("id") or ""),
        "group": None,
        "text": text,
        "message_id": "tg:%s" % update_id,
        "sender_name": " ".join(
            x for x in (msg.get("from", {}).get("first_name"),
                        msg.get("from", {}).get("username")) if x) or None,
        "readonly": False,
        "media": bool(msg.get("photo") or msg.get("document") or msg.get("voice")),
        "spoke": False,
        "source": "telegram",
    }
    return ev


def _api() -> bot_onebot.HttpApi:
    """命令执行要打**本进程**的 8010（`/reset`、`/cost` 这些是 HTTP 端点）。"""
    return bot_onebot.HttpApi(os.environ.get("SELF_BASE_URL", "http://127.0.0.1:8010"),
                              os.environ.get("BOT_TOKEN", ""))


def _reply_text(ev: dict, action: str, says: str) -> str:
    """要发出去的话：`reply` 是固定话术，`chat` 才调模型。失败变成一句人话，不抛。"""
    if action == "reply":
        return says
    text = bot_chat.reply(ev)
    if bot_chat.is_failure(text):
        return "这条我一时没答上来（模型那头出错了），等一会儿再说一遍？"
    return text


def handle(ev: dict) -> str | None:
    """一条事件走完：任务入口 → 命令 → 聊天。返回回话（`None` = 不回）。

    顺序与 `ingress.api_bot_onebot` 一致，理由也一样：`confirm` 这类话在 `route()` 眼里
    是聊天，先过任务入口才不会拿它去问模型。
    """
    said = tasks_entry.handle(ev)
    if said:
        bot_chat.remember_command(ev, said)
        return said
    if ev.get("media") and not (ev.get("text") or "").strip():
        return "图片、文件、语音这条线还看不了——在 QQ 上发我，这边先只会读字。"
    action, says = bot_chat.route(ev)
    if action == "command":
        # `/reset` 与「重置对话」在 QQ 那条链上是 `ingress` 里单独处理的（`answer()` 不管它），
        # 这里要补同一句，否则 Telegram 上发 /reset 会走到「不认识的命令」。
        cmd = (bot_onebot.parse_command(ev.get("text") or "")[0]
               if bot_onebot.is_command(ev.get("text") or "") else "")
        if cmd == "reset":
            dropped = bot_chat.reset(bot_chat.chat_key(ev))
            return f"好，忘了 {dropped} 条。" if dropped else "本来也没记着什么。"
        actor = os.environ.get("BOT_ACTOR") or os.environ.get("WEB_ACTOR") or "bot"
        try:
            text = bot_onebot.answer(ev, _api(), actor=actor)
        except Exception as exc:  # noqa: BLE001 —— 一条命令失败不该让整条路停
            log.warning("telegram 命令 %r 执行失败：%s: %s",
                        ev.get("text"), type(exc).__name__, exc)
            text = "这条命令没执行成功：%s" % type(exc).__name__
        bot_chat.remember_command(ev, text)
        return text
    return _reply_text(ev, action, says)


def _deliver(ev: dict) -> None:
    """处理一条事件并把回话发出去。所有失败只记日志。"""
    chat_id = ev["qq"]
    try:
        if not bot_chat.mark_seen(ev.get("message_id")):
            _STATS["ignored"] += 1
            return
        try:
            bus.publish("bot.message", chat=ev["chat"], msg_kind="telegram",
                        qq=chat_id, chars=len(ev.get("text") or ""))
        except Exception:  # noqa: BLE001
            log.warning("bot.message 落库失败（telegram 消息照常处理）", exc_info=True)
        said = handle(ev)
        if not said:
            _STATS["ignored"] += 1
            return
        text = bot_segments.strip(said)
        pieces = bot_chat.split(text) or [text]
        for idx, piece in enumerate(pieces):
            if idx:
                time.sleep(0.5)
            send(chat_id, piece)
        _STATS["handled"] += 1
        try:
            bus.publish("bot.reply", chat=ev["chat"], chars=len(text), pieces=len(pieces))
        except Exception:  # noqa: BLE001
            log.warning("bot.reply 落库失败（回消息照常）", exc_info=True)
    except Exception as exc:  # noqa: BLE001 —— 一条消息失败不能结束整个 worker
        _STATS["failed"] += 1
        log.warning("telegram 这条没处理成：%s: %s", type(exc).__name__, exc)


def _poll_loop(stop: threading.Event, box: queue.Queue) -> None:
    """长轮询 `getUpdates`。offset 从 0 起；处理完才前移，崩溃时那条会重来。"""
    offset = 0
    backoff = 1.0
    while not stop.is_set():
        try:
            result = _call("getUpdates", {
                "offset": offset, "timeout": POLL_SECONDS,
                "allowed_updates": ["message"],
            }, timeout=POLL_SECONDS + 10)
            backoff = 1.0
            _STATS["last_ok"] = time.time()
            for update in result or []:
                offset = max(offset, int(update.get("update_id") or 0) + 1)
                _STATS["updates"] += 1
                ev = normalise(update)
                if ev is None:
                    continue
                if not allowed(ev["qq"]):
                    log.info("telegram 有人说话但不在名单里：%s", ev["qq"])
                    _STATS["ignored"] += 1
                    continue
                box.put(ev)
        except Exception as exc:  # noqa: BLE001 —— 网络/401 都不该让线程死掉
            log.warning("telegram 拉取失败（%.0f 秒后重试）：%s: %s",
                        backoff, type(exc).__name__, exc)
            stop.wait(backoff)
            backoff = min(BACKOFF_MAX, backoff * 2)


def _worker(stop: threading.Event, box: queue.Queue) -> None:
    while not stop.is_set():
        try:
            ev = box.get(timeout=1.0)
        except queue.Empty:
            continue
        try:
            _deliver(ev)
        finally:
            box.task_done()


def start() -> threading.Event | None:
    """起两个线程（幂等）。返回 stop 事件；没配 token 或显式关掉时返回 None。"""
    global _STOP
    if _STOP is not None:
        return _STOP
    if not enabled():
        return None
    stop = threading.Event()
    box: queue.Queue = queue.Queue(maxsize=100)
    for target, name in ((_poll_loop, "telegram-poll"), (_worker, "telegram-worker")):
        thread = threading.Thread(target=target, args=(stop, box), name=name, daemon=True)
        thread.start()
        _THREADS.append(thread)
    _STOP = stop
    log.info("Telegram 入口起来了（白名单 %s 人）",
             len(_ids(os.environ.get("BOT_TELEGRAM_ALLOWED") or "")) + (1 if owner() else 0))
    return stop


def stop() -> None:
    global _STOP
    if _STOP is None:
        return
    _STOP.set()
    _STOP = None


def state() -> dict:
    """给 `/health` 用：不探网，只报「该开的开了没、最近一次拉取什么时候」。"""
    if not ready():
        return {"ok": True, "detail": "没配 TELEGRAM_BOT_TOKEN，这条路不启动"}
    if not enabled():
        return {"ok": True, "detail": "BOT_TELEGRAM=0，配了 token 也没启动"}
    if _STOP is None:
        return {"ok": False, "detail": "配了 token 但线程没起来"}
    last = _STATS["last_ok"]
    if not last:
        return {"ok": True, "detail": "刚启动，还没拉过"}
    return {"ok": True, "detail": "最近一次拉取 %.0f 秒前；收到 %d 条、答了 %d 条、忽略 %d 条、失败 %d 条" % (
        time.time() - last, _STATS["updates"], _STATS["handled"],
        _STATS["ignored"], _STATS["failed"])}
