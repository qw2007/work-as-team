#!/usr/bin/env python3
"""千夏的声音：把宿主上的 GPT-SoVITS 克隆引擎包成一个小小的 HTTP 服务。

为什么在宿主上跑、而不是再开一个容器：
- 引擎是 `/root/gsv/venv`（python 3.10 + torch）里装的，占 1.7G，直接复用现成环境；
- 镜像里再装一份 torch 要 3–5G，而这台 VPS 的磁盘只剩 6G（2026-10-29 实测 84%）。

只监听 docker 桥的网关地址（默认 172.18.0.1:7070）：容器里够得着，公网够不着。
参数从 `config/bot/gsv-voice.json` 读，短句/长句两档；参考音频路径也在那份配置里（宿主上的 5 秒素材）。
"""
from __future__ import annotations

import io
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BIND = os.environ.get("GSV_BIND", "172.18.0.1")
PORT = int(os.environ.get("GSV_PORT", "7070"))
# 共享 token：配了就要求 `X-Gsv-Token`。不配则保持老行为（本地调试用）。
TOKEN = os.environ.get("GSV_TOKEN", "")
PROFILE = os.environ.get("GSV_PROFILE", "/root/work-as-team/config/bot/gsv-voice.json")
MODELS = os.environ.get("GSV_MODELS", "/root/gsv/models")
TIMEOUT_CHARS = 400

_lock = threading.Lock()
_tts = None


def profile() -> dict:
    """读音色配置，并把参考音频的路径映射到本进程看得见的位置。

    为什么需要映射：配置里存的是**宿主**路径（`/root/gsv/soft/ref-*.wav`），
    跑 systemd 时它天然存在；进了容器宿主目录挂在 `/opt/gsv`，同一个文件变成
    `/opt/gsv/soft/ref-*.wav`。`GSV_PATH_MAP=/root/gsv:/opt/gsv` 这一行就是翻译表。
    2026-10-30 实测：不映射时容器里报
    `FileNotFoundError: '/root/gsv/soft/ref-d-死亡CG12.wav'`。
    """
    cfg = json.loads(Path(PROFILE).read_text(encoding="utf-8"))
    mapping = os.environ.get("GSV_PATH_MAP", "")
    if mapping and ":" in mapping:
        old, new = mapping.split(":", 1)
        ref = str(cfg.get("ref") or "")
        if old and ref.startswith(old.rstrip("/") + "/"):
            cfg["ref"] = new.rstrip("/") + ref[len(old.rstrip("/")):]
    return cfg


def tier(text: str) -> dict:
    """按字数挑参数档。配置里的 max_chars 是上界，取第一个够用的。"""
    rows = profile().get("tiers") or []
    n = len((text or "").strip())
    for row in sorted(rows, key=lambda r: int(r.get("max_chars") or 0)):
        if n <= int(row.get("max_chars") or 0):
            return row
    return rows[-1] if rows else {}


def engine():
    global _tts
    if _tts is None:
        from gsv_tts import TTS

        _tts = TTS(models_dir=MODELS, device="cpu", use_bert=True)
    return _tts


def synth(text: str) -> tuple[bytes, float]:
    """一句话 → (wav 字节, 秒数)。CPU 推理，串行（并发只会互相拖慢）。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("没有要念的字")
    if len(text) > TIMEOUT_CHARS:
        raise ValueError(f"一次最多 {TIMEOUT_CHARS} 字，收到 {len(text)} 字")
    cfg = profile()
    params = tier(text)
    keys = ("temperature", "noise_scale", "top_k", "top_p", "speed", "repetition_penalty")
    kwargs = {k: params[k] for k in keys if k in params}
    with _lock:
        tts = engine()
        clip = tts.infer(
            spk_audio_path=cfg["ref"], prompt_audio_path=cfg["ref"],
            prompt_audio_text=cfg["prompt_text"], text=text,
            text_language=cfg.get("language", "zh"),
            prompt_language=cfg.get("language", "zh"), **kwargs,
        )
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, clip.audio_data, clip.samplerate, format="WAV", subtype="PCM_16")
    return buf.getvalue(), float(clip.audio_len_s)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 别让每条请求都刷一行
        pass

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self) -> bool:
        """共享 token。配了 `GSV_TOKEN` 就要求带 `X-Gsv-Token`，没配则保持老行为。

        为什么加：这个服务在 docker 网桥上，任何容器都能连——包括被攻破的 app。
        它花的是 CPU 时间（1.64 秒/字），不该对整套栈免费开放。
        """
        if not TOKEN:
            return True
        return (self.headers.get("X-Gsv-Token") or "") == TOKEN

    def do_GET(self):
        if not self._allowed():
            return self._json(403, {"ok": False, "detail": "缺 X-Gsv-Token"})
        if self.path.split("?")[0] != "/health":
            return self._json(404, {"ok": False, "detail": "只有 /health 与 /tts"})
        cfg = profile()
        return self._json(200, {
            "ok": True, "loaded": _tts is not None, "profile": PROFILE,
            "models": MODELS, "ref": cfg.get("ref"), "tiers": len(cfg.get("tiers") or []),
        })

    def do_POST(self):
        if not self._allowed():
            return self._json(403, {"ok": False, "detail": "缺 X-Gsv-Token"})
        if self.path.split("?")[0] != "/tts":
            return self._json(404, {"ok": False, "detail": "只有 /health 与 /tts"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 64 * 1024:
            return self._json(400, {"ok": False, "detail": "body 大小不对"})
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError as exc:
            return self._json(400, {"ok": False, "detail": f"body 不是 JSON：{exc}"})
        text = str(payload.get("text") or "")
        started = time.monotonic()
        try:
            wav, seconds = synth(text)
        except Exception as exc:  # 合成失败要让调用方退回别的音色，原因得带出去
            return self._json(502, {"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        took = round((time.monotonic() - started) * 1000)
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-Tts-Seconds", f"{seconds:.2f}")
        self.send_header("X-Tts-Ms", str(took))
        self.send_header("Content-Length", str(len(wav)))
        self.end_headers()
        self.wfile.write(wav)


def main() -> None:
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    print(f"gsv-tts 听在 {BIND}:{PORT}，profile={PROFILE}，models={MODELS}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
