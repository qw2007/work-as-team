"""聊天模式（M3.6）：直接说话就聊天，`/` 开头才是命令。

三件事挤在一个文件里，是因为它们共用同一个「这个会话」的概念，拆开只是多两次导入：

* **记忆**：Redis 里每个会话一条 list（`wat:bot:hist:<chat>`），LPUSH + LTRIM + EXPIRE，
  只留最近 8 条、30 分钟过期。**不建表**——聊天记录不值得进 Postgres，过期由 Redis 管。
  与命令共用同一份历史，这样「刚才那个任务」在两种模式下指的是同一件事。
* **两道闸**：日花费上限（`BOT_CHAT_DAILY_USD`，读 `agent.ask` 返回的 `Call.cost_usd` 累加）
  与每人限速（`BOT_CHAT_RATE_SECONDS`）。没有这两道闸，被刷就是真金白银。
* **写命令去重**（`BOT_DUP_SECONDS`，默认 5 秒）：同一个人对同一个目标连发两次急停/恢复/
  批准/驳回，只执行一次。这条与聊天无关，但同样需要「这个会话」的状态，所以放这里。
* **回复**：拼「人格 + 最近几轮 + 这一句」成一段 prompt 打网关。**不改 `agent._chat`
  的签名**（它还被各阶段用着），历史直接铺在 user 消息里——多轮靠文本表达，够用。

模型不在这里：`CHAT_TIER` 是档位名，真模型在 `config/litellm.yaml`。
人格在 `config/bot-persona.md`（`config/` 是 bind-mount，改完不用重建镜像）。
"""

from __future__ import annotations

import datetime
import hmac
import json
import logging
import os
import secrets
import threading
from pathlib import Path

import redis

from .. import agent
from . import bot_onebot, bot_segments, brain, stickers as sticker_lib
from ..config import get_settings

log = logging.getLogger("uvicorn.error")

# 模型这条路断掉时回给用户的开头。**是一个常量而不是字面量**：
# `main._chat_reply` 要判断「这句是不是失败」，两边各写一份字符串必然漂。
FAILED = "模型那头出错了"


def is_failure(text: str) -> bool:
    """这句是不是「没答上来」。`reply()` 失败时不抛异常而是回一句话（宁可回一句人话也别 500），
    所以调用方只能看返回值——用这个函数，别在别处再写一遍前缀。"""
    return (text or "").startswith(FAILED)


CHAT_TIER = "code-cheap"          # 档位名，不是模型名
PERSONA_PATH = Path(__file__).resolve().parents[2] / "config" / "bot-persona.md"
HISTORY_TURNS = 8                  # 留几轮（一问一答算两轮）
GROUP_TURNS = 5                    # 群聊只留 5 轮：人多嘴杂，8 轮容易把别人说的话串进来
HISTORY_TTL = 30 * 60              # 闲置半小时就忘
SPLIT_CHARS = 900                  # QQ 单条别太长；实测超长 NapCat 会拒
SPLIT_MAX = 3                      # 再长就截断，别刷屏
SPLIT_MARK = "[[分条]]"            # 她自己断句：一条回复拆成两三句发（规矩在 brain/AGENTS.md）
DEFAULT_DAILY_USD = 0.5
DEFAULT_RATE_SECONDS = 5           # 群聊限速：白名单私聊不限速，只拦群
DEFAULT_DUP_SECONDS = 5            # 写命令（急停/恢复/批准/驳回）连发的去重窗口
DEFAULT_BRAIN_MSGS = 200           # 大脑（DSH）那条路一天最多回几条
POKE_WINDOW_SECONDS = 120          # 一串「连续戳」的判定窗口；也是「不理你」持续多久
POKE_MAX = 5                       # 一串里最多回几下，第 6 下翻脸
POKE_ANNOYED = "不理你了。"
_POKE_LOCKS: dict[str, "threading.Lock"] = {}
_POKE_LOCKS_GUARD = threading.Lock()

# 被戳时给大脑的那句话。要点：告诉它「这不是一条消息」，否则它会当成一句问候回
# 「你好，有什么可以帮你」；限长度，因为戳要的是反应不是文章；不许带表情标记，
# 被戳是轻动作，配表情就轻浮了（`bot_segments.strip` 还会再兜一层）。
POKE_PROMPT = (
    "（这不是一条消息，是他戳了戳你。用你自己的话说一句回应，十个字以内，"
    "别问问题、别复述这件事、别带任何 [[ ]] 标记。）"
)

