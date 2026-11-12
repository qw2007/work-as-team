"""P3 交接契约：阶段之间传「结论与证据」，而不是传被剪断的正文。

三条约定（都落在任务目录的 `notes/` 下，和沙箱里挂载的目录同一处）：

- `notes/handoff-<阶段>.md`：每个通过的阶段写一页，记录**做了什么、证据在哪、
  未决什么、下游该拿什么当前提**。由 `worker` 在阶段通过后生成，不靠模型自觉
  （模型写给自己的摘要经常比它真正做过的多）。
- `notes/contract.md`：`goal` 阶段的产物，等于这一单任务的契约。后续阶段只读。
- `notes/memory.md`：跨任务的可写记忆，人也能改。`P4` 的规划者会读它。

为什么不是「把上一阶段正文全塞进 prompt」：正文会随阶段反复膨胀，而下游真正要的是
结论和证据位置。文件是稳定的载体，prompt 只是它的摘要。
"""

from __future__ import annotations

from pathlib import Path

NOTES_DIR = "notes"


def notes_dir(task_dir) -> Path:
    p = Path(task_dir) / NOTES_DIR
    p.mkdir(parents=True, exist_ok=True)
    try:
        p.chmod(0o777)          # 沙箱以 10001 跑，app 不是这个 uid，两边都要能落盘
    except OSError:
        pass
    return p


def handoff_path(task_dir, stage: str) -> Path:
    return notes_dir(task_dir) / f"handoff-{stage}.md"


def contract_path(task_dir) -> Path:
    return notes_dir(task_dir) / "contract.md"


def memory_path(task_dir) -> Path:
    return notes_dir(task_dir) / "memory.md"


def plan_path(task_dir) -> Path:
    return notes_dir(task_dir) / "plan.json"


def rework_path(task_dir, stage: str) -> Path:
    """`rework` 留下一句话：上一轮为什么没过。

    P5.5 的「换做法」不是换模型，而是**换一次尝试**：同一个阶段再跑，但把失败证据
    放在它眼前。写进 `notes/` 而不是数据库，是因为只有下一轮的 agent 需要它，
    而且它必须能被下一轮的沙箱读到（agent 看不见数据库）。
    """
    return notes_dir(task_dir) / f"rework-{stage}.md"


def read_rework(task_dir, stage: str) -> str:
    return read(rework_path(task_dir, stage), limit=4000)


def write_rework(task_dir, stage: str, text: str) -> Path:
    return write(rework_path(task_dir, stage), text)


def clear_rework(task_dir, stage: str) -> None:
    try:
        rework_path(task_dir, stage).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def write_plan(task_dir, plan: dict) -> Path:
    """把规划结果也落一份到盘上（P4）。

    数据库里的 `tasks.plan` 是权威版本；盘上这份是给**下一轮的 agent 读的**——
    它只看得见任务目录，看不见数据库。两份内容一样，写一个是成本、写两个是可达性。
    """
    import json

    path = plan_path(task_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o666)
    except OSError:
        pass
    return path


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.strip() + "\n", encoding="utf-8")
    try:
        path.chmod(0o666)
    except OSError:
        pass
    return path


def read(path: Path, limit: int = 0) -> str:
    """读一页；`limit>0` 时截断并明说截断在哪，别让下游以为自己看全了。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""
    if limit and len(text) > limit:
        return text[:limit] + f"\n\n（此页被截断：原文 {len(text)} 字符，这里只给前 {limit}）"
    return text


def read_all(task_dir, stages) -> dict[str, str]:
    """按阶段顺序读所有交接页，供 `StageIO.handoffs`。"""
    got: dict[str, str] = {}
    for stage in stages:
        text = read(handoff_path(task_dir, stage))
        if text.strip():
            got[stage] = text
    return got


def write_handoff(task_dir, stage: str, text: str) -> Path:
    return write(handoff_path(task_dir, stage), text)


def write_contract(task_dir, text: str) -> Path:
    return write(contract_path(task_dir), text)


def append_memory(task_dir, text: str) -> Path:
    path = memory_path(task_dir)
    old = read(path)
    return write(path, (old.rstrip() + "\n\n" + text.strip()) if old.strip() else text)
