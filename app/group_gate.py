"""群聊投递过滤（群聊 B 批 #7 的骨架）。

一群人在一个房间里说话，她不该每句都接——每接一句都花钱、都留历史、都可能被当成刷屏。
所以「投不投递」在进 `/ask` **之前**判：不投递 = 不进历史、不花一分钱。这既是省钱也是防污染。

三类放行（外加一条「醒着才放」）：

| 情况 | 为什么放行 |
|---|---|
| `at_bot` | 有人点名，最常见也最明确 |
| 带 `reply` 段（引用） | 有人在回某条消息，通常是在跟人对话，沉默会显得听不懂 |
| 大名 / 叫法出现 | 「妲霏雨」「老张」这种叫名字，等价于点名 |
| 醒着 + 带问句 | 刚被 @ 过的窗口里（`group_state`），问句算接着说；窗口外不问不答 |

**保守是刻意的**：过滤错了的代价是「她在群里显得聋」，不过滤错的代价是「她插嘴」——
后者在群里更贵（封号、被人骂、把别人的话题搅乱）。要「参与感」得先有观察窗数据。

叫法的精确匹配（`老张飞起来了` 不算叫「老张」）最终要由插件的 `matchesAlias` 说了算，
这里先做边界匹配的近似版，等它导出 `readAliases`/`matchesAlias` 再换实现——**不要在两边各写一份**。
"""

from __future__ import annotations

import time

from . import brain, group_state

BIG_NAME = "妲霏雨"  # 她的大名：名字出现就等价于点名
# 叫法两侧的边界：空格、@、标点。中文没有空格，所以「老张你好」这种紧贴的也算——
# 代价是「老张飞起来了」会误判（那其实是张飞），这一点等插件的 matchesAlias 来修。
_BOUNDARY = set(" \t\n@，,。.！!？?、:：;；~～…()（）[]【】{}<>\"'“”‘’/\\|+-_*#")
_ALIAS_TTL = 300
_alias_cache = {"at": float("-inf"), "value": {}}


def aliases() -> dict:
    """QQ 号 → 叫法列表。读不到就是 `{}`（= 只认 @、引用与大名）。"""
    now = time.monotonic()
    if now - _alias_cache["at"] > _ALIAS_TTL:
        _alias_cache["at"] = now
        try:
            rows = brain.aliases()
        except Exception:  # noqa: BLE001 - 叫法读不到就少认几种叫法，不能把回话弄崩
            rows = {}
        _alias_cache["value"] = rows if isinstance(rows, dict) else {}
    return _alias_cache["value"]


def _mentions(text: str, names) -> bool:
    """`names` 里有没有哪个名字，在文本里是「贴着边界」出现的。"""
    if not text or not names:
        return False
    for name in names:
        if not name:
            continue
        start = 0
        while True:
            at = text.find(name, start)
            if at < 0:
                break
            before = text[at - 1] if at > 0 else " "
            after = text[at + len(name)] if at + len(name) < len(text) else " "
            if before in _BOUNDARY and (after in _BOUNDARY or not after.isascii()):
                return True
            start = at + 1
    return False


def called(text: str) -> bool:
    """有人叫了她的名字（大名或任何一个人的叫法）。"""
    names = [BIG_NAME]
    for calls in aliases().values():
        names.extend(calls or [])
    return _mentions(text, names)


def should_deliver(ev: dict) -> tuple[bool, str]:
    """这条群消息要不要投给大脑。返回 `(投不投, 理由)`，理由是给日志看的。

    私聊永远投（白名单在入站那一步已经把人卡住了）。
    """
    if ev.get("kind") != "group":
        return True, "private"
    text = str(ev.get("text") or "")
    if ev.get("at_bot"):
        return True, "at"
    if ev.get("quotes"):
        # 有人在用「回复」接话。这里只能看到被引用消息的 id，查不出是谁说的话，
        # 所以一律放行——代价是一句，收益是「不会把别人的对话当成空气」。
        return True, "reply"
    if called(text):
        return True, "called"
    if group_state.awake(ev.get("group") or "") and _asks(text):
        return True, "awake-question"
    return False, "not-called"


def _asks(text: str) -> bool:
    return "？" in text or "?" in text


def state() -> dict:
    """给面板/诊断看的一行：叫法几条、哪些号。不带内容。"""
    rows = aliases()
    return {
        "ok": True,
        "people": len(rows),
        "aliases": sum(len(v or []) for v in rows.values()),
    }
