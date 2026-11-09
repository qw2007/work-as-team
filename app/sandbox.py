"""沙箱：按需起一个容器，只让它碰该碰的目录（规格 §3.10 / L258 / L265）。

## 一个镜像，按需启停

不是每个 Agent 一个镜像，也不是常驻容器：需要执行的时候才起，跑完就删。
资源上限照 L326 抄（4g / 1.5 vCPU / 512 pids）—— 那是「8 GiB 目标机上 agent
并发 1」这条预算真正被兑现的地方。

## 矩阵是数据，翻译才是代码

哪个阶段读哪里、写哪里，写在模板的 `workspace:` 里（§13 缝 3：每个盒子一行）。
这个模块只把那份声明翻译成 `docker run -v`、把目录建出来、把容器起起来。
矩阵本身不在这里 —— 写在这儿的话，加一个阶段就要改一次 Python。

## 为什么必须给**宿主**路径

app 在容器里，agent 容器由守护进程创建，而守护进程只在**宿主**上解析 `-v` 的
来源。所以 app 容器里的 `/srv/workspaces/task-3/docs` 对它毫无意义，要给它
`D:\\DSh\\work-AS-team\\workspaces\\task-3\\docs`（Linux 上是另一种写法）。

而这个宿主路径**不需要人去填**：app 可以从守护进程问自己 —— 自己身上那个
挂载的 `Mounts` 项里就写着同一个目录的宿主名字。两个名字由构造保证一致，
比在 .env 里填两遍、然后靠人保证它们指的是同一个目录要可靠。
"""

from __future__ import annotations

import logging
import os
import time
from functools import lru_cache
from pathlib import Path

import docker
from docker.errors import NotFound

from .config import get_settings

log = logging.getLogger("uvicorn.error")

# 规格 L326 给 agent 容器的三行预算。写在代码里而不是模板里：模板描述「做什么」，
# 这里描述「最多能用多少机器」—— 后者是部署约束，不该由模板作者随手改。
MEM_LIMIT = "4g"
NANO_CPUS = 1_500_000_000  # 1.5 vCPU
PIDS_LIMIT = 512
RUN_TIMEOUT_S = 120

PROBE_COMMAND = ["sh", "/probe.sh"]
WORK_DIR = "/work"  # 容器里所有工作区挂载点的父目录


class SandboxError(RuntimeError):
    """沙箱起不来，或者起得来但问不出该问的东西。"""


@lru_cache(maxsize=1)
def _client():
    try:
        return docker.from_env()
    except Exception as exc:  # noqa: BLE001 — 连不上守护进程的原因不止一种，都归成 SandboxError
        raise SandboxError(
            f"连不上 Docker 守护进程：{exc}。"
            f"沙箱要起兄弟容器，app 必须挂上 /var/run/docker.sock（见 docker-compose.yml）"
        ) from exc


@lru_cache(maxsize=1)
def _me() -> dict:
    """app 自己的容器信息，用来反查宿主路径。"""
    name = os.environ.get("HOSTNAME", "")
    try:
        return _client().containers.get(name).attrs
    except NotFound as exc:
        raise SandboxError(
            f"用 HOSTNAME={name!r} 找不到自己的容器：{exc}。"
            f"沙箱靠它反查宿主路径，所以 app 得能在守护进程里看见自己（默认就能，"
            f"除非把 hostname 改成了别的）"
        ) from exc


@lru_cache(maxsize=1)
def host_root() -> str:
    """`workspaces_root` 在**宿主**上的名字。

    这是整个模块存在的理由：守护进程只在宿主上解析 `-v` 的来源。app 看不见宿主，
    但它看得见自己 —— 自己身上那个挂载就写着同一个目录的宿主名字。
    """
    root = get_settings().workspaces_root
    for mount in _me().get("Mounts") or []:
        if mount.get("Destination") == root:
            return mount["Source"]
    raise SandboxError(
        f"app 自己身上没有 {root} 这个挂载 —— docker-compose.yml 里必须把工作区"
        f"目录挂进来（`./workspaces:{root}`）。而且要是**绑定挂载**：named volume 的"
        f"Source 是守护进程内部的路径，挂给兄弟容器属于未定义行为"
    )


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
    """{宿主路径: {"bind": 容器路径, "mode": "rw"|"ro"}} —— 就是 docker run 的 -v。"""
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
    """起一个 agent 容器跑一条命令，跑完删掉 → {exit_code, output, seconds}。

    **命令失败不是异常**：退出码是结果。异常只留给「容器没起来 / 没跑完」——
    那两种情况调用方没有退出码可看，只能当成沙箱本身坏了。

    `declared` 只有 tests/e2e_sandbox.py 会传：让「声明」和「实际挂载」故意不一致，
    用来证明 probe.sh 真的在比对这两个东西、而不是永远返回 0。生产路径不传它，
    于是两份东西来自同一个字典，按构造就不可能不一致。
    """
    if not mounts:
        return {"exit_code": 0, "output": "（该阶段没有声明工作区，没起容器）", "seconds": 0.0}

    prepare(task_id, mounts)
    image = get_settings().agent_image
    says = declared if declared is not None else mounts
    env = {
        "SANDBOX_RW": " ".join(d for d, m in says.items() if m == "rw"),
        "SANDBOX_RO": " ".join(d for d, m in says.items() if m == "ro"),
    }
    # 门禁需要知道「在哪个比赛上校验形状」（Q12 的合法标签由 config/competitions.yaml
    # 决定，不写死在命令里）。这是只读事实，不是秘钥。
    if extra_env:
        env.update(extra_env)
    started = time.time()
    container = None
    try:
        try:
            container = _client().containers.run(
                image,
                command=command or PROBE_COMMAND,
                volumes=mounts_for(task_id, mounts),
                working_dir=WORK_DIR,
                environment=env,
                mem_limit=MEM_LIMIT,
                nano_cpus=NANO_CPUS,
                pids_limit=PIDS_LIMIT,
                # 现在跑的是自检命令，不需要网络，所以干脆不给：**能连网的沙箱是
                # 默认可连网的沙箱**。D5 需要它访问网关时再显式接上，并在这一行
                # 写下理由。
                network_disabled=True,
                labels={"wat.task": str(task_id), "wat.role": "agent"},
                detach=True,
            )
        except Exception as exc:  # noqa: BLE001 — 起不来的原因（没镜像、没权限、没守护进程）都归成 SandboxError
            raise SandboxError(
                f"起不了 agent 容器（镜像 {image!r}）：{exc}。"
                f"镜像要先建出来：docker build -f Dockerfile.agent -t {image} ."
            ) from exc

        try:
            status = container.wait(timeout=timeout)
            exit_code = int(status.get("StatusCode", -1))
            output = container.logs(stdout=True, stderr=True).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 — 超时/连接断了；容器由下面的 finally 收拾
            raise SandboxError(f"agent 容器没跑完（超过 {timeout}s 或连接断了）：{exc}") from exc
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception as exc:  # noqa: BLE001 — 删不掉一个临时容器不该把这一阶段拖垮
                log.warning("删不掉 agent 容器 task=%s：%s", task_id, exc)

    return {
        "exit_code": exit_code,
        "output": output.strip(),
        "seconds": round(time.time() - started, 2),
    }
