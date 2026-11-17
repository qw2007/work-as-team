"""群级开关：这个群能不能收到她发的图 / 语音。

三条规矩，写在这里是因为它们不在代码里显形：

1. **没有行 = 关**。默认拒绝，开是显式的事。
2. **环境变量是总闸**：`BOT_GROUP_IMAGES=0` / `BOT_GROUP_VOICE=0` 时，
   表里写开也不发——应急用，QQ 上改不动它。
3. **改了要留痕**：每次都写一条 `group.setting` 事件（谁、哪个群、改成什么、走哪条路）。
   不写账的话，一周后没人说得清「这个群为什么能发图」。

读路径**不缓存**：一次 `/v1/bot/groups` 把全表拿回来（本地 1–2 ms）。缓存曾经存在，是因为
那会儿 bot 自己读库、每条消息一条 SQL；现在读的是面板，如果还缓存，面板改完开关
要等最多 5 分钟才生效——A4b 把写搬走之后，缓存就成了「谁都不负责失效」的脏数据。
"""

from __future__ import annotations

import os
import time

from . import api_client, degraded

import logging

log = logging.getLogger("uvicorn.error")

GRANT_TTL_S = int(os.environ.get("BOT_GRANT_TTL") or 600)
VOICE_DAILY_DEFAULT = 3


def _truthy(name: str) -> bool | None:
    """环境变量三态：开 / 关 / 没设（没设才轮到库里的设置说话）。"""
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return None
    return raw in ("1", "true", "yes", "on")


_LAST: dict = {"rows": {}}


def _fetch_row(gid: int) -> dict | None:
    """群设置从 `/v1/bot/groups` 取，**每次都取**。

    读不到就沿用上一次的快照（总比把已经开的群突然关掉好）；从没读到过则「一律关」，
    与「库里没有这一行」同一个语义。
    """
    try:
        got = api_client.get("/v1/bot/groups")
        rows = {}
        for item in got.get("groups") or []:
            rows[int(item["gid"])] = {
                "images": bool(item.get("images")),
                "voice": bool(item.get("voice")),
                "voice_daily": int(item.get("voice_daily") or VOICE_DAILY_DEFAULT),
                "updated_by": item.get("updated_by") or "",
                "updated_at": item.get("updated_at"),
                # 语音用了几条由面板算（唯一实现），这里只是搬运，别在 bot 里再数一遍
                "used_today": int(item.get("used_today") or 0),
            }
        _LAST["rows"] = rows
    except Exception as exc:  # noqa: BLE001
        log.warning("读 /v1/bot/groups 失败，继续用上一次的群设置：%s: %s",
                    type(exc).__name__, exc)
        degraded.note(
            "groups",
            "读 /v1/bot/groups 失败，开关与今日用量沿用上一次（%s: %s）"
            % (type(exc).__name__, str(exc)[:120]))
    else:
        if got.get("degraded"):
            # why 优先取顶层；面板只在行里写时退到第一个降级行（两边形状不必猜）
            why = got.get("why")
            if not why:
                for item in got.get("groups") or []:
                    if isinstance(item, dict) and item.get("degraded") and item.get("why"):
                        why = item["why"]
                        break
            degraded.note(
                "groups",
                "面板说 used_today 降级（why=%s），配额按 0 已用算" % (why or "未说明"))
        else:
            degraded.clear("groups")
    return _LAST["rows"].get(int(gid))


def row(gid) -> dict:
    """这个群的设置（库里没有就是全关）。坏号一律当关。"""
    if not gid:
        return {"images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
                "updated_by": "", "updated_at": None, "used_today": 0}
    try:
        key = str(int(gid))
    except (TypeError, ValueError):
        return {"images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
                "updated_by": "", "updated_at": None, "used_today": 0}
    return _fetch_row(int(key)) or {
        "images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
        "updated_by": "", "updated_at": None, "used_today": 0,
    }


def images_allowed(gid) -> bool:
    gate = _truthy("BOT_GROUP_IMAGES")
    return gate if gate is not None else bool(row(gid)["images"])


def voice_allowed(gid) -> bool:
    gate = _truthy("BOT_GROUP_VOICE")
    return gate if gate is not None else bool(row(gid)["voice"])


