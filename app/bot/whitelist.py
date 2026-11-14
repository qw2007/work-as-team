"""谁能跟她说话：白名单的**唯一读口**与唯一写口。

以前这两行只活在 `.env`（`BOT_ALLOWED_QQ` / `BOT_ALLOWED_GROUPS`），加一个人要 ssh 上
VPS 改文件再 `up -d` —— 而重建 app 会把正在跑的任务判成「进程重启中断」。为了加个群
赔一个任务，不对等，所以搬进 `settings` 表（**库优先、env 兜底**，和 `INTAKE_ENABLED`
那几个开关同一套语义）。

三条边界，写在这里是因为它们都不是技术限制，而是**决定**：

1. **写入口只有一个：私聊 + 一级管理员口令**（`BOT_ADMIN_PASSPHRASE`），不接受二级「执行」。
   白名单是「谁可以跟她说话」的最外层那道闸；把它挂在一句可以被转发的口令后面，等于留了
   一条自我扩权的路——拿到二级口令的人先把自己加进来，再拿二级口令做别的事。
2. **不能删掉自己，私聊名单不能清空**。清空之后连命令都进不来，只能 ssh 修机器。
3. **每次改动都落 `events`**（`kind=whitelist.change`）：谁改的、从什么改成什么。
   没有这条，白名单就是那种「某天忽然多了个号、谁也说不清什么时候加的」的东西。

这两个键**不进** `settings.WHITELIST`：面板那条 `PUT /api/config/switch` 碰不到它们，
少一个写入口就是少一条要审计的路。
"""

from __future__ import annotations

import logging
import re

import time

from .. import bus, db
from . import api_client

log = logging.getLogger("uvicorn.error")

KEY_QQ = "BOT_ALLOWED_QQ"
KEY_GROUPS = "BOT_ALLOWED_GROUPS"

# 榜单名 → 库里那个键。命令里用短名（qq / 群），数据库里保留原来的键名，
# 这样 `.env` 里已经配好的值不用搬家。
KINDS = {"qq": KEY_QQ, "群": KEY_GROUPS, "group": KEY_GROUPS, "groups": KEY_GROUPS}

_NUMBER = re.compile(r"^\d{5,12}$")


def _split(raw: str) -> list[str]:
    """逗号（或空白）分隔 → 去重保序的一串号码。空值给空列表。"""
    out: list[str] = []
    for piece in re.split(r"[,\s]+", (raw or "").strip()):
        piece = piece.strip()
        if piece and piece not in out:
            out.append(piece)
    return out


CACHE_TTL = 60.0
_SNAP: dict = {"at": 0.0, "qq": [], "groups": [], "qq_source": "", "group_source": ""}


def _split_lines(values) -> list[str]:
    out: list[str] = []
    for value in values or []:
        for piece in _split(str(value)):
            if piece not in out:
                out.append(piece)
    return out


def _snapshot() -> dict:
    """名单快照，`GET /v1/bot/whitelist`，缓存 60 秒。

    入站闸每句话都要读它：不缓存就是每条消息一次 HTTP；缓存 60 秒意味着
    「刚加的人」最多晚一分钟能说话——比每条消息多 2ms 划算。
    读不到就继续用上一次的名单（从来没读到过则空 = 谁都不放行，fail closed）。
    """
    now = time.monotonic()
    if _SNAP["at"] and now - _SNAP["at"] < CACHE_TTL:
        return _SNAP
    _SNAP["at"] = now
    try:
        got = api_client.get("/v1/bot/whitelist")
    except Exception as exc:  # noqa: BLE001
        log.warning("读 /v1/bot/whitelist 失败，继续用上一次的名单：%s: %s",
                    type(exc).__name__, exc)
        return _SNAP
    state = got.get("state") or {}
    _SNAP["qq"] = _split_lines(got.get("qq"))
    _SNAP["groups"] = _split_lines(got.get("groups"))
    _SNAP["qq_source"] = str(state.get("qq_source") or "")
    _SNAP["group_source"] = str(state.get("group_source") or "")
    return _SNAP


def _invalidate() -> None:
    _SNAP["at"] = 0.0


def _read(key: str) -> list[str]:
    """读名单：只从 `/v1/bot/whitelist` 的快照里取，不再摸库。"""
    snap = _snapshot()
    return list(snap["qq"] if key == KEY_QQ else snap["groups"])


def qqs() -> list[str]:
    return _read(KEY_QQ)


def groups() -> list[str]:
    return _read(KEY_GROUPS)


def qq_text() -> str:
    """给 `bot_onebot.allowed()` 的原始形态（它本来就吃逗号串）。"""
    return ",".join(qqs())


def group_text() -> str:
    return ",".join(groups())


def _source(key: str) -> str:
    """这个名字是从哪来的：库（谁改的）/ env / 空。只给 `/白名单` 的回复用。"""
    snap = _snapshot()
    text = snap["qq_source"] if key == KEY_QQ else snap["group_source"]
    return text or "空"


