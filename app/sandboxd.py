"""沙箱执行器（单独一个容器）：持有 `docker.sock`，只做「起一个 agent 容器」这件事。

## 为什么从 app 里搬出来

`app` 挂着 `/var/run/docker.sock` 等于把宿主 root 交给了一个「跑模型输出」的进程：
模板、prompt、bot 消息里任何一处能被写成命令的地方，都能变成 `docker run --privileged -v /:/host`。
真正需要守护进程的其实只有一件事——按模板声明的矩阵起一个一次性的 agent 容器（见 `app/sandbox.py`）。

所以把这件事挪到这里：**app 不再碰套接字**，它发一个 HTTP 请求，由这个进程决定能不能跑。

## 收窄的是什么（不是「换个地方挂」）

app 能让我做的事只有一件，而且参数被这里限死：

- 镜像：只能是 `AGENT_IMAGE`，被请求里带的镜像名一律拒绝；
- 挂载：只能是 `<宿主工作区根>/task-<id>/<目录名>`，目录名只认裸名（不许 `/`、`..`），
  模式只认 `rw`/`ro` —— 于是**就算 app 被骗了，它也拿不到工作区以外的任何路径**；
- 资源：4g / 1.5 vCPU / 512 pids、`network_disabled=True` 写死在这里；
- 改状态：只有一件事——重启 NapCat 那个固定名字的容器（重签二维码必须重启；误点在 app 那层用一次性码挡）。除此之外不 exec、不 build、不 pull、
  不 rm 别的容器、不读别的容器日志。

宿主路径靠「问自己」得到（同一套理论见 `app/sandbox.py` 顶部注释）：这个容器自己
就挂着 `./workspaces`，守护进程告诉我们的 `Mounts.Source` 就是宿主要的名字。

## 鉴权

`X-Sandbox-Token`，值来自 `.env` 的 `SANDBOX_TOKEN`（与 compose 里两边注入的同一个值）。
没有 token 的请求一律 403——这个端口只发布在 compose 内网，但仍然不该匿名可用。
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import docker

log = logging.getLogger("sandboxd")

PORT = int(os.environ.get("SANDBOX_PORT", "8091"))
TOKEN = os.environ.get("SANDBOX_TOKEN", "")
WORK_ROOT = os.environ.get("SANDBOX_WORK_ROOT", "/srv/workspaces")  # 容器里的工作区根
WORK_DIR = "/work"
MEM_LIMIT = "4g"
NANO_CPUS = 1_500_000_000
PIDS_LIMIT = 512
MAX_TIMEOUT = 600
DEFAULT_TIMEOUT = 120
RESTART_TIMEOUT = 30  # 重启 NapCat 的优雅退出窗口（秒）
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# 沙箱层并发度：默认 1 = 一次只跑一个 agent 容器（与历史行为一致）。
# 改小不会出问题，改大要自己承担 CPU/内存争抢——`work-as-team-plan-design/docs/archive/p6-sandbox-concurrency-estimate.md`。
_MAX = max(1, int(os.getenv("SANDBOX_CONCURRENCY", "1") or 1))
_lock = threading.Semaphore(_MAX)
_client = None


def client():
    global _client
    if _client is None:
        _client = docker.from_env()
    return _client


def host_root() -> str:
    """本容器里 `WORK_ROOT` 对应的宿主路径。"""
    me = client().containers.get(os.environ.get("HOSTNAME", ""))
    for mount in me.attrs.get("Mounts") or []:
        if mount.get("Destination") == WORK_ROOT:
            return mount["Source"]
    raise RuntimeError(f"自己身上没有 {WORK_ROOT} 的挂载，没法把工作区翻译成宿主路径")


def _join(root: str, *parts: str) -> str:
    sep = "\\" if (len(root) > 1 and root[1] == ":") else "/"
    return sep.join([root.rstrip("/\\"), *parts])


class Rejected(Exception):
    """请求不合法（不是内部错误）——带一句话说清为什么不干。"""


def plan(payload: dict) -> dict:
    """把请求变成 docker run 的参数；任何越界都在这里被拒。"""
    image = os.environ.get("AGENT_IMAGE", "work-as-team-agent")
    want = str(payload.get("image") or "").strip()
    if want and want != image:
        raise Rejected(f"只跑 {image!r}，不接受 {want!r}")

    try:
        task_id = int(payload.get("task_id"))
    except (TypeError, ValueError):
        raise Rejected("task_id 必须是一个非负整数")
    # 0 是**故意**放行的：`tests/e2e_sandbox.py` 用 task-0 做自检，tasks.id 从 1 起，
    # 所以它永远不会跟真任务撞。上限只是防止有人拿一个天文数字去拼路径。
    if task_id < 0 or task_id > 1_000_000_000:
        raise Rejected("task_id 必须是一个非负整数")

    mounts = payload.get("mounts") or {}
    if not isinstance(mounts, dict) or not mounts:
        raise Rejected("mounts 不能为空")

    root = _join(host_root(), f"task-{task_id}")
    binds = {}
    for name, mode in mounts.items():
        if not _NAME.match(str(name)):
            raise Rejected(f"目录名不合法：{name!r}（只认字母数字与 ._-）")
        if str(mode) not in ("rw", "ro"):
            raise Rejected(f"{name} 的模式只能是 rw 或 ro，收到 {mode!r}")
        binds[_join(root, name)] = {"bind": f"{WORK_DIR}/{name}", "mode": str(mode)}

    command = payload.get("command") or ["sh", "/probe.sh"]
    if not isinstance(command, list) or not all(isinstance(x, str) for x in command):
        raise Rejected("command 必须是字符串数组")

    timeout = payload.get("timeout") or DEFAULT_TIMEOUT
    try:
        timeout = max(1, min(int(timeout), MAX_TIMEOUT))
    except (TypeError, ValueError):
        raise Rejected("timeout 必须是秒数")

    env = payload.get("env") or {}
    if not isinstance(env, dict):
        raise Rejected("env 必须是对象")
    env = {str(k): str(v) for k, v in env.items()}

    return {
        "image": image,
        "binds": binds,
        "command": command,
        "timeout": timeout,
        "env": env,
        "task_id": task_id,
    }


def execute(spec: dict) -> dict:
    started = time.time()
    container = None
    with _lock:  # 目标机是「agent 并发 1」，串行反而让超时与清理都可预期
        try:
            container = client().containers.run(
                spec["image"],
                command=spec["command"],
                volumes=spec["binds"],
                working_dir=WORK_DIR,
                environment=spec["env"],
                mem_limit=MEM_LIMIT,
                nano_cpus=NANO_CPUS,
                pids_limit=PIDS_LIMIT,
                network_disabled=True,
                labels={"wat.task": str(spec["task_id"]), "wat.role": "agent"},
                detach=True,
            )
            status = container.wait(timeout=spec["timeout"])
            code = int(status.get("StatusCode", -1))
            output = container.logs(stdout=True, stderr=True).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 — 起不来/没跑完都归成「沙箱坏了」
            raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception as exc:  # noqa: BLE001
                    log.warning("删不掉 agent 容器 task=%s：%s", spec["task_id"], exc)
    return {"exit_code": code, "output": output.strip(), "seconds": round(time.time() - started, 2)}


#: 登录二维码在哪个容器的哪个路径（只读：这两个常量写死，不接受请求里的参数）。
NAPCAT_CONTAINER = os.environ.get("NAPCAT_CONTAINER", "work-as-team-napcat-1")
NAPCAT_QR_PATH = os.environ.get("NAPCAT_QR_PATH", "/app/napcat/cache/qrcode.png")


def _untar_first(data: bytes) -> bytes:
    """从 `get_archive` 回来的 tar 里取第一个普通文件的内容。

    为什么不用「在容器里执行一条命令」那个接口：那等于给 sandboxd 开了一个「在别的容器里执行
    任意命令」的口子——而这里只需要读一个已知路径的文件。`get_archive` 是 docker API 的
    只读接口，拿不到执行能力。
    """
    import io as _io
    import tarfile

    try:
        with tarfile.open(fileobj=_io.BytesIO(data)) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    handle = tar.extractfile(member)
                    return handle.read() if handle else b""
    except (tarfile.TarError, OSError):
        return b""
    return b""


def _mtime_of(stat) -> float:
    """`get_archive` 回来的 mtime 可能是 RFC3339 字符串，也可能是数字。

    docker SDK 这一版给的是 `2026-11-12T23:45:00.969815009+08:00`——直接 `float()` 会
    抛 `ValueError`，而它跟「文件不存在」被同一个 `except` 收掉，于是报出来的是
    「读不到这张图」，错得非常误导（图好好在那儿）。
    """
    from datetime import datetime

    raw = stat.get("mtime") if isinstance(stat, dict) else None
    try:
        return float(raw)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(str(raw)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def restart_napcat() -> dict:
    """重启 NapCat（**唯一**一个改状态的活）。

    为什么这个能力放在这儿：重签二维码必须重启 NapCat（旧码不会自己刷新），而 `app`
    已经没有套接字了。这里能做的仍然只有一个固定名字的容器——不能删、不能停别人、
    不能改配置。误点风险在 app 那层用一次性确认码挡（`/api/bot/napcat-restart`）。
    """
    container = client().containers.get(NAPCAT_CONTAINER)
    container.restart(timeout=RESTART_TIMEOUT)
    container.reload()
    return {"container": NAPCAT_CONTAINER, "status": container.status}


class Handler(BaseHTTPRequestHandler):
    server_version = "wat-sandboxd/1"

    def log_message(self, fmt, *args):  # 不往 stderr 刷访问日志，journal 在 app 那边
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 — BaseHTTPRequestHandler 的约定
        if self.path == "/napcat-qr":
            self._napcat_qr()
            return
        if self.path != "/health":
            self._send(404, {"ok": False, "detail": "只有 /health、/napcat-qr 与 /run"})
            return
        try:
            root = host_root()
        except Exception as exc:  # noqa: BLE001
            self._send(503, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"})
            return
        self._send(200, {"ok": True, "agent_image": os.environ.get("AGENT_IMAGE", ""), "host_root": root})

    def _napcat_qr(self) -> None:
        """把 NapCat 容器里那张登录二维码原样吐出来（只读，一个固定文件）。

        为什么这个活落在 sandboxd：登录二维码在 NapCat 容器的 `/app/napcat/cache/qrcode.png`
        里，而 `app` 在 `sandboxd` 上线后已经**不挂 `docker.sock`** 了——它没办法再 `docker cp`。
        与其为了读一张图把套接字还给 app（那等于把宿主 root 还给「跑模型输出」的进程），
        不如在这里多开一个**只读**入口：容器名固定、路径固定、只 GET，不 exec、不写、不删。
        面比 `/run` 还窄——那边能起容器，这边只能读一个 png。

        返回头里带容器内文件的 mtime（秒），页面用来看「这张码是不是已经过期」。
        """
        if TOKEN and self.headers.get("X-Sandbox-Token", "") != TOKEN:
            self._send(403, {"ok": False, "detail": "token 不对"})
            return
        try:
            container = client().containers.get(NAPCAT_CONTAINER)
            stream, stat = container.get_archive(NAPCAT_QR_PATH)
            data = b"".join(chunk for chunk in stream)
            mtime = _mtime_of(stat)
        except Exception as exc:  # noqa: BLE001
            self._send(404, {"ok": False, "detail": (
                f"读不到 {NAPCAT_CONTAINER}:{NAPCAT_QR_PATH}（{type(exc).__name__}: {exc}）。"
                "没登录时这张图可能还没生成：先 docker compose restart napcat，再看容器日志里的二维码地址")})
            return
        png = _untar_first(data)
        if not png:
            self._send(404, {"ok": False, "detail": "归档里没有文件（NapCat 还没生成码？）"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("X-Qr-Mtime", f"{mtime:.0f}")
        self.end_headers()
        self.wfile.write(png)

    def do_POST(self):  # noqa: N802
        if self.path not in {"/run", "/napcat-restart"}:
            self._send(404, {"ok": False, "detail": "只有 /health、/napcat-qr、/run 与 /napcat-restart"})
            return
        if TOKEN and self.headers.get("X-Sandbox-Token", "") != TOKEN:
            self._send(403, {"ok": False, "detail": "token 不对"})
            return
        if self.path == "/napcat-restart":
            try:
                data = restart_napcat()
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"})
                return
            self._send(200, {"ok": True, **data})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as exc:
            self._send(400, {"ok": False, "detail": f"请求体不是 JSON：{exc}"})
            return

        try:
            spec = plan(payload)
        except Rejected as exc:
            self._send(400, {"ok": False, "detail": str(exc)})
            return

        try:
            result = execute(spec)
        except RuntimeError as exc:
            self._send(502, {"ok": False, "detail": str(exc)})
            return
        self._send(200, {"ok": True, **result})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("sandboxd 起在 :%s（镜像 %s，工作区根 %s）", PORT, os.environ.get("AGENT_IMAGE"), WORK_ROOT)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