def voice_quota_left(gid) -> int:
    """这个群今天还能发几条语音。

    计数只有一份实现（面板 `app/bot_store.note_voice_sent`），bot 读 `used_today` 就行。
    以前这里自己 `GET wat:bot:groupvoice:*`，与面板各数一份，最容易的数错账。
    """
    data = row(gid)
    return max(0, int(data["voice_daily"]) - int(data.get("used_today") or 0))


def note_voice_sent(gid) -> dict | None:
    """发完一条语单：让面板加一，并拿回今天的账。

    失败只记 warning 并返回 None——这条语音已经发出去了，计数少一条比让整条链路
    变成异常好；但**不静默**：面板那边 `degraded` 与这里的 warning 至少有一处留痕。
    """
    if not gid:
        return None
    try:
        got = api_client.post(f"/v1/bot/groups/{int(gid)}/voice-sent", {"actor": "bot"})
    except Exception as exc:  # noqa: BLE001
        log.warning("语音计数没记上（发是发出去了）：%s: %s", type(exc).__name__, exc)
        degraded.note("voice", "语音计数没记上（%s: %s）" % (type(exc).__name__, str(exc)[:100]))
        return None
    if got.get("degraded"):
        degraded.note(
            "voice",
            "面板记语音时降级（why=%s），今天已用按 %s 算"
            % (got.get("why") or "未说明", got.get("used_today")))
    else:
        degraded.clear("voice")
    return got


def set(gid: int, *, images: bool | None = None, voice: bool | None = None,
        voice_daily: int | None = None, actor: str = "", via: str = "") -> dict:
    """改设置：写走 `/v1/bot/groups`（表归面板，bot 不持库凭据）。"""
    body: dict = {"gid": int(gid), "actor": actor, "via": via or "bot"}
    if images is not None:
        body["images"] = bool(images)
    if voice is not None:
        body["voice"] = bool(voice)
    if voice_daily is not None:
        body["voice_daily"] = int(voice_daily)
    api_client.post("/v1/bot/groups", body, idempotent=True)
    invalidate(gid)
    return row(gid)


def invalidate(gid: int | None = None) -> None:
    """丢掉上一次快照（bot 自己写完时调；面板不再跨进程替它失效）。

    A4b 之后面板直接读库、没有行缓存，所以这里只在 bot 进程内用；保留函数名是为了
    调用方不用改，也方便以后要是真加了缓存，失效策略仍在这一处。
    """
    if gid is None:
        _LAST["rows"] = {}
    else:
        _LAST["rows"].pop(int(gid), None)


def master() -> dict:
    """总闸现在是哪种状态：`on` / `off` / `follow`（跟随库里的逐群开关）。"""
    def _state(name: str) -> str:
        gate = _truthy(name)
        return "follow" if gate is None else ("on" if gate else "off")

    return {"images": _state("BOT_GROUP_IMAGES"), "voice": _state("BOT_GROUP_VOICE")}


def all_rows() -> list[dict]:
    """所有群设置（含今天语音用了几条）。只走 `/v1/bot/groups`。

    A4 之后 bot 不持库凭据：一行都读不到就返回空表，页面显示「没有配置过」。
    """
    try:
        data = api_client.get("/v1/bot/groups")
        rows = data.get("groups") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("读 /v1/bot/groups 失败，群设置当作空表：%s: %s", type(exc).__name__, exc)
        return []
    out = []
    for item in rows:
        daily = int(item.get("voice_daily") or VOICE_DAILY_DEFAULT)
        out.append({
            "gid": int(item.get("gid")),
            "images": bool(item.get("images")),
            "voice": bool(item.get("voice")),
            "voice_daily": daily,
            "updated_by": item.get("updated_by") or "",
            "updated_at": item.get("updated_at") or "",
            "used_today": int(item.get("used_today") or 0),
        })
    return out
def describe(gid) -> str:
    data = row(gid)
    used = int(data.get("used_today") or 0)
    who = data["updated_by"] or "没人改过"
    return (f"群 {gid}：图 {'开' if data['images'] else '关'} · "
            f"语音 {'开' if data['voice'] else '关'}"
            f"（今天已用 {used}/{data['voice_daily']} 条）\n"
            f"最近改动：{who}")


__all__ = ["row", "images_allowed", "voice_allowed", "voice_quota_left",
           "note_voice_sent", "set", "describe", "GRANT_TTL_S"]
