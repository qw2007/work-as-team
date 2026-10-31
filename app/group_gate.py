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

叫法的精确匹配（`老张飞起来了` 不算叫「老张」）由插件的 `matchesAlias` 说了算，
我们只发一次 `POST /alias-match`——**不要在两边各写一份正则**，那正是这个文件原来那版近似
（`_mentions`）漏判的原因；2026-10-31 插件导出后已删掉。
"""

from __future__ import annotations

import logging
import time

from . import brain, group_state

log = logging.getLogger(__name__)

BIG_NAME = "妲霏雨"  # 她的大名：作为「一个叫法」交给插件判（2026-10-31 起不再本地 in）
_ALIAS_TTL = 300
_alias_cache = {"at": float("-inf"), "value": {}}
_fallback_logged = {"at": False}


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


def _asks(text: str) -> bool:
    return "？" in text or "?" in text


def called(text: str) -> bool:
    """有人叫了她的名字（大名，或任何一个人被叫过的叫法）。

    **判定只在插件里**：大名也当成一个叫法传过去（`matchesAlias` 对它一样走边界判断，
    「妲霏雨飞起来了」不会被误判成点名）。本地留一句 `in`，只在问不到插件时兜底——
    brain 一挂就谁叫都不理，那是把「少说话」做成了「聋掉」。
    """
    text = text or ""
    rows = aliases()
    names = [BIG_NAME] + [n for row in rows.values() for n in (row or [])]
    hits = brain.alias_matches(text, names)
    if hits is None:
        if not _fallback_logged["at"]:
            _fallback_logged["at"] = True
            log.info("叫法匹配问不到 brain，先只认她自己的名字（%s）", BIG_NAME)
        return BIG_NAME in text
    return bool(hits)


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


def state() -> dict:
    """给面板/诊断看的一行：叫法几条、哪些号。不带内容。"""
    rows = aliases()
    return {
        "ok": True,
        "people": len(rows),
        "aliases": sum(len(v or []) for v in rows.values()),
    }
