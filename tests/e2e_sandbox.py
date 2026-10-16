"""沙箱挂载矩阵的端到端证明：真起容器，真读真写。

    docker compose exec -T app python tests/e2e_sandbox.py

它**不花钱**（一次模型调用都没有），只起 agent 容器跑自检，所以可以随时跑。
但它要两样东西在场：挂进来的 docker.sock，和已经建好的 agent 镜像——

    docker build -f Dockerfile.agent -t work-as-team-agent .

它证明四件事，每一件都对应一种「写错了也不报错」的失败：

  1. 每个阶段的工作区目录都真的建出来了
  2. 模板说是 rw 的目录，容器里真的能写
  3. 模板说是 ro 的目录，容器里真的写不进去（Read-only file system）
  4. **声明与实际不一致时，自检真的会失败** —— 这一条是给前三条的：一个永远
     返回 0 的自检也能让 1–3 全过。只有「明知是错的组合必须失败」才能证明这个
     自检有牙齿。

第 4 条最初写成了「把 goal 的 rw/ro 对调」，结果**它通过了** —— 这个错法本身就
说明了 probe 的边界：对调之后挂载也跟着对调，声明和实际依然一致，所以自检没有
理由报错。正确的不一致只能从外面造：挂载用一套、环境变量用另一套（见 `mismatched`）。

于是两块保证是分开的，缺哪一块都有一种错法谁也看不见：

  - 声明 ↔ 挂载一致 → 这里（要起容器才能验）
  - 声明 ↔ 规格 §3.10 的角色分工 → tests/test_smoke.py 的 `roles` 那一节（纯数据）
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import sandbox, templates  # noqa: E402

# 专用一个不会被认领的任务号：tasks.id 从 1 开始，所以 task-0 永远不会和真任务撞，
# 也不会被 worker 当成自己的活。
TASK_ID = 0


def show(title: str, outcome: dict) -> None:
    print(f"  {title}  exit={outcome['exit_code']}  {outcome['seconds']}s")
    for line in outcome["output"].splitlines():
        print(f"    {line}")


def main() -> int:
    doc = templates.load_template("default")
    print(f"agent 镜像   {sandbox.get_settings().agent_image}")
    print(f"宿主工作区   {sandbox.host_root()}")
    print(f"容器内工作区 {sandbox.get_settings().workspaces_root}")
    print()

    bad = 0
    for stage in doc["stages"]:
        mounts = sandbox.matrix(stage.get("workspace"))
        rw = sorted(d for d, m in mounts.items() if m == "rw")
        ro = sorted(d for d, m in mounts.items() if m == "ro")
        print(f"--- {stage['id']}   rw={rw}   ro={ro}")
        outcome = sandbox.run(TASK_ID, mounts)
        show("自检", outcome)
        if outcome["exit_code"] != 0:
            bad += 1

        # 目录是**累积**的：task-0 被六个阶段共用，所以只断言「声明过的都在」，
        # 不能断言「正好相等」——那会在 eng 阶段（它新增 deploy/scripts）假报错。
        on_disk = {p.name for p in sandbox.task_dir(TASK_ID).iterdir()}
        missing = sorted(set(mounts) - on_disk)
        if missing:
            print(f"    !! 声明了但磁盘上没有的目录：{missing}")
            bad += 1
        leftovers = sorted(p.name for p in sandbox.task_dir(TASK_ID).rglob(".sandbox-probe"))
        if leftovers:
            print(f"    !! 自检留下的探针文件没清掉：{leftovers}")
            bad += 1
        print()

    # 有牙齿的那一条：让**实际挂载**和**声明**故意不一致，自检必须失败。
    #
    # 这里不能靠「把矩阵写反」——写反之后挂载也跟着反了，两者依然一致（试过，
    # 它通过了）。必须从外面把两个东西拆开：容器怎么挂是一套，环境变量说它该是
    # 什么是另一套。两个方向都要试，只试一个方向的话，「把 rw 当 ro」和
    # 「把 ro 当 rw」这两种错法里总有半边测不到。
    print("--- 反向用例：声明与实际挂载不一致，自检必须 exit != 0")
    for what, actual, said in (
        ("声明 docs 可写，实际挂成只读", {"docs": "ro"}, {"docs": "rw"}),
        ("声明 docs 只读，实际挂成读写", {"docs": "rw"}, {"docs": "ro"}),
    ):
        outcome = sandbox.run(TASK_ID, actual, declared=said)
        show(what, outcome)
        if outcome["exit_code"] == 0:
            print(f"    !! {what}，自检却通过了——这个自检没有牙齿")
            bad += 1
    print()

    if bad:
        print(f"FAIL  {bad} 处不对")
        return 1
    print(f"PASS  {len(doc['stages'])} 个阶段的挂载矩阵都与声明一致，且不一致时会被抓住")
    return 0


if __name__ == "__main__":
    sys.exit(main())
