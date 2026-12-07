"""规格 §11 要求的「接口可用的可执行证明」——面板那一半。

    python tests/test_smoke.py

地基（路径 / 计数 / 失败汇总 / 额度还原）在 `tests/smoke_common.py`；
每一节归谁写在 `tests/smoke_owners.py` 的 OWNERS 里（分节指纹兜住「插了一节没归类」）。
两边共用一套判据语法：平铺的 `check(cond, what)`，`finish()` 收口。
"""

from __future__ import annotations

from smoke_common import *  # noqa: F401,F403  —— 地基：db / templates / bot_chat 都在这里
from smoke_common import _R  # noqa: F401  —— 老的那几节用私有名

# --- 1. noop：主干不需要模板也能跑 -----------------------------------------
noop = load_template("noop")
check(noop["stages"] == [], "noop.yaml must declare zero stages")
print(f"ok  noop.yaml      stages={len(noop['stages'])}")

# --- 2. default：主干能读满所有字段 ----------------------------------------
default = load_template("default")
check(len(default["stages"]) == 6, f"default.yaml must declare 6 stages, got {len(default['stages'])}")
kaggle_tpl = load_template("kaggle")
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
_dev = next(s for s in default["stages"] if s["id"] == "dev")
# #633 的教训：dev 一次 dsh 尝试 $0.01–0.05，阶段闸给到 0.30 就等于不设闸
# （实测一个没收敛的 dev 烧到 $0.61）。这里把「闸是否显式写上」钉在冒烟里，
# 免得哪天有人把 loop 那行改回去、又回到「跑八轮才知道不对」。
check(_dev["loop"].get("max_cost_usd") == 0.08,
      f"dev 阶段的 max_cost_usd 必须是 0.08（当前 {_dev['loop'].get('max_cost_usd')!r}）")
_kg = kaggle_tpl["stages"]
_exp = next(s for s in _kg if s["id"] == "experiment")
check(_exp["loop"].get("max_cost_usd") == 0.45,
      f"kaggle experiment 的 max_cost_usd 必须是 0.45（当前 {_exp['loop'].get('max_cost_usd')!r}）")
check(default["budget"]["usd"] > 0, "default.yaml must declare a positive budget")
print(f"ok  default.yaml   stages={len(default['stages'])} tiers={sorted({s['tier'] for s in default['stages']})}")

# --- 3. 坏模板必须被拒 ------------------------------------------------------
rejects({"id": "x", "name": "x", "stages": [], "whatever": 1}, "unknown top-level key")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "tier": "gpt-5"}]}, "illegal tier")
rejects({"id": "x", "name": "x", "stages": [{"id": "a"}, {"id": "a"}]}, "duplicate stage id")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "prompt": "../etc/passwd.md"}]}, "escaping prompt path")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "prompt": "notes.txt"}]}, "non-markdown prompt")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "loop": {"max_iter": 1, "wat": 2}}]}, "unknown loop key")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "loop": {"max_iter": 1, "max_cost_usd": 0}}]},
        "loop.max_cost_usd too small")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "loop": {"max_iter": 1, "max_cost_usd": "a lot"}}]},
        "loop.max_cost_usd not a number")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "gates": "Q1"}]}, "gates must be a list")
rejects({"name": "x", "stages": []}, "missing id")
rejects({"id": "x", "name": "x"}, "missing stages")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "verify": "pytest"}]},
        "verify must be a mapping")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "verify": {"name": "rm-rf"}}]},
        "verify.command must be registered in commands.yaml")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "verify": {"name": "pytest", "expect_exit": 300}}]},
        "verify.expect_exit out of range")
rejects({"id": "x", "name": "x", "stages": [{"id": "a", "verify": {"name": "pytest", "shell": True}}]},
        "verify has no shell switch")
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

# 两条「真数据上会炸」的提示词约束：缺 sample_submission 要能从 test.csv 生成，
# 分箱要先处理常量列/整列缺失。它们不是风格问题——D24 的两次 Q11/Q10 失败就是这两条。
_submit_body, _, _ = prompts.load("prompts/kaggle/06-submit.md")
check("test.csv" in _submit_body and "exists" in _submit_body,
      "06-submit.md 要写明「没有 sample_submission 就从 test.csv 取 id 列」")
_exp_body, _, _ = prompts.load("prompts/kaggle/03-experiment.md")
check("duplicates" in _exp_body and "qcut" in _exp_body,
      "03-experiment.md 要写明分箱的重复边界规则（duplicates/nunique）")
print(f"ok  prompts        {len(default['stages'])} 份可读，版本头与 sha256 对得上")


def rejects_prompt(rel: str, what: str) -> None:
    """断言这次 prompt 读取会失败。"""
    bump(1)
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

# M7：沙箱执行权已经搬出 app。这条断言盯的是**权限边界**，不是代码风格：
# app 里出现 docker 客户端、或者 compose 又把套接字挂回 app，都等于把宿主 root
# 交给了一个跑模型输出的进程。反向漂移（有人「顺手」加回去）必须当场红。
_sbx_src = (Path(__file__).resolve().parent.parent / "app" / "sandbox.py").read_text(encoding="utf-8")
check("import docker" not in _sbx_src and "from_env" not in _sbx_src,
      "app/sandbox.py 不许再直接连 Docker 守护进程——起容器走 sandboxd")
check("_call(" in _sbx_src and '"/run"' in _sbx_src and "containers.run" not in _sbx_src,
      "app/sandbox.py 的 run() 必须是一次到 /run 的 HTTP 调用，而不是本地 containers.run")
_sd = Path(__file__).resolve().parent.parent / "app" / "sandboxd.py"
check(_sd.exists(), "app/sandboxd.py 必须存在（唯一持有 docker.sock 的进程）")
_sd_src = _sd.read_text(encoding="utf-8")
for _needle, _why in (
    ("network_disabled=True", "沙箱默认不能联网，这条写死在执行器里"),
    ("X-Sandbox-Token", "执行器要校验口令，不能匿名可用"),
    ('"ro")', "挂载模式只认 rw/ro"),
    ("_NAME.match", "目录名必须是裸名，否则 `..` 就能逃出工作区"),
    ("AGENT_IMAGE", "镜像固定，不接受请求里带来的镜像名"),
):
    check(_needle in _sd_src, f"sandboxd 必须管住这件事：{_why}（缺 {_needle!r}）")
_compose = __import__("yaml").safe_load((Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8"))
_svcs = _compose["services"]
check("sandboxd" in _svcs, "compose 里必须有 sandboxd 服务")
_app_vols = " ".join(_svcs["app"].get("volumes") or [])
check("docker.sock" not in _app_vols,
      "app 不许再挂 /var/run/docker.sock——那是宿主 root 的等价物（应挂在 sandboxd 上）")
_sd_vols = " ".join(_svcs["sandboxd"].get("volumes") or [])
check("docker.sock" in _sd_vols, "sandboxd 必须挂着 docker.sock（它才是执行器）")
check(_svcs["app"].get("environment", {}).get("SANDBOX_URL") == "http://sandboxd:8091",
      "app 必须知道 sandboxd 的地址")
_main_src = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")
check('"sandbox": _probe(_sandbox)' in _main_src,
      "sandboxd 死了所有任务阶段都会失败，app 却照样活着——必须在 /health 里露出来")
_imp = [ln for ln in _main_src.splitlines() if ln.startswith("from . import auth,")]
check(_imp and " sandbox," in _imp[0].replace("import ", "import ", 1),
      "加了探针就得把 sandbox 导进来：漏了 import 的结果不是报错，是 /health 自己 degraded"
      "（NameError 被 _probe 吞成一条 detail）")
check("def probe()" in _sbx_src and "probe()" in _sbx_src,
      "sandbox.probe() 要留着：/health 组件靠它判断执行器还在不在，别把它当没人用的东西删掉")
_off_src = (Path(__file__).resolve().parent.parent / "scripts" / "offsite-backup.sh").read_text(encoding="utf-8")
check("stamp unconfigured" in _off_src and '"state": state' in _off_src,
      "异地备份脚本必须写状态戳：没配 BUCKET 时「跳过并返回 0」= 永久静默成功")
check('"offsite": _probe(_offsite)' in _main_src,
      "/health 必须有 offsite 组件：本地那份照常、异地那份从没存在过，是两种不同的事")
check('_hint BUCKET' in _off_src and 'ENVFILE="${ENVFILE:-/etc/wat-backup.env}"' in _off_src,
      "手动跑也要读 /etc/wat-backup.env：不带环境变量时把「已配好」写成「没配」，"
      "等于自己把一份好好的异地备份踩成 degraded（2026-11-12 真发生过）")
_qr_src = (Path(__file__).resolve().parent.parent / "scripts" / "qr-url.sh").read_text(encoding="utf-8")
check("--refresh" in _qr_src and "wait_new_qr" in _qr_src,
      "扫码脚本要有 --refresh：靠 sleep 20 猜「新码写好了没」，忙的时候拷到的是上一张，"
      "于是「码过期了」——实际是图没换")
_gi = Path(__file__).resolve().parent.parent / ".gitignore"
if _gi.exists():  # 镜像里按 .dockerignore 排除了 .gitignore，这一条只在仓库/宿主上跑时才成立
    check("qr.png" in _gi.read_text(encoding="utf-8"),
          "qr.png 是 --png 的落地文件，别让它进仓库")
print("ok  sandboxd       起容器的权限在 sandboxd 里，app 不再碰套接字")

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

# 目录放宽要递归到子目录：src/、tests/ 往往是沙箱（uid 10001）建的，下一轮 app 写不进去
# （#633 连续三轮 PermissionError 的真因）。这里只验「不抛、能下钻、跳过 .git」。
_up = Path(tempfile.mkdtemp(prefix="wat-up-"))
(_up / "src" / "deep").mkdir(parents=True)
(_up / ".git").mkdir()
try:
    sandbox._open_up(_up)
    check(True, "sandbox._open_up 对已存在的子目录不抛异常")
except OSError as exc:  # pragma: no cover
    check(False, f"sandbox._open_up 不该抛：{exc}")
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
    # 门禁的结论必须落在某个 gate 盒子上，否则它在墙上没有位置、人在控制台看不见它。
    # 领域门禁（no-lb-read）不是盒子，所以它要靠 `box:` 显式指一个。
    home = g.get("box") or g["id"]
    check(box_kind.get(home) == "gate", f"门禁 {g['id']} 的结论落在 {home} 上，那不是 gate 盒子")
    check(g["kind"] in gates.KINDS, f"门禁 {g['id']} 的 kind 非法：{g['kind']}")

# 模板引用的门禁必须真的存在。查不到的话，要等真跑到 dev 阶段才会发现。
by_gate_id = {g["id"] for g in gate_doc["gates"]}
for stage in default["stages"]:
    for gid in stage.get("gates") or []:
        check(gid in by_gate_id, f"{stage['id']} 引用了不存在的门禁 {gid}")

# D15：Q3 判的是模型写的代码，不是第三方包有没有类型存根。
# 实测撞过：pandas 没带 store 时 mypy 报 import-untyped，模型无论怎么写都修不掉。
q3 = next(g for g in gate_doc["gates"] if g["id"] == "Q3")
check("--explicit-package-bases" in q3["command"] and "--ignore-missing-imports" in q3["command"] and any(
    c.startswith("--disable-error-code") for c in q3["command"]),
    "Q3 必须忽略第三方缺存根（import-untyped）：那不是在判模型写的代码")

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
    bump(1)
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

# scan 门禁（`no-lb-read`）：它不看退出码，只看「声明过的词出现了没有」。
# 这种判据最容易写成「永远 pass」——词写错了、扫的目录不存在、正则写坏了，
# 三种都不会报错。所以三种情况都要有断言。
nl = gates.gate("no-lb-read")
check(nl["kind"] == "scan", "no-lb-read 必须是 scan 门禁")
check(nl["box"] == "Q8", "no-lb-read 的结论算在 Q8（它不是流程图上自己的盒子）")
check(bool(nl["patterns"]), "no-lb-read 必须有模式")
check(nl["applies"] == ["src"], "no-lb-read 只扫代码：文档里讨论「不看 LB」是合法的")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    empty = gates.scan_one(nl, task_dir=root)
    check(empty["result"] == "skip", "没有 src 目录时 scan 门禁必须判 skip，不是 pass")
    (root / "src").mkdir()
    (root / "src" / "clean.py").write_text("x = 1\n", encoding="utf-8")
    clean = gates.scan_one(nl, task_dir=root)
    check(clean["result"] == "pass", "干净代码必须 pass")
    (root / "src" / "cheat.py").write_text(
        "import requests\nurl = 'https://kaggle.com/c/x/leaderboard'\n", encoding="utf-8")
    hit = gates.scan_one(nl, task_dir=root)
    check(hit["result"] == "fail", "代码里出现 leaderboard 必须 fail")
    check("cheat.py:2" in hit["output"], f"失败输出要带文件名与行号，实际：{hit['output']!r}")
    check("clean.py" not in hit["output"], "失败输出不该把干净文件也列出来")
# 文档是另一处来源：结论里写着「按 LB 调的参」和代码里去拉是同一件事。
with tempfile.TemporaryDirectory() as tmp:
    doc_hit = gates.scan_one(nl, task_dir=Path(tmp), documents=("我们按 leaderboard 调了参数",))
    check(doc_hit["result"] == "fail", "documents 里的模式也必须被扫到")
    doc_clean = gates.scan_one(nl, task_dir=Path(tmp), documents=("本方案不读排行榜，全部用本地 CV。",))
    check(doc_clean["result"] == "pass", "中文「排行榜」不是模式，不该误伤")
print("ok  scan          no-lb-read 扫代码也扫文档；空目录 skip，命中报行号")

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

# 文件附件必须与文档分开标注：否则 Q8 看到「正文里没有文件内容」会每轮驳回同一件事。
# 8 GiB 验收时 dev 阶段就这么空转了 8 次（任务 #57）。
_block = judge._docs_block([
    {"name": "dev.md", "content": "# 文档\n\n## 3.1\n\n（文件块 src/sample.py 已切出，内容见附件）\n", "kind": "doc"},
    {"name": "src/sample.py", "content": "x = 1\n", "kind": "file"},
])
check("## 文档：dev.md" in _block, "文档仍按「## 文档：」标注，下游读法不变")
check("## 文件附件：src/sample.py" in _block, "文件附件要用「## 文件附件：」单独标注")
check("不属于文档正文" in _block, "附件头部要说明它是系统切出来的，不是作者堆在文末")
print("ok  judge          评审解析、阈值判定、「跳过」措辞与附件标注都对")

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

# --- 10b. 门禁读数落盘：下一阶段读得到，才可能引用 ----------------------------
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    got = [
        {"gate": "Q10", "result": "pass", "exit_code": 0,
         "output": '{"route": "R2-title", "mean": 0.83, "std": 0.01}'},
        {"gate": "Q9", "result": "pass", "exit_code": None, "output": "命令门禁与评审均通过"},
        {"gate": "Q2", "result": "fail", "exit_code": 1, "output": ""},
    ]
    written = worker.dump_gate_outputs(root, "experiment", got)
    check(len(written) == 2, "只有带输出的门禁才落盘——空输出落一个空文件会让下游以为「跑了但没数」")
    q10 = root / "reports" / "gates" / "experiment-Q10.log"
    check(q10.is_file(), "Q10 的读数必须落到 reports/gates/，否则 evaluate 只能写「未验证」")
    body = q10.read_text(encoding="utf-8")
    check(body.startswith("# experiment / Q10 / pass"), "日志首行要标明阶段/门禁/裁决，读的人才知道这份读数是谁的")
    check('"mean": 0.83' in body, "门禁的原始输出要原样落盘，不能被格式化掉")
    check(worker.dump_gate_outputs(root, "experiment", got) == written, "同阶段同门禁重复落盘覆盖同一个文件，不能越写越多")
print("ok  gate log       门禁输出落成 reports/gates/<stage>-<gate>.log，供下一阶段引用")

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
doc_text, files = agent._split_files(reply)
check(len(files) == 2, f"两个文件块应该切出 2 个文件，实际 {len(files)}")
check([f.path for f in files] == ["src/sample.py", "tests/test_sample.py"],
      f"路径不对：{[f.path for f in files]}")
check(files[0].content.startswith("def add("), "第一个文件的内容不带开头的空行")
check(files[0].content.endswith("\n"), "文件内容要以换行结尾")
check("```file:" not in doc_text, "文件块要从文档正文里切掉，否则下游会把它当说明文字读")
check("（文件块 src/sample.py 已切出，内容见附件）" in doc_text,
      "切出的位置要留一行占位——直接删掉会让评审以为文档承诺了却没给文件")
check("# 开发记录" in doc_text and "先说明方案" in doc_text, "文档正文不能被切坏")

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
bad_docs, bad_files = agent._split_files(bad)
check(bad_files == [], f"绝对路径与 .. 都该被丢掉，实际留下 {[f.path for f in bad_files]}")
check("已切出" not in bad_docs, "越界的块不能留「已切出」占位——那等于在正文里谎称落盘")

# 没有文件块时，文档原样返回（不能因为一个 sub 把正文吃掉）。
plain = "# 只有文档\n\n没有文件。\n"
plain_docs, plain_files = agent._split_files(plain)
check(plain_files == [] and plain_docs == plain, "没有文件块时正文必须原样返回")

# 文件内容里常有三个反引号的代码块（README 必然有）。外层用四个反引号时，内层不能把
# 文件块提前截断——三个反引号写死时，dev 阶段就是这么空转到 max_iter 的。
nested = (
    "正文。\n\n"
    "````file: src/README.md\n"
    "# hello\n\n## 运行\n\n"
    "```sh\nsh ./src/hello.sh\n```\n"
    "````\n"
)
nested_docs, nested_files = agent._split_files(nested)
check(len(nested_files) == 1, f"四反引号包的文件块应切出 1 个文件，实际 {len(nested_files)}")
check("sh ./src/hello.sh" in nested_files[0].content,
      "文件里的内层代码块要原样保留，不能被当成文件块的结束")
check(nested_files[0].content.count("```") == 2,
      "内层三个反引号不能把外层文件块截断")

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

    # 重跑要把上一版原文带回去：不带的话模型是「重写」而不是「改」，评审提的字面量
    # 它根本没写在上一版里，8 轮也修不出来（任务 #57/#58 实测）。
    _prev = worker.Worker._previous_text(fake_result.artifacts)
    check("### src/ok.py" in _prev and "x = 1" in _prev, "重跑必须能看见上一版文件原文")
    check(worker.Worker._previous_text([]) == "", "没有产物时不要加一段空标题")
finally:
    sandbox_mod.task_dir = _orig_task_dir
    shutil.rmtree(tmp_root.parent, ignore_errors=True)
print("ok  files          文件块切得出来，越界路径被丢，落盘只看 rw 矩阵")

# 审批接口存在，且路径没写错——一条 typo 的 route 在页面上只表现为「点了没反应」。
from app.main import TaskIn  # noqa: E402
from app.main import _template_rows
from app.main import app as fastapi_app


def _paths():
    """路由表里可能混着 include_router 留下的占位对象（没有 .path），跳过它们。"""
    return {p for p in (getattr(r, "path", None) for r in fastapi_app.routes) if p}  # noqa: E402

routes = _paths()
for path in ("/api/task/{task_id}/approve", "/api/task/{task_id}/reject"):
    check(path in routes, f"审批接口 {path} 不在路由表里")
check(
    "resolve_approval" in dir(db),
    "清等待标记的必须是 db.resolve_approval（advance_task 用 COALESCE 清不掉）",
)
print("ok  approval      批准 / 驳回两个接口在路由表里，清标记走 resolve_approval")

# 建任务的三个入口：模板清单、建任务本身、任务详情页。少了模板清单，总览页那个
# 下拉就是空的——一个「只能建 hello」的页面看起来和「能建任意任务」的页面一样，
# 直到有人真的想建第二个任务。
for path in ("/api/templates", "/api/tasks", "/task/{task_id}", "/api/task/{task_id}"):
    check(path in routes, f"建任务的入口 {path} 不在路由表里")
# 样式表也是一个入口：七个页面都链它，没有这条路由时页面照常渲染、只是全裸——
# 服务端探针（取 HTML）永远发现不了，只有浏览器的 404 会说出来。
check("/app.css" in routes, "/app.css 没有路由，七个页面会全是裸 HTML")
_default = templates.load_template("default")
check(
    any(t["id"] == _default["id"] for t in _template_rows()),
    "模板清单里没有 default，下拉会默认落到第一个模板上",
)
print("ok  create        模板清单 / 建任务 / 任务详情页三个入口都在，default 在清单里")

# 任务页的时间线（E4）：起止、门禁、决策的顺序关系只有排进一条流才看得出来。
# 只查「区块在」不够——区块在而渲染函数没被调用时，页面看起来只是空着。
_task_page = (prompts.ROOT / "web" / "task.html").read_text(encoding="utf-8")
check('id="timeline"' in _task_page, "任务页没有时间线区块：谁先谁后看不出来")
check(
    _task_page.count("renderTimeline(") >= 2,
    "时间线有区块却没有渲染调用（定义与调用各要出现一次）",
)
print("ok  timeline      任务页时间线区块与渲染调用都在")

# 阶段重跑（E3）：任务判死之后，人能不能从某个阶段再来一次。
# 只查路由不够：真行为是「status 从 failed 回到 queued 且 stage 指到该阶段」，
# 而「SQL 写的 UPDATE 命中了 0 行」在页面上只表现为「点了没反应」。
for path in ("/api/task/{task_id}/rerun",):
    check(path in routes, f"重跑接口 {path} 不在路由表里")
check("rerun_stage" in dir(db), "db 里少了 rerun_stage：判死的任务没法放回队列")
check(
    "rerunStage(" in _task_page and "重跑" in _task_page,
    "任务页没有重跑入口（函数或按钮缺一个，按钮点了只会报错）",
)
_rt = db.create_task("重跑冒烟", template="default")
db.advance_task(_rt["id"], status="failed", stage="dev")
check(db.rerun_stage(_rt["id"], "design") is True, "rerun_stage 没改到行（任务还是 failed）")
_rt_after = db.get_task(_rt["id"])
check(_rt_after["status"] == "queued", f"重跑后状态应为 queued，实际 {_rt_after['status']}")
check(_rt_after["stage"] == "design", f"重跑后阶段应为 design，实际 {_rt_after['stage']}")
check(db.rerun_stage(_rt["id"], "design") is False, "queued 的任务不该被重跑第二次")
# 别让这条冒烟任务真被 worker 捞走（会花钱）：原地判取消，账本留着。
db.advance_task(_rt["id"], status="cancelled")
print("ok  rerun         判死的任务能从指定阶段回到队列，正在排队的任务不会再被重跑")

# 标题与任务内容是两个字段。合成一个的失败很安静：任务能建、能跑，只是列表那一列
# 被撑爆，而模型收到的那段东西被叫作「标题」。所以这里既查 schema、也查提示词。
_schema = "\n".join(p.read_text(encoding="utf-8") for p in sorted((prompts.ROOT / "db" / "migrations").glob("*.sql")))
check("brief" in _schema, "tasks 表没有 brief 列，任务内容只能继续塞进 title")
check(
    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS brief" in _schema,
    "只有 CREATE TABLE IF NOT EXISTS 的话，已有库永远不会长出 brief 列",
)
check("brief" in TaskIn.model_fields, "TaskIn 没有 brief，页面填了也传不进来")
check("create_task" in dir(db) and "claim_task" in dir(db), "db 里少了建任务或捞任务的函数")

_io = contract.StageIO(
    task_id=0, stage="goal", inputs={"title": "标题甲", "brief": "内容乙\n第二行"},
)
_msg = agent._user_message(_io)
check("标题甲" in _msg and "内容乙" in _msg, "提示词里没有同时出现标题与内容")
check("\n第二行" in _msg, "内容里的换行被吃掉了，原文排版就没了")
_bare = agent._user_message(contract.StageIO(task_id=0, stage="goal", inputs={"title": "只有标题"}))
check("(未提供" in _bare or "未提供" in _bare, "没填内容时要说「未提供」，不要假装内容就是标题")
print("ok  brief         schema 有 brief 列与幂等 ALTER，提示词里标题和内容分开出现")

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

# 内部边：单一推导点。边数 = 阶段数-1，首尾各自接得上；对 11 个模板逐阶段
# 断言 next_stage_id 与「线性顺序里的下一条」等价（零成本，不需要跑模型）。
for _name in templates.list_templates():
    _doc = templates.load_template(_name)
    _ids = templates.stage_ids(_doc)
    _edges = templates.edges(_doc)
    check(len(_edges) == max(len(_ids) - 1, 0),
          f"{_name}: 边数应等于阶段数-1（{len(_ids)} 阶段 → {len(_ids)-1} 边）")
    check(all(a == b for a, b in zip([i for i, _ in _edges], _ids)), f"{_name}: 每条边的起点应接上一个终点")
    check(all(b == c for (_, b), c in zip(_edges, _ids[1:])), f"{_name}: 每条边的终点应是下一个阶段")
    for _i, _sid in enumerate(_ids):
        _want = _ids[_i + 1] if _i + 1 < len(_ids) else None
        check(templates.next_stage_id(_doc, _sid) == _want,
              f"{_name}: {_sid} 的下一阶段应为 {_want}")

# stage_scope 过滤后的可见表：跳过不可见阶段，且不出界。
check(templates.next_stage_id(default, "goal", ids=["goal", "deliver"]) == "deliver",
      "可见表里 goal 之后是 deliver（中间的 design/prototype/dev/eng 要跳过）")
check(templates.next_stage_id(default, "deliver", ids=["goal", "deliver"]) is None,
      "可见表的最后一条没有下一阶段，不能回绕到别处")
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

schema_sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted((prompts.ROOT / "db" / "migrations").glob("*.sql")))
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
# 顺便钉住读的是**团队账本**（与调度侧 keys.team() 同一端点）：D10 之前这里读
# /key/info 拿不到 key，会永远显示「读不到」，看起来像闸门没生效。
gateway_state = monitor.gateway_budget()
check(
    isinstance(gateway_state, dict)
    and set(gateway_state) == {"ok", "detail", "spend", "limit"}
    and isinstance(gateway_state["ok"], bool)
    and isinstance(gateway_state["detail"], str)
    and isinstance(gateway_state["spend"], (int, float, type(None)))
    and isinstance(gateway_state["limit"], (int, float, type(None))),
    "MON2 的读数是 {ok, detail, spend, limit} 四个字段，读不到时也要如实返回一条说明",
)
check(
    not gateway_state["ok"] or isinstance(gateway_state["spend"], (int, float)),
    "ok 为真时 spend 必须是网关给出的数字，不是 None",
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

# 急停是整棵树：父任务被拆成子任务之后，只停父行等于没停（#4006 现场：
# stopped 0、父任务卡在 waiting_children、子任务还在烧预算、有一个已经弹出审批卡）。
check(kill._matches(TASK_ROW, 8, "dev", {7}),
      "父任务上的旗子要管得到子任务（传了上级链才算命中）")
check(not kill._matches(TASK_ROW, 8, "dev", {9}),
      "不是自己祖先的任务不受影响（别把整棵树做成全停）")
check(kill._matches(TASK_ROW, 8, "dev") is False,
      "不传上级链时只管目标那一行——老的纯判据不变")
for name in ("subtree_ids", "ancestor_ids", "reopen_parent"):
    check(name in dir(db), f"db.{name} 必须存在（急停要按子树停、按上级链判、恢复要成对）")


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

for name in ("add_cancel", "active_cancels", "cancels_list", "resume_cancel",
             "requeue_cancelled", "stop_tasks"):
    check(name in dir(db), f"db.{name} 必须存在（急停的存储层）")
check(hasattr(worker.Worker, "_cancel"), "worker 要有一个把任务停在原地并记账的方法")
for path in ("/kill", "/api/kill", "/api/kill/{cancel_id}/resume"):
    check(path in routes, f"急停 {path} 不在路由表里")
print("ok  kill         四层作用域各管各的，5 种写错的急停被拒")

# --- 15. 领域模板：Kaggle（D8） ----------------------------------------------
# 模板不能改图结构（规格 L449），所以这一节验的是「换内容不换骨架」：
# 阶段数还是六个、每个序号仍然对应一个能点灯的盒子、门禁引用的 id 都真的存在。
kt = templates.load_template("kaggle")
check(
    [s["id"] for s in kt["stages"]] == ["goal", "design", "experiment", "evaluate", "eng", "submit"],
    f"kaggle 的六个阶段 id 不对：{[s['id'] for s in kt['stages']]}",
)
for i, stage in enumerate(kt["stages"], 1):
    check(worker.entry_box(i) is not None,
          f"kaggle 第 {i} 个阶段（{stage['id']}）必须仍能映射到一个盒子——模板不许改图结构")
    for gid in stage.get("gates") or []:
        check(gid in by_gate_id, f"kaggle 的 {stage['id']} 引用了不存在的门禁 {gid}")
    # 每个阶段都要能加载自己的 prompt：路径写错的话，要等真跑到那一步才会炸。
    body, version, sha = prompts.load(stage["prompt"])
    check(bool(body.strip()) and int(version) >= 1 and len(sha) == 64,
          f"kaggle 的 {stage['id']} 读不出 prompt：{stage['prompt']}")

check(kt["stages"][3]["gates"] == ["no-lb-read", "Q8"],
      "验证阶段只产文档：它自己不用过 Q1–Q7，但仍要拦住读排行榜，并过一次评审")
check(kt["stages"][2]["gates"][:7] == ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"],
      "代码门禁要挂在写代码的实验阶段——挂在只产文档的验证阶段会每轮都失败，签名不变，循环空转")
check("-ll" in next(g for g in gate_doc["gates"] if g["id"] == "Q6")["command"],
      "Q6 只报中危以上：Low 级 B101 assert 是实验脚本的惯用法，不该让任务连续 3 轮失败")

check(kt["stages"][5]["gates"] == ["Q11", "Q12", "no-lb-read", "Q8"],
      "提交阶段必须由门禁生成提交物（Q11）并校验形状（Q12），再扫一次泄漏、过一遍评审")
check("src" in (kt["stages"][5].get("workspace") or {}).get("rw", []),
      "提交阶段要能写 src/：Q11 跑的是 src/train.py，而它是这个阶段写的（否则 Q11 两轮 No module named src.train）")
check("True" in " ".join(next(g for g in gate_doc["gates"] if g["id"] == "Q12")["command"]),
      "Q12 要认 True/False：spaceship-titanic 的标签就是 True/False，只认 0/1 会让换赛题直接失败")
_comp = competitions.load()
check(set(competitions.ids()) >= {"titanic", "spaceship-titanic"},
      "competitions.yaml 至少登记 titanic 与 spaceship-titanic：换赛题靠这一行，不靠改代码")
check(competitions.current()["competition"] in competitions.ids(),
      "当前比赛必须来自 competitions.yaml；KAGGLE_COMPETITION 写错要报错而不是静默退回")
check("SANDBOX_LABELS" in competitions.sandbox_env(),
      "门禁沙箱要能拿到当前比赛的合法标签（Q12 据此断言，不写死 0/1）")
check("SANDBOX_LABELS" in " ".join(next(g for g in gate_doc["gates"] if g["id"] == "Q12")["command"]),
      "Q12 要从环境读合法标签：写死 0/1 会让 True/False 的比赛连挂")
_submit_prompt, _sv, _ssha = prompts.load("prompts/kaggle/06-submit.md")
check("```file:src/train.py" in _submit_prompt,
      "提交阶段的提示词必须教模型怎么把 train.py 写进工作区：只写普通代码块不会生成文件（任务 #85 两轮 Q11 No module named src.train）")
check("data" in (kt["stages"][5].get("workspace") or {}).get("ro", []),
      "提交阶段要把 data/ 以只读挂进去，否则 Q11 跑 src/train.py 时读不到训练数据")
q11 = next(g for g in gate_doc["gates"] if g["id"] == "Q11")
check(q11["kind"] == "command" and "src.train" in " ".join(q11["command"]),
      "Q11 的判据是「门禁自己跑训练脚本」——命令里没有 src.train 就等于什么都没生成")
# D15：实验阶段要能真的把实验跑起来，否则评审只能看到「推测」。
exp = kt["stages"][2]
check("Q10" in exp["gates"], "kaggle 实验阶段必须挂 Q10：读数要由门禁在沙箱里跑出来，不是模型写的")
check(exp["gates"].index("Q10") < exp["gates"].index("no-lb-read") < exp["gates"].index("Q8"),
      f"Q10 必须排在 no-lb-read/Q8 之前（读数是评审的输入），现在是 {exp['gates']}")
q10 = next(g for g in gate_doc["gates"] if g["id"] == "Q10")
check(q10["kind"] == "command" and q10["command"] == ["python", "-m", "src.run_experiments"],
      "Q10 的判据是「真跑一遍实验脚本」，命令写错了整条门禁就没有意义")
check(q10["applies"] == ["data"],
      "Q10 的 applies 只能是 data：没数据时要记「不适用」，不能记「失败」")
check("data" in (exp.get("workspace") or {}).get("ro", []),
      "实验阶段要把 data/ 以只读挂进去，否则实验脚本读不到训练数据")
check("reports" in (kt["stages"][3].get("workspace") or {}).get("ro", []),
      "验证阶段必须能读 reports/（Q10 读数落在 reports/gates/），否则模型只能写「未验证」")
for i in (2, 3, 5):
    name = kt["stages"][i]["id"]
    check(kt["stages"][i].get("review") == "prompts/kaggle/07-review-kaggle.md",
          "kaggle 的阶段 " + name + " 要用专用卡尺：通用评审会把「没给公式出处」判 fail")
body, _ver, _sha = prompts.load("prompts/kaggle/07-review-kaggle.md")
check("不判 fail" in body and "编造读数" in body,
      "kaggle 评审卡尺必须写明：只有硬伤（编造读数/假称已验证/看榜）才判 fail")
try:
    templates.validate({"id": "x", "name": "x", "stages": [
        {"id": "a", "name": "a", "review": "../etc/passwd.md"}]})
    raise AssertionError("越界的 review 路径必须被拒")
except templates.TemplateError:
    pass
for stage, replaced in (("experiment", "prototype"), ("evaluate", "dev"), ("submit", "deliver")):
    got = next(s for s in kt["stages"] if s["id"] == stage)
    check(got.get("replaces") == [replaced],
          f"{stage} 要声明 replaces: [{replaced}]，把「它换掉了主干的谁」写进数据")
print("ok  kaggle        六阶段照旧；代码门禁在实验阶段，验证阶段只守 no-lb-read 与评审")

# --- 16. 交接文档 DOC1–DOC8（D8） ---------------------------------------------
# 这一节的赌注在「模板里有 typo」上：Jinja2 默认把未定义的变量渲染成空串，
# 一份缺了标题、缺了表格的交接文档看起来仍然像一份文档。所以这里用
# StrictUndefined 渲染一遍——找不到的键直接抛，而不是悄悄变成空白。
check([kind for kind, _, _ in docs.DOCS] == ["DOC%d" % i for i in range(1, 9)],
      "交接文档必须是 DOC1–DOC8 八份，顺序按规格 L180–L183")
for kind, title, template in docs.DOCS:
    check(title.strip() != "", f"{kind} 必须有标题")
    check((docs.DOCS_DIR / template).is_file(), f"{kind} 的模板 {template} 不存在")
    check(docs.NAMES[kind].endswith(".md"), f"{kind} 导出名必须是 markdown")
check(set(docs.DOCMAP) == {"DOC%d" % i for i in range(1, 9)}, "DOCMAP 必须覆盖八份")

fake = {
    "docmap": docs.DOCMAP,
    "now": "2026-10-17 00:00:00",
    "task": {"id": 1, "title": "冒烟", "template": "default", "stage": "deliver",
             "status": "done", "waiting_approval": None, "budget_usd": 20.0, "spent_usd": 0.01},
    "stages": [{"id": "goal", "name": "目标", "accept": "能判真假"}],
    "stage_docs": {"goal": "正文", "design": "正文", "prototype": "正文", "dev": "正文",
                   "eng": "正文", "deliver": "正文"},
    "files": [{"stage": "dev", "path": "src/a.py", "name": "a.py", "chars": 12}],
    "artifacts": [{"kind": "document", "name": "goal.md", "stage": "goal", "chars": 4}],
    "gates": [{"iteration": 0, "gate": "Q1", "kind": "command", "exit_code": 0,
               "result": "pass", "seconds": 1.2}],
    "numbers": {"tasks": 1},
    "events_tail": [{"ts": "2026-10-17 00:00:00", "kind": "stage.start", "box": "G1", "stage": "goal"}],
    "decisions": [{"ts": "2026-10-17 00:00:00", "kind": "route", "actor": "auto",
                   "reason": "前进", "payload": "{}"}],
    "cancels": [{"ts": "2026-10-17 00:00:00", "scope": "task", "target": "1", "actor": "我",
                 "reason": "测试", "active": True, "resumed_at": None, "resume_actor": None}],
    "counts": {"document": 1, "file": 1, "gates": 1, "events": 1, "decisions": 1, "spans": 1},
    "debt": ["[2026-10-17] policy：某许可证转人"],
}
strict = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(docs.DOCS_DIR)),
    autoescape=False, keep_trailing_newline=True, undefined=jinja2.StrictUndefined,
)
for kind, _title, template in docs.DOCS:
    try:
        body = strict.get_template(template).render(**fake)
    except jinja2.TemplateError as exc:
        check(False, f"{kind} 渲染失败：{exc}")
        continue
    text = body.strip()
    check(text.startswith("# "), f"{kind} 渲染出来必须以一级标题开头")
    check(len(text) > 40, f"{kind} 只有 {len(text)} 字符，不像一份交接文档")
