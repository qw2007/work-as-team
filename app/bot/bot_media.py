"""把 QQ 里的图和文件搬到大脑看得见的地方（M3.13 图、M3.19 文件）。

分工：**这里只负责"送"，不负责"看"**。看图是大脑自己的事——它在容器里有
`read_image`，`deepseek-flash` 本身就能读图（2026-10-27 实测：发一张纯红 PNG，
它调 `read_image` 后回"红的，整张图基本就是一片纯红"）。

文件走另一条：app 把文件存进 `inbox/`，再用 `app/file_text.py` 把正文抽成
一份 `.txt` 一起存进去——模型 `read` 那个 `.txt` 就行，不必自己解 zip。

所以这个模块做的三件事都很朴素：
1. 从 NapCat 给的 url 把东西取下来（图是 CDN 直链；文件要先问 NapCat 要地址）；
2. 校验格式与大小（图只收 `read_image` 认的四种、文件只收白名单扩展名，都是 8 MB 上限）；
3. 交给 brain 落盘（图 `POST /image`、文件 `POST /file`），拿回路径。

为什么不在 app 里直接写 `/brain/inbox/`：app 容器没有 `./brain` 这个挂载，
它有 `./config`、工作区、备份目录。给 app 多挂一个可写目录是永久性的权限面，
而 base64 走一次内网 HTTP 只在有图有文件时发生。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.request

import redis

from .. import file_text
from ..config import get_settings

log = logging.getLogger("uvicorn.error")  # 跟 monitor/worker 一路：root 没有 handler，info 会被吞

# 同一句话的语音缓存：千夏音色 1.64 秒/字（2026-10-29 实测），
# 「嗯」「我在」「好」这种短句会被反复说，缓存一次省一次合成。
# 存的是**压好的 silk**（几 KB），不是 wav/mp3——缓存的是最终要发出去的字节。
TTS_TTL = 7 * 24 * 3600
_tts_client = None

MAX_IMAGE = 8 * 1024 * 1024
MAX_FILE = file_text.MAX_FILE
FILE_EXTS = file_text.ALLOWED_EXTS
# 与 brain/server.mjs 的 IMAGE_MAGIC 一致：`read_image` 认的就是这四种。
# 但**不能按文件名信它**：QQ 的动图/表情包经常「名字叫 .gif、内容是 webp」，
# 或者反过来（真机 2026-10-29 就是这么坏的：报「文件头不像图片」）。
# 所以先按内容认（sniff），名字只当提示。
MAGIC = {
    "png": b"\x89PNG",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
    "webp": b"RIFF",
    "gif": b"GIF8",
}
# 按文件头判断真实格式；认不出返回空串。
SNIFF = (
    (b"\x89PNG", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)


def sniff(data: bytes) -> str:
    """按文件头认出真实格式（png/jpg/gif/webp），认不出返回空串。

    webp 要看到 `RIFF....WEBP` 才算——`RIFF` 也是 wav 的头，只看前四个字节会把语音当图。
    """
    head = bytes(data[:12])
    for magic, ext in SNIFF:
        if head.startswith(magic):
            return ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return ""


def hexhead(data: bytes, limit: int = 12) -> str:
    """出错时给人看的前几个字节（诊断「名字与内容不符」的唯一线索）。"""
    return " ".join(f"{b:02x}" for b in bytes(data[:limit]))


def _brain_base() -> str:
    return (os.environ.get("BOT_BRAIN_URL") or "").rstrip("/")


def _timeout() -> float:
    try:
        return max(5.0, float(os.environ.get("BOT_BRAIN_TIMEOUT") or 100))
    except (TypeError, ValueError):
        return 100.0


def ext_of(name: str) -> str:
    """文件名/url 里的扩展名；不在白名单里就返回空串（宁可不收，也别猜）。"""
    tail = str(name or "").split("?")[0].rsplit(".", 1)
    if len(tail) != 2:
        return ""
    ext = tail[1].lower()
    return ext if ext in MAGIC else ""


def looks_like_image(data: bytes, ext: str) -> bool:
    """内容认得出来就算图——**以内容为准，名字只当提示**。

    QQ 的动图/表情包常把 webp 叫 `.gif`、或把 gif 叫 `.png`；按名字严格比对会白丢一张图。
    """
    return bool(sniff(data))


def check(data: bytes, ext: str) -> str:
    """返回错误说明；空串表示可以收。校验顺序按"最容易先失败"排。"""
    if not data:
        return "图是空的"
    if len(data) > MAX_IMAGE:
        return f"图太大（{len(data) // 1024} KB，上限 {MAX_IMAGE // 1024} KB）"
    if not sniff(data):
        # 名字对不对不重要，内容认不出才是真问题；带上文件头，方便以后对账。
        hint = hexhead(data) or "（空）"
        name = f"（名字标的是 .{ext}）" if ext else ""
        return f"认不出这是什么图{name}，文件头：{hint}"
    return ""


def fetch(url: str) -> bytes:
    """取图。NapCat 给的 CDN 直链不带鉴权，直接 GET 就行。"""
    request = urllib.request.Request(url, headers={"User-Agent": "wat-bot/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read(MAX_IMAGE + 1)


def to_brain(name: str, data: bytes) -> str:
    """交给 brain 落盘，返回它那边的绝对路径（如 `/brain/inbox/xxx.png`）。"""
    base = _brain_base()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    body = json.dumps({
        "name": name,
        "data": base64.b64encode(data).decode("ascii"),
    }).encode("utf-8")
    request = urllib.request.Request(
        base + "/image", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"brain 拒收：{detail}") from exc
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("detail") or "brain 没给出路径"))
    return str(payload.get("path") or "")


def to_brain_file(name: str, data: bytes) -> str:
    """把文件（或抽出来的正文）交给 brain 落盘，返回它那边的绝对路径。"""
    base = _brain_base()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    body = json.dumps({
        "name": name,
        "data": base64.b64encode(data).decode("ascii"),
    }).encode("utf-8")
    request = urllib.request.Request(
        base + "/file", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"brain 拒收：{detail}") from exc
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("detail") or "brain 没给出路径"))
    return str(payload.get("path") or "")


def file_ext(name: str) -> str:
    """文件的扩展名（带点、小写）；不在白名单里就返回空串。"""
    ext = file_text.ext_of(name)
    return ext if ext in FILE_EXTS else ""


def check_file(data: bytes, name: str) -> str:
    """文件版的校验：只认扩展名白名单与大小，不猜内容（Office/PDF 都有 zip 或对象结构）。"""
    if not file_ext(name):
        allowed = "、".join(e.lstrip(".") for e in FILE_EXTS)
        return f"这种文件我打不开（收 {allowed}）"
    if not data:
        return "文件是空的"
    if len(data) > MAX_FILE:
        return f"文件太大（{len(data) // 1024} KB，上限 {MAX_FILE // 1024} KB）"
    return ""


def _napcat_post(action: str, payload: dict) -> dict:
    """调一次 NapCat 的 action，返回它的 `data`（动作名写错时它会回 `不支持的Api xxx`）。"""
    napcat = (os.environ.get("NAPCAT_API_URL") or "").rstrip("/")
    if not napcat:
        raise RuntimeError("没配 NAPCAT_API_URL")
    request = urllib.request.Request(
        f"{napcat}/{action}", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('NAPCAT_TOKEN', '')}"},
        method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("retcode") not in (0, None):
        raise RuntimeError(f"{action} 被拒：retcode {body.get('retcode')} {body.get('message') or ''}".strip())
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def segments_text(message) -> str:
    """消息数组 → 一行纯文字（引用回来的那条，只有文字部分对模型有意义）。"""
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, list):
        return ""
    parts: list[str] = []
    for seg in message:
        if not isinstance(seg, dict):
            continue
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        kind = seg.get("type")
        if kind == "text":
            parts.append(str(data.get("text") or ""))
        elif kind == "image":
            parts.append("［图片］")
        elif kind == "record":
            parts.append("［语音］")
        elif kind == "face":
            parts.append("［表情］")
        elif kind == "file":
            parts.append(f"［文件 {data.get('file') or ''}］")
    return " ".join(p.strip() for p in parts if p.strip()).strip()


def quote_note(ev: dict) -> str:
    """对方「引用一条消息」时，把那句话取回来拼进要给模型看的话里（M3.22）。

    入站只有 `reply` 段的 id，内容要拿 `get_msg` 换。取不到也**不抛**——引用读不到
    不该让整条消息没人回，只把它写成一句实话（模型就知道自己缺了什么）。
    """
    ids = list(ev.get("quotes") or [])
    if not ids:
        return ""
    try:
        data = _napcat_post("get_msg", {"message_id": int(ids[0])})
    except Exception as exc:  # noqa: BLE001 —— 取引用失败不该吃掉这条消息
        log.info("引用取不到：%s: %s", type(exc).__name__, exc)
        return "（他引用了之前的一条消息，但我没取到原文）"
    raw = data.get("message")
    said = segments_text(raw)
    who = "他自己" if str(data.get("user_id") or "") == str(ev.get("qq") or "") else "你"
    has_words = isinstance(raw, list) and any(
        isinstance(seg, dict) and seg.get("type") == "text"
        and str((seg.get("data") if isinstance(seg.get("data"), dict) else {}).get("text") or "").strip()
        for seg in raw)
    if not said or (isinstance(raw, list) and not has_words):
        return f"（他引用了{who}之前的一条消息，里面只有{said or '内容'}，没有文字）"
    return f"（他引用了{who}之前说的：「{said[:200]}」）"


def napcat_url(ev: dict, item: dict) -> str:
    """文件段通常只有 `file_id`，要问 NapCat 换下载地址。

    OneBot 的文件接口分私聊与群：`get_private_file_url` / `get_group_file_url`。
    两个都要带 token（跟发消息一样），返回体里 `data.url` 才是真的下载地址。
    """
    url = str(item.get("url") or "")
    if url:
        return url
    file_id = str(item.get("file_id") or item.get("file") or "")
    if not file_id:
        raise RuntimeError("NapCat 没给 file_id")
    napcat = (os.environ.get("NAPCAT_API_URL") or "").rstrip("/")
    if not napcat:
        raise RuntimeError("没配 NAPCAT_API_URL")
    action = "get_group_file_url" if ev.get("kind") == "group" else "get_private_file_url"
    payload: dict = {"file_id": file_id}
    if action == "get_group_file_url":
        payload["group_id"] = int(ev.get("group") or 0)
    request = urllib.request.Request(
        f"{napcat}/{action}", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('NAPCAT_TOKEN', '')}"},
        method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("retcode") not in (0, None):
        raise RuntimeError(f"{action} 被拒：retcode {body.get('retcode')}")
    found = str(((body.get("data") or {}) if isinstance(body.get("data"), dict) else {}).get("url") or "")
    if not found:
        raise RuntimeError(f"{action} 没给出 url")
    return found


def prepare(ev: dict) -> str:
    """把事件里的图与文件都送过去，返回一段给模型看的话（也进历史）。

    失败不抛：一张图没取到不该让整条消息哑掉——如实说"没拿到"，用户还能重发。
    """
    images = ev.get("images") or []
    files = ev.get("files") or []
    if not images and not files:
        return ""
    paths: list[str] = []
    problems: list[str] = []
    for index, image in enumerate(images, start=1):
        url = str((image or {}).get("url") or "")
        name = str((image or {}).get("file") or "")
        ext = ext_of(name) or ext_of(url)
        started = time.monotonic()
        try:
            if not url:
                raise RuntimeError("NapCat 没给 url")
            data = fetch(url)
            bad = check(data, ext)
            if bad:
                raise RuntimeError(bad)
            # 落盘用**内容认出来的**扩展名：QQ 的动图常是「名字 .gif、内容 webp」，
            # 按名字落盘会让 read_image 按错类型解析（真机 2026-10-29 撞到过）。
            real = sniff(data) or ext or "png"
            stem = os.path.splitext(name)[0] or f"image-{index}"
            path = to_brain(f"{stem}.{real}", data)
            paths.append(path)
            log.info(
                "取图 #%d 完成：下载+转存 %dms，%d 字节 → %s",
                index,
                int((time.monotonic() - started) * 1000),
                len(data),
                path,
            )
        except Exception as exc:  # noqa: BLE001 —— 取图失败一律降级成一句话
            problems.append(f"第 {index} 张：{type(exc).__name__}: {str(exc)[:80]}")
            log.info("取图 #%d 失败：%dms %s", index, int((time.monotonic() - started) * 1000), exc)
    said = ""
    if paths:
        said = "（收到图片，存在 " + "、".join(paths) + "，要看就用 read_image）"
    if problems:
        said += ("\n" if said else "") + "（有图没取到：" + "；".join(problems) + "）"
    return said + _prepare_files(ev, files)


def _prepare_files(ev: dict, files: list) -> str:
    """文件：存原件 + 存抽出来的正文，两句话告诉模型该读哪个。"""
    if not files:
        return ""
    good: list[str] = []
    problems: list[str] = []
    for index, item in enumerate(files, start=1):
        data = item or {}
        name = str(data.get("file") or data.get("name") or f"file-{index}")
        started = time.monotonic()
        try:
            url = napcat_url(ev, data)
            blob = fetch(url)
            bad = check_file(blob, name)
            if bad:
                raise RuntimeError(bad)
            path = to_brain_file(name, blob)
            note = f"收到文件 {name}，存在 {path}"
            if file_text.ext_of(name) in file_text.TEXT_EXTS:
                # 纯文本不用另外抽一份（那样会得到 `备注.txt.txt` 这种名字）。
                note += "，正文就是原件"
            else:
                text = ""
                try:
                    text = file_text.extract(name, blob)
                except ValueError as exc:  # 抽不出来也要把原件留下（模型可以自己 bash 看）
                    note += f"（正文没抽出来：{exc}）"
                if text.strip():
                    txt_path = to_brain_file(name + ".txt", text.encode("utf-8"))
                    note += f"，正文抽在 {txt_path}（用 read 读它）"
            good.append(note)
            log.info("取文件 #%d 完成：%dms，%d 字节 → %s",
                     index, int((time.monotonic() - started) * 1000), len(blob), path)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"第 {index} 个（{name}）：{type(exc).__name__}: {str(exc)[:80]}")
            log.info("取文件 #%d 失败：%dms %s", index, int((time.monotonic() - started) * 1000), exc)
    said = ""
    if good:
        said = "（" + "；".join(good) + "）"
    if problems:
        said += ("\n" if said else "") + "（有文件没取到：" + "；".join(problems) + "）"
    return "\n" + said if said else ""


MAX_VOICE = 8 * 1024 * 1024
# 语音只收这三种（NapCat 的 get_record 能转出 wav/mp3/silk，wav 最省事）。
VOICE_EXTS = ("wav", "mp3", "silk")


def _stt_url() -> str:
    return (os.environ.get("STT_URL") or "").rstrip("/")


def voice_enabled() -> bool:
    """收语音要 BOT_BRAIN_URL（转 wav）或直接 wav；发语音要 BOT_BRAIN_URL。"""
    return bool(_stt_url())


def record_url(ev: dict, item: dict) -> str:
    """拿到语音文件的下载地址。

    NapCat 的 record 段给的 `file` 通常是 `xxx.amr`/`xxx.silk` 这种缓存名，没有 url；
    这时问它的 `get_record`，让它转成 wav 并返回一个 http 地址（实测响应里带 url）。
    """
    url = str(item.get("url") or "")
    if url:
        return url
    napcat = (os.environ.get("NAPCAT_API_URL") or "").rstrip("/")
    if not napcat:
        raise RuntimeError("没配 NAPCAT_API_URL")
    name = str(item.get("file_id") or item.get("file") or "")
    if not name:
        raise RuntimeError("NapCat 没给语音文件名")
    payload = {"file": name, "out_format": "wav"}
    request = urllib.request.Request(
        f"{napcat}/get_record", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('NAPCAT_TOKEN', '')}"},
        method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("retcode") not in (0, None):
        raise RuntimeError(f"get_record 被拒：retcode {body.get('retcode')}")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    found = str((data or {}).get("url") or "")
    if not found:
        raise RuntimeError("get_record 没给出 url（这版 NapCat 可能不支持转 wav）")
    return found


def stt(wav: bytes) -> str:
    """把 wav 交给 stt 容器转文字。没配 STT_URL 或它挂了就抛，调用方降级。"""
    base = _stt_url()
    if not base:
        raise RuntimeError("没配 STT_URL")
    request = urllib.request.Request(
        base + "/stt", data=wav,
        headers={"Content-Type": "application/octet-stream"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"stt 拒收：{detail}") from exc
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("detail") or "stt 没给出文字"))
    return str(payload.get("text") or "")


def _encode(base: str, path: str, payload: dict) -> bytes:
    """把一段音频交给 brain 压成 silk：`/encode` 收 mp3，`/encode-wav` 收 wav。"""
    request = urllib.request.Request(
        base + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"brain 拒收：{detail}") from exc
    if not data.get("ok"):
        raise RuntimeError(str(data.get("detail") or "brain 没给出语音"))
    return base64.b64decode(str(data.get("silk") or ""))


def _tts():
    """懒建语音缓存用的 Redis 连接。连不上返回 None（缓存是可选加速，不是依赖）。"""
    global _tts_client
    if _tts_client is not None:
        return _tts_client
    try:
        _tts_client = redis.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2)
        _tts_client.ping()
    except Exception:  # noqa: BLE001
        _tts_client = None
    return _tts_client


def speak(text: str) -> bytes:
    """文字 → silk 字节。

    配了 `GSV_URL` 就只认千夏的音色：**合成失败或超时就让异常往上抛**，调用方
    （`main._chat_reply`）会把这条改成打字发出去。这是用户 2026-10-29 定的——
    换一把嗓子发出去，不如干脆不说话换个字。

    没配 `GSV_URL` 时才走微软音色（那时没有「千夏这把嗓子」这回事）。
    两条最后都过 brain 压 silk。
    """
    from .. import gsv, tts

    base = _brain_base()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    use_gsv = gsv.ready()
    cache = _tts()
    key = None
    if cache is not None:
        key = "wat:bot:tts:" + hashlib.sha1(
            (("gsv|" if use_gsv else "edge|") + text).encode("utf-8")).hexdigest()
        try:
            hit = cache.get(key)
        except Exception as exc:  # noqa: BLE001 —— 缓存坏了不能让语音发不出去
            log.info("语音缓存读失败（照常合成）：%s: %s", type(exc).__name__, exc)
            hit = None
        if hit:
            log.info("语音命中缓存：%d 字 → %d 字节", len(text), len(hit))
            return hit
    if use_gsv:
        try:
            wav = gsv.synth(text)
        except Exception as exc:
            log.info("千夏音色没合成出来，这条改成打字：%s: %s", type(exc).__name__, exc)
            raise
        silk = _encode(base, "/encode-wav", {"wav": base64.b64encode(wav).decode("ascii")})
    else:
        mp3 = tts.synth(text)
        silk = _encode(base, "/encode", {"mp3": base64.b64encode(mp3).decode("ascii")})
    if key and silk:
        try:
            cache.set(key, silk, ex=TTS_TTL)
        except Exception as exc:  # noqa: BLE001
            log.info("语音缓存写失败（不影响这条）：%s: %s", type(exc).__name__, exc)
    return silk


def decode_voice(blob: bytes) -> bytes:
    """不是 wav 的语音（silk/amr）→ 16k wav：问 brain 的 /voice 转。

    真机遇到的情况：NapCat 的 record 段自带一个 url，那个 url 给的常常是 silk 原件，
    而 `get_record(out_format=wav)` 只在「没有 url 时」才被问到。所以这里再看一眼文件头，
    不是 RIFF 就转一道，别直接把 silk 丢给 STT（它会回 `file does not start with RIFF id`）。
    """
    base = _brain_base()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    body = json.dumps({"data": base64.b64encode(blob).decode("ascii")}).encode("utf-8")
    request = urllib.request.Request(
        base + "/voice", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"brain 拒收：{detail}") from exc
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("detail") or "brain 没给出 wav"))
    return base64.b64decode(str(payload.get("wav") or ""))


def prepare_voice(ev: dict) -> tuple[str, bool]:
    """收语音：下载 → 转 wav → 转文字。返回（给模型看的一句话, 这条消息里有没有语音）。"""
    records = ev.get("records") or []
    if not records:
        return "", False
    good: list[str] = []
    problems: list[str] = []
    for index, item in enumerate(records, start=1):
        data = item or {}
        started = time.monotonic()
        try:
            url = record_url(ev, data)
            blob = fetch(url)
            if not blob:
                raise RuntimeError("语音是空的")
            if len(blob) > MAX_VOICE:
                raise RuntimeError(f"语音太大（{len(blob) // 1024} KB）")
            if not blob.startswith(b"RIFF"):
                blob = decode_voice(blob)
            text = stt(blob)
            if not text.strip():
                raise RuntimeError("转出来是空的（太小或全是噪音）")
            good.append(text.strip())
            log.info("取语音 #%d 完成：%dms，%d 字节 → %d 字",
                     index, int((time.monotonic() - started) * 1000), len(blob), len(text))
        except Exception as exc:  # noqa: BLE001 —— 收不到就说收不到，别让整条消息哑掉
            problems.append(f"第 {index} 条：{type(exc).__name__}: {str(exc)[:80]}")
            log.info("取语音 #%d 失败：%dms %s", index, int((time.monotonic() - started) * 1000), exc)
    said = ""
    if good:
        said = "（语音转文字：" + " / ".join(good) + "）"
    if problems:
        said += ("\n" if said else "") + "（有语音没听懂：" + "；".join(problems) + "）"
    return said, True


__all__ = ["FILE_EXTS", "MAX_FILE", "MAX_IMAGE", "MAX_VOICE", "MAGIC", "VOICE_EXTS",
           "check", "check_file", "ext_of", "fetch", "file_ext", "hexhead", "looks_like_image",
           "napcat_url", "prepare", "prepare_voice", "record_url", "sniff", "speak", "stt",
           "to_brain", "to_brain_file", "voice_enabled"]

