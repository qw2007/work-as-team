"""评测（D9）。

规格 L523：`| D9 | eval（10 个历史任务 ＋ 人工基线 ＋ A/B 裁判） |`。
规格 L385 决策 C：`human_minutes` / `human_cost_usd` 从第一个真实任务起持续收集。

三条界线，改之前先读：

- **评测读账本，不跑任务。** 花钱跑出来的结果不可重复（模型会变、时间会变），
  而账本里已经有二十多次真实执行。「10 个历史任务」在库里就有，不必再造一遍。
- **人工基线只能人填。** `runs.human_minutes` / `human_cost_usd` 是 D1 就留好的
  两个列，但它们一直是 NULL——没有人做过同样的活。报告必须把这个 NULL 显示成
  「缺」，不能省略也不能当 0：省略了，读者会以为「机器花了 2 分钱」是可以直接
  和人对标的数。
- **A/B 裁判是盲的。** 两边的标签由内容哈希决定，不由顺序决定；否则「A 先出现」
  会变成一个隐藏的偏好。

A/B 比的是**同一任务同一阶段的两次产物**（修复循环前后）。这样有一条外部判据：
后一次是被门禁逼出来重写的，如果裁判反过来判前一次更好，那说明裁判量的东西和
门禁量的东西不是一回事——这比「甲乙两份文档谁更好看」有意义得多。
"""

from __future__ import annotations

import hashlib
import json

from pathlib import Path

import yaml

from . import agent, db

ROOT = Path(__file__).resolve().parent.parent

# 评测集：**挑好的**十个任务，不是「最近十个」。挑选口径写在文件里。
SUITE_FILE = ROOT / "evals" / "suite.yaml"

# 报告里只要这两种产物：文档是给人看的，文件是给门禁看的。
DOC_KIND = "document"

# 一次 A/B 的正文上限。两份加起来会进一次判断器调用，太长只是多花钱。
AB_TEXT_LIMIT = 12_000

AB_SYSTEM = """你是质量评审。你会看到同一个任务的同一个阶段被重做过两次，两边的产物
分别标作 A 和 B，但哪一边先做、哪一边后做，你无从知道。

只输出一个 JSON 对象，不要别的字：

{"winner": "A" | "B" | "tie", "why": "<一句话，指向具体位置>"}

三条纪律：

1. 不要因为篇幅长、语气专业、结构整齐就给更高的评价。它回答了任务没有、结论
   能不能被验证，才是要判的东西。
2. 两边都真的不行就给 "tie"，不要硬找一个赢家。
3. why 必须指向具体位置（哪一节、哪一句话），不要写「整体更完整」。
"""


def _q(sql: str, params: tuple = ()) -> list[tuple]:
    with db.get_pool().connection(timeout=5.0) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def suite(path: Path | None = None) -> tuple[list[dict], str]:
    """读评测集：返回 (条目, 来源说明)。文件不在就返回空清单，不编一个默认集合。

    每条形如 `{"id": 2, "why": "…"}`。读不出来时把异常留在 `source` 里返回，
    不抛——评测报告读不到评测集时该说「没有评测集」，而不是整份报告打不开。
    """
    target = path or SUITE_FILE
    if not target.is_file():
        return [], f"没有评测集文件：{target}"
    try:
        doc = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [], f"评测集读不出来：{type(exc).__name__}: {exc}"
    items = (doc or {}).get("tasks") or []
    out = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            out.append({"id": item["id"], "why": str(item.get("why") or "")})
    return out, str(target)


