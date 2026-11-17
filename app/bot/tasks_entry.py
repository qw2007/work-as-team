"""在 QQ 里建任务（B1）。

三件事，按发生顺序：

1. **三道闸**——这个人 24 小时能建几个、这个任务的预算上限、队列有多深。
   闸放在创建**之前**，挡下来要回一句人话：「今天建了 5 个了」比 500 好，
   因为 500 在 QQ 里长得像「bot 挂了」。
2. **确认卡**——自然语言（「帮我跑一下…」）不直接建，先回一张卡，要人回
   「确认 <码>」才落库。理由不是礼貌：建任务会花钱，而钱该由人按下第二下。
3. **幂等**——同一个标题 30 分钟内再建一次，回原来那个任务号。
   手抖连发两遍同一句话，在 QQ 里是常态；建出两个一模一样的任务才是事故。

显式命令（`/new 标题`、`/new kaggle 标题`）不走确认卡：人已经打了斜杠，
再让他确认一遍就是走过场。两条路都要先解锁（`bot_chat.gate(chat)` 非空），
因为建任务是**写操作**，和批/停/静音同一类。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets

from .. import templates
from . import bot_chat, bot_onebot

# 三条闸的默认值。都能用环境变量压过，理由和别处一样：运维半夜要放宽时
# 不该改镜像。
#
# 预算上限出厂 25 而不是 5：`default.yaml` 与 `kaggle.yaml` 的预算是 $20/任务，
# 卡在 5 会让**默认模板一句话都建不出来**——一个连正常路径都拦掉的闸，
# 最后只会被人整条关掉。25 = 放行现有模板、挡住手改大的。
DAILY_LIMIT = int(os.environ.get("BOT_TASK_DAILY") or 5)
QUEUE_MAX = int(os.environ.get("BOT_TASK_QUEUE_MAX") or 20)
BUDGET_CAP = float(os.environ.get("BOT_TASK_BUDGET_CAP") or 25.0)
CONFIRM_TTL = int(os.environ.get("BOT_TASK_CONFIRM_TTL") or 900)
PANEL_BASE = (os.environ.get("BOT_PANEL_BASE") or "https://panel.example.com").rstrip("/")

_OFFER = "wat:bot:newtask:offer:"     # + chat（只有一个待确认的，新的覆盖旧的）
_DONE = "wat:bot:newtask:done:"       # + chat + 标题指纹 → 任务号
_OFFER_TTL = int(os.environ.get("BOT_TASK_OFFER_TTL") or 1800)

_UNLOCK_HINT = (
    "建任务要先解锁：发口令（或「口令」看当前状态），再发一次。\n"
    "解锁窗口同时是「能谈系统」的活跃态。"
)
_GROUP_HINT = "建任务请私聊我——群里只做只读的事。"
_USAGE = "用法：/new 标题（或 /new kaggle 标题）。也可以用「帮我跑一下 …」先看确认卡。"
_READONLY_HINT = "这个会话是只读的，建不了任务。"

# 「确认」后面可以带码，也可以不带（只有一个待确认时不必记码）。
_CONFIRM = re.compile(r"^确认\s*([0-9a-fA-F]{0,8})\s*$")

# 自然语言起手式。两条，刻意保守：
#   A 有礼貌前缀（帮我/给我/麻烦/你）——「帮我跑一下 X」；
#   B 光杆动词——只认「跑/运行/执行/开」**且后面必须跟「任务」**（「开个任务 …」）。
# 为什么「建」「做」不进 B：「建议改成 A/B/C」「做饭的步骤」都会以它们开头，
# 而把一句闲聊判成任务会弹一张卡片、把任务判成闲聊只是她答一句话——
# 代价不对称，所以宁可漏。
# 猜的边界写在这：宁可漏掉一句「做一下 X」，也不要对每句「建议…」弹卡。
_INTENT_A = re.compile(
    r"^\s*(?:帮我|给我|麻烦你?|你)\s*(?:跑|运行|做|建|执行|开)\s*(?:一下|一个|个|张)?\s*"
    r"(?:任务)?\s*[：:，,、]?\s*(?:帮我)?\s*(\S.{1,})$"
)
_INTENT_B = re.compile(
    r"^\s*(?:跑|运行|执行|开|做|建)\s*(?:一下|一个|个|张)?\s*任务\s*[：:，,、]?\s*(\S.{1,})$"
)
# 「一下」「一个」「任务」这些词在引导语里，不该进标题。
_LEAD_NOISE = re.compile(r"^(?:一下|一个|个|张|任务)\s*")


def _redis():
    return bot_chat._client()


def _actor(ev: dict) -> str:
    qq = str(ev.get("qq") or "").strip()
    return f"qq:{qq}" if qq else ""


def panel_link(task_id) -> str:
    return f"{PANEL_BASE}/task/{task_id}"


def tell(created_by: str, text: str) -> bool:
    """给建任务那个人发一句私聊（B1 的最小推送）。

    只认 `qq:<号>`：`web:` 建的任务在面板上自己看得见，`cron` 没人可发。
    发不出去返回 False 而不是抛——推送失败不该让任务跑挂。
    B2 会在这里加节流、静默时段与去重键；现在只有「第一阶段开始了」一条。
    """
    actor = str(created_by or "")
    if not actor.startswith("qq:"):
        return False
    qq = actor[3:].strip()
    if not qq.isdigit():
        return False
    ev = {"kind": "private", "qq": qq, "group": "", "message_id": 0}
    try:
        bot_onebot.send(os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000"),
                        os.environ.get("NAPCAT_TOKEN", ""), ev, text)
        return True
    except Exception:  # noqa: BLE001
        return False


def _fingerprint(title: str) -> str:
    return hashlib.sha1(title.strip().lower().encode("utf-8")).hexdigest()[:12]


def approval_code(task_id, waiting: str = "") -> str:
    """审批短码：4 位，由「任务号 + 卡在哪个审批」派生。

    刻意不存状态：短码是给人省的（在群里回一句「批 ab12」比记任务号容易），
    不是一张要维护的表。同一个任务卡在同一个审批上，码永远一样；
    换了审批（预算停 → 门禁停）码跟着变，正好对上「这是一次新的决定」。

    **码里至少有一个字母**：`_pick()` 先认纯数字为任务号，四位数全是数字的码
    （`9203` 就是个真实例子）会被当成任务号 9203，那种「偶尔批错任务」的 bug
    最难查。所以全数字的哈希值要再撒一次盐。
    """
    for salt in range(8):
        seed = f"{task_id}:{waiting}" if salt == 0 else f"{task_id}:{waiting}:{salt}"
        code = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:4]
        if not code.isdigit():
            return code
    return code  # 8 次全是纯数字的概率可以忽略，真到这一步也不会崩


def _remember_created(chat: str, title: str, task_id) -> None:
    client = _redis()
    if client is None:
        return
    try:
        client.set(_DONE + chat + ":" + _fingerprint(title), str(task_id), ex=_OFFER_TTL)
    except Exception:  # noqa: BLE001 —— 幂等记不住不该让创建失败
        pass


def _recent_same(chat: str, title: str) -> str:
    client = _redis()
    if client is None:
        return ""
    try:
        value = client.get(_DONE + chat + ":" + _fingerprint(title))
    except Exception:  # noqa: BLE001
        return ""
    return value.decode() if isinstance(value, bytes) else (value or "")


def _save_offer(chat: str, code: str, title: str, template: str) -> None:
    client = _redis()
    if client is None:
        return
    try:
        client.set(
            _OFFER + chat,
            json.dumps({"code": code, "title": title, "template": template}),
            ex=CONFIRM_TTL,
        )
    except Exception:  # noqa: BLE001
        pass


def _load_offer(chat: str) -> dict:
    client = _redis()
    if client is None:
        return {}
    try:
        raw = client.get(_OFFER + chat)
    except Exception:  # noqa: BLE001
        return {}
    if not raw:
        return {}
    try:
        return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except ValueError:
        return {}


def _drop_offer(chat: str) -> None:
    client = _redis()
    if client is None:
        return
    try:
        client.delete(_OFFER + chat)
    except Exception:  # noqa: BLE001
        pass


def _template_or_error(name: str) -> tuple[dict | None, str]:
    """模板名 → (模板文档, 出错时的一句人话)。

    模板不存在是**最常见的错**（打字打错、记成别的项目的名字），所以要回
    「有这些」，而不是让上层抛 400 出去。
    """
    wanted = (name or "default").strip().lower() or "default"
    try:
        doc = templates.load_template(wanted)
    except Exception as exc:  # noqa: BLE001
        names = "、".join(templates.list_templates())
        return None, f"没有 {wanted} 这个模板（有：{names}）。"
    if not (doc.get("stages") or []):
        return None, f"模板 {wanted} 里没有阶段，跑不起来。"
    return doc, ""


def _refusals(actor: str, budget: float) -> str:
    """三道闸。按「先看得到的、再问库」的顺序问，挡在创建之前。"""
    # 额度与队列改由主系统在 `POST /v1/tasks` 里算（一个事务里做完，见 docs/v1-tasks-contract.md）。
    # 这里只留「看模板就知道」的那一道：预算上限来自模板本身，不查库。
    if budget > BUDGET_CAP:
        return (f"这个模板的预算上限是 ${budget:.2f}，超过我这边能批的 ${BUDGET_CAP:.2f}。"
                "要跑请去面板手动建，或者改小一点。")
    return ""


_REFUSALS = {
    "daily_limit": "今天建得太多了，明天再来（额度按滚动 24 小时算）",
    "queue_full": "队列排满了，等它们跑完一批再建",
    "budget_cap": "预算超过单任务上限，改小一点",
    "unknown_template": "没有这个模板",
}


def _create_refusal(exc: Exception) -> str:
    """把 `/v1` 的错误码翻成人话。4xx 是结论，5xx/网络是暂时失败——两种说法要分开。"""
    code = getattr(exc, "code", 0)
    detail = str(getattr(exc, "detail", "") or exc)
    for key, line in _REFUSALS.items():
        if key in detail or key == detail:
            return line + "。"
    if code == 401:
        return "服务令牌不对，任务没建成（这是我的内部问题，已经记在日志里）。"
    if code == 404:
        return "主系统还没有 `/v1/tasks`，这次没建（等它上线）。"
    if code:
        return f"主系统拒绝了这次建任务（HTTP {code}）：{detail[:120]}"
    return f"连不上主系统，这次没建：{detail[:120]}"


def _create(ev: dict, title: str, template: str, *, via: str) -> str:
    chat = bot_chat.chat_key(ev)
    actor = _actor(ev)
    title = (title or "").strip()[:120]
    if not title:
        return _USAGE

    same = _recent_same(chat, title)
    if same:
        return f"这个标题刚建过（#{same}），没重复建。\n看进度：{panel_link(same)}"

    doc, why = _template_or_error(template)
    if doc is None:
        return why
    stages = doc["stages"]
    budget = float((doc.get("budget") or {}).get("usd") or 0.0)

    blocked = _refusals(actor, budget)
    if blocked:
        return blocked

    try:
        from . import api_client

        payload = {"title": title, "template": doc["id"],
                   "budget_usd": budget, "created_by": actor}
        data = api_client.post("/v1/tasks", payload, idempotent=True)
    except Exception as exc:  # noqa: BLE001
        return _create_refusal(exc)
    task = data.get("task") if isinstance(data, dict) else None
    # 两种形状都认：契约写的是 `{"task": {…}, "event_id": N}`，而 2026-11-16
    # 面板线实际回的是平铺的 `{"id": …, "status": …}`（`app/api_v1.py` 的
    # `v1_create_task`）。只认契约形状会让 `/new` 一直回「主系统没给回任务号」，
    # 而冒烟里的桩回的是契约形状——所以它一条都没抓住。
    if not task and isinstance(data, dict) and data.get("id"):
        task = data
    if not (task or {}).get("id"):
        return f"主系统没给回任务号（{str(data)[:120]}），这次没建。"
    _remember_created(chat, title, task["id"])
    return (f"任务 #{task['id']} 已排队（{doc['id']}，预算上限 ${budget:.2f}）\n"
            f"看进度：{panel_link(task['id'])}")


def _offer(ev: dict, title: str, template: str = "default") -> str:
    doc, why = _template_or_error(template)
    if doc is None:
        return why
    budget = float((doc.get("budget") or {}).get("usd") or 0.0)
    blocked = _refusals(_actor(ev), budget)
    if blocked:
        return blocked
    code = secrets.token_hex(2)
    _save_offer(bot_chat.chat_key(ev), code, title.strip()[:120], doc["id"])
    return (f"要我跑这个任务？\n"
            f"标题：{title.strip()[:120]}\n"
            f"模板：{doc['id']}（预算上限 ${budget:.2f}）\n"
            f"回「确认 {code}」就建；{CONFIRM_TTL // 60} 分钟内有效。")


def _confirm(ev: dict, code: str) -> str:
    chat = bot_chat.chat_key(ev)
    offer = _load_offer(chat)
    if not offer:
        return "没有待确认的任务（卡片可能过期了，说一遍「帮我跑一下 …」我重新给一张）。"
    if code and code.lower() != str(offer.get("code", "")).lower():
        return f"确认码不对，卡片上那个是 {offer.get('code')}。"
    _drop_offer(chat)
    return _create(ev, offer.get("title") or "", offer.get("template") or "default", via="chat")


def _intent_title(text: str) -> str:
    """这句话像不像「让你跑个任务」；像就返回标题（已去掉引导语），不像返回空串。"""
    for pattern in (_INTENT_A, _INTENT_B):
        found = pattern.match(text)
        if found:
            return _LEAD_NOISE.sub("", found.group(1).strip()).strip()
    return ""


def handle(ev: dict) -> str | None:
    """任务入口：命中就回一句话，没命中返回 None（让上层照旧走命令/聊天）。"""
    text = (ev.get("text") or "").strip()
    if not text:
        return None

    cmd, args = bot_onebot.parse_command(text) if bot_onebot.is_command(text) else ("", [])
    title_intent = _intent_title(text)
    confirm = _CONFIRM.match(text)
    if cmd != "new" and not title_intent and not confirm:
        return None

    if ev.get("kind") != "private":
        return _GROUP_HINT
    if ev.get("readonly"):
        return _READONLY_HINT
    chat = bot_chat.chat_key(ev)
    if not bot_chat.gate(chat):
        return _UNLOCK_HINT

    if cmd == "new":
        template = "default"
        words = list(args)
        if words and words[0].lower() in templates.list_templates():
            template = words[0].lower()
            words = words[1:]
        title = " ".join(words).strip()
        if not title:
            return _USAGE
        return _create(ev, title, template, via="command")

    if confirm:
        return _confirm(ev, confirm.group(1) or "")

    # 「帮我跑一下」后面常常还挂着一整段需求；标题只取第一行、前 40 字。
    first = title_intent.splitlines()[0].strip()
    return _offer(ev, (first or title_intent)[:40])