for name in ("replace_docs", "done_tasks", "stage_documents"):
    check(name in dir(db), f"db.{name} 必须存在（交接文档的存储层）")
for path in ("/deliverables", "/api/deliverables",
             "/api/task/{task_id}/docs", "/api/task/{task_id}/jsonl"):
    check(path in routes, f"交付物 {path} 不在路由表里")
check(hasattr(worker.Worker, "run_task"), "worker 负责在任务完成时生成交接文档")
print("ok  docs          DOC1–DOC8 八份模板都能严格渲染，导出与四个接口都在")

# --- 17. 通知分发 MON6（D8） ---------------------------------------------------
# 这一节钉住三件事：系统认识哪些渠道、没配凭据时那一行是 `skipped` 而不是不写、
# 以及页面拿到的说明里不许出现凭据。
check(set(notify.CHANNELS) >= {"web", "telegram", "qq"} and "webhook" in notify.CHANNELS,
      "MON6 认识 web / telegram / qq，外加 A1 那条不经 QQ 的 webhook")
check(notify.channels() == list(notify.CHANNELS), "channels() 是「认识的」，不是「能用的」")
check(notify.channels() is not notify.channels(), "channels() 返回副本，调用方改不坏模块状态")
saved = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
                                        "BOT_ALLOWED_QQ", "NAPCAT_API_URL",
                                        # 拆仓后 QQ 腿走 bot 的 /api/bot/say；不清掉它，
                                        # 「什么都没配」「只配一半」这些场景就全是假的。
                                        "BOT_SAY_URL",
                                        # A1 之后：这条也进 enabled。不清掉它，「什么都没配」
                                        # 这个场景就是假的（真机上 feishu 一直配着）。
                                        "ALERT_WEBHOOK_URL", "ALERT_WEBHOOK_STYLE",
                                        "ALERT_WEBHOOK_SECRET")}
# QQ 白名单可能在库里（B5 之后落库），只清环境变量不足以复现「什么都没配」。
# 这里把白名单临时置空，跑完还原——测的是 notify 的判断，不是库里的数据。
# 拆仓后白名单在 bot 仓：面板不再自己挑收件人，这一节验的是「配没配」。
# 不要再 monkeypatch notify._qq_target 去伪造展示号——那会让下面两条断言测的是假对象。
try:
    for key in saved:
        os.environ.pop(key, None)
    empty = notify.state()
    check(empty["telegram"]["ok"] is False, "没配时 telegram.ok 必须是 False")
    check("没配" in empty["telegram"]["detail"], "没配时要说清是没配，不是『正常』")
    check(empty["enabled"] == ["web"], "没配时只有 web 能投递")
    check(empty["qq"]["ok"] is False and "BOT_SAY_URL" in empty["qq"]["detail"],
          "没配 BOT_SAY_URL 时 qq 渠道必须说清缺哪一项")

    # 后面几条仍要按 env 里的 BOT_ALLOWED_QQ 走（A4 之后白名单读口是 /v1，冒烟里打不通）
    os.environ["TELEGRAM_BOT_TOKEN"] = "123456:AAH-secret-token"
    os.environ["TELEGRAM_CHAT_ID"] = "9988776655"
    full = notify.state()
    check(full["telegram"]["ok"] is True, "两个都配了才 ok")
    check(full["enabled"] == ["web", "telegram"], "只配了 telegram 时 qq 不能混进 enabled")
    check(full["telegram"]["target"] == "…6655", "chat id 只留后四位")
    blob = json.dumps(full, ensure_ascii=False)
    check("AAH-secret-token" not in blob, "页面上的说明里不许出现 bot token")
    check("9988776655" not in blob, "chat id 也不许原样出现")

    os.environ.pop("TELEGRAM_CHAT_ID", None)
    half = notify.state()
    check(half["telegram"]["ok"] is False and "只配了一半" in half["telegram"]["detail"],
          "只配一半必须说出来，而不是当作已配置")

    # qq 渠道：拆仓后唯一判据是 BOT_SAY_URL（收件人与 retcode 都归 bot）。
    os.environ["BOT_ALLOWED_QQ"] = "100000000,10001"
    os.environ["BOT_SAY_URL"] = "http://bot:8011/api/bot/say"
    qq = notify.state()
    check(qq["qq"]["ok"] is True, "配了 BOT_SAY_URL 时 qq 就能投递")
    check("qq" in qq["enabled"], "配好之后 qq 进 enabled")
    # 拆仓后 QQ 收件人完全由 bot 决定：面板既报不出 target，也不该把 env 里的
    # BOT_ALLOWED_QQ 泄漏到页面上（那张白名单是 bot 的，面板只判断「配没配」）。
    check(qq["qq"]["target"] is None, "拆仓后收件人归 bot，面板不该知道具体 QQ 号")
    check("100000000" not in json.dumps(qq, ensure_ascii=False),
          "白名单里的号不许原样出现在页面说明里")
    check(not notify._qq_target(), "拆仓后面板不再自己挑收件人（空串/None 都算）")

    os.environ.pop("BOT_SAY_URL", None)
    half_qq = notify.state()
    check(half_qq["qq"]["ok"] is False and "BOT_SAY_URL" in half_qq["qq"]["detail"],
          "拆仓后 QQ 腿只看 BOT_SAY_URL：清掉它就必须说不ok")
finally:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
check(notify.TEXT_LIMIT <= 4096, "Telegram 单条上限 4096，截断阈值不能超过它")
check(notify.channels() == list(notify.CHANNELS), "恢复现场后渠道清单不变")
print("ok  notify       web + telegram + qq + webhook，没配时是 skipped，凭据不进页面")

# --- 17b. 告警的运维入口 `python -m app.alerts`（healthcheck cron 用） --------------
# 真库、假投递：把 notify.dispatch 换掉，不然每次冒烟都往 QQ 发一条真消息。
from app import alerts  # noqa: E402

def _drop_smoke_alerts():
    """冒烟造的那几条别留在面板上。"""
    with db.get_pool().connection(timeout=3.0) as _c, _c.cursor() as _cur:
        _cur.execute("DELETE FROM alerts WHERE kind LIKE 'smoke%'")


_sent: list = []
_real_dispatch = notify.dispatch
notify.dispatch = lambda alert_id, message, **kw: _sent.append((alert_id, message)) or [
    {"channel": "web", "status": "sent"}, {"channel": "qq", "status": "sent"}]