# 两级口令（M3.11）：聊天是唯一的入口，命令藏在口令后面。
# * 二级口令（`config/bot-triggers.json` 里的词，可增删）解锁「发命令」；
# * 一级口令（环境变量 `BOT_ADMIN_PASSPHRASE`，只在 `.env` 里）解锁「改二级口令」。
# 一级口令**不进源码**：仓库要推两个远端，写进源码等于写进 Git 历史，而改 `.env` 与改一行
# 源码在运维上是一回事（都要重新部署），所以放 `.env` 严格比放源码好。
DEFAULT_TRIGGERS = ("执行",)
# 2026-11-03 从 30 缩到 10：这个窗口现在**同时**是「能发命令」和「能谈系统/项目」的活跃态。
# 用户定的规矩是系统内容只在活跃态里可谈，所以窗口越短越稳；代价是发命令要更勤地重新发口令。
DEFAULT_UNLOCK_MINUTES = 10
TRIGGERS_PATH = Path(__file__).resolve().parents[2] / "config" / "bot-triggers.json"

# 会改状态的命令：这些才需要防连发。读命令（/status、/tasks、/task、/schedules）不拦。
WRITE_CMDS = bot_onebot.WRITE_COMMANDS  # 清单只有一份，在 bot_onebot 里（群分权也用它）

FALLBACK_PERSONA = (
    "你叫 妲霏雨，是跑在一台 VPS 上的小助手，通过 QQ 跟主人说话。"
    "说话简短自然，像熟人聊天；不知道就说不知道，不要编。"
    "不主动提模型、不要输出表格或代码块。需要查系统时提醒对方用 /help 看命令。"
)

_client_cache: redis.Redis | None = None


def _client() -> redis.Redis | None:
    """Redis 连不上就返回 None——聊天是加菜，不该因为它把命令也带崩。"""
    global _client_cache
    if _client_cache is None:
        try:
            _client_cache = redis.Redis.from_url(
                get_settings().redis_url, decode_responses=True,
                socket_connect_timeout=3, socket_timeout=3,
            )
        except Exception:  # noqa: BLE001
            return None
    return _client_cache


def _hist_key(chat: str) -> str:
    return f"wat:bot:hist:{chat}"


def _spend_key() -> str:
    return "wat:bot:spend:" + datetime.date.today().isoformat()


def _rate_key(chat: str) -> str:
    return f"wat:bot:rate:{chat}"


def chat_key(ev: dict) -> str:
    """一个会话 = 私聊的号，或群聊的群号。私聊与群聊不共享记忆。

    用 `.get("group")` 而不是 `ev["group"]`：这个函数不只被 NapCat 上报的事件调用，
    探针、冒烟、后台补发都会自己拼一个最小事件（`{"kind","qq"}`），
    缺字段时该退回「按私聊算」，而不是把整条回复炸掉。
    """
    return f"{ev['kind']}:{ev.get('group') or ev['qq']}"


# ------------------------------------------------------------------ 记忆


def remember(chat: str, role: str, text: str) -> None:
    client = _client()
    if client is None or not text.strip():
        return
    try:
        client.lpush(_hist_key(chat), json.dumps({"role": role, "text": text[:2000]}, ensure_ascii=False))
        client.ltrim(_hist_key(chat), 0, _turns(chat) - 1)
        client.expire(_hist_key(chat), HISTORY_TTL)
    except Exception:  # noqa: BLE001
        pass  # 记不住不影响这一轮


def _turns(chat: str) -> int:
    """这个会话留几轮。群聊短一些（`BOT_GROUP_TURNS` 可调），私聊用 HISTORY_TURNS。

    只在退回老路（app 内单轮接口）时用得到：走大脑的时候上下文在 DSH 的会话里。
    """
    if not chat.startswith("group:"):
        return HISTORY_TURNS
    try:
        return max(2, int(os.environ.get("BOT_GROUP_TURNS") or GROUP_TURNS))
    except ValueError:
        return GROUP_TURNS


def history(chat: str) -> list[dict]:
    """最近几轮，**老的在前**（拼 prompt 时按时间顺序读最自然）。"""
    client = _client()
    if client is None:
        return []
    try:
        raw = client.lrange(_hist_key(chat), 0, _turns(chat) - 1)
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for item in reversed(raw or []):
        try:
            row = json.loads(item)
        except (TypeError, ValueError):
            continue
        if isinstance(row, dict) and row.get("text"):
            rows.append(row)
    return rows


