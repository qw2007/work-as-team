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
import urllib.error
import urllib.request

HELP = (
    "可用命令：\n"
    "/status 系统状态\n"
    "/tasks 最近的队列\n"
    "/task <id> 单任务详情\n"
    "/approve <id> [理由] 批准\n"
    "/reject <id> [理由] 驳回\n"
    "/kill <id> [理由] 急停一个任务\n"
    "/resume <id> 撤销指向该任务的急停\n"
    "/schedules 日程列表\n"
    "/reset 忘掉之前的对话\n"
    "\n"
    "不带 / 直接说话就是聊天。"
)

MEDIA_HINT = (
    "我只会看文字：图片、语音、文件、表情都不认（也下载不了）。\n"
    "要看系统状态发 /help；想聊天就直接打字。"
)

ALIASES = {
    "状态": "status", "status": "status",
    "任务": "tasks", "tasks": "tasks", "队列": "tasks",
    "task": "task", "详情": "task",
    "批准": "approve", "approve": "approve", "同意": "approve",
    "驳回": "reject", "reject": "reject", "拒绝": "reject",
    "急停": "kill", "kill": "kill", "停": "kill",
    "恢复": "resume", "resume": "resume",
    "日程": "schedules", "schedules": "schedules", "schedule": "schedules",
    "reset": "reset", "清空对话": "reset", "重置对话": "reset",
    "help": "help", "帮助": "help",
}


def parse_event(event: dict) -> dict | None:
    """NapCat 的消息事件 → 内部结构；不是消息事件就返回 None（心跳等直接丢）。"""
    if not isinstance(event, dict) or event.get("post_type") != "message":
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
        "message_id": event.get("message_id"),
    }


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


def allowed(ev: dict, allowed_qq: str, allowed_groups: str) -> bool:
    """单账号白名单：QQ 号必填；群聊还要求群号在白名单里且 @ 了机器人。"""
    qq_list = {x.strip() for x in allowed_qq.split(",") if x.strip()}
    if not qq_list or ev["qq"] not in qq_list:
        return False
    if ev["kind"] == "group":
        groups = {x.strip() for x in allowed_groups.split(",") if x.strip()}
        if groups and ev["group"] not in groups:
            return False
        return bool(ev["at_bot"])
    return True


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
    """
    body = (text or "").strip()
    if not body:
        return False
    if body[0] in "/／":
        return True
    return body.partition(" ")[0].lower() in ALIASES


def _money(value) -> str:
    return f"${value:.4f}" if isinstance(value, (int, float)) else "—"


def answer(ev: dict, api, *, actor: str) -> str:
    """事件 → 回给 QQ 的文本。`api.get(path)` / `api.post(path, body)` 返回 dict。"""
    if not ev["text"] and ev.get("media"):
        # 进到这里说明消息里只有图/语音/文件，一个字都没有。原样返回 HELP 会被当成
        # 「你没听懂」；更糟的是以前它会被当成聊天（空字符串）去调一次模型——白花钱
        # 还答非所问。发一句说清楚的提示，比沉默强：沉默看起来像 bot 挂了。
        return MEDIA_HINT

    cmd, args = parse_command(ev["text"])

    if cmd == "help":
        return HELP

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
        return "\n".join(lines)

    if cmd in ("task", "approve", "reject"):
        if not args or not args[0].isdigit():
            return "要带任务号，例如 /task 70"
        task_id = int(args[0])
        detail = api.get(f"/api/task/{task_id}")
        task = detail.get("task") or {}
        waiting = task.get("waiting_approval")

        if cmd == "task":
            lines = [
                f"#{task_id} {task.get('title')}",
                f"状态 {task.get('status')} · 阶段 {task.get('stage')}",
                f"已花 {_money(task.get('spent_usd'))} / 预算 {_money(task.get('budget_usd'))}",
            ]
            if waiting:
                lines.append(f"在等：{waiting}")
            return "\n".join(lines)

        if not waiting:
            return f"任务 #{task_id} 当前不在等审批（{task.get('status')}），没东西可批。"
        reason = " ".join(args[1:]).strip() or ("bot 批准" if cmd == "approve" else "bot 驳回")
        api.post(f"/api/task/{task_id}/{'approve' if cmd == 'approve' else 'reject'}",
                 {"actor": actor, "reason": reason})
        verb = "批准" if cmd == "approve" else "驳回"
        return f"已{verb} #{task_id}（{waiting}）。"

    if cmd == "kill":
        if not args or not args[0].isdigit():
            return "要带任务号，例如 /kill 70"
        task_id = args[0]
        reason = " ".join(args[1:]).strip() or "bot 急停"
        try:
            result = api.post("/api/kill", {"scope": "task", "target": task_id,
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
            result = api.post(f"/api/kill/{cancel_id}/resume", {"actor": actor, "reason": "bot 恢复"})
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
    import urllib.request

    action = "send_group_msg" if ev["kind"] == "group" else "send_private_msg"
    payload = {"message": text, "auto_escape": False}
    payload["group_id" if ev["kind"] == "group" else "user_id"] = int(ev["group"] or ev["qq"])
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


__all__ = ["HELP", "MEDIA_HINT", "HttpApi", "allowed", "answer", "is_command",
           "parse_command", "parse_event", "send"]