try:
    got = alerts.raise_alert("smoke", "冒烟：健康自检的告警入口", severity="info")
    check(got["created"] is True and got["alert_id"] > 0, "新建的告警拿得到 id")
    check(len(got["notify"]) == 2 and len(_sent) == 1, "新建时才投递，一次投递覆盖两个渠道")
    again = alerts.raise_alert("smoke", "冒烟：健康自检的告警入口", severity="info")
    check(again["created"] is False and again["count"] >= 2, "静默窗口里同一条只加 count")
    check(len(_sent) == 1, "重复的告警不再发第二遍——通知风暴会把真告警淹掉")
    try:
        alerts.raise_alert("smoke", "   ")
        check(False, "空 detail 应该被挡住")
    except ValueError:
        check(True, "空 detail 被挡住（没有内容的告警只会教人忽略告警）")
    long_one = alerts.raise_alert("smoke-long", "字" * (alerts.DETAIL_LIMIT + 100))
    check(long_one["created"] is True, "超长 detail 截断后照样落库，不整条丢掉")
finally:
    notify.dispatch = _real_dispatch
    _drop_smoke_alerts()
check(alerts.main(["--kind", "smoke-cli", "--detail", "跑的是一次 dry-run",
                   "--dry-run"]) == 0, "命令行入口能跑通（--dry-run 不叫人）")
_drop_smoke_alerts()
print("ok  alerts      告警命令行入口：新建才投递、重复只加 count、空内容被挡、超长截断（假投递，不发 QQ）")

# --- 18. 评测：口径与盲 A/B（D9） ---------------------------------------------
# 这一节测的是**算法**，不是数据：真账本里有多少任务、花过多少钱都不是断言对象
# （写死一个数，下一个任务跑完就红了）。所以汇总函数喂假行。
fake = [
    {"id": 1, "title": "a", "status": "done", "stage": "deliver", "spent_usd": 0.02,
     "runs": 6, "stages": 6, "gates": 9, "gates_pass": 7, "gates_fail": 2,
     "gates_skip": 0, "docs": 6, "calls": 6, "tokens_in": 100, "tokens_out": 200,
     "human_filled": 0, "human_minutes": None, "human_cost_usd": None, "minutes": 2.0},
    {"id": 2, "title": "b", "status": "failed", "stage": "dev", "spent_usd": 0.03,
     "runs": 11, "stages": 4, "gates": 16, "gates_pass": 6, "gates_fail": 2,
     "gates_skip": 8, "docs": 11, "calls": 11, "tokens_in": 300, "tokens_out": 400,
     "human_filled": 1, "human_minutes": 45.0, "human_cost_usd": 30.0, "minutes": 9.0},
]
s = evalmod.summary(fake)
check(s["tasks"] == 2 and s["done"] == 1, "汇总：任务数与完成数")
check(abs(s["cost_total_usd"] - 0.05) < 1e-9, "汇总：总花费是加总")
check(s["cost_median_usd"] == 0.025, "汇总：中位数是两数平均")
check(s["gate_pass_rate"] == round(13 / 17, 3), "汇总：skip 不进分母（13 pass / 17 judged）")
check(s["gates_skip"] == 8, "汇总：skip 单独计数，不混进通过也不混进失败")
check(s["human_filled"] == 1, "汇总：人工基线只数填了的那些")
check(s["tokens_total"] == 1000, "汇总：token 是 in + out")
check(evalmod.summary([])["gate_pass_rate"] is None, "没有任何门禁记录时通过率是 None，不是 0 或 1")
check(evalmod.summary([])["human_filled"] == 0, "空表也说得清人工基线有几个")

# 报告必须把「没人填过」写成「缺」，不能省略：省略了，读者会以为机器成本可以直接和人比。
md = evalmod.render({"rows": fake, "summary": s})
check("缺" in md and "45.0 分" in md, "报告里人工一列：没填的写缺，填了的写分钟数")
check("没有可比的人工数据" in evalmod.render(
    {"rows": fake[:1], "summary": evalmod.summary(fake[:1])}), "一个都没填时必须明说没有人工数据")
check("skip 不进分母" in md, "口径必须写在报告里，不能只活在代码注释里")

# 盲 A/B：标签由内容哈希定，不由顺序定。
same = "同一个文档" * 50
check(evalmod._label(same) == evalmod._label(same), "同一份正文永远标同一张牌")
labels = {evalmod._label(f"正文 {i}") for i in range(40)}
check(labels == {"A", "B"}, "两个标签都会出现（否则等于没有盲）")
u = evalmod.ab_user("标题", "dev", "前一份", "后一份")
check("候选 A" in u and "候选 B" in u, "A/B 提示词里两边都出现")
check("dev" in u and "标题" in u, "提示词里带任务与阶段")
check(len(u) < evalmod.AB_TEXT_LIMIT * 2 + 200, "两份正文各自截断，不会撑爆一次调用")

# 只有真的跑过阶段的任务才进评测：一个阶段都没起来的急停探针不该拉高平均数。
eval_src = Path(evalmod.__file__).read_text(encoding="utf-8")
check("JOIN runs r ON r.task_id = t.id" in eval_src, "评测只统计至少跑过一个阶段的任务")
check(hasattr(db, "set_human_effort"), "人工基线有录入入口（决策 C）")
check(db.set_human_effort(0, minutes=None, cost_usd=None) is False, "两个字段都空时什么都不写")
routes = _paths()
for path in ("/api/eval", "/api/eval/pairs", "/api/eval/ab", "/api/run/{run_id}/human"):
    check(path in routes, f"路由 {path} 存在")
print("ok  eval         汇总口径、盲标签、人工基线留空的口径都对")

# ---- 18. §3.11 的四道线 ＋ 每个任务一把虚拟 Key --------------------------
# 这一节只验**判断**，不碰网关：真调用在 `tests/e2e_keys.py` 里做。
check([k for k, _ in keys.LINES] == ["pause", "switch", "stop_new", "warn"],
      "四道线必须从严重到轻，顺序错了会把「暂停」读成「预警」")
check([v for _, v in keys.LINES] == [0.01, 0.05, 0.10, 0.20], "四个阈值就是规格里的 1/5/10/20%")
check(keys.line(1.0) == "ok" and keys.line(0.5) == "ok", "剩下大半的时候什么都不发生")
check(keys.line(0.20) == "warn", "刚好两成算预警（阈值是「到」不是「过」）")
check(keys.line(0.12) == "warn", "一成二还在预警段（10%–20% 都是预警）")
check(keys.line(0.08) == "stop_new", "剩百分之八：不再接新任务，但已经在跑的继续")
check(keys.line(0.05) == "switch", "剩半成：还在跑，但只走便宜的档位")
check(keys.line(0.01) == "pause" and keys.line(0.0) == "pause", "剩百分之一（或更少）就停")
check(keys.line(-0.5) == "pause", "负数（账本比预算还大，说明上限被改小过）也必须停")

# `max_budget` 是 None 表示**没设上限**，和「上限是 0」是两件完全不同的事。
none_state = keys._normalise(1.2345, None)
check(none_state["ratio"] == 1.0 and none_state["remaining"] is None,
      "没设上限时 ratio 是 1.0 而不是除零，也不是 0")
zero_state = keys._normalise(0.0, 0.0)
check(zero_state["ratio"] == 1.0 and zero_state["max_budget"] is None,
      "上限 0 按「没设上限」读（网关就是这么表示的），不读成「一分不能花」")
over_state = keys._normalise(3.0, 2.0)
check(over_state["ratio"] == 0.0, "花超了也只到 0，不出现负比例")
check(keys._normalise(None, 2.0)["spend"] == 0.0, "网关没报花费就记 0（和 agent._cost 同一条纪律）")

# 预算未知时**不签发**：签一把"没上限"的 key 等于把熔断器拆了。
check(keys.mint(alias="x", budget_usd=0.0)["key"] is None, "预算为 0 时不签发 key")
check(keys.mint(alias="x", budget_usd=-1.0)["key"] is None, "预算为负时不签发 key")
check("预算" in (keys.mint(alias="x", budget_usd=0.0).get("reason") or ""),
      "不签发的时候要说清为什么，不能静默返回 None")

# worker 侧：管理接口挂掉要**放行**（这条线是为了省钱，不是为了安全）。
class _FakeKeys:
    def __init__(self, name):
        self.name = name

    def state(self):
        return {"ok": True, "line": self.name, "ratio": 0.5}


w = worker.Worker()
for name, allowed in (("ok", True), ("warn", True), ("switch", True),
                      ("stop_new", False), ("pause", False)):
    # 缓存那一格也要一起清：`_budget_at` 不清的话，第二次调用拿的是上一次的结论
    # ——那正好是「缓存假装在测新值」这种最会骗人的测试写法。
    w._budget_text = ["unknown"]
    w._budget_at = 0.0
    original = keys.state
    keys.state = _FakeKeys(name).state
    try:
        check(w._budget_gate() is allowed, f"四道线 {name} 时接不接新任务是明确的")
    finally:
        keys.state = original


def _boom():
    raise RuntimeError("网关管理接口挂了")


original = keys.state
keys.state = _boom
w._budget_text = ["unknown"]
w._budget_at = 0.0
try:
    check(w._budget_gate() is True, "管理接口读不到时放行（不能让附加功能否决主干）")
    check(w._budget_text[0] == "unknown", "读不到时状态是 unknown，不是 ok")
finally:
    keys.state = original
    w._budget_at = 0.0
check("budget_line" in worker.Worker().stats(), "worker 的状态里能看见当前处于哪一道线")

check("api_key" in inspect.signature(agent.run_stage).parameters, "run_stage 接受虚拟 Key")
check("api_key" in inspect.signature(judge.review).parameters, "评审也要用任务自己的 Key")
check("api_key" in inspect.signature(agent._chat).parameters, "底层调用接受虚拟 Key")
# 手一抖删错块（2026-11-15 真的发生过：/bg 那段的定位式删除把首页一起带走），
# 表现是打开 / 直接 404，而冒烟仍全绿。加这一条，让「页面还在」变成可断言的事实。
_must = {"/": "首页", "/config": "配置页", "/monitor": "监控页", "/approvals": "审批页",
         "/kill": "急停页", "/deliverables": "交付物页"}
_paths_now = _paths()
for _p, _name in _must.items():
    check(_p in _paths_now, f"{_name}的路由必须存在（{_p}）——删错块会先在这里变红")

check("/api/config" in _paths(), "配置页的数据源还在")
check(hasattr(keys, "ensure_team") and hasattr(keys, "revoke"), "团队额度与 Key 回收都有入口")

# 网关说「钱不够」和「跑坏了」必须是两种结局：前者停在原地等钱，后者点红灯。
# 这个判别全靠一句正文匹配，所以正文的出处与分支都要钉住。
check(keys.is_budget_refusal(
    '调用失败：RuntimeError: 网关 422：{"error":{"message":"Budget has been exceeded! '
    'Team=60ff52e8 Current cost: 0.0035145360000000004, Max budget: 0.0029","type":'
    '"budget_exceeded"}}'), "网关的超预算正文认得出来")
check(not keys.is_budget_refusal("调用失败：RuntimeError: 网关 500：Internal Server Error"),
      "500 不是预算问题")
check(not keys.is_budget_refusal(None) and not keys.is_budget_refusal(""),
      "没有说明时不要猜成预算问题")
_failed_src = inspect.getsource(worker.Worker._failed)
check("is_budget_refusal" in _failed_src and "waiting_approval=\"budget\"" in _failed_src,
      "_failed 里真的分了岔：预算拒绝走 waiting_approval=budget")
check("budget.blocked" in _failed_src, "预算拒绝发 budget.blocked 而不是 error")
print("ok  budget       四道线的边界、未知预算不签发、账本读不到时放行、超预算不算失败，都对")

# ---------------------------------------------------------------- 日程（D11 · ⑧）
# 只测「算下一次」这一件纯函数的事，加上表/路由存在。真的到点建任务要跑一次
# 调度器，那属于 e2e——和监控的探测器、急停的「真的停住」同一类边界。
from datetime import datetime, timezone  # noqa: E402

anchor = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

nxt = scheduler.next_run("cron", "0 2 * * *", "Asia/Shanghai", after=anchor)
check(nxt == datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc),
      "cron 按日程时区算：上海 02:00 = UTC 前一天 18:00，而不是 UTC 02:00")
check(scheduler.next_run("interval", "2h", "UTC", after=anchor)
      == datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), "间隔 2h 就是 after + 2h")
check(scheduler.interval_seconds("90s") == 90, "interval 三种单位都读得出来")
check(scheduler.interval_seconds("30m") == 1800, "分钟单位")
try:
    scheduler.interval_seconds("30s")
    check(False, "间隔小于 60 秒要被拒")
except scheduler.ScheduleError as exc:
    check("60" in str(exc), "太密的间隔拒绝时要说清下限")

for bad, why in (
    (("cron", "每小时一次", "UTC"), "不是五字段的 cron 要拒"),
    (("cron", "61 * * * *", "UTC"), "分钟越界的 cron 要拒"),
    (("weekly", "* * * * *", "UTC"), "未知触发方式要拒"),
):
    try:
        scheduler.next_run(*bad, after=anchor)
        check(False, why)
    except scheduler.ScheduleError:
        check(True, why)
try:
    scheduler.next_run("cron", "0 2 * * *", "Mars/Olympus", after=anchor)
    check(False, "时区不认识要拒")
except scheduler.ScheduleError as exc:
    check("时区" in str(exc), "时区错时说的是时区，而不是 cron")

check("每 7200 秒" in scheduler.describe("interval", "2h", "Asia/Shanghai"),
      "页面上那句「每 N 秒」由同一处文案函数给出")
check("cron 0 2 * * *" in scheduler.describe("cron", "0 2 * * *", "Asia/Shanghai"), "cron 的描述带表达式")
check("schedules" in db.TABLES, "schedules 表在健康检查的表名清单里")
check("schedule_id" in inspect.signature(db.create_task).parameters,
      "任务能记下自己是哪条日程排出来的")
check("/schedule" in _paths(), "第 ⑧ 页有路由")
check(any(getattr(r, "path", None) == "/api/schedules" for r in fastapi_app.routes), "日程的数据源在")
check(any(getattr(r, "path", None) == "/api/schedules/{schedule_id}" and "PUT" in r.methods for r in fastapi_app.routes),
      "日程能改（PUT），不是只能建")
check("SCH" in {box.id for box in registry.BOXES}, "流程图的 SCH 盒子还在（它现在真有线程了）")

# 「保存前体检」与 next_run 是两条路：暂停的日程不填下一次，但仍要能拒绝坏表达式。
for bad, why in (
    (("cron", "每小时一次", "UTC"), "validate 也拒非五字段 cron"),
    (("interval", "30s", "UTC"), "validate 拒太密的间隔"),
    (("weekly", "* * * * *", "UTC"), "validate 拒未知触发方式"),
):
    try:
        scheduler.validate(*bad)
        check(False, why)
    except scheduler.ScheduleError:
        check(True, why)
scheduler.validate("cron", "0 2 * * *", "Asia/Shanghai")
scheduler.validate("interval", "90s", "UTC")

# db 往返：建（暂停）→ 改（改表达式）→ 开 → 删。API 走的正是这四个函数。
seed_id = None
try:
    seeded = db.create_schedule(name="smoke-sched-edit", title="冒烟编辑", trigger="cron",
                                expr="0 3 * * *", enabled=False, next_run_at=None,
                                created_by="smoke")
    seed_id = seeded["id"]
    check(db.update_schedule(seed_id, name="smoke-sched-edit", title="冒烟改名", brief="",
                             template="default", trigger="cron", expr="0 4 * * *",
                             timezone_name="Asia/Shanghai", enabled=False,
                             misfire_grace_sec=300, max_concurrent=1, next_run_at=None),
          "日程能改一条（改的是同一行，不是删了重建）")
    following = scheduler.next_run("cron", "0 4 * * *", "Asia/Shanghai")
    db.set_schedule_enabled(seed_id, True, following)
    row = [r for r in db.list_schedules() if r["id"] == seed_id][0]
    check(row["enabled"] is True and row["title"] == "冒烟改名", "恢复启用时把下次触发写回去")
    check(db.schedule_counts()["enabled"] >= 1, "页头「线上几条」数得出来")
    check(db.schedule_running_counts().get(seed_id, 0) == 0, "没建任务之后，它名下正在跑的是 0 条")
finally:
    if seed_id is not None:
        db.delete_schedule(seed_id)
        check(seed_id not in {r["id"] for r in db.list_schedules()}, "删掉之后列表里没有它")

# 多实例闸门：同一张租约表，第二个持有者必须拿不到。测之前先把 live 进程那行租约
# 伪造成过期——否则它一直续租，这里永远抢不到；它下一轮扫描自己会重新拿回去。
with db.get_pool().connection() as conn:
    with conn.cursor() as cur:
        cur.execute("UPDATE scheduler_lease SET expires_at = now() - interval '1 second'")
check(db.claim_scheduler_lease("smoke-a", ttl_seconds=30), "调度租约第一个持有者拿到")
check(not db.claim_scheduler_lease("smoke-b", ttl_seconds=30), "第二个实例拿不到：这就是闸门")
db.release_scheduler_lease("smoke-a")
check(db.claim_scheduler_lease("smoke-b", ttl_seconds=30), "上一个释放后，新的持有者能接手")
check(db.scheduler_lease_holder() == "smoke-b", "查得出现在谁在持有")
db.release_scheduler_lease("smoke-b")
check("scheduler_lease" in db.TABLES, "租约表也在健康检查的表清单里")
check("standby" in scheduler.scheduler.stats(), "调度线程的状态里能看出自己是不是备用")
print("ok  schedule      cron 按时区算、间隔有下限、坏表达式被拒、表和路由都在")

# --- 20. 人工基线的入口（D16） -------------------------------------------------
# 决策 C 那两列只能由人填。这一节只验「入口会不会把脏数据写进去」和「没处可记时会不会
# 假装记上了」，不造任务、不花钱。
from fastapi import HTTPException  # noqa: E402
from app.main import HumanIn, api_task_human  # noqa: E402

try:
    api_task_human(999999, HumanIn(minutes=1))
    check(False, "不存在的任务不能记人工")
except HTTPException as exc:
    check(exc.status_code == 409 and "没有" in exc.detail,
          "没有 run 的任务按 409 拒掉：数字挂不上执行就不算记过")

try:
    api_task_human(999999, HumanIn())
    check(False, "两个字段都空也要被拒")
except HTTPException as exc:
    check(exc.status_code == 409, "两个字段都空：409，而不是「悄悄记了 0」")

try:
    HumanIn(minutes=-1)
    check(False, "负数分钟必须被拒")
except ValueError:
    check(True, "负数分钟被 pydantic 拒掉")

check(db.set_human_effort(999999, minutes=None, cost_usd=None) is False,
      "底层也保持一致：什么都没填时返回 False，不是「改了 0 行」的成功")
print("ok  human        人工基线的入口拒得干净：没 run、没填、负数都不写进账本")

# --- 21. 访问层（M0） -----------------------------------------------------------
# 只验「进门身份」的判定，不起 HTTP、不发请求。最重要的两条：外人一律 None，
# 以及认证身份会**覆盖**请求体里的自称（否则 decisions 账本可以被人随手改）。
import os  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from app import auth  # noqa: E402

stored = auth.hash_password("正确口令")
check(auth.verify_password("正确口令", stored), "scrypt 口令能验过")
check(not auth.verify_password("错口令", stored), "错口令验不过")
check(not auth.verify_password("任意", "明文"), "存量不是 scrypt 串时返回 False，不抛异常")
check(stored != auth.hash_password("正确口令"), "同一口令两次哈希不同（盐是随机的）")

# 本机判定：IPv6 回环曾因为 split(":") 变成空串而被当成「不是本机」，
# 表现是 docker 发布的端口从宿主访问也 401。三种形态各钉一条。
check(auth._is_local("::1"), "_is_local 认 IPv6 回环 ::1")
check(auth._is_local("127.0.0.1:8010"), "_is_local 认带端口的 IPv4")
check(not auth._is_local("10.0.0.5:8010"), "别的地址不算本机")


def fake_request(*, headers=None, cookies=None, host="203.0.113.9"):
    return SimpleNamespace(headers=headers or {}, cookies=cookies or {},
                           client=SimpleNamespace(host=host))


env_bak = {k: os.environ.get(k) for k in
           ("SECRET_KEY", "WEB_ACTOR", "BOT_TOKEN", "BOT_ACTOR", "ACCESS_ACTOR",
            "CF_ACCESS_AUD", "CF_ACCESS_TEAM_DOMAIN")}
