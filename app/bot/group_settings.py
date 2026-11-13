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

from .. import bus, db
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


def _row_sql(gid: int) -> dict | None:
    try:
        with db.get_pool().connection(timeout=3.0) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT images, voice, voice_daily, updated_by, updated_at"
                    " FROM group_settings WHERE gid = %s",
                    (gid,),
                )
                row = cur.fetchone()
    except Exception:  # noqa: BLE001 —— 读不到就当没配过（关），绝不因此让她不回话
        return None
    if row is None:
        return None
    return {
        "images": bool(row[0]),
        "voice": bool(row[1]),
        "voice_daily": int(row[2] or VOICE_DAILY_DEFAULT),
        "updated_by": row[3] or "",
        "updated_at": row[4],
    }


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
    data = _row_sql(int(key)) or {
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
    """改设置。返回改完之后的整行（调用方拿它回话）。"""
    current = _row_sql(gid) or {
        "images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
        "updated_by": "", "updated_at": None,
    }
    new = {
        "images": current["images"] if images is None else bool(images),
        "voice": current["voice"] if voice is None else bool(voice),
        "voice_daily": current["voice_daily"] if voice_daily is None
        else max(1, int(voice_daily)),
    }
    with db.get_pool().connection(timeout=3.0) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO group_settings (gid, images, voice, voice_daily, updated_by, updated_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (gid) DO UPDATE
                   SET images = EXCLUDED.images,
                       voice = EXCLUDED.voice,
                       voice_daily = EXCLUDED.voice_daily,
                       updated_by = EXCLUDED.updated_by,
                       updated_at = now()
                """,
                (gid, new["images"], new["voice"], new["voice_daily"], actor),
            )
    _CACHE.pop(str(gid), None)
    # 留痕：改配置不写账，等于以后查不出谁开的。
    try:
        bus.publish("group.setting", gid=gid, actor=actor, via=via, **new)
    except Exception:  # noqa: BLE001 —— 账写不进去也要让设置生效，但要让它出现在日志里
        import logging

        logging.getLogger("uvicorn.error").warning(
            "group.setting 没写进 events（设置已生效）：gid=%s %s", gid, new)
    return row(gid)


def master() -> dict:
    """总闸现在是哪种状态：`on` / `off` / `follow`（跟随库里的逐群开关）。"""
    def _state(name: str) -> str:
        gate = _truthy(name)
        return "follow" if gate is None else ("on" if gate else "off")

    return {"images": _state("BOT_GROUP_IMAGES"), "voice": _state("BOT_GROUP_VOICE")}


def all_rows() -> list[dict]:
    """面板用：整张表 + 每个群今天用掉几条语音。读不到库就回空表（页面显示「没有」）。"""
    try:
        with db.get_pool().connection(timeout=3.0) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT gid, images, voice, voice_daily, updated_by, updated_at"
                    " FROM group_settings ORDER BY updated_at DESC")
                rows = cur.fetchall()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for gid, images, voice, daily, who, when in rows:
        data = {"gid": int(gid), "images": bool(images), "voice": bool(voice),
                "voice_daily": int(daily or VOICE_DAILY_DEFAULT),
                "updated_by": who or "", "updated_at": when.isoformat() if when else ""}
        data["used_today"] = max(0, data["voice_daily"] - voice_quota_left(gid))
        out.append(data)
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
