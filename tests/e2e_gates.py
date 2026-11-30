"""证明命令门禁真的会在沙箱里跑，而且失败 / 通过 / 跳过三种裁决都判得对。

    docker compose exec -T app python tests/e2e_gates.py

**不起模型、不花钱**。需要一个建好的 agent 镜像（`docker build -f Dockerfile.agent
-t work-as-team-agent .`），理由同 tests/e2e_sandbox.py：门禁跑在 agent 容器里，
不在 app 容器里。

它用 `TASK_ID = 0`：`tasks.id` 从 1 开始，所以这个工作区永远不会和真任务撞、也
不会被 worker 认领。

它证明四件事：

  1. Q1 是「先修再查」：一份没格式化的文件进去，出来是格式化过的，裁决 pass
     （2026-11-30 起如此——格式化是确定性重写，不该消耗模型的轮次）
  2. Q2 的 fail 判得准，并带回真实的工具输出（用 F821 这种**不能自动修**的错误）
  3. 目录不存在时判 skip —— 「不适用」既不是通过也不是失败
  4. `stop_on_fail` 真的会停：Q2 失败时它后面的门禁不会被跑
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import gates, sandbox  # noqa: E402

TASK_ID = 0
SOURCE = "x=1\n"                          # ruff format 会把它改成 "x = 1\n"
FORMATTED = "x = 1\n"
BROKEN = "x = missing_name\n"             # F821 未定义名，ruff --fix 修不了
CLEAN = "x = 1\n"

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

    first = gates.run(["Q1"], task_id=TASK_ID, mounts=mounts,
                      task_dir=task_dir, stop_on_fail=True)
    for g in first:
        print(f"  {g['gate']} {g['result']} exit={g['exit_code']} {g['output'][:120]!r}")
    check(first[0]["result"] == "pass", "没格式化的文件上 Q1 必须判 pass（先修再查）")
    check((src / "sample.py").read_text(encoding="utf-8") == FORMATTED,
          "Q1 必须真的把文件改成格式化后的样子，而不是只判个结论")

    (src / "sample.py").write_text(BROKEN, encoding="utf-8")
    second = gates.run(["Q1", "Q2", "Q3"], task_id=TASK_ID, mounts=mounts,
                       task_dir=task_dir, stop_on_fail=True)
    for g in second:
        print(f"  {g['gate']} {g['result']} exit={g['exit_code']} {g['output'][:120]!r}")
    check(second[-1]["gate"] == "Q2" and second[-1]["result"] == "fail",
          "未定义名（F821，修不了）在 Q2 上必须判 fail")
    check(bool(second[-1]["output"].strip()),
          "fail 必须带回工具的真实输出，不能只有一个结论")
    check(len(second) == 2, "stop_on_fail：Q2 失败之后 Q3 不该被跑")

    (src / "sample.py").write_text(CLEAN, encoding="utf-8")
    third = gates.run(["Q1", "Q2"], task_id=TASK_ID, mounts=mounts,
                      task_dir=task_dir, stop_on_fail=True)
    for g in third:
        print(f"  {g['gate']} {g['result']} exit={g['exit_code']}")
    check(len(third) == 2, "干净的文件上两条门禁都该跑")
    check(all(g["result"] == "pass" for g in third), "合规的文件上 Q1/Q2 必须判 pass")

    shutil.rmtree(src, ignore_errors=True)
    fourth = gates.run(["Q1"], task_id=TASK_ID, mounts=mounts, task_dir=task_dir)
    print(f"  {fourth[0]['gate']} {fourth[0]['result']} {fourth[0]['output']!r}")
    check(fourth[0]["result"] == "skip", "目录不存在时 Q1 必须判 skip，不能判 fail")
    check(bool(fourth[0]["output"].strip()), "skip 也要写清为什么跳过")

    shutil.rmtree(task_dir, ignore_errors=True)
    if failures:
        print(f"\nFAIL  {len(failures)} 处不对")
        return 1
    print(f"\nPASS  {checks} 项检查：命令门禁在沙箱里真的跑，先修再查 / fail / skip 都对")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