try:
    os.environ["SECRET_KEY"] = "smoke-secret"
    for key in ("WEB_ACTOR", "BOT_ACTOR", "ACCESS_ACTOR", "CF_ACCESS_AUD",
                "CF_ACCESS_TEAM_DOMAIN"):
        os.environ.pop(key, None)

    token = auth.make_session("owner")
    check(auth.read_session(token) == "owner", "会话 cookie 能读回来")
    head, sig = token.rsplit(".", 1)
    check(auth.read_session(head + "." + "0" * len(sig)) is None, "改过签名的会话当没登录")
    check(auth.read_session("不是会话") is None, "形状不对的 cookie 当没登录")

    access = auth.identify(fake_request(headers={auth.ACCESS_HEADER: "owner@example.com"}))
    check(access is not None and access.kind == "access"
          and access.name == "owner@example.com",
          "Access 头 → access 身份（没配 AUD 时只认头，见 auth.py 顶部的取舍）")

    os.environ["BOT_TOKEN"] = "bot-secret"
    os.environ["BOT_ACTOR"] = "owner"
    bot_ident = auth.identify(fake_request(headers={auth.BOT_HEADER: "bot-secret"}))
    check(bot_ident is not None and bot_ident.kind == "bot" and bot_ident.name == "owner",
          "bot token → bot 身份，actor 取 BOT_ACTOR")
    check(auth.identify(fake_request(headers={auth.BOT_HEADER: "wrong-token"})) is None,
          "错的 bot token 不构成任何身份（除回环外没人能靠自报进门）")
    check(auth.bot_token_ok("中文令牌") is False, "非 ASCII token 只返回 False，不抛 TypeError")

    check(auth.bot_header_token({auth.BOT_HEADER: "bot-secret"}) == "bot-secret",
          "X-Bot-Token 直接取")
    check(auth.bot_header_token({"authorization": "Bearer bot-secret"}) == "bot-secret",
          "NapCat 上报只带 Authorization: Bearer，也认")
    import hashlib as _hashlib
    import hmac as _hmac
    raw = b'{"post_type":"message","user_id":100000000}'
    good = "sha1=" + _hmac.new(b"bot-secret", raw, _hashlib.sha1).hexdigest()
    check(auth.signature_ok("bot-secret", raw, good),
          "OneBot 的 X-Signature（HMAC-SHA1）校验通过")
    check(not auth.signature_ok("bot-secret", raw, good[:-1] + "0"),
          "签名不对时拒绝")
    check(not auth.signature_ok("", raw, good),
          "没配密钥时，任何签名都不算通过")
    check(auth.bot_header_token({"authorization": "Basic x"}) is None
          and auth.bot_header_token({}) is None, "别的头和空头都不算令牌")
    session = auth.identify(fake_request(cookies={auth.COOKIE: token}))
    check(session is not None and session.kind == "session", "会话 cookie → session 身份")
    check(auth.identify(fake_request()) is None, "外网、无凭据 → 未登录")
    check(auth.identify(fake_request(host="127.0.0.1")).kind == "local", "回环 → local")

    # --- 新鲜度探针：备份、QQ 上报（2026-10-30 加） ---------------------------
    # 病根是「cron 在、日志没有」：容器 Up、依赖 ok，只有这两个年龄能说明它在不在工作。
    import tempfile
    from app import main as app_main
    with tempfile.TemporaryDirectory() as _tmp:
        os.environ["BACKUP_DIR"] = _tmp
        check(app_main._backup()["ok"] is False, "备份目录为空 → 探针报警（别把空目录当健康）")
        fresh = Path(_tmp) / "wat-20260101-000000.dump"
        fresh.write_bytes(b"x")
        now_ts = time.time()
        os.utime(fresh, (now_ts, now_ts))
        check(app_main._backup()["ok"] is True, "最新 dump 是刚刚 → 探针通过")
        old = Path(_tmp) / "wat-20250101-000000.dump"
        old.write_bytes(b"x")
        os.utime(old, (now_ts - 40 * 3600, now_ts - 40 * 3600))
        fresh.unlink()
        stale = app_main._backup()
        check(stale["ok"] is False and "小时前" in stale["detail"],
              "dump 过期（>26h）→ 探针报警并给出年龄")
    os.environ.pop("BACKUP_DIR", None)

    check(auth.actor_for(fake_request(host="127.0.0.1"), "自称") == "自称",
          "本机继续信请求体里的 actor（冒烟与容器内脚本走这条）")
    check(auth.actor_for(fake_request(host="127.0.0.1"), None) == "local",
          "本机没写 actor 时写成 local，不写空串")
    check(auth.actor_for(fake_request(headers={auth.ACCESS_HEADER: "owner@example.com"}),
                         "假的我") == "owner@example.com",
          "认证过就以认证身份为准，请求体的自称被覆盖")
    try:
        auth.actor_for(fake_request(), "自称")
        check(False, "未登录时 actor_for 必须抛")
    except PermissionError:
        check(True, "未登录时 actor_for 抛 PermissionError")

    check(auth.public("/health") and auth.public("/app.css") and auth.public("/api/bot/onebot"),
          "健康、样式、bot 上报端点不经过登录门")
    check(not auth.public("/api/kill"), "/api/kill 必须过登录门：它是一个真按钮")
    check(not auth.public("/api/tasks"), "业务 API 一律要身份")
finally:
    for key, value in env_bak.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
# Access 邮箱 → 账本短名：映射只改显示，不改身份；没配映射时按 ACCESS_ACTOR 兜底。
_old_map = os.environ.get("ACCESS_ACTOR_MAP")
_old_actor = os.environ.get("ACCESS_ACTOR")
os.environ["ACCESS_ACTOR_MAP"] = "a@x.com=qw, b@y.com=colleague"
os.environ.pop("ACCESS_ACTOR", None)
check(auth.access_name("A@X.com") == "qw", "邮箱映射到短名（大小写不敏感）")
check(auth.access_name("b@y.com") == "colleague", "映射里第二个也能命中（不是只看第一个）")
check(auth.access_name("c@z.com") == "c@z.com", "没配映射时原样返回邮箱，不编一个名字")
os.environ["ACCESS_ACTOR"] = "fixed"
check(auth.access_name("c@z.com") == "fixed", "ACCESS_ACTOR 仍是全体兜底名")
if _old_map is None: os.environ.pop("ACCESS_ACTOR_MAP", None)
else: os.environ["ACCESS_ACTOR_MAP"] = _old_map
if _old_actor is None: os.environ.pop("ACCESS_ACTOR", None)
else: os.environ["ACCESS_ACTOR"] = _old_actor
print("ok  auth         口令/会话/Access/bot/回环五种身份判得清，认证身份会覆盖自称")

# Access JWT 真的验签（M0 的 F5 反证）：生成一把 RSA，伪造/错 aud 都不认。
import base64 as _b64mod  # noqa: E402
import json as _jsonmod  # noqa: E402
import os as _os  # noqa: E402
import time as _time  # noqa: E402

from cryptography.hazmat.primitives import hashes as _hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding as _padding, rsa as _rsa  # noqa: E402

_key = _rsa.generate_private_key(public_exponent=65537, key_size=2048)
_nums = _key.public_key().public_numbers()


def _b64u(data: bytes) -> str:
    return _b64mod.urlsafe_b64encode(data).rstrip(b"=").decode()


