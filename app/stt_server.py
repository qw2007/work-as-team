"""stt 容器的入口：一个只做「wav → 文字」的小 HTTP 服务。

只用标准库（http.server），因为它唯一的消费者是 app，协议就两件事：
- `GET /health` → `{"ok": true, "ready": bool, "dir": ...}`
- `POST /stt`，body 是 wav 字节 → `{"ok": true, "text": "...", "ms": 123}`

为什么单独一个容器：见 `app/stt.py` 顶部（内存）。它不对外开端口，只挂在
compose 内网上，`STT_URL` 指过来就行。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import stt

log = logging.getLogger("uvicorn.error")
PORT = int(os.environ.get("STT_PORT", "8070"))
MAX_BODY = 16 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        log.info("stt %s - %s", self.address_string(), fmt % args)

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/health":
            self._json(404, {"ok": False, "detail": "只有 /health 与 /stt"})
            return
        self._json(200, {"ok": True, "ready": stt.ready(), "dir": stt.MODEL_DIR})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/stt":
            self._json(404, {"ok": False, "detail": "只有 /health 与 /stt"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._json(400, {"ok": False, "detail": f"body 长度 {length} 不对"})
            return
        wav = self.rfile.read(length)
        started = time.monotonic()
        try:
            text = stt.transcribe(wav)
        except Exception as exc:  # noqa: BLE001
            log.warning("转写失败：%s: %s", type(exc).__name__, exc)
            self._json(500, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"})
            return
        self._json(200, {"ok": True, "text": text, "ms": int((time.monotonic() - started) * 1000)})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    stt.ensure_model()  # 启动时就下好，别让第一条语音等两分钟
    # 再把权重加载进内存：否则第一条语音还要多等约 17 秒（2026-10-28 实测 16851ms）。
    # 放后台线程，别挡住端口监听——外面正在等 /health。
    threading.Thread(target=stt.warmup, name="stt-warmup", daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log.info("stt 听在 :%d，模型目录 %s", PORT, stt.MODEL_DIR)
    server.serve_forever()


if __name__ == "__main__":
    main()
