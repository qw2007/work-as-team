"""OneBot 11 适配层（M2 的最小骨架）。

为什么是 HTTP 而不是反向 WebSocket：NapCat 两种都支持，而 HTTP 上报 ＋ HTTP API
在这一侧就是「收一个 JSON、回一个 JSON」，标准库 `urllib` 够了——不必为了接一个
单账号 bot 引入 websocket 客户端，也别把它塞进 app 的依赖里。

分层刻意分开：

* `parse_event` / `parse_command` / `allowed` 是**纯函数**，冒烟测试直接喂假事件；
* `answer` 只依赖一个 `api` 对象（有 `get(path)` / `post(path, body)`），
  所以测试里可以注入假的记录器，不需要真的起 HTTP；
* 真正的网络调用在 `HttpApi` 与 `send`，只有 `main.py` 的端点用它。

白名单只做一件事：**只认一个人**。私聊必须来自 `BOT_ALLOWED_QQ`；群聊还要求
群里 @ 了机器人（否则每条群消息都会触发一轮模型调用，那是拿钱当心跳）。
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request

from . import api_client

log = logging.getLogger("uvicorn.error")

HELP = (
    "可用命令：\n"
    "/status 系统状态\n"
    "/tasks 最近的队列\n"
    "/task <id> 单任务详情\n"
    "/new <标题> 建一个任务（/new kaggle <标题> 指定模板）\n"
    "/logs <id> 这个任务最后几条线\n"
    "/cost 今天花了多少\n"
    "/backup 最近的备份\n"
    "/approve <id|短码> [理由] 批准（引用那条提醒直接回「批准」也行）\n"
    "/reject <id|短码> [理由] 驳回\n"
    "/kill <id> [理由] 急停一个任务\n"
    "/resume <id> 撤销指向该任务的急停\n"
    "/schedules 日程列表\n"
    "/mute 别再主动说话（/unmute 恢复）\n"
    "/reset 忘掉之前的对话\n"
    "/群图 [开|关] [群号] 这个群能不能收到她发的图（要管理员口令）\n"
    "/群语音 [开|关] [群号] 同上，语音另算每天 N 条\n"
    "/群设置 [群号] 看这个群现在怎么配的\n"
    "/授权群 <群号> 私聊要一个短码，拿去群里发「授权 <码>」\n"
    "/白名单 看谁能跟她说话（/白名单 加 qq <号>｜加 群 <群号>｜删 ...）\n"
    "\n"
    "不带 / 直接说话就是聊天。"
)

MEDIA_HINT = (
    "我只会看文字和图片：语音、文件、表情都不认（也下载不了）。\n"
    "要看系统状态发 /help；想聊天就直接打字。"
)

# 会改系统状态的命令。两处都用它：群分权（M3.10）拦它们，写命令去重（M3.9）
# 也只拦它们。放在这里而不是各写一份，是因为「哪几条算写」正是两份清单会漂移的地方。
#
# `new` 从 B1 起在这里：建任务会花钱、会占队列，它比「批准」更需要人先解锁。
# `groupimage` / `groupvoice` / `grant` 从群设置这一期起在这里：改的是「她能在哪个群
# 说话、说成什么样」，被人乱改等于替别人换嗓子。
# `whitelist` 从白名单可编辑起在这里：它改的是「谁可以跟她说话」这道最外层的闸。
WRITE_COMMANDS = frozenset({"approve", "reject", "kill", "resume", "mute", "unmute", "new",
                            "groupimage", "groupvoice", "grant", "whitelist"})

# 「任务 411 怎么样了」这类话是在问，不是在下命令（B3）。带这些词又带后续内容时
# 走聊天线；光发「任务」「队列」仍然是命令——两种用法都保留了。
_ASKABLE = frozenset({"tasks"})

READONLY_HINT = "这个群只能看，不能批也不能停。要动手请私聊我。"

# 被戳一下时回什么（M3.17）。**不走模型**：戳一下立刻要有个反应，等两秒才有回话
# 就不像人。挑一句按时间轮换，免得每次都「嗯？」。
# 注意：这几句**不含表情标记**——被戳是真事，配表情反而轻浮。
POKE_REPLIES = (
    "嗯？",
    "在的在的。",
    "别戳啦。",
    "有事说事。",
    "戳我干嘛。",
)


ALIASES = {
    "状态": "status", "status": "status",
    "任务": "tasks", "tasks": "tasks", "队列": "tasks",
    "task": "task", "详情": "task",
    "日志": "logs", "记录": "logs", "logs": "logs", "log": "logs",
    "花费": "cost", "费用": "cost", "成本": "cost", "cost": "cost",
    "备份": "backup", "backup": "backup",
    "批准": "approve", "approve": "approve", "同意": "approve",
    "驳回": "reject", "reject": "reject", "拒绝": "reject",
    "新建": "new", "new": "new",
    "急停": "kill", "kill": "kill", "停": "kill",
    "恢复": "resume", "resume": "resume",
    "日程": "schedules", "schedules": "schedules", "schedule": "schedules",
    "静音": "mute", "mute": "mute", "别说话": "mute",
    "取消静音": "unmute", "unmute": "unmute", "解除静音": "unmute",
    "reset": "reset", "清空对话": "reset", "重置对话": "reset",
    "群图": "groupimage", "groupimage": "groupimage", "群图片": "groupimage",
    "群语音": "groupvoice", "groupvoice": "groupvoice", "群声音": "groupvoice",
    "群设置": "groupset", "groupset": "groupset",
    "授权群": "grant", "grant": "grant", "群授权": "grant",
    "白名单": "whitelist", "whitelist": "whitelist",
    "help": "help", "帮助": "help",
}



def parse_event(event: dict) -> dict | None:
    """NapCat 的事件 → 内部结构；不认识的直接返回 None（心跳等丢掉）。

    M3.17 起除了 `message` 还认 `notice` 里的 `poke`（有人戳我）。戳一戳不是消息、
    没有文本，但它是**人对 bot 的动作**，不理就等于「叫你没反应」。其余 notice
    （入群、撤回、好友申请…）仍然丢掉：那些该由运维看日志，不该 bot 插嘴。
    """
    if not isinstance(event, dict):
        return None
    if event.get("post_type") == "notice":
        # 真机形状（2026-10-28 从 `/app/napcat/napcat.mjs` 里读到的类定义）：
        #   class PokeNotice extends NoticeBase { notice_type = "notify"; sub_type = "poke"; }
        # 也就是说 `notice_type` 是 "notify" 而不是 "poke"；只认 "poke" 会一条都接不到。
        # 两种拼法都收（有的实现拼 "poke"），其余 notice 照旧丢掉。
        notice = str(event.get("notice_type") or "")
        sub = str(event.get("sub_type") or "")
        if notice != "poke" and not (notice == "notify" and sub == "poke"):
            return None
        # NapCat 的戳一戳带 target_id：戳的是别人（不是 bot）时不该插话。
        target = event.get("target_id")
        me = event.get("self_id")
        if target is not None and me is not None and str(target) != str(me):
            return None
        group = str(event.get("group_id") or "")
        return {
            "kind": "group" if group else "private",
            "qq": str(event.get("user_id") or ""),
            "group": group,
            "text": "",
            "at_bot": False,
            "media": False,
            "images": [],
            "message_id": None,
            "poke": True,
            "sender_name": _sender_name(event),
        }
    if event.get("post_type") != "message":
        return None
    kind = event.get("message_type")
    if kind not in ("private", "group"):
        return None
    message = event.get("message")
    text, at_bot = _text_of(message, event.get("self_id"))
    return {
        "kind": kind,
        "qq": str(event.get("user_id") or ""),
        "group": str(event.get("group_id") or "") if kind == "group" else "",
        "text": text.strip(),
        "at_bot": at_bot,
        "media": _has_media(message),
        "images": _images(message),
        "files": _files(message),
        "records": _records(message),
        "quotes": _quotes(message),
        "message_id": event.get("message_id"),
        # 群聊里拼给模型看的署名（`老张(100000000): 内容`）。身份仍然只有 qq。
        "sender_name": _sender_name(event),
    }


def poke_reply(seconds: float | None = None) -> str:
    """被戳一下回哪句：按分钟轮换，不随机（随机在测试里没法断言）。"""
    if seconds is None:
        seconds = _now_seconds()
    return POKE_REPLIES[int(seconds // 60) % len(POKE_REPLIES)]


def _now_seconds() -> float:
    import time

    return time.time()


def _images(message) -> list[dict]:
    """把消息里的 `image` 段挑出来（M3.13）。

    只取两个字段：`file`（NapCat 给的文件名，扩展名就藏在这里）和 `url`（CDN 直链）。
    真正取图的事在 `app/bot_media.py`，这里保持纯函数——冒烟才能不联网地测它。
    """
    if not isinstance(message, list):
        return []
    found = []
    for seg in message:
        if not isinstance(seg, dict) or seg.get("type") != "image":
            continue
        data = seg.get("data") or {}
        if isinstance(data, dict):
            found.append({"file": str(data.get("file") or ""),
                          "url": str(data.get("url") or "")})
    return found


def _records(message) -> list[dict]:
    """把消息里的 `record` 段挑出来（M3.20 语音）。

    NapCat 的语音段形如 `{"type": "record", "data": {"file": "xxx.amr",
    "file_size": "1234", "duration": 3}}`——**没有 url**，要拿 `file` 去问
    `get_record`（它会转出 wav 给一个 http 地址，那一步在 `app/bot_media.py`）。
    这里保持纯函数，冒烟才能不联网地测。
    """
    if not isinstance(message, list):
        return []
    found = []
    for seg in message:
        if not isinstance(seg, dict) or seg.get("type") != "record":
            continue
        data = seg.get("data") or {}
        if isinstance(data, dict):
            found.append({
                "file": str(data.get("file") or ""),
                "file_id": str(data.get("file_id") or ""),
                "path": str(data.get("path") or ""),
                "size": str(data.get("file_size") or ""),
                "duration": data.get("duration"),
                "url": str(data.get("url") or ""),
            })
    return found


def _files(message) -> list[dict]:
    """把消息里的 `file` 段挑出来（M3.19）。

    私聊/群文件的段长这样：`{"type": "file", "data": {"file": "报告.docx",
    "file_id": "...", "file_size": "..."}}`。**通常没有 url**，要拿 `file_id`
    去问 NapCat 的 `get_private_file_url` / `get_group_file_url`（那一步在
    `app/bot_media.py`，这里保持纯函数，冒烟才能不联网地测）。
    """
    if not isinstance(message, list):
        return []
    found = []
    for seg in message:
        if not isinstance(seg, dict) or seg.get("type") != "file":
            continue
        data = seg.get("data") or {}
        if isinstance(data, dict):
            found.append({
                "file": str(data.get("file") or ""),
                "file_id": str(data.get("file_id") or ""),
                "size": str(data.get("file_size") or ""),
                "url": str(data.get("url") or ""),
            })
    return found


def _quotes(message) -> list[str]:
    """把消息里的 `reply` 段挑出来（M3.22 引用）。

    对方「引用一条消息再说话」时，OneBot 会在消息数组里放
    `{"type": "reply", "data": {"id": "<message_id>"}}`——**只有 id，没有内容**。
    内容要拿 id 去问 NapCat 的 `get_msg`（那一步在 `app/bot_media.py`，这里保持纯函数）。
    """
    if not isinstance(message, list):
        return []
    found = []
    for seg in message:
        if not isinstance(seg, dict) or seg.get("type") != "reply":
            continue
        data = seg.get("data") or {}
        if isinstance(data, dict):
            ident = str(data.get("id") or data.get("message_id") or "").strip()
            if ident:
                found.append(ident)
    return found


def _has_media(message) -> bool:
    """这条消息里有没有文字之外的东西（图片、语音、文件、表情、转发…）。

    只用来决定「要不要回一句我只会看文字」——**不解析内容**，也不下载。
    `at` 不算：群里 @ 一下不算发了图。注意带图带字的情况 `text` 非空，
    这时走聊天，模型看不到图也答不上，只能靠人格里那句「只处理文字」兜住。
    """
    if not isinstance(message, list):
        return False
    ignored = {"text", "at", "reply"}
    return any(isinstance(seg, dict) and seg.get("type") not in ignored for seg in message)


def _sender_name(event: dict) -> str:
    """群名片优先，其次昵称。只用来拼署名，**身份永远是 qq**。

    群名片今天叫老张、明天叫张哥，拿它当身份就会在记忆里造出两个陌生人。
    """
    sender = event.get("sender") or {}
    for key in ("card", "nickname"):
        name = str(sender.get(key) or "").strip()
        if name:
            return name[:32]
    return ""


def _text_of(message, self_id) -> tuple[str, bool]:
    if isinstance(message, str):
        return message, True  # 纯文本（私聊/已过滤）不当群 @ 判据，交由白名单决定
    if not isinstance(message, list):
        return "", False
    text, at_bot = [], False
    for seg in message:
        if not isinstance(seg, dict):
            continue
        if seg.get("type") == "text":
            text.append(str((seg.get("data") or {}).get("text") or ""))
        elif seg.get("type") == "at" and str((seg.get("data") or {}).get("qq")) == str(self_id):
            at_bot = True
    return "".join(text), at_bot


def _numbers(raw: str) -> set[str]:
    return {x.strip() for x in (raw or "").split(",") if x.strip()}


def allowed_private(ev: dict, allowed_qq: str) -> bool:
    """私聊白名单：只认人。

    **留空就是谁都不认**——空字符串不能理解成「不限」，否则一次漏配 .env
    就等于把这个号交给任何能给它发消息的人。
    """
    return bool(ev.get("qq")) and ev.get("qq") in _numbers(allowed_qq)


def allowed_group(ev: dict, allowed_groups: str) -> bool:
    """群聊白名单：只认群，**不看是谁说的、也不要求 @**。

    群里说话的人成千上万，按人卡等于「只有你一个人能 @ 她」，那不是群聊。
    但因此群白名单**必须留空即全关**：不配 `BOT_ALLOWED_GROUPS` 就是哪个群都不理，
    否则「她被人拉进任意一个群、有人说句话就跟人聊起来」是默认行为。

    这里只管「这个群允许被听见」；**投不投**由 `app/group_gate.py` 判（@ 了、引用了、
    叫了她的名字、或者她刚被叫过还醒着）。把 @ 拦在这一层会让那些判据永远收不到消息——
    2026-10-31 就是这么发现的：gate 写好了，但没 @ 的消息在 `allowed()` 就被挡掉了。
    """
    group = ev.get("group")
    return bool(group) and group in _numbers(allowed_groups)


def allowed(ev: dict, allowed_qq: str, allowed_groups: str) -> bool:
    """私聊看人、群聊看群（2026-10-31 拆两套，原来群聊还要同时满足「来人是白名单那个人」）。"""
    if ev.get("kind") == "group":
        return allowed_group(ev, allowed_groups)
    return allowed_private(ev, allowed_qq)


def can_operate(kind: str, group: str, operator_groups: str) -> bool:
    """这个群能不能执行写命令（批准/驳回/急停/恢复）。

    私聊永远能——白名单已经把人卡住了，一个号就是一个人。群里要显式授权：
    `BOT_OPERATOR_GROUPS` **留空 = 沿用老行为**（白名单里的群都能操作），填了 =
    只有这几个群能写，其余白名单群降级只看。留空不能变成「谁都不能写」，
    否则升级到这一版会让人在群里发急停却毫无反应，而那种沉默会被当成 bot 挂了。
    """
    if kind != "group":
        return True
    listed = {x.strip() for x in operator_groups.split(",") if x.strip()}
    return not listed or group in listed


def parse_command(text: str) -> tuple[str, list[str]]:
    """`/status`、`批准 70 理由` 之类 → (命令, 参数)。不认识的返回 ("help", [])。"""
    body = text.strip().lstrip("/／").strip()
    if not body:
        return "help", []
    head, _, rest = body.partition(" ")
    cmd = ALIASES.get(head.lower(), "")
    if not cmd:
        return "help", []
    return cmd, [x for x in rest.split() if x]


def is_command(text: str) -> bool:
    """这句话算「命令」还是「聊天」（M3.6 的分流闸门）。

    命令 = `/` 或 `／` 开头，**或**第一个词正好是别名——中文别名（「批准 70」）历史上
    就不带斜杠，不能因为加了聊天就把它们废掉。其余一律当聊天。

    留下的歧义：单独发「状态」是命令（老用法），说「状态如何」是聊天。宁可这样，
    也不要为了好心里舒服去猜意图——猜错的代价是把一条命令变成一次模型调用。

    一个例外（B3）：`任务` / `队列` 后面**还有别的话**时算聊天——「任务 411 怎么样了」
    是在问，不是要那张列表。光发「任务」仍然是命令。任务号随时能用 `/task 411` 查，
    而误判成命令的代价是她没法用一句话回答「怎么样了」。
    """
    body = (text or "").strip()
    if not body:
        return False
    if body[0] in "/／":
        return True
    head, _, tail = body.partition(" ")
    cmd = ALIASES.get(head.lower())
    if cmd is None:
        return False
    if cmd in _ASKABLE and tail.strip():
        return False
    return True


def _money(value) -> str:
    return f"${value:.4f}" if isinstance(value, (int, float)) else "—"


_KIND_NAMES = {"private": "私聊", "group": "群聊", "proactive": "主动开口"}


def _tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _by_kind_lines(today: dict) -> list[str]:
    """把 brain 的 `/timing` 汇成一句人话：今天各档说了几句、烧了多少 token。

    钱与 token 分开报：钱是网关账本（含流水线任务），token 只统计大脑这一路，
    口径不同就不能并成一个数，否则「今天 $0.01」会看起来像这几十个 token 的价钱。
    """
    if not isinstance(today, dict) or not today.get("ok") or not today.get("n"):
        return ["按档（今天）：还没有记录"]
    parts = []
    for kind, row in (today.get("by_kind") or {}).items():
        if not isinstance(row, dict):
            continue
        ms = row.get("p50_ms")
        slow = f"，中位 {ms / 1000:.1f} 秒" if isinstance(ms, (int, float)) and ms else ""
        parts.append(
            f"{_KIND_NAMES.get(kind, kind)} {int(row.get('n') or 0)} 句 "
            f"{_tokens(int(row.get('in') or 0))} 输入 / "
            f"{_tokens(int(row.get('out') or 0))} 输出{slow}")
    return ["按档（今天）：" + " · ".join(parts)] if parts else ["按档（今天）：还没有记录"]


def _when(stamp) -> str:
    """`2026-10-25T21:04:27` → `10-25 21:04`。QQ 里没有地方放完整时间戳。"""
    text = str(stamp or "")
    return f"{text[5:10]} {text[11:16]}" if len(text) >= 16 else text or "—"


def _brief(payload, limit: int = 70) -> str:
    """事件 payload 摘一句人话。找不到 message/detail 就把 JSON 截断。"""
    if isinstance(payload, dict):
        for key in ("message", "detail", "note", "reason", "stage"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:limit]
        text = json.dumps(payload, ensure_ascii=False)
    else:
        text = str(payload or "")
    return text[:limit]


def _code(task_id, waiting: str) -> str:
    """审批短码（定义在 `tasks_entry`，这里只转发，免得两处各算一遍）。"""
    from .tasks_entry import approval_code  # 局部导入：模块级会成环

    return approval_code(task_id, waiting)


def _awaiting() -> list[dict]:
    """在等人做决定的任务。

    数据来源按 `BOT_DATA_SOURCE` 选：`db`（现状）、`v1`（只走 `/v1/approvals`）、
    `auto`（先 `/v1`，失败退回本地读并记一条 warning）。

    历史坑：`/api/approvals` 那个端点要登录，bot 手里只有 `X-Bot-Token`，问了就是 401——
    真机表现是「给短码却认不出」，看着像短码算错，其实是列表没拿到。`/v1` 走 `SERVICE_TOKEN`，
    所以这条坑到这一层才算真修掉。
    """
    from .. import db

    source = (os.environ.get("BOT_DATA_SOURCE") or "db").strip().lower()
    if source in ("v1", "auto"):
        try:
            from . import api_client

            rows = api_client.get("/v1/approvals").get("approvals") or []
            # `/v1` 的字段名是 task_id/gate，本地形状是 id/waiting_approval——
            # 按本地形状给出去，调用方（短码、列表）不用知道数据从哪来。
            return [{"id": int(r["task_id"]), "title": r.get("title", ""),
                     "stage": r.get("stage", ""),
                     "waiting_approval": r.get("gate") or "",
                     "updated_at": r.get("asked_at")}
                    for r in rows if r.get("gate")]
        except Exception as exc:  # noqa: BLE001
            if source == "v1":
                log.warning("读 /v1/approvals 失败：%s", exc)
                return []
            log.warning("读 /v1/approvals 失败，退回本地读：%s", exc)
    try:
        return [r for r in db.waiting_tasks() if r.get("waiting_approval")]
    except Exception:  # noqa: BLE001 - 读不到就当没有，回复里会说清楚
        return []


def _pick(api, ev: dict, args: list[str]) -> tuple[int | None, str, str]:
    """把人的一句话变成「要批哪个任务」。

    返回 `(task_id, waiting, 出错说明)`。四种给法按优先级：
    任务号 → 短码 → **引用那条提醒**（引用文本里有 `#123`）→ 只有一个在等就默认它。
    最后那条是刻意的：等审批的通常只有一个，逼人打任务号只会让他去面板点，
    而这一期要的正是「在聊天里就能批」。
    """
    from .tasks_entry import approval_code  # 局部导入：模块级会成环

    rows = _awaiting()
    by_code = {approval_code(r["id"], r.get("waiting_approval") or ""): r for r in rows}

    if args:
        head = args[0].strip().lstrip("#")
        if head.isdigit():
            return int(head), "", ""
        if head.lower() in by_code:
            row = by_code[head.lower()]
            return int(row["id"]), row.get("waiting_approval") or "", ""
        return None, "", f"认不出 {head!r}：给任务号（如 /approve 70）或 4 位短码（如 /approve ab12）。"

    text = str(ev.get("text") or "")
    m = re.search(r"#(\d+)\b", text)
    if m:
        return int(m.group(1)), "", ""
    for qid in (ev.get("quotes") or []):
        if str(qid).strip().isdigit():
            continue
        m = re.search(r"#(\d+)\b", str(qid))
        if m:
            return int(m.group(1)), "", ""
    if len(rows) == 1:
        row = rows[0]
        return int(row["id"]), row.get("waiting_approval") or "", ""
    if not rows:
        return None, "", "现在没有任务在等审批。"
    codes = "、".join(f"#{r['id']}({approval_code(r['id'], r.get('waiting_approval') or '')})" for r in rows[:5])
    return None, "", f"有好几个在等：{codes}。说「批准 <短码>」挑一个。"


_ON_WORDS = frozenset({"开", "打开", "开启", "启用", "on", "true", "1", "yes"})
_OFF_WORDS = frozenset({"关", "关掉", "关闭", "停", "关掉它", "off", "false", "0", "no"})


def _group_target(ev: dict, args: list[str]) -> tuple[int | None, str]:
    """要改哪个群：显式群号优先，其次「就在这个群里说的」。

    群号门槛是 5 位以上：短数字更像是打错的参数，不是群。
    """
    for a in args:
        raw = a.strip().lstrip("#")
        if raw.isdigit() and len(raw) >= 5:
            return int(raw), ""
    if ev.get("kind") == "group" and str(ev.get("group") or "").isdigit():
        return int(ev["group"]), ""
    return None, "要说清是哪个群：在群里直接发，或者带上群号（群图 100000000 开）。"


def _toggle(args: list[str]) -> bool:
    """`群图 关` → False；只写 `群图` → True（「我要开」是最自然的读法）。"""
    for a in args:
        word = a.strip().lower()
        if word in _OFF_WORDS:
            return False
        if word in _ON_WORDS:
            return True
    return True


def _v1_error(exc: Exception) -> str:
    """把主系统的错误翻成一句能直接发给她看的话。

    `api_client.ApiError` 带 `code`（`daily_limit`/`conflict` 之类），
    `RuntimeError` 是网络层——两种都别把 traceback 丢给用户。
    """
    code = getattr(exc, "code", None)
    detail = getattr(exc, "detail", None) or str(exc)
    if code:
        return f"{code}：{detail}"[:200]
    return str(exc)[:200]


def answer(ev: dict, api, *, actor: str) -> str:
    """事件 → 回给 QQ 的文本。`api.get(path)` / `api.post(path, body)` 返回 dict。"""
    if not ev["text"] and ev.get("media"):
        # 进到这里说明消息里只有图/语音/文件/表情，一个字都没有。原样返回 HELP 会被当成
        # 「你没听懂」；更糟的是以前它会被当成聊天（空字符串）去调一次模型——白花钱
        # 还答非所问。发一句说清楚的提示，比沉默强：沉默看起来像 bot 挂了。
        # 私聊的图不走这里：`bot_media.prepare()` 会把路径拼成文本，`text` 就不是空的了。
        return MEDIA_HINT

    cmd, args = parse_command(ev["text"])

    if ev.get("readonly") and cmd in WRITE_COMMANDS:
        # 群里只读：连 api 都不碰。这时回一句「我不动」比「刚才没说清」重要——
        # 群里@@机器人 喊急停却什么都没发生，看起来像 bot 挂了。
        return READONLY_HINT

    if cmd == "help":
        return HELP

    if cmd in ("groupimage", "groupvoice"):
        from . import group_settings  # 局部导入：模块级会成环

        gid, why = _group_target(ev, args)
        if gid is None:
            return why
        on = _toggle(args)
        field = "images" if cmd == "groupimage" else "voice"
        data = group_settings.set(gid, **{field: on}, actor=actor, via=f"bot:{ev.get('kind')}")
        if field == "images":
            tail = "可以发图了" if data["images"] else "不发图了"
            return f"群 {gid} {tail}（这个开关会一直保持，直到你说关）。"
        tail = f"可以发语音了，每天最多 {data['voice_daily']} 条" if data["voice"] else "不发语音了"
        return f"群 {gid} {tail}（开关会一直保持，直到你说关）。"

    if cmd == "groupset":
        from . import group_settings  # 局部导入：模块级会成环

        gid, why = _group_target(ev, args)
        if gid is None:
            return why
        return group_settings.describe(gid)

    if cmd == "grant":
        from . import bot_chat, group_settings  # 局部导入：模块级会成环

        if ev.get("kind") != "private":
            # 群里贴短码 = 把门钥匙贴在门上：10 分钟内任何看到的人都能用它改设置。
            return "短码要私聊找我要，群里发一次就等于把门钥匙贴出来了。"
        gid, why = _group_target(ev, args)
        if gid is None:
            return "要带群号：授权群 100000000"
        code = bot_chat.issue_grant(str(ev.get("qq") or ""), str(gid))
        if not code:
            return "短码没发出来（Redis 不在？）——这条不能降级，先看看 redis 容器。"
        minutes = max(1, int(group_settings.GRANT_TTL_S // 60))
        window = bot_chat.unlock_minutes()
        return (
            f"短码 {code}：{minutes} 分钟内有效、只能用一次、只在你本人名下生效。\n"
            f"去群里发「授权 {code}」，之后 {window:g} 分钟内可以改这个群的设置：\n"
            f"群图 开 / 群语音 开 / 群设置"
        )

    if cmd == "whitelist":
        from . import whitelist  # 局部导入：模块级会成环

        if ev.get("kind") != "private":
            # 群里贴白名单等于把门的位置告诉所有人；改它必须私聊、且要一级口令
            # （一级那层在 `main.py` 的 `_GROUP_ADMIN_CMDS` 里判，这里只管「私聊」）。
            return "白名单只能私聊改。群里发一次，等于把谁能进来这件事念给所有人听。"
        if not args:
            return whitelist.describe()
        op = args[0].strip().lower()
        if op not in ("加", "添加", "add", "删", "删除", "去掉", "remove", "rm"):
            return ("看不懂这个动作。用法：白名单（看）｜白名单 加 qq <号>｜"
                    "白名单 加 群 <群号>｜白名单 删 qq <号>｜白名单 删 群 <群号>")
        kind = args[1] if len(args) > 1 else "qq"
        if len(args) < 3:
            return f"要带号码：白名单 {args[0]} {kind} <号>"
        try:
            if op in ("加", "添加", "add"):
                return whitelist.add(kind, args[2], actor=actor)
            return whitelist.remove(kind, args[2], actor=actor,
                                    caller=str(ev.get("qq") or ""))
        except ValueError as exc:
            return str(exc)

    if cmd == "status":
        health = api.get("/health")
        tasks = api.get("/api/tasks?limit=5")
        queue = tasks.get("queue") or {}
        degraded = health.get("degraded") or []
        worker = (health.get("components") or {}).get("worker") or {}
        return (
            f"状态 {health.get('status', '?')}"
            f"（degraded: {'、'.join(degraded) if degraded else '无'}）\n"
            f"队列：在跑 {queue.get('running', 0)} · 排队 {queue.get('queued', 0)}"
            f" · 在等审批 {queue.get('waiting', 0)}\n"
            f"worker：{worker.get('detail', '—')}"
        )

    if cmd == "tasks":
        tasks = api.get("/api/tasks?limit=5").get("tasks") or []
        if not tasks:
            return "队列是空的。"
        lines = ["最近的任务："]
        for t in tasks[:5]:
            lines.append(
                f"#{t.get('id')} {t.get('title')} · {t.get('status')}"
                f" · {t.get('stage') or '—'} · 已花 {_money(t.get('spent_usd'))}"
            )
        waiting = _awaiting()
        if waiting:
            codes = "、".join(f"#{r['id']}（{_code(r['id'], r.get('waiting_approval') or '')}）" for r in waiting[:5])
            lines.append(f"在等审批：{codes} —— 回「批准 <短码>」")
        return "\n".join(lines)

    if cmd == "cost":
        mon = api.get("/api/monitor")
        if not mon.get("ok", True):
            return f"读不到成本：{mon.get('detail') or '未知原因'}"
        numbers = mon.get("numbers") or {}
        budget = mon.get("daily_budget") or {}
        spend, limit = budget.get("spend"), budget.get("limit")
        if isinstance(limit, (int, float)) and limit > 0:
            room = f"，剩 {_money(max(0.0, float(limit) - float(spend or 0)))}"
            cap = f" / 日上限 {_money(limit)}{room}"
        else:
            cap = "（没设日上限）"
        lines = [f"今天 {_money(numbers.get('cost_today_usd'))}{cap}",
                 f"累计 {_money(numbers.get('cost_total_usd'))}"]
        # 按档拆：钱是网关账本（含流水线任务），token 是大脑自己的 timing.jsonl。
        # 两边口径不同，所以分开写——混在一行会让人以为「今天 $0.01 = 这些 token」。
        lines.extend(_by_kind_lines(mon.get("today") or {}))
        return "\n".join(lines)

    if cmd == "logs":
        if not args or not args[0].isdigit():
            return "要带任务号，例如 /logs 70"
        task_id = int(args[0])
        detail = api.get(f"/api/task/{task_id}")
        task = detail.get("task") or {}
        lines = [f"#{task_id} {task.get('title')} · {task.get('status')}（下面的时间是 UTC，面板上也是它）"]
        for e in (detail.get("events") or [])[-6:]:
            lines.append(f"· {_when(e.get('ts'))} {e.get('kind')} {_brief(e.get('payload'))}".rstrip())
        for g in [g for g in (detail.get("gates") or []) if g.get("result") == "fail"][-3:]:
            lines.append(f"! 门禁 {g.get('gate')} exit {g.get('exit_code')}")
        for s in [s for s in (detail.get("spans") or []) if s.get("status") not in (None, "ok")][-2:]:
            lines.append(f"! {s.get('stage')}/{s.get('tier')} {str(s.get('error') or s.get('status'))[:60]}")
        if len(lines) == 1:
            lines.append("这条任务还没有事件。")
        return "\n".join(lines[:12])

    if cmd == "backup":
        # 备份文件在宿主的 /root/backups 里，容器看不到；compose 把它只读挂到
        # /srv/backups，由 `/api/backup` 列目录。没有那份挂载时这里会说「读不了」。
        try:
            data = api.get("/api/backup")
        except Exception as exc:  # noqa: BLE001
            return f"读备份失败：{str(exc)[:200]}"
        if not data.get("ok"):
            return f"备份目录读不了：{data.get('detail') or '未知原因'}"
        rows = data.get("files") or []
        if not rows:
            return f"备份目录是空的（{data.get('dir')}）——一份都没有，等于没备份。"
        lines = ["最近的备份："]
        for r in rows[:3]:
            lines.append(f"{r.get('name')} · {r.get('mb')} MB")  # 文件名里已经有宿主本地时间，别再叠一个 UTC
        lines.append(f"共 {data.get('count')} 个文件，目录 {data.get('dir')}")
        return "\n".join(lines)

    if cmd == "task":
        if not args or not args[0].strip().lstrip("#").isdigit():
            return "要带任务号，例如 /task 70"
        task_id = int(args[0].strip().lstrip("#"))
        detail = api.get(f"/api/task/{task_id}")
        task = detail.get("task") or {}
        waiting = task.get("waiting_approval")
        lines = [
            f"#{task_id} {task.get('title')}",
            f"状态 {task.get('status')} · 阶段 {task.get('stage')}",
            f"已花 {_money(task.get('spent_usd'))} / 预算 {_money(task.get('budget_usd'))}",
        ]
        if waiting:
            lines.append(f"在等：{waiting}（短码 {_code(task_id, waiting)}）")
        return "\n".join(lines)

    if cmd in ("approve", "reject"):
        task_id, waiting, why = _pick(api, ev, args)
        if task_id is None:
            return why
        try:
            task = (api.get(f"/api/task/{task_id}").get("task") or {})
        except Exception as exc:  # noqa: BLE001 - 号码打错不该抛到上层，回一句话就行
            if "404" in str(exc):
                return f"没有任务 #{task_id}。"
            return f"读不到 #{task_id}：{str(exc)[:160]}"
        waiting = waiting or task.get("waiting_approval")
        if not waiting:
            return f"任务 #{task_id} 当前不在等审批（{task.get('status')}），没东西可批。"
        tail = [a for a in args[1:] if a.strip()]
        reason = " ".join(tail).strip() or ("bot 批准" if cmd == "approve" else "bot 驳回")
        # 走 /v1：审批是主系统的决定，字段名在那边叫 note（原来页面口叫 reason）
        try:
            api_client.post(f"/v1/tasks/{task_id}/{cmd}", {"actor": actor, "note": reason})
        except Exception as exc:  # noqa: BLE001 - 主系统拒了就把话带回去
            verb = "批准" if cmd == "approve" else "驳回"
            return f"{verb}没成功：{_v1_error(exc)}"
        verb = "批准" if cmd == "approve" else "驳回"
        return f"已{verb} #{task_id}（{waiting}）。"

    if cmd == "kill":
        if not args or not args[0].isdigit():
            return "要带任务号，例如 /kill 70"
        task_id = args[0]
        reason = " ".join(args[1:]).strip() or "bot 急停"
        try:
            result = api_client.post("/v1/kill", {"scope": "task", "target": task_id,
                                                 "actor": actor, "reason": reason})
        except Exception as exc:  # noqa: BLE001 - 回复里报错，不要 500
            return f"急停失败：{str(exc)[:200]}"
        return (f"已急停 #{task_id}：{result.get('stopped', 0)} 个排队任务立刻停下"
                f"（旗子 #{result.get('cancel_id')}）。")

    if cmd == "resume":
        if not args or not args[0].isdigit():
            return "要带任务号，例如 /resume 70"
        task_id = args[0]
        try:
            active = api.get("/api/kill").get("active") or []
        except Exception as exc:  # noqa: BLE001
            return f"读急停旗子失败：{str(exc)[:200]}"
        hits = [r for r in active if r.get("scope") == "task" and str(r.get("target")) == task_id]
        if not hits:
            return f"没有生效中的急停指向 #{task_id}。"
        cancel_id = hits[-1].get("id")
        try:
            # 没有「列出活动急停」的 /v1 端点（清单仍走页面口），恢复本身走 /v1
            result = api_client.post(f"/v1/kill/{cancel_id}/resume", {"actor": actor})
        except Exception as exc:  # noqa: BLE001
            return f"恢复失败：{str(exc)[:200]}"
        return f"已恢复旗子 #{cancel_id}：{result.get('back', 0)} 个任务回到队列。"

    if cmd == "schedules":
        try:
            rows = api.get("/api/schedules").get("schedules") or []
        except Exception as exc:  # noqa: BLE001
            return f"读日程失败：{str(exc)[:200]}"
        if not rows:
            return "还没有日程。"
        lines = ["日程："]
        for r in rows[:8]:
            state = "开" if r.get("enabled") else "暂停"
            nxt = r.get("next_run") or "—"
            lines.append(f"#{r.get('id')} {r.get('name')} · {state} · 下次 {nxt}"
                         f" · {r.get('describe') or r.get('expr')}")
        return "\n".join(lines)

    if cmd in ("mute", "unmute"):
        # 延迟导入：proactive 要 import 本模块（它用 send），模块级互相 import 会成环。
        from . import proactive

        if proactive.set_muted(cmd == "mute"):
            return "好，我不主动说话了。有事你叫我。" if cmd == "mute" else "行，有事我会说一声。"
        return "静音开关没写进去（Redis 没连上），我还会说话。"

    return HELP


# ---------------------------------------------------------------------------- HTTP


class HttpApi:
    """以 bot 身份访问自己的 API。`X-Bot-Token` 让 `auth.identify` 认出是 bot。"""

    def __init__(self, base: str, token: str, timeout: float = 20.0):
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"content-type": "application/json",
                                              "X-Bot-Token": self.token})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"{method} {path} → {exc.code}: {detail}") from exc

    def get(self, path: str) -> dict:
        return self._call("GET", path)

    def post(self, path: str, body: dict) -> dict:
        return self._call("POST", path, body)


def send(napcat: str, token: str, ev: dict, text: str) -> None:
    """把回复发回 QQ。发不出去只记在异常里——不让一条回复失败把整条链路带崩。"""
    send_segments(napcat, token, ev, [{"type": "text", "data": {"text": text}}])


def send_segments(napcat: str, token: str, ev: dict, segments: list[dict]) -> None:
    """发一条消息段数组（文本、表情、图片、引用都走这里）。

    OneBot 11 的 `message` 既可以是字符串，也可以是消息段数组；数组那条路
    NapCat 实测对 text/face/image(base64)/reply/poke 都回 retcode 0
    （2026-10-28 探针 `.stage/probe_segments.py`）。
    """
    import urllib.request

    action = "send_group_msg" if ev["kind"] == "group" else "send_private_msg"
    payload = {"message": segments, "auto_escape": False}
    payload["group_id" if ev["kind"] == "group" else "user_id"] = int(ev.get("group") or ev["qq"])
    req = urllib.request.Request(
        f"{napcat.rstrip('/')}/{action}",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    if data.get("status") != "ok" or int(data.get("retcode") or 0) != 0:
        # NapCat 用 200 + retcode 报错；只看 HTTP 状态会把「没发出去」当成功。
        raise RuntimeError(f"{action} 被 NapCat 拒绝：{data.get('message') or data}")


def upload_file(napcat: str, token: str, qq: str, data: bytes, name: str) -> None:
    """把一个文件发到私聊（B5：任务跑完的交接文档 zip）。

    用 `upload_private_file` + `base64://`：app 容器里没有共享目录，
    路径式传参只能指容器内文件，base64 走请求体最稳（实测 NapCat retcode 0）。
    失败抛异常，由调用方决定「文件没发出去」要不要影响别的。
    """
    import base64
    import urllib.request

    payload = {
        "user_id": int(qq),
        "file": "base64://" + base64.b64encode(data).decode(),
        "name": name,
    }
    req = urllib.request.Request(
        f"{napcat.rstrip('/')}/upload_private_file",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        got = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    if got.get("status") != "ok" or int(got.get("retcode") or 0) != 0:
        raise RuntimeError(f"upload_private_file 被 NapCat 拒绝：{got.get('message') or got}")


def send_poke(napcat: str, token: str, ev: dict, target: str | None = None) -> None:
    """戳回去（M3.17）。

    两条实测（2026-10-28，都在真机 NapCat 上）：
    - 把 `poke` 当**消息段**发出去：`retcode 0`，但 QQ 里什么都不显示。假的。
    - 动作名：`send_friend_poke` 被拒（`不支持的Api`），**`friend_poke` / `group_poke` 才是真的**。
    所以出站只走这两个动作，`retcode 0` 在这里确实代表「戳到了」。
    """
    import urllib.request

    who = int(target or ev["qq"])
    action = "group_poke" if ev["kind"] == "group" else "friend_poke"
    payload = {"user_id": who}
    if ev["kind"] == "group":
        payload["group_id"] = int(ev.get("group") or 0)
    req = urllib.request.Request(
        f"{napcat.rstrip('/')}/{action}",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    if data.get("status") != "ok" or int(data.get("retcode") or 0) != 0:
        raise RuntimeError(f"{action} 被 NapCat 拒绝：{data.get('message') or data}")


__all__ = ["HELP", "MEDIA_HINT", "POKE_REPLIES", "READONLY_HINT", "WRITE_COMMANDS",
           "HttpApi", "allowed", "answer", "can_operate", "is_command", "parse_command",
           "parse_event", "poke_reply", "send", "send_poke", "send_segments"]