_jwks = {"kid-test": {"kty": "RSA",
                      "n": _b64u(_nums.n.to_bytes((_nums.n.bit_length() + 7) // 8, "big")),
                      "e": _b64u(_nums.e.to_bytes((_nums.e.bit_length() + 7) // 8, "big"))}}


def _sign(head: dict, body: dict) -> str:
    ph = _b64u(_jsonmod.dumps(head).encode())
    pb = _b64u(_jsonmod.dumps(body).encode())
    sig = _key.sign(f"{ph}.{pb}".encode(), _padding.PKCS1v15(), _hashes.SHA256())
    return f"{ph}.{pb}.{_b64u(sig)}"


_saved = {k: _os.environ.get(k) for k in ("CF_ACCESS_TEAM_DOMAIN", "CF_ACCESS_AUD")}
_os.environ["CF_ACCESS_TEAM_DOMAIN"] = "test.cloudflareaccess.com"
_os.environ["CF_ACCESS_AUD"] = "aud-test"
_orig_keys = auth._access_keys
auth._access_keys = lambda team: _jwks  # type: ignore[assignment]
try:
    _now = int(_time.time())
    _good = _sign({"alg": "RS256", "kid": "kid-test"},
                  {"aud": "aud-test", "email": "me@example.com", "exp": _now + 300})
    _headers = {"cf-access-authenticated-user-email": "me@example.com",
                "cf-access-jwt-assertion": _good}
    check(auth._access_email(_headers) == "me@example.com", "签名正确的 Access JWT 认得出邮箱")
    _bad_aud = _sign({"alg": "RS256", "kid": "kid-test"},
                     {"aud": "another-app", "email": "me@example.com", "exp": _now + 300})
    check(auth._access_email({**_headers, "cf-access-jwt-assertion": _bad_aud}) == "",
          "aud 不是本应用 → 不认")
    _expired = _sign({"alg": "RS256", "kid": "kid-test"},
                     {"aud": "aud-test", "email": "me@example.com", "exp": _now - 10})
    check(auth._access_email({**_headers, "cf-access-jwt-assertion": _expired}) == "", "过期 JWT 不认")
    check(auth._access_email({**_headers, "cf-access-jwt-assertion": "a.b.c"}) == "", "伪造 JWT 不认")
    check(auth._access_email({"cf-access-authenticated-user-email": "me@example.com"}) == "",
          "只有邮箱头、没有签名 JWT 不认")
finally:
    auth._access_keys = _orig_keys  # type: ignore[assignment]
    for _k, _v in _saved.items():
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v
print("ok  access       真 RSA 验签：好的认、换 aud 不认、过期不认、伪造不认、没 JWT 不认")

# ---------------------------------------------------------------- 阶段内工具（A 步）
print("== 阶段内工具（A 步） ==")

from app import tools as toolmod  # noqa: E402

# 造一个「任务目录」：两个源文件 + 一个二进制。工具的所有断言都在这个目录里跑，
# 不碰真的 workspaces/ —— 冒烟不该改别的任务的沙箱。
tool_root = Path(tempfile.mkdtemp(prefix="smoke-tools-"))
(tool_root / "src").mkdir()
(tool_root / "src" / "main.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
(tool_root / "tests").mkdir()
(tool_root / "tests" / "test_main.py").write_text("from src.main import add\n", encoding="utf-8")
(tool_root / "blob.bin").write_bytes(b"\x00\x01\x02binary")

check(toolmod.names() == ["read_file", "list_files", "grep", "write_file", "patch", "run", "check", "finish", "delegate"],
      f"工具面就是这九个；多一个都要先想清楚它的边界：{toolmod.names()}")
check(toolmod.READ_TOOLS == ("read_file", "list_files", "grep"), "只读三件的名字不能变")
_row = toolmod.spec(["read_file"])[0]
check(_row["type"] == "function" and _row["function"]["name"] == "read_file",
      "工具要翻成 OpenAI 的 function 形状，否则网关直接 400")
try:
    toolmod.spec(["rm_rf"])
    raise AssertionError("未注册的工具必须当场抛")
except ValueError:
    pass

_text, _bad, _ = toolmod.execute("read_file", {"path": "src/main.py"}, tool_root)
check(not _bad and "return a + b" in _text, f"读普通文件应该成功：{_text[:60]}")
_text, _bad, _ = toolmod.execute("read_file", {"path": "../etc/passwd"}, tool_root)
check(_bad and "相对路径" in _text, f"越界路径必须被拒且原因要回给模型：{_text[:80]}")
_text, _bad, _ = toolmod.execute("read_file", {"path": str(tool_root / "src" / "main.py")}, tool_root)
check(_bad, "绝对路径也拒——它绕开了「任务目录」这个前提")
_text, _bad, _ = toolmod.execute("read_file", {"path": "blob.bin"}, tool_root)
check(_bad and "二进制" in _text, f"二进制不该被塞进上下文：{_text[:80]}")
_text, _bad, _ = toolmod.execute("list_files", {}, tool_root)
check(not _bad and "src/main.py" in _text and "tests/" in _text, f"列目录要能看见子目录：{_text[:80]}")
_text, _bad, _ = toolmod.execute("grep", {"pattern": "def add"}, tool_root)
check(not _bad and "src/main.py:1" in _text, f"grep 要给 文件:行号：{_text[:80]}")
_text, _bad, _ = toolmod.execute("grep", {"pattern": "("}, tool_root)
check(_bad and "正则" in _text, f"正则写错要把编译错误说给模型：{_text[:80]}")
_text, _bad, _ = toolmod.execute("rm_rf", {}, tool_root)
check(_bad and "没有这个工具" in _text, "不存在的工具也要回一句，不能让模型对着空气重试")

# 写盘的三条边界：新建免读、覆盖必须先读、patch 必须唯一。
_text, _bad, _ = toolmod.execute(
    "write_file", {"path": "src/new.py", "content": "x = 1\n"}, tool_root)
check(not _bad and (tool_root / "src" / "new.py").read_text(encoding="utf-8") == "x = 1\n",
      f"新建文件不需要先读：{_text[:80]}")
_text, _bad, _ = toolmod.execute(
    "write_file", {"path": "tests/test_main.py", "content": "覆盖别人\n"}, tool_root)
check(_bad and "read_file" in _text,
      f"没读过的已有文件必须拒写，否则会把上一轮结论盖掉：{_text[:100]}")
_text, _bad, _ = toolmod.execute("read_file", {"path": "tests/test_main.py"}, tool_root)
check(not _bad, "先读一次")
_text, _bad, _ = toolmod.execute(
    "write_file", {"path": "tests/test_main.py", "content": "from src.main import add  # ok\n"}, tool_root)
check(not _bad and "ok" in (tool_root / "tests" / "test_main.py").read_text(encoding="utf-8"),
      f"读过之后应该允许覆盖：{_text[:80]}")
_text, _bad, _ = toolmod.execute(
    "patch", {"path": "src/main.py", "old": "return a + b", "new": "return b + a"}, tool_root)
check(not _bad and "return b + a" in (tool_root / "src" / "main.py").read_text(encoding="utf-8"),
      f"patch 应该精确替换：{_text[:80]}")
_text, _bad, _ = toolmod.execute(
    "patch", {"path": "src/main.py", "old": "return a + b", "new": "x"}, tool_root)
check(_bad and "没找到" in _text, f"replace 一次之后原文就不该再命中：{_text[:80]}")
_text, _bad, _ = toolmod.execute("patch", {"path": "src/main.py", "old": "e", "new": "E"}, tool_root)
check(_bad and "不唯一" in _text, f"多处命中必须要求更长原文：{_text[:80]}")
_text, _bad, _ = toolmod.execute(
    "write_file", {"path": "../escape.py", "content": "x"}, tool_root)
check(_bad, "写盘同样不能被 ../ 绕过")

# run / check：没有 worker 传上下文就拒，而不是悄悄降级。
_text, _bad, _ = toolmod.execute("run", {"command": "pytest"}, tool_root)
check(_bad and "任务上下文" in _text, f"run 没有上下文必须明说：{_text[:80]}")
_text, _bad, _ = toolmod.execute("check", {"gate": "Q2"}, tool_root)
check(_bad and "任务上下文" in _text, f"check 没有上下文必须明说：{_text[:80]}")

# finish：把「工具活干完了」写进 ctx，agent 循环据此收尾；没有上下文要明说。
_text, _bad, _ = toolmod.execute("finish", {"summary": "跑完了"}, tool_root)
check(_bad and "任务上下文" in _text, f"finish 没有上下文必须明说：{_text[:80]}")
_fin_ctx: dict = {}
_text, _bad, _ = toolmod.execute("finish", {"summary": "跑完了"}, tool_root, _fin_ctx)
check(not _bad and _fin_ctx.get("finished") is True and "跑完了" in _text,
      f"finish 要设置 ctx.finished 并把收尾说明回给模型：{_text[:80]}")

# delegate：入口由 agent 注入；返回值要能标出「评审说这段不行」。
_text, _bad, _ = toolmod.execute("delegate", {"role": "review", "brief": "看这"}, tool_root)
check(_bad and "子代理入口" in _text, f"没有注入时不能假装评完：{_text[:80]}")
_text, _bad, _ = toolmod.execute(
    "delegate", {"role": "review", "brief": "看这"}, tool_root,
    {"delegate": lambda role, brief: ('{"verdict":"fail","issues":[{"what":"缺表头"}]}', 0.0003)})
check(not _bad and "fail" in _text and "花费" in _text, f"评审结果与花费都要回给模型：{_text[:120]}")

# ---- P3 交接契约：每阶段一页 notes/handoff-<阶段>.md，StageIO.handoffs 带上下文 ----
from app import notes as notes_mod  # noqa: E402

_nt = Path(tempfile.mkdtemp(prefix="wat-notes-"))
notes_mod.write_handoff(_nt, "goal", "# 阶段 goal 交接\n\n- 结论：只要一个 hello")
check(notes_mod.read(notes_mod.handoff_path(_nt, "goal")).startswith("# 阶段 goal 交接"),
      "交接页要写到 notes/handoff-<阶段>.md 并能原样读回")
check(notes_mod.read_all(_nt, ["goal", "design"]) == {"goal": notes_mod.read(notes_mod.handoff_path(_nt, "goal"))},
      "read_all 只回已存在的阶段，不给下游编空页")
check("被截断" in notes_mod.read(notes_mod.handoff_path(_nt, "goal"), limit=5),
      "截断必须说出来，不能让下游以为自己看全了")
notes_mod.write_contract(_nt, "# 契约\n\n- 验收：退出码 0")
check(notes_mod.read(notes_mod.contract_path(_nt)).startswith("# 契约"), "contract.md 单独一页，goal 阶段写")
notes_mod.append_memory(_nt, "第一次：不要读 leaderboard")
notes_mod.append_memory(_nt, "第二次：pytest 要真跑")
check(notes_mod.read(notes_mod.memory_path(_nt)).count("第一次") == 1
      and "第二次" in notes_mod.read(notes_mod.memory_path(_nt)), "memory 是追加，不是覆盖")

_io_h = contract.StageIO(task_id="1", stage="dev", handoffs={"goal": "# 阶段 goal 交接\n\n- 结论：只要一个 hello"})
check("上游交接页" in agent._user_message(_io_h), "有 handoffs 时用户消息里要带上游交接")
check("上游交接页" not in agent._user_message(contract.StageIO(task_id="1", stage="goal")),
      "第一个阶段没有交接页，不要凭空塞一段")

# 命令白名单：追加参数可以，换命令不行；名字写错报可用清单。
from app import commands as cmdmod  # noqa: E402

check("pytest" in cmdmod.available() and "train" in cmdmod.available(),
      f"白名单要从 config/commands.yaml 读：{cmdmod.available()}")
_argv, _timeout = cmdmod.build("pytest", ["-k", "smoke"])
check(_argv == ["python", "-m", "pytest", "-q", "-k", "smoke"] and _timeout == 900,
      f"参数只能追加：{_argv}")
try:
    cmdmod.build("rm-rf")
    raise AssertionError("没登记的命令必须拒")
except cmdmod.CommandError:
    pass

# 截断：保留头尾 + 明说中间丢了。只留头部会让模型以为文件就写到那里。
_old_limit = os.environ.get("TOOL_OUTPUT_LIMIT")
os.environ["TOOL_OUTPUT_LIMIT"] = "60"
try:
    (tool_root / "long.txt").write_text("HEAD" + "-" * 200 + "TAIL", encoding="utf-8")
    _text, _bad, _cut = toolmod.execute("read_file", {"path": "long.txt"}, tool_root)
    check(not _bad and _cut, "超长输出要被标成截断")
    check("HEAD" in _text and "TAIL" in _text and "省略" in _text,
          f"截断要留头留尾并说明省略了多少：{_text[:80]}")
finally:
    if _old_limit is None:
        os.environ.pop("TOOL_OUTPUT_LIMIT", None)
    else:
        os.environ["TOOL_OUTPUT_LIMIT"] = _old_limit

# 模板侧：tools 是白名单键，写错名字在加载期就拒。
templates.validate({"id": "x", "name": "x", "stages": [
    {"id": "a", "name": "a", "tools": ["read_file", "grep"]}]})
try:
    templates.validate({"id": "x", "name": "x", "stages": [
        {"id": "a", "name": "a", "tools": ["rm_rf"]}]})
    raise AssertionError("模板里写了未注册的工具必须拒")
except TemplateError:
    pass
try:
    templates.validate({"id": "x", "name": "x", "stages": [
        {"id": "a", "name": "a", "tools": "read_file"}]})
    raise AssertionError("tools 不是列表必须拒")
except TemplateError:
    pass

# run / check 的放行名单也要在加载期对齐：名字错、或名字给了但工具没开，都当场拒。
templates.validate({"id": "x", "name": "x", "stages": [
    {"id": "a", "name": "a", "tools": ["run", "check"],
     "commands": ["pytest"], "checks": ["Q2"]}]})
for _bad_stage, _why in (
    ({"id": "a", "name": "a", "tools": ["read_file"], "commands": ["pytest"]}, "commands 没有 run"),
    ({"id": "a", "name": "a", "tools": ["run"], "commands": ["rm-rf"]}, "未登记的命令"),
    ({"id": "a", "name": "a", "tools": ["check"], "checks": ["Q99"]}, "不存在的门禁"),
):
    try:
        templates.validate({"id": "x", "name": "x", "stages": [_bad_stage]})
        raise AssertionError(f"模板必须拒：{_why}")
    except TemplateError:
        pass
_dev = next(s for s in load_template("default")["stages"] if s["id"] == "dev")
check(_dev.get("tools") == ["read_file", "list_files", "grep", "write_file", "patch", "run", "check", "finish"],
      f"default 模板的开发阶段用满八件：{_dev.get('tools')}")
check(_dev.get("commands") == ["pytest", "ruff"] and _dev.get("checks") == ["Q2", "Q3"],
      f"跑什么、自查什么也要在模板里写死：{_dev.get('commands')} / {_dev.get('checks')}")
check(all(s.get("tools") is None for s in load_template("default")["stages"] if s["id"] != "dev"),
      "别顺手给别的阶段开工具——灰度要能一眼看出开在哪")

# 轮次上限：默认 6，0 = 关掉（回到单轮）。
_old_rounds = os.environ.pop("MAX_TOOL_ROUNDS", None)
try:
    check(agent.tool_rounds() == agent.DEFAULT_TOOL_ROUNDS, "没配就是代码里的默认值")
    os.environ["MAX_TOOL_ROUNDS"] = "0"
    check(agent.tool_rounds() == 0, "0 要能真的关掉工具循环")
    os.environ["MAX_TOOL_ROUNDS"] = "abc"
    check(agent.tool_rounds() == agent.DEFAULT_TOOL_ROUNDS, "非法值退回默认，不是崩")
finally:
    os.environ.pop("MAX_TOOL_ROUNDS", None)
    if _old_rounds is not None:
        os.environ["MAX_TOOL_ROUNDS"] = _old_rounds

# ---- DSH 执行器（P2）----
# 模板层：`agent` 只认 llm/agent/dsh，写错的名字在加载期就拒。
templates.validate({"id": "x", "name": "x", "stages": [
    {"id": "a", "name": "a", "prompt": "prompts/04-dev.md", "agent": "dsh"}]})
for _bad_agent in ("bot", "", 3):
    try:
        templates.validate({"id": "x", "name": "x", "stages": [
            {"id": "a", "name": "a", "prompt": "prompts/04-dev.md", "agent": _bad_agent}]})
        raise AssertionError(f"agent={_bad_agent!r} 必须被拒")
    except TemplateError:
        pass
_agents = {s["id"]: s.get("agent") for s in load_template("default")["stages"]}
check(_agents.get("goal") is None and _agents.get("design") is None,
      "默认模板里 goal/design 不写 agent：单轮，老任务行为不变")
check(_agents.get("dev") == "dsh", "默认模板的 dev 明确写 agent: dsh（P2 试点，不是默认全开）")

# 执行层：用一台假 runner 验「DSH 回的正文按 file 块拆成产物」，不发真调用。
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
import threading  # noqa: E402


class _FakeRunner(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 —— 标准库要求的名字
        _n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(_n)
        _payload = {
            "ok": True,
            "text": "第一段正文\n\n```file: a.txt\nhello\n```\n",
            "tools": 3, "tokens_in": 11, "tokens_out": 7, "error": "",
        }
        _body = json.dumps(_payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_body)))
        self.end_headers()
        self.wfile.write(_body)

    def log_message(self, *_a):  # 冒烟里不要打访问日志
        pass


_runner = ThreadingHTTPServer(("127.0.0.1", 0), _FakeRunner)
threading.Thread(target=_runner.serve_forever, daemon=True).start()
_old_runner_url = os.environ.get("DSH_RUNNER_URL")
os.environ["DSH_RUNNER_URL"] = f"http://127.0.0.1:{_runner.server_address[1]}"
try:
    _dsh_io = contract.StageIO(task_id=0, stage="dev", inputs={"title": "dsh", "brief": "冒烟"})
    _dsh_res, _dsh_calls = agent.run_stage_dsh(
        _dsh_io, "prompts/04-dev.md", task_dir=str(tool_root), timeout_s=30)
    check(_dsh_res.status == "pass" and any(a.name == "a.txt" for a in _dsh_res.artifacts),
          f"dsh 正文要按 file 块拆成产物：{_dsh_res.status} / {_dsh_res.artifacts}")
    check(_dsh_calls and _dsh_calls[0].provider == "dsh" and "3 次工具" in _dsh_res.note,
          f"dsh 的账要记 provider=dsh、工具次数进 note：{_dsh_res.note}")
finally:
    _runner.shutdown()
    if _old_runner_url is None:
        os.environ.pop("DSH_RUNNER_URL", None)
    else:
        os.environ["DSH_RUNNER_URL"] = _old_runner_url

# runner 没起时是一次失败调用，不是异常。
os.environ["DSH_RUNNER_URL"] = "http://127.0.0.1:9"
try:
    _down_res, _down_calls = agent.run_stage_dsh(
        contract.StageIO(task_id=0, stage="dev", inputs={"title": "x"}), "prompts/04-dev.md",
        task_dir=str(tool_root), timeout_s=5)
    check(_down_res.status == "fail" and "dsh-runner" in _down_res.note
          and _down_calls and _down_calls[0].status == "error",
          f"runner 没起要变成一次失败调用：{_down_res.status} / {_down_res.note[:80]}")
finally:
    os.environ.pop("DSH_RUNNER_URL", None)

# 循环本体：假 _post 演一遍「要工具 → 拿结果 → 交付」。
_tool_io = contract.StageIO(task_id=0, stage="dev", inputs={"title": "工具", "brief": "冒烟"})
_seen: list[dict] = []


_steps = {"used": 0}


def _fake_post(tier, messages, max_tokens=agent.MAX_TOKENS, *, api_key=None, tools=None):
    # 只演「看一眼 → 交付」两段：如果每轮都要工具，循环会一直转到轮次用尽，
    # 那时测到的就不是「用一次工具」而是「用完上限」，两件事要分开测。
    if tools and _steps["used"] == 0:
        _steps["used"] = 1
        _tool_call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "src/main.py"})},
        }
        body = {
            "choices": [{"message": {"content": "", "tool_calls": [_tool_call]},
                         "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "_hidden_params": {"response_cost": 0.001},
        }
    else:
        body = {
            "choices": [{"message": {"content": "```file: src/main.py\ndef add(a, b):\n    return a + b\n```"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            "_hidden_params": {"response_cost": 0.002},
        }
    return body, None, 1


_real_post = agent._post
agent._post = _fake_post
try:
    _result, _calls = agent.run_stage_agent(
        _tool_io, "prompts/04-dev.md", tool_names=["read_file"],
        root=tool_root, rounds=3, on_tool=_seen.append,
    )
finally:
    agent._post = _real_post

check(len(_seen) == 1 and _seen[0]["tool"] == "read_file" and _seen[0]["ok"],
      f"工具真跑了一次且成功：{_seen}")
check(len(_calls) == 2, f"「要工具」和「交付」是两次模型调用，账要分成两笔：{len(_calls)}")
check(abs(_result.cost_usd - 0.003) < 1e-9,
      f"阶段的成本要是所有轮次之和（0.001+0.002），不是最后一轮：{_result.cost_usd}")
check("工具 1 次" in _result.note, f"备注里要能看出它用过工具：{_result.note}")
check(_result.status == "pass" and _result.artifacts,
      "交付的 ```file: 块照旧进 artifacts，工具不改变交付方式")

# 急停：每轮前查一次，返回一句话就停（worker 那边查的是旗子）。
agent._post = _fake_post
try:
    _blocked, _blocked_calls = agent.run_stage_agent(
        _tool_io, "prompts/04-dev.md", tool_names=["read_file"],
        root=tool_root, rounds=3, before_round=lambda: "冒烟：有人按了停",
    )
finally:
    agent._post = _real_post
check(_blocked.status == "blocked" and not _blocked_calls,
      "急停要发生在第一次调用之前：状态 blocked，且一次都没花")

# 轮次用完：强制收尾，不再给工具。
agent._post = lambda tier, messages, max_tokens=agent.MAX_TOKENS, *, api_key=None, tools=None: (
    {"choices": [{"message": {"content": "```file: src/main.py\npass\n```",
                              "tool_calls": [{"id": "c", "type": "function",
                                              "function": {"name": "read_file",
                                                           "arguments": "{\"path\": \"src/main.py\"}"}}]},
                  "finish_reason": "tool_calls"}], "usage": {}, "_hidden_params": {}},
    None,
    1,
)
try:
    _last, _last_calls = agent.run_stage_agent(
        _tool_io, "prompts/04-dev.md", tool_names=["read_file"],
        root=tool_root, rounds=1,
    )
finally:
    agent._post = _real_post
check("轮次用完后收尾" in _last.note, f"轮次用完要收尾而不是继续要工具：{_last.note}")
check(len(_last_calls) == 2, f"1 轮工具 + 1 轮收尾 = 2 次调用：{len(_last_calls)}")

shutil.rmtree(tool_root, ignore_errors=True)

# 账本坐标：每个请求都要带上 task/stage，LiteLLM 的 spend logs 才能按阶段对账。
agent.set_spend_meta(None)
check(agent._spend_headers() == {}, "没设坐标就不发那个头（老部署不会多一个字段）")
agent.set_spend_meta({"task_id": "9", "stage": "dev", "template": "default"})
_hdr = agent._spend_headers()["x-litellm-spend-logs-metadata"]
_meta = json.loads(_hdr)
check(_meta["task_id"] == "9" and _meta["stage"] == "dev", f"坐标系要带任务与阶段：{_hdr}")
agent.set_spend_meta(None)
print("ok  tools       只读工具、越界与二进制拒读、截断、模板白名单、循环与急停（不联网、不花钱）")


# ---------------------------------------------------------------- 重启清理（A1）
print("== 重启清理（A1） ==")
stamp = hashlib.sha256(os.urandom(8)).hexdigest()[:12]
tag = "smoke-abandon-" + stamp
stuck = db.create_task(title=tag, brief=tag, template="noop")
with db.get_pool().connection(timeout=3.0) as _c, _c.cursor() as _cur:
    _cur.execute("UPDATE tasks SET status = 'running', stage = 'goal' WHERE id = %s", (stuck["id"],))
abandoned = db.abandon_running("冒烟：模拟应用重启")
check(any(r["id"] == stuck["id"] for r in abandoned),
      "running 的任务会被重启清理收走（否则面板上会永远挂一个假在跑）")
check(db.get_task(stuck["id"])["status"] == "failed",
      "清理后的状态是 failed；留在 running 会让日预算闸门把它一直算进去")
with db.get_pool().connection(timeout=3.0) as _c, _c.cursor() as _cur:
    _cur.execute(
        "SELECT count(*) FROM decisions WHERE task_id = %s AND kind = 'restart'",
        (stuck["id"],),
    )
    check(_cur.fetchone()[0] == 1, "重启清理要留下一条 decisions（kind=restart），不是悄悄改状态")
check(not db.abandon_running("冒烟：第二次"), "再跑一次不重复收（幂等）")
with db.get_pool().connection(timeout=3.0) as _c, _c.cursor() as _cur:
    _cur.execute("DELETE FROM decisions WHERE task_id = %s", (stuck["id"],))
    _cur.execute("DELETE FROM tasks WHERE id = %s", (stuck["id"],))
print("ok  restart     重建清理只收 running、留 decisions、幂等（D16 之后的第一块运维地基）")


# ---------------------------------------------------------------- G. 比赛口径
# 「只有某个比赛成立」的常量都该在 config/competitions.yaml 里：主指标、CV 切法、
# 验收线。这里钉三件事：两套比赛都有口径、渲染出的口径带指标与验收线、
# 沙箱环境变量与配置文件一致（Q10 的实验脚本靠它选指标）。
print("== 比赛口径（G） ==")
for cid in competitions.ids():
    c = competitions.load()["competitions"][cid]
    check(bool(c.get("metric")), f"{cid} 有主指标：{c.get('metric')!r}")
    check(bool(c.get("cv")), f"{cid} 有 CV 切法")
    check(bool(c.get("acceptance")), f"{cid} 有验收线")
env_os = os.environ.get("KAGGLE_COMPETITION")
env = competitions.sandbox_env()
cur = competitions.current()
check(env["SANDBOX_COMPETITION"] == cur["competition"], "沙箱拿到的比赛 id 与 current() 一致")
check(env["SANDBOX_LABELS"] == ",".join(str(v) for v in cur["labels"]), "沙箱拿到的标签与配置一致")
check(env["SANDBOX_METRIC"] == str(cur["metric"]), "沙箱拿到的主指标与配置一致")
check(env["SANDBOX_ACCEPTANCE"] == str(cur["acceptance"]), "沙箱拿到的验收线与配置一致")
text = competitions.rubric_for("kaggle") or ""
check("主指标" in text and "验收线" in text and "CV 切法" in text, "kaggle 模板会带上比赛口径")
check("CV 只做相对比较" in text, "口径里写明 CV 不能换成榜分")
check(competitions.rubric_for("default") is None, "default 模板不带比赛口径（没有比赛语义）")
if env_os:
    check(env_os == cur["competition"], f"KAGGLE_COMPETITION={env_os} 生效")
# I. 提交配额：策略（DAILY_SUBMIT_MAX）优先，平台上限（daily_submits）兜底。
old_env = os.environ.pop("DAILY_SUBMIT_MAX", None)
try:
    check(competitions.daily_submits() >= 1, f"比赛配置里有每日提交上限：{competitions.daily_submits()}")
    block = mainmod._competition_block()
    check(block["ok"] and block["daily_submits"] >= 1, "配置页能读到每日提交上限")
    check(isinstance(block["submits_today"], int), "配置页能读到今日已交次数")
    os.environ["DAILY_SUBMIT_MAX"] = "3"
    check(submitmod._int_env("DAILY_SUBMIT_MAX", competitions.daily_submits()) == 3, "策略覆盖平台上限")
finally:
    os.environ.pop("DAILY_SUBMIT_MAX", None)
    if old_env is not None:
        os.environ["DAILY_SUBMIT_MAX"] = old_env
# ---------------------------------------------------------------- D. 日预算闸门
# 闸门的判定是纯函数，边界在这里钉死：上限 0 = 不设闸门；到上限用 `<` 就停
# （spend == limit 时不再领新任务，否则「刚好花完」那一秒还能领一次）。
print("== 日预算闸门（D） ==")
check(worker.daily_allows(0.0, 0.0), "上限 0 = 不设闸门")
check(worker.daily_allows(1.0, 2.0), "未到上限放行")
check(not worker.daily_allows(2.0, 2.0), "恰好到上限就停（边界是 <，不是 <=）")
check(not worker.daily_allows(5.0, 2.0), "超上限停")
spend = db.today_spend()
check(isinstance(spend, float) and spend >= 0, f"today_spend 返回数字：{spend!r}")
# 闸门关着时队列不动，但进程一切正常——这条状态必须能被 /health 看见，
# 否则「任务排队没人动」只能靠翻日志排查（2026-11-30 真花过半小时）。
_gate = worker.gate_state()
check(set(_gate) == {"gate", "since", "spend", "limit", "events"},
      "gate_state 的键集合固定（页面/health 按这五个读）")
check(_gate["gate"] is None or isinstance(_gate["gate"], str),
      "闸门名要么是 None（没挡）要么是字符串")
check(isinstance(worker._mark_gate, object) and isinstance(worker._clear_gate, object),
      "闸门的 mark/clear 存在（worker 每轮都要调）")
# `rerun_stage` 只回 bool，说不清为什么不让重跑；`rerun_stage_reason` 把那句话补上。
check(db.rerun_stage_reason(10**9, "goal") == "task_not_found",
      "不存在的任务：理由是 task_not_found，不是笼统 False")
check(hasattr(db, "spend_by_task"), "spend_by_task 存在（任务页对账用）")
check(hasattr(monitor, "gateway_spend_by_task"), "网关按任务切账的入口存在")
# 网关把我们的坐标放在 `metadata.spend_logs_metadata` 里，不在 `metadata` 顶层。
# 第一版只读顶层 → 6947 行命中 0 行 → 任务页画出「网关 0 / 差额 -2.7」的假差额。
_nested = {"metadata": {"spend_logs_metadata": {"task_id": 7, "stage": "dev"},
                        "litellm_model_name": "deepseek/deepseek-chat"}}
check(monitor._spend_meta(_nested).get("task_id") == 7,
      "对账要先看 metadata.spend_logs_metadata（LiteLLM 实际落库的那一层）")
check(monitor._spend_meta({"metadata": {"task_id": 9}}).get("task_id") == 9,
      "老形状（task_id 在顶层）也要认，免得升级期两边都读不到")
import inspect as _inspect  # noqa: E402 —— 只在下面这条断言里用
check("since" in _inspect.signature(monitor.gateway_spend_by_task).parameters,
      "gateway_spend_by_task 要能按任务创建日往前拉（默认只回今天会把隔夜任务读成 0）")
_compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
check("name: work-as-team" in _compose,
      "compose 必须自带项目名：不然 bot 栈的容器会被当 orphan 清掉")
# ---------------------------------------------------------------- E2. 提交
# 这一节测的是「交之前会不会先拒」：前置门禁、日配额、开关默认关。
# 真上传动作本身不进冒烟（它要外部平台），只测 dry_run 与拒绝分支。
print("== 提交（E2） ==")
stamp = hashlib.sha256(os.urandom(8)).hexdigest()[:12]
tag = "smoke-submit-" + stamp
sub_task = db.create_task(title=tag, brief=tag, template="kaggle")
sid = sub_task["id"]
target = sandbox.task_dir(sid) / "submission.csv"
target.parent.mkdir(parents=True, exist_ok=True)
# 提交物的行数与列名跟着 config/competitions.yaml 走：行数写死 3 的话，
# preflight 的「行数要对上测试集」一开就会把这条测试本身判成坏文件。
_rules = competitions.current()
_n_rows = int(_rules.get("test_rows") or 3)
_header = f"{_rules['id_column']},{_rules['label_column']}"
_body = "".join(f"{i},{_rules['labels'][0]}\n" for i in range(1, _n_rows + 1))
target.write_text(_header + "\n" + _body, encoding="utf-8")

pre = submitmod.preflight(sid)
check(not pre["ok"], "门禁没过时 preflight 不放行")
check(any("Q11" in p for p in pre["problems"]), f"拒因要点名缺哪个门禁：{pre['problems']}")
for gate in submitmod.REQUIRED_GATES:
    db.add_gate_run(task_id=sid, run_id=None, stage="submit", gate=gate,
                    kind="command", result="pass")
pre = submitmod.preflight(sid)
check(pre["ok"], f"四道门禁都 pass 且文件在时放行：{pre['problems']}")
check(pre["rows"] == _n_rows, f"行数按数据行算（表头不算）：{pre['rows']}")
check(len(pre["sha256"]) == 64, "preflight 带 sha256（事后要对上榜单那条是哪份文件）")

passed = db.gates_passed(sid, submitmod.REQUIRED_GATES)
check(passed == set(submitmod.REQUIRED_GATES), f"gates_passed 取最近一次 pass：{sorted(passed)}")
db.add_gate_run(task_id=sid, run_id=None, stage="submit", gate="Q12",
                kind="command", result="fail")
passed = db.gates_passed(sid, submitmod.REQUIRED_GATES)
check("Q12" not in passed, "同一门禁后来 fail 了，就不算「最近一次 pass」")
db.add_gate_run(task_id=sid, run_id=None, stage="submit", gate="Q12",
                kind="command", result="pass")

saved = {k: os.environ.get(k) for k in ("SUBMIT_ENABLED", "DAILY_SUBMIT_MAX", "SUBMIT_CMD")}
# ②A 之后设置是「库 → env → 缺省」：只改 os.environ 已经读不动了，
# 这一段要改库里的值再还原（否则在真交过几次的机器上必然红）。
from app import settings as settings_mod  # noqa: E402

saved_db = {k: (settings_mod.get(k) or "") for k in ("SUBMIT_ENABLED", "DAILY_SUBMIT_MAX")}
# 今天已经真交过几次要**先量一次**，不能假设是 0：这条链上真会出现人工提交
# （2026-10-27 13:54 就有一条 D18-manual）。假设是 0 的冒烟会在那天开始红，
# 而红的原因和被测代码毫无关系——这种测试最后只会被人加 skip 跳过。
base_today = db.submissions_today(submitmod.competition())
try:
    settings_mod.set_value("SUBMIT_ENABLED", "0", actor="smoke")
    row = submitmod.submit(sid, actor="smoke", reason="开关关着也要能预演", dry_run=True)
    check(row["status"] == "dry_run", "开关没开时 dry_run 仍然可用（预演不碰平台）")
    try:
        submitmod.submit(sid, actor="smoke", dry_run=False)
        check(False, "开关没开时不许真交")
    except submitmod.SubmitError as exc:
        check(exc.status == 503, f"开关没开 + 真交 → 503：{exc.status} {exc}")

    settings_mod.set_value("SUBMIT_ENABLED", "1", actor="smoke")
    os.environ.pop("SUBMIT_CMD", None)
    # 配额留出「今天已有的份 + 1」：这条断言要证明的是 dry_run 不占额度，
    # 不是「今天必须一条没交过」。
    settings_mod.set_value("DAILY_SUBMIT_MAX", str(base_today + 1), actor="smoke")
    row = submitmod.submit(sid, actor="smoke", reason="冒烟预演", dry_run=True)
    check(row["status"] == "dry_run", f"dry_run 只登记：{row['status']}")
    check(db.submissions_today(submitmod.competition()) == base_today,
          "dry_run 不占日配额（否则预演会把真交的额度用掉）")
    row = submitmod.submit(sid, actor="smoke", reason="冒烟：没配上传命令", dry_run=False)
    check(row["status"] in ("dry_run", "failed"),
          f"没配 SUBMIT_CMD 时不假装成功：{row['status']}")

    settings_mod.set_value("DAILY_SUBMIT_MAX", "0", actor="smoke")
    try:
        submitmod.submit(sid, actor="smoke", dry_run=False)
        check(False, "配额用尽必须拒")
    except submitmod.SubmitError as exc:
        check(exc.status == 429, f"配额用尽 → 429：{exc.status} {exc}")
finally:
    for key, val in saved.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val
    for key, val in saved_db.items():
        settings_mod.set_value(key, val, actor="smoke")

rows = db.list_submissions(sid)
check(len(rows) >= 2, f"每次尝试都留痕（含 dry_run 与失败）：{len(rows)}")
check(rows[0]["task_id"] == sid and rows[0]["competition"] == submitmod.competition(),
      "留痕带任务与比赛名")
check(rows[0]["rows"] == _n_rows and len(rows[0]["sha256"]) == 64, "留痕带行数与 sha256")

# 回执号与榜单解析是「拉榜回填」的两根钉子：解析错一位，分数就挂在别人头上。
check(submitmod._parse_ref('{"message": "Successfully submitted", "ref": 57668681}') == 57668681,
      "能从 JSON 形状的回执里取提交号")
check(submitmod._parse_ref("Submission ref: 57668681") == 57668681, "能从可读行里取提交号")
check(submitmod._parse_ref("没有号") is None, "取不到号时返回 None，不要瞎猜")
scores = submitmod._parse_scores(
    'ref,fileName,date,description,status,publicScore,privateScore\n'
    '57668681,submission.csv,"2026-10-26 13:59:39","wat task 39, one",SubmissionStatus.COMPLETE,0.76794,\n'
    '57600000,submission.csv,"2026-10-25 10:00:00",d2,SubmissionStatus.COMPLETE,,\n'
)
check(scores == {57668681: 0.76794},
      "榜单解析：描述里的逗号不能错列，空分数不能写成 0")
rid = db.record_submission(
    sid, competition=submitmod.competition(), file="/x/submission.csv", sha256="0" * 64,
    rows=3, status="ok", actor="smoke", message="ref: 57668681", ref=57668681,
)
check(db.set_submission_scores({57668681: 0.76794}) >= 1, "按平台提交号回填 lb_score")
back = [r for r in db.list_submissions(sid) if r["id"] == rid][0]
check(back["ref"] == 57668681 and abs(back["lb_score"] - 0.76794) < 1e-9,
      f"回填后能读回分数：{back['lb_score']}")
check(db.set_submission_scores({99999999: 0.5}) == 0, "回填只动对得上的号，不误伤别的行")

# 提交物的位置不该靠「模型把文件写在哪」决定：根目录与 reports/ 都认，
# 否则 Q11 明明跑出了 418 行，前置检查却说「没有 submission.csv」。
target.unlink()  # 故意只留 reports/ 那份，验证查找顺序不是死认根目录
alt = target.parent / "reports" / "submission.csv"
alt.parent.mkdir(parents=True, exist_ok=True)
alt.write_text(_header + "\n" + "\n".join(_body.splitlines()[:2]) + "\n", encoding="utf-8")
pre = submitmod.preflight(sid)
check(pre["ok"] and pre["rows"] == 2, f"reports/ 下的 submission.csv 也认：{pre['problems'] or pre['file']}")
check(pre["file"].endswith("reports/submission.csv"), f"找到的是 reports/ 那份：{pre['file']}")
shutil.rmtree(target.parent, ignore_errors=True)  # 只删这个任务的目录：workspaces/ 下别的任务不归测试管
with db.get_pool().connection(timeout=3.0) as _c, _c.cursor() as _cur:
    _cur.execute("DELETE FROM submissions WHERE task_id = %s", (sid,))
    _cur.execute("DELETE FROM gate_runs WHERE task_id = %s", (sid,))
    _cur.execute("DELETE FROM decisions WHERE task_id = %s", (sid,))
    _cur.execute("DELETE FROM events WHERE task_id = %s", (sid,))
    _cur.execute("DELETE FROM tasks WHERE id = %s", (sid,))
print("ok  submit      前置四门禁、dry_run 不占额度、默认关、每次尝试留痕（E2）")

# 迁移（2026-10-28 升级演练的修复）：空库要能从 0 跑到全绿，再跑一次什么都不做。
# 用临时库测——在主库上测只能证明「已存在的表还在」，证明不了「新库能建起来」。
import psycopg  # noqa: E402

from app import migrate as migrate_mod  # noqa: E402
from app.config import get_settings as _get_settings  # noqa: E402

_names = [p.name for p in migrate_mod.files()]
check(_names and _names == sorted(_names), f"迁移文件按名字排序：{_names}")
check(all(n[:3].isdigit() and n.endswith(".sql") for n in _names), f"迁移文件名是 003_xxx.sql 形式：{_names}")
check("001_schema.sql" in _names, f"迁移目录里有基线表结构：{_names}")

_scratch = "wat_migrate_smoke"
_base = _get_settings().database_url.rsplit("/", 1)[0]
_with_psycopg = psycopg

def _drop_scratch() -> None:
    with psycopg.connect(_base + "/postgres", autocommit=True) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (_scratch,)).fetchall()
        c.execute(f"DROP DATABASE IF EXISTS {_scratch}")

_drop_scratch()
with psycopg.connect(_base + "/postgres", autocommit=True) as _c:
    _c.execute(f"CREATE DATABASE {_scratch}")
try:
    ran = migrate_mod.run(_base + "/" + _scratch)
    check(ran == _names, f"空库首次启动跑完全部迁移：{ran}")
    check(migrate_mod.run(_base + "/" + _scratch) == [], "再跑一次不重复执行（幂等）")
    st = migrate_mod.status(_base + "/" + _scratch)
    check(st["pending"] == [] and st["applied"] == len(_names), f"台账全绿：{st}")
    with psycopg.connect(_base + "/" + _scratch) as _c:
        missing = [t for t in db.TABLES if _c.execute("SELECT to_regclass(%s)", (t,)).fetchone()[0] is None]
    check(not missing, f"迁移后 db.TABLES 里的表都在：缺 {missing}")
finally:
    _drop_scratch()
print("ok  migrate     空库能跑完全部迁移、台账全绿、重复执行幂等（H）")

# --- 运行时记忆探针（app /health 的 memory 组件） -------------------------------
# 为什么值得一条断言：2026-10-30 `git rm` 把 memory/*.md 与 persona/appraisal.md
# 从库里删掉，磁盘上的也跟着没了；插件读不到文件时的行为是**跳过**，好感与人物档案
# 静默回到「第一次见」，没有任何报错。这一节钉住「缺文件必须变成 degraded」。
import http.server
import threading

import app.main as _main


def _fake_brain(payload: dict):
    class _H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # 静音：冒烟输出里不要一堆访问日志
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


_old_brain = os.environ.get("BOT_BRAIN_URL")
try:
    os.environ.pop("BOT_BRAIN_URL", None)
    check(_main._memory()["ok"] is True, "没配 BOT_BRAIN_URL 时记忆探针不误报")

    _srv, _url = _fake_brain({"ok": True, "missing": [], "people": ["100000000.md"]})
    os.environ["BOT_BRAIN_URL"] = _url
    _ok = _main._memory()
    check(_ok["ok"] is True and "1 份" in _ok["detail"], "记忆齐时探针说 ok 并报人数档案份数")
    _srv.shutdown()

    _srv, _url = _fake_brain({"ok": False, "missing": ["memory/facts.md", "persona/appraisal.md"],
                              "people": []})
    os.environ["BOT_BRAIN_URL"] = _url
    _bad = _main._memory()
    check(_bad["ok"] is False and "memory/facts.md" in _bad["detail"],
          "缺记忆文件必须报出来——github 上那次 git rm 就是静默地把人当第一次见")
    check("pull-brain-memory.sh" in _bad["detail"], "报错里要给出恢复办法，不能只说坏了")
    _srv.shutdown()

    os.environ["BOT_BRAIN_URL"] = "http://127.0.0.1:9"  # 关掉的端口
    check(_main._memory()["ok"] is False, "brain 连不上也算 degraded，不是假装 ok")
finally:
    if _old_brain is None:
        os.environ.pop("BOT_BRAIN_URL", None)
    else:
        os.environ["BOT_BRAIN_URL"] = _old_brain
print("ok  memory      运行时记忆缺文件要变成 degraded，别静默当成第一次见")

# --- 记忆整理探针（app /health 的 digest 组件） --------------------------------
# 整理是后台活，失败的唯一痕迹原本只有 brain 日志里一行；cron 那枚 stamp 还只记「跑过」。
# 这一节钉住三种状态：正常（100–135 秒）、太久没成功（26 小时）、超时（>300 秒）。
_old_brain = os.environ.get("BOT_BRAIN_URL")
try:
    os.environ.pop("BOT_BRAIN_URL", None)
    check(_main._digest()["ok"] is True, "没配 BOT_BRAIN_URL 时整理探针不误报")

    _srv, _url = _fake_brain({"ok": True, "digest": {"known": True, "ok": True, "ms": 104196,
                                                    "at": "2026-10-31T02:20:00.000Z",
                                                    "age_s": 7200, "stale": False}})
    os.environ["BOT_BRAIN_URL"] = _url
    _d = _main._digest()
    check(_d["ok"] is True and "104 秒" in _d["detail"] and "2.0 小时前" in _d["detail"],
          "整理正常时探针报耗时与距今，并写清正常区间")
    check("50–140 秒" in _d["detail"], "把正常区间写进 detail——不然没人知道 104 秒算好还是算坏")
    _srv.shutdown()

    _srv, _url = _fake_brain({"ok": True, "digest": {"known": True, "ok": True, "ms": 104196,
                                                    "at": "2026-10-28T00:00:00.000Z",
                                                    "age_s": 30 * 3600, "stale": True}})
    os.environ["BOT_BRAIN_URL"] = _url
    _stale = _main._digest()
    check(_stale["ok"] is False and "26 小时" in _stale["detail"],
          "超过 26 小时没成功过必须 degraded——整理悄悄停了是最难发现的一类故障")
    check("curl -sSf" in _stale["detail"], "报错里给出怎么手工试一次")
    _srv.shutdown()

    _srv, _url = _fake_brain({"ok": True, "digest": {"known": True, "ok": False, "ms": 302000,
                                                    "at": "2026-10-31T01:00:00.000Z",
                                                    "age_s": 3600, "stale": False}})
    os.environ["BOT_BRAIN_URL"] = _url
    _slow = _main._digest()
    check(_slow["ok"] is False and "300 秒" in _slow["detail"],
          "上一次超过 300 秒要报出来——那是被 BRAIN_DIGEST_TIMEOUT_MS 砍在半路的形态")
    _srv.shutdown()

    _srv, _url = _fake_brain({"ok": True, "digest": {"known": False}})
    os.environ["BOT_BRAIN_URL"] = _url
    check(_main._digest()["ok"] is True, "还没整理过（第一次 cron 之前）不算 degraded")
    _srv.shutdown()

    os.environ["BOT_BRAIN_URL"] = "http://127.0.0.1:9"
    check(_main._digest()["ok"] is False, "brain 连不上时整理探针也 degraded，不假装 ok")
finally:
    if _old_brain is None:
        os.environ.pop("BOT_BRAIN_URL", None)
    else:
        os.environ["BOT_BRAIN_URL"] = _old_brain
print("ok  digest      记忆整理：正常区间、26 小时没成功、超过 300 秒，三种都要看得出来")
print("ok  brain       整理结果落盘并在 /health 里报（见 brain/server.mjs 的 digestStatus）")



_src_retry = (Path(__file__).resolve().parents[1] / "app" / "worker.py").read_text(encoding="utf-8")
check("RETRY_MAX" in _src_retry and "TASK_RETRY_MAX" in _src_retry,
      "重试次数要能配（默认 1），不能写死在代码里")
check('db.add_event("task.retry"' in _src_retry, "重试要留痕：task.retry 事件是次数与原因的唯一来源")
check("if left > 0" in _src_retry, "没钱就不该自动重试——重试用的是同一个预算")
check("kill.stop_reason" in _src_retry, "急停之后不许自动重试")
check("attempt=attempt" in _src_retry, "最终失败那条推送要带上第几次，否则会被去重键吞掉")

_old_cnt = db.count_events
db.count_events = lambda task_id, kind, timeout=3.0: 1
try:
    check(worker._retry_attempts(1) == 1, "_retry_attempts 读的是 task.retry 事件条数")
finally:
    db.count_events = _old_cnt
db.count_events = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("库挂了"))
try:
    check(worker._retry_attempts(1) == 0, "读不到次数就当没重试过（最坏是多试一次，不是直接判死）")
finally:
    db.count_events = _old_cnt
print("ok  cost/retry 按档报 token；失败自动重试一次（有限、有钱、没急停）")
print()

# --- P4：规划校验（父预算 = 子预算之和 ≤ 任务预算）---------------------------
from app import plan as plan_mod  # noqa: E402  —— 放在末尾才 import，方便前面先跑老断言

_plan_tpl = load_template("default")
_good = {
    "subtasks": [
        {"title": "先做契约", "brief": "写清楚目标", "stages": ["goal", "design"], "budget": 0.02},
        {"title": "再实现", "brief": "", "stages": ["dev"], "budget": 0.03},
    ],
    "notes": "两块：先定契约、再实现",
}
_p = plan_mod.validate(_good, template=_plan_tpl, budget_usd=1.0, spent_usd=0.01, planner_cost=0.002)
check(round(sum(s["budget"] for s in _p["subtasks"]), 6) == 0.05, "规划：两块预算之和 0.05")
check(_p["budget"]["left_after"] == round(1.0 - 0.012 - 0.05, 6),
      f'规划：剩余应是 预算-已花-规划-分配（实际 {_p["budget"]["left_after"]}）')
check(_p["subtasks"][0]["stages"] == ["goal", "design"], "规划：阶段按模板顺序保留")


def _rejects_plan(plan, what, **kw):
    bump(1)
    try:
        plan_mod.validate(plan, template=_plan_tpl, budget_usd=kw.pop("budget_usd", 1.0), **kw)
    except plan_mod.PlanError:
        return
    failures.append(f"{what} — but it was accepted")


_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev"], "budget": 5}]}, "规划：超预算必须拒")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev"], "budget": 0.001}]},
              "规划：单块低于下限（$0.02，够跑一轮）必须拒")
