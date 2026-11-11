"""沙箱：按需起一个容器，只让它碰该碰的目录（规格 §3.10 / L258 / L265）。

## 谁真的在起容器

这个模块**不再碰 Docker 套接字**。起容器的是 `sandboxd`（`app/sandboxd.py`，单独一个
容器）：它持有 `/var/run/docker.sock`，只接受「镜像固定、挂载必须在工作区里、资源写死」
的请求。原因是 app 里跑的是模型输出，而握着套接字的进程等于宿主 root —— 一旦 prompt
或模板能被写成命令，`docker run --privileged -v /:/host` 就是一条消息的距离。

这里保留的是**不该也不再需要特权的部分**：把模板的 `workspace:` 翻译成矩阵
（`matrix`）、在工作区里把目录建好并放开权限（`prepare` / `_open_up`）、拼宿主路径
（`_join_host`，纯字符串运算，冒烟要测它）。真正执行的那一步是 `run()` 里的一次 HTTP。

## 一个镜像，按需启停

不是每个 Agent 一个镜像，也不是常驻容器：需要执行的时候才起，跑完就删。
资源上限照 L326 抄（4g / 1.5 vCPU / 512 pids）—— 那是「8 GiB 目标机上 agent
并发 1」这条预算真正被兑现的地方；这条写死在 sandboxd 里，请求方改不了。

## 矩阵是数据，翻译才是代码

哪个阶段读哪里、写哪里，写在模板的 `workspace:` 里（§13 缝 3：每个盒子一行）。
这个模块只把那份声明翻译成目录清单，矩阵本身不在这里 —— 写在这儿的话，
加一个阶段就要改一次 Python。

## 为什么必须给**宿主**路径

agent 容器由守护进程创建，而守护进程只在**宿主**上解析 `-v` 的来源。app 容器里的
`/srv/workspaces/task-3/docs` 对它毫无意义。这个翻译现在发生在 sandboxd 里
（它从自己身上的挂载反查宿主名字，原理同下）；app 只需要交出 `{目录名: 模式}`。

而这个宿主路径**不需要人去填**：那个进程可以从守护进程问自己 —— 自己身上那个
挂载的 `Mounts` 项里就写着同一个目录的宿主名字。两个名字由构造保证一致，
比在 .env 里填两遍、然后靠人保证它们指的是同一个目录要可靠。
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

from .config import get_settings

log = logging.getLogger("uvicorn.error")

RUN_TIMEOUT_S = 120

PROBE_COMMAND = ["sh", "/probe.sh"]
WORK_DIR = "/work"  # 容器里所有工作区挂载点的父目录


class SandboxError(RuntimeError):
    """沙箱起不来，或者起得来但问不出该问的东西。"""


@lru_cache(maxsize=1)
def _base() -> str:
    return get_settings().sandbox_url.rstrip("/")


def probe() -> dict:
    """只打 `/health`，不真起容器：给 `/health` 组件用。

    为什么不缓存：判断「现在还通不通」不该复用上一次的答案（`host_root()` 缓存是因为
    宿主路径不会中途变，而进程是否活着会）。
    """
    return _call("/health", timeout=5.0)


def _call(path: str, payload: dict | None = None, *, timeout: float = 30.0) -> dict:
    """向 sandboxd 发一次请求。连不上/不是 2xx 都变成 SandboxError。"""
    url = _base() + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST" if payload is not None else "GET")
    req.add_header("Content-Type", "application/json")
    token = get_settings().sandbox_token
    if token:
        req.add_header("X-Sandbox-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail")
        except Exception:  # noqa: BLE001 — 读不出正文时退回状态码
            detail = None
        raise SandboxError(f"sandboxd 拒绝了这次执行（HTTP {exc.code}）：{detail or exc.reason}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise SandboxError(
            f"连不上沙箱执行器（{url}）：{exc}。compose 里的 sandboxd 起了吗？"
        ) from exc


@lru_cache(maxsize=1)
def host_root() -> str:
    """`workspaces_root` 在**宿主**上的名字（由 sandboxd 从它自己的挂载反查）。"""
    health = _call("/health", timeout=10)
    root = health.get("host_root") or ""
    if not root:
        raise SandboxError(f"sandboxd 没告诉我们宿主工作区路径：{health}")
    return root


def _join_host(root: str, *parts: str) -> str:
    """在**宿主**的路径上拼接。

    app 永远跑在 Linux 容器里，而 `root` 可能是 Windows 路径（这台开发机就是），
    所以不能直接用 os.sep —— 那会拼出 `D:\\a\\workspaces/task-3`，能不能用取决于
    守护进程怎么解析，不该赌。判断依据用只有宿主才有的那个东西：盘符。
    """
    sep = "\\" if (len(root) > 1 and root[1] == ":") else "/"
    return sep.join([root.rstrip("/\\"), *parts])


def matrix(workspace) -> dict[str, str]:
    """模板里的 `workspace:` → {目录名: 'rw'|'ro'}。

    形状校验在 app/templates.py 做（那里能带出 yaml 里的位置）。这里只做归一，
    并且**同一个目录同时出现在两边时以 ro 为准**：多给的权限不会让任何东西报错，
    少给的会立刻显形。
    """
    if not workspace:
        return {}
    kept = {str(d): "rw" for d in (workspace.get("rw") or [])}
    for d in workspace.get("ro") or []:
        kept[str(d)] = "ro"
    return kept


def task_dir(task_id: int) -> Path:
    """任务的工作区，在**本容器里**的路径。"""
    return Path(get_settings().workspaces_root) / f"task-{task_id}"


def prepare(task_id: int, mounts: dict[str, str]) -> None:
    """把任务的工作区目录建出来。

    只读的那些也建：不建的话 `-v` 会在宿主上把它建成一个 root 拥有的空目录，
    在 Linux 上那等于给后面某个阶段的写权限埋一颗雷。由 app 建，主人就对。
    """
    root = task_dir(task_id)
    root.mkdir(parents=True, exist_ok=True)
    for name in mounts:
        (root / name).mkdir(parents=True, exist_ok=True)
    # 沙箱容器以 10001 跑，app 进程不是那个 uid。两边都要能落盘（app 写 ```file
    # 产物、沙箱写工具结果），所以目录放宽到 0777——只在任务工作区，不外溢。
    for path in (root, *(root / name for name in mounts)):
        _open_up(path)


def _open_up(path: Path, depth: int = 4) -> None:
    """把 `path` 及其下已存在的目录放宽到 0777。

    只放宽目录、不动文件权限。深一点是必要的：`src/`、`tests/` 这些子目录是沙箱
    （uid 10001）建的，下一轮 app（别的 uid）往里 `write_text` 就 EACCES——#633 就是
    这么连续失败三轮的。
    """
    try:
        os.chmod(path, 0o777)
    except OSError:
        return
    if depth <= 0 or not path.is_dir():
        return
    for child in path.iterdir():
        if child.is_dir() and child.name not in (".git", "__pycache__", "node_modules"):
            _open_up(child, depth - 1)


def mounts_for(task_id: int, mounts: dict[str, str]) -> dict[str, dict]:
    """{宿主路径: {"bind": 容器路径, "mode": …}} —— 只是给人看的翻译，本地不再用它起容器。

    真正拼 `-v` 的是 sandboxd（它必须自己反查宿主路径，app 看不见那一层）。
    保留这个函数是因为 e2e/冒烟要打印「声明被翻译成了什么」，而两份翻译逻辑
    用的是同一个 `_join_host`。
    """
    root = _join_host(host_root(), f"task-{task_id}")
    return {
        _join_host(root, name): {"bind": f"{WORK_DIR}/{name}", "mode": mode}
        for name, mode in mounts.items()
    }


def run(
    task_id: int,
    mounts: dict[str, str],
    *,
    command: list[str] | None = None,
    timeout: int = RUN_TIMEOUT_S,
    declared: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict:
    """请 sandboxd 起一个 agent 容器跑一条命令 → {exit_code, output, seconds}。

    **命令失败不是异常**：退出码是结果。异常只留给「容器没起来 / 没跑完」——
    那两种情况调用方没有退出码可看，只能当成沙箱本身坏了。

    `declared` 只有 tests/e2e_sandbox.py 会传：让「声明」和「实际挂载」故意不一致，
    用来证明 probe.sh 真的在比对这两个东西、而不是永远返回 0。生产路径不传它，
    于是两份东西来自同一个字典，按构造就不可能不一致。
    """
    if not mounts:
        return {"exit_code": 0, "output": "（该阶段没有声明工作区，没起容器）", "seconds": 0.0}

    prepare(task_id, mounts)
    says = declared if declared is not None else mounts
    env = {
        "SANDBOX_RW": " ".join(d for d, m in says.items() if m == "rw"),
        "SANDBOX_RO": " ".join(d for d, m in says.items() if m == "ro"),
    }
    # 门禁需要知道「在哪个比赛上校验形状」（Q12 的合法标签由 config/competitions.yaml
    # 决定，不写死在命令里）。这是只读事实，不是秘钥。
    if extra_env:
        env.update(extra_env)

    got = _call(
        "/run",
        {
            "task_id": task_id,
            "image": get_settings().agent_image,
            "mounts": dict(mounts),
            "command": command or PROBE_COMMAND,
            "timeout": timeout,
            "env": env,
        },
        # 给执行留出它自己的超时 + 起容器的开销（sandboxd 内部还有 MAX_TIMEOUT 兜底）
        timeout=timeout + 60,
    )
    return {
        "exit_code": int(got.get("exit_code", -1)),
        "output": str(got.get("output") or "").strip(),
        "seconds": float(got.get("seconds") or 0.0),
    }
