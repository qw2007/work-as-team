"""bot 的数据面：**唯一的写者与真相**（面板侧）。

A4b 定下的口径：白名单与群设置的表归面板，bot 只经 `/v1` 读写。
所以「直连库」的实现放在这里（面板进程里），而 `app/bot/*` 里一个字都不许出现 `db.`。

为什么不在 `app/bot/whitelist.py` 里留一份直读：那样端点在 app 进程里会
「端点问自己」（A4a 踩过一次，表现是永远读到空表）。这里与 bot 包没有依赖，
`/v1` 端点直接调它即可。
"""

from __future__ import annotations

import datetime
import logging
import re

from . import db

# 群语音每天默认条数。原是 `app.bot.group_settings.VOICE_DAILY_DEFAULT`（=3），
# 搬来本文件是为了面板侧不再 import `app.bot`：拆进程之后那条 import 会变成循环依赖。
VOICE_DAILY_DEFAULT = 3

log = logging.getLogger("uvicorn.error")

KEY_QQ = "BOT_ALLOWED_QQ"
KEY_GROUPS = "BOT_ALLOWED_GROUPS"
KINDS = {"qq": KEY_QQ, "群": KEY_GROUPS, "group": KEY_GROUPS, "groups": KEY_GROUPS}
KIND_WORD = {KEY_QQ: "qq", KEY_GROUPS: "group"}
_NUMBER = re.compile(r"^\d{5,12}$")


def _split(value) -> list[str]:
    if not value:
        return []
    out: list[str] = []
    for piece in re.split(r"[,\s]+", str(value).strip()):
        if piece and piece not in out:
            out.append(piece)
    return out


def _norm(value: str) -> str:
    number = (value or "").strip().lstrip("#")
    if not _NUMBER.match(number):
        raise ValueError(f"这不像一个 QQ 号或群号：{value!r}（要 5–12 位数字）")
    return number


def _read(key: str) -> tuple[list[str], str]:
    """读一行：返回 (名单, 来源说明)。库里有行的空值也当没有（与面板一致）。"""
    try:
        row = db.get_setting(key)
    except Exception as exc:  # noqa: BLE001
        log.warning("读白名单失败（%s）：%s: %s", key, type(exc).__name__, exc)
        row = None
    value = (row or {}).get("value") or ""
    rows = _split(value)
    if rows:
        who = (row or {}).get("updated_by") or "面板"
        return rows, f"库（{who} 改）"
    return [], "空"


def _write(key: str, rows: list[str], actor: str) -> None:
    db.set_setting(key, ",".join(rows), actor=actor)


def _audit(key: str, number: str, action: str, before: list[str], after: list[str], actor: str) -> None:
    try:
        from . import bus

        bus.publish(
            "whitelist.change",
            box="BOT",
            list=KIND_WORD[key],
            action=action,
            number=number,
            before=",".join(before),
            after=",".join(after),
            actor=actor,
        )
    except Exception as exc:  # noqa: BLE001 —— 写不进审计也不能回滚一次已经生效的改动
        log.warning("白名单改动没写进 events：%s: %s", type(exc).__name__, exc)


def list_state() -> dict:
    """两张名单的当前值与来源（`/v1/bot/whitelist` 的返回体）。"""
    qq, qq_src = _read(KEY_QQ)
    groups, group_src = _read(KEY_GROUPS)
    return {"qq": qq, "groups": groups, "qq_source": qq_src, "group_source": group_src}


def add(kind: str, value: str, actor: str) -> str:
    key = KINDS.get((kind or "").strip().lower())
    if not key:
        raise ValueError(f"要说是哪张名单：qq 还是 群（收到 {kind!r}）")
    number = _norm(value)
    rows, _ = _read(key)
    if number in rows:
        return f"{number} 已经在名单里了，没动。"
    before = list(rows)
    rows.append(number)
    _write(key, rows, actor)
    _audit(key, number, "added", before, rows, actor)
    return f"加好了：{number}。现在是 {'、'.join(rows)}"


def remove(kind: str, value: str, actor: str, caller: str = "") -> str:
    key = KINDS.get((kind or "").strip().lower())
    if not key:
        raise ValueError(f"要说是哪张名单：qq 还是 群（收到 {kind!r}）")
    number = _norm(value)
    rows, _ = _read(key)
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


def group_rows() -> list[dict]:
    """全部群设置（含今天语音用了几条）。"""
    try:
        with db.get_pool().connection(timeout=3.0) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT gid, images, voice, voice_daily, updated_by, updated_at "
                "FROM group_settings ORDER BY gid"
            )
            rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        log.warning("读群设置失败：%s: %s", type(exc).__name__, exc)
        return []
    out = []
    for gid, images, voice, daily, by, at in rows:
        daily = int(daily or VOICE_DAILY_DEFAULT)
        out.append({
            "gid": int(gid),
            "images": bool(images),
            "voice": bool(voice),
            "voice_daily": daily,
            "updated_by": by or "",
            "updated_at": at.isoformat() if hasattr(at, "isoformat") else (at or ""),
            "used_today": min(daily, _voice_used_today(gid)),
        })
    return out


def _voice_used_today(gid: int) -> int:
    """今天这个群已经发了几条语音。

    计数在 Redis（bot 发完一条就 `incr`），键是 `wat:bot:groupvoice:<gid>:<date>`——
    与 `app/bot/group_settings.note_voice_sent()` 同一个键。Redis 不在就当作 0
    （宁可少报一条，也别让页面因为缓存挂了而 500）。
    """
    try:
        import redis  # 本函数只在有群设置行时调用

        from . import settings as settingsmod

        client = redis.Redis.from_url(settingsmod.redis_url, socket_connect_timeout=2, socket_timeout=2)
        key = f"wat:bot:groupvoice:{int(gid)}:{datetime.date.today().isoformat()}"
        return max(0, int(client.get(key) or 0))
    except Exception:  # noqa: BLE001
        return 0


def group_row(gid: int) -> dict:
    for item in group_rows():
        if int(item["gid"]) == int(gid):
            return item
    return {}


def group_set(gid: int, *, images: bool | None = None, voice: bool | None = None,
              voice_daily: int | None = None, actor: str = "", via: str = "bot") -> dict:
    """改一个群的设置，只动传了的字段；留一条 `group.setting` 的账。"""

    current = group_row(gid) or {
        "images": False, "voice": False, "voice_daily": VOICE_DAILY_DEFAULT,
    }
    new = {
        "images": current["images"] if images is None else bool(images),
        "voice": current["voice"] if voice is None else bool(voice),
        "voice_daily": current["voice_daily"] if voice_daily is None else max(1, int(voice_daily)),
    }
    with db.get_pool().connection(timeout=3.0) as conn, conn.cursor() as cur:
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
    try:
        from . import bus

        bus.publish("group.setting", gid=str(gid), actor=actor, via=via, **new)
    except Exception as exc:  # noqa: BLE001
        log.warning("group.setting 没写进 events（设置已生效）：gid=%s %s（%s）", gid, new, exc)
    return group_row(gid) or {"gid": gid, **new}
