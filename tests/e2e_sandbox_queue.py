"""sandboxd 的排队代价 + 那把锁到底护住了多宽——不花钱，只起 sleep 容器。

    # 与 sandboxd 的实际并发度一致地跑（必须同时改 sandboxd 的环境变量）
    docker compose exec -T -e SANDBOX_CONCURRENCY=1 app python tests/e2e_sandbox_queue.py
    docker compose exec -T -e SANDBOX_CONCURRENCY=2 app python tests/e2e_sandbox_queue.py

**这个测试要两个数字对上才 PASS**，它们回答的是两个不同的问题：

1. **并发度是否生效**：N 个 2s 容器同时提交，总墙钟应 ≈ `ceil(N/C) × (2s + 0.3s/容器)`。
   C=1 时约 18s、C=2 时约 10s——墙钟落不到这个带里，说明配置没生效（compose 不注入
   环境变量是最常见的坑，见 `docker-compose.yml` 里 sandboxd 的 `SANDBOX_CONCURRENCY`）。
2. **`wait()` 是否在临界区内**：先占满 C 个槽位（C 个长跑），1 秒后提一个 1s 短跑。
   - 短跑被挡到长跑结束 → 临界区包含 `wait`（当前实现如此，`with _lock:` 包住
     `containers.run → wait → remove` 整段）；
   - 短跑 ~1s 就回来 → **临界区只包了 `run`**，`wait` 在锁外，"agent 并发 C" 是假象，
     sandboxd 的并发结论要全部重算。

第 2 段以前写成「提一个长跑 + 一个短跑」，那是错的：C=1 时短跑必然被挡，
与「锁护住了哪里」无关；只有**先占满所有槽位**才能区分这两种实现。
"""

from __future__ import annotations

import math
import os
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
CONTAINER_OVERHEAD = 0.35  # 每次 run→remove 的固定成本（实测：8 个任务多出约 2.4s）

C = max(1, int(os.getenv("SANDBOX_CONCURRENCY", "1") or 1))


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
    print(f"假定并发度   C={C}（必须与 sandboxd 的 SANDBOX_CONCURRENCY 一致）")
    print()

    bad = 0

    # --- 1. 并发度是否生效：8 个同时提交 -------------------------------------
    rounds = math.ceil(BURST / C)
    expect_low = BURST_SLEEP * 0.8
    expect_high = rounds * (BURST_SLEEP + CONTAINER_OVERHEAD) + 2.0
    print(f"--- 1. 并发：{BURST} 个 {BURST_SLEEP:.0f}s 任务同时提交"
          f"（预期墙钟 {expect_low:.0f}–{expect_high:.0f}s = {rounds} 轮）")

    boxes: list[dict] = [{} for _ in range(BURST)]
    threads = [threading.Thread(target=run_sleep, args=(BURST_SLEEP, b)) for b in boxes]
    wall_start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - wall_start

    waits: list[float] = []
    for i, b in enumerate(boxes, 1):
        if "error" in b:
            print(f"  #{i} 失败 {b['error']}")
            bad += 1
            continue
        wait = max(0.0, b["elapsed"] - BURST_SLEEP)
        waits.append(wait)
        print(f"  #{i} exit={b['exit']} 等待 {wait:.1f}s"
              f"（客户端 {b['elapsed']:.1f}s，服务端 {b.get('server_seconds')}s）")

    if waits:
        print(f"  总墙钟 {wall:.1f}s；等待 p50={pct(waits, 0.5):.1f}s p95={pct(waits, 0.95):.1f}s "
              f"最大={max(waits):.1f}s 均值={statistics.fmean(waits):.1f}s")
        if wall < expect_low:
            print("  !! 墙钟比一轮还短：并发度比声明的 C 更大，先查 sandboxd 的 SANDBOX_CONCURRENCY")
            bad += 1
        elif wall > expect_high:
            print(f"  !! 墙钟 {wall:.1f}s 超过 {rounds} 轮的预期上限 {expect_high:.1f}s："
                  "要么 C 没生效（还是 1），要么单容器变慢")
            bad += 1
        else:
            print(f"  判定：并发度生效（{rounds} 轮，墙钟落在预期带内）")
    else:
        bad += 1

    # --- 2. 锁的范围：先占满 C 个槽位，再插一个短跑 --------------------------
    print()
    print(f"--- 2. 锁的范围：先占满 {C} 个槽位（{LONG_SLEEP:.0f}s × {C}），1 秒后插一个 {SHORT_SLEEP:.0f}s")
    longs = [{} for _ in range(C)]
    threads = [threading.Thread(target=run_sleep, args=(LONG_SLEEP, b)) for b in longs]
    for t in threads:
        t.start()
    time.sleep(1.0)
    short_box: dict = {}
    short_thread = threading.Thread(target=run_sleep, args=(SHORT_SLEEP, short_box))
    short_thread.start()
    short_thread.join()
    for t in threads:
        t.join()

    if "error" in short_box:
        print(f"  短任务失败：{short_box['error']}")
        bad += 1
    else:
        short_wait = max(0.0, short_box["elapsed"] - SHORT_SLEEP)
        print(f"  短任务等待 {short_wait:.1f}s（客户端 {short_box['elapsed']:.1f}s），"
              f"长任务 {longs[0].get('elapsed'):.1f}s")
        if short_wait >= LONG_SLEEP * 0.6:
            print("  判定：wait() 在临界区内（槽位被长跑长期占用，与设计一致）")
        else:
            print("  !! 短任务没被挡住：临界区只包了 run、没包 wait——"
                  "「agent 并发 C」只是注释，sandboxd 的并发结论要重算")
            bad += 1

    print()
    print("RESULT:", "PASS" if bad == 0 else f"FAIL ({bad})")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
