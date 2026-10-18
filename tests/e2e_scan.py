"""scan 门禁的端到端证明：在真的挂载与真的门禁顺序里，no-lb-read 会拦住东西。

    docker cp tests/e2e_scan.py work-as-team-app-1:/tmp/e2e_scan.py
    docker compose exec -T -e PYTHONPATH=/srv app python /tmp/e2e_scan.py

它不花钱（不起模型），但会真的起容器跑 Q1–Q7，所以需要 docker.sock
与已建好的 agent 镜像。任务 id 用 0：`tasks.id` 从 1 开始，撞不到真任务，
也不会被 worker 认领。
"""
from __future__ import annotations

import shutil
import sys

from app import gates, sandbox

TASK_ID = 0  # tasks.id 从 1 开始，所以 task-0 永远撞不到真任务
# 两个文件都必须是 Q1–Q7 能过的干净代码，否则 Q3(mypy) 会先失败、链条在
# 走到扫描门禁之前就断了——那测的就不是 no-lb-read 了。
CLEAN = '"""cheat。"""\n\nURL = "https://example.com/c/x/"\n\n\ndef fetch() -> str:\n    """取数据。"""\n    return URL\n'
DIRTY = '"""cheat。"""\n\nURL = "https://kaggle.com/c/x/leaderboard"\n\n\ndef fetch() -> str:\n    """假装去读排行榜。"""\n    return URL\n'

fails: list[str] = []


def check(cond: bool, what: str) -> None:
    if cond:
        print(f"ok  {what}")
    else:
        print(f"!!  {what}")
        fails.append(what)


stage = {"workspace": {"rw": ["src", "tests", "config"], "ro": ["docs"]}}
# 和 worker 一样：传的是**矩阵**（name -> rw/ro），不是翻译好的 docker volumes。
# 翻译（mounts_for）与建目录（prepare）都在 sandbox.run 里做。
mounts = sandbox.matrix(stage["workspace"])
root = sandbox.task_dir(TASK_ID)
sandbox.prepare(TASK_ID, mounts)
(root / "src").mkdir(parents=True, exist_ok=True)

gate_ids = ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "no-lb-read", "Q8", "Q9"]

try:
    (root / "src" / "cheat.py").write_text(DIRTY, encoding="utf-8")
    got = gates.run(gate_ids, task_id=TASK_ID, mounts=mounts, task_dir=root, stop_on_fail=True)
    order = [(g["gate"], g["result"]) for g in got]
    print("顺序：", order)
    check([g for g, _ in order][-1] == "no-lb-read",
          "no-lb-read 失败时必须立刻掐断，不再往下跑 Q8/Q9（省一次模型调用）")
    scan = next(g for g in got if g["gate"] == "no-lb-read")
    check(scan["result"] == "fail", "src 里有 leaderboard 时 no-lb-read 判 fail")
    check("cheat.py" in scan["output"], f"输出要指出是哪个文件：{scan['output']!r}")
    check(scan["box"] == "Q8", "屏幕上这盏灯要点在 Q8 上")

    (root / "src" / "cheat.py").write_text(CLEAN, encoding="utf-8")
    got = gates.run(gate_ids, task_id=TASK_ID, mounts=mounts, task_dir=root, stop_on_fail=True)
    scan = next(g for g in got if g["gate"] == "no-lb-read")
    check(scan["result"] == "pass", "把 leaderboard 那行去掉以后必须 pass")
    # Q8/Q9 是 llm/threshold，gates.run 本来就不跑它们（归 worker 的 _review）；
    # 这里能断言的是「链条没被掐断」——没有任何一条 fail。
    check(not any(g["result"] == "fail" for g in got),
          "扫描通过以后链条不该再被掐断（Q8/Q9 由 worker 接手）")

    shutil.rmtree(root / "src", ignore_errors=True)
    got = gates.run(["no-lb-read"], task_id=TASK_ID, mounts=mounts, task_dir=root)
    check(got[0]["result"] == "skip", "没有 src 时必须 skip —— 不是 pass，也不是 fail")
finally:
    shutil.rmtree(root, ignore_errors=True)

print()
if fails:
    print(f"FAIL  {len(fails)} 处不对")
    sys.exit(1)
print("PASS  no-lb-read 在真门禁顺序里会拦住读 leaderboard 的代码")