def rows(limit: int = 10, ids: list[int] | None = None) -> list[dict]:
    """历史任务逐行统计：给 `ids` 就按那个集合，否则取最近 `limit` 个**真的跑过**的。

    判据是「至少有一条 runs」：`cancelled` 但一个阶段都没跑起来的任务也在库里
    （急停探针造过好几个），它们对评测没有信息量，混进来只会把平均数拉好看。
    """
    if ids:
        where = "WHERE t.id = ANY(%s)"
        params: tuple = (ids,)
        tail = "ORDER BY t.id"
    else:
        where = ""
        params = ()
        tail = "ORDER BY t.id DESC LIMIT %s"
    raw = _q(
        f"""
        SELECT t.id, t.title, t.template, t.status, t.stage,
               t.spent_usd, t.created_at,
               count(r.id) AS runs,
               count(DISTINCT r.stage) AS stages,
               coalesce(sum(r.human_minutes), 0) AS human_minutes,
               coalesce(sum(r.human_cost_usd), 0) AS human_cost_usd,
               count(r.human_minutes) AS human_filled,
               (SELECT count(*) FROM gate_runs g WHERE g.task_id = t.id) AS gates,
               (SELECT count(*) FROM gate_runs g
                 WHERE g.task_id = t.id AND g.result = 'pass') AS gates_pass,
               (SELECT count(*) FROM gate_runs g
                 WHERE g.task_id = t.id AND g.result = 'fail') AS gates_fail,
               (SELECT count(*) FROM gate_runs g
                 WHERE g.task_id = t.id AND g.result = 'skip') AS gates_skip,
               (SELECT count(*) FROM artifacts a
                 WHERE a.task_id = t.id AND a.kind = %s) AS docs,
               (SELECT count(*) FROM spans s WHERE s.task_id = t.id) AS calls,
               (SELECT coalesce(sum(s.tokens_in), 0) FROM spans s
                 WHERE s.task_id = t.id) AS tokens_in,
               (SELECT coalesce(sum(s.tokens_out), 0) FROM spans s
                 WHERE s.task_id = t.id) AS tokens_out,
               (SELECT min(r2.started_at) FROM runs r2 WHERE r2.task_id = t.id) AS first_run,
               (SELECT max(s2.ts) FROM spans s2 WHERE s2.task_id = t.id) AS last_call
          FROM tasks t
          JOIN runs r ON r.task_id = t.id
         {where}
         GROUP BY t.id
         {tail}
        """,
        (DOC_KIND, *params) if where else (DOC_KIND, limit),
    )
    out = []
    for r in raw:
        (tid, title, template, status, stage, spent, created, runs, stages,
         human_min, human_cost, human_filled, gates, gates_pass, gates_fail,
         gates_skip, docs, calls, tokens_in, tokens_out, first_run, last_call) = r
        minutes = None
        if first_run and last_call:
            minutes = round((last_call - first_run).total_seconds() / 60.0, 1)
        out.append({
            "id": tid, "title": title, "template": template, "status": status,
            "stage": stage, "spent_usd": float(spent or 0.0), "created_at": created,
            "runs": runs, "stages": stages,
            "gates": gates, "gates_pass": gates_pass, "gates_fail": gates_fail,
            "gates_skip": gates_skip, "docs": docs, "calls": calls,
            "tokens_in": tokens_in, "tokens_out": tokens_out,
            # 空着就是空着：None 会被报告写成「缺」，0 会被写成「0」。
            "human_minutes": float(human_min) if human_filled else None,
            "human_cost_usd": float(human_cost) if human_filled else None,
            "human_filled": human_filled,
            "minutes": minutes,
        })
    return out


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 4)
    return round((ordered[mid - 1] + ordered[mid]) / 2, 4)


def summary(rows_: list[dict]) -> dict:
    """把逐任务的行压成几个数。

    「门禁通过率」只算 pass 与 fail，**skip 不在分母里**：skip 的意思是「这一条
    在这个任务上没有可检查的东西」，把它算成通过会让「全过」在什么都没检查时也
    成立，把它算成失败会让人去修一个不存在的问题。
    """
    judged = [r for r in rows_ if r["gates_pass"] + r["gates_fail"] > 0]
    passes = sum(r["gates_pass"] for r in judged)
    fails = sum(r["gates_fail"] for r in judged)
    return {
        "tasks": len(rows_),
        "done": sum(1 for r in rows_ if r["status"] == "done"),
        "cost_total_usd": round(sum(r["spent_usd"] for r in rows_), 4),
        "cost_median_usd": _median([r["spent_usd"] for r in rows_]),
        "minutes_median": _median([r["minutes"] for r in rows_ if r["minutes"]]),
        "docs_median": _median([r["docs"] for r in rows_]),
        "calls_total": sum(r["calls"] for r in rows_),
        "tokens_total": sum(r["tokens_in"] + r["tokens_out"] for r in rows_),
        "gates_pass": passes,
        "gates_fail": fails,
        "gates_skip": sum(r["gates_skip"] for r in rows_),
        "gate_pass_rate": round(passes / (passes + fails), 3) if passes + fails else None,
        # 人工基线的覆盖率。0 就是 0：这份报告现在**没有**人工基线可比。
        "human_filled": sum(1 for r in rows_ if r["human_filled"]),
    }