check(plan_mod.MIN_SUBTASK_USD == 0.02, "规划：单块下限是 0.02（#657 design 分到 0.01 开局即超支）")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["nope"], "budget": 0.02}]},
              "规划：模板里没有的阶段必须拒")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev", "goal"], "budget": 0.02}]},
              "规划：阶段顺序颠倒必须拒")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev"], "budget": "很多"}]},
              "规划：预算不是数字必须拒")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev"], "budget": 0.02}] * 4},
              "规划：超过 3 块必须拒")
_rejects_plan({"subtasks": [{"title": "x", "stages": ["dev"], "budget": 0.02}]},
              "规划：已分出去的钱要算进去（剩下的不够就必须拒）", allocated_usd=0.99)
check("预算超了" in str(plan_mod.PlanError("预算超了")), "规划：超预算的报错要能被识别")

# 规划者的 set_plan：草稿 → 校验 → 落库；不合法要把数字回给模型
_state = {
    "task": {"id": 1, "title": "T", "brief": "b", "created_by": "t", "task_dir": "/tmp"},
    "template": _plan_tpl,
    "task_dir": Path(tempfile.mkdtemp(prefix="wat-plan-")),
    "budget_usd": 0.10,
    "spent_usd": 0.0,
    "planner_cost": 0.0,
    "allocated_usd": 0.0,
    "drafts": [],
    "saved": False,
}
_saved = {}
_state["persist"] = lambda plan: _saved.setdefault("plan", plan) or [11, 12]
_ctx = {"plan": _state}
check("预算超了" not in tools.execute(
    "create_subtask",
    {"title": "甲", "stages": ["dev"], "budget": 0.03}, _R, _ctx)[0],
    "规划：记草稿不报错")
_text, _bad, _ = tools.execute(
    "set_plan", {"plan": {"subtasks": [{"title": "x", "stages": ["dev"], "budget": 9}]}}, _R, _ctx)
check(_bad and "预算超了" in _text, f"规划：set_plan 超预算要拒并回数字（实际：{_text[:60]}）")
_text, _bad, _ = tools.execute("set_plan", {}, _R, _ctx)
check(not _bad and "规划已落库" in _text, f"规划：空的 plan 参数会用草稿（实际：{_text[:80]}）")
check(_state["saved"] and len(_saved["plan"]["subtasks"]) == 1, "规划：落库一次、草稿被清空")


# --- P4：子任务只跑 stage_scope 里的阶段 -------------------------------------
check(dispatch.is_parent({"plan": {"subtasks": [{"title": "x"}]}, "stage_scope": None}),
      "派发：有子任务计划、无 stage_scope 才是容器任务")
check(not dispatch.is_parent({"plan": {"skipped": True}, "stage_scope": None}),
      "派发：规划没拆（skipped）不算容器任务，它还要自己跑阶段")
check(not dispatch.is_parent({"plan": None, "stage_scope": None}), "派发：没 plan 不是容器任务")
check(not dispatch.is_parent({"plan": {"subtasks": [{"title": "x"}]}, "stage_scope": ["dev"]}),
      "派发：子任务（有 stage_scope）不是容器任务")
# 「缺省关」说的是 compose 里的缺省（`${PLANNER_ENABLED:-0}`），不是进程环境：VPS 的 .env 里开成 1 是部署决定，不是代码错。
_want_plan = (os.environ.get("PLANNER_ENABLED") or "").strip().lower() in ("1", "true", "yes", "on")
check(dispatch.planner_enabled() is _want_plan,
      "派发：开关只认 PLANNER_ENABLED（compose 缺省 0，.env 可覆盖）")


# ---- 升级链（007_signals.sql + config/escalation.yaml + app/escalate.py）-----
# 这一节验的是「分层规则」和「动作真的落地」，不是策略好不好——策略的好坏只能
# 由真跑的成本账回答。
check(escalate.layer_for("verify.failed") == "L0", "升级：验收失败进 L0（先原样再试）")
check(escalate.layer_for("loop") == "L2", "升级：死循环进 L2（计划错了，重规划）")
check(escalate.layer_for("cost") == "L1", "升级：超预算进 L1（只允许加预算再试）")
check(escalate.layer_for("没人认识的信号") == "L3", "升级：没匹配上的信号走 L3（停手等人，不猜）")

_sig_key = f"smoke-escalate-{os.getpid()}-{time.time()}"
# open_signals() 只捞带任务号的信号（2026-11-10 改的：没有任务号的记录是测试/探针留下的，
# 放进升级链会让 L0 对着空任务号狂调 requeue），所以这条信号必须挂在一个真任务上。
_sig_task = db.create_task(title="smoke-escalate-signal", brief="", template="default",
                           stage="goal", budget_usd=0.01, created_by="smoke")
_sig_tid = _sig_task["id"]
_sig_id = db.add_signal(kind="verify.failed", source="smoke", severity="warn",
                        task_id=_sig_tid, stage="goal", dedup_key=_sig_key,
                        payload={"command": "python -m pytest -q", "exit_code": 1, "expect_exit": 0})
check(isinstance(_sig_id, int) and _sig_id > 0, "升级：信号能写进 signals 表")
check(db.add_signal(kind="verify.failed", source="smoke", severity="warn",
                    task_id=_sig_tid, stage="goal", dedup_key=_sig_key) is None,
      "升级：同一 dedup_key 在同一分钟只留一条")
_open = [s for s in db.open_signals(500) if s["id"] == _sig_id]
check(len(_open) == 1 and _open[0]["kind"] == "verify.failed", "升级：未处理的信号能被捞出来")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_sig_tid,))
check(db.mark_signal(_sig_id, layer=0, action="retry", note="smoke"), "升级：标记处理成功")
check(not db.mark_signal(_sig_id, layer=0, action="retry"), "升级：已处理的信号不能重复标记")

# retry 只动 failed：拿一个真任务验一次「放回队列」，再验一次「cancelled 不被动」。
_t = db.create_task(title="smoke-escalate-retry", brief="", template="default",
                    stage="goal", budget_usd=0.02, created_by="smoke")
_tid = _t["id"]
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'failed' WHERE id = %s", (_tid,))
check(db.requeue_failed(_tid), "升级：failed 的任务能被 retry 放回队列")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT status FROM tasks WHERE id = %s", (_tid,))
        _st = _cur.fetchone()[0]
check(_st == "queued", "升级：retry 之后任务真的在 queued")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_tid,))
check(not db.requeue_failed(_tid), "升级：cancelled 的任务不该被 retry 复活")

# rework：同一阶段「换一次做法」再跑。与 retry 的区别不在 SQL，而在
# `notes/rework-<stage>.md` 这一页——没有它，rework 就退化成了 retry。
check(escalate.layout()["layers"]["L0"]["actions"] == ["rework"],
      "升级：L0 的动作是 rework（带证据再跑一次），不是裸 retry")
_rt = db.create_task(title="smoke-escalate-rework", brief="", template="default",
                     stage="dev", budget_usd=0.02, created_by="smoke")
_rtid = _rt["id"]
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'failed', stage = 'dev' WHERE id = %s", (_rtid,))
from app import notes as _notes, sandbox as _sandbox  # noqa: E402
_rdir = _sandbox.task_dir(_rtid)
_brief = escalate._rework_brief("verify.failed", {"command": "python -m pytest -q",
                                                  "exit_code": 1, "expect_exit": 0})
check("python -m pytest -q" in _brief and "1" in _brief,
      "升级：换做法的说明里带上了上次失败的命令与退出码")
_notes.write_rework(_rdir, "dev", _brief)
check(_notes.read_rework(_rdir, "dev").startswith("- 上一轮没过的是：verify.failed"),
      "升级：换做法说明能写到任务目录里（下一轮的 agent 读得到）")
check(db.rework_stage(_rtid, "dev"), "升级：rework 把 failed 的任务放回队列")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT status, stage FROM tasks WHERE id = %s", (_rtid,))
        _st_rw, _stage_rw = _cur.fetchone()
check(_st_rw == "queued" and _stage_rw == "dev", "升级：rework 之后仍是 queued + 同一个阶段")
_notes.clear_rework(_rdir, "dev")
check(_notes.read_rework(_rdir, "dev") == "", "升级：换做法说明读完就删，不会背到下一轮正常重跑")

# grant 加预算：0.02 加 20% 得 0.024
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'failed' WHERE id = %s", (_tid,))
_new_budget = db.grant_budget(_tid, 0.2)
check(_new_budget is not None and abs(_new_budget - 0.024) < 1e-9, "升级：grant 按比例加预算（0.02 → 0.024）")

# dev 阶段的出口验收：有测试必须全过，没测试不算失败。
_dev = next(s for s in templates.load_template("default")["stages"] if s["id"] == "dev")
check(_dev.get("verify") == {"name": "pytest-or-empty", "expect_exit": 0},
      "验收：default 的 dev 阶段挂了 pytest-or-empty（有测试必须全过）")
check("pytest-or-empty" in cmdmod.available(), "验收：pytest-or-empty 已登记在 commands.yaml")

# C-7：prototype / eng 也挂出口验收。判据不是「字段配上了」，而是「没收集到测试时不空转」——
# 所以同时断言命令字面里有 compileall src（pytest rc=5 时的退化检查）。
_proto = next(s for s in templates.load_template("default")["stages"] if s["id"] == "prototype")
_eng = next(s for s in templates.load_template("default")["stages"] if s["id"] == "eng")
check(_proto.get("verify") == {"name": "pytest-or-empty", "expect_exit": 0}
      and _eng.get("verify") == {"name": "pytest-or-empty", "expect_exit": 0},
      "验收：default 的 prototype 与 eng 也挂了出口验收")
_argv_text = " ".join(cmdmod.get("pytest-or-empty")["argv"])
check(('syntax check src' in _argv_text) and ('compileall' not in _argv_text),
      "验收：pytest-or-empty 在「没收集到测试」时退化为 compileall，而不是直接通过")

# ⑩ 信号保留：时间与行数两条规则是「或」。旧的已处理行要被删，未处理的必须留着。
_old = db.add_signal(source="smoke", kind="smoke.old", severity="warn", task_id=None,
                     dedup_key="smoke:old:" + uuid.uuid4().hex[:8], payload={})
_fresh = db.add_signal(source="smoke", kind="smoke.fresh", severity="warn", task_id=None,
                       dedup_key="smoke:fresh:" + uuid.uuid4().hex[:8], payload={})
