"""证明命令门禁真的会在沙箱里跑，而且失败 / 通过 / 跳过三种裁决都判得对。

    docker compose exec -T app python tests/e2e_gates.py

**不起模型、不花钱**。需要一个建好的 agent 镜像（`docker build -f Dockerfile.agent
-t work-as-team-agent .`），理由同 tests/e2e_sandbox.py：门禁跑在 agent 容器里，
不在 app 容器里。

它用 `TASK_ID = 0`：`tasks.id` 从 1 开始，所以这个工作区永远不会和真任务撞、也
不会被 worker 认领。

它证明四件事：

  1. Q1（ruff format --check）在一份没格式化的文件上判 fail，并带回真实的工具输出
  2. 把文件改成合规之后，同一条门禁判 pass
  3. 目录不存在时判 skip —— 「不适用」既不是通过也不是失败
  4. `stop_on_fail` 真的会停：Q1 失败时 Q2 不会被跑
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import gates, sandbox  # noqa: E402

TASK_ID = 0
SOURCE = "x=1\n"          # ruff format 想改、ruff check 也报 E225
FORMATTED = "x = 1\n"

failures: list[str] = []
checks = 0


def check(cond: bool, what: str) -> None:
    global checks
    checks += 1
    if not cond:
        failures.append(what)
        print(f"!! {what}")
    else:
        print(f"ok  {what}")


def main() -> int:
    try:
        task_dir = sandbox.task_dir(TASK_ID)
    except sandbox.SandboxError as exc:
        print(f"FAIL  拿不到宿主工作区：{exc}")
        return 1

    src = task_dir / "src"
    shutil.rmtree(task_dir, ignore_errors=True)
    src.mkdir(parents=True, exist_ok=True)
    (src / "sample.py").write_text(SOURCE, encoding="utf-8")
    print(f"任务目录 {task_dir}")
    print(f"故意写了一行：{SOURCE!r}")

    mounts = sandbox.matrix({"rw": ["src"]})

    first = gates.run(["Q1", "Q2"], task_id=TASK_ID, mounts=mounts,
                      task_dir=task_dir, stop_on_fail=True)
    for g in first:
        print(f"  {g['gate']} {g['result']} exit={g['exit_code']} {g['output'][:120]!r}")
    check(len(first) == 1, "stop_on_fail：Q1 失败之后 Q2 不该被跑")
    check(first[0]["result"] == "fail", "没格式化的文件上 Q1 必须判 fail")
    check(bool(first[0]["output"].strip()), "fail 必须带回工具的真实输出，不能只有一个结论")

    (src / "sample.py").write_text(FORMATTED, encoding="utf-8")
    second = gates.run(["Q1", "Q2"], task_id=TASK_ID, mounts=mounts,
                       task_dir=task_dir, stop_on_fail=True)
    for g in second:
        print(f"  {g['gate']} {g['result']} exit={g['exit_code']}")
    check(len(second) == 2, "改好之后两条门禁都该跑")
    check(all(g["result"] == "pass" for g in second), "合规的文件上 Q1/Q2 必须判 pass")

    shutil.rmtree(src, ignore_errors=True)
    third = gates.run(["Q1"], task_id=TASK_ID, mounts=mounts, task_dir=task_dir)
    print(f"  {third[0]['gate']} {third[0]['result']} {third[0]['output']!r}")
    check(third[0]["result"] == "skip", "目录不存在时 Q1 必须判 skip，不能判 fail")
    check(bool(third[0]["output"].strip()), "skip 也要写清为什么跳过")

    shutil.rmtree(task_dir, ignore_errors=True)
    if failures:
        print(f"\nFAIL  {len(failures)} 处不对")
        return 1
    print(f"\nPASS  {checks} 项检查：命令门禁在沙箱里真的跑，fail/pass/skip 都对")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
