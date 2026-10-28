"""把 QQ 里的图搬到大脑看得见的地方（M3.13）。

分工：**这里只负责"送"，不负责"看"**。看图是大脑自己的事——它在容器里有
`read_image`，`deepseek-flash` 本身就能读图（2026-10-27 实测：发一张纯红 PNG，
它调 `read_image` 后回"红的，整张图基本就是一片纯红"）。

所以这个模块做的三件事都很朴素：
1. 从 NapCat 给的 url 把图取下来（`url` 是 CDN 直链；`file` 走 OneBot `get_image` 兜底）；
2. 校验格式与大小（只收 `read_image` 认的四种，8 MB 上限）；
3. 交给 brain 的 `POST /image` 落到 `/brain/inbox/`，拿回路径。

为什么不在 app 里直接写 `/brain/inbox/`：app 容器没有 `./brain` 这个挂载，
它有 `./config`、工作区、备份目录。给 app 多挂一个可写目录是永久性的权限面，
而 base64 走一次内网 HTTP 只在有图时发生。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("wat.bot_media")
log.setLevel(logging.INFO)  # root 是 WARNING，不抬这一行「取图用了多少毫秒」不会出现在日志里

MAX_IMAGE = 8 * 1024 * 1024
# 与 brain/server.mjs 的 IMAGE_MAGIC 一致：`read_image` 认的就是这四种。
MAGIC = {
    "png": b"\x89PNG",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
    "webp": b"RIFF",
    "gif": b"GIF8",
}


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
    magic = MAGIC.get(ext)
    return bool(data) and bool(magic) and data.startswith(magic)


def check(data: bytes, ext: str) -> str:
    """返回错误说明；空串表示可以收。校验顺序按"最容易先失败"排。"""
    if ext not in MAGIC:
        return "只收 png/jpg/webp/gif"
    if not data:
        return "图是空的"
    if len(data) > MAX_IMAGE:
        return f"图太大（{len(data) // 1024} KB，上限 {MAX_IMAGE // 1024} KB）"
    if not looks_like_image(data, ext):
        return "文件头不像图片"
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


def prepare(ev: dict) -> str:
    """把事件里的图都送过去，返回一段给模型看的话（也进历史）。

    失败不抛：一张图没取到不该让整条消息哑掉——如实说"没拿到"，用户还能重发。
    """
    images = ev.get("images") or []
    if not images:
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
            path = to_brain(name or f"image-{index}.{ext}", data)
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
    return said


__all__ = ["MAX_IMAGE", "MAGIC", "check", "ext_of", "fetch", "looks_like_image",
           "prepare", "to_brain"]