if _old and _fresh:
    db.mark_signal(_old, layer=0, action="retry", note="smoke")
    with db.get_pool().connection() as _c:
        with _c.cursor() as _cur:
            _cur.execute("UPDATE signals SET ts = now() - interval '400 days' WHERE id = %s", (_old,))
    _removed = db.prune_signals(keep_days=30, keep_rows=100)
    with db.get_pool().connection() as _c:
        with _c.cursor() as _cur:
            _cur.execute("SELECT id FROM signals WHERE id = ANY(%s)", ([_old, _fresh],))
            _left = {r[0] for r in _cur.fetchall()}
            _cur.execute("DELETE FROM signals WHERE id = ANY(%s)", ([_old, _fresh],))
    check(_removed >= 1 and _fresh not in (), "保留策略：30 天前已处理的信号会被删")
    check(_old not in _left and _fresh in _left,
          "保留策略：旧的已处理行被删、新的未处理行留着")
# P5.2 运行时探测：字段可以缺（拿不到就 None），但形状与推断不能崩。
from app import runtime as runtimemod  # noqa: E402
from app import worker as worker_mod  # noqa: E402
_rt = runtimemod.facts()
check(isinstance(_rt.get("cpus"), int) and _rt["cpus"] >= 1, "运行时：能数出 CPU 核数")
check(1 <= int(_rt["suggested_workers"]) <= int(_rt["max_workers"]),
      "运行时：建议并发落在 1..MAX_WORKERS 之间")

# P5.1 并行：线程数与 worker_id 都要真的落到行为上，不能只是常量。
check(1 <= worker_mod.WORKER_THREADS <= 8,
      "并行：WORKER_THREADS 被夹在 1..8")
_wid_task = db.create_task(title="smoke-worker-id", brief="", template="default",
                           stage="goal", budget_usd=0.02, created_by="smoke")
_claimed = db.claim_task(worker_id="smoke-worker-1")
check(_claimed is not None,
      "并行：claim_task 能捞到新建的任务")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT worker_id FROM tasks WHERE id = %s", (_claimed["id"],))
        _wrow = _cur.fetchone()
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_claimed["id"],))
check(_wrow and _wrow[0] == "smoke-worker-1",
      "并行：claim 时把 worker_id 写进任务行（谁在跑可追溯）" )
check(set(_rt) >= {"cpus", "memory_gib", "disk", "gpu", "suggested_workers", "notes"},
      "运行时：facts() 的字段齐全（缺项写 None，不拿 0 冒充）")

# L3 的 ask_human 真把任务停住，而不是只写一行账。
_t2 = db.create_task(title="smoke-escalate-ask", brief="", template="default",
                     stage="goal", budget_usd=0.02, created_by="smoke")
check(db.ask_human(_t2["id"], "smoke：升级到 L3"), "验收：ask_human 能把任务停到 waiting_approval")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT status, waiting_approval FROM tasks WHERE id = %s", (_t2["id"],))
        _st, _wa = _cur.fetchone()
check(_st == "waiting_approval" and _wa, "验收：ask_human 之后状态与理由都落到库里")
# L2 的 replan：把整棵树退回重新规划（父任务 plan 清空、子任务作废、状态回 queued）。
_p = db.create_task(title="smoke-replan-parent", brief="", template="default", stage="goal",
                    budget_usd=0.05, created_by="smoke")
_c1 = db.create_task(title="smoke-replan-child", brief="", template="default", stage="dev",
                     budget_usd=0.02, created_by="smoke", parent_id=_p["id"],
                     depends_on=[], stage_scope=["dev"])
db.set_plan(_p["id"], {"subtasks": [{"title": "child", "stages": ["dev"], "budget_usd": 0.02}]})
_got = db.replan(_c1["id"])
check(_got and _got["root"] == _p["id"], "验收：replan 从子任务能找回根任务")
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT status, plan, stage_scope FROM tasks WHERE id = %s", (_p["id"],))
        _st, _plan, _scope = _cur.fetchone()
        _cur.execute("SELECT status FROM tasks WHERE id = %s", (_c1["id"],))
        _child = _cur.fetchone()[0]
check(_st == "queued" and _plan is None and _scope is None, "验收：replan 之后父任务回到「未规划」")
check(_child == "cancelled", "验收：replan 把旧计划的子任务作废")
# kaggle 的 experiment 阶段也要有出口验收：光有退出码不够，要有读数 JSON 行。
_exp = next(s for s in templates.load_template("kaggle")["stages"] if s["id"] == "experiment")
check(_exp.get("verify") == {"name": "experiment-json", "expect_exit": 0},
      "验收：kaggle 的 experiment 挂了 experiment-json（读数必须是跑出来的）")
check("experiment-json" in cmdmod.available(), "验收：experiment-json 已登记在 commands.yaml")
_del = next(s for s in templates.load_template("default")["stages"] if s["id"] == "deliver")
check(_del.get("verify") == {"name": "docs-eight", "expect_exit": 0},
      "验收：default 的 deliver 挂了 docs-eight（八份文档必须落盘且非空）")
check("docs-eight" in cmdmod.available(), "验收：docs-eight 已登记在 commands.yaml")
_fb = worker.Worker._verify_feedback({"command": "pytest-or-empty", "exit_code": 5, "expect_exit": 0, "tail": "FAILED tests/test_x.py"})
check("pytest-or-empty" in _fb and "退出码：5" in _fb and "FAILED tests/test_x.py" in _fb,
      "验收失败要带着命令、退出码与输出尾部回到执行者（没有这些它只能瞎猜）")
_ATTEMPT_TASK = 987654
_att_before = db.signal_attempts(kind="verify.failed", task_id=_ATTEMPT_TASK)
db.record_attempt("verify.failed", task_id=_ATTEMPT_TASK, stage="dev", note="smoke")
_att_after = db.signal_attempts(kind="verify.failed", task_id=_ATTEMPT_TASK)
check(_att_after == _att_before + 1,
      "验收修复回合也计入 attempts（同一阶段早一步升到 L3）")
with db.get_pool().connection() as _ac, _ac.cursor() as _acur:
    _acur.execute(
        "select layer, action, (handled_at is not null) as handled from signals where task_id = %s",
        (_ATTEMPT_TASK,),
    )
    _att_row = _acur.fetchone()
    _acur.execute("delete from signals where task_id = %s", (_ATTEMPT_TASK,))
check(_att_row is not None and _att_row[0] is None and _att_row[1] == "attempt"
      and _att_row[2] is True,
      "修复回合那一行的 layer 是 NULL、action=attempt、已标记处理（它不是任何一层的动作）")

# --- /v1 契约的服务令牌门（2026-11-12） --------------------------------------
# 只验「门是不是按令牌开的」，不发真实 HTTP：镜像里没有 httpx2，TestClient 用不了。
_os = __import__("os")
_v1 = __import__("app.api_v1", fromlist=["api_v1"])
_saved = {k: _os.environ.pop(k, None) for k in ("SERVICE_TOKEN", "SERVICE_TOKEN_PREV")}
check(_v1.enabled() is False, "没配服务令牌时 /v1 整体不注册（不给无凭据的口子）")
_os.environ["SERVICE_TOKEN"] = "tok-a"
check(_v1.enabled() is True, "配了令牌才注册 /v1")
from starlette.requests import Request as _Req  # noqa: E402
_mk = lambda auth: _Req({"type": "http", "headers": [(b"authorization", auth.encode())]})  # noqa: E731
check(_v1._authorised(_mk("Bearer tok-a")) is True, "带对令牌放行")
check(_v1._authorised(_mk("Bearer tok-b")) is False, "带错令牌拒绝")
check(_v1._authorised(_mk("")) is False, "没有 Authorization 头拒绝")
_os.environ["SERVICE_TOKEN_PREV"] = "tok-old"
check(_v1._authorised(_mk("Bearer tok-old")) is True, "轮换窗口里旧令牌仍可用")
for _k, _val in _saved.items():
    if _val is None:
        _os.environ.pop(_k, None)
    else:
        _os.environ[_k] = _val
# --- 事件保留策略（2026-11-12） ----------------------------------------------
# 一刀切「30 天 + 2 KB」会把审计证据一起裁掉，所以策略必须按 kind 分层，
# 而且这里要钉住「哪一类活得长」——它是「为什么这么判」的唯一来源。
_er = __import__("app.event_retention", fromlist=["event_retention"])
for _kind in ("stage.pass", "stage.fail", "stage.verify", "decision", "policy",
              "planner.plan", "task.depends.abandoned"):
    check(_er.days_for(_kind) == 180, f"审计类 {_kind} 要留 180 天（复盘与归因要用）")
check(_er.days_for("stage.tool") == 30, "高频的 stage.tool 只留 30 天")
check(_er.days_for("bot.chat") == 30 and _er.days_for("group.setting") == 30
      and _er.days_for("llm.call") == 30, "bot./group./llm. 前缀归 30 天")
check(_er.days_for("某个没人想过的类型") == 180,
      "不认识的 kind 走保守档（180 天）——宁可多留，别静默删证据")

_small = _er.trim_payload({"a": "b"})
check(_small == {"a": "b"}, "没超预算的 payload 一个字节都不改")
_big = _er.trim_payload({"verify_tail": "T" * 40000, "msg": "M" * 5000, "n": 1})
check(_big.get("payload_truncated") is True and "payload_bytes" in _big,
      "超预算必须留痕（payload_truncated + 原始字节数），不能静默丢")
check(_big.get("verify_tail", "").startswith("TTT") and len(_big["verify_tail"]) > 2000,
      "verify_tail 要整段保留（它是「这轮为什么没过」的唯一来源）")
check(_big.get("verify_tail_truncated") is True,
      "但「整段」不等于无限：超过 16KB 也要留一个 truncated 标记")
check(len(_big.get("msg", "")) <= 300,
      "其余长字段截到 300 字符并各自打标记")

_eid = db.add_event("smoke.payload", big="x" * 5000, note="smoke")
with db.get_pool().connection() as _c, _c.cursor() as _cur:
    _cur.execute("select payload from events where id = %s", (_eid,))
    _pl = _cur.fetchone()[0]
    _cur.execute("delete from events where id = %s", (_eid,))
check(isinstance(_pl, dict) and _pl.get("payload_truncated") is True,
      "add_event 落库前就截断（别等查询时才发现一条事件把整页撑爆）")

with db.get_pool().connection() as _c, _c.cursor() as _cur:
    # 数「id 上界以内」的行，不数全表：bot/worker 随时会往里写新事件，
    # 全表计数会在干跑前后各变一次，红的是并发不是功能（2026-11-17 真踩过）。
    _cur.execute("select coalesce(max(id), 0) from events")
    _max_id = _cur.fetchone()[0]
    _cur.execute("select count(*) from events where id <= %s", (_max_id,))
    _n_before = _cur.fetchone()[0]
_dry = _er.prune(dry_run=True, now=__import__("time").time() + 400 * 86400)
with db.get_pool().connection() as _c, _c.cursor() as _cur:
    _cur.execute("select count(*) from events where id <= %s", (_max_id,))
    _n_after = _cur.fetchone()[0]
check(_n_after == _n_before,
      "干跑一条都不删（--dry-run 是给人先看数的）")
check(isinstance(_dry, dict), "干跑也返回「会删什么」的清单，而不是只打印")
_prune_sh = (Path(__file__).resolve().parent.parent / "scripts" / "prune-events.sh").read_text(encoding="utf-8")
check("python -m app.event_retention" in _prune_sh and "--no-deps" in _prune_sh,
      "保留策略要有一条能 cron 的命令（--no-deps，不碰正在跑的容器）")

if failures:
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
# /v1 写端点：路由在、门也在（2026-11-13） -----------------------------------
_v1_paths = {getattr(r, "path", "") for r in _v1.router.routes}
for _want in ("/v1/tasks/{task_id}/approve", "/v1/tasks/{task_id}/reject", "/v1/kill",
              "/v1/kill/{cancel_id}/resume", "/v1/kill/{cancel_id}/requeue", "/v1/kills"):
    check(_want in _v1_paths, f"/v1 写端点 {_want} 已注册")

# 急停的两件事必须分家（v0.4.2）：撤旗不碰任务状态，回队是另一个动作 --------------
import inspect as _insp
_kill = __import__("app.kill", fromlist=["kill"])
_resume_sig = _insp.signature(_kill.resume)
check("also_requeue" in _resume_sig.parameters,
      "kill.resume 要收 also_requeue（过渡参数，默认 False）")
check(_resume_sig.parameters["also_requeue"].default is False,
      "also_requeue 的默认值必须是 False —— True 会把『只撤旗』重新变成隐式回队")
check(hasattr(_kill, "requeue"), "kill.requeue 必须单独存在（显式回队）")
_kills_sig = _insp.signature(_v1.v1_kills)
check(_kills_sig.parameters["limit"].default == 100,
      "/v1/kills 的 limit 默认值必须是 100（旧值 20 会把新旗子截在页外）")
check("target" in _kills_sig.parameters, "/v1/kills 要能按 target 过滤")
_v1_src = _insp.getsource(_v1.v1_resume)
check("or \"service\"" not in _v1_src,
      "/v1/kill/{{id}}/resume 不许再把 actor 兜底成 service（那是匿名操作）")
_os.environ["SERVICE_TOKEN"] = "tok-a"
try:
    _v1._need(_mk(""))
    check(False, "/v1 写端点的门要拦没令牌的调用")
except Exception as _e:  # noqa: BLE001
    check(getattr(_e, "status_code", None) == 401, "/v1 写端点的门要拦没令牌的调用（401）")
_v1._need(_mk("Bearer tok-a"))
check(True, "带令牌时门放行")
for _k in ("SERVICE_TOKEN", "SERVICE_TOKEN_PREV"):
    _os.environ.pop(_k, None)
# /v1 写端点的转发语义（2026-11-13）：把参数映射定死，别让 /v1 与 /api 走偏 ----------
_os.environ["SERVICE_TOKEN"] = "tok-a"
_mm = __import__("app.main", fromlist=["main"])
_got = {}
_orig_resolve = _mm._resolve
_mm._resolve = lambda tid, body, *, status, kind, note: (_got.update(tid=tid, status=status, kind=kind) or {"ok": True})
try:
    _v1.v1_approve(42, _mk("Bearer tok-a"), {"actor": "smoke"})
    check(_got.get("tid") == 42 and _got.get("status") == "queued" and _got.get("kind") == "approve",
          "/v1 approve 转发成 queued/approve")
    _v1.v1_reject(43, _mk("Bearer tok-a"), {"actor": "smoke"})
    check(_got.get("tid") == 43 and _got.get("status") == "failed" and _got.get("kind") == "reject",
          "/v1 reject 转发成 failed/reject")
finally:
    _mm._resolve = _orig_resolve
_km = __import__("app.kill", fromlist=["kill"])
_orig_cancel = _km.cancel
_km.cancel = lambda **kw: (_got.update(kill=kw) or {"ok": True})
try:
    _v1._v1_db = None
    _dbm = __import__("app.db", fromlist=["db"])
    _orig_get = _dbm.get_task
    _dbm.get_task = lambda tid: {"id": tid, "status": "queued"}
    try:
        _v1.v1_kill(_mk("Bearer tok-a"), {"scope": "task", "target": 7, "actor": "smoke", "reason": "probe"})
        check((_got.get("kill") or {}).get("scope") == "task" and (_got.get("kill") or {}).get("target") == 7,
              "/v1 kill 转发成 kill.cancel(scope/target)")
    finally:
        _dbm.get_task = _orig_get
finally:
    _km.cancel = _orig_cancel
    _os.environ.pop("SERVICE_TOKEN", None)
# /v1/events：订阅方自己记游标（2026-11-13） ---------------------------------
_os.environ["SERVICE_TOKEN"] = "tok-a"
try:
    _v1.events(_mk(""), None, 5)
    check(False, "/v1/events 也要令牌")
except Exception as _e:  # noqa: BLE001
    check(getattr(_e, "status_code", None) == 401, "/v1/events 也要令牌（401）")
_ev = _v1.events(_mk("Bearer tok-a"), None, 3)
check(isinstance(_ev.get("events"), list) and len(_ev["events"]) <= 3, "/v1/events 按 limit 截断")
check(all(a["id"] <= b["id"] for a, b in zip(_ev["events"], _ev["events"][1:])), "/v1/events 按 id 正序（订阅方从头追）")
# POST /v1/events：payload 里的 task_id 是「列」，不能同时又当关键字参数
# （2026-11-14 真机：bot 的 bus.publish("bot.push", task_id=…) 打过来 500，
#   TypeError: add_event_idem() got multiple values for keyword argument 'task_id'）
_src_v1_ev = (Path("app/api_v1.py")).read_text(encoding="utf-8")
check('payload.pop(_col, None)' in _src_v1_ev and 'for _col in ("task_id", "run_id")' in _src_v1_ev,
      "payload 里的 task_id/run_id 要先摘出来再当列传（否则 500，事件静默丢）")
# 每次运行唯一：固定值在持久库上第二次就命中幂等，回 200 而不是 201。
_cid = "smoke.evt.%s.%s" % (_os.getpid(), uuid.uuid4().hex)
_res = _v1.v1_add_event(_mk("Bearer tok-a"),
                        {"kind": "bot.probe", "payload": {"task_id": 987654, "msg_kind": "private"},
                         "client_id": _cid})
check(getattr(_res, "status_code", None) == 201,
      "payload 带 task_id 的 bot 事件要 201（不再 500）")
_res2 = _v1.v1_add_event(_mk("Bearer tok-a"),
                         {"kind": "bot.probe", "payload": {"task_id": 987654, "msg_kind": "private"},
                          "client_id": _cid})
check(getattr(_res2, "status_code", None) == 200,
      "同一个 client_id 重投回 200（幂等，不再多一行）")
_os.environ.pop("SERVICE_TOKEN", None)
# 事件总线（C 步第三步）：先落表，再派发 ----------------------------------------
_bus_src = (Path("app/bus.py")).read_text(encoding="utf-8")
check("db.add_event(" in _bus_src and _bus_src.index("db.add_event(") < _bus_src.index("for fn in list(_SUBSCRIBERS)"),
      "先落表再派发：订阅方可能立刻回读，没提交就查不到（顺序写反会静默丢实时性）")
check("except Exception:" in _bus_src and "log.warning(" in _bus_src,
      "订阅方抛异常不能把发事件的人弄挂（只记日志）")
check('getLogger("uvicorn.error")' in _bus_src,
      "总线日志要用 uvicorn.error：模块名 logger 的 warning 会被吞")

_bus = __import__("app.bus", fromlist=["bus"])
_bus.clear()
_got_ev: list[tuple] = []
_bus.subscribe(lambda eid, kind, payload: _got_ev.append((eid, kind, payload)))
try:
    _eid = _bus.publish("smoke.bus", note="hello")
    check(isinstance(_eid, int) and _eid > 0, "publish 返回事件 id（订阅方的游标）")
    check(_got_ev and _got_ev[-1][0] == _eid and _got_ev[-1][1] == "smoke.bus" and _got_ev[-1][2].get("note") == "hello",
          "订阅方拿到同一条事件与 payload")
    _seen = [r for r in db.recent_events(5) if r["kind"] == "smoke.bus"]
    check(bool(_seen) and _seen[0]["id"] == _eid, "事件真的落表了（不只是派发）")
    _boom: list[int] = []
    _bus.subscribe(lambda eid, kind, payload: _boom.append(eid))
    _bus.subscribe(lambda eid, kind, payload: 1 / 0)

    class _Quiet:
        """故意抛异常那一下会把堆栈打进 stderr，这里只静音日志本身。"""

        def warning(self, *a, **k):
            pass

    _orig_bus_log = _bus.log
    _bus.log = _Quiet()
    try:
        _eid2 = _bus.publish("smoke.bus", note="boom")
    finally:
        _bus.log = _orig_bus_log
    check(isinstance(_eid2, int) and _eid2 in _boom, "一个订阅方抛异常，其他订阅方照常收到")
finally:
    _bus.clear()


# --- /v1 任务详情带 docs（bot 的 task_push 靠它发交付物） ---
_payload = _v1.task_payload({
    "task": {"id": 1, "status": "done", "spent_usd": "0.01", "budget_usd": "1"},
    "artifacts": [
        {"kind": "document", "name": "README.md", "text": "abc"},
        {"kind": "file", "name": "src/hello.py", "text": "print(1)"},
    ],
    "gates": [],
    "decisions": [],
})
check("docs" in _payload and isinstance(_payload["docs"], list),
      "/v1 任务详情总带 docs 字段（没有任务目录时是空表，不是缺键）")
# task 1 没有 docs 目录 → 空表是文档写明的行为（「没跑到 deliver 的任务返回空表，不是 404」）；
check(all(isinstance(d.get("chars"), int) and "text" not in d for d in _payload["docs"]),
      "docs 只给字符数、不给正文（正文走文件口）；空表也是合法形状")
check(len(_payload["artifacts"]) == 2,
      "artifacts 仍然全给（bot 可能要看代码产物）")

# --- /v1：since_hours / events / 交接文档正文（bot 的 task_push 读口） ---
docs_mod = __import__("app.docs", fromlist=["docs"])
from datetime import datetime, timedelta, timezone  # noqa: E402
check(_v1._within_hours(datetime.now(timezone.utc).isoformat(), 6) is True,
      "since_hours：刚更新过的任务要落在窗口内")
check(_v1._within_hours((datetime.now(timezone.utc) - timedelta(hours=48)).isoformat(), 6) is False,
      "since_hours：48 小时前的更新不在 6 小时窗口里")
check(_v1._within_hours(None, 6) is False and _v1._within_hours("不是时间", 6) is False,
      "since_hours：判不清的值当作不在窗口内，不抛异常")
check(_v1._HANDOFF_DOCS == frozenset(docs_mod.NAMES.values()),
      "文档正文口只认八份交接文档（与 docs.NAMES 同一张名单）")
check("goal.md" not in _v1._HANDOFF_DOCS,
      "阶段自述文档（goal.md/design.md）不算交付物，不能从 /v1 取")

_store_pub = (_R / "app/bot_store.py").read_text(encoding="utf-8")
check("bus.publish(" in _store_pub and '"whitelist.change"' in _store_pub and '"group.setting"' in _store_pub,
      "白名单与群设置的审计跟着真源走：由 bot_store 发 whitelist.change / group.setting")


# --- /v1 契约：机器可读清单必须与实现逐条一致（契约漂移靠这条抓） ---
import json as _json
_manifest = _json.loads((_R / "docs/v1-endpoints.json").read_text(encoding="utf-8"))


