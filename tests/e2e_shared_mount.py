"""同一个宿主目录被两个 agent 容器同时 rw 挂载——直连 docker 才能测出来。

    docker compose exec -T sandboxd python tests/e2e_shared_mount.py

**为什么不让它走沙箱接口**：`app/sandboxd.py:143` 的 `with _lock:` 把
`containers.run → wait → remove` 整段串起来（注释：「目标机是 agent 并发 1」）。
走 `sandbox.run()` 的话，第二个容器永远等第一个结束，测出来的必然是「互斥成立」
的假绿——那不是门禁在互斥，而是沙箱根本不给你并发。被测对象是「两个容器能不能同时
存在并抢同一路径」，所以这里自己起两个容器。

三个前提，缺一条结论就是错的：

  1. **shared/ 由测试自己 `mkdir(parents=True)` + `chmod(0o777)`**。agent 镜像以
     uid 10001 跑，宿主上 `root:755` 的目录会让两个容器都 `Permission denied`——
     看起来像「互斥」，实际是两个都没写进去。顺带：不能靠「宿主上有人先建好」，
     否则测试的第一次运行永远是红的。
  2. **网络关掉**（`network_disabled=True`），与生产 agent 容器同构。
  3. **跑完删容器 + 删 shared/**。残留的锁目录会让下一轮 `mkdir` 直接 `File exists`，
     把「互斥成立」误报成 flaky。

它证明三件事：
  1. docker/sandboxd 不会因为「同一宿主路径被两个容器同时 rw 挂载」报错（没有
     `already allocated` 之类）；
  2. 两个容器看到的是**同一份实时文件**（各自追加，最终行数不丢）；
  3. `mkdir` 的互斥语义在跨容器下成立（第一个 0，第二个 9）——这就是门禁要依赖的东西。
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

WORK_ROOT = Path(os.environ.get("SANDBOX_WORK_ROOT", "/srv/workspaces"))
SHARED = WORK_ROOT / "shared"
IMAGE = os.environ.get("AGENT_IMAGE", "work-as-team-agent")
LINES = 30
PREFIX_A = "a"
PREFIX_B = "b"


def writer(prefix: str) -> list[str]:
    # entrypoint 已经是 sh，这里只能给 `-c <脚本>`：再多一个 "sh" 会被 sh 当成脚本文件名
    return ["-c",
            f"i=0; while [ $i -lt {LINES} ]; do echo {prefix}$i >> /work/shared/log.txt; "
            f"i=$((i+1)); sleep 0.05; done; sleep 2"]


def main() -> int:
    import docker  # noqa: PLC0415 - 只有这个 e2e 需要它
    from app import sandboxd  # noqa: PLC0415 - 用它把「容器里看到的路径」换成「宿主路径」

    bad = 0

    def check(cond: bool, why: str) -> None:
        nonlocal bad
        print(("  ok  " if cond else "  !!  ") + why)
        if not cond:
            bad += 1

    client = docker.from_env()
    SHARED.mkdir(parents=True, exist_ok=True)
    # 见前提 1：不 chmod 就是「两个容器都写不进去」，会伪装成互斥成立。
    os.chmod(SHARED, 0o777)
    log = SHARED / "log.txt"
    if log.exists():
        log.unlink()

    # 宿主路径 ≠ 容器路径：docker daemon 在宿主上解析 -v 的左边，所以要给
    # sandboxd 自己算出来的宿主根（`sandboxd.host_root()`），不是 /srv/workspaces。
    # 第一版就是直接写 /srv/workspaces/shared，容器一个都起不来（源目录不存在）。
    host_shared = Path(sandboxd.host_root()) / "shared"
    binds = {str(host_shared): {"bind": "/work/shared", "mode": "rw"}}
    boxes = []
    try:
        print(f"agent 镜像   {IMAGE}")
        print(f"共享目录     {SHARED}")

        print("--- 1. 两个容器同时 rw 挂同一个宿主目录")
        for name, prefix in (("mt-a", PREFIX_A), ("mt-b", PREFIX_B)):
            box = client.containers.run(
                IMAGE,
                entrypoint=["sh"],
                command=writer(prefix),
                volumes=binds,
                network_disabled=True,
                detach=True,
                name=f"wat-e2e-{name}-{int(time.time())}",
                labels={"wat.e2e": "shared-mount"},
            )
            boxes.append(box)
        time.sleep(1.5)

        alive = 0
        for box in boxes:
            box.reload()
            alive += int(box.status == "running")
        check(alive == 2, f"两个容器同时活着（{alive}/2）——没有 already allocated 之类")

        seen = 0
        for box in boxes:
            seen += int(log.exists() and log.stat().st_size > 0)
        check(seen == 2, "两个容器写的是同一个文件（挂载点解析到同一 inode）")

        for box in boxes:
            box.wait(timeout=120)
        total = len(log.read_text(encoding="utf-8").splitlines())
        a = sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.startswith(PREFIX_A))
        b = total - a
        check(total == LINES * 2, f"最终 {total} 行（期望 {LINES * 2}），没有丢写")
        check(a == LINES and b == LINES, f"两个容器各写了 {LINES} 行（a={a} b={b}）——共享可见，不是各写各的")

        print("--- 2. 跨容器的 mkdir 互斥（门禁要依赖的语义）")

        def run_once(script: str) -> int:
            # 不用 run(remove=True) 拿返回值：它在非零退出时抛 ContainerError，
            # 而这里「退出码 9」正是要断言的结论。detach + wait 才能拿到干净的数字。
            box = client.containers.run(
                IMAGE, entrypoint=["sh"], command=["-c", script],
                volumes=binds, network_disabled=True, detach=True,
            )
            try:
                return int(box.wait(timeout=120).get("StatusCode", -1))
            finally:
                box.remove(force=True)

        first = run_once("mkdir /work/shared/lock || exit 9")
        check(first == 0, f"第一个 mkdir 成功（退出码 {first}）")
        second = run_once("mkdir /work/shared/lock || exit 9")
        check(second == 9, f"第二个 mkdir 被拒（退出码 {second}，期望 9）")
    finally:
        for box in boxes:
            try:
                box.remove(force=True)
            except Exception as exc:  # noqa: BLE001
                print(f"  清理容器失败：{exc}")
        # 见前提 3：不清干净，下一轮 mkdir 会 File exists，把设计好的失败当成 flaky。
        shutil.rmtree(SHARED, ignore_errors=True)

    print()
    print("RESULT:", "PASS" if bad == 0 else f"FAIL ({bad})")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