def reset(chat: str) -> int:
    """忘掉这个会话的历史，返回删掉几条。"""
    client = _client()
    if client is None:
        return 0
    try:
        return int(client.delete(_hist_key(chat)) or 0)
    except Exception:  # noqa: BLE001
        return 0


# ------------------------------------------------------------------ 两级口令


def unlock_minutes() -> float:
    try:
        return max(0.0, float(os.environ.get("BOT_UNLOCK_MINUTES") or DEFAULT_UNLOCK_MINUTES))
    except (TypeError, ValueError):
        return float(DEFAULT_UNLOCK_MINUTES)


def _gate_key(chat: str) -> str:
    return f"wat:bot:gate:{chat}"


def gate(chat: str) -> str:
    """这个会话当前解到哪一级：`""` 锁着、`"cmd"` 能发命令、`"admin"` 还能改二级口令。"""
    client = _client()
    if client is None:
        return ""
    try:
        return (client.get(_gate_key(chat)) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _unlock(chat: str, level: str) -> None:
    minutes = unlock_minutes()
    client = _client()
    if client is None or minutes <= 0:
        return
    try:
        client.set(_gate_key(chat), level, ex=max(1, int(round(minutes * 60))))
    except Exception:  # noqa: BLE001
        pass


# 跨群短码：私聊里要、群里用。Redis 里一条 `wat:bot:grant:<码>` → "群号:QQ"。
# 为什么不让群里直接输口令：群里发口令等于把它贴在墙上，10 分钟内谁看见谁都能改设置。
GRANT_KEY = "wat:bot:grant:"
GRANT_TTL_S = int(os.environ.get("BOT_GRANT_TTL") or 600)
_GRANT_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉了 I/O/0/1，念错率更低


def issue_grant(qq: str, gid: str) -> str:
    """签一个「只能改这个群、只能本人用、只能用一次」的短码。签不出来返回空串。"""
    client = _client()
    if client is None or not qq or not gid:
        return ""
    code = "".join(secrets.choice(_GRANT_CODE_CHARS) for _ in range(6))
    try:
        client.set(f"{GRANT_KEY}{code}", f"{gid}:{qq}", ex=max(60, GRANT_TTL_S))
    except Exception:  # noqa: BLE001
        return ""
    return code


def redeem_grant(code: str, gid: str, qq: str) -> bool:
    """在群里把短码换成本群的 10 分钟活跃态。跨群、换人、用过一次都不行。"""
    client = _client()
    if client is None:
        return False
    key = f"{GRANT_KEY}{(code or '').strip().upper()}"
    try:
        raw = client.get(key)
    except Exception:  # noqa: BLE001
        return False
    if not raw:
        return False
    stored_gid, _, stored_qq = str(raw).partition(":")
    if stored_gid != str(gid) or stored_qq != str(qq):
        return False
    try:
        client.delete(key)   # 单次：换到的活跃态已经写进 gate，码本身没必要留着
    except Exception:  # noqa: BLE001
        pass
    _unlock(f"group:{gid}", "admin")
    return True


def triggers_path() -> Path:
    raw = (os.environ.get("BOT_TRIGGERS_PATH") or "").strip()
    return Path(raw) if raw else TRIGGERS_PATH


def triggers() -> list[str]:
    """二级口令词表。文件坏了/没有就用默认的那个——比「谁也解锁不了」好些。"""
    try:
        data = json.loads(triggers_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return list(DEFAULT_TRIGGERS)
    words = data.get("words") if isinstance(data, dict) else data
    if not isinstance(words, list):
        return list(DEFAULT_TRIGGERS)
    return [str(w).strip() for w in words if str(w).strip()]


def set_triggers(words: list[str]) -> None:
    """原子替换着写：先写同目录的临时文件再 `replace`，**只需要目录可写**。

    直接 `write_text` 要求「那个文件本身可写」，而它在宿主上是 root 建的 0644，
    容器里跑的是 uid 10001——实测真机报 `PermissionError: [Errno 13] Permission
    denied: '/srv/config/bot-triggers.json'`。目录权限不进 Git（Git 不存目录位），
    所以把 `config/` 给 777 一次就够，之后每次 git merge 都不会把这件事重置回去。
    """
    path = triggers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"words": words}, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def admin_passphrase() -> str:
    return (os.environ.get("BOT_ADMIN_PASSPHRASE") or "").strip()


def _same(a: str, b: str) -> bool:
    """定长比较。口令是秘密，别用 `==` 给它一个按字节猜的计时旁路。"""
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _admin_manage(text: str) -> str | None:
    """已解锁一级时，`口令 列表 / 口令加 <词> / 口令删 <词>` 改二级口令。None＝不是管理命令。"""
    if not text.startswith("口令"):
        return None
    body = text[len("口令"):].lstrip(":： ").strip()
    words = triggers()
    if not body or body in ("列表", "list"):
        return ("二级口令：" + ("、".join(words) if words else "（空——没有二级口令，命令只能靠一级解锁）")
                + "\n改法：口令加 <词> / 口令删 <词>")
    head, _, rest = body.partition(" ")
    head, rest = head.rstrip(":："), rest.strip()
    try:
        if head in ("加", "add") and rest:
            if rest in words:
                return f"「{rest}」已经在里面了。"
            set_triggers(words + [rest])
            return "加好了，现在二级口令：" + "、".join(triggers())
        if head in ("删", "remove", "del") and rest:
            if rest not in words:
                return f"「{rest}」不在列表里。"
            kept = [w for w in words if w != rest]
            set_triggers(kept)
            return ("删好了，现在二级口令：" + "、".join(kept)) if kept else \
                "删好了，二级口令现在是空的——命令只能靠一级口令解锁。"
    except OSError as exc:
        return f"写不进 {triggers_path()}：{type(exc).__name__}: {exc}"
    return "没看懂。会的是：口令列表 / 口令加 <词> / 口令删 <词>"


def remember_command(ev: dict, reply_text: str) -> None:
    """命令结果也进聊天记忆——「命令被聊天包含」的落点就在这一句。"""
    chat = chat_key(ev)
    remember(chat, "user", (ev.get("text") or "").strip())
    remember(chat, "bot", reply_text[:400])


def route(ev: dict) -> tuple[str, str]:
    """私聊的第一道分流：`("chat"|"command"|"reply", 直接要说的话)`。

    聊天是唯一的入口，命令藏在口令后面。两种用法都支持：先发一次口令解锁 30 分钟，
    或者当场写成「执行 /status」。解锁状态存 Redis（`wat:bot:gate:<chat>`），
    所以机器重启就回到锁着——那正是我们要的保守方向。

    **口令本身不进历史**：只记一句「已解锁」。Redis 里躺明文口令没有意义，
    而历史会被拼进下一次 prompt 再发给模型。
    """
    text = (ev.get("text") or "").strip()
    chat = chat_key(ev)
    if not text:
        return ("reply", bot_onebot.MEDIA_HINT if ev.get("media") else "（我没看到文字）")
    if text.lower() in ("/reset", "／reset", "/help", "／help"):
        return ("command", "")  # 这两条是「关于聊天自己」的，永远裸着能用

    admin = admin_passphrase()
    level = gate(chat)
    words = triggers()
    minutes = unlock_minutes()

    if admin and _same(text, admin):
        _unlock(chat, "admin")
        return ("reply", f"管理员口令正确，{minutes:g} 分钟内可以改二级口令："
                         "口令列表 / 口令加 <词> / 口令删 <词>。")
    if text in words:
        _unlock(chat, "admin" if level == "admin" else "cmd")
        return ("reply", f"口令正确，{minutes:g} 分钟内直接发命令就行"
                         f"（也可以「{words[0]} /status」这样带口令）。")
    if level == "admin":
        said = _admin_manage(text)
        if said is not None:
            return ("reply", said)

    for word in words:  # 当场带口令：「执行 /status」
        if text.startswith(word) and len(text) > len(word):
            rest = text[len(word):].lstrip(":：,， ").strip()
            if rest and (bot_onebot.is_command(rest)
                         or bot_onebot.parse_command(rest)[0] != "help"):
                _unlock(chat, "admin" if level == "admin" else "cmd")
                ev["text"] = rest  # 下游按命令解析；历史里记的是干净的那一条
                return ("command", "")

    if bot_onebot.is_command(text):
        if level:
            return ("command", "")
        if words:
            return ("reply", f"这条是命令，得先解锁：先单独发一次口令，"
                             f"或者写成「{words[0]} /status」这样。")
        return ("reply", "这条是命令，但现在没有二级口令，解锁不了——先让管理员加一个。")
    return ("chat", "")


# ------------------------------------------------------------------ 两道闸


def rate_seconds() -> int:
    """群聊限速的秒数。写错就退回默认，别在消息线程里抛。"""
    try:
        return max(0, int(os.environ.get("BOT_CHAT_RATE_SECONDS") or DEFAULT_RATE_SECONDS))
    except (TypeError, ValueError):
        return DEFAULT_RATE_SECONDS


def rate_limited(chat: str, kind: str = "group") -> bool:
    """群聊 5 秒一条；**白名单私聊不限速**。

    为什么只拦群聊：私聊在 `bot_onebot.allowed()` 那一步就只放行 `BOT_ALLOWED_QQ` 里的人了，
    那条闸挡的是陌生人；同一个人跟自己说话不该被计时。群是另一回事——群成员不受白名单
    控制，@ 一下就花一次钱，所以群聊保留限速。默认 kind 取 "group"（保守：不传参数的调用
    按会被刷的那种对待）。
    """
    if kind != "group":
        return False
    seconds = rate_seconds()
    if seconds <= 0:
        return False
    client = _client()
    if client is None:
        return False
    try:
        return not client.set(_rate_key(chat), "1", nx=True, ex=seconds)
    except Exception:  # noqa: BLE001
        return False  # 闸坏了就放行，比把人锁在外面强


def spent_today() -> float:
    client = _client()
    if client is None:
        return 0.0
    try:
        return float(client.get(_spend_key()) or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def add_spend(usd: float) -> None:
    if not usd or usd <= 0:
        return
    client = _client()
    if client is None:
        return
    try:
        client.incrbyfloat(_spend_key(), usd)
        client.expire(_spend_key(), 2 * 24 * 3600)
    except Exception:  # noqa: BLE001
        pass


def budget_left() -> float:
    limit = float(os.environ.get("BOT_CHAT_DAILY_USD") or DEFAULT_DAILY_USD)
    return limit - spent_today()


# 大脑那条路的钱在 DSH 自己的账本里（usage-ledger.json），美元数在 app 这边算不出来，
# 所以不套美元闸，只数条数——够挡住「一个人跟它聊了一整天」。
def _brain_key() -> str:
    return f"wat:bot:brain:{datetime.date.today().isoformat()}"


def brain_msgs_left() -> int:
    limit = int(os.environ.get("BOT_BRAIN_DAILY_MSGS") or DEFAULT_BRAIN_MSGS)
    client = _client()
    if client is None:
        return limit  # 闸坏了放行：记忆和回复比限额重要
    try:
        return limit - int(float(client.get(_brain_key()) or 0))
    except Exception:  # noqa: BLE001
        return limit


def add_brain_msg() -> None:
    client = _client()
    if client is None:
        return
    try:
        client.incr(_brain_key())
        client.expire(_brain_key(), 2 * 24 * 3600)
    except Exception:  # noqa: BLE001
        pass


# 群聊额度（B 批 #9 的第一版）：**每个群一个独立池**，白天不跟私聊抢。
# 为什么必须独立：私聊那 200 条是「她答应你的事」，群里聊得再欢也不该把它花掉；
# 反过来群里的上限要低得多——群里高频回话是拿小号换封号，这是硬上限不是体验参数。
DEFAULT_GROUP_MSGS = 30


def _group_key(group: str) -> str:
    return f"wat:bot:groupmsgs:{group}:{datetime.date.today().isoformat()}"


def group_msgs_left(group: str) -> int:
    limit = int(os.environ.get("BOT_GROUP_DAILY_MSGS") or DEFAULT_GROUP_MSGS)
    client = _client()
    if client is None:
        return limit  # 闸坏了放行：跟私聊同一条原则
    try:
        return limit - int(float(client.get(_group_key(group)) or 0))
    except Exception:  # noqa: BLE001
        return limit


def add_group_msg(group: str) -> None:
    client = _client()
    if client is None:
        return
    try:
        client.incr(_group_key(group))
        client.expire(_group_key(group), 2 * 24 * 3600)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ 写命令去重


def dup_seconds() -> float:
    """同一个写命令打同一个目标，隔多少秒才算「又来一次」。<=0 表示关掉这道闸。"""
    try:
        return max(0.0, float(os.environ.get("BOT_DUP_SECONDS") or DEFAULT_DUP_SECONDS))
    except (TypeError, ValueError):
        return float(DEFAULT_DUP_SECONDS)


def needs_guard(cmd: str) -> bool:
    """只有会改状态的命令才拦。`/status`、`/tasks` 这类读命令永远不拦。"""
    return cmd in WRITE_CMDS


def dup_key(ev: dict, cmd: str, args: list[str]) -> str:
    target = args[0] if args else "-"
    return f"wat:bot:dup:{ev['qq']}:{cmd}:{target}"


def write_guard(ev: dict, cmd: str, args: list[str]) -> str | None:
    """写命令的去重闸：返回 None = 放行；返回字符串 = 别执行，直接把这句话回给用户。

    拦的是「手抖连发两次」：急停两次会插两根旗子、恢复两次会互相抵消，
    而面板上双击插两根旗子是同源的病。判据是「同一个人 + 同一个命令 + 同一个目标」，
    所以 `/kill 3` 之后 `/kill 4` 照常执行——那是另一件事。

    闸坏了（redis 连不上、值写不进去）一律放行：宁可重复执行，也别让人在急停时被拦住。
    """
    if ev.get("readonly"):
        return None  # 只读群的写命令会被 answer() 挡下，别在这里把去重键空烧掉
    seconds = dup_seconds()
    if seconds <= 0 or not needs_guard(cmd):
        return None
    client = _client()
    if client is None:
        return None
    try:
        fresh = client.set(dup_key(ev, cmd, args), "1", nx=True, ex=max(1, int(round(seconds))))
    except Exception:  # noqa: BLE001
        return None
    if fresh:
        return None
    target = args[0] if args else ""
    return f"{cmd} {target}".strip() + f" 刚发过，{seconds:g} 秒内只做一次。真要再来一遍，等一下再发。"


# ------------------------------------------------------------------ 回复


def persona() -> str:
    try:
        text = PERSONA_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    return text or FALLBACK_PERSONA


def render(turns: list[dict], text: str) -> str:
    """历史铺成一段话。多轮不靠 messages 数组，靠这里——`agent.ask` 只收 system+user。"""
    if not turns:
        return text
    lines = ["（之前聊过的，别复述，只当背景）"]
    for row in turns:
        who = "用户" if row.get("role") == "user" else "你"
        lines.append(f"{who}：{row['text']}")
    lines.append(f"\n用户：{text}")
    return "\n".join(lines)


def split(text: str) -> list[str]:
    """按 `SPLIT_CHARS` 切块，最多 `SPLIT_MAX` 段；最后一段带截断提示。

    先看她自己断的条（`[[分条]]`）：那是「一句一条」，跟长度无关，别再按字数切碎。
    """
    body = (text or "").strip()
    if not body:
        return []
    if SPLIT_MARK in body:
        parts = [p.strip() for p in body.split(SPLIT_MARK)]
        parts = [p for p in parts if p]
        if len(parts) > SPLIT_MAX:
            # 多出来的并回最后一条，别悄悄丢她说的话
            parts = parts[: SPLIT_MAX - 1] + ["\n".join(parts[SPLIT_MAX - 1:])]
        chunks: list[str] = []
        for part in parts:
            if len(part) <= SPLIT_CHARS:
                chunks.append(part)
            else:
                chunks.extend(_by_length(part))
        return chunks[:SPLIT_MAX]
    return _by_length(body)


def _by_length(body: str) -> list[str]:
    """纯长度切：一条超过 `SPLIT_CHARS` 才切，最多 `SPLIT_MAX` 段。"""
    if len(body) <= SPLIT_CHARS:
        return [body]
    chunks = [body[i:i + SPLIT_CHARS] for i in range(0, len(body), SPLIT_CHARS)]
    if len(chunks) > SPLIT_MAX:
        chunks = chunks[:SPLIT_MAX]
        chunks[-1] = chunks[-1][: SPLIT_CHARS - 12] + "\n…（先说到这）"
    return chunks


def poke_window() -> int:
    """一串「连续戳」算多久之内（`BOT_POKE_WINDOW_SECONDS`，默认 120 秒）。"""
    raw = os.environ.get("BOT_POKE_WINDOW_SECONDS") or POKE_WINDOW_SECONDS
    try:
        return max(1, int(float(raw)))
    except (TypeError, ValueError):
        return POKE_WINDOW_SECONDS


def poke_max() -> int:
    """一串里最多回几下（`BOT_POKE_MAX`，默认 5）。超过就翻脸。"""
    raw = os.environ.get("BOT_POKE_MAX") or POKE_MAX
    try:
        return max(1, int(float(raw)))
    except (TypeError, ValueError):
        return POKE_MAX


def _poke_count_key(chat: str) -> str:
    return f"wat:bot:poke:count:{chat}"


def _poke_silent_key(chat: str) -> str:
    return f"wat:bot:poke:silent:{chat}"


def _poke_step(chat: str) -> tuple[int, bool]:
    """记这一次戳 → 返回（这一串里的第几次, 现在是不是已经「不理你」了）。

    Redis 挂了就当成「第一下」：宁可多回一句，也别让「叫你没反应」。
    """
    client = _client()
    if client is None:
        return 1, False
    try:
        if client.get(_poke_silent_key(chat)):
            return 0, True
        key = _poke_count_key(chat)
        times = int(client.incr(key))
        client.expire(key, poke_window())
        return times, False
    except Exception:  # noqa: BLE001
        return 1, False


def _poke_is_silent(chat: str) -> bool:
    client = _client()
    if client is None:
        return False
    try:
        return bool(client.get(_poke_silent_key(chat)))
    except Exception:  # noqa: BLE001
        return False


def _poke_shut(chat: str) -> None:
    """把「不理你」挂上，窗口一到自动解除（不然一次手贱就永久哑了）。"""
    client = _client()
    if client is None:
        return
    try:
        client.set(_poke_silent_key(chat), "1", ex=poke_window())
        client.delete(_poke_count_key(chat))
    except Exception:  # noqa: BLE001
        pass


def _poke_lock(chat: str) -> "threading.Lock":
    """同一个人的戳串行处理（见 `poke()` 的说明）。进程内锁就够：app 是单进程多线程。"""
    with _POKE_LOCKS_GUARD:
        return _POKE_LOCKS.setdefault(chat, threading.Lock())


def reset_poke_streak(chat: str) -> None:
    """正常聊过一句就把戳的计数与「不理你」都清掉（用户要求：聊过天就重置计数）。

    为什么连静默一起清：既然对方换了方式好好说话，就不该还端着「不理你」——
    拿聊天来解静默，比让他干等 120 秒更像人。命令与戳本身不经过这里。
    """
    client = _client()
    if client is None:
        return
    try:
        client.delete(_poke_count_key(chat), _poke_silent_key(chat))
    except Exception:  # noqa: BLE001
        pass


SEEN_TTL = 600


def mark_seen(message_id) -> bool:
    """同一条消息只处理一次 → `True` 表示「第一次见，可以回」（M3.22 去重）。

    真机撞到过：app 重启的那十几秒里，NapCat 会把积压的上报重发一遍，
    于是同一句话她答了两遍（日志里两条一模一样的 `发送 ->`）。按 message_id 挡一道，
    TTL 只留 10 分钟——挡的是重发，不是「他隔一会儿又说了一遍同样的话」。
    没有 message_id（例如戳一戳）或 Redis 连不上时一律放行。
    """
    if not message_id:
        return True
    client = _client()
    if client is None:
        return True
    try:
        return bool(client.set(f"wat:bot:seen:{message_id}", "1", nx=True, ex=SEEN_TTL))
    except Exception:  # noqa: BLE001 —— 闸坏了就照常回，不能因为去重把人晾着
        return True


def poke(ev: dict) -> str | None:
    """被戳一下 → 一句回话；返回 `None` 表示**这次不回应**（M3.18）。

    用户定下的规矩（原话：「每一下都想一句，但连续超过五次就回不理你了，随后不回应戳一戳」）：
    - 一串里前 `BOT_POKE_MAX`（默认 5）下，**每一下都问大脑**，让它自己说；
    - 第 6 下：回一句「不理你了」，然后挂上静默；
    - 静默期内再戳：**一个字都不回**；
    - 静默 `BOT_POKE_WINDOW_SECONDS`（默认 120 秒）后自动解除——不然一次手贱就永久哑了；
    - 中途**正常聊过一句**就全部清零（`reset_poke_streak`），不用等窗口走完。

    其余取舍：戳不进聊天历史（「（戳了戳你）」写进历史会让下一轮聊天莫名接话）；
    问大脑失败/额度用完/回了空白，都退回固定的 `bot_onebot.poke_reply()`，不沉默。
    同一个人的戳**串行处理**：连戳五下时，五句话必须按顺序一句句到，不能因为并行而乱序
    或者被后来的「不理你了」挤掉（真机踩过：三句之后直接跳到翻脸）。
    """
    chat = chat_key(ev)
    with _poke_lock(chat):
        times, silent = _poke_step(chat)
        if silent:
            return None
        limit = poke_max()
        if times > limit:
            _poke_shut(chat)
            return POKE_ANNOYED
        if not brain.ready() or budget_left() <= 0 or brain_msgs_left() <= 0:
            return bot_onebot.poke_reply()
        try:
            out = brain.ask(chat, POKE_PROMPT, from_qq=str(ev.get("qq") or ""))
        except Exception as exc:  # noqa: BLE001
            log.warning("戳一下没想出来，用固定句：%s: %s", type(exc).__name__, exc)
            return bot_onebot.poke_reply()
        add_brain_msg()
        if _poke_is_silent(chat):
            # 串行之后基本走不到这里；留着兜底：静默已经生效，这句就不再发。
            return None
        said = bot_segments.strip(out.get("reply") or "").strip()
        return said or bot_onebot.poke_reply()


def _sticker_index() -> list[str]:
    """她能发的表情卡片清单（名字｜情绪｜什么时候用）。读不到就当没有，不影响聊天。"""
    try:
        return sticker_lib.index_lines()
    except Exception as exc:  # noqa: BLE001 —— 清单坏了只是没图发，不能拖垮回复
        log.warning("表情清单读不出来：%s: %s", type(exc).__name__, exc)
        return []


def reply(ev: dict) -> str:
    """一条聊天消息 → 一段要发回去的话。失败也返回人话，不抛。"""
    text = (ev.get("text") or "").strip()
    if not text:
        # 只有语音/文件/表情的消息文字是空的。放它进模型等于花一次钱问一句空话，
        # 还得不出一句像样的答复；沉默又像 bot 挂了，所以回一句固定的提示。
        # 私聊的图不走这里：`bot_media.prepare()` 已经把落盘路径拼进 `text`。
        return bot_onebot.MEDIA_HINT if ev.get("media") else "（我没看到文字）"

    chat = chat_key(ev)
    # 群聊：是谁说的要带下去（`from`），并且拼进给模型看的那句话里。
    # 拼在**交给大脑这一层**，不是发出去那一层——后缀/前缀发到群里就成了 bug。
    from_qq = str(ev.get("qq") or "") if ev.get("kind") == "group" else ""
    if from_qq:
        who = (ev.get("sender_name") or "").strip() or from_qq
        text = f"{who}({from_qq}): {text}"
    # 好好聊了一句 = 这一串戳到此为止：计数清零、静默解除（用户定的规矩）。
    reset_poke_streak(chat)
    if rate_limited(chat, ev.get("kind", "group")):
        return f"慢点，{rate_seconds()} 秒一条。"

    if budget_left() <= 0:
        return "今天的聊天额度用完了（BOT_CHAT_DAILY_USD）。要查系统照旧发 /help。"

    # 群聊独立池（#9）：用完就明说一句，然后这一轮不再花大脑的钱。
    if ev.get("kind") == "group" and group_msgs_left(str(ev.get("group") or "")) <= 0:
        return "今天在这个群说得够多了（BOT_GROUP_DAILY_MSGS），明天再聊。"

    if brain.ready():
        if brain_msgs_left() <= 0:
            return "今天跟我聊得够多了（BOT_BRAIN_DAILY_MSGS），明天再接着聊。要查系统照旧发 /help。"
        try:
            out = brain.ask(chat, text, from_qq=from_qq, unlocked=bool(gate(chat)),
                            stickers=_sticker_index())
        except Exception as exc:  # noqa: BLE001 —— 大脑挂了也别让聊天整个消失
            log.warning("大脑没答上来，退回 app 内单轮：%s: %s", type(exc).__name__, exc)
        else:
            answer = out["reply"]
            add_brain_msg()
            if ev.get("kind") == "group":
                add_group_msg(str(ev.get("group") or ""))
            # 延迟埋点：一条日志看完整链路（app 收图/取图那段在 bot_media 里另记）。
            t = out.get("timing") or {}
            log.info(
                "brain 答完 total=%sms spawn=%sms boot=%sms first=%sms rounds=%s replies=%d",
                out.get("ms"),
                t.get("spawn"),
                t.get("boot"),
                t.get("first"),
                t.get("rounds"),
                len(answer),
            )
            # 记忆不在 Redis 了：大脑自己写 brain/memory/journal，会话在 DSH 那边。
            # 这里只留一句「刚才聊过」，好让老路万一被切回来时不至于完全失忆。
            remember(chat, "user", text)
            remember(chat, "bot", answer)
            return answer

    try:
        content, call = agent.ask(CHAT_TIER, persona(), render(history(chat), text))
    except Exception as exc:  # noqa: BLE001 —— 回复里报错，不要 500 让 NapCat 重试
        return f"{FAILED}：{type(exc).__name__}: {str(exc)[:200]}"

    add_spend(getattr(call, "cost_usd", 0) or 0)
    if ev.get("kind") == "group":
        add_group_msg(str(ev.get("group") or ""))
    answer = (content or "").strip() or "（我没想出该说什么）"
    remember(chat, "user", text)
    remember(chat, "bot", answer)
    return answer