def describe() -> str:
    """`/白名单` 的正文。"""
    qq_rows = qqs()
    group_rows = groups()
    lines = [
        f"私聊：{'、'.join(qq_rows) if qq_rows else '（空，谁都不理）'} · "
        f"来源 {_source(KEY_QQ)}",
        f"群：{'、'.join(group_rows) if group_rows else '（空，哪个群都不理）'} · "
        f"来源 {_source(KEY_GROUPS)}",
        "改法：白名单 加 qq <号> / 白名单 加 群 <群号> / 白名单 删 ...",
    ]
    return "\n".join(lines)


def _norm(value: str) -> str:
    number = (value or "").strip().lstrip("#")
    if not _NUMBER.match(number):
        raise ValueError(f"这不像一个 QQ 号或群号：{value!r}（要 5–12 位数字）")
    return number


def _write(key: str, rows: list[str], actor: str) -> None:
    # A4a：读已经全走 /v1，写还落库（存储搬家是 A4b，要单独定一次口径）。
    db.set_setting(key, ",".join(rows), actor=actor)
    _invalidate()


def add(kind: str, value: str, actor: str) -> str:
    """加一个号。已经在了就不写库，直接告诉人（重复写会把 `updated_by` 刷成别人）。"""
    key = KINDS.get((kind or "").strip().lower())
    if not key:
        raise ValueError(f"要说是哪张名单：qq 还是 群（收到 {kind!r}）")
    number = _norm(value)
    rows = _read(key)
    if number in rows:
        return f"{number} 已经在名单里了，没动。"
    before = list(rows)
    rows.append(number)
    _write(key, rows, actor)
    _audit(key, number, "added", before, rows, actor)
    return f"加好了：{number}。现在是 {'、'.join(rows)}"


def remove(kind: str, value: str, actor: str, caller: str = "") -> str:
    """删一个号。三条拒绝都写在这里：删自己、删到私聊空、号不在名单里。"""
    key = KINDS.get((kind or "").strip().lower())
    if not key:
        raise ValueError(f"要说是哪张名单：qq 还是 群（收到 {kind!r}）")
    number = _norm(value)
    rows = _read(key)
    if number not in rows:
        return f"{number} 本来就不在名单里，没动。"
    if key == KEY_QQ and number == (caller or "").strip():
        return "不能删掉你自己——删完这条命令就再也进不来了，只能 ssh 上机器修。"
    if key == KEY_QQ and len(rows) <= 1:
        return "私聊名单不能清空：空名单等于谁都不理，之后只能 ssh 上机器改。"
    before = list(rows)
    rows.remove(number)
    _write(key, rows, actor)
    _audit(key, number, "removed", before, rows, actor)
    tail = "" if rows else f"\n{number} 是最后一个，现在哪个群都不理了。"
    return f"删掉了：{number}。现在是 {'、'.join(rows) if rows else '（空）'}{tail}"


def _audit(key: str, number: str, action: str, before: list[str], after: list[str], actor: str) -> None:
    try:
        bus.publish(
            "whitelist.change",
            box="BOT",
            list="qq" if key == KEY_QQ else "group",
            action=action,
            number=number,
            before=",".join(before),
            after=",".join(after),
            actor=actor,
        )
    except Exception as exc:  # noqa: BLE001 —— 写不进审计也不能回滚一次已经生效的改动
        log.warning("白名单改动没写进 events：%s: %s", type(exc).__name__, exc)


def state_db() -> dict:
    """**直读库**的名单快照：只给 `/v1/bot/whitelist` 那个端点用。

    其他所有读口（`qqs()` / `groups()` / `state()`）都走 `/v1`，所以这个端点的
    实现不能再调它们——否则在 app 进程里就是「端点问自己」，永远读到空快照。
    """
    rows: dict[str, list[str]] = {}
    sources: dict[str, str] = {}
    for key in (KEY_QQ, KEY_GROUPS):
        try:
            row = db.get_setting(key)
        except Exception as exc:  # noqa: BLE001
            log.warning("直读白名单失败（%s）：%s: %s", key, type(exc).__name__, exc)
            row = None
        value = (row or {}).get("value") or ""
        rows[key] = _split(value)
        if value:
            who = (row or {}).get("updated_by") or "面板"
            sources[key] = f"库（{who} 改）"
        else:
            sources[key] = "空"
    return {
        "qq": rows[KEY_QQ],
        "groups": rows[KEY_GROUPS],
        "qq_source": sources[KEY_QQ],
        "group_source": sources[KEY_GROUPS],
    }


def state() -> dict:
    """给日志/面板日后用：两张名单的当前值与来源，不含任何密钥。"""
    return {
        "qq": qqs(),
        "groups": groups(),
        "qq_source": _source(KEY_QQ),
        "group_source": _source(KEY_GROUPS),
    }