def report(rows_: list[dict] | None = None, limit: int = 10) -> dict:
    """整份评测报告：明细 ＋ 汇总 ＋ 评测集清单（含指空了的那几条）。

    有评测集就用评测集，没有才退回「最近 N 个」。评测集里的 id 在库里找不到时，
    那一条仍然出现在 `suite` 里、带 `present: False`——默默少一行等于把
    「这个样本没了」藏起来，而样本没了正是最该被看见的事。
    """
    entries, source = suite()
    if rows_ is None:
        rows_ = rows(ids=[e["id"] for e in entries]) if entries else rows(limit)
    present = {r["id"] for r in rows_}
    marked = [{**e, "present": e["id"] in present} for e in entries]
    return {"rows": rows_, "summary": summary(rows_), "suite": marked, "suite_source": source}


# ---------------------------------------------------------------- A/B 裁判


def pairs(limit: int = 3) -> list[dict]:
    """找「同一任务同一阶段有 ≥2 份文档」的地方，取最早与最晚两份。"""
    raw = _q(
        """
        SELECT task_id, stage, count(*) AS n
          FROM artifacts
         WHERE kind = %s AND name LIKE '%%.md'
         GROUP BY task_id, stage
        HAVING count(*) >= 2
         ORDER BY task_id DESC, stage
         LIMIT %s
        """,
        (DOC_KIND, limit),
    )
    out = []
    for task_id, stage, n in raw:
        got = _q(
            """
            SELECT id, content FROM artifacts
             WHERE task_id = %s AND stage = %s AND kind = %s
             ORDER BY id
            """,
            (task_id, stage, DOC_KIND),
        )
        if len(got) < 2:
            continue
        out.append({
            "task_id": task_id, "stage": stage, "n": n,
            "first": {"id": got[0][0], "text": got[0][1] or ""},
            "last": {"id": got[-1][0], "text": got[-1][1] or ""},
        })
    return out


def _label(text: str) -> str:
    """内容决定标签，顺序不决定标签。"""
    return "A" if hashlib.sha256((text or "").encode("utf-8")).hexdigest()[0] < "8" else "B"


def ab_user(title: str, stage: str, a_text: str, b_text: str) -> str:
    return (
        f"任务：{title}\n阶段：{stage}\n\n"
        f"## 候选 A\n\n{a_text[:AB_TEXT_LIMIT]}\n\n"
        f"## 候选 B\n\n{b_text[:AB_TEXT_LIMIT]}\n\n"
        "只输出那个 JSON 对象。"
    )


WINNERS = ("A", "B", "TIE")