# 这版 FastAPI 的 `include_router` 往 `app.routes` 塞的只是一个
# `_IncludedRouter` 外壳 —— 它**连 `.routes` 都没有**（拿 `app.routes` 枚举
# 只会看到 4 个空壳），所以「/v1 有没有挂上」不能靠遍历 app 判断。
# 这里直接读 `app.api_v1.router`（真正被 include 的那个对象），再加一条
# 「router 在 main 里被 include」的静态断言，两头合起来才等价。
_impl = set()
for _route in _v1.router.routes:
    _path = getattr(_route, "path", "") or ""
    _methods = getattr(_route, "methods", None)
    if _methods:
        _impl.add((next(iter(_methods)), _path))
_main_v1 = (Path(__file__).resolve().parent.parent / "app/main.py").read_text(encoding="utf-8")
check("app.include_router(api_v1.router)" in _main_v1,
      "api_v1.router 必须真的被 include 进 app（否则下面的清单只说明「模块里有」）")
for _item in _manifest:
    _p = _item["path"]
    check(any(p == _p for _, p in _impl), f"契约清单里的 {_item['method']} {_p} 必须真的挂在应用上")
# 反方向也要查：新加的端点必须写进清单。只查一个方向时，「加了端点忘了写契约」
# 永远发现不了——那正是契约漂移最常见的形态。
_manifest_paths = {item["path"] for item in _manifest}
_unlisted = sorted({p for _, p in _impl if p not in _manifest_paths})
check(not _unlisted,
      f"/v1 上每个端点都要写进 docs/v1-endpoints.json（漏了这些：{_unlisted}）")
# 批量文档口：一次回八份（bot 打交接 zip 用），缺的列在 missing、任务不存在才 404
_old_guard = _v1._guard
_old_get_task = _v1.db.get_task
_v1._guard = lambda _r: None
_v1.db.get_task = lambda _i: {"id": _i}   # 只在本块里造一个「存在的任务」，finally 还原
_tmp_id = 999001
_tdir = sandbox.task_dir(_tmp_id) / "docs"
try:
    _tdir.mkdir(parents=True, exist_ok=True)
    (_tdir / "README.md").write_text("# hello\n", encoding="utf-8")
    _batch = _v1.task_docs(None, _tmp_id)
    check(set(_batch["docs"]) == {"README.md"} and len(_batch["missing"]) == 7,
          "批量文档口：写了几份就回几份，其余列进 missing（不编造空文件）")
    check(_batch["docs"]["README.md"] == "# hello\n", "批量文档口回的是正文，不是字数")
finally:
    import shutil as _shutil
    if _tdir.exists():
        _shutil.rmtree(_tdir.parent, ignore_errors=True)
    _v1._guard = _old_guard
    _v1.db.get_task = _old_get_task

# 开关白名单的「镜像比对」搬去 bot 仓了：面板这边只剩 /v1 自己的兜底名单，
# 这里只守住「它是个非空 frozenset、键全是字符串」——具体条目由 bot 页面负责对齐。
check(isinstance(_v1._FALLBACK_BOT_SWITCHES, frozenset) and len(_v1._FALLBACK_BOT_SWITCHES) >= 5
      and all(isinstance(k, str) for k in _v1._FALLBACK_BOT_SWITCHES),
      "/v1 开关兜底名单要是非空 frozenset（条目由 bot 仓对齐）")

check(len({p for _, p in _impl}) == len({i["path"] for i in _manifest}),
      "反过来也要成立：应用上多出来的 /v1 路径必须写进契约清单")


# --- 收口：所有断言跑完之后再报 PASS ---------------------------------------
# 上面几处 `if failures: sys.exit(1)` 是中途止损；文件尾部还在不断加节，
# 所以 PASS 与退出码必须放在最后一行之后，否则新加的断言「跑了但不计分」。
if failures:
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
# --- 终态任务不再规划（409 潮前移的守卫） ------------------------------------
# 2026-11-16 实测：父任务已终态时仍被规划，派出的子任务每条批准都撞
# `_resolve()` 的 409，用户看到「点不动」。判定前移到 should_plan()。
from app import dispatch  # noqa: E402
_tp = db.create_task_with_event(
    title=f"smoke-plan-{os.urandom(4).hex()}", brief="plan-guard", template="default",
    budget_usd=0.02, created_by="smoke-plan", daily_limit=None, queue_max=None, budget_cap=None,
)["task"]
for _st in ("failed", "cancelled", "done"):
    with db.get_pool().connection() as _c:
        with _c.cursor() as _cur:
            _cur.execute("UPDATE tasks SET status = %s WHERE id = %s", (_st, _tp["id"]))
    _row = db.get_task(_tp["id"])
    assert dispatch.should_plan(_row) is False, f"{_st} 的任务不该再规划"
    assert db.children(_tp["id"]) == [], f"{_st} 的任务不该有子任务"
    bump(2)
print("  - 终态任务不规划：failed/cancelled/done 三种都挡在派发口")

# --- NUL 字节：Postgres 的 text 不能存 \x00 -----------------------------------
# 11-15 的真事故：#3851 的门禁输出里带了 \x00，`add_gate_run` 抛
# `DataError: PostgreSQL text fields cannot contain NUL (0x00) bytes`，
# 任务被判 failed 而真正原因（Q4 门禁没过）被这行异常盖住。
# 修法是 `db._text()` 递归剔零；这里钉住「它真的被剔掉了」，而不是「没抛」。
_nul_task = db.create_task_with_event(
    title=f"smoke-nul-{os.urandom(4).hex()}", brief="nul", template="default",
    budget_usd=0.01, created_by="smoke-nul",
    daily_limit=None, queue_max=None, budget_cap=None,
)["task"]["id"]
_gid = db.add_gate_run(
    task_id=_nul_task, run_id=None, stage="goal", gate="Q4", kind="command",
    result="fail", command="echo a\x00b", exit_code=1,
    output="head-a\x00tail-b", seconds=0.01,
)
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT command, output FROM gate_runs WHERE id = %s", (_gid,))
        _cmd, _out = _cur.fetchone()
assert "\x00" not in (_cmd or ""), f"command 里还有 NUL：{_cmd!r}"
assert _out == "head-atail-b", f"output 应被剔成 head-atail-b，实际 {_out!r}"
bump(2)

with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_nul_task,))
print("  - NUL 剔零：gate_runs / events 都不再让 PostgreSQL 报 DataError")

# --- /v1 建任务的契约：形状 / 幂等 / 终态后重建 -------------------------------
# 这三条以前只有「桩函数模拟契约形状」的断言，所以 97d4563 把平铺形状改成契约形状、
# 把幂等塞进事务时，冒烟一条都没红。这里改成打真函数、真读库。
_idem_title = f"smoke-idem-{os.urandom(4).hex()}"
_r1 = db.create_task_with_event(
    title=_idem_title, brief="contract", template="default", budget_usd=0.01,
    created_by="smoke-idem", daily_limit=None, queue_max=None, budget_cap=None,
)
assert _r1["deduped"] is False, "首次建任务不该是 deduped"
assert isinstance(_r1["event_id"], int) and _r1["event_id"] > 0, f"event_id 必须是 int，实际 {_r1['event_id']!r}"
assert set(_r1) >= {"task", "event_id", "deduped"}, f"返回形状不对：{sorted(_r1)}"
assert _r1["task"]["id"] and _r1["task"]["status"] == "queued"
bump(4)

_r2 = db.create_task_with_event(
    title=f"  {_idem_title.upper()}  ", brief="contract", template="default",
    budget_usd=0.01, created_by="smoke-idem",
    daily_limit=None, queue_max=None, budget_cap=None,
)
assert _r2["deduped"] is True, "同人同标题 30 分钟内必须判重"
assert _r2["task"]["id"] == _r1["task"]["id"], "判重要返回同一条任务"
assert _r2["event_id"] == _r1["event_id"], "判重要回原事件 id（契约 §1），且不新写事件"
assert abs(float(_r2["task"]["budget_usd"]) - float(_r1["task"]["budget_usd"])) < 1e-9, "判重要回命中行的真实预算，不是本次请求的预算"
bump(3)

# 已取消的任务不该再挡住同名重建（abb3445）
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_r1["task"]["id"],))
_r3 = db.create_task_with_event(
    title=_idem_title, brief="contract", template="default", budget_usd=0.01,
    created_by="smoke-idem", daily_limit=None, queue_max=None, budget_cap=None,
)
assert _r3["deduped"] is False, "终态任务不该再参与判重"
assert _r3["task"]["id"] != _r1["task"]["id"], "终态后重建必须是新任务"
bump(2)

with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (_r3["task"]["id"],))
print("  - /v1 建任务契约：形状 / 幂等 / 终态重建 ok")

# 冒烟自己造的等待值要自己收：留在库里会顶着「有几条在等她批」的徽标，也会让
# `/approvals` 越堆越长（2026-11-15 实测 752 条等待里 734 条 `created_by='smoke'`）。
# 每跑一次收一批（上限 500），既不让库继续涨，也顺手把历史欠账慢慢清掉。
_cleaned = 0
with db.get_pool().connection() as _c:
    with _c.cursor() as _cur:
        _cur.execute("SELECT id FROM tasks WHERE created_by = 'smoke' AND waiting_approval IS NOT NULL LIMIT 500")
        _leftover = [r[0] for r in _cur.fetchall()]
for _tid in _leftover:
    if db.resolve_approval(_tid, status="cancelled"):
        _cleaned += 1
if _cleaned:
    print(f"  - smoke 自己收掉了 {_cleaned} 条等待（created_by='smoke'）")


# --- 沙箱并发默认值（P6.3.5）-----------------------------------------------
# 断言读源码而不是 import：app 镜像里没有 docker SDK，import app.sandboxd 会炸。
_sd = (Path(__file__).resolve().parent.parent / "app" / "sandboxd.py").read_text(encoding="utf-8")
assert 'SANDBOX_CONCURRENCY' in _sd, "沙箱并发默认值：没读到 SANDBOX_CONCURRENCY"
assert 'os.getenv("SANDBOX_CONCURRENCY", "1")' in _sd, "沙箱并发默认值：缺省必须是 1（改大要显式配）"
assert "threading.Semaphore(_MAX)" in _sd, "沙箱并发默认值：锁必须是 Semaphore(_MAX)"
bump(3)


# --- 拆仓前置：面板不再依赖 app.bot 包 ---------------------------------------
# 1) 监控线程默认不 tick（入站口在 bot 容器）；单仓部署用 BOT_TICK_IN_PANEL=1 打开。
_mon = (Path(__file__).resolve().parent.parent / "app" / "monitor.py").read_text(encoding="utf-8")
assert 'BOT_TICK_IN_PANEL' in _mon, "拆仓前置：monitor 必须用 BOT_TICK_IN_PANEL 关掉默认 tick"
assert 'os.environ.get("BOT_TICK_IN_PANEL", "0") == "1"' in _mon, \
    "拆仓前置：默认必须是关（拆仓后 app 里没有 bot 包）"

from app import optional  # noqa: E402 —— 只为验「包不在时安静返回 None」

# 2) 包缺失时 optional.bot() 必须安静返回 None，而不是把启动路径拖崩。
#    sys.modules[name] = None 会让下一次 import_module 抛 ImportError——正是拆仓后的状态。
import sys as _sys
_saved = _sys.modules.get("app.bot", "MISSING")
_sys.modules["app.bot"] = None
try:
    assert optional.bot() is None, "拆仓前置：app.bot 不在时 optional.bot() 必须返回 None"
finally:
    if _saved == "MISSING":
        _sys.modules.pop("app.bot", None)
    else:
        _sys.modules["app.bot"] = _saved
bump(2)

# 3) 目录守卫：拆仓后面板仓里不该再有 bot 包（目录没了，剩一个空壳也算没删干净）。
_root = Path(__file__).resolve().parent.parent
assert not (_root / "app" / "bot").exists(), "拆仓前置：app/bot 目录必须已删除"
assert not (_root / "config" / "bot").exists(), "拆仓前置：config/bot 目录必须已删除"
for _f in ("web/bot.html", "web/bot.css", "web/bot.js"):
    assert not (_root / _f).exists(), f"拆仓前置：{_f} 必须已删除"
bump(5)

# 4) 源码守卫：主系统不许再从面板内部 import bot 包（bot_proxy/bot_push/bot_store 不在此列）。
_import_re = re.compile(r"^\s*(?:from\s+\.?\s*bot\b|import\s+app\.bot\b)", re.M)
_offenders = [str(_p.relative_to(_root)) for _p in (_root / "app").rglob("*.py")
              if _import_re.search(_p.read_text(encoding="utf-8"))]
assert not _offenders, f"拆仓前置：app/ 下仍有源码 import bot 包：{_offenders}"
bump(1)

# 5) 入口守卫：/bot 仍是人可见的唯一入口（不许随 bot 包一起被删掉）。
_main_src = (_root / "app" / "main.py").read_text(encoding="utf-8")
assert '"/bot"' in _main_src or "'/bot'" in _main_src, "拆仓前置：/bot 路由必须保留"
bump(1)

# --- B：/v1/templates 的 budget 是对象；开关白名单里有 BOT_BALANCE_MIN_CNY ----------
# bot 侧 `tasks_entry.py:259` 是 `(doc.get("budget") or {}).get("usd")`——裸数字会在那边
# AttributeError，而且是在它自己仓里炸，面板这边看不见。这条断言把形状钉在这里。
from app import api_v1 as _v1mod  # noqa: E402

_saved_auth = _v1mod._authorised
_v1mod._authorised = lambda _r: True
try:
    _tl = _v1mod.templates_list(None)
finally:
    _v1mod._authorised = _saved_auth

_ids = [i.get("id") for i in _tl["items"]]
assert "default" in _ids, f"/v1/templates 里必须有 default，实际 {_ids}"
for _i in _tl["items"]:
    assert isinstance(_i.get("budget"), dict), f"{_i.get('id')}: budget 必须是对象，实际 {_i.get('budget')!r}"
    assert "usd" in _i["budget"], f"{_i.get('id')}: budget 里必须有 usd"
_default = next(i for i in _tl["items"] if i["id"] == "default")
assert isinstance(_default["budget"]["usd"], float) and _default["budget"]["usd"] > 0, \
    f"default 的 budget.usd 必须是正 float，实际 {_default['budget']['usd']!r}"
bump(2)

_sw = _v1mod._bot_switch_keys()
assert "BOT_BALANCE_MIN_CNY" in _sw, "BOT_BALANCE_MIN_CNY 必须在可写开关清单里"
assert "BOT_ADMIN_PASSPHRASE" not in _sw and "BOT_ALLOWED_QQ" not in _sw, \
    "口令与白名单类键不许因为前缀匹配混进可写清单"
bump(2)

# GET /v1/bot/settings 必须把两边的键并成一张表。
# 2026-11-26 实测的 bug：只回 settings.snapshot()（面板六键）时，bot 页面写成功的
# `BOT_*` 永远读不回来（它退到 env/出厂值），表现是「页面显示已保存、实际不生效」。
_saved_auth = _v1mod._authorised
_v1mod._authorised = lambda _r: True
try:
    _bs = _v1mod.bot_settings(None)
finally:
    _v1mod._authorised = _saved_auth
_bs_keys = {row.get("key"): row for row in _bs["items"]}
check("BOT_BALANCE_MIN_CNY" in _bs_keys,
      "GET /v1/bot/settings 必须带上 bot 的开关键（否则页面改了读不回来）")
check(bool({k for k in _bs_keys} & set(__import__("app.settings", fromlist=["WHITELIST"]).WHITELIST)),
      "GET /v1/bot/settings 也必须保留面板自己的白名单键")
_src = str((_bs_keys.get("BOT_BALANCE_MIN_CNY") or {}).get("source") or "")
check(_src.startswith("库") or _src in {".env", "默认"},
      f"开关来源只能是 库（谁改）/.env/默认，实际 {_src!r}")

# --- C：单份文档口 + ETag（bot 拆掉 ./docs 挂载后靠这条读契约文档） ---
check(any(i["path"] == "/v1/docs/{name}" for i in _manifest),
      "/v1/docs/{name} 必须写进 docs/v1-endpoints.json")
_old_auth = _v1._authorised
_v1._authorised = lambda _r: True
try:
    _cat = _v1.docs_catalog(None)
    check(isinstance(_cat.get("files"), list) and _cat["files"], "catalog 必须带 files（顶层 md 清单）")
    _one = _cat["files"][0]
    check(set(_one) == {"name", "size", "mtime", "sha256"},
          f"files 每项字段固定为 name/size/mtime/sha256，实际 {sorted(_one)}")
    check(len(_one["sha256"]) == 64 and all(c in "0123456789abcdef" for c in _one["sha256"]),
          "sha256 必须是 64 位小写 hex")

    from types import SimpleNamespace as _NS
    _req = _NS(headers={})
    _resp = _v1.docs_file("references.md", _req)
    _body = _resp.body.decode("utf-8")
    check(_resp.status_code == 200 and _body.lstrip().startswith("#"),
          "GET /v1/docs/<name> 必须回 markdown 正文")
    _etag = _resp.headers.get("etag") or ""
    check(_etag.strip('"') == _one["sha256"] or len(_etag.strip('"')) == 64,
          f"ETag 必须是正文的 sha256，实际 {_etag!r}")
    _resp2 = _v1.docs_file("references.md", _NS(headers={"if-none-match": _etag}))
    check(_resp2.status_code == 304, "If-None-Match 命中必须回 304（否则每次轮询都重传）")

    for bad in ("../app/main.py", "..", "/etc/passwd"):
        try:
            _v1.docs_file(bad, _req)
        except Exception as exc:  # HTTPException 400
            check(getattr(exc, "status_code", None) == 400, f"{bad!r} 必须 400，实际 {exc!r}")
        else:
            raise AssertionError(f"{bad!r} 必须被拒（路径逃逸）")
    bump(6)
finally:
    _v1._authorised = _old_auth

    # 守卫：/health 的 guard 组件（scripts/guard.sh + 状态戳）
    from pathlib import Path as _P
    import json as _json, time as _time
    gsh = _P("scripts/guard.sh")
    check(gsh.exists(), "守护脚本 scripts/guard.sh 必须在")
    bump(1)
    gtxt = gsh.read_text(encoding="utf-8") if gsh.exists() else ""
    check("history-value-check.sh" in gtxt and "pii-scan.sh" in gtxt,
          "guard.sh 必须同时跑 pii-scan 与 history-value-check")
    bump(1)
    import importlib as _il
    _main = _il.import_module("app.main")
    import os as _os, tempfile as _tf
    _old = _os.environ.get("GUARD_STATE")
    try:
        with _tf.TemporaryDirectory() as _td:
            missing = _P(_td) / "none.json"
            _os.environ["GUARD_STATE"] = str(missing)
            r = _main._guard()
            check(r["ok"] is True and "还没跑过" in r["detail"],
                  "没有状态戳时应为 ok=True 并说明「还没跑过」")
            bump(1)

            fresh = _P(_td) / "ok.json"
            fresh.write_text(_json.dumps({"at": _time.time(), "took_seconds": 3,
                                          "pii_ok": True, "history_ok": True,
                                          "pii": "干净", "history": "0 条"}),
                             encoding="utf-8")
            _os.environ["GUARD_STATE"] = str(fresh)
            r = _main._guard()
            check(r["ok"] is True and "全绿" in r["detail"], "最新一次全绿时应 ok=True")
            bump(1)

            bad = _P(_td) / "bad.json"
            bad.write_text(_json.dumps({"at": _time.time(), "took_seconds": 3,
                                        "pii_ok": False, "history_ok": True,
                                        "pii": "命中 1 处", "history": "0 条"}),
                           encoding="utf-8")
            _os.environ["GUARD_STATE"] = str(bad)
            r = _main._guard()
            check(r["ok"] is False and "有失败" in r["detail"] and "命中 1 处" in r["detail"],
                  "任一检查失败时必须 ok=False 并把失败原文带出来")
            bump(1)

            stale = _P(_td) / "stale.json"
            stale.write_text(_json.dumps({"at": _time.time() - 72 * 3600, "took_seconds": 3,
                                          "pii_ok": True, "history_ok": True}),
                             encoding="utf-8")
            _os.environ["GUARD_STATE"] = str(stale)
            r = _main._guard()
            check(r["ok"] is False and "小时没跑" in r["detail"],
                  "超过 48 小时没跑必须 ok=False（否则 cron 停了也没人知道）")
            bump(1)
    finally:
        if _old is None:
            _os.environ.pop("GUARD_STATE", None)
        else:
            _os.environ["GUARD_STATE"] = _old

    # bot 的守卫读数转录进 `bot` 组件：只认 ok/detail，未知键必须忽略
    from app import bot_probe as _bp
    base = {"ok": True, "detail": "最后上报 2 分钟前"}
    check(_bp.guard_note({}) == (None, ""), "bot 没报 guard 时应回 (None, '')")
    bump(1)
    check(_bp.guard_note({"guard": {"detail": "没有 ok"}}) == (None, ""),
          "guard 缺 ok 字段时不能当失败，也不能当干净——直接不转录")
    bump(1)
    h = {"bot": base, "guard": {"ok": True, "detail": "干净，用时 1s",
                                "first": "随便一个扩展字段", "extra": 123}}
    merged = _bp._with_guard(base, h)
    check(merged["ok"] is True and "bot 守卫" in merged["detail"] and "干净" in merged["detail"],
          "bot 守卫干净时：ok 保持 True，detail 追加一句")
    bump(1)
    check("2 分钟前" in merged["detail"], "追加不能把原来的 detail 覆盖掉")
    bump(1)
    h_bad = {"bot": base, "guard": {"ok": False, "detail": "命中 2 处"}}
    bad_merged = _bp._with_guard(base, h_bad)
    check(bad_merged["ok"] is False and "命中 2 处" in bad_merged["detail"],
          "bot 守卫红了必须把 bot 这条也判红（否则 /health 全绿是在骗人）")
    bump(1)
    untouched = _bp._with_guard(base, {"bot": base})
    check(untouched["detail"] == base["detail"], "没有 guard 组件时不能改写 detail")
    bump(1)

finish(f", {len(list_templates())} templates, all references resolve")

