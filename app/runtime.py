"""这台机器现在能承受多少活：CPU、内存、磁盘、GPU、容器限额。

为什么单独一个模块：并行 worker 池（P5.1）需要一个「别把自己压死」的依据，
而这个依据必须来自**运行时事实**，不是配置文件里的愿望。
把它放在 config 里，换一台机器就要手改；放在这里，部署完就自动对上。

三个纪律：

1. **只读、不缓存风险**：所有探测都只读 /proc、shutil、`docker info` 之类，
   不碰业务库、不改任何状态。缓存 30 秒，避免每个请求都去问一次 docker。
2. **探测失败就诚实说不知道**：拿不到 GPU、拿不到 docker，字段写 `None` 并在
   `notes` 里留一句原因——绝不用「默认 0」冒充事实。
3. **推荐的并发数是有上限的推断，不是承诺**：`suggested_workers` 取
   `min(cpu//2, 内存 GiB//2, MAX_WORKERS)`；它只用来给 P5.1 一个默认值，
   真跑时以实测为准。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

CACHE_SECONDS = float(os.environ.get("RUNTIME_CACHE_SECONDS") or 30)
MAX_WORKERS = int(os.environ.get("MAX_WORKERS") or 4)

_cache: dict | None = None
_cached_at = 0.0


def _cpus() -> int:
    try:
        return len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except AttributeError:
        return os.cpu_count() or 1


def _memory_gib() -> float | None:
    """容器里 /proc/meminfo 是宿主的值，cgroup 才是真正的限额。"""
    for path, scale in (
        ("/sys/fs/cgroup/memory.max", 1),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", 1),
    ):
        try:
            raw = Path(path).read_text().strip()
        except OSError:
            continue
        if raw and raw != "max":
            try:
                return round(int(raw) / scale / 1024**3, 2)
            except ValueError:
                continue
    try:
        info = Path("/proc/meminfo").read_text()
    except OSError:
        return None
    for line in info.splitlines():
        if line.startswith("MemTotal:"):
            return round(int(line.split()[1]) / 1024**2, 2)
    return None


def _disk(path: str = "/") -> dict | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return {
        "path": path,
        "total_gib": round(usage.total / 1024**3, 1),
        "free_gib": round(usage.free / 1024**3, 1),
        "used_pct": round(100 * usage.used / usage.total, 1) if usage.total else None,
    }


def _gpu() -> list[dict] | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            rows.append({"name": parts[0], "memory_mib": int(parts[1]), "used_mib": int(parts[2])})
    return rows or None


def _docker() -> str | None:
    exe = shutil.which("docker")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "version", "--format", "{{.Server.Version}}"],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def facts() -> dict:
    """当前运行时事实。字段缺失一律 None，并在 `notes` 里说明原因。"""
    global _cache, _cached_at
    now = time.monotonic()
    if _cache is not None and now - _cached_at < CACHE_SECONDS:
        return _cache

    notes: list[str] = []
    cpus = _cpus()
    mem = _memory_gib()
    if mem is None:
        notes.append("读不到内存限额")
    disk = _disk()
    gpu = _gpu()
    if gpu is None:
        notes.append("没有 nvidia-smi（无 GPU 或未安装驱动）")
    docker = _docker()
    if docker is None:
        notes.append("读不到 docker 版本（可能没装或没权限）")

    mem_workers = int(mem // 2) if mem else 1
    suggested = max(1, min(cpus // 2 or 1, mem_workers, MAX_WORKERS))

    _cache = {
        "cpus": cpus,
        "memory_gib": mem,
        "disk": disk,
        "gpu": gpu,
        "docker_version": docker,
        "max_workers": MAX_WORKERS,
        "suggested_workers": suggested,
        "notes": notes,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _cached_at = now
    return _cache


def suggested_workers() -> int:
    """P5.1 并行池的默认并发度。"""
    return int(facts().get("suggested_workers") or 1)
