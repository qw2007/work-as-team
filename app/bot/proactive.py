"""主动说话：只在真有内容时说，一天说得完，夜里闭嘴。

两类来源，**共用同一套闸**（每天条数、免打扰时段、`/mute`）：
- 任务落地：`task_source.recent()`（`/v1/tasks`，`BOT_DATA_SOURCE=db` 时可退直读库）里
  刚变成 done/failed 的那些；
- 到点的承诺：`brain` 那本 `memory/promises.jsonl` 里 `due_at` 过了的（`GET /promises?due=1`），
  兑现完 `POST /promise-done` 标记——追问也只问一次。

**为什么兑现必须在 app**：插件只在一次 `/ask` 里活着，没有时钟；账本本身在 brain。
**为什么到点作废不算「他没回答」**：判断「用户这句算不算回答」是语义判断，必错，所以只认
`ttl_h` 超时与 `done` 标记（见 `docs/bot-backlog.md` 第 14 条）。

纪律（阈值都在人格包 `persona/pack.json` 的 `proactive` 段，`BOT_PROACTIVE_DAILY` 显式设了就压过它）：
- 一天最多几条（`perDay`，默认 10）；0 = 关掉；
- 免打扰时段（`quietStart`/`quietEnd`，默认 22:00–08:00，北京时间，允许跨零点）；
- 一条只为一件事：消息由大脑润色，但只许一句话，不许「顺便汇报一堆数字」；
- `/mute` 之后一直闭嘴，直到 `/unmute`（复用二级口令那套解锁）。

闸坏了（Redis 连不上）**放行**：宁可多发一条，也别让人永远收不到「任务跑完了」。
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone

from .. import db
from . import bot_chat, bot_onebot, bot_segments, brain, task_source, whitelist

log = logging.getLogger("wat.proactive")

MUTE_KEY = "wat:bot:mute"
SEEN_TASK_KEY = "wat:bot:seen:task"
COUNT_KEY = "wat:bot:proactive:"
DEFAULT_DAILY = 10
TERMINAL = ("done", "failed")

# 北京时间：宿主与数据库都是 UTC，主动说话用的是「人几点睡觉」，不能跟着容器走。
CST = timezone(timedelta(hours=8))


def daily_limit() -> int:
    env = (os.environ.get("BOT_PROACTIVE_DAILY") or "").strip()
    if env:
        try:
            return max(0, int(env))
        except ValueError:
            pass
    try:
        return max(0, int(_pack().get("perDay", DEFAULT_DAILY)))
    except (TypeError, ValueError):
        return DEFAULT_DAILY


# 人格包里的主动开口数值（`persona/pack.json` 的 proactive 段）。缓存 5 分钟：
# 一天最多几条、哪几个小时闭嘴是「她多黏人」，不属于运维，所以不进 env 默认值。
#
# 过期判据里的「上次取的时间」初值必须是 `-inf`，不能是 0：`time.monotonic()` 的零点
# 是「机器开机」，刚重启的机器上它可能比 300 还小，`now - 0.0 > 300` 就成了假，
# 于是永远不刷新、一直读到空包（2026-10-31 在刚换 IP 重启过的 VPS 上真踩过：
# 冒烟 5 条红，`daily_limit()` 回 10 而不是包里的 6，机器开机满 5 分钟后自己变绿）。
_PACK_TTL = 300
_PACK = {"at": float("-inf"), "value": {}}


def _pack() -> dict:
    now = time.monotonic()
    if now - _PACK["at"] > _PACK_TTL:
        _PACK["at"] = now
        _PACK["value"] = (brain.persona() or {}).get("proactive") or {}
    return _PACK["value"]


def muted() -> bool:
    client = bot_chat._client()
    if client is None:
        return False
    try:
        return str(client.get(MUTE_KEY) or "") == "1"
    except Exception as exc:  # noqa: BLE001
        log.warning("读静音开关失败，按「没静音」处理：%s: %s", type(exc).__name__, exc)
        return False


def set_muted(on: bool) -> bool:
    """改静音开关；返回**改成功了没有**（不是「现在静音吗」——那两个答案在失败时不同）。

    Redis 连不上就返回 False，让命令回一句「没关上」，别假装关上了。
    """
    client = bot_chat._client()
    if client is None:
        return False
    try:
        if on:
            client.set(MUTE_KEY, "1")
        else:
            client.delete(MUTE_KEY)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("写静音开关失败：%s: %s", type(exc).__name__, exc)
        return False


def quiet(now: datetime | None = None) -> bool:
    """免打扰时段（默认 22:00–08:00，北京时间），数值来自人格包，允许跨零点。"""
    pack = _pack()
    try:
        start = int(pack.get("quietStart", 22))
        end = int(pack.get("quietEnd", 8))
    except (TypeError, ValueError):
        start, end = 22, 8
    hour = (now or datetime.now(CST)).astimezone(CST).hour
    if start > end:  # 跨零点，例如 22 → 8
        return hour >= start or hour < end
    if start == end:  # 首尾相同等于整天不说话；那种情况该把 perDay 设 0，这里按「不闭嘴」处理
        return False
    return start <= hour < end


def _count_key(now: datetime | None = None) -> str:
    day = (now or datetime.now(CST)).astimezone(CST).strftime("%Y-%m-%d")
    return COUNT_KEY + day


def said_today(now: datetime | None = None) -> int:
    client = bot_chat._client()
    if client is None:
        return 0
    try:
        return int(client.get(_count_key(now)) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _bump(now: datetime | None = None) -> None:
    client = bot_chat._client()
    if client is None:
        return
    try:
        key = _count_key(now)
        client.incr(key)
        client.expire(key, 2 * 24 * 3600)
    except Exception as exc:  # noqa: BLE001
        log.warning("记主动消息条数失败：%s: %s", type(exc).__name__, exc)


def blocked(now: datetime | None = None) -> str:
    """能不能说；不能说就返回一句原因（写进日志，不发给用户）。"""
    if muted():
        return "静音中（/unmute 打开）"
    if quiet(now):
        return "免打扰时段不说"
    limit = daily_limit()
    if limit <= 0:
        return "主动说话关着（perDay=0）"
    if said_today(now) >= limit:
        return f"今天说了 {said_today(now)} 条，到上限 {limit}"
    return ""


def owner() -> str:
    """主动开口找的第一个人：白名单里**第一个**号（库优先、env 兜底）。"""
    qqs = whitelist.qqs()
    return qqs[0] if qqs else ""


def _fallback(kind: str, task: dict) -> str:
    """大脑没答上来时发的那句：只陈述事实，不装成聊天。"""
    return f"任务 #{task.get('id')} {task.get('title') or ''} 跑完了（{task.get('status')}）。".strip()


def _prompt(kind: str, task: dict) -> str:
    return (
        "（这不是对方发来的消息，是系统事件；别回答它，直接说你要告诉他的那句。）\n"
        f"事件：任务 #{task.get('id')}「{task.get('title') or ''}」{kind} 了，"
        f"用时 {task.get('updated_at') or '—'}，花了 ${float(task.get('spent_usd') or 0):.4f}。\n"
        "用一句话告诉他，像朋友顺口说一声那样；不要列数字清单，不要「首先其次」，"
        "不超过两句。不想说就只回一个「。」。"
    )


def announce(kind: str, task: dict) -> dict:
    """说一句。返回 {sent, detail}，detail 是没说的原因或用了哪条路。"""
    who = owner()
    if not who:
        return {"sent": False, "detail": "没配 BOT_ALLOWED_QQ"}
    why = blocked()
    if why:
        return {"sent": False, "detail": why}

    text = ""
    via = "brain"
    if brain.ready():
        try:
            out = brain.ask(f"proactive:{who}", _prompt(kind, task))
            # 主动说话只发文字：媒体标记在这里一律剥掉（一条任务通报配张图没道理）。
            text = bot_segments.strip(out.get("reply") or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("润色没成功，退回原话：%s: %s", type(exc).__name__, exc)
    if not text or text == "。":
        via = "plain" if not text else "brain-mute"
    if not text:
        text = _fallback(kind, task)
    if text == "。":
        return {"sent": False, "detail": "大脑觉得没什么好说的"}

    try:
        bot_onebot.send(
            os.environ.get("NAPCAT_API_URL", ""),
            os.environ.get("NAPCAT_TOKEN", ""),
            {"kind": "private", "qq": who, "group": ""},
            text[: bot_onebot.TEXT_LIMIT] if hasattr(bot_onebot, "TEXT_LIMIT") else text,
        )
    except Exception as exc:  # noqa: BLE001
        return {"sent": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"}

    _bump()
    return {"sent": True, "detail": via, "text": text}


# ---- 到点的承诺与追问（账本在 brain 的 `memory/promises.jsonl`） -------------

PROMISE_CLAIM = "wat:bot:promise:"
PROMISE_PER_TICK = 2


def _ev(chat: str) -> dict:
    """账本里的 chat 换成发送目标。插件已剥掉 `private:`/`proactive:` 前缀，群是 `group:<gid>`。"""
    raw = (chat or "").strip()
    if raw.startswith("group:"):
        return {"kind": "group", "qq": "", "group": raw[len("group:") :]}
    return {"kind": "private", "qq": raw, "group": ""}


def _claim(pid: str) -> bool:
    """发之前占座：占不到说明刚发过。进程在「发出去」与「标记 done」之间挂掉也不会重发。"""
    client = bot_chat._client()
    if client is None:
        return True
    try:
        return bool(client.set(PROMISE_CLAIM + pid, "1", nx=True, ex=600))
    except Exception:  # noqa: BLE001
        return True


def _release(pid: str) -> None:
    client = bot_chat._client()
    if client is None:
        return
    try:
        client.delete(PROMISE_CLAIM + pid)
    except Exception:  # noqa: BLE001
        pass


def _promise_prompt(row: dict) -> str:
    what = (
        "这是个**追问**：你之前说要问他这件事，现在该问了。"
        if row.get("kind") == "followup"
        else "这是个**承诺**：你之前答应过给他一个结果，现在到点了。"
    )
    return (
        "（这不是对方发来的消息，是系统事件；别回答它，直接说你要发给他的那句。）\n"
        f"{what}\n那件事：{str(row.get('matter') or '')[:200]}\n"
        "用一两句话直接说；事实拿不准就说「我还没查到」，不要编。不想说就只回一个「。」。"
    )


def speak_promise(row: dict) -> dict:
    """兑现一条：到点说一句，然后标记 done。返回 {sent, detail, text}。"""
    pid = str(row.get("id") or "").strip()
    chat = str(row.get("chat") or "").strip()
    if not pid or not chat:
        return {"sent": False, "detail": "这条没有 id 或 chat"}
    why = blocked()
    if why:
        return {"sent": False, "detail": why}
    if not _claim(pid):
        return {"sent": False, "detail": "这条刚发过"}

    text = ""
    via = "plain"
    if brain.ready():
        try:
            out = brain.ask(f"proactive:{chat}", _promise_prompt(row))
            text = bot_segments.strip(out.get("reply") or "")
            via = "brain"
        except Exception as exc:  # noqa: BLE001
            log.warning("承诺没润色出来，退回原话：%s: %s", type(exc).__name__, exc)
    if text == "。":
        # 她觉得没什么好说的：也算处理过，别下一轮再问一遍。
        brain.promise_done(pid)
        return {"sent": False, "detail": "大脑觉得没什么好说的"}
    if not text:
        via = "plain"
        text = f"你让我留意的这件事——{str(row.get('matter') or '')[:200]}"

    ev = _ev(chat)
    try:
        bot_onebot.send(
            os.environ.get("NAPCAT_API_URL", ""),
            os.environ.get("NAPCAT_TOKEN", ""),
            ev,
            text[: bot_onebot.TEXT_LIMIT] if hasattr(bot_onebot, "TEXT_LIMIT") else text,
        )
    except Exception as exc:  # noqa: BLE001
        _release(pid)  # 没发出去就放掉座位，下一轮还能重试
        return {"sent": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"}

    _bump()
    brain.promise_done(pid)  # 兑现；追问也 done —— 只问一次
    return {"sent": True, "detail": via, "text": text}


def _mark(key: str, value: int) -> None:
    client = bot_chat._client()
    if client is None:
        return
    try:
        client.set(key, int(value))
    except Exception:  # noqa: BLE001
        pass


def _last(key: str) -> int:
    client = bot_chat._client()
    if client is None:
        return -1
    try:
        raw = client.get(key)
        return int(raw) if raw is not None else -1
    except Exception:  # noqa: BLE001
        return -1


def tasks_enabled() -> bool:
    """「任务跑完了」要不要主动说。**默认关**（2026-11-03 用户定的）。

    理由：任务号/状态/花了多少钱都是系统信息，而她被要求「不主动推系统相关的」。
    想看就 `/status`、`/tasks` 或面板。留空 / 0 / false / off 都算关，只有显式写开才算开——
    与 `_on()`（main.py）同一个方向：能力由人打开，不由「配了别的变量」顺带打开。
    """
    raw = (os.environ.get("BOT_PROACTIVE_TASKS") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def tick() -> dict:
    """扫一遍最近的任务，把「刚落地的、还没说过的」说出去。监控线程每轮调一次。"""
    try:
        tasks = task_source.recent(limit=10)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}

    last = _last(SEEN_TASK_KEY)
    if last < 0:
        # 第一次跑：只记水位，不补发历史。刚上线就给一串「任务 xx 跑完了」最像事故。
        newest = max((int(t["id"]) for t in tasks), default=0)
        _mark(SEEN_TASK_KEY, newest)
        return {"ok": True, "seeded": newest, "sent": 0}

    fresh = sorted(
        (t for t in tasks if int(t["id"]) > last and t.get("status") in TERMINAL),
        key=lambda t: int(t["id"]),
    )
    spoken = 0
    detail = ""
    if tasks_enabled():
        for task in fresh:
            got = announce("跑完" if task.get("status") == "done" else "失败", task)
            _mark(SEEN_TASK_KEY, int(task["id"]))
            detail = got.get("detail", "")
            if got.get("sent"):
                spoken += 1
    elif fresh:
        # 关着的时候**也要推进水位**：否则哪天打开，会把关闭期间积压的一串任务
        # 一口气全补发出来——那正是「她突然刷屏」的经典成因。
        for task in fresh:
            _mark(SEEN_TASK_KEY, int(task["id"]))
        detail = f"任务推送关着（BOT_PROACTIVE_TASKS），只推进水位到 #{fresh[-1].get('id')}"

    # 第二档来源：到点的承诺与追问。共用同一套闸（条数/免打扰/静音），不另开限流。
    due_rows = brain.promises()
    promised = 0
    for row in due_rows[:PROMISE_PER_TICK]:
        got = speak_promise(row)
        if got.get("sent"):
            promised += 1
            continue
        detail = got.get("detail", detail)
        break  # 静音 / 免打扰 / 到上限：这一轮一条都别再说

    return {
        "ok": True,
        "seen": len(fresh),
        "sent": spoken,
        "detail": detail,
        "promises": len(due_rows),
        "promised": promised,
    }


__all__ = [
    "announce",
    "blocked",
    "daily_limit",
    "muted",
    "quiet",
    "said_today",
    "tasks_enabled",
    "set_muted",
    "speak_promise",
    "tick",
]
