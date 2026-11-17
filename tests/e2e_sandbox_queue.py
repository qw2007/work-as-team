"""sandboxd 的排队代价，以及那把锁到底护住了多宽——不花钱，只起 sleep 容器。

    docker compose exec -T app python tests/e2e_sandbox_queue.py

两件事，都是「要不要先给 sandboxd 排队/限流」的依据：

  1. **串行代价**：8 个任务同时提交，量每个任务从提交到真正开始的等待时间，给
     p50/p95。`app/sandboxd.py:143` 的 `with _lock:` 把 run→wait→remove 整段串起来，
     注释写的是「目标机是 agent 并发 1」，所以这个等待会随并发线性上升。
  2. **锁的范围**：先提一个长跑，1 秒后再提一个短跑。短跑如果被长跑挡到结束才回来，
     说明 `_lock` 至少护住了 `wait()`；如果它自己 1 秒就回来了，那「并发 1」只是
     注释的假象，sandboxd 的所有并发判断都要重算。

为什么不等真任务：真任务要花模型钱、要过配额（`BOT_TASK_DAILY`），而这里要量的是
**沙箱层的同一把锁**。sleep 容器和真 agent 容器在 sandboxd 里走同一条
`execute()`，锁的行为完全一样；真任务的端到端耗时另有一处读（`scripts/observe.sh`
的延迟分档）。
"""

from __future__ import annotations

import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import sandbox  # noqa: E402

TASK_ID = 0  # 与 e2e_sandbox.py 同一个约定：task-0 不会被真任务认领
BURST = 8
BURST_SLEEP = 2.0
LONG_SLEEP = 20.0
SHORT_SLEEP = 1.0


def run_sleep(seconds: float, box: dict) -> None:
    """起一个只睡觉的容器，记下客户端这一侧的花费。"""
    started = time.time()
    try:
        outcome = sandbox.run(TASK_ID, {"src": "rw"}, command=["sh", "-c", f"sleep {seconds:.0f}"])
        box["exit"] = outcome.get("exit_code")
        box["server_seconds"] = outcome.get("seconds")
    except Exception as exc:  # noqa: BLE001 - 沙箱挂了也要把数字带回去
        box["error"] = f"{type(exc).__name__}: {exc}"
    box["elapsed"] = time.time() - started


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


def main() -> int:
    print(f"agent 镜像   {sandbox.get_settings().agent_image}")
    print(f"宿主工作区   {sandbox.host_root()}")
    print()

    # --- 1. 串行代价：8 个同时提交 -------------------------------------------
    print(f"--- 1. 串行代价：{BURST} 个 {BURST_SLEEP:.0f}s 任务同时提交")
    boxes: list[dict] = [{} for _ in range(BURST)]
    threads = [threading.Thread(target=run_sleep, args=(BURST_SLEEP, b)) for b in boxes]
    wall_start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - wall_start

    waits: list[float] = []
    bad = 0
    for i, b in enumerate(boxes, 1):
        if "error" in b:
            print(f"  #{i} 失败 {b['error']}")
            bad += 1
            continue
        wait = max(0.0, b["elapsed"] - BURST_SLEEP)
        waits.append(wait)
        print(f"  #{i} exit={b['exit']} 等待 {wait:.1f}s（客户端 {b['elapsed']:.1f}s，服务端 {b.get('server_seconds')}s）")

    if waits:
        print(f"  总墙钟 {wall:.1f}s；等待 p50={pct(waits, 0.5):.1f}s p95={pct(waits, 0.95):.1f}s "
              f"最大={max(waits):.1f}s 均值={statistics.fmean(waits):.1f}s")
        print(f"  判定：串行了 = {wall > BURST_SLEEP * 1.5:.0f}（8 个 2s 任务若是并行，墙钟应≈2s）")
        # 判据：串行成立时墙钟≈BURST*2s；并行时≈2s。这条只是把「现在是什么」记下来，
        # 不设 hard fail —— 排队本身不是 bug，是「并发 1」的直接后果。
        if wall < BURST_SLEEP * 2:
            print("  !! 墙钟不到两个任务的时间：sandboxd 现在允许并行，锁的范围变了，先改结论再改代码")
            bad += 1
    else:
        bad += 1

    # --- 2. 锁的范围：长跑挡住短跑 -------------------------------------------
    print()
    print(f"--- 2. 锁的范围：先提 {LONG_SLEEP:.0f}s，1 秒后提 {SHORT_SLEEP:.0f}s")
    long_box: dict = {}
    long_thread = threading.Thread(target=run_sleep, args=(LONG_SLEEP, long_box))
    long_thread.start()
    time.sleep(1.0)
    short_box: dict = {}
    short_thread = threading.Thread(target=run_sleep, args=(SHORT_SLEEP, short_box))
    short_thread.start()
    short_thread.join()
    long_thread.join()

    if "error" in short_box:
        print(f"  短任务失败：{short_box['error']}")
        bad += 1
    else:
        short_wait = max(0.0, short_box["elapsed"] - SHORT_SLEEP)
        print(f"  短任务等待 {short_wait:.1f}s（客户端 {short_box['elapsed']:.1f}s），长任务 {long_box.get('elapsed'):.1f}s")
        if short_wait >= LONG_SLEEP * 0.6:
            print("  判定：wait() 在锁里（短任务被长任务整段挡住）")
        else:
            print("  !! 短任务没被挡住：_lock 只护住了 run，没护住 wait——"
                  "「agent 并发 1」只是注释，sandboxd 的并发判断要重算")
            bad += 1

    print()
    print("RESULT:", "PASS" if bad == 0 else f"FAIL ({bad})")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
