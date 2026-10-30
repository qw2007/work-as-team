"""千夏的声音：宿主上的 GPT-SoVITS 克隆服务（`scripts/gsv_server.py`）。

为什么要分两段：这台机器的推理引擎装在宿主的 `/root/gsv/venv`（torch，1.7G），
app 镜像里没有它，也装不下（磁盘只剩 6G）。所以 app 只管「把话交给它、把它回的 wav
再交给 brain 压成 silk」，合成本身在宿主上跑。

没配 `GSV_URL` 或服务没起来时，`synth()` 抛异常——调用方（`bot_media.speak`）会退回
微软音色。**音色坏了可以退回，回复不能消失。**
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_PROFILE = "/srv/config/gsv-voice.json"
DEFAULT_TIMEOUT = 90.0


def url() -> str:
    return (os.environ.get("GSV_URL") or "").rstrip("/")


def _auth() -> dict:
    """共享 token 头。服务端配了 `GSV_TOKEN` 就必须带，没配则什么都不加。

    这条不是装饰：合成服务原本对**所有容器**开放、无认证，花的是 CPU 时间
    （1.64 秒/字）。token 让「谁能白嫖算力」有个答案。
    """
    token = (os.environ.get("GSV_TOKEN") or "").strip()
    return {"X-Gsv-Token": token} if token else {}


def ready() -> bool:
    return bool(url())


def timeout() -> float:
    try:
        return max(5.0, float(os.environ.get("GSV_TIMEOUT") or DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT


def profile_path() -> str:
    return os.environ.get("GSV_PROFILE") or DEFAULT_PROFILE


def tiers() -> list[dict]:
    """读配置里的参数档。读不到就返回空表（服务端自己还有一份，不会因为这里缺就废）。"""
    try:
        data = json.loads(open(profile_path(), encoding="utf-8").read())
    except (OSError, ValueError):
        return []
    rows = data.get("tiers") or []
    return sorted(rows, key=lambda r: int(r.get("max_chars") or 0))


def tier_for(text: str) -> dict:
    n = len((text or "").strip())
    for row in tiers():
        if n <= int(row.get("max_chars") or 0):
            return row
    return {}


def synth(text: str) -> bytes:
    """一句话 → wav 字节。失败就抛，让调用方退回别的音色。"""
    base = url()
    if not base:
        raise RuntimeError("没配 GSV_URL")
    text = (text or "").strip()
    if not text:
        raise ValueError("没有要念的字")
    body = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base + "/tts", data=body,
        headers={"Content-Type": "application/json", **_auth()}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout()) as response:
            wav = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"合成服务拒了：{detail}") from exc
    if not wav.startswith(b"RIFF"):
        raise RuntimeError("合成服务回来的不是 wav")
    return wav


def state() -> dict:
    """给面板看：没配就说没配，配了就说地址（不探活——探活会把 2.6 秒摊到页面上）。"""
    base = url()
    if not base:
        return {"ok": False, "detail": "没配 GSV_URL（用微软音色）", "url": ""}
    row = tier_for("短句")
    return {"ok": True, "detail": f"千夏音色已接（{base}）", "url": base,
            "tier": {k: row.get(k) for k in ("temperature", "noise_scale", "speed")}}
