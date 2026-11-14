"""把回复文字里的「标记」翻译成 OneBot 消息段（M3.16）。

脑子（DSH 里的妲霏雨）只有文字这一个输出通道，但 QQ 能收的不止文字。
约定三小段语法，写在 `brain/AGENTS.md` 里让她自己知道能用：

    [[表情:14]]             QQ 表情（id 见 docs 里的表）
    [[图:摸鱼]]             她自己的一张表情卡片（名字见 config/bot/stickers.json，由 app 读成 base64）
    [[图片:/brain/inbox/x.png]]   发一张图（只允许 inbox 里的，由 brain 的 /file 端点兜底）
    [[引用]]                这条回复引用对方刚才那条消息

为什么要标记而不是让她直接吐 JSON：她的输出是「要对人说的话」，
JSON 一旦被模型写坏（少个括号、多个逗号）整条回复就变成乱码发出去；
标记写坏了最坏结果是那一段被当普通文字念出来，人还能读懂。

NapCat 侧实测（2026-10-28 `.stage/probe_segments.py`）：text / face / image(base64) /
reply / poke 与 `send_forward_msg` 全部 retcode 0。
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
from pathlib import Path, PurePosixPath

log = logging.getLogger("uvicorn.error")

MAX_SEGMENTS = 4          # 一条消息最多几段（表情+图一起堆会像刷屏）
MAX_FACES = 2             # 表情最多两个：一个够，两个是上限
MAX_STICKERS = 1          # 自己的表情卡片最多一张：它是语气，不是内容
FACE_MAX = 9999           # QQ 表情 id 是两位数、三位数为常见，四位留余量
IMAGE_ROOT = "/brain/inbox"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# 表情名 -> id 的表放在 config/（bind-mount），改完立刻生效、连重启都不用。
FACES_PATH = Path(__file__).resolve().parents[2] / "config" / "bot" / "bot-faces.json"

_MARK = re.compile(
    r"\[\[\s*(表情|face|图片|img|图|sticker|引用|reply|语音|voice)\s*(?::([^\]]*))?\]\]",
    re.IGNORECASE,
)
# 语音不是消息段，它是「这段回复换成语音发」的开关，所以单独认一次。
_VOICE = re.compile(r"\[\[\s*(语音|voice)\s*\]\]", re.IGNORECASE)


def faces_path() -> Path:
    return Path(os.environ.get("BOT_FACES_PATH") or FACES_PATH)


def faces() -> dict[str, int]:
    """读名字->id 表。读不到就回空表：表情是锦上添花，不能因为它挂了让整条回复发不出。"""
    try:
        raw = json.loads(faces_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, int] = {}
    for name, value in (raw or {}).items():
        if str(name).startswith("_"):
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        # 0 是合法 id：QQ 的「惊讶」就是 0（一对一的口径来自 NapCat 自带的 qface 表）。
        if 0 <= number <= FACE_MAX:
            out[str(name)] = number
    return out


def wants_voice(text: str) -> bool:
    """这条回复要不要改用语音发（模型写 `[[语音]]` 就是在说「这句我想用嘴说」）。"""
    return bool(_VOICE.search(text or ""))


def strip(text: str) -> str:
    """去掉所有标记，只留人话（给只发文字的路径用，例如主动说话）。"""
    return _MARK.sub("", text or "").strip()


def _face(raw: str) -> dict | None:
    """名字走表、数字直接放行；都不认识就返回 None（宁可少一个表情，别乱发）。"""
    value = (raw or "").strip()
    if not value:
        return None
    if value.isdigit():
        number = int(value)
        if not 0 <= number <= FACE_MAX:
            return None
        return {"type": "face", "data": {"id": str(number)}}
    number = faces().get(value)
    # 用 is None 判断：0 是合法 id（「惊讶」），写成 `if not number` 会把它当没有。
    if number is None:
        return None
    return {"type": "face", "data": {"id": str(number)}}


def _image(raw: str, brain_base: str) -> dict | None:
    """只放行 inbox 里的图片，且必须是绝对路径。真正的越权拦截在 brain 的 /file 里。"""
    value = (raw or "").strip()
    if not value.startswith(IMAGE_ROOT + "/"):
        return None
    if PurePosixPath(value).suffix.lower() not in IMAGE_EXTS:
        return None
    if not brain_base:
        return None
    url = f"{brain_base.rstrip('/')}/file?path={urllib.parse.quote(value)}"
    return {"type": "image", "data": {"file": url}}


def _sticker(raw: str) -> dict | None:
    """`[[图:摸鱼]]` → 我们自己那张卡片。名字认不出就当没写（不猜、不错发）。"""
    from . import stickers as stickers_mod

    row = stickers_mod.resolve(raw)
    if not row:
        return None
    try:
        return stickers_mod.segment(row)
    except OSError as exc:  # 图被删了/权限不对：记一笔，当没这张
        log.warning("表情 %s 读不出来：%s", row.get("id"), exc)
        return None


def build(ev: dict, text: str, brain_base: str) -> tuple[list[dict], str, int]:
    """返回 (消息段, 剩下的人话, 被丢掉的标记数)。

    顺序按「引用 → 文字 → 表情 → 图 → 图片」：先挂引用（QQ 显示在上方），
    再是话，表情贴在话后面，她自己那张卡片紧随其后，临时图片最后。文本为空且没有任何段时返回空列表，
    调用方据此决定「没内容就别发」。
    """
    raw = text or ""
    faces: list[dict] = []
    own: list[dict] = []
    images: list[dict] = []
    want_reply = False
    dropped = 0

    for match in _MARK.finditer(raw):
        kind = match.group(1).lower()
        arg = match.group(2) or ""
        if kind in ("表情", "face"):
            seg = _face(arg)
            if seg and len(faces) < MAX_FACES:
                faces.append(seg)
            else:
                dropped += 1
        elif kind in ("图", "sticker"):
            seg = _sticker(arg)
            if seg and len(own) < MAX_STICKERS:
                own.append(seg)
            else:
                dropped += 1
        elif kind in ("图片", "img"):
            seg = _image(arg, brain_base)
            if seg:
                images.append(seg)
            else:
                dropped += 1
        elif kind in ("引用", "reply"):
            want_reply = True
        elif kind in ("语音", "voice"):
            # 语音不是消息段（它是「整条换成语音发」的开关，由 wants_voice 判断），
            # 这里什么都不做，只保证它不会被当成引用。
            continue
        else:
            dropped += 1

    said = _MARK.sub("", raw).strip()
    segments: list[dict] = []
    if want_reply and ev.get("message_id"):
        segments.append({"type": "reply", "data": {"id": str(ev["message_id"])}})
    if said:
        segments.append({"type": "text", "data": {"text": said}})
    segments.extend(faces[:MAX_FACES])
    segments.extend(own[:MAX_STICKERS])
    segments.extend(images)
    if len(segments) > MAX_SEGMENTS:
        # 超了就只留引用+文字（宁可少发一段，也别把一条消息刷成五段）
        segments = segments[:MAX_SEGMENTS]
        dropped += 1
    return segments, said, dropped


__all__ = ["IMAGE_EXTS", "IMAGE_ROOT", "MAX_FACES", "MAX_SEGMENTS", "MAX_STICKERS", "build",
           "faces", "faces_path", "strip", "wants_voice"]
