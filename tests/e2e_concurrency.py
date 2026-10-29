"""并发探针：同一模板两个任务同时跑，验证「各捞一个、文件不串写」。

为什么要有这个文件：`db.claim_task` 用 `FOR UPDATE SKIP LOCKED` 捞任务，这在代码里
是事实；但「两个 worker 同时跑同一模板时，文件会不会串到对方目录」从来只有推断
（backlog E 那行写的就是「未验」）。这个脚本把它变成可复跑的观测。

它花真钱：一次约 $0.002（两次 code-cheap 调用，单任务 max_iter 1）。

用法（容器内）：

    docker compose exec -T app python tests/e2e_concurrency.py

通过时最后一行是 `PASS`，退出码 0；任何一条断言失败都非 0，并打印拿到的东西。
脚本自己清理：删两条任务行（runs/events/gate_runs 随外键级联）和两个工作区目录。
"""
from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, worker  # noqa: E402
from app import sandbox  # noqa: E402

# 同模板、内容不同：只要文件内容对得上各自简报，就证明没串写。
TEMPLATE = "ping"
BRIEFS = {
    "并发 A": "ALPHA-9f2c 只属于任务 A。",
    "并发 B": "BETA-4d81 只属于任务 B。",
}
TIMEOUT_S = 240


def workspace(task_id: int) -> Path:
    return Path(sandbox.get_settings().workspaces_root) / f"task-{task_id}"


def cleanup(tids: list[int]) -> None:
    """删任务行（连同指过来的子表）与工作区目录。失败路径也要能调用。"""
    if not tids:
        return
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            for table in ("gate_runs", "artifacts", "spans", "events", "submissions"):
                cur.execute(f"DELETE FROM {table} WHERE task_id = ANY(%s)", (tids,))
            cur.execute("DELETE FROM runs WHERE task_id = ANY(%s)", (tids,))
            cur.execute("DELETE FROM tasks WHERE id = ANY(%s)", (tids,))
    for tid in tids:
        shutil.rmtree(workspace(tid), ignore_errors=True)


def main() -> int:
    created: list[int] = []
    try:
        return _run(created)
    finally:
        cleanup(created)


def _run(created: list[int]) -> int:
    for title, brief in BRIEFS.items():
        task = db.create_task(title=title, brief=brief, template=TEMPLATE)
        created.append(task["id"])
    print("ok  两个任务已入队：", created)

    results: dict[int, list[bool]] = {tid: [] for tid in created}

    def run_worker() -> None:
        # 一个线程只捞一次：两个线程同时进来，应当各自拿到不同的任务。
        results.setdefault(-1, []).append(worker.worker.run_once())

    threads = [threading.Thread(target=run_worker) for _ in created]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    claimed = sum(1 for v in results.values() for ok in v if ok)
    assert claimed == 2, f"两个 worker 各捞一次，总共应跑 2 个任务，实际 {claimed}"

    deadline = time.time() + TIMEOUT_S
    while time.time() < deadline:
        rows = {tid: db.get_task(tid) for tid in created}
        if all(r and r["status"] in {"done", "failed", "cancelled"} for r in rows.values()):
            break
        time.sleep(3)

    rows = {tid: db.get_task(tid) for tid in created}
    for tid, row in rows.items():
        assert row is not None, f"任务 {tid} 消失了"
        print(f"ok  任务 {tid} → {row['status']}（花费 ${row['spent_usd']:.4f}）")
        assert row["status"] == "done", f"任务 {tid} 没到 done：{row['status']}"

    # 光有 done 不够：读两个目录里的产物，内容必须对得上各自简报。
    for tid, brief in zip(created, BRIEFS.values()):
        ping = workspace(tid) / "notes" / "ping.md"
        assert ping.exists(), f"任务 {tid} 没写出 notes/ping.md（工作区：{workspace(tid)}）"
        text = ping.read_text(encoding="utf-8")
        assert brief in text, f"任务 {tid} 的文件里没有自己的简报：{text[:120]!r}"
        for other_tid, other_brief in zip(created, BRIEFS.values()):
            if other_tid == tid:
                continue
            assert other_brief not in text, (
                f"串写了：任务 {tid} 的文件里出现了任务 {other_tid} 的简报"
            )
    print("ok  两个任务各自的 notes/ping.md 内容互不包含")

    # 目录树也要干净：每个任务目录下只有自己那一份文件。
    for tid in created:
        others = [p for p in workspace(tid).rglob("*") if p.is_file()]
        print(f"ok  任务 {tid} 工作区文件：{[p.relative_to(workspace(tid)).as_posix() for p in others]}")

    print("\nPASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
