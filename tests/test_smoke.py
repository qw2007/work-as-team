"""规格 §11 要求的「接口可用的可执行证明」。

    python tests/test_smoke.py      # 不需要 pytest

它证明十四件事：

  1. noop.yaml 能加载、stages 为空  —— 主干不需要模板也能跑，模板是可选覆盖
  2. default.yaml 能加载、六个阶段读完、档位全部合法
  3. 不合法的模板**会被拒** —— 未知字段 / 非法档位 / 重复阶段 id / 坏 prompt
  4. hooks_file 与未注册的钩子会被拒 —— 模板永远只是数据，不是代码
  5. 网关那三份数据能对上 —— 四个档位都绑了模型、都引用同一个环境变量名，
     而 Key 文件是能写能读且**只回显掩码**的
  6. 模板引用的六份 prompt 都能读、版本头与 sha256 对得上，越界路径被拒
  7. 阶段序号能映射到控制台盒子，且没有阶段的序号返回 None 而不是编一个 id
  8. `workspace:` 矩阵的翻译是对的，且越界目录名会被拒（D4b）
  9. 门禁集与策略集能被拒坏、能放行好，且 allowlist 的**缺省方向是转人**（D5）
 10. 修复循环的指纹只看「文件 ＋ 门禁裁决」，不看日志排版（D5）
 11. 模型声明的文件能切出来、越界的路径被丢、落盘只看该阶段的 rw 矩阵（D6）
 12. 阶段出口只挂本阶段那个 human 盒子，挂错在**加载时**就被拒（D6）
 13. 监控的四个探测器与四个视图都在，阈值没被改掉，指标是 Prometheus 认的格式（D7）
 14. 急停的四层作用域各管各的，缺目标 / 匿名 / 错作用域都被拒（D7）

第 3、4、6、7、8 条是重点：只证明「好模板能加载」等于什么都没证明，
因为一个永远返回成功的校验器也能通过。第 5 条同理——它不检查「Key 填了没有」
（那取决于有没有人真的填），只检查「填了之后读得出来、且读出来的是掩码」。
第 7 条是一个**不报错的**错误：序号映射错了，程序照跑，只有墙一直不亮。
第 8 条同理——挂载矩阵写错也**不报任何错**，它只是让某个阶段多了一点写权限。
第 10 条也是同一类：指纹算错了照样跑，只是循环会一直转到次数用完（实测 8 轮）。
第 11 条同理——两个方向的错都不报错：切多了（绝对路径、`..`）等于给模型一个任意写
的口子，切少了等于它写不出能过门禁的代码，而两种都表现为「阶段照常往下走」。
第 12 条是「声明」那一半：它测不到 worker 真的停住了（那要跑一次任务），但能保证
挂错盒子在**加载模板时**就炸，而不是等到某个阶段出口悄悄不等人。
第 13 条只能测判据的形状（阈值、视图、指标格式）。「探测器真的会报」需要往库里
造出连续失败或卡死的任务，那要单独跑一次——一个永远返回空列表的探测器也能通过
这里全部的检查，这和前面几条是同一类问题。
第 14 条同样是「拒绝」那一类：急停的错法都很安静。一条没有目标的 task 级旗子会
报告成功，然后什么都没停，而人已经不再盯屏幕了。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import (agent, contract, db, gates, gateway, judge, kill, monitor,  # noqa: E402
                 policies, prompts, registry, sandbox, templates, worker)
from app.contract import HOOKS, STATUSES, TIERS  # noqa: E402
from app.templates import TemplateError, list_templates, load_template, validate  # noqa: E402
from app.worker import entry_box  # noqa: E402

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

# --- 6. 网关那三份数据能对上 -------------------------------------------------
bindings = gateway.tier_bindings()
check(len(bindings) == 4, "tier_bindings must report every tier, bound or not")
check({row["tier"] for row in bindings} == set(TIERS), "tier_bindings must cover exactly TIERS")
check(all(row["bound"] for row in bindings), "every tier must be bound in litellm.yaml")
check(
    all(row["api_key_env"] for row in bindings),
    "every binding must reference an env var rather than inlining a key",
)
check(
    set(gateway.fallbacks()) == set(TIERS),
    "litellm.yaml must declare a fallback for every tier (§3.11)",
)

# Key 文件：写 → 读 → 掩码。用临时目录，**不碰真实的 config/providers.env**。
with tempfile.TemporaryDirectory() as tmp:
    env_path = Path(tmp) / "providers.env"
    check(gateway.read_env(env_path) == {}, "a missing providers.env must read as empty")
    gateway.set_env("DEEPSEEK_API_KEY", "sk-abcdefghijklmnop", env_path)
    gateway.set_env("OTHER_KEY", "sk-zyxwvutsrqponml", env_path)
    values = gateway.read_env(env_path)
    check(values.get("DEEPSEEK_API_KEY") == "sk-abcdefghijklmnop", "set_env must round-trip")
    check(len(values) == 2, "set_env must keep the keys it did not touch")
    env_path.write_text(
        '# comment\n\nexport QUOTED = "sk-quoted"\nBARE=sk-bare\n', encoding="utf-8"
    )
    parsed = gateway.read_env(env_path)
    check(parsed.get("QUOTED") == "sk-quoted", "read_env must strip quotes and 'export'")
    check(parsed.get("BARE") == "sk-bare", "read_env must accept bare KEY=VALUE")
    check(len(parsed) == 2, "read_env must skip comments and blank lines")

check(gateway.mask("sk-abcdefghijklmnop") == "sk-abc…mnop", "mask must show head and tail")
check(gateway.mask("short") == "…hort", "mask must never reveal a short key whole")
check(gateway.mask("") == "", "mask of an empty value is empty")
check(gateway.valid_name("DEEPSEEK_API_KEY"), "A-Z0-9_ names are legal")
check(not gateway.valid_name("deepseek key"), "names with spaces must be refused")
check(not gateway.valid_name("1ABC"), "names must not start with a digit")
check(
    gateway.api_key_env({"litellm_params": {"api_key": "sk-literal"}}) is None,
    "a literal api_key must not be mistaken for an env var reference",
)
print(f"ok  gateway        tiers={len(bindings)} fallbacks={sorted(gateway.fallbacks())}")

# --- 7. D4：prompt 能读、路径挡得住、阶段对得上盒子 --------------------------
# default.yaml 里引用的每一份 prompt 都必须真的存在：模板说「第 3 阶段用
# 03-prototype.md」而那个文件不在了，是直到有人发任务才炸的错误。
for stage in default["stages"]:
    body, version, digest = prompts.load(stage["prompt"])
    check(int(version) >= 1, f"{stage['prompt']}: prompt_version must be >= 1, got {version!r}")
    check(
        len(digest) == 64 and all(c in "0123456789abcdef" for c in digest),
        f"{stage['prompt']}: sha256 must be 64 lowercase hex chars",
    )
    check(
        digest == hashlib.sha256((prompts.ROOT / stage["prompt"]).read_bytes()).hexdigest(),
        f"{stage['prompt']}: the sha must be the hash of the file's bytes",
    )
    check("prompt_version" not in body, f"{stage['prompt']}: the version header must not reach the model")
    check(len(body.strip()) > 100, f"{stage['prompt']}: body looks empty")
print(f"ok  prompts        {len(default['stages'])} 份可读，版本头与 sha256 对得上")


def rejects_prompt(rel: str, what: str) -> None:
    """断言这次 prompt 读取会失败。"""
    global checks
    checks += 1
    try:
        prompts.load(rel)
    except prompts.PromptError:
        return
    failures.append(f"{what} — but it was accepted")


for bad in ("../docs/requirements-v1.0.md", "/etc/passwd.md", "01-goal.md/../../app/main.py", "没有这个文件.md"):
    rejects_prompt(bad, f"prompt path {bad!r} must be refused")
print("ok  4 条越界/缺失的 prompt 路径被拒")

with tempfile.TemporaryDirectory() as tmp:
    # 把解析的根挪到临时目录，等于造一个「prompts/ 里有文件但没有版本头」的世界。
    fake_root = Path(tmp)
    (fake_root / "prompts").mkdir()
    (fake_root / "prompts" / "noheader.md").write_text("# 标题\n\n正文\n", encoding="utf-8")
    original = prompts.ROOT
    prompts.ROOT = fake_root
    try:
        rejects_prompt("prompts/noheader.md", "a prompt without `<!-- prompt_version: N -->`")
    finally:
        prompts.ROOT = original
print("ok  没有版本头的 prompt 被拒")

# 阶段序号 → 控制台盒子。映射错了不会报错，只会让墙上一直不亮——那正是要防的。
boxes_by_id = {box.id: box for box in registry.BOXES}
for position, stage in enumerate([s["id"] for s in default["stages"]], start=1):
    box_id = entry_box(position)
    check(box_id is not None, f"阶段 #{position}（{stage}）必须能映射到一个盒子")
    if box_id is not None:
        box = boxes_by_id.get(box_id)
        check(box is not None, f"entry_box({position}) 返回 {box_id!r}，但它不在 registry 里")
        check(
            getattr(box, "stage", None) == position,
            f"{box_id} 应该是第 #{position} 阶段的盒子",
        )
check(entry_box(99) is None, "没有对应阶段的序号必须返回 None，而不是编一个盒子 id")
check("artifacts" in db.TABLES, "artifacts 表必须登记在 db.TABLES 里（/health 靠它报缺表）")
print(f"ok  boxes          {len(default['stages'])} 个阶段都能映射到盒子，越界返回 None")

# --- 8. 挂载矩阵：声明 → docker run -v 的翻译，以及越界必须被拒 ---------------
# 这一节检查的全是「错了也不报错」的东西：矩阵写歪只会让某个阶段多一点写权限。
for stage in default["stages"]:
    ws = stage.get("workspace")
    check(isinstance(ws, dict), f"{stage['id']}: 必须声明 workspace（§3.10 的读写范围）")
    if isinstance(ws, dict):
        check(bool(ws.get("rw") or ws.get("ro")), f"{stage['id']}: workspace 是空的，等于没声明")

rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "workspace": ["docs"]}]},
    "workspace must be a mapping, not a list",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "workspace": {"rx": ["docs"]}}]},
    "unknown workspace key",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "workspace": {"rw": ["../etc"]}}]},
    "workspace dir escaping the task dir",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "workspace": {"rw": ["/etc"]}}]},
    "absolute workspace dir",
)
rejects(
    {"id": "x", "name": "x", "stages": [{"id": "a", "workspace": {"rw": ["docs"], "ro": ["docs"]}}]},
    "same dir both rw and ro",
)
print("ok  workspace      5 种写错矩阵的方式被拒")

check(sandbox.matrix(None) == {}, "matrix(None) 必须是空矩阵")
check(
    sandbox.matrix({"rw": ["docs"], "ro": ["src"]}) == {"docs": "rw", "src": "ro"},
    "matrix 必须把 rw/ro 翻成 {目录: 模式}",
)
check(
    sandbox.matrix({"rw": ["docs"], "ro": ["docs"]}) == {"docs": "ro"},
    "同一个目录两边都写时必须以 ro 为准——宁可少给权限",
)
# 宿主路径的拼接：app 永远在 Linux 里，而 root 可能是 Windows 路径。
check(
    sandbox._join_host("D:\\DSh\\work-as-team\\workspaces", "task-3", "docs")
    == "D:\\DSh\\work-as-team\\workspaces\\task-3\\docs",
    "Windows 宿主路径必须用反斜杠拼，不能混进 os.sep",
)
check(
    sandbox._join_host("/srv/workspaces/", "task-3") == "/srv/workspaces/task-3",
    "POSIX 宿主路径必须用 / 拼，且去掉尾部分隔符",
)
print("ok  mounts         矩阵翻译与宿主路径拼接都对")

# §3.10 那四句话的编码：角色决定读写范围，错了不该等到运行期才发现。
roles = {s["id"]: sandbox.matrix(s.get("workspace")) for s in default["stages"]}
check(roles["goal"].get("docs") == "rw" and roles["goal"].get("src") == "ro",
      "goal（需求/架构）必须能写 docs、只能读 src")
check(roles["design"].get("docs") == "rw" and roles["design"].get("src") == "ro",
      "design（需求/架构）必须能写 docs、只能读 src")
for stage_id in ("prototype", "dev"):
    check(roles[stage_id].get("src") == "rw" and roles[stage_id].get("docs") == "ro",
          f"{stage_id}（开发）必须能写 src、只能读 docs")
check(roles["eng"].get("deploy") == "rw" and roles["eng"].get("src") == "ro",
      "eng（部署/文档）必须能写 deploy、只能读 src")
check(roles["deliver"].get("reports") == "rw" and roles["deliver"].get("src") == "ro",
      "deliver（交付）必须能写 reports、只能读 src")
print(f"ok  roles          六个阶段的读写范围与 §3.10 一致："
      f"{', '.join(f'{k}:{len(v)}' for k, v in roles.items())}")

# --- 9. 门禁与策略（D5） -----------------------------------------------------
# 这一节检查的是另一批「错了也不报错」的东西：一条永远通过的门禁、一条永远不触发的
# 策略，都不会让程序崩，只会让「全自动」悄悄变成「没人看过就算过」。
gate_doc = gates.load()
check(bool(gate_doc.get("gates")), "gates.yaml 里必须有门禁")
box_kind = {b.id: b.kind for b in registry.BOXES}
for g in gate_doc["gates"]:
    check(box_kind.get(g["id"]) == "gate", f"门禁 {g['id']} 必须是 registry 里的 gate 盒子")
    check(g["kind"] in gates.KINDS, f"门禁 {g['id']} 的 kind 非法：{g['kind']}")

# 模板引用的门禁必须真的存在。查不到的话，要等真跑到 dev 阶段才会发现。
by_gate_id = {g["id"] for g in gate_doc["gates"]}
for stage in default["stages"]:
    for gid in stage.get("gates") or []:
        check(gid in by_gate_id, f"{stage['id']} 引用了不存在的门禁 {gid}")

# 推理档的思考 token 和产出共用 `max_tokens`，所以两个 planning 阶段必须显式给宽。
# 这条断言的意义是：如果哪天有人把手写数字删掉，默认的 8192 会让 design 悄悄截断
# ——而截断的文档看起来是完整的，发现它得靠读者自己察觉。
for stage in default["stages"]:
    if stage.get("tier") == "planning":
        check(
            int(stage.get("max_tokens") or 0) > 8192,
            f"{stage['id']}: planning 阶段的 max_tokens 必须大于默认的 8192",
        )

for bad, what in (
    (0, "max_tokens = 0"),
    (99999, "max_tokens 超过 32768"),
    ("8", "max_tokens 是字符串"),
    (True, "max_tokens 是布尔"),
):
    rejects(
        {"id": "x", "name": "x", "stages": [{"id": "a", "max_tokens": bad}]},
        what,
    )
print("ok  max_tokens     planning 阶段放宽了，4 种写错的值被拒")


def rejects_gates(doc: dict, what: str) -> None:
    """断言这份门禁集会被 gates.load 拒绝。"""
    global checks
    checks += 1
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "gates.yaml"
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        try:
            gates.load(p)
        except gates.GateError:
            return
    failures.append(f"{what} — but it was accepted")


rejects_gates(
    {"version": 1, "gates": [{"id": "Q99", "name": "x", "kind": "command", "command": ["echo"]}]},
    "gate id that is not a registry gate box",
)
rejects_gates(
    {"version": 1, "gates": [{"id": "Q1", "name": "x", "kind": "magic"}]},
    "unknown gate kind",
)
rejects_gates(
    {"version": 1, "gates": [
        {"id": "Q9", "name": "判定", "kind": "threshold", "requires": ["Q1"]},
        {"id": "Q1", "name": "格式化", "kind": "command", "command": ["echo"]},
    ]},
    "threshold referencing a gate declared after it",
)
print(f"ok  gates          {len(gate_doc['gates'])} 条门禁，3 种坏门禁集被拒")

rule_doc = policies.load()
check(len(rule_doc) == 4, f"policies.yaml 必须有 4 条规则，实际 {len(rule_doc)}")
check(policies.can_proceed("license", {"value": "MIT"})[0] == "auto_pass",
      "allowlist 里的许可证应当自动通过")
# 这一条是这一节的重点：allowlist 的缺省方向必须是转人。反过来的话，一个没人见过的
# SPDX id 会自动通过，而那正是最不该自动通过的情况。
check(policies.can_proceed("license", {"value": "GPL-3.0"})[0] == "need_human",
      "allowlist 之外的许可证必须转人，不能默认放行")
check(policies.can_proceed("dependency", {"value": "AGPL-3.0"})[0] == "need_human",
      "denylist 里的依赖必须转人")
check(policies.can_proceed("dependency", {"value": "requests"})[0] == "auto_pass",
      "不在 denylist 里的依赖自动通过")
check(policies.can_proceed("submission", {}, count=3, scope="day")[0] == "block",
      "超过每日提交上限必须拦下")
check(policies.can_proceed("submission", {}, count=1, scope="day")[0] == "auto_pass",
      "未到上限的提交自动通过")
try:
    policies.can_proceed("submission", {}, scope="day")
except policies.PolicyError:
    check(True, "")
else:
    check(False, "rate 规则缺 count 时必须抛错——把「没数过」当成 0 会让限流静默失效")
print("ok  policies       4 条规则，allowlist / denylist / rate 的方向都对")

wrapped = ('好的，这是我的评审：\n'
           '{"verdict": "pass", "reasons": ["接口清楚"], "licenses": ["MIT"], "dependencies": []}\n'
           '希望有帮助。')
parsed = judge._parse(wrapped)
check(parsed["verdict"] == "pass" and parsed["licenses"] == ["MIT"],
      "前后带客套话的评审 JSON 必须能解析出来——不能因为一句礼貌用语就整次门禁失败")
for bad, what in (
    ("完全不是 JSON", "a review with no JSON at all"),
    ('{"verdict": "great"}', "a verdict outside VERDICTS"),
    ('{"verdict": "pass", "reasons": "一条"}', "reasons that is not a list"),
):
    try:
        judge._parse(bad)
    except judge.JudgeError:
        check(True, "")
    else:
        check(False, f"{what} — but it was accepted")

check(
    judge.threshold([{"gate": "Q1", "name": "格式化", "result": "fail"}], None)[0] == "fail",
    "命令门禁失败时 Q9 必须判 fail，而且不看评审（先看硬证据）",
)
passed = {"verdict": "pass", "reasons": [], "licenses": [], "dependencies": []}
check(
    judge.threshold([{"gate": "Q1", "name": "格式化", "result": "pass"}], passed)[0] == "pass",
    "命令与评审都通过时 Q9 判 pass",
)
check(
    judge.threshold(
        [{"gate": "Q1", "name": "格式化", "result": "pass"}],
        {"verdict": "high_risk", "reasons": ["改了公开接口"], "licenses": [], "dependencies": []},
    )[0] == "high_risk",
    "评审判高风险时 Q9 必须给 high_risk，不能悄悄算成 pass",
)
skip_note = judge.threshold(
    [{"gate": "Q1", "name": "格式化", "result": "skip"}], passed
)[1]
check("不适用" in skip_note,
      "有门禁被跳过时结论里必须写出来，否则 pass 会被读成「检查过了」")
print("ok  judge          评审解析、阈值判定与「跳过」的措辞都对")

check("gate_runs" in db.TABLES, "db.TABLES 必须包含 gate_runs")
print("ok  ledger         gate_runs 已登记进表清单")

# --- 10. 修复循环的指纹：被检查的东西变了才算有进展 ---------------------------
# 这一条针对的失效方式是「模型每轮换一种说法重写文档、代码一个字没动、循环一直转」。
# 2026-10-17 的 e2e 真的这么白跑了 8 轮，所以指纹必须把工作区算进去、并且**不**看文档。
fake = contract.StageResult(
    status="pass",
    artifacts=[contract.Artifact(kind="document", name="dev.md", content="第一版文档\n")],
)
fake2 = contract.StageResult(
    status="pass",
    artifacts=[contract.Artifact(kind="document", name="dev.md", content="换了个说法的第二版\n")],
)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "src").mkdir()
    (root / "src" / "sample.py").write_text("x=1\n", encoding="utf-8")
    gate_rows = [{"gate": "Q1", "result": "fail", "output": "diff"}]
    first = worker.Worker._signature(gate_rows, root)
    check(
        worker.Worker._signature(gate_rows, root) == first,
        "什么都没变时指纹必须相同，否则守卫永远不会触发",
    )
    check(
        worker.Worker._signature(
            [{"gate": "Q1", "result": "fail", "output": "另一份顺序不同的 diff"}], root
        ) == first,
        "门禁输出的排版抖动不该改变指纹——同样的代码不能因为日志顺序而看起来像进展",
    )
    check(
        worker.Worker._signature(gate_rows, root, fake2.artifacts)
        != worker.Worker._signature(gate_rows, root, fake.artifacts),
        "评审失败时被修的是文档，所以文档要算进指纹——否则重写一次会看不出差别",
    )
    (root / "src" / "sample.py").write_text("x = 1\n", encoding="utf-8")
    check(
        worker.Worker._signature(gate_rows, root) != first,
        "工作区里的文件改了，指纹必须变——否则真的修好了却被判成「没有进展」",
    )
    check(
        worker.Worker._signature([{"gate": "Q1", "result": "pass", "output": ""}], root) !=
        worker.Worker._signature([{"gate": "Q1", "result": "fail", "output": ""}], root),
        "门禁裁决变了，指纹必须变",
    )
print("ok  signature      指纹只看「被检查的文件 ＋ 裁决」，不看文档重写的说法")

# --- 11. 模型写文件：切得出来、越界的不给落 ----------------------------------
reply = """# 开发记录

