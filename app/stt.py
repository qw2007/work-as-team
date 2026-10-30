"""把 wav 转成文字：本地 SenseVoiceSmall（ONNX），不联网、不按次收费。

**为什么不放 app 里**：int8 权重 241 MB，跑起来 RSS 400 MB 往上，而 app 的
mem_limit 是 512m（要留给面板、worker、调度器）。真机试过，推理进程被内核
OOM 杀掉（rc=137）。所以它跑在独立的 `stt` 容器里，app 用 HTTP 问它。

模型从 ModelScope 拉（国内 17 MB/s，比 HF 那些解析不到的域名靠谱得多）：
- `iic/SenseVoiceSmall-onnx`：量化后的 onnx 与配置
- `iic/SenseVoiceSmall`：`chn_jpn_yue_eng_ko_spectok.bpe.model`（分词的 bpe，
  只在那份 PyTorch 仓库里；少了它 funasr_onnx 会在加载时报 NOT_FOUND）

首次用之前调一次 `ensure_model()`；之后 `transcribe(wav_bytes)` 走缓存。
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time
import urllib.request
import wave

log = logging.getLogger("uvicorn.error")

MODEL_DIR = os.environ.get("STT_MODEL_DIR", "/srv/models/sensevoice")
MIRROR = "https://www.modelscope.cn/api/v1/models"

# (仓库, 文件名, 字节数) —— 大小是硬校验：镜像返回一个 404 页面也当下载成功的话，
# 后面推理会报一个跟真正原因无关的错（"找不到某个 tensor"）。
ASSETS = (
    ("iic/SenseVoiceSmall-onnx", "config.yaml", 1855),
    ("iic/SenseVoiceSmall-onnx", "configuration.json", 56),
    ("iic/SenseVoiceSmall-onnx", "am.mvn", 11203),
    ("iic/SenseVoiceSmall-onnx", "tokens.json", 352064),
    ("iic/SenseVoiceSmall-onnx", "model_quant.onnx", 241216270),
    ("iic/SenseVoiceSmall", "chn_jpn_yue_eng_ko_spectok.bpe.model", 377341),
)

_model = None
_model_lock = threading.Lock()  # 只保护「加载一次」这件事
_run_lock = threading.Lock()  # onnxruntime 的 session 不是线程安全的，推理排队

# 专有名词纠错表：SenseVoice 是通用中文模型，人名/术语最容易听错。
# 2026-10-29 实测：它把「妲霏雨」听成「达菲语」。
# 顺序有意义（长的先换），只做整词替换，不做模糊匹配——宁可漏改，别乱改。
CORRECTIONS = (
    ("达菲语", "妲霏雨"),
    ("妲非雨", "妲霏雨"),
    ("达霏雨", "妲霏雨"),
    ("妲妃雨", "妲霏雨"),
    ("打菲雨", "妲霏雨"),
    ("签夏", "千夏"),
    ("乾夏", "千夏"),
)


def _path(name: str) -> str:
    return os.path.join(MODEL_DIR, name)


def _fetch(repo: str, name: str, size: int) -> str:
    path = _path(name)
    if os.path.exists(path) and os.path.getsize(path) == size:
        return path
    os.makedirs(MODEL_DIR, exist_ok=True)
    url = f"{MIRROR}/{repo}/repo?Revision=master&FilePath={name}"
    tmp = path + ".part"
    started = time.monotonic()
    with urllib.request.urlopen(url, timeout=300) as resp, open(tmp, "wb") as fh:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
    got = os.path.getsize(tmp)
    if got != size:
        os.unlink(tmp)
        raise RuntimeError(f"{name} 下了 {got} 字节，应该是 {size} —— 镜像可能给你一个错误页")
    os.replace(tmp, path)
    log.info("STT 模型 %s %d 字节，%.1fs", name, got, time.monotonic() - started)
    return path


def ensure_model() -> bool:
    """把五个文件备齐。已经齐了就是几个 stat，很快。"""
    try:
        for repo, name, size in ASSETS:
            _fetch(repo, name, size)
        return True
    except Exception as exc:  # noqa: BLE001 —— 下载失败只影响语音，别把服务打挂
        log.warning("STT 模型没备齐：%s: %s", type(exc).__name__, exc)
        return False


def _load():
    global _model
    with _model_lock:
        if _model is None:
            if not ensure_model():
                raise RuntimeError("STT 模型不可用（见上一条日志）")
            from funasr_onnx import SenseVoiceSmall

            t0 = time.monotonic()
            _model = SenseVoiceSmall(MODEL_DIR, batch_size=1, quantize=True)
            log.info("STT 识别器就绪，加载 %.1fs", time.monotonic() - t0)
        return _model


def clean(text: str) -> str:
    """去掉 SenseVoice 的 <|zh|><|HAPPY|><|Speech|><|woitn|> 这类标签，再纠专有名词。

    纠错放在这里（而不是给模型加热词）的理由：`funasr-onnx` 的 SenseVoice 接口
    没有热词参数，而名字听错是「一错就显眼」的那类错——先按表修，成本为零。
    """
    out = []
    i = 0
    while i < len(text):
        if text.startswith("<|", i):
            end = text.find("|>", i)
            if end != -1:
                i = end + 2
                continue
        out.append(text[i])
        i += 1
    cleaned = "".join(out).strip()
    for wrong, right in CORRECTIONS:
        cleaned = cleaned.replace(wrong, right)
    return cleaned


def warmup() -> None:
    """把模型先加载进内存。

    `ensure_model()` 只保证文件在本地，`_load()` 才是那 17 秒（2026-10-28 实测
    首条语音 16851ms）。启动时后台跑一次，第一条语音就不用等。
    """
    try:
        _load()
        log.info("STT 预热完成（模型已进内存）")
    except Exception as exc:  # noqa: BLE001 —— 预热失败不该让服务起不来
        log.warning("STT 预热失败（第一条语音会慢）：%s: %s", type(exc).__name__, exc)


def ready() -> bool:
    return _model is not None


def _to_16k(wav: bytes) -> bytes:
    """任何采样率/声道的 PCM16 wav → 16k 单声道 wav（SenseVoice 只吃这个）。

    NapCat 的 `get_record(out_format='wav')` 交出来的是 24k 上下，QQ 原声还可能是
    8k——重采样这一步省不掉。用 scipy（funasr_onnx 本来就带它），别为它再装一个库。
    """
    with wave.open(io.BytesIO(wav), "rb") as w:
        frames = w.getnframes()
        rate = w.getframerate()
        channels = w.getnchannels()
        width = w.getsampwidth()
        raw = w.readframes(frames)
    if not frames:
        return b""
    if width != 2:
        raise ValueError(f"要 16 位 PCM，收到 {width * 8} 位")
    import numpy as np

    samples = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        from math import gcd

        from scipy.signal import resample_poly

        step = gcd(16000, rate)
        samples = resample_poly(samples, 16000 // step, rate // step)
    pcm = np.clip(samples, -32768, 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


def transcribe(wav: bytes) -> str:
    """wav 字节 → 文字。空音频返回空串。"""
    pcm = _to_16k(wav)
    if not pcm:
        return ""
    model = _load()
    # funasr_onnx 只吃文件路径，所以落一个临时文件（已经是 16k 单声道，几秒一个）。
    import tempfile

    with tempfile.NamedTemporaryFile("wb", suffix=".wav", delete=False) as tmp:
        tmp.write(pcm)
        path = tmp.name
    try:
        with _run_lock:
            result = model([path], language="zh", use_itn=True)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return clean(str(result[0]) if result else "")
