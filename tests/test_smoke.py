"""规格 §11 要求的「接口可用的可执行证明」。

    python tests/test_smoke.py      # 不需要 pytest

它证明八件事：

  1. noop.yaml 能加载、stages 为空  —— 主干不需要模板也能跑，模板是可选覆盖
  2. default.yaml 能加载、六个阶段读完、档位全部合法
  3. 不合法的模板**会被拒** —— 未知字段 / 非法档位 / 重复阶段 id / 坏 prompt
  4. hooks_file 与未注册的钩子会被拒 —— 模板永远只是数据，不是代码
  5. 网关那三份数据能对上 —— 四个档位都绑了模型、都引用同一个环境变量名，
     而 Key 文件是能写能读且**只回显掩码**的
  6. 模板引用的六份 prompt 都能读、版本头与 sha256 对得上，越界路径被拒
  7. 阶段序号能映射到控制台盒子，且没有阶段的序号返回 None 而不是编一个 id
  8. `workspace:` 矩阵的翻译是对的，且越界目录名会被拒（D4b）

第 3、4、6、7、8 条是重点：只证明「好模板能加载」等于什么都没证明，
因为一个永远返回成功的校验器也能通过。第 5 条同理——它不检查「Key 填了没有」
（那取决于有没有人真的填），只检查「填了之后读得出来、且读出来的是掩码」。
第 7 条是一个**不报错的**错误：序号映射错了，程序照跑，只有墙一直不亮。
第 8 条同理——挂载矩阵写错也**不报任何错**，它只是让某个阶段多了一点写权限。
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, gateway, prompts, registry, sandbox  # noqa: E402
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

print()
if failures:
    print(f"FAIL  {len(failures)} of {checks} checks failed:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print(f"PASS  {checks} checks, {len(list_templates())} templates, all references resolve")