先说明方案，然后给出文件。

```file: src/sample.py
def add(a: int, b: int) -> int:
    return a + b
```

再给一个测试：

```file: tests/test_sample.py
from src.sample import add


def test_add() -> None:
    assert add(1, 2) == 3
```
"""
docs, files = agent._split_files(reply)
check(len(files) == 2, f"两个文件块应该切出 2 个文件，实际 {len(files)}")
check([f.path for f in files] == ["src/sample.py", "tests/test_sample.py"],
      f"路径不对：{[f.path for f in files]}")
check(files[0].content.startswith("def add("), "第一个文件的内容不带开头的空行")
check(files[0].content.endswith("\n"), "文件内容要以换行结尾")
check("```file:" not in docs, "文件块要从文档正文里切掉，否则下游会把它当说明文字读")
check("# 开发记录" in docs and "先说明方案" in docs, "文档正文不能被切坏")

# 越界的路径一律不落盘：绝对路径、`..`、空路径。
bad = """```file: /etc/passwd
x
```

```file: ../outside.txt
y
```

```file: src/../../escape.txt
z
```
"""
_, bad_files = agent._split_files(bad)
check(bad_files == [], f"绝对路径与 .. 都该被丢掉，实际留下 {[f.path for f in bad_files]}")

# 没有文件块时，文档原样返回（不能因为一个 sub 把正文吃掉）。
plain = "# 只有文档\n\n没有文件。\n"
plain_docs, plain_files = agent._split_files(plain)
check(plain_files == [] and plain_docs == plain, "没有文件块时正文必须原样返回")

# 落盘的权限判断：只有该阶段 rw 的目录可以写。
tmp_root = Path(tempfile.mkdtemp()) / "workspaces"
(cases := (tmp_root / "task-9")).mkdir(parents=True)
import app.sandbox as sandbox_mod  # noqa: E402

_orig_task_dir = sandbox_mod.task_dir
sandbox_mod.task_dir = lambda tid: tmp_root / f"task-{tid}"
try:
    stage_rw = {"id": "dev", "workspace": {"rw": ["src"], "ro": ["docs"]}}
    fake_result = contract.StageResult(
        status="pass",
        artifacts=[
            contract.Artifact(kind="file", name="src/ok.py", format="text",
                              path="src/ok.py", content="x = 1\n"),
            contract.Artifact(kind="file", name="docs/nope.md", format="text",
                              path="docs/nope.md", content="# 不该落盘\n"),
        ],
    )
    worker.Worker._materialise(9, stage_rw, fake_result, 0)
    check((tmp_root / "task-9" / "src" / "ok.py").exists(), "rw 目录里的文件要落盘")
    check(not (tmp_root / "task-9" / "docs" / "nope.md").exists(),
          "ro 目录里的文件不能落盘——矩阵不只是装饰")
finally:
    sandbox_mod.task_dir = _orig_task_dir
    shutil.rmtree(tmp_root.parent, ignore_errors=True)
print("ok  files          文件块切得出来，越界路径被丢，落盘只看 rw 矩阵")

# 审批接口存在，且路径没写错——一条 typo 的 route 在页面上只表现为「点了没反应」。
from app.main import app as fastapi_app  # noqa: E402

routes = {r.path for r in fastapi_app.routes}
for path in ("/api/task/{task_id}/approve", "/api/task/{task_id}/reject"):
    check(path in routes, f"审批接口 {path} 不在路由表里")
check(
    "resolve_approval" in dir(db),
    "清等待标记的必须是 db.resolve_approval（advance_task 用 COALESCE 清不掉）",
)
print("ok  approval      批准 / 驳回两个接口在路由表里，清标记走 resolve_approval")

# --- 12. 阶段出口的人工审批（HG1/HG2/HG3/HG5） ------------------------------
#
# 这一节测的是**声明**：哪几个阶段挂了哪个 HG、挂错会被拒。它测不到「worker 真的
# 停住了」——那要跑一次任务（tests/e2e_task.py）。两块保证分开的理由同 §3.10 那两半：
# 纯数据的错法（挂错盒子）与运行时错法（没停、停了没标对）不是同一类。
APPROVE_BY_STAGE = {s["id"]: s.get("approve") for s in default["stages"]}
check(APPROVE_BY_STAGE.get("goal") == "HG1", "阶段 1 的出口应该是 HG1")
check(APPROVE_BY_STAGE.get("design") == "HG2", "阶段 2 的出口应该是 HG2")
check(APPROVE_BY_STAGE.get("prototype") == "HG3", "阶段 3 的出口应该是 HG3")
check(APPROVE_BY_STAGE.get("deliver") == "HG5", "阶段 6 的出口应该是 HG5")
check(APPROVE_BY_STAGE.get("dev") is None,
      "dev 不该挂阶段出口的 HG——它的人工点是 Q9 高风险转 HG4，在门禁循环里判")
check(APPROVE_BY_STAGE.get("eng") is None, "eng 在规格里没有人工点")

# 人工盒子必须真的存在于 registry，而且是 human 类、属于本阶段。
for sid, hg in APPROVE_BY_STAGE.items():
    if hg is None:
        continue
    box = registry.by_id(hg)
    check(box.kind == "human", f"{hg} 应该是 human 盒子，实际是 {box.kind}")

# 挂错的四种方式必须被拒：别的阶段的 HG、非 human 盒子、不存在的 id、空值。
for sid, hg, why in (
    ("goal", "HG2", "HG2 属于阶段 2，不能挂在阶段 1 的出口"),
    ("goal", "HG4", "HG4 的 stage 是 None（公共分支），不是阶段出口"),
    ("goal", "Q1", "Q1 是门禁盒子，不是人"),
    ("goal", "HG9", "HG9 不存在"),
    ("goal", "", "空字符串"),
):
    doc = {
        "id": "x", "name": "x", "description": "",
        "stages": [dict({"id": sid, "name": "x", "tier": "code-cheap"}, approve=hg)],
    }
    rejects(doc, why)

# 下一阶段的算法：中间阶段给下一个，最后一个给 None，查不到的 id 必须炸。
check(templates.next_stage_id(default, "goal") == "design", "goal 的下一阶段是 design")
check(templates.next_stage_id(default, "eng") == "deliver", "eng 的下一阶段是 deliver")
check(templates.next_stage_id(default, "deliver") is None, "最后一个阶段没有下一阶段")
try:
    templates.next_stage_id(default, "没有这个阶段")
    check(False, "查不到的阶段 id 应该抛，而不是返回第一个阶段（那等于从头重跑）")
except TemplateError:
    check(True, "")
print(f"ok  human gate    {sum(1 for v in APPROVE_BY_STAGE.values() if v)} 个阶段挂了出口审批，"
      f"5 种挂错的方式被拒")

# 审批中心那一页：路由 + 数据源函数都要在。
for path in ("/approvals", "/api/approvals"):
    check(path in routes, f"审批中心 {path} 不在路由表里")
check("waiting_tasks" in dir(db), "审批中心的名单来自 db.waiting_tasks（只按 waiting_approval 过滤）")
print("ok  approvals     审批中心那一页与它的数据源都在")

# --- 13. 监控：八个盒子的判据与那四个视图 ----------------------------------
#
# 这一节测的是**判据的形状**：阈值没被人手滑改掉、指标文本是 Prometheus 认的格式、
# 四个视图真的在 schema 里、额度读不到时不抛异常。它测不到「探测器真的会报」——
# 那要往库里造数据（连续失败、卡死、超支），属于后面单独的一次端到端。
check(
    {"alerts", "notifications", "cancels"} <= set(db.TABLES),
    "alerts / notifications / cancels 三张表必须登记在 db.TABLES 里",
)
check(monitor.LOOP_LIMIT == 8, "死循环阈值是规格 §3.4 的原文：同一循环 ≥8 次")
check(monitor.FAIL_STREAK_LIMIT >= 2, "连续失败至少 2 次，单次失败是正常波动")
check(0 < monitor.SILENCE_MINUTES < 60, "静默窗口要比一分钟的扫描间隔长")
check(monitor.SCAN_INTERVAL_S <= 120, "扫描间隔不该超过两分钟")
check(
    set(monitor.ESCALATING) == {"loop", "failures"},
    "只有循环不收敛和连续失败会让分支停下；超时与无进展只报警",
)

schema_sql = (prompts.ROOT / "db" / "init" / "001_schema.sql").read_text(encoding="utf-8")
for view in ("mon_task_health", "mon_cost_daily", "mon_gate_loops", "mon_fail_streak"):
    check(f"VIEW {view} AS" in schema_sql, f"视图 {view} 不在 schema 里（规格 §3.4 要四个）")

metrics = monitor.metrics_text(
    {
        "tasks": 3, "queued": 1, "running": 1, "waiting": 0, "done": 1, "failed": 0,
        "cancelled": 0, "runs": 9, "spans": 9, "events": 40, "decisions": 6, "circuits": 0,
        "cost_today_usd": 0.0139, "cost_total_usd": 0.0139, "gates_passed": 6,
        "gates_failed": 3, "alerts_open": 1, "alerts_high": 0, "notifications": 1,
        "max_iteration": 2, "max_fail_streak": 1, "bad_runs": 2,
    },
    {"up": 1, "worker_alive": 1},
)
check(metrics.endswith("\n"), "指标文本要以换行结尾（Prometheus 的解析器依赖它）")
check("# TYPE wat_tasks gauge" in metrics, "指标要带 TYPE 行")
check('wat_gates_total{result="fail"} 3' in metrics, "带标签的指标要能输出标签")
check("wat_up 1" in metrics and "wat_worker_alive 1" in metrics, "extra 里的数字也要出现")
check("wat_cost_usd_today 0.0139" in metrics, "成本指标要原样输出")

for path in ("/monitor", "/api/monitor", "/metrics"):
    check(path in routes, f"监控 {path} 不在路由表里")
# 额度读不到时必须返回一条说明而不是抛异常：这个函数在监控线程里每分钟跑一次，
# 它抛一次就让「告警」这件事本身变成一个故障。
gateway_state = monitor.gateway_budget()
check(
    isinstance(gateway_state, dict) and "ok" in gateway_state and "detail" in gateway_state,
    "MON2 读不到网关额度时要如实返回一条说明",
)
print("ok  monitor       四个探测器的阈值没被改掉，四个视图都在，指标是 Prometheus 格式")



# --- 14. 紧急终止：四层作用域 ------------------------------------------------
#
# 这一节测的是「一条旗子管不管得到这个任务」这条纯判据，以及**拒绝**：
# 一个没有目标的 task 级急停是「停了零个任务」，而它会让人以为已经停了 ——
# 这是同一类错误里最贵的一种（人不再盯屏幕了）。所以这几种都必须抛。
TASK_ROW = {"scope": "task", "target": "7"}
BRANCH_ROW = {"scope": "branch", "target": "dev"}
WIDE_ROWS = [{"scope": "project", "target": None}, {"scope": "system", "target": None}]

check(kill.SCOPES == ("task", "branch", "project", "system"), "四层作用域是规格 L79 的原文")
check(kill._matches(TASK_ROW, 7, "dev") and not kill._matches(TASK_ROW, 8, "dev"),
      "task 级旗子只管那一个任务（id 字符串与整数要能对上）")
check(kill._matches(BRANCH_ROW, 9, "dev") and not kill._matches(BRANCH_ROW, 9, "design"),
      "branch 级旗子只管那一个阶段")
check(kill._matches(BRANCH_ROW, 9, None) is False, "不知道阶段时，branch 旗子不能算命中")
check(all(kill._matches(r, 424242, "eng") for r in WIDE_ROWS),
      "project 与 system 对所有任务所有阶段都成立")
check(not kill._matches({"scope": "nonsense", "target": None}, 1, "dev"),
      "不认识的作用域一律不命中（宁可不停，也不要在判据上猜）")


def refuses_kill(**kwargs) -> bool:
    try:
        kill.cancel(**kwargs)
    except ValueError:
        return True
    except Exception:  # noqa: BLE001 - 连不上库也不算「被拒」，那是别的问题
        return False
    return False


check(refuses_kill(scope="galaxy", target=None, actor="me"), "未知作用域要被拒")
check(refuses_kill(scope="task", target="1", actor=""), "不写是谁停的，要被拒")
check(refuses_kill(scope="task", target=None, actor="me"), "task 级急停必须写目标")
check(refuses_kill(scope="branch", target="", actor="me"), "branch 级急停必须写目标")
check(refuses_kill(scope="task", target="not-a-number", actor="me"),
      "task 级目标必须是任务 id —— 写成别的会「成功地什么都停不了」")

for name in ("add_cancel", "active_cancels", "resume_cancel", "requeue_cancelled", "stop_tasks"):
    check(name in dir(db), f"db.{name} 必须存在（急停的存储层）")
check(hasattr(worker.Worker, "_cancel"), "worker 要有一个把任务停在原地并记账的方法")
for path in ("/kill", "/api/kill", "/api/kill/{cancel_id}/resume"):
    check(path in routes, f"急停 {path} 不在路由表里")
print("ok  kill         四层作用域各管各的，5 种写错的急停被拒")

print()
if failures:
    print(f"FAIL  {len(failures)} of {checks} checks failed:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print(f"PASS  {checks} checks, {len(list_templates())} templates, all references resolve")