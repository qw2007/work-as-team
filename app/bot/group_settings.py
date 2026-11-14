"""群级开关：这个群能不能收到她发的图 / 语音。

三条规矩，写在这里是因为它们不在代码里显形：

1. **没有行 = 关**。默认拒绝，开是显式的事。
2. **环境变量是总闸**：`BOT_GROUP_IMAGES=0` / `BOT_GROUP_VOICE=0` 时，
   表里写开也不发——应急用，QQ 上改不动它。
3. **改了要留痕**：每次都写一条 `group.setting` 事件（谁、哪个群、改成什么、走哪条路）。
   不写账的话，一周后没人说得清「这个群为什么能发图」。

读路径带 300 秒缓存（与 `group_state` 同族）；写之后主动删缓存，所以改完立即生效。
"""

from __future__ import annotations

import datetime
import os
import time

from . import api_client
from . import api_client

import logging

log = logging.getLogger("uvicorn.error")
from . import bot_chat

CACHE_TTL_S = 300.0
GRANT_TTL_S = int(os.environ.get("BOT_GRANT_TTL") or 600)
VOICE_DAILY_DEFAULT = 3
_CACHE: dict[str, tuple[float, dict]] = {}
_VOICE_KEY = "wat:bot:groupvoice:"


def _truthy(name: str) -> bool | None:
    """环境变量三态：开 / 关 / 没设（没设才轮到库里的设置说话）。"""
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return None
    return raw in ("1", "true", "yes", "on")


_ROWS: dict = {"at": 0.0, "rows": {}}


def _fetch_row(gid: int) -> dict | None:
    """群设置从 `/v1/bot/groups` 取（缓存 CACHE_TTL_S 秒）。

    A4 之后 bot 不持库凭据：读走面板的 `/v1`，写仍然落库（A4b 再定存储归属）。
    读不到就继续用上一次的快照；从没读到过则「一律关」，和没有配置行时一致。
    """
    now = time.monotonic()
    if not _ROWS["at"] or now - _ROWS["at"] >= CACHE_TTL_S:
        _ROWS["at"] = now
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
                }
            _ROWS["rows"] = rows
        except Exception as exc:  # noqa: BLE001
            log.warning("读 /v1/bot/groups 失败，继续用上一次的群设置：%s: %s",
                        type(exc).__name__, exc)
    return _ROWS["rows"].get(int(gid))


def row(gid) -> dict:
    """这个群的设置（库里没有就是全关）。坏号一律当关。"""
    if not gid:
        return {"images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
                "updated_by": "", "updated_at": None}
    try:
        key = str(int(gid))
    except (TypeError, ValueError):
        return {"images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
                "updated_by": "", "updated_at": None}
    hit = _CACHE.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    data = _fetch_row(int(key)) or {
        "images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
        "updated_by": "", "updated_at": None,
    }
    _CACHE[key] = (time.monotonic() + CACHE_TTL_S, data)
    return data


def images_allowed(gid) -> bool:
    gate = _truthy("BOT_GROUP_IMAGES")
    return gate if gate is not None else bool(row(gid)["images"])


def voice_allowed(gid) -> bool:
    gate = _truthy("BOT_GROUP_VOICE")
    return gate if gate is not None else bool(row(gid)["voice"])


def voice_quota_left(gid) -> int:
    """这个群今天还能发几条语音。Redis 不在就放行（宁可多一条，也别整条链路哑掉）。"""
    client = bot_chat._client()
    if client is None or not gid:
        return row(gid)["voice_daily"]
    key = f"{_VOICE_KEY}{gid}:{datetime.date.today().isoformat()}"
    try:
        used = int(client.get(key) or 0)
    except Exception:  # noqa: BLE001
        return row(gid)["voice_daily"]
    return max(0, row(gid)["voice_daily"] - used)


def note_voice_sent(gid) -> None:
    client = bot_chat._client()
    if client is None or not gid:
        return
    key = f"{_VOICE_KEY}{gid}:{datetime.date.today().isoformat()}"
    try:
        client.incr(key)
        client.expire(key, 2 * 24 * 3600)
    except Exception:  # noqa: BLE001
        pass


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
    api_client.post("/v1/bot/groups", body)
    invalidate(gid)
    return row(gid)


def invalidate(gid: int | None = None) -> None:
    """丢掉一行或全部的缓存（写完/别人写完时调）。"""
    if gid is None:
        _CACHE.clear()
    else:
        _CACHE.pop(str(gid), None)
    _ROWS["at"] = 0.0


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
    used = data["voice_daily"] - voice_quota_left(gid)
    who = data["updated_by"] or "没人改过"
    return (f"群 {gid}：图 {'开' if data['images'] else '关'} · "
            f"语音 {'开' if data['voice'] else '关'}"
            f"（今天已用 {used}/{data['voice_daily']} 条）\n"
            f"最近改动：{who}")


__all__ = ["row", "images_allowed", "voice_allowed", "voice_quota_left",
           "note_voice_sent", "set", "describe", "GRANT_TTL_S"]
