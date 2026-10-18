"""D9 评测的可执行证明：读真账本，出报告；可选跑几次盲 A/B。

    docker compose exec -T app python tests/e2e_eval.py          # 只读账本，不花钱
    docker compose exec -T app python tests/e2e_eval.py --ab 3   # 再跑 3 次 A/B（约 $0.006）

为什么是「读账本」而不是「跑 10 个任务」：跑出来的东西不可重复（模型会变），
而这台机器上已经攒了二十多次真实执行——规格 L523 要的「10 个历史任务」就在库里。
真要重跑，那是另一次花钱的评测，不是这条脚本的事。

A/B 比的是同一个任务、同一阶段被重做过两次的地方（修复循环前后）。有一条外部
判据可以对照：**后一次是被门禁逼出来重写的，所以它应该更好**。裁判如果反过来
判，说明它量的东西和门禁量的东西不是一回事——那正是要看的东西。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import eval as evalmod  # noqa: E402

failures: list[str] = []
checks = 0


def check(cond: bool, what: str) -> None:
    global checks
    checks += 1
    if cond:
        print(f"ok  {what}")
    else:
        print(f"!!  {what}")
        failures.append(what)


def ab_count(argv: list[str]) -> int:
    if "--ab" not in argv:
        return 0
    i = argv.index("--ab")
    try:
        return max(0, min(20, int(argv[i + 1])))
    except (IndexError, ValueError):
        return 0


rep = evalmod.report(limit=10)
rows, summary = rep["rows"], rep["summary"]

print(evalmod.render(rep))
print()

check(len(rows) > 0, "账本里至少有 10 个以内的任务可评")
check(all(r["runs"] >= 1 for r in rows), "进评测的任务都至少跑过一个阶段")
check(all(r["spent_usd"] >= 0 for r in rows), "花费没有负数（估算失败的调用记 0，不记负）")
check(summary["tasks"] == len(rows), "汇总的任务数与明细行数一致")
check(summary["calls_total"] == sum(r["calls"] for r in rows), "汇总的调用次数是明细加总")
# 这一条现在应该是真的，而且**必须**在报告里说出来。
check(summary["human_filled"] == 0, "人工基线目前一条都没有（所以这份报告不能说『比人省』）")
check("没有可比的人工数据" in evalmod.render(rep), "报告对缺人工基线这件事有明确措辞")
# 门禁通过率要么是真的数字，要么是 None（一个门禁都没跑过），不能是 1.0 冒充「全过」。
check(summary["gate_pass_rate"] is None or 0.0 <= summary["gate_pass_rate"] <= 1.0,
      f"门禁通过率是有意义的数或 None（现在是 {summary['gate_pass_rate']}）")

want = ab_count(sys.argv[1:])
got = evalmod.pairs(limit=max(want, 3))
print(f"可比的位置 {len(got)} 处："
      f"{[(p['task_id'], p['stage'], p['n']) for p in got]}")
check(bool(got), "能找到『同一阶段两份文档』的位置")

if want and got:
    print(f"\n跑 {min(want, len(got))} 次盲 A/B（会花钱，约 $0.002/次）…\n")
    results = []
    for pair in got[:want]:
        one = evalmod.ab(pair, title=f"任务 {pair['task_id']}")
        results.append(one)
        verdict = "一致" if one["agrees"] else "不一致"
        print(f"  任务 {one['task_id']} 阶段 {one['stage']}：裁判判 {one['winner']}，"
              f"门禁逼出来的答案是 {one['expected']} —— {verdict}")
        print(f"    理由：{one['why'][:160]}")
        print(f"    模型 {one['model']} · ${one['cost_usd']:.6f}\n")
    t = evalmod.tally(results)
    print(f"合计：{t['pairs']} 对，一致 {t['agrees']}，不一致 {t['disagrees']}，"
          f"解析不出 {t['unparsed']}，花费 ${t['cost_usd']}")
    check(t["pairs"] == len(results), "每一对都有结果")
    check(t["unparsed"] == 0, "裁判每次都吐出了能解析的 JSON")
    check(t["cost_usd"] > 0, "A/B 真的花过钱（说明它真的调了判断器，不是空转）")

print()
if failures:
    print(f"FAIL  {len(failures)} 处不对：")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print(f"PASS  {checks} 项检查：评测口径对，报告读得出来"
      + ("，盲 A/B 跑通" if want else "（没跑 A/B，加 --ab N 才跑）"))