def _parse_ab(text: str) -> dict:
    """从裁判的回复里抠出 `winner` / `why`。

    **不复用 `judge._parse`**：那个函数校验的是评审那一套形状
    （`verdict ∈ pass/fail/high_risk`），拿它解析 `{"winner": …}` 会一律判成坏
    JSON——第一次跑 A/B 就是这么得到 `winner = '?'` 的。形状不同就各解析各的。
    """
    raw = (text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        doc = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return {}
    if not isinstance(doc, dict):
        return {}
    return doc


def ab(pair: dict, *, title: str = "") -> dict:
    """一次盲 A/B：`agent.ask("judge", ...)` 一次调用，结果进账本。

    返回里带 `expected`——按「后做的那一份应该更好」算出来的答案。裁判与它不一致
    时不是裁判错了，是**两边量的不是同一件事**，这正是这次评测要看见的东西。
    """
    first, last = pair["first"], pair["last"]
    text_a, text_b = first["text"], last["text"]
    if _label(text_a) == "B":
        text_a, text_b = text_b, text_a
        blind_last = "A"
    else:
        blind_last = "B"
    body, call = agent.ask("judge", AB_SYSTEM, ab_user(title, pair["stage"], text_a, text_b))
    parsed = _parse_ab(body)
    winner = str(parsed.get("winner") or "?").upper()
    if winner not in WINNERS:
        winner = "?"
    expected = "TIE" if first["text"] == last["text"] else blind_last
    why = str(parsed.get("why") or "")
    # 解析不出来的原文要留下来：否则「裁判没吐 JSON」和「裁判说了 tie」在账本里
    # 长得一模一样（都是 winner='?'），而这个区别决定了是修提示词还是修解析。
    if not parsed:
        why = f"（回复不是 JSON）{body[:200]}"
    db.add_decision(
        "judge.ab", "judge", why[:400],
        task_id=pair["task_id"],
        stage=pair["stage"],
        a_id=first["id"], b_id=last["id"], winner=winner,
        expected=expected, cost_usd=call.cost_usd, model=call.model,
    )
    return {
        "task_id": pair["task_id"], "stage": pair["stage"],
        "a_id": first["id"], "b_id": last["id"],
        "winner": winner, "expected": expected,
        "agrees": winner == expected,
        "why": why,
        "cost_usd": call.cost_usd, "model": call.model,
    }


def tally(results: list[dict]) -> dict:
    wins = sum(1 for r in results if r["agrees"])
    return {
        "pairs": len(results),
        "agrees": wins,
        "disagrees": len(results) - wins,
        "cost_usd": round(sum(r["cost_usd"] for r in results), 4),
        "unparsed": sum(1 for r in results if r["winner"] not in WINNERS),
    }


def render(rep: dict) -> str:
    """把报告写成 markdown——给人读的那一份。"""
    s = rep["summary"]
    lines = [
        "# 评测报告",
        "",
        f"任务数 {s['tasks']}（其中完成 {s['done']}）· 总花费 ${s['cost_total_usd']} · "
        f"中位花费 ${s['cost_median_usd']} · 中位耗时 {s['minutes_median']} 分钟",
        f"模型调用 {s['calls_total']} 次 · token {s['tokens_total']} · "
        f"门禁通过率 {s['gate_pass_rate']}（pass {s['gates_pass']} / fail {s['gates_fail']} / "
        f"skip {s['gates_skip']}，skip 不进分母）",
        f"人工基线：{s['human_filled']} / {s['tasks']} 个任务填了"
        + ("（**没有可比的人工数据**）" if s["human_filled"] == 0 else ""),
        f"评测集：{rep.get('suite_source') or '（无）'}"
        + (
            f" —— {sum(1 for e in rep['suite'] if not e['present'])} 条指空"
            if rep.get("suite") and any(not e["present"] for e in rep["suite"])
            else ""
        ),
        "",
        "| 任务 | 状态 | 停在 | 阶段数 | 调用 | 花费 | 耗时 | 门禁 p/f/s | 文档 | 人工 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rep["rows"]:
        human = "缺" if r["human_minutes"] is None else f"{r['human_minutes']} 分"
        lines.append(
            f"| {r['id']} {r['title'][:18]} | {r['status']} | {r['stage']} | {r['stages']} | "
            f"{r['calls']} | ${r['spent_usd']:.4f} | {r['minutes']} 分 | "
            f"{r['gates_pass']}/{r['gates_fail']}/{r['gates_skip']} | {r['docs']} | {human} |"
        )
    if rep.get("suite"):
        lines += ["", "评测集（为什么是这几个）：", ""]
        for e in rep["suite"]:
            mark = "" if e["present"] else " **（库里已经没有这个任务）**"
            lines.append(f"- 任务 {e['id']}：{e['why']}{mark}")
    lines += [
        "",
        "口径：",
        "- 只统计**至少跑过一个阶段**的任务；急停探针造的、一个阶段都没起来的任务不在内。",
        "- 「耗时」= 第一条 run 的 started_at 到最后一次模型调用写入之间的分钟数。"
        "含人工等待（批准停多久都算），不含最后一次调用本身。",
        "- 「人工」一列全是「缺」时，这份报告**不能**用来回答「比人快多少 / 省多少」。",
        "- 评测集是**手工挑的**，不是「最近十个」；挑选口径见 `evals/suite.yaml`。",
    ]
    return "\n".join(lines)


def dumps(rep: dict) -> str:
    return json.dumps(rep, ensure_ascii=False, default=str, indent=2)
