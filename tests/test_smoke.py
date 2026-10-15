"""规格 §11 要求的「接口可用的可执行证明」。

    python tests/test_smoke.py      # 不需要 pytest

它证明四件事：

  1. noop.yaml 能加载、stages 为空  —— 主干不需要模板也能跑，模板是可选覆盖
  2. default.yaml 能加载、六个阶段读完、档位全部合法
  3. 不合法的模板**会被拒** —— 未知字段 / 非法档位 / 重复阶段 id / 坏 prompt
  4. hooks_file 与未注册的钩子会被拒 —— 模板永远只是数据，不是代码

第 3、4 条是重点：只证明「好模板能加载」等于什么都没证明，
因为一个永远返回成功的校验器也能通过。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.contract import HOOKS, STATUSES, TIERS  # noqa: E402
from app.templates import TemplateError, list_templates, load_template, validate  # noqa: E402

failures: list[str] = []
checks = 0


def check(cond: bool, what: str) -> None:
    global checks
    checks += 1
    if not cond:
        failures.append(what)


def rejects(doc: dict, what: str) -> None:
    """断言这份模板会被 validate 拒绝。"""
    global checks
    checks += 1
    try:
        validate(doc, source="<negative case>")
    except TemplateError:
        return
    failures.append(f"{what} — but it was accepted")


print(f"templates on disk: {list_templates()}")

# --- 1. noop：主干不需要模板也能跑 -----------------------------------------
noop = load_template("noop")
check(noop["stages"] == [], "noop.yaml must declare zero stages")
print(f"ok  noop.yaml      stages={len(noop['stages'])}")

# --- 2. default：主干能读满所有字段 ----------------------------------------
default = load_template("default")
check(len(default["stages"]) == 6, f"default.yaml must declare 6 stages, got {len(default['stages'])}")
check(
    [s["id"] for s in default["stages"]]
    == ["goal", "design", "prototype", "dev", "eng", "deliver"],
    "default.yaml stage order must be goal→design→prototype→dev→eng→deliver",
)
for stage in default["stages"]:
    check(stage["tier"] in TIERS, f"{stage['id']}: tier {stage['tier']!r} not in TIERS")
    check("accept" in stage, f"{stage['id']}: missing 'accept'")
    check("loop" in stage, f"{stage['id']}: missing 'loop'")
    check(stage["loop"]["max_iter"] >= 1, f"{stage['id']}: loop.max_iter must be >= 1")
    check(stage["loop"]["budget_usd"] > 0, f"{stage['id']}: loop.budget_usd must be > 0")
    check(stage["prompt"].endswith(".md"), f"{stage['id']}: prompt must be a .md path")
check(default["budget"]["usd"] > 0, "default.yaml must declare a positive budget")
print(f"ok  default.yaml   stages={len(default['stages'])} tiers={sorted({s['tier'] for s in default['stages']})}")

# --- 3. 坏模板必须被拒 ------------------------------------------------------
rejects({"id": "x", "name": "x", "stages": [], "whatever": 1}, "unknown top-level key")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "tier": "gpt-5"}]}, "illegal tier")
rejects({"id": "x", "name": "x", "stages": [{"id": "a"}, {"id": "a"}]}, "duplicate stage id")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "prompt": "../etc/passwd.md"}]}, "escaping prompt path")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "prompt": "notes.txt"}]}, "non-markdown prompt")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "loop": {"max_iter": 1, "wat": 2}}]}, "unknown loop key")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "gates": "Q1"}]}, "gates must be a list")
rejects({"name": "x", "stages": []}, "missing id")
rejects({"id": "x", "name": "x"}, "missing stages")
print("ok  9 malformed templates were rejected")

# --- 4. 模板不能带代码进来 --------------------------------------------------
rejects(
    {"id": "x", "name": "x", "stages": [], "hooks_file": "evil.py"},
    "hooks_file must be forbidden (§9)",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "hooks": {"setup": "not_registered"}}]},
    "unregistered hook name",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "hooks": {"on_boot": "x"}}]},
    f"hook key outside {HOOKS}",
)
print(f"ok  hooks are name-only — HOOKS={HOOKS}")

# --- 5. 契约本身的自检 ------------------------------------------------------
check(len(TIERS) == 4, "there must be exactly four tiers")
check(STATUSES == ("pass", "fail", "need_human", "blocked"), "StageResult.status is frozen")

print()
if failures:
    print(f"FAIL  {len(failures)} of {checks} checks failed:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print(f"PASS  {checks} checks, {len(list_templates())} templates, all references resolve")
