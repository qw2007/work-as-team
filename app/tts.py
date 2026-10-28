"""文字 → mp3：用微软 Edge 的在线合成（免费、中文音色好）。

为什么是 python 这一份而不是 brain 那边的 `msedge-tts`：同一个声音、同一段文字，
node 那个包在这台 VPS 上要 **35 秒**（它内部会连着试几轮，WSS 握手被拒：
`Received network error or non-101 status code`），而这个 CLI 稳定 **1.7–2.1 秒**。
字节数还是同一个（8352 字节）—— 说明就是同一个服务，差在重试策略。

mp3 还要转成 silk 才能发，那一步在 brain（`/encode`，mpg123-decoder + silk-wasm）：
app 镜像里没有 node，而且解码库已经在 brain 装好了。

失败要抛：调用方（`bot_media.speak`）会把语音退回成文字，别让一条回复消失。
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
TIMEOUT = 30


def voice() -> str:
    return os.environ.get("BOT_VOICE") or DEFAULT_VOICE


def synth(text: str) -> bytes:
    """一段话 → mp3 字节。空文本/超长由调用方把关。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("没有要念的字")
    with tempfile.NamedTemporaryFile("wb", suffix=".mp3", delete=False) as tmp:
        path = tmp.name
    try:
        done = subprocess.run(
            [sys.executable, "-m", "edge_tts", "--voice", voice(),
             "--text", text, "--write-media", path],
            capture_output=True, timeout=TIMEOUT,
        )
        if done.returncode != 0:
            tail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(f"edge-tts 退出码 {done.returncode}：{tail[-1] if tail else '没有输出'}")
        with open(path, "rb") as fh:
            data = fh.read()
        if not data:
            raise RuntimeError("edge-tts 生成了空文件")
        return data
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


async def synth_async(text: str) -> bytes:
    """在 async 处理器里用它（subprocess 是阻塞的，塞线程里）。"""
    return await asyncio.to_thread(synth, text)


__all__ = ["DEFAULT_VOICE", "synth", "synth_async", "voice"]
