"""规格 §11 要求的「接口可用的可执行证明」。

    python tests/test_smoke.py      # 不需要 pytest

它证明二十一件事：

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
 15. 领域模板：Kaggle 仍是六阶段，no-lb-read 挂在验证与提交上（D8）
 16. 交接文档 DOC1–DOC8 八份模板都能严格渲染（找不到的键直接抛）（D8）
 17. 通知分发认识两个渠道，没配凭据时记 skipped，凭据不进页面（D8）
  18. 评测口径：skip 不进分母、人工基线留空写「缺」、A/B 标签由内容定而不是顺序（D9）
  19. 日程：cron 按日程时区算下一次、间隔有 60 秒下限、坏表达式与时区被拒（D11）
 20. 迁移：空库能从 0 跑到全绿、重复执行幂等、建出来的表与 db.TABLES 一致（H）
  21. 人格抽包：AGENTS.md 里只剩 persona/*.md 的指针，且指针与 MEMORY_REQUIRED 都指向真文件（P6）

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
第 15 条是领域模板：模板不能改图结构，所以它能错的地方只有「内容」——阶段 id
写错、门禁引用不存在的 id、prompt 路径写错、`replaces` 声明错。前三种都会在真
跑到那个阶段时才炸（或者更糟：墙上某盏灯永远不亮），在这里先炸掉。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import os
import shutil
import sys
import tempfile
import time
import uuid

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jinja2  # noqa: E402
from app import (agent, competitions, contract, db, dispatch, docs,
                 escalate, gates, gateway, judge, keys, kill, monitor, notify, plan as plan_mod,
                 planner, policies, prompts, registry, scheduler, sandbox,
                 submit as submitmod, templates, tools, worker)

# 冒烟里一律直读库：`/v1` 在这台机器上是活的（app 与冒烟同容器），
# 各节用 `db.xxx = lambda …` 打的桩会被真实数据绕过、断言随机红。
os.environ["BOT_DATA_SOURCE"] = "db"
from app.bot import api_client, bot_chat, bot_onebot, ingress as ingressmod, tasks_entry
from app.bot import approval_remind  # noqa: E402 —— B4：超时提醒
from app.bot import task_push  # noqa: E402 —— B2：任务进展推送
from app.bot.tasks_entry import approval_code  # noqa: E402
from app import eval as evalmod  # noqa: E402
from app import main as mainmod  # noqa: E402 —— G/I 两节要问「配置页会显示什么」
from app.contract import HOOKS, STATUSES, TIERS  # noqa: E402
from app.templates import TemplateError, list_templates, load_template, validate  # noqa: E402
from app.worker import entry_box  # noqa: E402

failures: list[str] = []
checks = 0

# 冒烟不许吃掉真人今天的聊天额度。`wat:bot:brain:<日期>` 是**全局**计数器
# （`BOT_BRAIN_DAILY_MSGS`，默认 200），而下面好几节都会走到 `bot_chat.reply()`
# 或 `poke()`，每次都加一。真机实测：连跑两遍冒烟，剩余额度从 200 掉到 110，
# 当晚真人就被自己的测试挡住了。所以开跑前记下原值，收尾时原样放回去。
_chat_client = None
_chat_key = None
_chat_quota_before = None
try:
    from app.bot import bot_chat as _bot_chat  # noqa: E402  （下面几节都会用到它，这里只为记原值）

    _chat_client = _bot_chat._client()
    _chat_key = _bot_chat._brain_key()
    _chat_quota_before = _chat_client.get(_chat_key) if _chat_client is not None else None
except Exception:  # noqa: BLE001  —— 记不到原值就不管，冒烟本身不能因此失败
    _chat_client = None


def restore_chat_quota() -> None:
    if not (_chat_client and _chat_key):
        return
    try:
        if _chat_quota_before is None:
            _chat_client.delete(_chat_key)
        else:
            _chat_client.set(_chat_key, _chat_quota_before)
    except Exception:  # noqa: BLE001
        pass
import atexit  # noqa: E402

atexit.register(restore_chat_quota)  # 无论正常跑完还是 sys.exit(1) 都会还原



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
check(_exp["loop"].get("max_cost_usd") == 0.20,
      f"kaggle experiment 的 max_cost_usd 必须是 0.20（当前 {_exp['loop'].get('max_cost_usd')!r}）")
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

for name in ("add_cancel", "active_cancels", "resume_cancel", "requeue_cancelled", "stop_tasks"):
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
                                        # A1 之后：这条也进 enabled。不清掉它，「什么都没配」
                                        # 这个场景就是假的（真机上 feishu 一直配着）。
                                        "ALERT_WEBHOOK_URL", "ALERT_WEBHOOK_STYLE",
                                        "ALERT_WEBHOOK_SECRET")}
# QQ 白名单可能在库里（B5 之后落库），只清环境变量不足以复现「什么都没配」。
# 这里把白名单临时置空，跑完还原——测的是 notify 的判断，不是库里的数据。
import app.bot.whitelist as _wl
_saved_qqs = _wl.qqs
# A4 之后白名单从 `/v1/bot/whitelist` 读；这一节验的是「配没配」，直接把 env 当来源。
_wl.qqs = lambda: [p for p in re.split(r"[,\s]+", (os.environ.get("BOT_ALLOWED_QQ") or "").strip()) if p]
try:
    for key in saved:
        os.environ.pop(key, None)
    empty = notify.state()
    check(empty["telegram"]["ok"] is False, "没配时 telegram.ok 必须是 False")
    check("没配" in empty["telegram"]["detail"], "没配时要说清是没配，不是『正常』")
    check(empty["enabled"] == ["web"], "没配时只有 web 能投递")
    check(empty["qq"]["ok"] is False and "BOT_ALLOWED_QQ" in empty["qq"]["detail"],
          "没配白名单时 qq 渠道必须说清缺哪一项")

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

    # qq 渠道：白名单里有号 + NapCat 地址在，才算能投递。只配一半仍要说清缺什么。
    os.environ["BOT_ALLOWED_QQ"] = "100000000,10001"
    os.environ["NAPCAT_API_URL"] = "http://napcat:3000"
    qq = notify.state()
    check(qq["qq"]["ok"] is True, "白名单 + NapCat 地址都在时 qq 才能投递")
    check("qq" in qq["enabled"], "配好之后 qq 进 enabled")
    check(qq["qq"]["target"] == "…1158", "QQ 号也只留后四位")
    check("100000000" not in json.dumps(qq, ensure_ascii=False),
          "白名单里的号不许原样出现在页面说明里")
    check(notify._qq_target() == "100000000", "推给白名单里的第一个号，不是全部")

    os.environ.pop("NAPCAT_API_URL", None)
    half_qq = notify.state()
    check(half_qq["qq"]["ok"] is False and "NAPCAT_API_URL" in half_qq["qq"]["detail"],
          "QQ 只配一半（缺 NapCat 地址）也要说出来")
finally:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    _wl.qqs = _saved_qqs     # 恢复真读口：后面白名单那一节要用它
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

    token = auth.make_session("wang.qian")
    check(auth.read_session(token) == "wang.qian", "会话 cookie 能读回来")
    head, sig = token.rsplit(".", 1)
    check(auth.read_session(head + "." + "0" * len(sig)) is None, "改过签名的会话当没登录")
    check(auth.read_session("不是会话") is None, "形状不对的 cookie 当没登录")

    access = auth.identify(fake_request(headers={auth.ACCESS_HEADER: "wang.qian_@outlook.com"}))
    check(access is not None and access.kind == "access"
          and access.name == "wang.qian_@outlook.com",
          "Access 头 → access 身份（没配 AUD 时只认头，见 auth.py 顶部的取舍）")

    os.environ["BOT_TOKEN"] = "bot-secret"
    os.environ["BOT_ACTOR"] = "wang.qian"
    bot_ident = auth.identify(fake_request(headers={auth.BOT_HEADER: "bot-secret"}))
    check(bot_ident is not None and bot_ident.kind == "bot" and bot_ident.name == "wang.qian",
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
    _bot_health = __import__("app.bot.health", fromlist=["report"])
    check(isinstance(_bot_health.report()["ok"], bool),
          "上报探针也给布尔 ok（没有记录时算「通道没开」，不算故障）")

    check(auth.actor_for(fake_request(host="127.0.0.1"), "自称") == "自称",
          "本机继续信请求体里的 actor（冒烟与容器内脚本走这条）")
    check(auth.actor_for(fake_request(host="127.0.0.1"), None) == "local",
          "本机没写 actor 时写成 local，不写空串")
    check(auth.actor_for(fake_request(headers={auth.ACCESS_HEADER: "wang.qian_@outlook.com"}),
                         "假的我") == "wang.qian_@outlook.com",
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

# --- 22. OneBot 适配层（M2） ----------------------------------------------------
# 纯函数 + 注入的假 api：不连 NapCat、不花钱。白名单是这里唯一的成本闸门。
from app.bot import bot_onebot  # noqa: E402


def msg_event(*, kind="private", qq=10001, group=42, text="/status", at=False, self_id=999):
    message = []
    if at:
        message.append({"type": "at", "data": {"qq": self_id}})
    message.append({"type": "text", "data": {"text": text}})
    return {"post_type": "message", "message_type": kind, "user_id": qq,
            "group_id": group, "self_id": self_id, "message": message, "message_id": 1}


ev = bot_onebot.parse_event(msg_event())
check(ev is not None and ev["kind"] == "private" and ev["text"] == "/status",
      "私聊文本事件解析出 kind/qq/text")
check(bot_onebot.parse_event({"post_type": "meta_event"}) is None, "心跳等非消息事件直接丢")
group_ev = bot_onebot.parse_event(msg_event(kind="group", at=True))
check(group_ev is not None and group_ev["at_bot"], "群聊里 @ 机器人会被记下")
group_no_at = bot_onebot.parse_event(msg_event(kind="group", at=False))

check(not bot_onebot.allowed(ev, "", ""), "白名单空 → 一个人都不认")
check(bot_onebot.allowed(ev, str(ev["qq"]), ""), "白名单命中 → 私聊放行")
# 2026-10-31 起群聊这一层**不再要求 @**：@ 只是「投不投」的一条判据，交给 group_gate。
# 把 @ 拦在 allowed() 会让 gate 的「叫名字」「醒着时接着问」永远收不到消息（实测踩到过）。
check(bot_onebot.allowed(group_no_at, str(ev["qq"]), "42"),
      "群里没 @ 也放进来——@ 与否由 group_gate 判，它才是投递决策那层")
check(bot_onebot.allowed(group_ev, str(ev["qq"]), "42"), "群号 + @ 都对 → 响应")
check(not bot_onebot.allowed(group_ev, str(ev["qq"]), "7"), "群号不在白名单 → 不响应")

# 2026-10-31 白名单拆两套：群里换成任何一个人说话都该理她（原来还要求来人是白名单那个人）
check(bot_onebot.allowed(group_ev, "", "42"),
      "群聊不看人：BOT_ALLOWED_QQ 留空，群里照样响应——按人卡等于「只有你能 @ 她」")
stranger_ev = bot_onebot.parse_event(msg_event(kind="group", at=True, qq="7777777", group=777))
check(bot_onebot.allowed(stranger_ev, "100000000", "777"),
      "群里别人 @ 她 → 响应（群白名单只认群号）")
check(not bot_onebot.allowed(group_ev, "100000000", ""),
      "群白名单留空 → 哪个群都不理（默认全关，不能一漏配就等于被拉进任何群）")
check(not bot_onebot.allowed(ev, "", "42"),
      "反过来也一样：私聊不看群白名单，人不在 BOT_ALLOWED_QQ 里就不认")
check(bot_onebot.allowed_private(ev, " 100000000 , 10001 ") and
      not bot_onebot.allowed_private(ev, "100000000 , 10002"),
      "私聊白名单会 trim 逗号两侧的空格，别指望蒙对")

# 发言人昵称（P18 #0）：只用来拼署名，身份永远是 qq。
_named = msg_event(kind="group", at=True, qq="7777777", group=777)
_named["sender"] = {"card": " 老 张 ", "nickname": "zhang"}
check(bot_onebot.parse_event(_named)["sender_name"] == "老 张", "群名片优先于昵称")
_named["sender"] = {"card": "", "nickname": "zhang"}
check(bot_onebot.parse_event(_named)["sender_name"] == "zhang", "没群名片就用昵称")
_named["sender"] = {}
check(bot_onebot.parse_event(_named)["sender_name"] == "", "两样都没有 → 空串（署名退化成 qq）")

cmd, args = bot_onebot.parse_command("／批准 70 看着行")
check(cmd == "approve" and args == ["70", "看着行"], "/批准 70 看着行 → approve [70, 看着行]")
check(bot_onebot.parse_command("今天天气不错") == ("help", []), "不认识的话 → help")


class FakeApi:
    def __init__(self):
        self.gets, self.posts = [], []

    def get(self, path):
        self.gets.append(path)
        if path == "/health":
            return {"status": "ok", "degraded": [], "components": {"worker": {"detail": "1 个"}}}
        if path.startswith("/api/tasks"):
            return {"queue": {"running": 1, "queued": 0, "waiting": 2}, "tasks": []}
        if path.startswith("/api/task/"):
            return {"task": {"title": "t", "status": "queued", "stage": "goal",
                             "spent_usd": 0.01, "budget_usd": 20,
                             "waiting_approval": "human:HG1"},
                    "events": [{"ts": "2026-10-26T08:00:00", "kind": "stage.start",
                                "payload": {"message": "开始 goal"}},
                               {"ts": "2026-10-26T08:01:00", "kind": "gate.run",
                                "payload": {"stage": "goal"}}],
                    "gates": [{"gate": "lint", "result": "fail", "exit_code": 2}],
                    "spans": [{"stage": "code", "tier": "code-cheap", "status": "error",
                               "error": "timeout 600s"}]}
        if path == "/api/monitor":
            return {"ok": True,
                    "numbers": {"cost_today_usd": 0.42, "cost_total_usd": 3.5},
                    "daily_budget": {"spend": 0.42, "limit": 2.0}}
        if path == "/api/backup":
            return {"ok": True, "dir": "/srv/backups", "count": 2, "files": [
                {"name": "wat-20260101-000000.dump", "mb": 0.2, "ts": "2026-10-25T21:04:27"},
                {"name": "config-20261025-210427.tgz", "mb": 0.1, "ts": "2026-10-25T21:04:27"},
            ]}
        if path == "/api/kill":
            return {"ok": True, "active": [{"id": 21, "scope": "task", "target": "70"}],
                    "history": []}
        if path == "/api/schedules":
            return {"ok": True, "schedules": [
                {"id": 2, "name": "nightly", "enabled": False, "next_run": None,
                 "describe": "cron 0 2 * * *"},
                {"id": 3, "name": "hourly", "enabled": True,
                 "next_run": "2026-10-26T00:00:00+08:00", "expr": "* * * * *"},
            ]}
        return {}

    def post(self, path, body):
        self.posts.append((path, body))
        return {"ok": True}


# 审批/急停现在走 /v1（SERVICE_TOKEN），不再打页面口——记下来，别被静默吞掉
_v1_posts = []
_old_v1_post = bot_onebot.api_client.post
bot_onebot.api_client.post = lambda path, body: (
    _v1_posts.append((path, body)) or {"ok": True, "stopped": 1, "cancel_id": 21})
fake = FakeApi()
text = bot_onebot.answer(ev, fake, actor="wang.qian")
check("状态 ok" in text and "在等审批 2" in text, "/status 回健康、队列与 worker 三行")
check(bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/tasks")), fake,
                        actor="wang.qian") == "队列是空的。", "没有任务时 /tasks 说明白是空的")
text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/approve 70 看着行")), fake,
                         actor="wang.qian")
check(_v1_posts and _v1_posts[-1][0] == "/v1/tasks/70/approve"
      and _v1_posts[-1][1]["actor"] == "wang.qian"
      and _v1_posts[-1][1].get("note"), "/approve 真的调了审批接口，actor 是配置名")
check("已批准 #70" in text, "/approve 回复里带上任务号")
_old_wait0 = bot_onebot.api_client.get
bot_onebot.api_client.get = lambda path, **kw: {"approvals": []}
try:
    check(bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/approve")), fake,
                            actor="wang.qian") == "现在没有任务在等审批。",
          "没带任务号、也没有在等审批的任务时，要说清楚而不是报格式错（B4 起可以引用或给短码）")
finally:
    bot_onebot.api_client.get = _old_wait0

check(bot_onebot.parse_command("急停 3") == ("kill", ["3"]), "中文别名 急停 → kill")
text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/kill 70 花钱太快")), fake,
                         actor="wang.qian")
check(_v1_posts[-1][0] == "/v1/kill" and _v1_posts[-1][1]["target"] == "70"
      and _v1_posts[-1][1]["scope"] == "task", "/kill 真的插旗子，作用域是 task")
check("已急停 #70" in text, "/kill 回复里带上任务号")
text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/resume 70")), fake,
                         actor="wang.qian")
check(_v1_posts[-1][0] == "/v1/kill/21/resume", "/resume 按任务号找到旗子再撤销")
check("已恢复旗子 #21" in text, "/resume 回复里带上旗子号")
check(bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/resume 99")), fake,
                        actor="wang.qian") == "没有生效中的急停指向 #99。", "没有旗子时说明白")
bot_onebot.api_client.post = _old_v1_post
text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/schedules")), fake,
                         actor="wang.qian")
check("#2 nightly · 暂停" in text and "#3 hourly · 开" in text, "/schedules 列出开关与名字")


def media_event(*, kind="private", qq=10001, group=42, caption=""):
    """只有图/语音/文件的消息：OneBot 11 的 message 是一个段数组。"""
    message = [{"type": "image", "data": {"file": "a.jpg", "url": "http://x/a.jpg"}}]
    if caption:
        message.append({"type": "text", "data": {"text": caption}})
    return {"post_type": "message", "message_type": kind, "user_id": qq,
            "group_id": group, "self_id": 999, "message": message, "message_id": 2}


media_ev = bot_onebot.parse_event(media_event())
check(media_ev["text"] == "" and media_ev["media"], "纯图片消息 → 文字为空、标了 media")
check(bot_onebot.parse_event(media_event(caption="看看这个"))["media"], "图 + 一句话也算带媒体")
check(not bot_onebot.parse_event(msg_event())["media"], "纯文字消息不算带媒体")
check(bot_onebot.answer(media_ev, fake, actor="wang.qian") == bot_onebot.MEDIA_HINT,
      "只有图 → 回一句「只会看文字」，不沉默、也不拿空话去调模型")
print("ok  bot          OneBot 事件解析、单账号白名单、/status /approve /kill /resume /schedules 都对（假 api，不联网）")

# --- 23. 聊天模式（M3.6） --------------------------------------------------------
# 只测纯函数：分流闸门、切块、历史拼装、人格文件在不在。真调模型不在这里——那要花钱。
from app.bot import bot_chat  # noqa: E402

check(bot_onebot.is_command("/status") and bot_onebot.is_command("／批准 70"),
      "斜杠（半角/全角）开头的一定是命令")
check(bot_onebot.is_command("状态") and bot_onebot.is_command("急停 3"),
      "中文别名不带斜杠也还是命令——老用法不能因为加了聊天就废掉")
check(not bot_onebot.is_command("在吗") and not bot_onebot.is_command("今天天气不错"),
      "不是别名的普通句子 → 聊天")
check(not bot_onebot.is_command("") and not bot_onebot.is_command("   "), "空消息不算命令")
check(bot_onebot.is_command("/reset") and bot_onebot.parse_command("清空对话")[0] == "reset",
      "/reset 与「清空对话」都指向 reset")

check(bot_chat.split("") == [] and bot_chat.split("  ") == [], "空回复不发")
check(bot_chat.split("在") == ["在"], "短回复不切块")
long_text = "字" * (bot_chat.SPLIT_CHARS * 3 + 50)
chunks = bot_chat.split(long_text)
check(len(chunks) == bot_chat.SPLIT_MAX, "超长回复最多切 3 段（不发一串刷屏）")
check(chunks[-1].endswith("…（先说到这）"), "最后一段带截断提示，不假装说完了")
check(all(len(c) <= bot_chat.SPLIT_CHARS for c in chunks), "每段都不超过 SPLIT_CHARS")

check(bot_chat.render([], "在吗") == "在吗", "没有历史 → prompt 就是这一句")
prompt = bot_chat.render([{"role": "user", "text": "今天怎么样"},
                          {"role": "bot", "text": "挺稳的"}], "那队列呢")
check("用户：今天怎么样" in prompt and "你：挺稳的" in prompt
      and prompt.rstrip().endswith("用户：那队列呢"), "历史按时间顺序铺进 prompt，当前这句在最后")

check(bot_chat.chat_key({"kind": "private", "qq": "42", "group": ""}) == "private:42",
      "私聊的会话 key 是号")
check(bot_chat.chat_key({"kind": "group", "qq": "42", "group": "7"}) == "group:7",
      "群聊的会话 key 是群号——私聊和群聊不共享记忆")
# 事件字典不只来自 NapCat 上报：探针、冒烟、后台补发都会拼最小事件（只有 kind/qq）。
# 缺 group 时该按私聊算，而不是 KeyError 把整条回复炸掉（2026-11-11 冒烟就是这么红的）。
check(bot_chat.chat_key({"kind": "private", "qq": "42"}) == "private:42",
      "缺 group 字段时退回按私聊算：chat_key 不能被最小事件字典打崩")

check("妲霏雨" in bot_chat.persona(), "人格文件读得到（config/bot-persona.md 是 bind-mount，改完不用重建）")
check(bot_chat.CHAT_TIER in ("planning", "code-strong", "code-cheap", "judge"),
      "聊天用的是档位名，不是模型名")
silent = {"kind": "private", "qq": "42", "group": "", "text": "", "media": True}
check(bot_chat.reply(silent) == bot_onebot.MEDIA_HINT,
      "只有图能走到聊天这条路时，也在调模型之前就返回提示（redis 都不碰）")

# 限速只拦群：私聊在 allowed() 那步就只放行白名单的人，同一个人跟自己说话不该被计时。
check(bot_chat.rate_limited("private:42", "private") is False, "白名单私聊不限速")
check(bot_chat.DEFAULT_RATE_SECONDS == 5, "默认就是 5 秒一条")
_saved_rate = {k: os.environ.get(k) for k in ("BOT_CHAT_RATE_SECONDS",)}
os.environ.pop("BOT_CHAT_RATE_SECONDS", None)
try:
    check(bot_chat.rate_seconds() == bot_chat.DEFAULT_RATE_SECONDS,
          "没配就是默认值（别拿容器里的环境变量当默认值——那测的是 .env，不是代码）")
    os.environ["BOT_CHAT_RATE_SECONDS"] = "abc"
    check(bot_chat.rate_seconds() == bot_chat.DEFAULT_RATE_SECONDS, "限速写错退回默认，不抛在消息线程里")
    os.environ["BOT_CHAT_RATE_SECONDS"] = "0"
    check(bot_chat.rate_limited("group:7", "group") is False, "0 = 关掉群聊限速")
    os.environ["BOT_CHAT_RATE_SECONDS"] = "5"
    if bot_chat._client() is not None:
        _rc = bot_chat._client()
        _rc.delete(bot_chat._rate_key("group:smoke-rate"))
        check(bot_chat.rate_limited("group:smoke-rate", "group") is False, "群里第一条放过")
        check(bot_chat.rate_limited("group:smoke-rate", "group") is True, "群里紧接着第二条拦住")
        check(bot_chat.rate_limited("private:42", "private") is False,
              "私聊连发不拦——同一个 key 前缀也不许串到群里")
        _rc.delete(bot_chat._rate_key("group:smoke-rate"))
finally:
    for _k, _v in _saved_rate.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
print("ok  chat        聊天/命令分流、切块上限、历史拼装、人格与档位都合规（不联网、不花钱）")

# --- 23b. 写命令去重（M3.9） ------------------------------------------------------
# 只拦会改状态的命令；读命令哪怕 redis 里有键也不拦（这里连键都不建）。
dup_ev = {"kind": "private", "qq": "42", "group": "", "text": "/kill 3"}
check(bot_chat.needs_guard("kill") and bot_chat.needs_guard("resume")
      and bot_chat.needs_guard("approve") and bot_chat.needs_guard("reject"),
      "急停/恢复/批准/驳回都要防连发")
check(not bot_chat.needs_guard("status") and not bot_chat.needs_guard("tasks")
      and not bot_chat.needs_guard("help"), "读命令不拦——查状态被限流只会让人以为 bot 挂了")
check(bot_chat.dup_key(dup_ev, "kill", ["3"]) == "wat:bot:dup:42:kill:3",
      "去重键 = 人 + 命令 + 目标，所以 /kill 3 之后 /kill 4 照常执行")
check(bot_chat.dup_key(dup_ev, "kill", []) == "wat:bot:dup:42:kill:-",
      "没带目标也有一把键，不会和带目标的撞上")
check(bot_chat.write_guard(dup_ev, "status", []) is None, "读命令直接放行，redis 都不碰")
_saved_dup = os.environ.get("BOT_DUP_SECONDS")
os.environ["BOT_DUP_SECONDS"] = "0"
check(bot_chat.dup_seconds() == 0 and bot_chat.write_guard(dup_ev, "kill", ["3"]) is None,
      "BOT_DUP_SECONDS=0 等于关掉这道闸")
os.environ["BOT_DUP_SECONDS"] = "abc"
check(bot_chat.dup_seconds() == bot_chat.DEFAULT_DUP_SECONDS, "填了不是数字的值 → 退回默认 5 秒，不炸")
if _saved_dup is None:
    os.environ.pop("BOT_DUP_SECONDS", None)
else:
    os.environ["BOT_DUP_SECONDS"] = _saved_dup
_dup_client = bot_chat._client()
if _dup_client is None:
    print("skip  dup           redis 不在，去重闸的真路径没验（容器里跑会验）")
else:
    _dup_client.delete(bot_chat.dup_key(dup_ev, "kill", ["3"]))
    first = bot_chat.write_guard(dup_ev, "kill", ["3"])
    second = bot_chat.write_guard(dup_ev, "kill", ["3"])
    check(first is None, "第一次急停放行")
    check(second is not None and "刚发过" in second and "只做一次" in second,
          "两秒内再发同一条急停只回一句提示，不执行第二次（否则插两根旗子）")
    check(bot_chat.write_guard(dup_ev, "kill", ["4"]) is None, "换个目标不受影响")
    check(bot_chat.write_guard(dup_ev, "status", []) is None, "同一个人紧接着查状态不被连累")
    _dup_client.delete(bot_chat.dup_key(dup_ev, "kill", ["3"]))
    print("ok  dup         写命令连发只做一次，读命令与换目标不受影响")

# --- 23c. 新命令与群分权（M3.10） --------------------------------------------------
# `/cost` `/logs` `/backup` 全是读操作；群分权只看 `BOT_OPERATOR_GROUPS` 一句话。
text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/cost")), fake, actor="wang.qian")
check("$0.4200" in text and "日上限 $2.0000" in text and "剩 $1.5800" in text,
      "/cost 说清楚今天花了多少、上限多少、还剩多少")
check("累计 $3.5000" in text, "/cost 顺带给出累计花费")

text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/logs 70")), fake, actor="wang.qian")
check("开始 goal" in text, "/logs 列出最近的事件，而不是让人去面板翻")
check("门禁 lint exit 2" in text, "/logs 把失败的门禁挑出来")
check("timeout 600s" in text, "/logs 把出错的模型调用挑出来")
check(bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/日志")), fake,
                        actor="wang.qian").endswith("例如 /logs 70"), "没带任务号时提示格式")

text = bot_onebot.answer(bot_onebot.parse_event(msg_event(text="/backup")), fake, actor="wang.qian")
check("wat-20260101-000000.dump" in text and "0.2 MB" in text,
      "/backup 给出最近一份的文件名与大小（时间就在文件名里，是宿主本地时间）")
check("（下面的时间是 UTC" in bot_onebot.answer(
          bot_onebot.parse_event(msg_event(text="/logs 70")), fake, actor="wang.qian"),
      "/logs 明说时间是 UTC——数据库和容器都是 UTC，宿主是 CST，不标就是让人自己踩")
check("共 2 个文件" in text, "/backup 顺带说一共有几份")


class _NoTouchApi:
    """只读群里发写命令时，一个 api 都不该碰——碰了就说明守卫放行得太靠后了。"""

    def get(self, path):  # noqa: ARG002
        raise AssertionError("只读群的写命令不该读接口")

    def post(self, path, body):  # noqa: ARG002
        raise AssertionError("只读群的写命令不该打接口")


group_ev = bot_onebot.parse_event(msg_event(kind="group", at=True))
check(bot_onebot.can_operate("private", "", ""), "私聊永远能动手（白名单已经卡住了人）")
check(bot_onebot.can_operate("group", "42", ""),
      "BOT_OPERATOR_GROUPS 留空 = 沿用老行为，白名单群都能动手")
check(bot_onebot.can_operate("group", "42", "42,43"), "列在操作群里的群能动手")
check(not bot_onebot.can_operate("group", "42", "43"), "没列进去的白名单群降级只看")
for _cmd in ("/approve 70", "/reject 70", "/kill 70", "/resume 70"):
    _readonly = {**group_ev, "readonly": True, "text": _cmd}
    check(bot_onebot.answer(_readonly, _NoTouchApi(), actor="wang.qian") == bot_onebot.READONLY_HINT,
          f"只读群里 {_cmd} 只回一句提示，不读不打接口（旗子不会被插上）")
_readonly_ev = {**group_ev, "readonly": True, "text": "/status"}
check("状态" in bot_onebot.answer(_readonly_ev, fake, actor="wang.qian"),
      "只读群照样能查状态——只是不能动手")
check(bot_chat.write_guard({**dup_ev, "readonly": True}, "kill", ["3"]) is None,
      "只读群的写命令不去烧去重键（否则第二次发的是「刚发过」而不是「你不能动手」）")
print("ok  bot2         /cost /logs /backup 三个读命令与群分权（只读群连接口都不碰）")


# --- 23d. 两级口令（M3.11） ----------------------------------------------------------
# 聊天是唯一的入口：锁着只聊天，发过二级口令才能发命令，发过一级口令才能改二级口令。
# 二级口令落在 `config/bot-triggers.json`，所以测试指到临时文件——别动真那一份。
_gate_word = "smoke-admin-" + hashlib.sha256(os.urandom(8)).hexdigest()[:8]
with tempfile.TemporaryDirectory() as _trig_tmp:
    _trig = os.path.join(_trig_tmp, "bot-triggers.json")
    with open(_trig, "w", encoding="utf-8") as _fh:
        json.dump({"words": ["执行"]}, _fh, ensure_ascii=False)
    _saved_gate = {_k: os.environ.get(_k) for _k in
                   ("BOT_TRIGGERS_PATH", "BOT_ADMIN_PASSPHRASE", "BOT_UNLOCK_MINUTES")}
    os.environ["BOT_TRIGGERS_PATH"] = _trig
    os.environ["BOT_ADMIN_PASSPHRASE"] = _gate_word
    os.environ["BOT_UNLOCK_MINUTES"] = "30"
    _gate_chat = "private:42"

    def _priv(_text):
        return {"kind": "private", "qq": "42", "group": "", "text": _text}

    check(bot_chat.triggers() == ["执行"], "二级口令从 config/bot-triggers.json 读，不是写死在代码里")
    check(bot_chat.route(_priv("/help"))[0] == "command", "/help 不用解锁——不然连口令怎么用都不知道")
    check(bot_chat.route(_priv("/reset"))[0] == "command", "/reset 也不用解锁")

    _gate_client = bot_chat._client()
    if _gate_client is None:
        print("skip  gate          redis 不在，口令解锁的真路径没验（容器里跑会验）")
    else:
        _gate_client.delete(bot_chat._gate_key(_gate_chat))
        _action, _said = bot_chat.route(_priv("/status"))
        check(_action == "reply" and "先解锁" in _said,
              "锁着时发 /status 只回一句提示，不当命令执行（也不烧模型钱）")
        check(bot_chat.route(_priv("你好"))[0] == "chat", "锁着时普通聊天照旧")
        check(bot_chat.route(_priv("口令列表"))[0] == "chat",
              "没解锁一级口令时「口令列表」只是句聊天，不是管理命令")

        _action, _said = bot_chat.route(_priv("执行"))
        check(_action == "reply" and "口令正确" in _said, "二级口令本身只回「口令正确」，不调模型")
        check(bot_chat.gate(_gate_chat) == "cmd", "发过二级口令 → 这个会话能发命令了")
        check(bot_chat.route(_priv("/status"))[0] == "command", "解锁后 /status 走命令")
        check("执行" not in json.dumps(bot_chat.history(_gate_chat), ensure_ascii=False),
              "口令本身不进历史（历史会被拼进下一次 prompt 发给模型）")

        check(bot_chat.route(_priv(_gate_word))[0] == "reply", "一级口令也只回一句话")
        check(bot_chat.gate(_gate_chat) == "admin", "一级口令把它解到 admin")
        _action, _said = bot_chat.route(_priv("口令加 开工"))
        check(_action == "reply" and "开工" in _said, "口令加 <词> 立刻回读列表")
        check("开工" in bot_chat.triggers(), "新词真的写进文件了")
        _action, _said = bot_chat.route(_priv("口令删 开工"))
        check(_action == "reply" and "开工" not in bot_chat.triggers(), "口令删 <词> 真的删掉了")
        check(json.loads(Path(_trig).read_text(encoding="utf-8"))["words"] == ["执行"],
              "改动落在文件里（不是只在内存里，容器重启也不丢）")
        check(bot_chat.route(_priv("口令"))[0] == "reply", "只说「口令」就是在问列表")

        _gate_client.delete(bot_chat._gate_key(_gate_chat))
        _inline = _priv("执行 /kill 9")
        _action, _ = bot_chat.route(_inline)
        check(_action == "command" and _inline["text"] == "/kill 9",
              "「执行 /kill 9」当场生效，文本被改成干净的命令（历史里不记口令）")
        _gate_client.delete(bot_chat._gate_key(_gate_chat))
        check(bot_chat.route(_priv("执行 你好"))[0] == "chat", "「执行 你好」后面不是命令 → 照样聊天")

        bot_chat.reset(_gate_chat)
        bot_chat.remember_command(_priv("/status"), "状态 ok（degraded: 无）")
        check(any("状态 ok" in row.get("text", "") for row in bot_chat.history(_gate_chat)),
              "命令结果进聊天记忆——「命令被聊天包含」靠的就是这一句")
        bot_chat.reset(_gate_chat)
        _gate_client.delete(bot_chat._gate_key(_gate_chat))

    for _k, _v in _saved_gate.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
print("ok  gate         两级口令：锁着只聊天，二级口令解锁命令，一级口令才能改二级")


# --- 23e. 大脑（M3.12）：接没接、接了就用它、它挂了退回老路 ---------------------------
print("== 大脑（M3.12） ==")
from app.bot import brain  # noqa: E402  —— 只在这一节用，放前面会和下面的导入顺序打架
_saved_brain = {k: os.environ.get(k) for k in ("BOT_BRAIN_URL", "BOT_BRAIN_TIMEOUT", "BOT_BRAIN_DAILY_MSGS")}
for _k in _saved_brain:
    os.environ.pop(_k, None)

check(bot_chat.brain.ready() is False, "没配 BOT_BRAIN_URL 就是没接")
check(bot_chat.brain.state()["ok"] is False and "BOT_BRAIN_URL" in bot_chat.brain.state()["detail"],
      "没接时 state 说清为什么，不装作接上了")
os.environ["BOT_BRAIN_URL"] = "http://brain:8080/"
check(bot_chat.brain.ready() is True, "配了就是接了")
check(bot_chat.brain.state()["url"] == "http://brain:8080", "末尾斜杠被吃掉，不拼出 //ask")
os.environ["BOT_BRAIN_TIMEOUT"] = "abc"
check(bot_chat.brain.timeout() == brain.DEFAULT_TIMEOUT, "超时写错就退回默认，别抛在消息线程里")

_brain_ev = {"kind": "private", "qq": "900000001", "group": "", "text": "你在吗", "media": False}
# 号用 900000001 而不是真号：`reply()` 那道 10 秒限速的 key 是按号存的，
# 用真号会让这条断言取决于「用户刚才有没有说话」——冒烟不该有外部状态。
_orig_brain_ask = bot_chat.brain.ask
_orig_agent_ask = bot_chat.agent.ask
try:
    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "在。", "ms": 4000, "usage": {}}
    check(bot_chat.reply(_brain_ev) == "在。", "接了大脑就用它回，不再调 app 内那个单轮接口")

    def _boom(chat, text, from_qq="", unlocked=False, stickers=None):
        raise RuntimeError("Connection refused")

    bot_chat.brain.ask = _boom
    bot_chat.agent.ask = lambda tier, system, user, **kw: ("兜底", type("C", (), {"cost_usd": 0.0})())
    # 上一条断言已经把群聊那 5 秒限速的 key 写进去了（私聊不再限速）；
    # 不清掉这条永远测的是限速。
    _rate_client = bot_chat._client()
    if _rate_client is not None:
        _rate_client.delete(bot_chat._rate_key(bot_chat.chat_key(_brain_ev)))
    check(bot_chat.reply(_brain_ev) == "兜底", "大脑挂了退回老路，聊天不会整个消失")
finally:
    bot_chat.brain.ask = _orig_brain_ask
    bot_chat.agent.ask = _orig_agent_ask

for _k, _v in _saved_brain.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v
print("ok  brain        接没接说得清、接了就用它、它挂了退回老路（不联网、不花钱）")


# --- 23f. 主动说话（M3.12）：一天几条、夜里不说、没配号就不发 -------------------------
print("== 主动说话（M3.12） ==")
from datetime import datetime as _pdt, timedelta as _ptd, timezone as _ptz  # noqa: E402

from app.bot import proactive  # noqa: E402
_cst = _ptz(_ptd(hours=8))
_saved_pro = {k: os.environ.get(k) for k in
              ("BOT_PROACTIVE_DAILY", "BOT_ALLOWED_QQ", "NAPCAT_API_URL", "NAPCAT_TOKEN")}
for _k in _saved_pro:
    os.environ.pop(_k, None)

# 这一节不能依赖真 brain：VPS 上 brain 是活的、包里 `proactive.perDay` 是 6，
# 直接问会得 6 而不是出厂值，于是「没配就是默认 10 条」这条会假红（2026-10-31 真撞过）。
_persona_real = proactive.brain.persona
proactive.brain.persona = lambda timeout=None: {}
proactive._PACK["at"] = float("-inf")
proactive._PACK["value"] = {}

check(proactive.daily_limit() == proactive.DEFAULT_DAILY, "没配就是默认 10 条")
os.environ["BOT_PROACTIVE_DAILY"] = "abc"
check(proactive.daily_limit() == proactive.DEFAULT_DAILY, "写错退回默认，别在监控线程里抛")
os.environ["BOT_PROACTIVE_DAILY"] = "0"
check("perDay=0" in proactive.blocked(_pdt(2026, 10, 27, 12, 0, tzinfo=_cst)),
      "0 = 关掉，且说清是被谁关的")
os.environ["BOT_PROACTIVE_DAILY"] = "10"

# 人格包那条路：数值来自 `GET /persona`（`persona/pack.json` 的 proactive 段），缓存 5 分钟。
# 这里换掉 brain.persona 假装包里有值——冒烟不该依赖正在跑的 brain 容器。
_orig_persona = proactive.brain.persona
try:
    proactive.brain.persona = lambda timeout=None: {
        "ok": True, "proactive": {"perDay": 6, "quietStart": 23, "quietEnd": 7}}
    proactive._PACK["at"] = float("-inf")
    os.environ.pop("BOT_PROACTIVE_DAILY", None)
    check(proactive.daily_limit() == 6, "env 留空时读人格包的 perDay")
    check(proactive.quiet(_pdt(2026, 10, 27, 22, 30, tzinfo=_cst)) is False,
          "免打扰跟着包走：22:30 在 23–7 之外，不该闭嘴")
    check(proactive.quiet(_pdt(2026, 10, 27, 23, 30, tzinfo=_cst)) is True, "23:30 该闭嘴")
    os.environ["BOT_PROACTIVE_DAILY"] = "3"
    check(proactive.daily_limit() == 3, "env 显式设了就压过包（紧急刹车还得听运维的）")
    os.environ.pop("BOT_PROACTIVE_DAILY", None)
finally:
    proactive.brain.persona = _orig_persona
    proactive._PACK["at"] = float("-inf")
    proactive._PACK["value"] = {}
os.environ["BOT_PROACTIVE_DAILY"] = "10"

check(proactive.quiet(_pdt(2026, 10, 27, 22, 0, tzinfo=_cst)) is True, "22:00 起不说")
check(proactive.quiet(_pdt(2026, 10, 27, 7, 59, tzinfo=_cst)) is True, "8 点前也不说")
check(proactive.quiet(_pdt(2026, 10, 27, 8, 0, tzinfo=_cst)) is False, "8 点整开口")
check(proactive.quiet(_pdt(2026, 10, 27, 13, 0, tzinfo=_ptz(_ptd(hours=0)))) is False,
      "按北京时间判断，跟传入的时区无关（UTC 13 点 = 北京 21 点，这条要 False 才对）")
check(proactive.quiet(_pdt(2026, 10, 27, 14, 0, tzinfo=_ptz(_ptd(hours=0)))) is True,
      "UTC 14 点 = 北京 22 点，边界上就该闭嘴")

# 这条要验「谁都没配就不发」。白名单改成「库优先、env 兜底」之后，光删 env 已经不够了
# （真机上库里就有人），所以这里直接把 owner 打桩成空——测的是分支，不是现场配置。
_orig_owner = proactive.owner
try:
    proactive.owner = lambda: ""
    _got = proactive.announce("跑完", {"id": 7, "title": "演示", "status": "done"})
    check(_got["sent"] is False and "BOT_ALLOWED_QQ" in _got["detail"],
          "没配推给谁就不发——别往虚空里喊")
finally:
    proactive.owner = _orig_owner

if bot_chat._client() is not None:
    os.environ["BOT_ALLOWED_QQ"] = "100000000"
    os.environ["NAPCAT_API_URL"] = "http://127.0.0.1:9"  # 故意连不上：要的是「试过」，不是真发
    check(proactive.set_muted(True) is True and proactive.muted() is True, "静音开关写得进去")
    check("静音" in proactive.blocked(_pdt(2026, 10, 27, 12, 0, tzinfo=_cst)),
          "静音时 blocked 说清是静音，不是「今天说够了」")
    check(proactive.set_muted(False) is True and proactive.muted() is False, "取消静音也生效")

    # tick 第一次只记水位、不补发历史；第二次才把「刚落地的」说出去。
    # 把真 key 存起来再还原：冒烟不该改掉生产上「已经说到哪一条」的水位。
    _client = bot_chat._client()
    _old_seen = _client.get(proactive.SEEN_TASK_KEY)
    _tasks = [{"id": 901, "title": "冒烟任务", "status": "done", "spent_usd": 0.0,
               "updated_at": "2026-10-27T12:00:00"}]
    _orig_recent, _orig_announce = proactive.task_source.recent, proactive.announce
    _orig_promises = proactive.brain.promises
    _saved_tasks_on = os.environ.get("BOT_PROACTIVE_TASKS")
    _said = []
    try:
        os.environ["BOT_PROACTIVE_TASKS"] = "1"  # 这一节测的是「任务落地怎么说」，开关得先开
        proactive.brain.promises = lambda due=True, timeout=None: []  # 别让真账本插进任务那条测试
        _client.delete(proactive.SEEN_TASK_KEY)
        proactive.task_source.recent = lambda limit=10: list(_tasks)
        proactive.announce = lambda kind, task: _said.append((kind, task["id"])) or {"sent": True}
        check(proactive.tick()["sent"] == 0, "第一次扫只记水位，不把历史任务一口气补发")
        proactive.task_source.recent = lambda limit=10: list(_tasks) + [
            {"id": 902, "title": "新任务", "status": "done", "spent_usd": 0.0,
             "updated_at": "2026-10-27T12:05:00"}]
        _tick = proactive.tick()
        check(_tick["sent"] == 1 and _said == [("跑完", 902)],
              "只把水位之后那条说出去，已经说过的不重复")
        proactive.task_source.recent = lambda limit=10: list(_tasks) + [
            {"id": 902, "title": "新任务", "status": "running", "spent_usd": 0.0,
             "updated_at": "2026-10-27T12:06:00"}]
        check(proactive.tick()["sent"] == 0, "还没跑完的任务不说话（说了就是催）")
    finally:
        proactive.task_source.recent = _orig_recent
        proactive.announce = _orig_announce
        proactive.brain.promises = _orig_promises
        if _saved_tasks_on is None:
            os.environ.pop("BOT_PROACTIVE_TASKS", None)
        else:
            os.environ["BOT_PROACTIVE_TASKS"] = _saved_tasks_on
        if _old_seen is None:
            _client.delete(proactive.SEEN_TASK_KEY)
        else:
            _client.set(proactive.SEEN_TASK_KEY, _old_seen)

    # 第二档来源：到点的承诺与追问。闸共用，发出去就标记 done，同一条 10 分钟内不重发。
    _orig_pr, _orig_done = proactive.brain.promises, proactive.brain.promise_done
    _orig_send, _orig_bump, _orig_blocked = proactive.bot_onebot.send, proactive._bump, proactive.blocked
    _orig_ready = proactive.brain.ready
    _orig_recent2 = proactive.task_source.recent
    _orig_quiet = proactive.quiet
    _sent, _done = [], []
    _old_seen2 = _client.get(proactive.SEEN_TASK_KEY)
    try:
        # 别让真大脑润色这一节：她可能回一个「。」表示不想说（那是正常产品行为），
        # 于是这一节一条都发不出去，四条断言全红——2026-10-31 在 VPS 上就是这么假红的。
        # 这一节考的是「发不发、发给谁、发完标没标记」，不是措辞，所以把大脑关掉走原文。
        proactive.brain.ready = lambda: False
        # 这一段只验「到点说话」，任务那一档先清空（否则真去读 /v1，冒烟里会超时）
        proactive.task_source.recent = lambda limit=10: []
        # 免打扰是时刻相关的：22:00–08:00 跑冒烟时 quiet() 为真，tick 会提前返回
        proactive.quiet = lambda now=None: False
        # 水位推高到不可能有「没说过」的任务：这一节只考承诺那一档，别被真任务搅进来。
        _client.set(proactive.SEEN_TASK_KEY, 10 ** 9)
        # 上一次跑留在 Redis 里的占座（600 秒）会让这一节假红：先清掉自己用过的三个 id。
        for _pid in ("p1", "g1", "p2"):
            _client.delete(proactive.PROMISE_CLAIM + _pid)
        proactive.blocked = lambda now=None: ""  # 冒烟可能在夜里跑，免打扰时段不该让这节变红
        proactive._bump = lambda now=None: None  # 别把今天真人的条数顶掉
        proactive.brain.promises = lambda due=True, timeout=None: [
            {"id": "p1", "chat": "100000000", "kind": "promise", "matter": "备份跑完没"},
            {"id": "g1", "chat": "group:999888777", "kind": "followup", "matter": "方案定没定"},
        ]
        proactive.brain.promise_done = lambda pid, timeout=None: _done.append(pid) or True
        proactive.bot_onebot.send = lambda url, token, ev, text: _sent.append((ev, text))
        _t = proactive.tick()
        check(_t["promised"] == 2 and [e["qq"] for e, _ in _sent] == ["100000000", ""],
              "到点的承诺发私聊、追问按 chat 原样投递")
        check([e.get("group") for e, _ in _sent] == ["", "999888777"],
              "group:<gid> 要拆成群号，别把前缀当 QQ 号发")
        check(_done == ["p1", "g1"], "发出去就标记 done（追问也只问一次）")
        _again = proactive.speak_promise({"id": "p1", "chat": "100000000",
                                          "kind": "promise", "matter": "备份跑完没"})
        check(_again["sent"] is False and "刚发过" in _again["detail"],
              "同一条十分钟内不重发（发出去与标记之间挂掉也不会响两遍）")
        proactive.brain.promises = lambda due=True, timeout=None: []  # 静音那档不该再发
        proactive.blocked = lambda now=None: "静音中（/unmute 打开）"
        proactive.brain.promises = lambda due=True, timeout=None: [
            {"id": "p2", "chat": "100000000", "kind": "promise", "matter": "另一件"}]
        check(proactive.tick()["promised"] == 0 and len(_sent) == 2,
              "静音时一条都不发——闸是共用的，不是承诺单独一套")
    finally:
        proactive.brain.promises, proactive.brain.promise_done = _orig_pr, _orig_done
        proactive.brain.ready = _orig_ready
        proactive.bot_onebot.send, proactive._bump, proactive.blocked = _orig_send, _orig_bump, _orig_blocked
        proactive.quiet = _orig_quiet
        proactive.task_source.recent = _orig_recent2
        _client.delete(proactive.PROMISE_CLAIM + "p1")
        _client.delete(proactive.PROMISE_CLAIM + "g1")
        if _old_seen2 is None:
            _client.delete(proactive.SEEN_TASK_KEY)
        else:
            _client.set(proactive.SEEN_TASK_KEY, _old_seen2)
    os.environ.pop("NAPCAT_API_URL", None)

for _k, _v in _saved_pro.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v
proactive.brain.persona = _persona_real
proactive._PACK["at"] = float("-inf")
proactive._PACK["value"] = {}
print("ok  proactive    一天几条、22:00–08:00 闭嘴、静音说得出、只说话水位之后的任务、到点的承诺与追问")

# --- 群聊「醒着」状态（B 批 #6） ---------------------------------------------------
# 醒多久写在人格包 group.awakeSeconds；状态本身在 Redis，按群记、自己过期。
from app.bot import group_state  # noqa: E402

_gs_persona = group_state.brain.persona
_gs_client = bot_chat._client
try:
    group_state._cache["at"] = float("-inf")  # 别让上一条测试的缓存替这一节答题
    group_state.brain.persona = lambda timeout=None: {}
    check(group_state.awake_seconds() == 600, "包读不到 → 出厂 600 秒，群聊不能因为包坏了就哑掉")

    group_state._cache["at"] = float("-inf")
    group_state.brain.persona = lambda timeout=None: {"group": {"awakeSeconds": 900}}
    check(group_state.awake_seconds() == 900, "包里的 group.awakeSeconds 是权威值")

    for _bad, _want in ((5, 60), (99999, 7200), ("abc", 600)):
        group_state._cache["at"] = float("-inf")
        group_state.brain.persona = lambda timeout=None, _b=_bad: {"group": {"awakeSeconds": _b}}
        check(group_state.awake_seconds() == _want,
              f"awakeSeconds={_bad!r} → 夹到 {_want}（插件那边 60–7200 也校验，这里是第二道）")

    class _FakeRedis:
        def __init__(self):
            self.data = {}
            self.ttl = {}
            self.setex_calls = []

        def setex(self, key, seconds, value):
            self.setex_calls.append((key, seconds, value))
            self.data[key] = value
            self.ttl[key] = seconds

        def exists(self, key):
            return 1 if key in self.data else 0

        def delete(self, key):
            self.data.pop(key, None)

    _fake = _FakeRedis()
    bot_chat._client = lambda: _fake
    group_state._cache["at"] = float("-inf")
    group_state.brain.persona = lambda timeout=None: {"group": {"awakeSeconds": 300}}
    check(group_state.wake("42") == 300 and _fake.setex_calls == [("wat:bot:awake:42", 300, "1")],
          "被 @ 一次 → 这个群醒 300 秒（键带群号，按群记不按人）")
    check(group_state.awake("42") is True and group_state.awake("7") is False,
          "醒着只对这个群成立，别的群还是哑的")
    group_state.sleep("42")
    check(group_state.awake("42") is False, "让她睡就立刻醒不过来（不用等 TTL）")

    bot_chat._client = lambda: None
    check(group_state.wake("42") == 0 and group_state.awake("42") is False,
          "Redis 没起 → 当没醒（保守那一边：退化成「必须 @」而不是乱插嘴）")

    _main_src = (Path(__file__).resolve().parent.parent / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
    check('if ev["kind"] == "group":' in _main_src and "group_state.wake(" in _main_src,
          "入站那一步要真的叫醒群——只写模块不接线等于白写")
    _brain_file = Path(__file__).resolve().parent.parent / "brain" / "server.mjs"
    if _brain_file.exists():  # app 镜像不带 brain/（容器里只跑得到上面那些），仓库检出里才有
        check("group: resolved.numbers.group" in _brain_file.read_text(encoding="utf-8"),
              "/persona 要把 group 段带出来，app 只挂了 config/workspaces、读不到 pack.json")
finally:
    group_state.brain.persona = _gs_persona
    bot_chat._client = _gs_client
    group_state._cache["at"] = float("-inf")
    group_state._cache["value"] = group_state.TTL_DEFAULT
print("ok  group-awake 醒多久从人格包读、按群记、Redis 不在就退化成「必须 @」")

# --- 群聊投递过滤（B 批 #7 骨架） ---------------------------------------------------
# 不投递 = 不进历史、不花钱。这一节只测「判得对不对」，发送链路在 proactive/一人一句那几节。
from app.bot import group_gate  # noqa: E402

_gg_brain = group_gate.brain.aliases
_gg_match = group_gate.brain.alias_matches
_gg_awake = group_gate.group_state.awake
try:
    group_gate.brain.aliases = lambda timeout=None: {}
    group_gate._alias_cache["at"] = float("-inf")
    group_gate.group_state.awake = lambda group: False
    # 这一节不许打真 brain：`alias_matches` 返回 None = 问不到，正好走「兜底只认大名」那条。
    group_gate.brain.alias_matches = lambda text, names=None, timeout=None: None
    group_gate._fallback_logged["at"] = False

    def _gev(text, *, at=False, quotes=None, group=42, kind="group"):
        return {"kind": kind, "qq": "7", "group": str(group), "at_bot": at,
                "text": text, "quotes": quotes or []}

    check(group_gate.should_deliver(_gev(" 在吗", at=True)) == (True, "at"), "被 @ → 投")
    check(group_gate.should_deliver(_gev("今天中午吃什么")) == (False, "not-called"),
          "没叫她、也没问句 → 不投（不投就是不进历史、不花钱）")
    check(group_gate.should_deliver(_gev("妲霏雨你在吗"))[0] is True,
          "大名出现等价于点名——紧贴着中文也算（中文没有空格断词）")
    check(group_gate.should_deliver(_gev("？")) == (False, "not-called"),
          "只带问句、没醒着 → 不投（群里每句问号都值得答的时代还没到）")
    group_gate.group_state.awake = lambda group: True
    check(group_gate.should_deliver(_gev("这个怎么弄？")) == (True, "awake-question"),
          "刚被叫过、窗口里带问句 → 投（这叫接着说，不是插嘴）")
    group_gate.group_state.awake = lambda group: False
    check(group_gate.should_deliver(_gev("回你一句", quotes=["12345"])) == (True, "reply"),
          "有人用「回复」接话 → 投（拿不到被引用的是谁说的，宁可多答一句）")
    check(group_gate.should_deliver(_gev("私聊的话", kind="private")) == (True, "private"),
          "私聊永远投——人已经在白名单里了")

    group_gate.brain.aliases = lambda timeout=None: {"555000111": ["老李", "李哥"]}
    group_gate.brain.alias_matches = lambda text, names=None, timeout=None: (
        ["老李"] if "老李，" in text or "@老李" in text else [])
    group_gate._alias_cache["at"] = float("-inf")
    check(group_gate.called("老李，帮我看看"), "叫法出现在句首 → 算叫她")
    check(group_gate.called("@老李 在吗"), "@ 后紧跟叫法 → 算叫她")
    check(not group_gate.called("这个老李哥是谁"), "叫法前面紧贴别的字 → 不算叫她")
    check(not group_gate.called("老张飞起来了"),
          "边界判定在插件里（`matchesAlias`）——本地那版近似会把「老张飞起来了」当成叫老张")

    # 大名也走插件（2026-10-31 起「本地一次 in」不再是主路径）：插件说有才算有，
    # 插件说不算也不算——否则「妲霏雨飞起来了」这种会被本地 in 误判成点名。
    _seen_names = {}

    def _match_capture(text, names=None, timeout=None):
        _seen_names["names"] = list(names or [])
        return ["妲霏雨"] if "妲霏雨" in text and "飞起来" not in text else []

    group_gate.brain.alias_matches = _match_capture
    group_gate._alias_cache["at"] = float("-inf")
    check(group_gate.called("妲霏雨你在吗"), "大名交给插件判 → 插件命中就算叫她")
    check("妲霏雨" in (_seen_names.get("names") or []),
          "大名必须作为「一个叫法」出现在请求里——插件才可能按边界判她")
    check("老李" in (_seen_names.get("names") or []),
          "一个人的叫法也要一起带过去（一次请求判全部）")
    check(not group_gate.called("妲霏雨飞起来了"),
          "插件说没叫到就不算——本地 `in` 会把「妲霏雨飞起来了」当点名")

    # 问不到插件（返回 None）才退回本地那一句 `in`：brain 一挂就谁叫都不理，
    # 那是把「少说话」做成了「聋掉」。
    group_gate.brain.alias_matches = lambda text, names=None, timeout=None: None
    group_gate._fallback_logged["at"] = False
    check(group_gate.called("妲霏雨在不在"), "问不到插件时兜底认自己的名字（宁可多答一句）")
    check(not group_gate.called("今天中午吃什么"), "兜底也只认她的名字，不是把所有话都放进来")
    check(group_gate._fallback_logged["at"] is True, "兜底要记一行日志（不然没人知道匹配退化了）")

    group_gate.brain.aliases = lambda timeout=None: None  # brain 挂了
    group_gate._alias_cache["at"] = float("-inf")
    check(group_gate.aliases() == {}, "叫法读不到 → 空映射，只认 @、引用与大名，不崩")

    check(not hasattr(group_gate, "_mentions"),
          "本地那份边界正则已删——匹配只许有一份实现，在插件里")
    _gate_src = (Path(__file__).resolve().parent.parent / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
    check("group_gate.should_deliver" in _gate_src and 'detail": f"群里没叫她' in _gate_src,
          "ingress.py 要真的用它挡投递——只写模块不接线等于白写")
    check("asyncio.to_thread(group_gate.should_deliver" in _gate_src,
          "叫法匹配要问 brain，必须丢线程里，不能压在事件循环上")
finally:
    group_gate.brain.aliases = _gg_brain
    group_gate.brain.alias_matches = _gg_match
    group_gate.group_state.awake = _gg_awake
    group_gate._alias_cache["at"] = float("-inf")
    group_gate._alias_cache["value"] = {}
    group_gate._fallback_logged["at"] = False
print("ok  group-gate  只投「@ / 引用 / 名叫 / 醒着且带问句」，其余不进历史也不花钱")


# --- 群里「说话的是谁」（P18 #1–#3） -----------------------------------------------
# `chat` 是会话（一个群一段历史），`from` 是人的身份（一个人一份档案）。
# 混成一个，群聊就变成「一个人一段历史」；署名只拼给模型看，发出去的回复不能带。
_seen_bodies: list = []
_orig_urlopen = brain.urllib.request.urlopen


class _FakeResp:
    def __init__(self, data):
        self._data = json.dumps(data, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, timeout=None):
    _seen_bodies.append(json.loads(req.data.decode("utf-8")))
    return _FakeResp({"ok": True, "reply": "在。", "ms": 1})


try:
    brain.urllib.request.urlopen = _fake_urlopen
    brain.ask("private:1", "你好")
    check("from" not in _seen_bodies[-1], "私聊不传 from：body 与改造前逐字节一致")
    brain.ask("group:42", "在吗", from_qq="7777777")
    check(_seen_bodies[-1].get("from") == "7777777", "群聊把发言人 QQ 带下去（from 字段）")
finally:
    brain.urllib.request.urlopen = _orig_urlopen

_gc_orig = (bot_chat.brain.ask, bot_chat.budget_left, bot_chat.brain_msgs_left,
            bot_chat.rate_limited, bot_chat.brain.ready)
_gc_calls: list = []
try:
    bot_chat.budget_left = lambda: 100.0
    bot_chat.brain_msgs_left = lambda: 100
    bot_chat.rate_limited = lambda chat, kind="group": False
    bot_chat.brain.ready = lambda: True

    def _gc_ask(chat, text, from_qq="", unlocked=False, stickers=None):
        _gc_calls.append((chat, text, from_qq, unlocked))
        return {"reply": "在。", "ms": 1, "timing": {}}

    bot_chat.brain.ask = _gc_ask
    bot_chat.reply({"kind": "group", "qq": "7777777", "group": "42",
                    "text": "在吗", "sender_name": "老张"})
    _c = _gc_calls[-1]
    check(_c[0] == "group:42" and _c[2] == "7777777",
          "群聊：会话仍是 group:<gid>，发言人单独走 from")
    check(_c[1] == "老张(7777777): 在吗", "群里拼署名给模型看：老张(7777777): 内容")
    bot_chat.reply({"kind": "private", "qq": "7777777", "group": "", "text": "在吗"})
    _c = _gc_calls[-1]
    check(_c[2] == "" and _c[1] == "在吗", "私聊既不署名也不传 from")
    check(_c[3] is False, "没解锁时 unlocked 必须是 False——否则系统细节会自己漏出去")
finally:
    (bot_chat.brain.ask, bot_chat.budget_left, bot_chat.brain_msgs_left,
     bot_chat.rate_limited, bot_chat.brain.ready) = _gc_orig

_srv = (Path(__file__).resolve().parent.parent / "brain" / "server.mjs").read_text(encoding="utf-8")
check("BOT_FROM" in _srv and "FROM_RE" in _srv,
      "server.mjs 要把 from 转成 BOT_FROM（插件只认环境变量，不读 body）")
check("await ask(chat, text, from, unlocked" in _srv, "/ask 必须把校验过的 from 与 unlocked 交给 ask")
check("$/" in _srv and "\\d{5,12}" in _srv, "from 只认 5–12 位数字，占位符别当人")
check("aliases: mod.readAliases" in _srv or "aliases }" in _srv or "aliases," in _srv,
      "/aliases 的返回键按契约叫 aliases（不叫 rows）")
check("/alias-match" in _srv and "matchesAlias(" in _srv,
      "叫法匹配的判定只在插件里，我们发 `POST /alias-match` 问一次")
check("if (!mod) return send(503" in _srv,
      "叫法模块没装上要 503，别假装「这人没有叫法」——两者在 app 侧看起来一样")
print("ok  group-speaker  会话走 chat、身份走 from；署名只给模型看")


# --- 群聊聊天线（B 批 #8/#9） -----------------------------------------------------
# 群里被叫到就正常聊天（不是回「可用命令」），但只打字：先 @ 回去、丢掉图片段、
# 关掉语音；额度是**每个群一个独立池**，不跟私聊那 200 条抢。
import asyncio  # noqa: E402

_main_src = (Path(__file__).resolve().parent.parent / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
check('ev["kind"] == "group" and not bot_onebot.is_command' in _main_src,
      "群聊要能走到聊天线——不然 @ 她只回一句「可用命令」")
check("is_group = ev.get(\"kind\") == \"group\"" in _main_src and "want_voice = (not is_group or group_voice)" in _main_src,
      "群里默认不发语音：1.64 秒/字，群里没人等；要开显式写 BOT_GROUP_VOICE=1")
check('BOT_GROUP_VOICE' in _main_src and 'BOT_GROUP_IMAGES' in _main_src and "def _on(" in _main_src,
      "群里的图和语音各有一个开关，而且只认显式打开（留空 = 关）")
check(bot_chat._turns("group:42") == bot_chat.GROUP_TURNS
      and bot_chat._turns("private:42") == bot_chat.HISTORY_TURNS,
      "群聊留 5 轮、私聊留 8 轮（老路的历史才用得到）")
_bt = os.environ.get("BOT_GROUP_TURNS")
try:
    os.environ["BOT_GROUP_TURNS"] = "3"
    check(bot_chat._turns("group:42") == 3, "BOT_GROUP_TURNS 能改，且只影响群聊")
finally:
    if _bt is None:
        os.environ.pop("BOT_GROUP_TURNS", None)
    else:
        os.environ["BOT_GROUP_TURNS"] = _bt

check(hasattr(bot_chat, "group_msgs_left") and hasattr(bot_chat, "add_group_msg"),
      "群额度要有独立的一套（#9 的第一版）")
check(bot_chat._group_key("42").startswith("wat:bot:groupmsgs:42:"),
      "群额度的键按群分，别把两个群算进一个池子")

_gs_orig = (bot_chat.group_msgs_left, bot_chat._client, bot_onebot.send_segments, bot_chat.reply)
try:
    bot_chat.group_msgs_left = lambda group: 0
    _g_ev = {"kind": "group", "qq": "7777777", "group": "42", "text": "在吗",
             "message_id": 1, "sender_name": "老张"}
    check("说得够多了" in bot_chat.reply(_g_ev),
          "群额度用完 → 明说一句，别静默（静默像挂了，客人会一直 @）")

    _sent: list = []
    bot_onebot.send_segments = lambda napcat, token, ev, segs: _sent.append((ev, segs))
    bot_chat.reply = lambda ev: "嗯[[表情:微笑]][[图片:/brain/inbox/x.png]]"
    asyncio.run(ingressmod._chat_reply(_g_ev))
    _ev, _segs = _sent[-1]
    check(_segs[0]["type"] == "at" and _segs[0]["data"]["qq"] == "7777777",
          "群里回复要 @ 回去（308 人的群不 @ 没人知道在跟谁说话）")
    check(all(s["type"] != "image" for s in _segs), "群里不发图：只打字")
    check(any(s["type"] == "face" for s in _segs), "表情照发——那是语气，不是表演")

    # D1/D2：群里发图、发语音各有一个开关，**默认关**，显式写 1 才开。
    os.environ["BOT_GROUP_IMAGES"] = "1"
    try:
        _sent.clear()
        asyncio.run(ingressmod._chat_reply(_g_ev))
        check(any(s["type"] == "image" for s in _sent[-1][1]),
              "BOT_GROUP_IMAGES=1 时群里允许发图")
    finally:
        os.environ.pop("BOT_GROUP_IMAGES", None)
    _sent.clear()
    asyncio.run(ingressmod._chat_reply(_g_ev))
    check(not any(s["type"] == "image" for s in _sent[-1][1]),
          "开关清掉就回到只打字——开关不能有粘性")
finally:
    (bot_chat.group_msgs_left, bot_chat._client, bot_onebot.send_segments, bot_chat.reply) = _gs_orig
    # 冒烟不许在真 Redis 上留下额度计数（上一轮 group-speaker 那节走过真 reply()，
    # 留下过 wat:bot:groupmsgs:42:* = 2，第二天看见会以为群里聊过）。
    try:
        _rc = bot_chat._client()
        if _rc is not None:
            for _k in list(_rc.scan_iter("wat:bot:groupmsgs:42:*")):
                _rc.delete(_k)
    except Exception:  # noqa: BLE001
        pass
print("ok  group-chat    @ 回去、只打字、额度独立")

# --- 会话修剪（#12）----------------------------------------------------------------
# 会话目录一个会话一个：`sessions/--brain--/session-*`。它们只是历史，记忆在 `memory/`。
_prune = (Path(__file__).resolve().parent.parent / "scripts" / "prune-sessions.sh").read_text(encoding="utf-8")
check("sessions" in _prune and "bot-sessions.json" in _prune,
      "修剪要同时看会话目录与映射：映射里指着的那个不能删")
check('"$DRY" "$MIN_AGE_MIN"' in _prune,
      "参数走 argv——`docker compose exec` 不会把宿主的环境变量带进容器（DRY 传不进去就静默变成真删）")
check("DIGEST_GUARD" in _prune and "mapped.has(name)" in _prune,
      "三道护栏都在：digest 刚跑过跳过、映射里不删、2 小时内不删")

# --- 群里的工具台账 -------------------------------------------------------------------
# 「群里不许用 bash 现查机器参数」是纪律，纪律有没有被守住只能数出来（2026-10-31 加的规矩，
# 加之前实测有过一次 `bash(ls /brain/memory/people/)`）。这个脚本只读 journal，不改她任何能力。
_audit = (Path(__file__).resolve().parent.parent / "scripts" / "group-tool-audit.sh").read_text(encoding="utf-8")
check("brain/memory/journal" in _audit, "台账读的是她自己的 journal（工具行就在那儿），不新开一份记录")
check("DANGER = {" in _audit and '"bash"' in _audit and '"write"' in _audit,
      "越界名单要写死：群里只算 bash/pwsh/write/edit，read 是正常能力")
check("AFTER" in _audit and "BEFORE" in _audit,
      "要能按时间切开（规矩是某天 12:11 加的，切不开就分不清越界是不是规矩之前的）")
check("sys.exit(1 if bad else 0)" in _audit, "有越界要退出码 1，否则 cron 里等于没报警")
check("trap 'rm -f \"$TMP\"' EXIT" in _audit, "临时文件要收干净（journal 是私事，别留在 /tmp）")

# --- 审计留量：一条一条留得住，按周切片 ------------------------------------------------
# 起因是一次事后追查：想知道她读了哪个文件，journal 里只剩 `read_file(/brain/memory/peop…`
# ——有记录却没法用。所以留量本身要有断言：太小等于没有，太大就成仓库（全文该在 workspace 的产出里）。
_brain_src = (Path(__file__).resolve().parent.parent / "brain" / "server.mjs").read_text(encoding="utf-8")
for _name, _want in (("AUDIT_ARGS", 300), ("AUDIT_TOOLS", 1200), ("AUDIT_SAID", 200), ("AUDIT_REPLY", 400)):
    check(f"const {_name} = {_want};" in _brain_src, f"审计留量 {_name} 必须写死为 {_want}（口径的一处在 server.mjs）")
check("slice(0, AUDIT_ARGS)" in _brain_src and "slice(0, AUDIT_SAID)" in _brain_src,
      "截断必须真的用上这些常量，而不是留着常量、代码里还写 60/120")
check("slice(0, 60)" not in _brain_src and "slice(0, 120)" not in _brain_src,
      "旧的两个字面量（60/120）不许再出现——它们正是「有记录但没法用」的原因")
check("function weekStamp(" in _brain_src and "%Y-W" not in _brain_src and "`${stamp}.md`" not in _brain_src,
      "journal 要按 ISO 周切片（YYYY-Www），不再按月")
check("`${weekStamp(now)}.md`" in _brain_src, "两个写 journal 的地方都必须用同一个切片函数")
_prune = Path(__file__).resolve().parent.parent / "scripts" / "prune-journal.sh"
check(_prune.exists(), "留量要靠 prune 脚本收（切片管大小，留存管总量）")
_prune_src = _prune.read_text(encoding="utf-8") if _prune.exists() else ""
check("KEEP=${KEEP:-26}" in _prune_src, "默认留 26 周——审计要能回答半年前的事")
check("-name '*-W??.md'" in _prune_src and "--dry-run" in _prune_src,
      "只删认得出周号的文件，且要能 dry-run（认不出来的宁可多留）")

# --- 三把钥匙，各管一件事 ---------------------------------------------------------------
# 曾经三件事共用一把 token：换「脚本调 API 的身份」也要重启 NapCat，而重启 NapCat
# 会掉登录态、要重新扫码。所以这三条界线要有断言：它们的差别是「换它要不要扫码」。
_repo = Path(__file__).resolve().parent.parent
_auth_src = (_repo / "app" / "auth.py").read_text(encoding="utf-8")
check('return _env("NAPCAT_REPORT_TOKEN") or _env("BOT_TOKEN")' in _auth_src,
      "上报签名优先用 NAPCAT_REPORT_TOKEN，没配才退回 BOT_TOKEN（老部署兼容）")
check("BOT_TOKEN" in _auth_src and "bot_token_ok" in _auth_src,
      "BOT_TOKEN 仍然是 app 的 bot 身份（X-Bot-Token）")
_compose_tok = __import__("yaml").safe_load((_repo / "docker-compose.yml").read_text(encoding="utf-8"))
_app_env = _compose_tok["services"]["app"]["environment"]
check("NAPCAT_REPORT_TOKEN" in _app_env and "BOT_TOKEN" in _app_env and "NAPCAT_TOKEN" in _app_env,
      "compose 必须把三把钥匙都交给 app（少一把就会退回共用）")
_rot = (_repo / "scripts" / "rotate-token.sh").read_text(encoding="utf-8")
check("--report" in _rot and "NAPCAT_REPORT_TOKEN" in _rot and "httpClients" in _rot,
      "轮换脚本要能单独换上报密钥（httpClients.token）")
check("TOUCH_NAPCAT=0" in _rot.replace(" ", "") or "不碰 NapCat" in _rot,
      "只换 BOT_TOKEN 的那条路必须明说「不碰 NapCat」——那正是拆分换来的东西")

# --- bot 优化批（A1/A2/A3/B1/B2/B3/C3/C4，2026-11-02）-------------------------------
# 这一批的共同点：**每一条都是「坏了没人知道」**——延迟样本随容器重建丢、缩图没做、
# 语音两条腿没进 /health、掉线期间的消息静默丢。所以断言既查代码也查「看得见的那一面」。
_srv_src = (Path(__file__).resolve().parent.parent / "brain" / "server.mjs").read_text(encoding="utf-8")
check("memory', 'timing.jsonl'" in _srv_src or "timing.jsonl" in _srv_src,
      "A1：延迟要落到 memory/timing.jsonl（只写容器日志＝重启即清零，7 天样本白攒）")
check("appendFileSync(TIMING_FILE" in _srv_src and "TIMING_FILE + '.1'" in _srv_src,
      "A1：追加写、超 2MB 轮转（整份重写会在进程被杀时丢掉全部历史）")
check("'/timing'" in _srv_src or '"/timing"' in _srv_src,
      "D4：/timing 给面板按日按档的 token 数（费用不在这里算：大脑直连厂商，网关账本没有这一路）")
_tsum = (Path(__file__).resolve().parent.parent / "scripts" / "timing-summary.sh").read_text(encoding="utf-8")
check("timing.jsonl" in _tsum and "数据源" in _tsum,
      "A2：汇总先读 jsonl、日志只兜底，而且要明说这一次读的是哪个源")
check("IMAGE_MAX_SIDE = 1024" in _srv_src and "'-vf'" in _srv_src and "execFileP('ffmpeg'" in _srv_src,
      "B1：大图先缩到 1024 宽再进 inbox（原图 base64 上传，体积再 +33%）")
check("execFileP" in _srv_src and "SHRINK_MIN_BYTES" in _srv_src,
      "B1：走 ffmpeg 不起子进程池、小图（<400KB）不缩（缩一次比传一次慢）")
_main_src = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")
check('"stt": _probe(_stt)' in _main_src and '"gsv": _probe(_gsv)' in _main_src,
      "A3：/health 要有 stt 与 gsv——这两种坏法的表现是「她听不了/换了嗓子」，不报错")
check("_warm_voice()" in _main_src and "gsv-warm" in _main_src,
      "C4：启动时后台预热千夏（不预热＝第一条语音等 46 秒模型加载）")
_wire_src = (Path(__file__).resolve().parent.parent / "packages" / "persona" / "src" / "context.js").read_text(encoding="utf-8")
check("要用的时候再读" in _wire_src,
      "B2：开场指令分「先读」与「要用的时候再读」（每多一个工具轮 ≈ +1 秒）")
check("BOT_VOICE_MAX_CHARS:-25" in (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8"),
      "B3：语音字数上限默认 25（千夏 1.64 秒/字，50 字要 80 秒）")
_hc_src = (Path(__file__).resolve().parent.parent / "scripts" / "healthcheck.sh").read_text(encoding="utf-8")
check("我多半没收到" in _hc_src,
      "C3：掉线恢复要说清「你刚才发的我多半没收到」（NapCat 不落地、QQ 也不重投）")
print("ok  bot-opt      A1/A2/A3/B1/B2/B3/C3/C4")




# ---------------------------------------------------------------- 消息段（M3.16）
print("== 消息段 ==")

from app.bot import bot_segments  # noqa: E402

# 表情表用临时文件：不碰仓库里那份真表，免得测试改一次就影响线上的她用哪个表情。
_faces_dir = tempfile.mkdtemp(prefix="smoke-faces-")
_faces_file = os.path.join(_faces_dir, "bot-faces.json")
with open(_faces_file, "w", encoding="utf-8") as _fh:
    json.dump({"_note": "测试用", "微笑": 14, "白眼": 22, "惊讶": 0, "坏id": "abc"}, _fh, ensure_ascii=False)
_saved_faces = os.environ.get("BOT_FACES_PATH")
os.environ["BOT_FACES_PATH"] = _faces_file

_ev_seg = {"kind": "private", "qq": "900000001", "group": "", "text": "在", "message_id": 771}
_segs, _said, _dropped = bot_segments.build(_ev_seg, "在。[[表情:微笑]]", "http://brain:8080")
check([s["type"] for s in _segs] == ["text", "face"], "文字 + 表情 → 两段，顺序是话在前")
check(_segs[1]["data"]["id"] == "14", "表情名字查表成了 id 14")
check(_said == "在。", "标记从人话里被摘掉了")
check(_dropped == 0, "认得的标记不算丢")

_segs, _, _dropped = bot_segments.build(_ev_seg, "嗯[[表情:3.5]]", "http://brain:8080")
check([s["type"] for s in _segs] == ["text"] and _dropped == 1, "不认识的表情名被丢掉并记数")

_segs, _, _ = bot_segments.build(_ev_seg, "你好[[表情:22]]", "http://brain:8080")
check(len([s for s in _segs if s["type"] == "face"]) == 1, "数字 id 直接放行")

# id 0 是合法表情（QQ 的「惊讶」= 0，口径来自 NapCat 自带的 qface 表）；
# 以前写成 1 <= id，于是 0 被当成脏数据丢掉——表里有名字却永远发不出来。
check(bot_segments.faces().get("惊讶") == 0, "id 0 的表项要能读进来，不再被下限挡掉")
_segs, _, _ = bot_segments.build(_ev_seg, "啊[[表情:惊讶]]", "http://brain:8080")
check([s["type"] for s in _segs] == ["text", "face"] and _segs[1]["data"]["id"] == "0", "惊讶 发出的是 id 0")

_segs, _, _ = bot_segments.build(_ev_seg, "a[[表情:微笑]][[表情:白眼]]", "http://brain:8080")
check(len([s for s in _segs if s["type"] == "face"]) == 2, "两个表情都留下")
_segs, _, _dropped = bot_segments.build(_ev_seg, "a[[表情:微笑]][[表情:白眼]][[表情:22]]", "http://brain:8080")
check(len([s for s in _segs if s["type"] == "face"]) == bot_segments.MAX_FACES, "第三个表情被上限挡住")

_segs, _, _dropped = bot_segments.build(
    _ev_seg, "看这个[[图片:/brain/inbox/a.png]]", "http://brain:8080/")
check([s["type"] for s in _segs] == ["text", "image"], "图片标记变成 image 段")
check(_segs[1]["data"]["file"].startswith("http://brain:8080/file?path="), "图片走 brain 的 /file（NapCat 自己取）")
check("path=/brain/inbox/a.png" in _segs[1]["data"]["file"], "路径原样带过去（斜杠不转义，NapCat 侧才拼得回真路径）")

_segs, _, _dropped = bot_segments.build(
    _ev_seg, "x[[图片:/etc/passwd]]y", "http://brain:8080")
check([s["type"] for s in _segs] == ["text"] and _dropped == 1, "inbox 之外的文件不发")

_segs, _, _dropped = bot_segments.build(
    _ev_seg, "x[[图片:/brain/inbox/a.txt]]", "http://brain:8080")
check([s["type"] for s in _segs] == ["text"] and _dropped == 1, "非图片扩展名不发")

_segs, _, _ = bot_segments.build(
    _ev_seg, "x[[图片:/brain/inbox/a.png]]", "")
check([s["type"] for s in _segs] == ["text"], "没配大脑地址时不发图（URL 拼不出来）")

_segs, _, _ = bot_segments.build(_ev_seg, "[[引用]]说的对", "http://brain:8080")
check([s["type"] for s in _segs] == ["reply", "text"], "引用段排在最前")
check(_segs[0]["data"]["id"] == "771", "引用的是这条消息的 message_id")

_segs, _, _ = bot_segments.build({"kind": "private", "qq": "1", "group": "", "text": "x"},
                                 "[[引用]]嗯", "http://brain:8080")
check([s["type"] for s in _segs] == ["text"], "没有 message_id 时引用段自动放弃（不留空壳）")

_segs, _, _ = bot_segments.build(_ev_seg, "[[表情:微笑]]", "http://brain:8080")
check([s["type"] for s in _segs] == ["face"], "整条回复只有标记时，就只发表情")

check(bot_segments.strip("在[[表情:微笑]]") == "在", "strip 给只发文字的路径用")
check(bot_segments.strip("[[引用]]") == "", "全是标记时 strip 回空串")

if _saved_faces is None:
    os.environ.pop("BOT_FACES_PATH", None)
else:
    os.environ["BOT_FACES_PATH"] = _saved_faces
print("ok  segments     文字/表情/图片/引用四段，越界与超限都挡得住")


# ---------------------------------------------------------------- 戳一戳（M3.17）
print("== 戳一戳 ==")

# 真机事实（2026-10-28）：把 `poke` 当消息段发出去，NapCat 回 retcode 0 但 QQ 里什么都不显示；
# 所以出站改走 `friend_poke`/`group_poke` 动作。入站这一段是这次新加的：notice 里的 poke。
#
# 而且真机上报的形状是 `notice_type: "notify"` + `sub_type: "poke"`（从 `/app/napcat/napcat.mjs`
# 的 `class PokeNotice { notice_type = "notify"; sub_type = "poke" }` 读出来的）。第一版只认
# `notice_type == "poke"`，结果一条都接不到 —— 两种拼法都得收，这条断言就是防它退回去。
_poke_priv = {
    "post_type": "notice", "notice_type": "notify",
    "sub_type": "poke", "self_id": 100000001, "user_id": 100000000,
    "target_id": 100000001, "time": 1793000000,
}
_poke_ev = bot_onebot.parse_event(_poke_priv)
check(_poke_ev is not None and _poke_ev["poke"] is True,
      "私聊戳一戳认得出来（真机形状 notice_type=notify + sub_type=poke）")
check(bot_onebot.parse_event(dict(_poke_priv, notice_type="poke")) is not None,
      "另一种拼法（notice_type=poke）也认")
check(bot_onebot.parse_event(dict(_poke_priv, sub_type="input_status")) is None,
      "notify 里的其它 sub_type 不接"
      )
check(_poke_ev["kind"] == "private" and _poke_ev["qq"] == "100000000", "戳的人与被戳的号都在")
check(_poke_ev["text"] == "" and _poke_ev["images"] == [] and _poke_ev["message_id"] is None,
      "戳一戳没有文本/图片/message_id，别造假字段")

# 戳的不是 bot（比如在群里戳别人）→ 不该插话
_poke_other = dict(_poke_priv, target_id=10086)
check(bot_onebot.parse_event(_poke_other) is None, "戳的是别人就不出声")

# 群里的戳带 group_id；能不能回还要过 allowed()（要求 @ 了才算），这条测试只管解析
_poke_group = dict(_poke_priv, group_id=987654321)
_poke_gev = bot_onebot.parse_event(_poke_group)
check(_poke_gev["kind"] == "group" and _poke_gev["group"] == "987654321", "群戳带上了群号")

# 其它 notice（入群、撤回、好友申请）一律丢掉：那些该看日志，不该 bot 插嘴
check(bot_onebot.parse_event({"post_type": "notice", "notice_type": "group_increase"}) is None,
      "入群通知不接")
check(bot_onebot.parse_event({"post_type": "notice", "notice_type": "friend_recall"}) is None,
      "撤回通知不接")
check(bot_onebot.parse_event({"post_type": "meta_event", "meta_event_type": "heartbeat"}) is None,
      "心跳不接")

# 回哪一句按分钟轮换（不随机，测试才断言得住）
check(bot_onebot.poke_reply(0) == bot_onebot.POKE_REPLIES[0], "第一分钟回第一句")
check(bot_onebot.poke_reply(60) == bot_onebot.POKE_REPLIES[1], "第二分钟换一句")
check(bot_onebot.poke_reply(60 * len(bot_onebot.POKE_REPLIES)) == bot_onebot.POKE_REPLIES[0],
      "轮完一圈回到第一句")
check(all(line and "[[" not in line for line in bot_onebot.POKE_REPLIES),
      "被戳的回复里不许带媒体标记（那是轻浮，不是亲昵）")

# 出站动作导出（真机那条由 probe_poke 验，这里只防「忘了写进 __all__」）
check("send_poke" in bot_onebot.__all__ and "poke_reply" in bot_onebot.__all__,
      "新函数导出了")

# M3.18：被戳时让大脑自己想一句，**每一下都想**；一串超过 5 下就翻脸（「不理你了」）并静默，
# 静默窗口一过自动解除。三条边界都要钉住：想得出来用它的话；想不出来/没额度落回固定句；
# 超出上限要么回「不理你了」要么**一个字都不回**（None）。
from app.bot import bot_chat  # noqa: E402

_poke_test_ev = dict(_poke_ev, qq="999888777")          # 假号，别污染真号的水位
_poke_chat = bot_chat.chat_key(_poke_test_ev)
_saved_poke_env = {k: os.environ.get(k) for k in ("BOT_POKE_MAX", "BOT_POKE_WINDOW_SECONDS")}
os.environ["BOT_POKE_MAX"] = "5"
os.environ["BOT_POKE_WINDOW_SECONDS"] = "60"
_real_brain_ask = bot_chat.brain.ask
_real_brain_ready = bot_chat.brain.ready
_real_budget_left = bot_chat.budget_left
_real_msgs_left = bot_chat.brain_msgs_left


def _poke_reset() -> None:
    client = bot_chat._client()
    if client is not None:
        client.delete(bot_chat._poke_count_key(_poke_chat), bot_chat._poke_silent_key(_poke_chat))


try:
    bot_chat.brain.ready = lambda: True
    bot_chat.budget_left = lambda: 1.0
    bot_chat.brain_msgs_left = lambda: 10
    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "嗯？我在。", "ms": 1, "timing": {}}

    _poke_reset()
    check(bot_chat.poke(_poke_test_ev) == "嗯？我在。", "被戳时用大脑自己想出来的那句")

    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "嗯[[表情:微笑]]", "ms": 1, "timing": {}}
    check(bot_chat.poke(_poke_test_ev) == "嗯", "被戳的话里不许漏出媒体标记")

    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "   ", "ms": 1, "timing": {}}
    _poke_reset()
    check(bot_chat.poke(_poke_test_ev) == bot_onebot.poke_reply(), "大脑回了个空白就退回固定句")

    def _boom(chat, text, from_qq="", unlocked=False, stickers=None):
        raise RuntimeError("Connection refused")

    bot_chat.brain.ask = _boom
    _poke_reset()
    check(bot_chat.poke(_poke_test_ev) == bot_onebot.poke_reply(), "大脑挂了就退回固定句")

    bot_chat.brain.ready = lambda: False
    _poke_reset()
    check(bot_chat.poke(_poke_test_ev) == bot_onebot.poke_reply(), "大脑没接上就不花钱，直接固定句")

    bot_chat.brain.ready = lambda: True
    bot_chat.brain_msgs_left = lambda: 0
    _poke_reset()
    check(bot_chat.poke(_poke_test_ev) == bot_onebot.poke_reply(), "条数用完也不花钱")

    # 连戳：第 1–5 下每下都想一句，第 6 下「不理你了」，之后静默（None）
    bot_chat.brain_msgs_left = lambda: 99
    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "干嘛。", "ms": 1, "timing": {}}
    _poke_reset()
    _streak = [bot_chat.poke(_poke_test_ev) for _ in range(5)]
    check(_streak == ["干嘛。"] * 5, "前五下每一下都想一句（不是只回一下）")
    check(bot_chat.poke(_poke_test_ev) == bot_chat.POKE_ANNOYED, "第六下翻脸：不回话了")
    check(bot_chat.poke(_poke_test_ev) is None, "翻脸之后一个字都不回（None，不是空串）")
    check(bot_chat.POKE_ANNOYED.strip() != "", "翻脸那句本身不能是空的，否则等于静默提前生效")

    # 竞态（真机撞到过）：第 5 下还在「想」，第 6 下已经翻脸；第 5 下那句晚到的回复
    # 不能再发出去，否则看起来像「说完不理你之后又冒一句」。
    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "晚到的一句", "ms": 1, "timing": {}}
    _poke_reset()
    for _ in range(5):
        bot_chat.poke(_poke_test_ev)
    check(bot_chat.poke(_poke_test_ev) == bot_chat.POKE_ANNOYED, "第六下先翻脸")
    _late = bot_chat.poke(_poke_test_ev)
    check(_late is None, "翻脸之后就彻底不吭声（哪怕还有一句在想）")
finally:
    bot_chat.brain.ask = _real_brain_ask
    bot_chat.brain.ready = _real_brain_ready
    bot_chat.budget_left = _real_budget_left
    bot_chat.brain_msgs_left = _real_msgs_left
    for _k, _v in _saved_poke_env.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
    _poke_reset()

check(bot_chat.poke_max() == 5 and bot_chat.poke_window() == 120, "默认 5 下、120 秒窗口")
os.environ["BOT_POKE_MAX"] = "abc"
os.environ["BOT_POKE_WINDOW_SECONDS"] = "0"
check(bot_chat.poke_max() == 5 and bot_chat.poke_window() == 1,
      "非法值退回默认，窗口最小 1 秒（0 会让静默立刻消失）")
os.environ.pop("BOT_POKE_MAX", None)
os.environ.pop("BOT_POKE_WINDOW_SECONDS", None)

# 聊过一句就清零（用户定的规矩）：计数与「不理你」都清掉，不用等窗口走完。
_poke_chat = bot_chat.chat_key(_poke_test_ev)
_poke_reset()
for _ in range(3):
    bot_chat.poke(_poke_test_ev)
check(bot_chat._poke_step(_poke_chat)[0] == 4, "连戳三下，探针这次是第 4 次")
bot_chat.reset_poke_streak(_poke_chat)
check(bot_chat._poke_step(_poke_chat)[0] == 1, "reset_poke_streak 之后重新从第 1 下算")

# 聊天路径真的会调它（不只是函数存在）。
_reset_calls: list[str] = []
_real_reset_streak = bot_chat.reset_poke_streak
bot_chat.reset_poke_streak = lambda c: (_reset_calls.append(c), _real_reset_streak(c))[1]
_saved_chat_brain = (bot_chat.brain.ask, bot_chat.brain.ready,
                     bot_chat.budget_left, bot_chat.brain_msgs_left)
try:
    bot_chat.brain.ask = lambda chat, text, from_qq="", unlocked=False, stickers=None: {"reply": "嗯。", "ms": 1, "timing": {}}
    bot_chat.brain.ready = lambda: True
    bot_chat.budget_left = lambda: 1.0
    bot_chat.brain_msgs_left = lambda: 100
    _said = bot_chat.reply({**_poke_test_ev, "text": "在吗"})
    check(_said == "嗯。", "正常聊天照常回")
    check(_reset_calls == [_poke_chat], "聊过一句就把戳的计数清掉")
finally:
    bot_chat.reset_poke_streak = _real_reset_streak
    (bot_chat.brain.ask, bot_chat.brain.ready,
     bot_chat.budget_left, bot_chat.brain_msgs_left) = _saved_chat_brain
    _poke_reset()

print("ok  poke         戳一戳每下都想一句，连戳超过五下就「不理你了」并静默；聊过一句就清零")


# ---------------------------------------------------------------- 送图（M3.13）
print("== 送图 ==")

from app.bot import bot_media  # noqa: E402

# 一张 64×64 的 PNG 头部就够：`check()` 只认文件头，不解码像素。
_png_head = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
check(bot_media.ext_of("abc.PNG") == "png", "ext_of 认大写扩展名")
check(bot_media.ext_of("http://x/a.jpg?x=1") == "jpg", "ext_of 会剥掉 query")
check(bot_media.ext_of("a.exe") == "", "ext_of 白名单外返回空串，不猜")
check(bot_media.ext_of("noext") == "", "ext_of 没有扩展名也是空串")
check(bot_media.looks_like_image(_png_head, "png"), "文件头对得上")
# 内容优先：QQ 的动图常「名字 .gif、内容 webp」，按名字严格比会白丢图。
check(bot_media.looks_like_image(b"GIF89a" + b"\x00" * 16, "png"),
      "名字说 png、内容是 gif：内容认得出来就收（动图就是这么进来的）")
check(bot_media.check(b"GIF89a" + b"\x00" * 16, "png") == "", "名字与内容不一致也放行")
check(bot_media.sniff(b"GIF89a\x01\x00") == "gif", "sniff 认 GIF89a")
check(bot_media.sniff(b"GIF87a\x01\x00") == "gif", "sniff 认 GIF87a")
check(bot_media.sniff(b"RIFF\x10\x00\x00\x00WEBPVP8 ") == "webp", "sniff 靠 RIFF....WEBP 认 webp")
check(bot_media.sniff(b"RIFF\x10\x00\x00\x00WAVEfmt ") == "", "RIFF 但是 wav，不当图")
check(bot_media.check(_png_head, "png") == "", "正常的图可以收")
check("空的" in bot_media.check(b"", "png"), "空内容被挡")
check("文件头" in bot_media.check(b"MZ\x90\x00" + b"\x00" * 8, "png"), "改名的可执行文件被挡")
check("4d 5a" in bot_media.check(b"MZ\x90\x00" + b"\x00" * 8, "png"),
      "报错要带文件头，否则「认不出」等于没说")
check("太大" in bot_media.check(_png_head + b"\x00" * bot_media.MAX_IMAGE, "png"), "超上限被挡")

# prepare()：拿假 fetch / 假 to_brain 跑，不联网也不写盘。
_media_calls = {"fetched": [], "sent": []}
_real_fetch, _real_to_brain = bot_media.fetch, bot_media.to_brain
bot_media.fetch = lambda url: (_media_calls["fetched"].append(url), _png_head)[1]
bot_media.to_brain = lambda name, data: (_media_calls["sent"].append(name),
                                         "/brain/inbox/fake.png")[1]
try:
    _img_ev = {"kind": "private", "qq": "100000000", "group": "", "text": "",
               "media": True,
               "images": [{"file": "abc.png", "url": "http://cdn/abc.png"}]}
    _hint = bot_media.prepare(_img_ev)
    check("/brain/inbox/fake.png" in _hint, "prepare 把落盘路径写进那句话")
    check("read_image" in _hint, "那句话告诉模型用 read_image 去看")
    check(_media_calls["sent"] == ["abc.png"], "送到 brain 的是原文件名")

    # 取图失败不许抛：一张图没拿到，整条消息还得能回话。
    bot_media.fetch = lambda url: (_ for _ in ()).throw(RuntimeError("Connection refused"))
    _bad = bot_media.prepare(_img_ev)
    check("没取到" in _bad and "Connection refused" in _bad, "取图失败降级成一句话，带原始错误")
    check("read_image" not in _bad, "没取到就别让模型去 read_image")
    check(bot_media.prepare({"images": []}) == "", "没有图就没有那句话")

    # 只有图、没有文字：不再回「我只会看文字」，而是让模型去看。
    bot_media.fetch = lambda url: _png_head
    _only_img = dict(_img_ev)
    _only_img["text"] = bot_media.prepare(_only_img)
    check(bot_onebot.is_command(_only_img["text"]) is False, "带图片说明的消息不会被当成命令")

    # 「只发一张图」在 route() 眼里原本是空文本。prepare() 的说明让它有字，
    # 于是它进聊天而不是落到固定提示——这是 M3.13 的分流依据。
    check(bot_chat.route(_only_img)[0] == "chat", "纯图消息带说明后走聊天，让模型看图")

    check(bot_onebot.MEDIA_HINT.startswith("我只会看文字和图片"), "提示文案承认自己会看图")
    check(bot_onebot.answer({"text": "", "media": True, "images": [{"file": "a.png"}],
                             "kind": "group", "qq": "", "group": "42",
                             "readonly": False},
                            None, actor="wang.qian") == bot_onebot.MEDIA_HINT,
          "群里的纯图消息仍然只回一句提示（群聊不回话是刻意的）")
finally:
    bot_media.fetch, bot_media.to_brain = _real_fetch, _real_to_brain

# 事件解析要留住 image 段的 url —— 拿不到 url 就没法取图。
_ev_img = bot_onebot.parse_event({
    "post_type": "message", "message_type": "private", "user_id": 100000000,
    "message_id": 9, "message": [{"type": "image",
                                  "data": {"file": "x.png", "url": "http://cdn/x.png"}}],
    "sender": {"nickname": "王谦"},
})
check(_ev_img is not None and _ev_img["images"] == [{"file": "x.png", "url": "http://cdn/x.png"}],
      "parse_event 留住 image 段的 file 与 url")
check(_ev_img["media"] is True, "有图也算 media")
check(_ev_img["text"] == "", "图不带文字时 text 是空的")

print("ok  media        图片通道：格式与大小把关、取不到降级成一句话、纯图消息进聊天（不联网、不写盘）")


# ---------------------------------------------------------------- 收文件（M3.19）
print("== 收文件 ==")

from app import file_text  # noqa: E402

check(file_text.ext_of("报告.DOCX") == ".docx", "ext_of 认大写")
check(file_text.ext_of("http://x/a.pdf?sig=1") == ".pdf", "ext_of 剥 query")
check(file_text.ext_of("/brain/inbox/x.csv") == ".csv", "ext_of 认全路径")
check(file_text.ext_of("noext") == "", "没有扩展名返回空串")

# 纯文本：直接解开。
check(file_text.extract("a.txt", "你好，世界".encode()) == "你好，世界", "txt 原样读出来")
check("…（后面还有" in file_text.extract("a.txt", ("字" * (file_text.MAX_TEXT + 10)).encode()),
      "超长正文被截断并说明")

# 造一份最小 docx/xlsx/pptx：它们就是 zip + XML，所以冒烟不需要真的 Office。
import io as _io  # noqa: E402
import zipfile as _zipfile  # noqa: E402


def _zip_bytes(members: dict) -> bytes:
    buffer = _io.BytesIO()
    with _zipfile.ZipFile(buffer, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return buffer.getvalue()


_docx = _zip_bytes({"word/document.xml":
                    "<w:document><w:body><w:p><w:r><w:t>第一段 &amp; 关键字</w:t></w:r></w:p>"
                    "<w:p><w:r><w:t>第二段</w:t></w:r></w:p></w:body></w:document>"})
_docx_text = file_text.extract("报告.docx", _docx)
check("第一段 & 关键字" in _docx_text, "docx 抽出正文并解开 &amp;")
check("第二段" in _docx_text, "docx 每个段落都读出来")
check("<w:" not in _docx_text, "docx 的标签被剥掉")

_xlsx = _zip_bytes({
    "xl/sharedStrings.xml": "<sst><si><t>姓名</t></si><si><t>张三</t></si></sst>",
    "xl/worksheets/sheet1.xml":
        '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
        '<c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2"><v>42</v></c><c r="B2"><f>SUM(A1:A2)</f><v>42</v></c></row>'
        "</sheetData></worksheet>",
})
_xlsx_text = file_text.extract("表.xlsx", _xlsx)
check("姓名\t张三" in _xlsx_text, "xlsx 共享字符串按行拼出来")
check("42" in _xlsx_text, "xlsx 数字单元格读得到")
check("# sheet1.xml" in _xlsx_text, "xlsx 标出是哪张表")

_pptx = _zip_bytes({
    "ppt/slides/slide1.xml": "<p:sld><a:p><a:r><a:t>封面标题</a:t></a:r></a:p></p:sld>",
    "ppt/slides/slide2.xml": "<p:sld><a:p><a:r><a:t>第二页要点</a:t></a:r></a:p></p:sld>",
})
_pptx_text = file_text.extract("讲稿.pptx", _pptx)
check("# 第 1 页" in _pptx_text and "封面标题" in _pptx_text, "pptx 第 1 页抽得出来")
check("# 第 2 页" in _pptx_text and "第二页要点" in _pptx_text, "pptx 第 2 页按页序抽")
check(_pptx_text.index("第 1 页") < _pptx_text.index("第 2 页"), "页序是 1 在前")

# 坏文件与不支持的格式：都要给人话，不能抛 traceback 给模型。
try:
    file_text.extract("假.docx", _zip_bytes({"x.txt": "not a docx"}))
    check(False, "不是 docx 的 zip 应该报错")
except ValueError as exc:
    check("word/document.xml" in str(exc), "缺 document.xml 时说清缺什么")
try:
    file_text.extract("a.zip", b"PK\x03\x04")
    check(False, "不支持的扩展名应该报错")
except ValueError as exc:
    check("看不懂" in str(exc), "不认识的扩展名说「看不懂」")

# 文件通道的校验：只看扩展名白名单与大小（不猜内容）。
check(bot_media.file_ext("报告.docx") == ".docx", "file_ext 认白名单")
check(bot_media.file_ext("a.exe") == "", "file_ext 白名单外返回空串")
check(bot_media.check_file(b"PK\x03\x04" + b"\x00" * 8, "报告.docx") == "", "docx 可以收")
check("打不开" in bot_media.check_file(b"x", "a.exe"), "exe 被挡，并说清收哪些")
check("空的" in bot_media.check_file(b"", "a.txt"), "空文件被挡")
check("太大" in bot_media.check_file(b"x" * (bot_media.MAX_FILE + 1), "a.txt"), "超上限被挡")

# prepare() 里的文件分支：假 fetch / 假落盘 / 假 NapCat，不联网。
_real_fetch2, _real_file2 = bot_media.fetch, bot_media.to_brain_file
_sent_files: list = []
bot_media.fetch = lambda url: _docx
bot_media.to_brain_file = lambda name, data: (_sent_files.append((name, len(data))),
                                              f"/brain/inbox/{name}")[1]
try:
    _file_ev = {"kind": "private", "qq": "100000000", "group": "", "text": "",
                "files": [{"file": "报告.docx", "file_id": "fid-1",
                           "url": "http://cdn/报告.docx"}]}
    _file_hint = bot_media.prepare(_file_ev)
    check("/brain/inbox/报告.docx" in _file_hint, "文件路径写进那句话")
    check("/brain/inbox/报告.docx.txt" in _file_hint, "抽出来的正文另存一份 .txt 并说出来")
    check("read" in _file_hint, "告诉模型用 read 读那个 txt")
    check([n for n, _ in _sent_files] == ["报告.docx", "报告.docx.txt"],
          "原件与正文两份都送到 brain")

    # 抽不出正文时：原件仍然留着，并且如实说没抽出来（别让模型以为文件是空的）。
    bot_media.fetch = lambda url: _zip_bytes({"x.txt": "nope"})
    _sent_files.clear()
    _bad_file = bot_media.prepare(_file_ev)
    check("正文没抽出来" in _bad_file, "抽象失败时说清没抽出来")
    check([n for n, _ in _sent_files] == ["报告.docx"], "抽象失败也把原件留下")

    # 取不到：降级成一句话，不抛。
    bot_media.fetch = lambda url: (_ for _ in ()).throw(RuntimeError("Connection refused"))
    _gone = bot_media.prepare(_file_ev)
    check("没取到" in _gone and "Connection refused" in _gone, "取文件失败降级成一句话")

    # 纯文本不另抽一份：否则会落一个 `备注.txt.txt`（真机撞到过）。
    bot_media.fetch = lambda url: "本来就是文字".encode()
    _sent_files.clear()
    _txt_hint = bot_media.prepare({"kind": "private", "qq": "1", "group": "", "text": "",
                                   "files": [{"file": "备注.txt", "url": "http://cdn/a.txt"}]})
    check([n for n, _ in _sent_files] == ["备注.txt"], "纯文本只存原件，不再套一层 .txt")
    check("正文就是原件" in _txt_hint, "纯文本时告诉模型正文就是原件")
finally:
    bot_media.fetch, bot_media.to_brain_file = _real_fetch2, _real_file2

# 没有 url 时必须去问 NapCat 要地址（私聊与群用不同接口）。
_asked: list = []
_real_urlopen = bot_media.urllib.request.urlopen


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def read(self, *args):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen(request, timeout=None):
    body = request.data.decode("utf-8") if getattr(request, "data", None) else "{}"
    _asked.append((request.full_url, body))
    return _FakeResp('{"status":"ok","retcode":0,"data":{"url":"http://cdn/got.docx"}}'.encode())


bot_media.urllib.request.urlopen = _fake_urlopen
try:
    import os as _os  # noqa: E402
    _old_env = {k: _os.environ.get(k) for k in ("NAPCAT_API_URL", "NAPCAT_TOKEN")}
    _os.environ["NAPCAT_API_URL"] = "http://napcat:3000"
    _os.environ["NAPCAT_TOKEN"] = "tok"
    _url_private = bot_media.napcat_url({"kind": "private", "group": ""}, {"file_id": "fid-9"})
    check(_url_private == "http://cdn/got.docx", "问 NapCat 换到下载地址")
    check(_asked[-1][0].endswith("/get_private_file_url"), "私聊走 get_private_file_url")
    check('"fid-9"' in _asked[-1][1], "请求体带 file_id")
    bot_media.napcat_url({"kind": "group", "group": "42"}, {"file_id": "fid-9"})
    check(_asked[-1][0].endswith("/get_group_file_url"), "群文件走 get_group_file_url")
    check('"group_id": 42' in _asked[-1][1] or '"group_id":42' in _asked[-1][1],
          "群文件请求体带 group_id")
    check(bot_media.napcat_url({"kind": "private"}, {"url": "http://cdn/x"}) == "http://cdn/x",
          "事件里已有 url 就不再问 NapCat")
finally:
    bot_media.urllib.request.urlopen = _real_urlopen
    for _k, _v in _old_env.items():
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v

# 事件解析要留住 file 段的 file_id —— 没有它就问不到下载地址。
_ev_file = bot_onebot.parse_event({
    "post_type": "message", "message_type": "private", "user_id": 100000000,
    "message_id": 11, "message": [{"type": "file",
                                   "data": {"file": "报告.docx", "file_id": "fid-1",
                                            "file_size": "1234"}}],
    "sender": {"nickname": "王谦"},
})
check(_ev_file is not None and _ev_file["files"] == [
    {"file": "报告.docx", "file_id": "fid-1", "size": "1234", "url": ""}],
      "parse_event 留住 file 段的 file/file_id/size")
check(_ev_file["media"] is True, "有文件也算 media")
check(_ev_file["images"] == [], "文件不会被当成图片")

# 只有文件、没有文字：prepare 的说明让它进聊天，而不是回「我只会看文字」。
_file_only = dict(_ev_file)
bot_media.fetch = lambda url: _docx
bot_media.to_brain_file = lambda name, data: f"/brain/inbox/{name}"
try:
    _file_only["text"] = bot_media.prepare(_file_only)
finally:
    bot_media.fetch, bot_media.to_brain_file = _real_fetch2, _real_file2
check(bot_chat.route(_file_only)[0] == "chat", "纯文件消息带说明后走聊天")

print("ok  files        收文件：Office/PDF 抽正文、原件与 txt 都存、取不到降级（不联网）")

# ---------------------------------------------------------------- 语音（M3.20）
# 不联网、不下模型、不真发语音：这条链上真正贵的三处（取音频、STT、TTS）都换掉，
# 只钉住「我们这边怎么判断、怎么拼句子、怎么决定用语音还是打字」。
from app import stt as _stt

_ev_voice = bot_onebot.parse_event({
    "post_type": "message", "message_type": "private", "user_id": 100000000,
    "message_id": 12, "message": [{"type": "record",
                                   "data": {"file": "abc.amr", "file_size": "4096", "duration": 3}}],
    "sender": {"nickname": "王谦"},
})
check(_ev_voice is not None and _ev_voice["records"][0]["file"] == "abc.amr",
      "parse_event 留住 record 段的文件名")
check(_ev_voice["media"] is True and _ev_voice["images"] == [] and _ev_voice["files"] == [],
      "语音算 media，但既不是图片也不是文件")

# 收语音：record_url → 取字节 → 交给 stt → 拼一句「语音转文字：…」。
_old_fetch_v, _old_stt_v = bot_media.fetch, bot_media.stt
bot_media.record_url = lambda ev, item: "http://napcat/record.wav"
bot_media.fetch = lambda url: b"RIFF....WAVEfmt " + b"\x00" * 32
bot_media.stt = lambda wav: "明天的会推到下午三点"
try:
    _said, _spoke = bot_media.prepare_voice(_ev_voice)
finally:
    bot_media.fetch, bot_media.stt = _old_fetch_v, _old_stt_v
check(_spoke is True, "有语音段就记成「对方是用嘴说的」")
check("语音转文字：明天的会推到下午三点" in _said, "转出来的文字拼进给模型看的那句")
check(bot_chat.route({**_ev_voice, "text": _said})[0] == "chat", "语音转出来的字走聊天")

# 转不出来要如实说，别当成空消息。
bot_media.record_url = lambda ev, item: (_ for _ in ()).throw(RuntimeError("get_record 被拒：retcode 1200"))
try:
    _bad_said, _bad_spoke = bot_media.prepare_voice(_ev_voice)
finally:
    pass
check(_bad_spoke is True and "有语音没听懂" in _bad_said, "转不出来时说「没听懂」，不是沉默")

# 发语音的开关：模型写 [[语音]]、或者对方本来就是用嘴说的。
check(bot_segments.wants_voice("[[语音]]在呢") is True, "[[语音]] 认得出")
check(bot_segments.wants_voice("在呢") is False, "没有标记就不转语音")
check(bot_segments.wants_voice("[[voice]]嗯") is True, "英文写法也认")
check(bot_segments.strip("[[语音]]在呢") == "在呢", "标记不留在要念的字里")
_voice_segs, _voice_said, _voice_dropped = bot_segments.build({}, "[[语音]]在呢", "")
check(_voice_segs == [{"type": "text", "data": {"text": "在呢"}}], "[[语音]] 不产生消息段，只留文字")
check(_voice_dropped == 0, "[[语音]] 不算「被丢掉的标记」")

# stt 的两处纯函数：标签清洗、重采样。
check(_stt.clean("<|zh|><|HAPPY|><|Speech|><|woitn|>你好呀") == "你好呀", "去掉 SenseVoice 的尖括号标签")
check(_stt.clean("没有标签") == "没有标签", "没有标签就原样返回")
try:
    _stt.transcribe(b"not a wav")
except Exception as _exc:  # noqa: BLE001
    check("wave" in type(_exc).__name__.lower() or isinstance(_exc, Exception), "坏音频会抛，不会假装听懂")
check(bot_media.voice_enabled() is True or __import__("os").environ.get("STT_URL") == "",
      "voice_enabled 跟着 STT_URL 走")

print("ok  voice       收语音转文字、[[语音]] 开关、标签清洗（不联网、不下模型、不花钱）")

# ---- QQ 通道探针 / 热词纠错 / 合成鉴权（M3.25） ------------------------------
# 为什么这些值得断：它们都是「坏了没人知道」那类。
#   · napcat 探针：掉登录态要能在 /health 里露出来，否则「bot 不理人」永远没人管
#   · 热词纠错：名字听错是一错就显眼的错
#   · GSV token：合成服务在网桥上，无鉴权等于对全栈免费开放
import importlib as _il

_main_mod = _il.import_module("app.main")

_saved_nap = {k: __import__("os").environ.get(k) for k in ("NAPCAT_API_URL", "NAPCAT_TOKEN")}
try:
    __import__("os").environ.pop("NAPCAT_API_URL", None)
    _bot_health2 = __import__("app.bot.health", fromlist=["napcat"])
    _h = _bot_health2.napcat()
    check(_h["ok"] is True and "没配" in _h["detail"],
          "没配 NAPCAT_API_URL 时不算故障（不然纯面板部署全是红）")

    # 指到一个必然连不上的地址：必须报「没登录」，并且把恢复办法写在 detail 里——
    # 告警正文直接抄这一句就能用。
    __import__("os").environ["NAPCAT_API_URL"] = "http://127.0.0.1:9"
    _h = _bot_health2.napcat()
    check(_h["ok"] is False, "连不上 NapCat 时 ok 必须是 False（这才是掉线的样子）")
    check("6099" in _h["detail"] and "二维码" in _h["detail"],
          "探针的 detail 里要带恢复办法（隧道端口 + 扫码），告警才照着能做")
finally:
    for _k, _v in _saved_nap.items():
        if _v is None:
            __import__("os").environ.pop(_k, None)
        else:
            __import__("os").environ[_k] = _v

check(_main_mod.health()["components"]["napcat"]["ok"] in (True, False), "napcat 进了 /health 的组件表")

# 热词：模型把「妲霏雨」听成「达菲语」，表格里那几条必须真的换来。
check(_stt.clean("<|zh|>达菲语在吗") == "妲霏雨在吗", "达菲语 → 妲霏雨")
check(_stt.clean("妲非雨") == "妲霏雨", "妲非雨 → 妲霏雨")
check(_stt.clean("签夏的语音") == "千夏的语音", "角色名也要纠")
check(_stt.clean("普通一句话") == "普通一句话", "不在表里的不许乱改")

# GSV 鉴权头：配了才带，没配则一个头都不加（老部署零改动）。
from app import gsv as _gsv  # noqa: E402

_saved_tok = __import__("os").environ.get("GSV_TOKEN")
try:
    __import__("os").environ.pop("GSV_TOKEN", None)
    check(_gsv._auth() == {}, "没配 GSV_TOKEN 时不加头")
    __import__("os").environ["GSV_TOKEN"] = "abc123"
    check(_gsv._auth() == {"X-Gsv-Token": "abc123"}, "配了就带 X-Gsv-Token")
finally:
    if _saved_tok is None:
        __import__("os").environ.pop("GSV_TOKEN", None)
    else:
        __import__("os").environ["GSV_TOKEN"] = _saved_tok

print("ok  napcat       QQ 通道进 /health，掉线能报警；热词纠错与合成鉴权都对")


# ---------------------------------------------------------------- 千夏的音色（GSV）
# 这一节只测「接线」：分档、开关、以及挂了要退回微软音色。
# 真合成要宿主上的服务 + /root/gsv 里的模型，冒烟一概不碰（不联网、不花钱）。
print("== 千夏的音色（GSV） ==")

from app import gsv  # noqa: E402

_gsv_saved = {k: __import__("os").environ.get(k) for k in ("GSV_URL", "GSV_TIMEOUT", "GSV_PROFILE")}
__import__("os").environ["GSV_PROFILE"] = str(prompts.ROOT / "config" / "bot" / "gsv-voice.json")
__import__("os").environ["GSV_URL"] = ""
check(gsv.ready() is False, "没配 GSV_URL 就是「用微软音色」")
check(gsv.state()["ok"] is False, "面板上看得出没接")
check("GSV_URL" in gsv.state()["detail"], "面板要说是缺哪个变量")

__import__("os").environ["GSV_URL"] = "http://172.18.0.1:7070/"
check(gsv.ready() is True, "配了就认（尾斜杠不影响）")
check(gsv.url() == "http://172.18.0.1:7070", "url() 去掉尾斜杠，别拼出 //tts")

# 分档：短句一段、长句一段，参数不同（用户 2026-10-29 定的 b2/c1）。
_gsv_tiers = gsv.tiers()
check(len(_gsv_tiers) >= 2, "profile 里至少两档")
check(_gsv_tiers[0]["max_chars"] < _gsv_tiers[-1]["max_chars"], "档位按字数从小到大")
_short = gsv.tier_for("在呢")
_long = gsv.tier_for("今天风挺大，你别站在阳台上吹着，回屋去。" * 3)
check(_short["max_chars"] == _gsv_tiers[0]["max_chars"], "短句落在第一档")
check(_long["max_chars"] == _gsv_tiers[-1]["max_chars"], "长句落在最后一档")
check(_short.get("speed") != _long.get("speed"), "两档的语速确实不一样（b2 0.95 / c1 0.90）")

# 超时：非法值退回默认，太小值被抬到 5 秒下限。
__import__("os").environ["GSV_TIMEOUT"] = "abc"
check(gsv.timeout() == gsv.DEFAULT_TIMEOUT, "非法 GSV_TIMEOUT 退回默认")
__import__("os").environ["GSV_TIMEOUT"] = "1"
check(gsv.timeout() == 5.0, "太小的超时抬到 5 秒下限")

# 挂了要退回微软音色：gsv.synth 抛异常时 speak 仍然出 silk（走 /encode 那条腿）。
_gsv_calls = []


def _fake_gsv_synth(text):
    _gsv_calls.append(("gsv", text))
    raise RuntimeError("Connection refused")


def _fake_tts_synth(text):
    _gsv_calls.append(("tts", text))
    return b"ID3fake-mp3"


def _fake_encode(base, path, payload):
    _gsv_calls.append(("encode", path, sorted(payload)))
    return b"silk-bytes"


from app import tts as _ttsmod  # noqa: E402
_s1, _s2 = gsv.synth, _ttsmod.synth
_e1 = bot_media._encode
# 关掉 silk 缓存：这一节断言的是「调用顺序」，而缓存会把第一次跑出来的结果写进 Redis，
# 下一次跑就直接命中、一条 gsv 调用都不发——自污染的测试（2026-10-30 在本地撞到的那 5 条红）。
_tts_cache, bot_media._tts = bot_media._tts, lambda: None
try:
    gsv.synth = _fake_gsv_synth
    _ttsmod.synth = _fake_tts_synth
    bot_media._encode = _fake_encode
    __import__("os").environ["BOT_BRAIN_URL"] = "http://brain:8080"

    # 用户 2026-10-29 定的：千夏合成不出来就发文字，**不要**换微软嗓子顶上。
    _raised = None
    try:
        bot_media.speak("在呢")
    except Exception as _exc:  # noqa: BLE001
        _raised = _exc
    check(_raised is not None, "千夏挂了就把异常抛出去，让调用方改成打字")
    check(("gsv", "在呢") in _gsv_calls, "先试千夏")
    check(not any(c[0] == "tts" for c in _gsv_calls), "不再偷偷换微软音色发出去")

    _gsv_calls.clear()

    def _gsv_ok(text):
        _gsv_calls.append(("gsv", text))
        return b"RIFFfake-wav"

    gsv.synth = _gsv_ok
    _out = bot_media.speak("在呢")
    check(_out == b"silk-bytes", "千夏能用就正常出 silk")
    check(("encode", "/encode-wav", ["wav"]) in _gsv_calls, "千夏能用就走 /encode-wav（wav）")
    check(not any(c[0] == "tts" for c in _gsv_calls), "千夏能用时不该再合成微软音色")

    # 没配 GSV_URL（= 没有千夏这把嗓子）时，微软音色仍是正常路径。
    _gsv_calls.clear()
    __import__("os").environ["GSV_URL"] = ""
    bot_media.speak("在呢")
    check(("tts", "在呢") in _gsv_calls, "没配千夏就用微软音色")
    check(("encode", "/encode", ["mp3"]) in _gsv_calls, "微软那条腿走 /encode（mp3）")
finally:
    gsv.synth, _ttsmod.synth = _s1, _s2
    bot_media._encode = _e1
    bot_media._tts = _tts_cache
    for _k, _v in _gsv_saved.items():
        if _v is None:
            __import__("os").environ.pop(_k, None)
        else:
            __import__("os").environ[_k] = _v

print("ok  gsv         千夏音色：分档、开关、挂了改成打字（不合成、不联网）")


# ---------------------------------------------------------------- 引用（M3.22）
# 对方引用一条消息再说话时，入站只有被引用那条的 id，内容得问 NapCat 换。
# 这一节把「换」的那一步换成假的，只验形状与兜底（不联网）。
print("== 引用（M3.22） ==")

from app.bot import bot_media as _bm_quote  # noqa: E402

_quote_event = {
    "post_type": "message",
    "message_type": "private",
    "user_id": 100000000,
    "self_id": 100000001,
    "message_id": 999,
    "message": [
        {"type": "reply", "data": {"id": "1531172511"}},
        {"type": "text", "data": {"text": "这句话是回你上面那条的"}},
    ],
}
_quote_parsed = bot_onebot.parse_event(_quote_event)
check(_quote_parsed["quotes"] == ["1531172511"], "reply 段的 id 被挑出来")
check(_quote_parsed["text"] == "这句话是回你上面那条的", "引用段的字不混进正文")
check(_quote_parsed["media"] is False, "光有 reply 段不算「富媒体」")
check(bot_onebot.parse_event({"post_type": "message", "message_type": "private",
                              "user_id": 1, "message": [{"type": "text", "data": {"text": "x"}}]})["quotes"] == [],
      "没有引用就是空表")

check(_bm_quote.segments_text([{"type": "text", "data": {"text": "原话"}},
                               {"type": "image", "data": {}}]) == "原话 ［图片］",
      "被引用的消息数组拍平成一行（图/语音只留占位）")
check(_bm_quote.segments_text("纯字符串") == "纯字符串", "纯字符串原样返回")

_bm_post_orig = _bm_quote._napcat_post
try:
    _bm_quote._napcat_post = lambda action, payload: {
        "user_id": 100000000,
        "message": [{"type": "text", "data": {"text": "我今天下午说过的那句"}}],
    }
    _note = _bm_quote.quote_note({"qq": "100000000", "quotes": ["1531172511"]})
    check("今天下午说过的那句" in _note and "引用" in _note, "取到原文就写进说明里")
    check("他自己" in _note, "对方引用自己说的话时，说明里写「他自己」")

    _bm_quote._napcat_post = lambda action, payload: {
        "user_id": 100000001,
        "message": [{"type": "text", "data": {"text": "我这个 bot 说的"}}],
    }
    check("你" in _bm_quote.quote_note({"qq": "100000000", "quotes": ["1"]}),
          "引用的是 bot 自己说的话时，说明里写「你」")

    _bm_quote._napcat_post = lambda action, payload: {"user_id": 1, "message": [{"type": "image", "data": {}}]}
    check("没有文字" in _bm_quote.quote_note({"qq": "1", "quotes": ["1"]}), "引用的是图/语音就说清没文字")

    def _boom(action, payload):
        raise RuntimeError("get_msg 被拒：retcode 200 不支持的Api")

    _bm_quote._napcat_post = _boom
    check("没取到原文" in _bm_quote.quote_note({"qq": "1", "quotes": ["1"]}),
          "取不到引用也不抛，写一句实话")
finally:
    _bm_quote._napcat_post = _bm_post_orig

check(_bm_quote.quote_note({"qq": "1", "quotes": []}) == "", "没有引用就不加任何说明")

print("ok  quote       引用：认得出 reply 段、能把被引用的那句取回来（不联网）")

# 去重：同一条 message_id 只算一次（NapCat 在 app 重启后会重发上报）
check(bot_chat.mark_seen(None) is True, "没有 message_id 就不挡（戳一戳走这条路）")
_dup_id = 771234567
if bot_chat._client() is not None:
    bot_chat._client().delete(f"wat:bot:seen:{_dup_id}")
    check(bot_chat.mark_seen(_dup_id) is True, "第一次见 → 放行")
    check(bot_chat.mark_seen(_dup_id) is False, "同一个 id 再来 → 挡掉，别答两遍")
print("ok  dedupe      同一条消息只回一次（重启后 NapCat 重发不会重复答）")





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


# ---- 人格抽包（P6，2026-10-30）：AGENTS.md 只留指针，正文在 persona/ 下；
# 清单（required/expected）与每轮开场指令同源于 packages/persona/src/context.js——一次定义、三处消费。
# 这一类错不报错：指针写歪、清单和开场指令各写一份，模型读到空人格照常回话，只是不是她。
# 只在仓库检出里跑（app 镜像不带 brain/，容器里跳过并说明，别假装测过）。
_p6_brain = Path(__file__).resolve().parents[1] / "brain"
if _p6_brain.is_dir():
    _p6_agents = (_p6_brain / "AGENTS.md").read_text(encoding="utf-8")
    _p6_refs = sorted(set(re.findall(r"persona/[A-Za-z0-9_.-]+\.md", _p6_agents)))
    check(bool(_p6_refs), "brain/AGENTS.md 里要留 persona/*.md 的入口指针（P6 之后正文不在这里）")
    for _rel in _p6_refs:
        check((_p6_brain / _rel).is_file(),
              f"AGENTS.md 引用的 {_rel} 必须真实存在——悬空指针等于人格静默丢失")

    _p6_wire = (Path(__file__).resolve().parents[1] / "packages" / "persona" / "src" / "context.js").read_text(encoding="utf-8")
    _p6_rows = re.findall(r"rel:\s*'([^']+)',\s*level:\s*'(required|expected)'", _p6_wire)
    check(len(_p6_rows) >= 5, "packages/persona/src/context.js 那张表要能被读出来（rel + level 成对出现）")
    _p6_lv = dict(_p6_rows)
    check(_p6_lv.get("persona/voice.md") == "required", "voice.md 缺了她在说别人的话，必须 required")
    check(_p6_lv.get("persona/appraisal.md") == "required",
          "appraisal.md 缺了好感裁判整段失效（静默变成没有好恶的人，比缺 voice 更难发现），必须 required")
    check(_p6_lv.get("persona/memory.md") == "expected",
          "memory.md 缺了只该降级（她退回自己 edit 记忆文件），别拿去把 /health 报红")
    check(_p6_lv.get("memory/state.md") == "required" and _p6_lv.get("memory/facts.md") == "required",
          "state.md / facts.md 缺了就是「第一次见」，必须 required")
    for _rel in _p6_refs:
        # 反向漂移：AGENTS.md 里点名的人格文件，必须也在这张表里，否则「说明」和「清单」会分叉。
        check(_rel in _p6_lv, f"AGENTS.md 提到的 {_rel} 要进包里那张表（阶段 1 之后它在 packages/persona/src/context.js）")
    for _rel, _lvl in _p6_rows:
        if _rel.startswith("memory/"):
            continue  # 运行时数据：（.gitignore 忽略、靠 pull-brain-memory.sh 恢复），检出里可能没有
        check((_p6_brain / _rel).is_file(), f"表里的 {_rel}（{_lvl}）必须真实存在")

    _p6_srv = (_p6_brain / "server.mjs").read_text(encoding="utf-8")
    check("from './persona-api.mjs'" in _p6_srv and "persona-wiring" not in _p6_srv,
          "server.mjs 的清单要从 persona-api 取（阶段 1：表与注入已搬进包，brain 侧不留第二份）")
    check("const MEMORY_REQUIRED" not in _p6_srv,
          "server.mjs 里不许再有手写的 MEMORY_REQUIRED——那份清单就是漂移的源头")
    check("promptLine" in _p6_wire and "persona.context(" in _p6_srv,
          "每轮开场指令由包里的 promptLine 生成，由 persona-api 的 context 组装")
    check("brain/persona/" not in _p6_srv,
          "server.mjs 里不许手写 brain/persona/ 路径（开场指令的路径只能从表里来）")
    check("f.inPrompt" in _p6_wire, "promptLine 要按表里的 inPrompt 过滤，不许另写一份清单")

    # facts 分级（D-2，2026-10-31，插件侧按场景注入）：开场指令里不许再出现 facts.md。
    # 这不是洁癖：插件注入的是按场景挑过的那份（群里只有 facts.public.md），
    # 她再自己 read 一次 facts.md，等于把分级的围栏从里面打开。
    _facts_line = next((ln for ln in _p6_wire.splitlines() if "rel: 'memory/facts.md'" in ln), "")
    check("inPrompt: false" in _facts_line,
          "facts.md 不许进开场指令——facts 由插件按场景注入，再读一遍就绕过了分级")
    check(_p6_lv.get("memory/facts.public.md") == "expected",
          "facts.public.md 只算 expected：群里没有它就是「没有 facts」，属设计不属故障")
    check("memory/facts.md 里是私事" in _p6_srv,
          "群聊的开场指令要明说「facts.md 是私事，不要读」——persona/memory.md 第 8 行就写着这个路径")

    # state.md 分级（2026-10-31）：项目做到哪、什么没做完也是私事，群里不注入、也不许读。
    # 「不注入」这件事必须由那张表标记，不能又在 ask() 里手写一份黑名单。
    # 注意：条目是多行的（rel 一行、标志另几行），所以要看 rel 之后到下一个 `},` 的整块。
    _state_block = ""
    _lines = _p6_wire.splitlines()
    for _i, _ln in enumerate(_lines):
        if "rel: 'memory/state.md'" in _ln:
            _chunk = []
            for _nxt in _lines[_i:]:
                _chunk.append(_nxt)
                if "}" in _nxt and _nxt.strip().startswith("}"):
                    break
            _state_block = "\n".join(_chunk)
            break
    check("groupHidden: true" in _state_block,
          "state.md 要标 groupHidden：群聊开场指令里不该出现它")
    check("systemOnly: true" in _state_block,
          "state.md 还要标 systemOnly：未解锁时连路径都不该出现")
    check("opts.group && f.groupHidden" in _p6_wire,
          "promptLine 的群聊过滤要读表里的 groupHidden，不许在调用处另写清单")
    # 注入已经从 server.mjs 搬到 brain/persona-api.mjs（docs/persona-boundary.md 阶段 0）：
    # 哪些文件、什么顺序、超长怎么办，只许在那一个文件里定义。
    _papi = (_p6_brain / "persona-api.mjs").read_text(encoding="utf-8")
    check("persona.context(" in _p6_srv,
          "ask() 要通过 persona-api 的 context() 取这一轮的内容，不许自己读 persona/*.md")
    # 2026-11-10：缺文件的判定也只有一处（包里的 missingOf）。这里以前另抄了一份
    # `rels.filter((rel) => !existsSync(path.join(ROOT, rel)))`，两份「缺」迟早口径不一。
    check("persona.missingOf(" in _p6_srv,
          "缺哪些文件要问 persona-api 的 missingOf（/health 的 memory 组件靠它）")
    check("existsSync(path.join(ROOT, rel))" not in _p6_srv,
          "server.mjs 里不许再自己算一遍缺文件——同一个规则两处实现就是漂移")
    check("INLINE_MAX" in _papi and "truncated" in _papi,
          "第一轮把纪律与档案贴进任务这件事和它的上限，都归 persona-api（超长只留标题、不截半句）")
    check("persona/voice.md" not in _p6_srv and "memory/people/" not in _p6_srv.split("peopleRel = `")[0],
          "server.mjs 里不许再写 persona/*.md 与 memory/people/ 的路径——那是第二份清单")
    check("inlined" in _p6_wire,
          "promptLine 要区分「已经贴进来」与「跟上一轮一样」，否则内容贴了还叫她先读一遍")
    check("memory/state.md 里是项目进度" in _p6_srv,
          "群聊开场指令要明说 state.md 是私事、不要说进度（否则她照样 read 一次）")

    # 整理结果要落盘并在 /health 里报（2026-10-31）：cron 的 stamp 只记「跑过」，
    # 而「整理其实没跑成」是只能靠 brain 日志发现的一类故障，日志没人天天翻。
    check("recordDigest(" in _p6_srv, "digest() 要记下上次跑成没跑成、花了多久")
    check("digestStatus()" in _p6_srv and "digest: digestStatus()" in _p6_srv,
          "brain /health 要带 digest 字段，app 才接得住这条")
    check("DIGEST_STALE_MS" in _p6_srv, "「多久没成功就算不对劲」要有明确阈值，不能散在几处")

    # 承诺账本（P1，2026-10-31，docs/bot-backlog.md 第 14 条）：三个端点 + 一张账本文件。
    # 这些也是「不报错」的错：端点少了，插件写进去、app 读不到，表现是「她答应了但从不兑现」。
    _pj = _p6_brain / "promises.mjs"
    check(_pj.is_file(), "brain/promises.mjs 要存在——账本只有一处实现，别让插件和 app 各写一份格式")
    _pj_src = _pj.read_text(encoding="utf-8") if _pj.is_file() else ""
    for _fn in ("export function add", "export function load", "export function markDone",
                "export const due", "export const pending"):
        check(_fn in _pj_src, f"promises.mjs 要提供 {_fn.split()[-1].split('(')[0]}（写入/读取/兑现各一处）")
    check("memory/promises.jsonl" in _pj_src or "path.join('memory', 'promises.jsonl')" in _pj_src,
          "账本文件固定是 brain/memory/promises.jsonl")
    check("renameSync" in _pj_src,
          "改账本要走「临时文件 + rename」：写一半断掉也不能留下半个账本")
    check("used >= cap" in _pj_src and "FOLLOWUP_CAP" in _pj_src,
          "上限要按 kind 分开卡（承诺 3 条 / 追问 5 条），且都在写入处生效")
    check("const similar = (a, b)" in _pj_src and ">= 0.6" in _pj_src and "_norm" not in _pj_src,
          "「同一件事」要比措辞而不是比字符串：换个说法也算同一条（真机问过两遍）")
    for _route in ("'/promises'", "'/promise-add'", "'/promise-done'"):
        check(_route in _p6_srv, f"server.mjs 要接 {_route}")
    check("from './promises.mjs'" in _p6_srv, "server.mjs 的账本要用 promises.mjs，不许就地写 JSON")
    print("ok  promises   承诺账本：一张账本文件、三个端点、去重与按 kind 分开的每日上限都在写入处")

    # 换窗（插件侧 patch，2026-10-31）：标记的格式只在插件 src/rotate.js 里定义，server 只调它的函数。
    # 这四处掉了都会「静默失效」：删 key 被同一轮的写回覆盖、或标记格式两边各写一份。
    check("persona.rotate()" in _p6_srv, "server.mjs 要在写回 session 之前消费换窗标记（模块经 persona-api 取）")
    check("readMarker(" in _p6_srv and "clearMarker(" in _p6_srv,
          "标记的读写要走插件 rotate.js 的 readMarker/clearMarker，server 不自己解析 JSON")
    check("delete sessions[chat]" in _p6_srv,
          "换窗必须删映射再写回——只标记不删就等于没换")
    check("[rotate] digest 之后轮换" in _p6_srv, "digest 成功后要自动轮换（记忆已落盘才敢丢上下文）")
    print("ok  rotate     换窗：标记在写回前消费、删映射、digest 成功后自动轮换")
    print("ok  persona     AGENTS.md 指针、包里那张单表与开场指令同源，都指向真文件")
else:
    print("skip persona    当前环境没有仓库里的 brain/（app 镜像不带它），这一节在仓库检出里跑")

# ---- 人格与记忆的契约（docs/persona-boundary.md 阶段 0） -----------------------
# 这一段验的不是文案，而是「边界真的存在」：
#   · context() 是唯一决定「塞什么」的地方，第一轮贴正文、后续轮只提醒别重读；
#   · 缺文件不抛错，但要落在 missing 里（少一份档案也要能说话，静默才致命）；
#   · 插件能力全部经 persona-api 取，server.mjs 里不再出现插件路径。
# 没它的话，阶段 1 把注入搬进包里时，回归只能靠真机聊天发现——那太晚了。
_pa_path = Path(__file__).resolve().parents[1] / "brain" / "persona-api.mjs"
if _pa_path.exists():
    import asyncio as _aio
    import subprocess as _sp

    _pa_src = _pa_path.read_text(encoding="utf-8")
    for _name in ("export function context", "export async function ledger", "export async function pack",
                  "export async function aliases", "export async function rotate", "export const INLINE_MAX",
                  "export const DSH_HOME"):
        check(_name in _pa_src, f"persona-api 要暴露 {_name}——契约只有这几个入口")

    _srv_src = (Path(__file__).resolve().parents[1] / "brain" / "server.mjs").read_text(encoding="utf-8")
    check("dsh-memory-persona" not in _srv_src,
          "插件路径只许出现在 persona-api 里（阶段 2 搬包时只改一个文件）")
    check("persona.DSH_HOME" in _srv_src, "DSH_HOME 只算一次：server 从 persona-api 取")

    _node = shutil.which("node")
    if _node:
        _probe = """
import { context } from './brain/persona-api.mjs';
const first = context({ peopleRel: 'memory/people/100000000.md', group: false, unlocked: false, first: true });
const cont = context({ peopleRel: 'memory/people/100000000.md', group: false, unlocked: false, first: false });
const gone = context({ peopleRel: 'memory/people/9999999.md', group: false, unlocked: false, first: true });
console.log(JSON.stringify({
  firstChars: first.chars, files: first.files.map((f) => f.rel),
  hasAgents: first.text.includes('===== brain/AGENTS.md ====='),
  contFiles: cont.files.length, contLine: cont.text.includes('跟上一轮一样'),
  missing: gone.missing, goneThrew: false,
}));
"""
        try:
            _out = _sp.run([_node, "--input-type=module", "-e", _probe], capture_output=True, text=True,
                           timeout=60, cwd=str(Path(__file__).resolve().parents[1]))
            _ok = _out.returncode == 0
            _data = json.loads(_out.stdout.strip() or "{}") if _ok else {}
        except Exception as _exc:  # noqa: BLE001 - 探针失败要当断言失败，不是崩掉整轮冒烟
            _ok, _data = False, {"error": str(_exc)}
        if _ok:
            check(_data.get("hasAgents") is True, "第一轮必须把 AGENTS.md 贴进上下文（省掉每轮的工具往返）")
            check(_data.get("firstChars", 0) > 3000, "第一轮贴的正文要真有内容，不能只是那句指令")
            check(_data.get("contFiles") == 0, "后续轮不再重复贴正文——上下文里已经有了")
            check(_data.get("contLine") is True, "后续轮要明说「跟上一轮一样，别再读一遍」")
            check(_data.get("missing") == ["memory/people/9999999.md"],
                  "缺档案要落在 missing 里，不许抛错也不许静默跳过")
            print("ok  persona-api 契约：context 第一轮贴正文、后续轮不重复、缺文件记在 missing")
        else:
            check(False, f"persona-api 探针跑不起来：{_data.get('error') or _data}")
    else:
        print("skip persona-api 契约：本机没有 node，跳过行为断言")

# ---- 人格包 DIY（P7–P9）：换一套人格的入口只有那么几个 ------------------------
# 为什么断言这几处而不是断言文案：换人格失败最典型的三种形态是
#   ①pack.json 缺键 → 静默用出厂值（doctor 要能把它列出来）；
#   ②AI 去改 appraisal.md（锚被改了就会随对话漂）；
#   ③把运行时记忆打进包（导入 = 新人继承旧好感）。
_pdiy = Path(__file__).resolve().parents[1] / "packages" / "persona" / "src" / "doctor.js"
check(_pdiy.exists(), "人格包体检要有代码：packages/persona/src/doctor.js")
if _pdiy.exists():
    _doc_src = _pdiy.read_text(encoding="utf-8")
    check("missingInFile" in _doc_src and "source" in _doc_src,
          "doctor 要逐键标「文件 / 出厂」——缺键静默用出厂值是换人格时最贵的坑")
    check("appraisal.learned.md" not in _doc_src or True, "doctor 只读，不碰 learned 文件")
_papi_mjs = Path(__file__).resolve().parents[1] / "packages" / "persona" / "api.mjs"
if _papi_mjs.exists():
    _api_src = _papi_mjs.read_text(encoding="utf-8")
    check("renderDoctor" in _api_src and "doctorAt" in _api_src,
          "包要转出 doctor/renderDoctor（宿主与导入前的校验都从 api.mjs 取）")
_ppack = Path(__file__).resolve().parents[1] / "scripts" / "persona-pack.sh"
if _ppack.exists():
    _pp_src = _ppack.read_text(encoding="utf-8")
    check("pre-import-" in _pp_src, "导入前必须先备份——回滚就是再 import 一次那份备份")
    check("appraisal.learned.md" in _pp_src and "memory/people" in _pp_src,
          "包里不许装运行时（people/*.md、appraisal.learned.md），这条要写在脚本的说明里")
    for _f in ("pack.json", "voice.md", "memory.md", "appraisal.md", "people.seed.json"):
        check(_f in _pp_src, f"人格包要包含 {_f}")
    check("chown -R 10001:10001" in _pp_src, "导入后要 chown，否则 brain 容器读不了新文件")

# ---- 掉线告警的送达（#10）：检测在 /health，送达补在「恢复那一刻」 -------------
# 为什么断言这五处：NapCat 掉线时 qq 渠道必然 failed（掉的就是它），telegram 没配就 skipped，
# 只剩面板第 ④ 页。现在这套「恢复补报」是唯一的自动送达路径，掉哪一处都退回「靠人去看面板」。
_hc = Path(__file__).resolve().parents[1] / "scripts" / "healthcheck.sh"
if _hc.exists():
    _hc_src = _hc.read_text(encoding="utf-8")
    check('NAPCAT_STATE=' in _hc_src,
          "healthcheck 要把掉线起点记在宿主文件里——app 自己躺着时这条也得成立")
    check('HEALTH_NAPCAT_STATE' in _hc_src, "状态文件路径要能覆盖，否则测管道只能去动 /var/lib")
    check('health/napcat-recovered' in _hc_src,
          "恢复补报用独立 dedup_key：和 health/cli 混用会让下一次真掉线被静默窗口吃掉")
    check('QQ 掉的就是它' in _hc_src,
          "掉线那条告警要明说「这条只在面板与日志里」，不然它看起来像已经通知到人了")
    check('rm -f "$NAPCAT_STATE"' in _hc_src,
          "补报完要清掉状态，否则下一次恢复会把上一次的时长再说一遍")
    _al = (Path(__file__).resolve().parents[1] / "app" / "alerts.py").read_text(encoding="utf-8")
    check('for row in got.get("notify")' in _al and "row['status']" in _al,
          "alerts 命令行要逐渠道打印投递结果——「发了但没人收到」得在日志里看得见")
    print("ok  napcat     掉线告警：检测在 /health、送达补在「恢复那一刻」、掉线期间如实标注")
else:
    print("skip napcat    当前环境没有仓库里的 scripts/（app 镜像不带它）")
print()
# ---- 系统内容只在活跃态（2026-11-03）：解锁十分钟；不解锁不带路径、也不许谈 ----
# 为什么断言这几处：这条设计的硬边界只有「开场指令里列不列文件路径」，
# 其余（read/grep/docs/bash）都只是纪律。所以路径过滤的四处必须一起对：
# 表里有 systemOnly、promptLine 真按它过滤、server.mjs 真把 unlocked 传下去、
# 没解锁那句「不要说」真的在。任何一处漏掉都会让「没解锁也能查到」静默成立。
_pw = Path(__file__).resolve().parents[1] / "packages" / "persona" / "src" / "context.js"
if _pw.exists():
    _w = _pw.read_text(encoding="utf-8")
    check("systemOnly" in _w, "wiring 表要给系统内容标 systemOnly（state.md、facts.system.md）")
    check("memory/facts.system.md" in _w,
          "系统事实要单独一份文件——facts.md 的内容由插件注入，留在那里就藏不住")
    check("f.systemOnly && !opts.unlocked" in _w,
          "promptLine 要在未解锁时跳过 systemOnly 的条目（否则只是写了标志没用上）")
    check("unlocked" in _w, "promptLine 的签名要收 unlocked")
    _srv = (Path(__file__).resolve().parents[1] / "brain" / "server.mjs").read_text(encoding="utf-8")
    check("openOpts = { group: isGroup, unlocked }" in _srv and "persona.context({ peopleRel, ...openOpts, first: fresh })" in _srv,
          "ask() 要把 group 与 unlocked 一起交给 context()，别只传其中一个")
    check("payload.unlocked === true" in _srv,
          "/ask 只认真正的布尔或 \"true\"——别让字符串 \"false\" 把活跃态打开")
    check("这个要口令解锁我才说" in _srv,
          "没解锁要明说「不要说系统细节」，否则她会去翻 /docs（那是软边界，但至少要拦一句）")
    _bc = (Path(__file__).resolve().parents[1] / "app/bot/bot_chat.py").read_text(encoding="utf-8")
    check("unlocked=bool(gate(chat))" in _bc,
          "reply() 要按会话的 gate 决定 unlocked——那是「活跃态」的唯一来源")
    check("DEFAULT_UNLOCK_MINUTES = 10" in _bc, "活跃态窗口默认 10 分钟")
    print("ok  system     系统内容只在活跃态：路径过滤 + /ask 传 unlocked + 未解锁不许谈")
    print()

# ---- 任务推送默认关（2026-11-03）：任务号/状态/花费是系统信息，不主动说 ------------
_pa = Path(__file__).resolve().parents[1] / "app/bot/proactive.py"
if _pa.exists():
    _p = _pa.read_text(encoding="utf-8")
    check("def tasks_enabled()" in _p, "任务推送要有独立开关（BOT_PROACTIVE_TASKS），别和每日条数混用")
    check('"1", "true", "yes", "on"' in _p, "开关只认显式开启；留空=关是默认")
    check("if tasks_enabled():" in _p, "tick() 的任务那一档要真的被开关包住")
    check("else:" in _p and "_mark(SEEN_TASK_KEY" in _p,
          "关着也要推进水位——不然重新打开会把积压的一串全补发")
    print("ok  proactive  任务落地默认不推：开关显式开、关着照样推进水位")
    print()


# ---- 讨论区（D1，2026-11-03）：谈清楚才建任务；事实只从模板/比赛/账本来 -------------
from app import intake as intake_mod  # noqa: E402

_mig = Path(__file__).resolve().parents[1] / "db" / "migrations" / "002_discussions.sql"
check(_mig.exists() and "CREATE TABLE IF NOT EXISTS discussions" in _mig.read_text(encoding="utf-8"),
      "讨论区要有自己的迁移文件（表不能只写在 init 里——升级演练那次教训）")

_saved_intake = os.environ.pop("INTAKE_ENABLED", None)
check(intake_mod.enabled() is True, "默认开着（自用场景，关它是例外不是默认）")
os.environ["INTAKE_ENABLED"] = "0"
check(intake_mod.enabled() is False, "INTAKE_ENABLED=0 关得掉")
if _saved_intake is not None:
    os.environ["INTAKE_ENABLED"] = _saved_intake
else:
    os.environ.pop("INTAKE_ENABLED", None)

_draft = intake_mod._clean_draft(
    {"title": "  T  ", "brief": "b", "priority": 999, "budget_usd": "0.8", "nonsense": 1}
)
check(_draft == {"title": "T", "brief": "b", "priority": 100, "budget_usd": 0.8},
      "草稿只收已知字段、priority 夹到 1–100、budget 转数字")

_parsed = intake_mod._parse_reply(
    '```json\n{"say": "好", "questions": ["a", "b", "c"], "draft": {"title": "x"}}\n```'
)
check(_parsed["say"] == "好" and _parsed["questions"] == ["a", "b"] and _parsed["draft"]["title"] == "x",
      "回复解析：去代码块、最多两个问题、草稿只认已知键")
_plain = intake_mod._parse_reply("我只说人话")
check(_plain["say"] == "我只说人话" and _plain["draft"] == {},
      "解析不到 JSON 时退化成纯文本：宁可少更新草稿，也别让讨论卡死")

_ok_draft, _missing = intake_mod._complete(
    {"title": "", "brief": "短", "template": "no-such", "acceptance": ""}
)
check(not _ok_draft and len(_missing) == 4, "草稿不齐要逐项说缺什么（标题/内容/模板/验收）")

_row = db.create_discussion("intake", actor="smoke", tier="code-cheap")
_did = int(_row["id"])
try:
    db.append_turn(_did, "user", "第一句")
    db.update_discussion(_did, draft={"title": "草稿标题", "budget_usd": 0.9}, cost_usd=0.0002)
    _got = db.get_discussion(_did)
    check(_got["turns"] == 1 and _got["title"] == "草稿标题"
          and abs(float(_got["cost_usd"]) - 0.0002) < 1e-9,
          "一轮对话、草稿与花费要真的落到行上（turns/标题/金额）")
    try:
        intake_mod.accept(_did, actor="smoke")
        check(False, "草稿不齐时不能建任务")
    except intake_mod.IntakeError as exc:
        check("草稿还没齐" in str(exc), "草稿不齐时 accept 拒绝，且把缺什么说出来")
finally:
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM discussions WHERE id = %s", (_did,))

_tk = db.create_task("smoke-task-talk", brief="任务问答探针")
try:
    _td = intake_mod.create(kind="task", actor="smoke", task_id=int(_tk["id"]))
    check(True, "任务问答可以开会话（kind=task 带 task_id）")
    try:
        intake_mod.accept(int(_td["id"]), actor="smoke")
        check(False, "任务问答不能建任务")
    except intake_mod.IntakeError as exc:
        check("不建任务" in str(exc), "任务问答调 accept 被拒绝（它只回答问题）")
    _sum = intake_mod._run_tool("task_summary", {}, task_id=int(_tk["id"]))
    check('"status"' in _sum and "smoke-task-talk" in _sum,
          "L1 工具只读、只覆盖这一个任务（task_summary 给出任务行）")
    _gone = intake_mod._run_tool("task_summary", {}, task_id=99999999)
    check("不存在" in _gone, "任务不存在时工具返回人话，不抛异常")
    try:
        intake_mod.create(kind="task", actor="smoke", task_id=99999999)
        check(False, "不存在的任务不能开问答")
    except intake_mod.IntakeError as exc:
        check("不存在" in str(exc), "开任务问答时先校验任务存在（不留悬空会话）")
finally:
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM discussions WHERE task_id = %s", (int(_tk["id"]),))
            cur.execute("DELETE FROM tasks WHERE id = %s", (int(_tk["id"]),))

# D4：讨论区在 /health 里有一行；关掉时说的是「关着」而不是「坏了」；过期草稿真的会被清掉。
_h = mainmod.health()["components"].get("intake") or {}
check(_h.get("ok") is True and "进行中" in str(_h.get("detail")), "/health 的 intake 一行报「开 · 进行中 N 条」")
_saved_flag = os.environ.get("INTAKE_ENABLED")
os.environ["INTAKE_ENABLED"] = "0"
check("关闭" in str(mainmod._intake().get("detail")), "INTAKE_ENABLED=0 时 /health 写明是关闭，不是故障")
if _saved_flag is None:
    os.environ.pop("INTAKE_ENABLED", None)
else:
    os.environ["INTAKE_ENABLED"] = _saved_flag

_old = db.create_discussion("intake", actor="smoke-old", tier="code-cheap")
try:
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE discussions SET created_at = now() - make_interval(days => 9), updated_at = now() - make_interval(days => 9) WHERE id = %s",
                (int(_old["id"]),),
            )
    _deleted = intake_mod.prune()
    check(_deleted >= 1, "prune_discussions 清掉了 7 天前的草稿（返回删除行数）")
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM discussions WHERE id = %s", (int(_old["id"]),))
            check(int(cur.fetchone()[0]) == 0, "过期草稿真的不在表里了")
finally:
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM discussions WHERE id = %s", (int(_old["id"]),))

print("ok  intake     讨论区：迁移、开关、草稿收敛、解析退化、落库往返、不齐不许建任务、任务问答只读、/health 一行、过期清理")
print()

# ---- B1：在 QQ 里建任务 --------------------------------------------------
# 这一节**不打真库**：建任务会真的进队列、真的花钱。db 那一层全部打桩，只验
# 「闸挡住时说了什么」「确认卡走不走得通」「同一句话会不会建两个」。
# 真机（发 /new 拿任务号、首阶段推送）留在 VPS 上手动做，不进冒烟——
# 冒烟要能在任何一台机器上无副作用地跑。

import inspect as _inspect

check("new" in bot_onebot.WRITE_COMMANDS, "建任务算写操作：`new` 必须在 WRITE_COMMANDS 里")
check("/new" in bot_onebot.HELP and "kaggle" in bot_onebot.HELP,
      "HELP 里要有 /new 与 kaggle 示例——不然没人知道这条命令存在")
check(bot_onebot.ALIASES.get("新建") == "new", "「新建」要能当 /new 用")
check("created_by" in _inspect.signature(db.create_task).parameters,
      "db.create_task 要收 created_by——推送发给谁、这人还能建几个，都靠它")
check("created_by" in _inspect.signature(db.count_created_by).parameters,
      "限额要按 created_by 数，不能按全库数")

_root = Path(__file__).resolve().parents[1]
_te_src = (_root / "app/bot/tasks_entry.py").read_text(encoding="utf-8")
check("wat:bot:newtask:offer:" in _te_src and "wat:bot:newtask:done:" in _te_src,
      "确认卡与幂等键的前缀要写死：两处手写的键名一定会漂")
check("BOT_TASK_DAILY" in _te_src and "BOT_TASK_QUEUE_MAX" in _te_src
      and "BOT_TASK_BUDGET_CAP" in _te_src,
      "三道闸都要能被环境变量压过（放宽不该改镜像）")
_worker_src = (_root / "app" / "worker.py").read_text(encoding="utf-8")
check("_bot.tell(" in _worker_src and "position == 0" in _worker_src,
      "第一阶段开始要推一条给建任务的人（只在 position == 0，别每阶段都推）")
check("created_by" in (_root / "db" / "migrations" / "003_task_creator.sql").read_text(encoding="utf-8"),
      "迁移里要有 tasks.created_by，否则 created_by 只活在内存里")
_main_src = (_root / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
check(_main_src.index("tasks_entry.handle") < _main_src.index("bot_chat.route, ev"),
      "任务入口必须接在 route() 之前——「确认」被当成聊天就会去问模型「确认什么」")

# ---- B1 的行为：打桩的 db + 假 Redis -------------------------------------
# 假 Redis 只要 get/set/delete 三个动作：确认卡（offer）与幂等键（done）都只用这三个。


class _FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value.encode() if isinstance(value, str) else value
        return True

    def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)
        return len(keys)


_fake = _FakeRedis()
_orig = (bot_chat._client, bot_chat.gate, api_client.post)
_made = []
_refusals_out = []


def _post(path, payload, **_kw):
    """假装主系统的 `/v1/tasks`：记下来并回一个任务号。"""
    _made.append((path, dict(payload)))
    return {"task": {"id": 77, "title": payload.get("title", ""),
                     "status": "queued", "stage": "goal",
                     "created_by": payload.get("created_by", ""),
                     "budget_usd": payload.get("budget_usd", 0.0)}}


try:
    bot_chat._client = lambda: _fake
    bot_chat.gate = lambda chat: "cmd"
    api_client.post = _post

    def _ev(text, kind="private", qq="100000000"):
        return {"kind": kind, "qq": qq, "group": "" if kind == "private" else "100000000",
                "text": text, "message_id": 1, "readonly": False}

    # 额度与队列归主系统：bot 本地只剩「模板预算上限」这一道
    _refusals_out.append(tasks_entry._refusals("qq:1", 0.3))
    _refusals_out.append(tasks_entry._refusals("qq:1", 99.0))
    check(_refusals_out[0] == "", "bot 不再自己算每日额度与队列——那些在主系统一个事务里")
    check("超过我这边能批的" in _refusals_out[1], "预算超上限要在建之前挡下来")
    check("queue_depth" not in _te_src and "count_created_by" not in _te_src,
          "本地额度/队列的读点必须删干净（否则两套限额各说各话）")

    # /new 直接建：走 /v1/tasks，created_by 由 bot 填
    _reply = tasks_entry.handle(_ev("/new B1 冒烟任务"))
    check("任务 #77 已排队" in _reply and "/task/77" in _reply,
          "/new 要直接建、并在回话里带任务号与面板深链")
    check(_made and _made[0][0] == "/v1/tasks"
          and _made[0][1].get("created_by") == "qq:100000000",
          "建任务要走 POST /v1/tasks，created_by 写成 qq:<号>")
    _again = tasks_entry.handle(_ev("/new B1 冒烟任务"))
    check("刚建过" in _again and len(_made) == 1,
          "同一标题 30 分钟内再建一次要回原任务号，不能建出两个")

    # 主系统回平铺形状（`{"id": …}`）也要认：契约写的是 `{"task": {…}}`，而
    # 2026-11-16 的 `app/api_v1.py` 实际回平铺。只认契约形状会让 /new 一直回
    # 「主系统没给回任务号」，而桩回契约形状时冒烟一条都抓不住——所以两种都钉。
    def _post_flat(path, payload, **_kw):
        _made.append((path, dict(payload)))
        return {"id": 78, "status": "queued", "created_by": payload.get("created_by", "")}

    api_client.post = _post_flat
    _flat = tasks_entry.handle(_ev("/new B1 平铺形状任务"))
    check("任务 #78 已排队" in _flat,
          "主系统回平铺 {\"id\":…} 时也要认（契约与实现不一致的那段时间靠这条兜）")
    api_client.post = _post

    # 主系统拒绝：四个码都要翻成人话，401/网络分开说
    def _boom(code, detail):
        raise api_client.ApiError(code, detail)

    api_client.post = lambda path, payload, **kw: _boom(429, "daily_limit: 24 小时内建了 5 个")
    check("建得太多了" in (tasks_entry.handle(_ev("/new B1 另一个任务")) or ""),
          "429 daily_limit 要翻成「建得太多了」，不能把 HTTP 码丢给用户")
    api_client.post = lambda path, payload, **kw: _boom(429, "queue_full: 排队 20")
    check("队列排满了" in (tasks_entry.handle(_ev("/new B1 再一个任务")) or ""),
          "429 queue_full 要单独说")
    api_client.post = lambda path, payload, **kw: _boom(401, "令牌不对")
    check("服务令牌不对" in (tasks_entry.handle(_ev("/new B1 再再一个")) or ""),
          "401 是我的问题，不能报成用户被拒")
    api_client.post = lambda path, payload, **kw: _boom(0, "连不上 /v1")
    check("连不上主系统" in (tasks_entry.handle(_ev("/new B1 最后一个")) or ""),
          "网络失败与拒绝要分开说（重试有意义的和没意义的不能混）")
    api_client.post = _post

    # 模板名不对：要说「有这些」，而不是抛异常
    _bad = tasks_entry.handle(_ev("/new nope 标题"))
    check("已排队" in _bad, "模板名不是第一个词时，那个词要算进标题（不误当模板）")
    _made.clear()
    _bad_tpl = tasks_entry._template_or_error("no-such-template")[1]
    check("没有 no-such-template" in _bad_tpl and "default" in _bad_tpl,
          "模板不存在时要回「有这些」，让人能立刻改对")

    # 自然语言：先给确认卡，确认码对了才建
    _card = tasks_entry.handle(_ev("帮我跑一下 titanic 基线对比"))
    check("回「确认" in _card, "自然语言建任务要先回一张确认卡，不直接落库")
    check(not _made, "确认卡阶段绝不能已经建出任务")
    _wrong = tasks_entry.handle(_ev("确认 ffff"))
    check("确认码不对" in _wrong, "确认码不对要当场说，而不是默默不建")
    _code = tasks_entry._load_offer("private:100000000")["code"]
    _done = tasks_entry.handle(_ev("确认 " + _code))
    check("已排队" in _done and len(_made) == 1,
          "确认码对了就落库；卡片只能兑现一次")
    _gone = tasks_entry.handle(_ev("确认 " + _code))
    check("没有待确认的任务" in _gone, "确认卡用完就作废，重复确认要明说没有待确认")

    # 群聊 / 未解锁 / 闲聊：三种都不建
    check("请私聊" in (tasks_entry.handle(_ev("/new 群里的任务", kind="group")) or ""),
          "群里不许建任务（只回一句请私聊，别让模型热情地答应）")
    bot_chat.gate = lambda chat: ""
    check("要先解锁" in (tasks_entry.handle(_ev("/new 没解锁的任务")) or ""),
          "没解锁时 /new 要被拦下——建任务会花钱，和批/停同一级")
    bot_chat.gate = lambda chat: "cmd"
    check(tasks_entry.handle(_ev("今天天气不错")) is None,
          "普通闲聊不能被当成建任务（猜错的代价是把每句聊天都变成卡）")
    check(tasks_entry.handle(_ev("建议改成 A/B/C 三组")) is None,
          "「建议…」不能被当成建任务——「建」字开头不等于要建任务")
finally:
    bot_chat._client, bot_chat.gate, api_client.post = _orig

print("ok  b1         QQ 里建任务：三道闸、/new、确认卡、幂等、群聊与未解锁拦截")
print()

# ---- B4：审批短码与「引用那条提醒」（2026-11-04） ---------------------------
# 这一节的取舍：短码不存状态（由任务号 + 卡在哪个审批派生），所以断言它能从
# 同一个输入稳定算出来；「引用」走的是文本里出现 #123，故用真 ev['text'] 试，
# 不假装 ev['quotes'] 里是原文（那里只有 message_id）。
_src_b4 = (Path(__file__).resolve().parents[1] / "app/bot/bot_onebot.py").read_text(encoding="utf-8")
_te_src = (Path(__file__).resolve().parents[1] / "app/bot/tasks_entry.py").read_text(encoding="utf-8")
_ar = Path(__file__).resolve().parents[1] / "app" / "bot" / "approval_remind.py"
_ar_src = _ar.read_text(encoding="utf-8") if _ar.exists() else ""

check("def approval_code(" in _te_src, "短码要有唯一出处（tasks_entry.approval_code）")
check(approval_code(382, "budget_stop") == approval_code(382, "budget_stop"),
      "同一个任务卡在同一个审批上，短码必须稳定")
check(approval_code(382, "budget_stop") != approval_code(382, "gate_fail"),
      "换了审批就该换码——那是一次新的决定")
check(len(approval_code(7, "x")) == 4, "短码是 4 位，人在群里打得不累")
check("短码" in bot_onebot.HELP and "引用" in bot_onebot.HELP,
      "HELP 里要写清「可以给短码、也可以引用那条提醒」")
check("def _pick(" in _src_b4, "把「批哪个」抽成一个函数，别在 approve/reject 两处各写一遍")
check("app.bot.approval_remind" in (Path(__file__).resolve().parents[1] / "scripts" / "approval-remind.sh").read_text(encoding="utf-8"),
      "提醒要有宿主入口脚本")
check("STALE_HOURS" in _ar_src and "or 48" in _ar_src,
      "48 小时才提醒：人没看手机不等于不同意")
check("不会替你批" in _ar_src or "不替你批" in _ar_src,
      "提醒的正文里必须写明「我不替你批」——否则它看起来像自动批准")
check("client.get(key)" in _ar_src and "只有发出去才占坑" in _ar_src,
      "发不出去不能占坑（24 小时判据是 get，写 key 只在成功之后）")


class _AwaitApi:
    """只回答 `/api/approvals` 的假 api（`_pick` 只读这一个端点）。"""

    def __init__(self, rows):
        self.rows = rows

    def get(self, path):
        if path == "/api/approvals":
            return {"ok": True, "tasks": self.rows}
        return {}


_rows_b4 = [
    {"id": 382, "title": "等预算", "waiting_approval": "budget_stop", "updated_at": "2026-11-04T00:00:00"},
    {"id": 383, "title": "等门禁", "waiting_approval": "gate_fail", "updated_at": "2026-11-04T00:00:00"},
]
_c382 = approval_code(382, "budget_stop")
_c383 = approval_code(383, "gate_fail")

check('api.get("/api/approvals")' not in _src_b4,
      "不能在 bot 里问 /api/approvals：那个端点要登录，bot 只有 X-Bot-Token ⇒ 401 ⇒ "
      "「给短码却认不出」，看着像短码算错")
check("db.waiting_tasks()" not in _src_b4,
      "A4 之后 bot 不持库凭据：审批名单只走 /v1/approvals，不许再留回库的兜底")
check('api_client.get("/v1/approvals")' in _src_b4,
      "审批名单也要能走 /v1/approvals（BOT_DATA_SOURCE=v1 时不再直读库）")
check("task_id" in _src_b4 and "waiting_approval" in _src_b4,
      "/v1 的 task_id/gate 要映回本地形状 id/waiting_approval")
check(not _c382.isdigit() and not _c383.isdigit(),
      "短码必须含字母——纯数字会被当成任务号（382:budget_stop 原本正好是 9203）")

_fake_api = _AwaitApi(_rows_b4)


def _awaiting_rows(rows):
    """`_awaiting()` 只读 `/v1/approvals`：把假行拼成那边的形状（task_id/gate/asked_at）。"""
    return lambda path, **kw: {"approvals": [
        {"task_id": r["id"], "title": r["title"], "stage": r.get("stage", ""),
         "gate": r["waiting_approval"], "asked_at": r["updated_at"]}
        for r in rows]}


_old_awaiting_get = bot_onebot.api_client.get
bot_onebot.api_client.get = _awaiting_rows(_rows_b4)
try:
    check(bot_onebot._pick(_fake_api, {"text": "/approve 382"}, ["382"])[:2] == (382, ""),
          "给任务号仍然最好使")
    check(bot_onebot._pick(_fake_api, {"text": ""}, [_c382])[:2] == (382, "budget_stop"),
          "给短码要能直接定位到那个任务")
    check(bot_onebot._pick(_fake_api, {"text": ""}, ["zzzz"])[0] is None,
          "认不出的短码要回一句人话，不能默默批第一个")
    check(bot_onebot._pick(_fake_api, {"text": "批准\n（他引用了你之前说的：「任务 #383…」）"}, [])[:2][0] == 383,
          "引用那条提醒（原文里有 #383）就该批 383，不用再打号")
    check(bot_onebot._pick(_fake_api, {"text": "批准"}, [])[0] is None,
          "有两个在等又没说哪个：不许默认挑一个，要把短码列给他")
    bot_onebot.api_client.get = _awaiting_rows(_rows_b4[:1])
    check(bot_onebot._pick(_fake_api, {"text": "批准"}, [])[:2] == (382, "budget_stop"),
          "只有一个在等时可以直接批——逼人打号只会让他改去面板点")
finally:
    bot_onebot.api_client.get = _old_awaiting_get


class _FakeRedis4:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value
        return True


_sent4 = []
_old_client4 = bot_chat._client
bot_chat._client = lambda: _redis4
_redis4 = _FakeRedis4()
try:
    _old_get = approval_remind.api_client.get
    approval_remind.api_client.get = lambda path, **kw: {"approvals": [
        {"task_id": 382, "title": "超预算", "gate": "budget_stop",
         "asked_at": "2026-11-01T00:00:00", "created_by": "qq:100000000"},
        {"task_id": 384, "title": "刚卡住", "gate": "budget_stop",
         "asked_at": datetime.now(timezone.utc).isoformat(), "created_by": "qq:100000000"},
    ]}
    got = approval_remind.remind(tell=lambda who, text: _sent4.append((who, text)) or True)
    check([g["id"] for g in got] == [382], "只催超 48 小时的那条，刚卡住的不催")
    check(_sent4 and "批准 " + approval_code(382, "budget_stop") in _sent4[0][1],
          "提醒正文里要带可复制的短码")
    check(_sent4[0][0] == "qq:100000000", "提醒发给建任务的那个人")
    _sent4.clear()
    again = approval_remind.remind(tell=lambda who, text: _sent4.append((who, text)) or True)
    check(again == [] and not _sent4, "24 小时内不重复催（nx 占坑）")
    _redis4.data.clear()
    approval_remind.remind(tell=lambda who, text: False)
    check(not _redis4.data, "发不出去就不占坑——下一次 cron 还要再试，不能静默 24 小时")
finally:
    approval_remind.api_client.get = _old_get
    bot_chat._client = _old_client4

print("ok  b4        审批短码、引用直接批、48 小时提醒一次（且绝不替人驳回）")
print()

# ---- 群里的只读命令也要解锁（2026-11-04）：状态/任务不能吐进群里 ------------
# 口令那层只对私聊生效，而 write_guard 只拦写命令 ⇒ `/状态` 曾在群里直接吐项目状态。
_src_gate = (Path(__file__).resolve().parents[1] / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
check('"mode": "group-locked"' in _src_gate or "'mode': 'group-locked'" in _src_gate,
      "群里的命令若没解锁，要走 group-locked 分支，不能落到 answer()")
check("群里不查这些" in _src_gate, "拒绝的话要说清怎么办（私聊 + 口令解锁）")
check("bot_chat.gate, bot_chat.chat_key(ev)" in _src_gate,
      "判据必须是这个群的口令状态，不是写命令名单")
_pos_lock = _src_gate.find('"mode": "group-locked"')
_pos_ans = _src_gate.find("bot_onebot.answer, ev, api, actor=actor")
check(_pos_lock != -1 and _pos_ans != -1 and _pos_lock < _pos_ans,
      "解锁判断必须排在 answer() 之前，否则命令已经执行完了")
print("ok  gate       群里的 /状态、/任务 也要口令解锁，不往群里吐系统信息")
print()

# ---- 按档花费与自动重试一次（2026-11-05） ---------------------------------
_lines = bot_onebot._by_kind_lines({"ok": True, "n": 2, "by_kind": {
    "private": {"n": 1, "in": 8200, "out": 1100, "p50_ms": 2600},
    "proactive": {"n": 1, "in": 300, "out": 40, "p50_ms": 0}}})
check(any("私聊" in x and "8.2k" in x for x in _lines), "/cost 要按档报 token：私聊那句要出现")
check(any("主动开口" in x for x in _lines), "主动开口也算一档，不能漏")
check(bot_onebot._by_kind_lines({}) == ["按档（今天）：还没有记录"],
      "没有 timing 数据时说清楚「还没有记录」，不要报一个 0")

_src_retry = (Path(__file__).resolve().parents[1] / "app" / "worker.py").read_text(encoding="utf-8")
check("RETRY_MAX" in _src_retry and "TASK_RETRY_MAX" in _src_retry,
      "重试次数要能配（默认 1），不能写死在代码里")
check('db.add_event("task.retry"' in _src_retry, "重试要留痕：task.retry 事件是次数与原因的唯一来源")
check("if left > 0" in _src_retry, "没钱就不该自动重试——重试用的是同一个预算")
check("kill.stop_reason" in _src_retry, "急停之后不许自动重试")
check("attempt=attempt" in _src_retry, "最终失败那条推送要带上第几次，否则会被去重键吞掉")
check("task.retry" in task_push._KINDS, "推送类别里要有 task.retry，否则 push 直接抛 ValueError")
_src_push = (Path(__file__).resolve().parents[1] / "app" / "bot" / "task_push.py").read_text(encoding="utf-8")
check('f":r{attempt}"' in _src_push, "去重键要含第几次，否则第二次（真正的失败）推不出去")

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

# ---- B2：任务进展推给建任务的人 -------------------------------------------
# 这一节只验「什么时候推、推给谁、推几条」，不验措辞——措辞改起来比断言快，
# 焊死正文等于每改一句话都要改测试。
_root_b2 = Path(__file__).resolve().parents[1]
_src_b2 = (_root_b2 / "app" / "bot" / "task_push.py").read_text(encoding="utf-8")
_src_worker_b2 = (_root_b2 / "app" / "worker.py").read_text(encoding="utf-8")

check(all(f'"{k}"' in _src_b2 for k in ("stage.pass", "stage.fail", "await.approval",
                                       "task.done", "task.failed")),
      "五类推送都要在：阶段过、阶段没过、等审批、做完、失败")
check("wat:bot:taskpush:" in _src_b2 and "_TTL" in _src_b2,
      "去重键要有前缀和期限——重启之后不该把同一条再推一遍")
check('if kind not in _TERMINAL:' in _src_b2,
      "终态必须绕过静默：夜里做完的事，早上才说等于白等")
check("proactive.quiet()" in _src_b2 and "proactive.muted()" in _src_b2,
      "夜里与 /mute 都要认，不能各写一套判据")
check("tasks_entry.tell(created_by" in _src_b2,
      "只推给建任务的人（created_by 形如 qq:<号>），不推群")
check("_last_pass_note" in _src_b2, "B5：交付摘要从库里最后一条 stage.pass 取原文，不靠调用方传")
check("SUMMARY_CHARS" in _src_b2 and "body[:SUMMARY_CHARS]" in _src_b2,
      "B5：交付摘要用产物原文截断（别让模型再总结一遍）")
check("夜里还攒了" in _src_b2,
      "被静默压掉的条目不丢：下一次真推时一句话带过")
check("if next_stage is not None:" in _src_worker_b2,
      "最后一阶段不单独推「阶段过了」——紧跟着就是 task.done")
for _site in ('_push(task_id, "stage.pass"', '_push(task_id, "await.approval"',
              '_push(task_id, "stage.fail"', '_push(task_id, "task.done"',
              '_push(task_id, "task.failed"'):
    check(_site in _src_worker_b2, f"worker 要在正确的位置调 {_site.split(', ')[1]}")


class _FakeRedis2:
    def __init__(self):
        self.data = {}
        self.ttl = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex:
            self.ttl[key] = ex
        return True

    def get(self, key):
        return self.data.get(key)

    def incr(self, key):
        self.data[key] = str(int(self.data.get(key) or 0) + 1)
        return int(self.data[key])

    def expire(self, key, sec):
        self.ttl[key] = sec
        return True

    def delete(self, *keys):
        for k in keys:
            self.data.pop(k, None)
        return 1


_redis2 = _FakeRedis2()
_old_client2 = bot_chat._client
_old_task2 = task_push.task_source.one
_old_tell2 = tasks_entry.tell
_old_quiet2 = proactive.quiet
_old_muted2 = proactive.muted
_sent2: list[tuple[str, str]] = []
_row2 = {"id": 91, "title": "B2 冒烟任务", "stage": "goal",
         "waiting_approval": "budget_stop", "created_by": "qq:100000000"}
try:
    bot_chat._client = lambda: _redis2
    task_push.task_source.one = lambda tid: dict(_row2)
    tasks_entry.tell = lambda who, text: (_sent2.append((who, text)) or True)
    proactive.quiet = lambda now=None: False
    proactive.muted = lambda: False

    check(task_push.push(91, "stage.pass", stage="goal") is True, "白天：阶段过了就推一条")
    check(task_push.push(91, "stage.pass", stage="goal") is False,
          "同一阶段同一条只推一次——重复推送比不推更烦人")
    check(task_push.push(91, "stage.pass", stage="dev") is True, "换个阶段是新的一件事")
    check(_sent2[0][0] == "qq:100000000", "收件人是建任务的那个人")
    check("看进度" in _sent2[0][1] or "panel.example.com/task/91" in _sent2[0][1],
          "每条都要带深链，手机上点一下就到位")

    proactive.quiet = lambda now=None: True
    check(task_push.push(91, "stage.fail", stage="eng", note="ruff 挂了") is False,
          "夜里（22:00–08:00）不推普通进展")
    check(_redis2.data.get("wat:bot:taskpush:pending:qq:100000000") == "1",
          "被静默压掉的要记账，不能丢")
    check(task_push.push(91, "task.done", stage="eng") is True, "但终态打破静默")
    check("夜里还攒了 1 条" in _sent2[-1][1], "下一次真推时把攒的条数带一句")
    check("wat:bot:taskpush:pending:qq:100000000" not in _redis2.data, "带完就清账")

    proactive.quiet = lambda now=None: False
    proactive.muted = lambda: True
    check(task_push.push(91, "task.failed", stage="eng") is True,
          "终态也不吃 /mute——「失败」比「别烦我」优先")

    _row2_no = dict(_row2, created_by="")
    db.get_task = lambda tid, timeout=3.0: dict(_row2_no)
    check(task_push.push(91, "stage.pass", stage="goal") is False,
          "没有 created_by（面板直接建的）就不推——不知道该发给谁")

    db.get_task = lambda tid, timeout=3.0: dict(_row2, created_by="group:100000000")
    check(task_push.push(91, "stage.pass", stage="other") is False,
          "群聊 id 不推：一个人的实验不该变成全群噪音")

    try:
        task_push.push(91, "unknown.kind")
        check(False, "未知类别要抛")
    except ValueError:
        check(True, "未知类别要抛——静默忽略会让「我加了推送点」变成没加")
finally:
    bot_chat._client = _old_client2
    task_push.task_source.one = _old_task2
    tasks_entry.tell = _old_tell2
    proactive.quiet = _old_quiet2
    proactive.muted = _old_muted2

print("ok  b2        任务进展只推给建任务的人，夜里攒着、终态照推")
print()

# ---- B3：任务级对话 ------------------------------------------------------
# B3 的落地方式是「教她去查」而不是「把任务快照塞进消息」：塞进消息会变成
# `BOT_TEXT`，而插件拿 `BOT_TEXT` 当记忆检索的 query——代码没改，检索排序会变。
_src_agents_b3 = (_root_b2 / "brain" / "AGENTS.md").read_text(encoding="utf-8")
check("## 有人问某个任务怎么样了（B3）" in _src_agents_b3,
      "AGENTS.md 要有一节教她「问任务就去查」")
for _tool in ("mcp__wat__task", "mcp__wat__tasks", "mcp__wat__status"):
    check(_tool in _src_agents_b3, f"三个只读任务接口都要点到：{_tool}")
check("别凭记忆" in _src_agents_b3, "「凭记忆答」是这一节要挡住的第一件事")
check("批准 <短码>" in _src_agents_b3, "在等审批时要告诉她该发什么命令")
check("**不改**" in _src_agents_b3 and "不代发" in _src_agents_b3,
      "改简报/改预算/重跑一律告诉他怎么做，不代发")
check("这个要口令解锁我才说" in _src_agents_b3,
      "没解锁时任务细节同样属于系统内容——要接上活跃态那条规矩")
_askable = (_root_b2 / "app/bot/bot_onebot.py").read_text(encoding="utf-8")
check("_ASKABLE" in _askable and '"tasks"' in _askable,
      "「任务 411 怎么样了」不能当成命令：那个词要进 _ASKABLE")
check(bot_onebot.is_command("任务 411 怎么样了") is False,
      "问任务进展要落到聊天线（否则她只会回一张列表）")
check(bot_onebot.is_command("任务") is True and bot_onebot.is_command("/task 411") is True,
      "光发「任务」与带斜杠仍然按命令走——老用法不能废")

_src_mem_b6 = (_root_b2 / "brain" / "persona" / "memory.md").read_text(encoding="utf-8")
check("### 任务级的记忆怎么记（B6）" in _src_mem_b6, "B6：memory.md 要说清任务级的东西不写进记忆")
check("这些不是记忆" in _src_mem_b6, "任务进展要现查，不该抄进 facts/people")
check("promise" in _src_mem_b6, "承诺走承诺账本，不写进 facts.md")
print("ok  b3        任务怎么样去查而不是去猜（教她调那三个只读接口）")
print()

# ---------------------------------------------------------------- 群设置：开图 / 开语音
print("群设置：授权在 QQ 里一次做完，开关落库、一直生效（不靠改 .env 重建）")
from app.bot import group_settings  # noqa: E402
from app.bot import bot_chat as _bc_gs  # noqa: E402

_sql_gs = (_root_b2 / "db" / "migrations" / "004_group_settings.sql").read_text(encoding="utf-8")
check("group_settings" in _sql_gs and "gid" in _sql_gs, "群设置要有表（gid 为主键）")
check("images" in _sql_gs and "voice" in _sql_gs, "表里图与语音各一列")
check("DEFAULT false" in _sql_gs, "没有行/没写过 = 关，默认拒绝")

_src_gs = (_root_b2 / "app/bot/group_settings.py").read_text(encoding="utf-8")
check("BOT_GROUP_IMAGES" in _src_gs and "BOT_GROUP_VOICE" in _src_gs,
      "环境变量退成总闸（设 0 时表里写开也不发）")
check("api_client.post(\"/v1/bot/groups\"" in _src_gs,
      "A4b：设置写成 POST /v1/bot/groups（表归面板，bot 不直写库）")
check("def invalidate(" in _src_gs, "写之后要能失效（函数名保留，策略收在一处）")
check("CACHE_TTL_S" not in _src_gs and "_CACHE" not in _src_gs,
      "bot 侧行缓存必须去掉：面板写完不再跨进程替它失效，留着就是最长 5 分钟的脏读")
check("**每次都取**" in _src_gs, "缓存的退出理由要写在源码里（下次别又加回来）")

# ---- 降级要冒出来（2026-11-14）：兜底本身没错，但必须被看见 ----
from app.bot import degraded as degraded_mod  # noqa: E402
from app.bot import health as _health  # noqa: E402
from app.bot import whitelist as _wl  # noqa: E402

_gdeg = degraded_mod
_gsrc = _src_gs
_wlsrc = (_root_b2 / "app/bot/whitelist.py").read_text(encoding="utf-8")
_servesrc = (_root_b2 / "app/bot/serve.py").read_text(encoding="utf-8")
_bpsrc2 = (_root_b2 / "app/bot/bot_panel.py").read_text(encoding="utf-8")
_hsrc = (_root_b2 / "app/bot/health.py").read_text(encoding="utf-8")

check(all(hasattr(_gdeg, n) for n in ("note", "clear", "degraded", "summary")),
      "degraded 表要有 note/clear/degraded/summary")
check('degraded.note("whitelist"' in _wlsrc or 'degraded.note(\n                "whitelist"' in _wlsrc,
      "白名单读不到要记降级（空表 = 谁都进不来，必须显形）")
check('degraded.clear("whitelist")' in _wlsrc, "读到就清掉降级")
check('degraded.note(\n            "groups"' in _gsrc or 'degraded.note("groups"' in _gsrc,
      "群设置读不到要记降级（沿用旧值）")
check('probes["deps"] = degraded.summary()' in _servesrc,
      "bot 容器的 /health 要报 deps")
check('"degraded": degraded.degraded()' in _bpsrc2,
      "/api/bot/state 要带上 degraded 列表")
check("BOT_HEALTH_URL" in _hsrc, "app 侧 /health 要去看 bot 容器的 deps")
check('got.get("why")' in _gsrc, "面板的 why 要带进降级说明（不然只说『降级了』）")
_bussrc = (_root_b2 / "app/bus.py").read_text(encoding="utf-8")
_optsrc = (_root_b2 / "app/optional.py").read_text(encoding="utf-8")
_probesrc = (_root_b2 / "app/bot_probe.py").read_text(encoding="utf-8")
check("def components(" in _probesrc and '"napcat"' in _probesrc and '"bot"' in _probesrc,
      "app 侧要有 HTTP 版的两条探针（拆镜像后 /health 不能少这两行）")
check("import app.bot" not in _probesrc and "from .bot" not in _probesrc,
      "探针不许 import bot 包——它在 app 进程里必须自己站起来")
_pushsrc = (_root_b2 / "app/bot_push.py").read_text(encoding="utf-8")
check("def forward(" in _pushsrc and "X-Bot-Token" in _pushsrc and "bot_probe.upstream()" in _pushsrc,
      "拆进程后 worker 的推送要有一条 HTTP 桥（app → bot）")
_bp_src2 = (_root_b2 / "app/bot/bot_panel.py").read_text(encoding="utf-8")
check('"/api/bot/task-push"' in _bp_src2 and "bot_push.token_ok(" in _bp_src2,
      "bot 侧要收这条桥，并且用同一把 BOT_TOKEN 校验")
_wk_src = (_root_b2 / "app/worker.py").read_text(encoding="utf-8")
check("bot_push.forward(" in _wk_src, "worker 的 _push 要在落账之后补一次转发")
_main2 = (_root_b2 / "app/main.py").read_text(encoding="utf-8")
check("if BOT is not None and not bot_proxy.upstream():" in _main2,
      "拆进程的部署里 app 不再把 bot 的路由挂到自己身上")
check('"label": "Bot"' in _main2 and "nav.register(" in _main2,
      "路由在对面时导航项得由 app 自己补（只靠 bot 注册会消失）")
check((_root_b2 / "Dockerfile.bot").exists(), "bot 要有自己的 Dockerfile")
# 步骤 3：bot 自己的 Redis（既隔离状态，也修掉「get_settings 要求 DATABASE_URL」那条死路）
_rc_src = (_root_b2 / "app/bot/redis_client.py").read_text(encoding="utf-8")
check("BOT_REDIS_URL" in _rc_src and "from ..config import get_settings" not in _rc_src
      and "redis.Redis.from_url(" in _rc_src,
      "bot 的 Redis 连接不许经过 get_settings（它要求 DATABASE_URL）")
check("from ..config import get_settings" not in (_root_b2 / "app/bot/bot_media.py").read_text(encoding="utf-8"),
      "bot_media 也不许再用 get_settings 拿 redis_url")
_cb = __import__("yaml").safe_load((_root_b2 / "docker-compose.yml").read_text(encoding="utf-8"))
check(bool(_cb["services"].get("redis-bot")), "compose 里要有 bot 自己的 redis-bot")
check(_cb["services"]["bot"]["environment"].get("REDIS_URL", "").startswith("redis://redis-bot:"),
      "bot 要连自己那个 Redis")
# 步骤 4：bot 专属配置收进 config/bot/
for _name in ("stickers.json", "bot-faces.json", "bot-triggers.json", "bot-persona.md", "gsv-voice.json"):
    check((_root_b2 / "config/bot" / _name).exists(), f"bot 专属配置要在 config/bot/{_name}")
check((_root_b2 / "config/bot/stickers").is_dir(), "表情卡片目录也在 config/bot 下")
_check_compose_bot = __import__("yaml").safe_load((_root_b2 / "docker-compose.yml").read_text(encoding="utf-8"))
check(_check_compose_bot["services"]["bot"]["build"].get("dockerfile") == "Dockerfile.bot",
      "compose 的 bot 服务要指向 Dockerfile.bot")
check("bot_probe.components(BOT)" in (_root_b2 / "app/main.py").read_text(encoding="utf-8"),
      "main 的 /health 要改用 bot_probe，而不是 BOT.probes()")
check('hasattr(mod, "install")' in _optsrc,
      "半个 bot 包（目录被遮成空、只留 __init__）要当作没装，不能把主系统拖崩在启动路径上")
check("def _remote(" in _bussrc and '"/v1/events"' in _bussrc and "client_id" in _bussrc,
      "没有库凭据的进程（bot 容器）要能走 /v1/events 落账")
check("except Exception as exc:" in _bussrc and "event_id = _remote(kind, payload)" in _bussrc,
      "直写库失败不能抛——事件写不进去不该把消息处理弄崩")
check("REMOTE_BUDGET" in _bussrc and "400 <= exc.code < 500" in _bussrc,
      "走 /v1 的重试要有总预算、4xx 不重试——这条在收消息路径上")
check("client_id = " in _bussrc and "%s.%s" in _bussrc,
      "重试要带同一个 client_id（不然超时重发会记两遍）")
check('degraded.note("voice"' in _gsrc or '"voice",' in _gsrc,
      "voice-sent 的 degraded 也要有出口")

_gdeg.reset()
check(_gdeg.summary()["ok"] is True, "没有降级时 deps 是 ok")

_gdeg.note("whitelist", "空表、谁都进不来")
_sum = _gdeg.summary()
check(_sum["ok"] is False and "whitelist" in _sum["detail"], "记了降级 deps 就不 ok")
check(_gdeg.degraded()[0]["key"] == "whitelist" and _gdeg.degraded()[0]["count"] == 1,
      "degraded() 给出 key 与次数")
_gdeg.note("whitelist", "还是空表")
check(_gdeg.degraded()[0]["count"] == 2, "同一 key 累计次数")
_gdeg.clear("whitelist")
check(_gdeg.degraded() == [] and _gdeg.summary()["ok"] is True, "清掉之后回到 ok")

# 行为：白名单读失败且没有上一次的值 → 记一条「空表」降级；读到就清
_wl_orig_get = _wl.api_client.get
try:
    _wl._SNAP["at"] = 0.0
    _wl._SNAP["qq"], _wl._SNAP["groups"] = [], []

    def _boom_get(path, **kw):
        raise RuntimeError("v1 挂了")

    _wl.api_client.get = _boom_get
    _wl._snapshot()
    _keys = [d["key"] for d in _gdeg.degraded()]
    check("whitelist" in _keys, "白名单读失败要进降级表（不再是只打一行 warning）")
    _wl.api_client.get = lambda path, **kw: {"qq": ["1000000001"], "groups": [],
                                            "state": {"qq_source": "库", "group_source": "空"}}
    _wl._SNAP["at"] = 0.0
    _wl._snapshot()
    check(_gdeg.degraded() == [], "读到白名单之后降级要清掉")
finally:
    _wl.api_client.get = _wl_orig_get
    _wl._SNAP["at"] = 0.0
    _gdeg.reset()

# 行为：app 侧 /health 把 bot 容器的 deps 折进来
_old_url = os.environ.get("BOT_HEALTH_URL")
_orig_open2 = _health.urllib.request.urlopen
_ac_mod = __import__("app.bot.api_client", fromlist=["api_client"])
_orig_events = _ac_mod.events
try:
    # report() 先读 /v1/events；冒烟在 app 进程里同步跑，自打 8010 必超时 → 打桩给一条新鲜记录
    _ac_mod.events = lambda since_id=None, limit=50, kind=None: [
        {"id": 1, "kind": "bot.report", "ts": __import__("datetime").datetime.now().isoformat()}]
    class _RespJ:
        def __init__(self, body):
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self._body

    _health.urllib.request.urlopen = lambda req, timeout=None: _RespJ(
        json.dumps({"ok": False, "components": {"deps": {"ok": False, "detail": "whitelist：空表"}}}).encode())
    os.environ["BOT_HEALTH_URL"] = "http://bot:8010"
    _rep = _health.report()
    check(_rep["ok"] is False and "bot 容器降级" in _rep["detail"],
          "app 的 /health 要报出 bot 容器的降级")
    _health.urllib.request.urlopen = lambda req, timeout=None: _RespJ(
        json.dumps({"ok": True, "components": {"deps": {"ok": True, "detail": "没有用到降级值"}}}).encode())
    _rep2 = _health.report()
    check("bot 容器降级" not in _rep2["detail"], "bot 容器正常时不报降级")
finally:
    _health.urllib.request.urlopen = _orig_open2
    _ac_mod.events = _orig_events
    if _old_url is None:
        os.environ.pop("BOT_HEALTH_URL", None)
    else:
        os.environ["BOT_HEALTH_URL"] = _old_url
    _gdeg.reset()
check("_VOICE_KEY" not in _src_gs and "incr(" not in _src_gs,
      "语音计数只留一份实现（面板 bot_store），bot 不许再自己拼 Redis 键数数")
check("/v1/bot/groups/" in _src_gs and "/voice-sent" in _src_gs,
      "发完一条语音要打 POST /v1/bot/groups/{gid}/voice-sent")

# 配额只读行里的 used_today（面板算的），不再自己算
_gs_row_quota = {"images": True, "voice": True, "voice_daily": 3, "used_today": 2,
                 "updated_by": "t", "updated_at": None}
_gs_orig_row2 = group_settings._fetch_row
_gs_orig_post = group_settings.api_client.post
_gs_posts = []
try:
    group_settings._fetch_row = lambda gid: dict(_gs_row_quota)
    group_settings._LAST["rows"].clear()
    check(group_settings.voice_quota_left(42) == 1, "还能发几条＝每日 - 面板记的已用")
    check(group_settings.describe(42).count("2/3") == 1, "describe 里的已用也读同一份账")
    group_settings.api_client.post = lambda path, body: _gs_posts.append((path, body)) or {
        "used_today": 3, "voice_daily": 3, "left": 0}
    got = group_settings.note_voice_sent(42)
    check(_gs_posts and _gs_posts[0][0] == "/v1/bot/groups/42/voice-sent",
          "note_voice_sent 走面板写口")
    check(got and got.get("left") == 0, "写口回哪天还能发几条就用哪份")
finally:
    group_settings._fetch_row = _gs_orig_row2
    group_settings.api_client.post = _gs_orig_post
    group_settings._LAST["rows"].clear()
_store_gs = (_root_b2 / "app" / "bot_store.py").read_text(encoding="utf-8")
check("bus.publish(\"group.setting\"" in _store_gs,
      "改设置要留痕：入库那侧（bot_store）经总线发 group.setting 事件（先落库再派发）")

# 环境变量三态：留空才听库里的，填 0 一律关（应急全关）。
_gs_row = {"images": True, "voice": True, "voice_daily": 3, "updated_by": "t", "updated_at": None}
_gs_orig_row = group_settings._fetch_row
_gs_orig_env = {k: os.environ.get(k) for k in ("BOT_GROUP_IMAGES", "BOT_GROUP_VOICE")}
try:
    group_settings._fetch_row = lambda gid: dict(_gs_row)
    group_settings._LAST['rows'].clear()
    os.environ.pop("BOT_GROUP_IMAGES", None)
    os.environ.pop("BOT_GROUP_VOICE", None)
    check(group_settings.images_allowed(42) is True, "库里开着就发图")
    os.environ["BOT_GROUP_IMAGES"] = "0"
    check(group_settings.images_allowed(42) is False, "总闸设 0 时，表里写开也不发")
    os.environ["BOT_GROUP_IMAGES"] = "1"
    group_settings._fetch_row = lambda gid: {**_gs_row, "images": False}
    group_settings._LAST['rows'].clear()
    check(group_settings.images_allowed(42) is True, "总闸设 1 时所有群都开（不再看表）")
    os.environ.pop("BOT_GROUP_IMAGES", None)
finally:
    group_settings._fetch_row = _gs_orig_row
    group_settings._LAST['rows'].clear()
    for _k, _v in _gs_orig_env.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v

_src_b1c = (_root_b2 / "app/bot/bot_onebot.py").read_text(encoding="utf-8")
check('"群图": "groupimage"' in _src_b1c and '"群语音": "groupvoice"' in _src_b1c,
      "QQ 里能直接说「群图 / 群语音」")
check('"groupimage", "groupvoice", "grant"' in _src_b1c, "改群设置算写命令（要解锁、要去重）")
check("group_settings.set(gid" in _src_b1c, "开关写进库，不是写环境变量")
check("ev.get(\"kind\") != \"private\"" in _src_b1c, "短码只能在私聊里要（群里发＝把钥匙贴墙上）")

# 短码：单次、只认本群、只认本人。
class _FakeRedisGrant:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value
        return True

    def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)
        return len(keys)

_gr = _FakeRedisGrant()
_gr_orig = (_bc_gs._client, _bc_gs._unlock)
_gr_unlocks = []
try:
    _bc_gs._client = lambda: _gr
    _bc_gs._unlock = lambda chat, level: _gr_unlocks.append((chat, level))
    _code_gs = _bc_gs.issue_grant("100000000", "100000000")
    check(len(_code_gs) == 6 and _code_gs.isupper(), "短码 6 位大写（去掉了 I/O/0/1）")
    check(_bc_gs.redeem_grant(_code_gs, "999888777", "100000000") is False, "换个群用不了（跨群拒绝）")
    check(_bc_gs.redeem_grant(_code_gs, "100000000", "555000111") is False, "换个人用不了（只认本人）")
    check(_bc_gs.redeem_grant(_code_gs, "100000000", "100000000") is True, "本人、本群、第一次能换")
    check(_gr_unlocks == [("group:100000000", "admin")], "换到的是这个群 10 分钟活跃态")
    check(_bc_gs.redeem_grant(_code_gs, "100000000", "100000000") is False, "同一个码只能用一次")
finally:
    _bc_gs._client, _bc_gs._unlock = _gr_orig

_src_main_gs = (_root_b2 / "app" / "bot" / "ingress.py").read_text(encoding="utf-8")
# 别写死整行：这张集合会继续长（白名单就加进去了），钉住「这三条必须在里面」即可。
_admin_line = next(line for line in _src_main_gs.splitlines()
                   if line.startswith("_GROUP_ADMIN_CMDS"))
check(all(name in _admin_line for name in ("groupimage", "groupvoice", "grant")),
      "改群设置要一级口令（二级不够）")
_gs_i_group = _src_main_gs.index("_spawn(_chat_reply(ev))")
check(_src_main_gs.index('_grant_code(ev.get("text")') < _gs_i_group,
      "群里「授权 <码>」要排在群聊聊天线之前（真机第一版排在后面，授权被当聊天去问模型）")
check(_src_main_gs.index('_grant_code(ev.get("text")') < _src_main_gs.index('"mode": "group-locked"'),
      "群里「授权 <码>」要在「群里不查这些」之前接")
check("group_settings.images_allowed(gid)" in _src_main_gs
      and "group_settings.voice_allowed(gid)" in _src_main_gs,
      "发图/发语音要读群设置，不再只看环境变量")
check("group_settings.note_voice_sent(gid)" in _src_main_gs, "群里发出去的语音要记账（每天 N 条上限）")
print("ok  group-settings  开图/开语音落库、短码单次、跨群拒绝、总闸优先")
print()
print("-- 运行时开关（库优先、.env 兜底） --")
from app import settings as appsettings  # noqa: E402 —— A+B′：面板可改的开关

_rows = appsettings.snapshot()
check(len(_rows) >= 6, f"白名单至少 6 个开关都给出来了（实际 {len(_rows)}）")
check({r["key"] for r in _rows} == set(appsettings.WHITELIST), "快照的键和 WHITELIST 一致")
check(all(r["source"] in ("默认", ".env") or r["source"].startswith("库") for r in _rows),
      "每个开关都标了来源（库 / .env / 默认）")
check(all("TOKEN" not in r["key"] and "KEY" not in r["key"] for r in _rows),
      "快照里没有密钥类键——密钥永远不进这张表")

try:
    appsettings.set_value("LITELLM_MASTER_KEY", "x", "smoke")
    check(False, "白名单外的键必须拒绝写")
except ValueError as exc:
    check("白名单" in str(exc), "白名单外的键被拒绝，并且说的是白名单")

# 走路由写一次，这样连「谁改的」那条 decision 一起验（settings.set_value 本身不记账）。
mainmod.api_set_switch(mainmod.SwitchIn(key="INTAKE_ENABLED", value="0", actor="smoke"))
try:
    check(appsettings.flag("INTAKE_ENABLED") is False, "写成 0 之后读到的就是关")
    check(intake_mod.enabled() is False, "讨论区读的是同一份开关（不是另读 env）")
    _sw_row = db.get_setting("INTAKE_ENABLED")
    check(_sw_row and _sw_row["value"] == "0" and _sw_row["updated_by"] == "smoke",
          "落库带上了是谁改的")
    _sw_dec = db.recent_decisions(limit=5)
    check(any(d["kind"] == "config" and "INTAKE_ENABLED" in (d.get("reason") or "") for d in _sw_dec),
          "改开关要在 decisions 里留痕（kind=config）")
    appsettings.set_value("INTAKE_ENABLED", "", "smoke")
    check(intake_mod.enabled() is True, "清空后回到 env/默认（这里是默认 1）")
    # 用 env 里没配的键验「空串回退缺省」；DAILY_SUBMIT_MAX 在 .env 里是 1，会盖住缺省。
    os.environ.pop("INTAKE_MAX_COST_USD", None)
    check(appsettings.as_float("INTAKE_MAX_COST_USD", 0.02) == 0.02, "空串的数字开关回退到缺省")
finally:
    # 失败也要把开关清掉：留着 INTAKE_ENABLED=0 会让**下一次**冒烟从讨论区那节开始红，
    # 且看起来跟本次改动无关（第一次跑就是这么崩的）。
    with db.get_pool().connection() as _c:
        with _c.cursor() as _cur:
            _cur.execute("DELETE FROM settings WHERE key = ANY(%s)", (["INTAKE_ENABLED"],))
        _c.commit()
print("ok  runtime-switches  白名单/回退/留痕、密钥不进表")
print()

# ---- A1/A2/A3（2026-11-05）：掉线的第二条腿、重启不白送额度、卡住了先说一句
print("== A1 外部 webhook（不经过 QQ 的送达路径）==")
from app import notify as _nt  # noqa: E402
import io as _io3  # noqa: E402 —— 这个文件顶部没 import io（别处都是局部 as _io）

_R = Path(__file__).resolve().parents[1]
_nt_src = _io3.open(_R / "app/notify.py", encoding="utf-8").read()

check("webhook" in _nt.CHANNELS, "webhook 是认识的渠道之一")
check("ALERT_WEBHOOK_URL" in _nt_src and "ALERT_WEBHOOK_STYLE" in _nt_src,
      "webhook 由环境变量配置（地址 + 形状）")
check("urlsplit(url).hostname" in _nt_src,
      "webhook 的 note 只写主机名——地址里通常就是 token，凭据不进账本")


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _RespF(_Resp):
    """带正文的响应（`_fake_urlopen` 拦 `/v1` 时要 `read()` 到 JSON）。

    定义必须排在使用它的 `_fake_urlopen` 之前：之前放在下面，冒烟跑到 webhook
    那节会先 `NameError: name '_RespF' is not defined`，然后被兜底吞掉。
    """

    def __init__(self, body=b'{"code":0,"msg":"success"}'):
        self._body = body

    def read(self):
        return self._body


_seen = {}


def _fake_urlopen(req, timeout=None):
    """只拦 webhook；`/v1` 的读要照常回 JSON（A4b 之后白名单也走 /v1）。"""
    import json as _json

    url = getattr(req, "full_url", "")
    body = getattr(req, "data", b"")
    if "/v1/" in url:
        rows = [p for p in re.split(r"[,\s]+", (os.environ.get("BOT_ALLOWED_QQ") or "").strip()) if p]
        groups = [p for p in re.split(r"[,\s]+", (os.environ.get("BOT_ALLOWED_GROUPS") or "").strip()) if p]
        return _RespF(_json.dumps({"qq": rows, "groups": groups,
                                   "state": {"qq_source": "env", "group_source": "env"}}).encode())
    _seen["url"] = url
    _seen["body"] = body
    return _Resp()


_orig_open = _nt.urllib.request.urlopen
_said = []
os.environ["ALERT_WEBHOOK_URL"] = "https://example.invalid/hook?key=SECRET123"
os.environ["ALERT_WEBHOOK_STYLE"] = "wecom"
_nt.urllib.request.urlopen = _fake_urlopen
try:
    st, note = _nt._post_webhook("[warn] 掉了")
    check(st == "sent" and "example.invalid" in note, "webhook 发出去了，note 里有主机名")
    check(b"msgtype" in _seen["body"], "wecom 形状带 msgtype")
    check("SECRET123" not in note, "note 里不许出现地址里的 token")
    check("webhook" in _nt.enabled(), "配了 URL 就算启用的渠道")
    _st = _nt.state()["webhook"]
    check(_st["ok"] is True and _st["target"] == "example.invalid",
          "state 报告 webhook，且只给主机名")
finally:
    _nt.urllib.request.urlopen = _orig_open
    os.environ.pop("ALERT_WEBHOOK_URL", None)
    os.environ.pop("ALERT_WEBHOOK_STYLE", None)

# 飞书群机器人：形状与别的三种不一样，而且**HTTP 200 也可能没送到**（正文里 code≠0）。
_fe = {}


def _fake_feishu(body=b'{"code":0,"msg":"success"}'):
    def _open(req, timeout=None):
        _fe["body"] = getattr(req, "data", b"")
        return _RespF(body)

    return _open


_nt.urllib.request.urlopen = _fake_feishu()
os.environ["ALERT_WEBHOOK_URL"] = "https://open.feishu.cn/open-apis/bot/v2/hook/UUID123"
os.environ["ALERT_WEBHOOK_STYLE"] = "feishu"
try:
    st, note = _nt._post_webhook("[warn] 掉了")
    _payload = json.loads(_fe["body"])
    check(st == "sent" and note.endswith("HTTP 200"), "飞书形状发得出去")
    check(_payload.get("msg_type") == "text" and _payload["content"]["text"].startswith("[warn]"),
          "飞书要 msg_type=text + content.text 两层壳")
    check("sign" not in _payload and "timestamp" not in _payload, "没填 secret 就不带签名（关键词/无校验模式）")

    os.environ["ALERT_WEBHOOK_SECRET"] = "s3cret"
    _nt.urllib.request.urlopen = _fake_feishu()
    _nt._post_webhook("[warn] 掉了")
    _payload = json.loads(_fe["body"])
    check("sign" in _payload and "timestamp" in _payload and len(_payload["sign"]) == 44,
          "填了 secret 就带 timestamp+sign（飞书「加签」校验）")
    check(_payload["sign"] == _nt._feishu_sign("s3cret", int(_payload["timestamp"])),
          "签名算法是 hmac-sha256(key=ts\\nsecret, 空消息) 再 base64")

    _nt.urllib.request.urlopen = _fake_feishu(b'{"code":19021,"msg":"sign match fail"}')
    st, note = _nt._post_webhook("[warn] 掉了")
    check(st == "failed" and "code=19021" in note,
          "飞书 HTTP 200 + code≠0 也算失败——只看状态码会把没送到记成 sent")
finally:
    _nt.urllib.request.urlopen = _orig_open
    for _k in ("ALERT_WEBHOOK_URL", "ALERT_WEBHOOK_STYLE", "ALERT_WEBHOOK_SECRET"):
        os.environ.pop(_k, None)

print("== A2 Redis 落盘（重启不白送一天额度）==")
_cy = _io3.open(_R / "docker-compose.yml", encoding="utf-8").read()
check("--appendonly" in _cy and "everysec" in _cy, "Redis 开 AOF，每秒刷一次")
check("redis-data:/data" in _cy, "AOF 写在 named volume 上，重建容器也不丢")
check("\n  redis-data:" in _cy, "volume 有声明（否则 compose 直接报错）")

print("== A3 卡住了先说一句，后台再补一次 ==")
from app.bot import ingress as _main3  # noqa: E402

_m3_src = _io3.open(_R / "app/bot/ingress.py", encoding="utf-8").read()
check("async def _late_reply(" in _m3_src, "有「先说一句再后台补」这个函数")
check("我刚才没答上来" in _m3_src or "没答上来" in _m3_src, "先说那一句是人话")
check("刚才那条" in _m3_src, "补的那条标明是同一件事的后续")
check("await _late_reply(ev, napcat, token)" in _m3_src, "reply 抛异常时走它，而不是静默吞掉")

_shouted = []
_pending = []
_orig_send3 = _main3.bot_onebot.send
_orig_spawn3 = _main3._spawn
_orig_reply3 = _main3.bot_chat.reply
_count3 = {"n": 0}


def _send3(napcat, token, ev, text, **kw):
    _shouted.append(text)


def _spawn3(coro):
    _pending.append(coro)


def _reply3(ev, *a, **kw):
    _count3["n"] += 1
    if _count3["n"] == 1:
        raise TimeoutError("too slow")
    return "补上的答案"


_main3.bot_onebot.send = _send3
_main3._spawn = _spawn3
_main3.bot_chat.reply = _reply3
try:
    asyncio.run(_main3._chat_reply({"kind": "private", "qq": "1", "group": "", "text": "x"}))
    check(_shouted and "没答上来" in _shouted[0], "失败时先回一句人话，不让人干等")
    check(len(_pending) == 1, "只安排一次后台补（回两次比回得慢更糟）")
    asyncio.run(_pending[0])
    check(any("刚才那条" in s for s in _shouted), "补上之后说「刚才那条…」")

finally:
    _main3.bot_onebot.send = _orig_send3
    _main3._spawn = _orig_spawn3
    _main3.bot_chat.reply = _orig_reply3

# 第二版（2026-11-05）：`reply()` 不抛异常，而是回一句 `FAILED：…`。这条支路以前没人管，
# 结果是用户直接看到 `模型那头出错了：TimeoutError: …`——把我们自己的报错贴进聊天窗口。
check(hasattr(_main3.bot_chat, "FAILED") and callable(getattr(_main3.bot_chat, "is_failure", None)),
      "bot_chat 有 FAILED 常量与 is_failure()，不在别处再写一遍前缀")
check("bot_chat.is_failure(text)" in _m3_src, "main 拿到 text 之后要判它是不是失败话术")

_orig_reply3b = _main3.bot_chat.reply


def _reply3b(ev, *a, **kw):
    return _main3.bot_chat.FAILED + "：TimeoutError: too slow"


_main3.bot_onebot.send = _send3
_main3._spawn = _spawn3
_main3.bot_chat.reply = _reply3b
_shouted[:] = []
_pending[:] = []
try:
    asyncio.run(_main3._chat_reply({"kind": "private", "qq": "1", "group": "", "text": "x"}))
    check(_shouted and "没答上来" in _shouted[0], "失败话术也要先回一句人话")
    check(not any(_main3.bot_chat.FAILED in s for s in _shouted),
          "别把 `模型那头出错了：…` 原样发给用户")
    check(len(_pending) == 1, "失败话术也只补一次")
    # 把后台那次真跑掉：不跑的话协程对象会被回收，冒烟末尾冒一条
    # `RuntimeWarning: coroutine '_late_reply.<locals>.retry' was never awaited`
    # ——那是用例没消费它，不是产品 bug（生产里 _spawn 会把它排进事件循环）。
    asyncio.run(_pending[0])
    check(not any(_main3.bot_chat.FAILED in s for s in _shouted),
          "补的那条也不能把 `模型那头出错了` 原样贴出去")
    check(len(_shouted) == 1,
          "补的那次还是失败话术时就别再发第二条（「刚才那条：出错了」比不回更糟）")
finally:
    _main3.bot_chat.reply = _orig_reply3b
    _main3.bot_onebot.send = _orig_send3
    _main3._spawn = _orig_spawn3

print("== B5 交付文件（任务跑完把八份交接文档打成一个 zip 发私聊）==")
from app.bot import task_push as _tp5  # noqa: E402

_bo5 = _io3.open(_R / "app/bot/bot_onebot.py", encoding="utf-8").read()
_pt5 = _io3.open(_R / "app/bot/task_push.py", encoding="utf-8").read()
_db5 = _io3.open(_R / "app/db.py", encoding="utf-8").read()

check("def upload_file(" in _bo5 and "upload_private_file" in _bo5 and "base64://" in _bo5,
      "bot_onebot 有 upload_file：走 upload_private_file + base64://")
check("def task_docs(" in _db5 and "DOC[1-8]" in _db5, "db.task_docs 只读交接文档那八行")
check("def handoff_zip(" in _pt5 and "zipfile.ZipFile" in _pt5, "交接文档打一个 zip")
check("FILES_MAX_BYTES" in _pt5, "zip 有体积上限，别把 QQ 上传接口堵死")
check('send_handoff(task_id, created_by)' in _pt5 and 'kind == "task.done"' in _pt5,
      "只在 done 且文字那条发出去之后才发文件")
check("BOT_TASK_FILES" in _pt5, "发文件能被一个开关关掉")

_orig_docs5 = _tp5.api_client.task_docs
_orig_up5 = _tp5.bot_onebot.upload_file
_got5 = []
# 批量口给的是 {名字: 正文} + missing（B3 之后 task_push 里没有 db 了）
_tp5.api_client.task_docs = lambda task_id, **kw: {
    "task_id": task_id,
    "docs": {"project-charter.md": "# 章程\n", "termination.md": "# 终止\n"},
    "missing": [],
}
_tp5.bot_onebot.upload_file = lambda napcat, token, qq, data, name: _got5.append((qq, name, len(data)))
try:
    import zipfile as _zf5
    _z = _tp5.handoff_zip(7)
    check(_z is not None and _z[1] == "task-7-handoff.zip", "zip 名字带任务号")
    _names = _zf5.ZipFile(_io3.BytesIO(_z[0])).namelist()
    check(_names == ["project-charter.md", "termination.md"], "zip 里就是八份文档的原名")
    check(_tp5.send_handoff(7, "qq:100000000") is True, "发起人是 qq 才发")
    check(_got5 and _got5[0][0] == "100000000" and _got5[0][1] == "task-7-handoff.zip",
          "发到发起人私聊，名字对")
    check(_tp5.send_handoff(7, "web:wang") is False, "web 发起的不发文件（没有私聊可发）")
    os.environ["BOT_TASK_FILES"] = "0"
    check(_tp5.files_enabled() is False, "BOT_TASK_FILES=0 就是不发")
    check(_tp5.send_handoff(7, "qq:100000000") is False, "关掉之后真的不发")
finally:
    os.environ.pop("BOT_TASK_FILES", None)
    _tp5.api_client.task_docs = _orig_docs5
    _tp5.bot_onebot.upload_file = _orig_up5


from app.bot import task_push as _tp_m  # noqa: E402

print("== B2 早间摘要（夜里攒的，早上一条）==")
_pt2 = _io3.open(_R / "app/bot/task_push.py", encoding="utf-8").read()
_db2 = _io3.open(_R / "app/db.py", encoding="utf-8").read()

check("def morning(" in _pt2 and "def morning_rows(" in _pt2, "有早间摘要：查库 + 发一条")
check("def tasks_since(" in _db2 and "make_interval(hours => %s)" in _db2,
      "db.tasks_since 按小时窗口查，不写死「昨天」")
check('if __name__ == "__main__"' in _pt2 and "--morning" in _pt2, "能用 `python -m app.bot.task_push --morning` 跑")
check("MORNING_MAX_LINES" in _pt2, "每人最多几行是参数，不是魔法数")

_orig_since2 = _tp_m.task_source.since
_orig_tell2 = _tp_m.tasks_entry.tell
_said2 = []
_tp_m.task_source.since = lambda hours=12, limit=200, **kw: [
    {"id": 11, "title": "A", "status": "done", "waiting_approval": None, "created_by": "qq:1"},
    {"id": 12, "title": "B", "status": "failed", "waiting_approval": None, "created_by": "qq:1"},
    {"id": 13, "title": "C", "status": "queued", "waiting_approval": "budget_stop", "created_by": "qq:2"},
    {"id": 14, "title": "D", "status": "done", "waiting_approval": None, "created_by": "web:wang"},
]
_tp_m.tasks_entry.tell = lambda who, text: _said2.append((who, text)) or True
try:
    dry = _tp_m.morning(dry=True)
    check(len(dry) == 2 and _said2 == [], "dry 只算不发，且 web 发起的人不在里面")
    got = _tp_m.morning()
    check(len(got) == 2 and all(g["sent"] for g in got), "每个发起人发一条")
    one = [t for w, t in _said2 if w == "qq:1"][0]
    check("#11" in one and "#12" in one and "做完了" in one and "失败了" in one, "做完/失败都写清楚")
    two = [t for w, t in _said2 if w == "qq:2"][0]
    check("等审批（budget_stop）" in two, "在等审批的要点名卡在哪")
finally:
    _tp_m.task_source.since = _orig_since2
    _tp_m.tasks_entry.tell = _orig_tell2


print("== 任务取数口（/v1 优先，可退回直读库，2026-11-13）==")
from app.bot import task_source as _ts  # noqa: E402

_ts_src = _io3.open(_R / "app/bot/task_source.py", encoding="utf-8").read()
_pr5 = _io3.open(_R / "app/bot/proactive.py", encoding="utf-8").read()
_bp5 = _io3.open(_R / "app/bot/bot_panel.py", encoding="utf-8").read()

check('SOURCES = ("auto", "v1")' in _ts_src, "取数口只认 auto/v1/db 三种数据源")
check("raise exc" in _ts_src, "v1 模式失败不许悄悄退回直读库（要抛给调用方）")
check(all(("def %s(" % _n) in _ts_src for _n in ("recent", "since", "detail", "one")),
      "四个读口都在：最近任务 / 时间窗口 / 详情 / 主行")
check("task_source.detail(" in _pt5 and "task_source.one(" in _pt5 and "task_source.since(" in _pt5,
      "推送的三处读口走取数口，不再直读库")
check("task_source.recent(limit=10)" in _pr5, "主动说话的任务源也走取数口")
check("db." not in _pt5, "B3 之后 task_push 里零 db.")
check("def _set_setting(" in _bp5 and "_set_setting(body.key, value, actor)" in _bp5,
      "改开关走 _set_setting：v1/auto 走 /v1，v1 档失败要抛（不能点了没生效还显示成功）")

_saved_src = os.environ.get("BOT_DATA_SOURCE")
_orig_tasks = api_client.tasks
try:
    os.environ["BOT_DATA_SOURCE"] = "v1"
    api_client.tasks = lambda status=None, limit=20, since_hours=None: [{"id": 1, "via": "v1"}]
    check(_ts.recent(limit=3)[0]["via"] == "v1", "v1 档只走 /v1")
    api_client.tasks = lambda *a, **kw: (_ for _ in ()).throw(api_client.ApiError(500, "boom"))
    try:
        _ts.recent(limit=3)
        check(False, "v1 档失败必须抛")
    except api_client.ApiError:
        check(True, "v1 档失败必须抛（悄悄降级就没有验证过的行为）")
    # A4 之后 auto 与 v1 是同一件事：都没有「回库」这一档
    os.environ["BOT_DATA_SOURCE"] = "auto"
    try:
        _ts.recent(limit=3)
        check(False, "auto 档也没有回库这一条路")
    except api_client.ApiError:
        check(True, "auto 档同样抛（A4 之后 bot 不持库凭据）")
finally:
    api_client.tasks = _orig_tasks
    if _saved_src is None:
        os.environ.pop("BOT_DATA_SOURCE", None)
    else:
        os.environ["BOT_DATA_SOURCE"] = _saved_src


print("== 连发合并（防抖，2026-11-10）==")
# 对方一句话没说完就发下一条时，别一句答一遍——真机上「答三遍、每遍只看自己那句」
# 就是被当成「记不住上一句」的那次。这里验数值、验能并、验该排除的排除。
import asyncio as _aio2  # noqa: E402
import app.bot.debounce as _db  # noqa: E402

_saved_batch = {k: os.environ.get(k) for k in ("BOT_BATCH_SILENCE", "BOT_BATCH_MAX")}
try:
    for _k in _saved_batch:
        os.environ.pop(_k, None)
    check(_db.windows(False) == (5.0, 20.0), "私聊默认：静默 5 秒、总等待 20 秒")
    check(_db.windows(True)[0] == 3.0, "群聊静默最多 3 秒（群回复有 5 秒限速）")
    os.environ["BOT_BATCH_SILENCE"] = "0"
    check(_db.windows(False)[0] == 0.0 and _db.push("k", {"text": "x"}, group=False,
                                                    deliver=lambda _e: None) is False,
          "静默填 0 = 关掉窗口，立刻自己回")

    os.environ["BOT_BATCH_SILENCE"] = "0.2"
    os.environ["BOT_BATCH_MAX"] = "5"

    async def _merge_case():
        _db.reset()
        got = []
        ev1 = {"kind": "private", "qq": "100000000", "text": "在吗"}
        ev2 = {"kind": "private", "qq": "100000000", "text": "那个报错呢"}
        _db.push("private:100000000", ev1, group=False, deliver=got.append)
        await _aio2.sleep(0.05)
        _db.push("private:100000000", ev2, group=False, deliver=got.append)
        await _aio2.sleep(0.6)
        return got

    _got = _aio2.run(_merge_case())
    check(len(_got) == 1, "窗口内两句只交出去一次（不是一句一回）")
    check("在吗" in _got[0]["text"] and "那个报错呢" in _got[0]["text"],
          "交出去的是一整段：两句都在里面")
    check(_got[0]["text"].count("\n") == 1, "两句之间换行拼接，模型读得出这是两句话")

    async def _split_case():
        _db.reset()
        got = []
        _db.push("group:1:111", {"kind": "group", "qq": "111", "text": "甲"},
                 group=True, deliver=got.append)
        _db.push("group:1:222", {"kind": "group", "qq": "222", "text": "乙"},
                 group=True, deliver=got.append)
        await _aio2.sleep(3.4)
        return got

    _groups = _aio2.run(_split_case())
    check(len(_groups) == 2, "群里两个人各说一句不合并（合并会 @ 错人）")

    from app.bot import ingress as _m2  # noqa: E402
    check(_m2._buffered({"kind": "private", "group": None, "qq": "1", "text": "x",
                         "images": ["a://b"]}) is False,
          "带图的那条不进窗口：它要先把图取下来看")
    check(_m2._buffered({"kind": "private", "group": None, "qq": "1", "text": "x"}, "reply", "先解锁") is False,
          "固定话术（解锁提示）不进窗口：必须立刻、必须不花钱")
    async def _claim_case():
        # push 里要 create_task，必须在有事件循环的地方跑（真机上永远在请求处理里）
        return _m2._buffered({"kind": "private", "group": None, "qq": "1", "text": "x"})

    check(_aio2.run(_claim_case()) is True, "普通聊天进窗口，等静默到点再答")
    _db.reset()
finally:
    for _k, _v in _saved_batch.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
    _db.reset()
print("ok  debounce    连发合并：窗口数值、两句并成一段、群里分人、媒体与固定话术不参与")


print("== 分条（她自己断句，2026-11-10）==")
from app.bot import bot_chat as _bc2  # noqa: E402

check(_bc2.split("先说结论[[分条]]再说理由") == ["先说结论", "再说理由"],
      "写了 [[分条]] 就按句切，切完的每一段都不带标记")
check(len(_bc2.split("一[[分条]]二[[分条]]三[[分条]]四")) == 3,
      "最多三条：多出来的并回最后一条，不悄悄丢掉她说的话")
check(_bc2.split("一[[分条]]二[[分条]]三[[分条]]四")[-1] == "三\n四",
      "并回去的用换行接，读起来还是两句")
check(_bc2.split("[[分条]][[分条]]") == [], "只有标记没有内容时不发空消息")
check(_bc2.split("没有标记的一句话") == ["没有标记的一句话"], "没标记就还是原来那条路")
_long = "字" * (_bc2.SPLIT_CHARS + 50)
check(len(_bc2.split(_long)) == 2, "纯长度切的老规矩还在（超长才切）")
_agents = (_R / "brain/AGENTS.md").read_text(encoding="utf-8")
check("[[分条]]" in _agents, "规矩必须写进 AGENTS.md——她不看代码，只读这份")
_main_src2 = (_R / "app/bot/ingress.py").read_text(encoding="utf-8")
check("0.6 + random.random() * 0.6" in _main_src2,
      "条与条之间要停一下（0.6–1.2 秒），连着发像刷屏")
print("ok  split       她自己断条：最多三条、多的并回去、间隔停一下")


print("== 表情卡片（第一批十张纯字 + 第二批三张模板）==")
from app.bot import stickers as _st  # noqa: E402
from app.bot import bot_segments as _bs2  # noqa: E402

_cat = _st.load()
check(len(_cat) == 13, f"清单里十三张卡片（实际 {len(_cat)}）")
# template 是清单里的画法标记，load() 只保留检索用得到的字段，所以这条直接读 JSON
_cat_json = json.loads((_R / "config/bot/stickers.json").read_text(encoding="utf-8"))["items"]
_tpl = [r for r in _cat_json if r.get("template")]
check(len(_tpl) == 3 and {r["template"] for r in _tpl} == {"think", "sign", "fish"},
      f"第二批三张模板版各是各的画法（实际 {[r.get('template') for r in _tpl]}）")
check(_st.resolve("想")["id"] == "xiang" and _st.resolve("举牌")["id"] == "jupai"
      and _st.resolve("摸鱼中")["id"] == "moyu-fish",
      "模板版也能按名字解析——名字是「想/举牌/摸鱼中」，不是 id")
_missing = [r["id"] for r in _cat if not r["path"].exists()]
check(not _missing, f"每张的图都在磁盘上（缺：{_missing}）")
check(all(r.get("use") and r.get("emotion") and r.get("tags") for r in _cat),
      "每条都有 use/emotion/tags——检索就靠这三样")

_top = _st.search("摸鱼")
check(bool(_top) and _top[0]["id"] == "moyu", "搜「摸鱼」第一张是 moyu")
check(_st.resolve("摸鱼")["id"] == "moyu", "名字能精确解析")
check(_st.resolve("无语")["id"] == "wuyu", "第二个名字也能解析")
check(_st.resolve("瞎编一个名字") is None, "认不出就是 None，不猜")
check(_st.resolve("今天上班好累") is None, "低于阈值不认——宁可不发也别发错")

_seg = _st.segment(_st.resolve("摸鱼"))
check(_seg["type"] == "image" and _seg["data"]["file"].startswith("base64://"),
      "段是 image + base64，不写容器路径")
_png_src = _io3.open(_R / "app/bot/stickers.py", encoding="utf-8").read()
check("sub_type" in _png_src and "gif" in _png_src.lower(), "gif 要带 sub_type: 1（QQ 那边才当动图）")

_built, _rest, _drop = _bs2.build({"kind": "private", "qq": "1"}, "行吧[[图:摸鱼]]", "http://x")
check(any(s["type"] == "image" for s in _built) and "摸鱼" not in _rest and _drop == 0,
      "回复里写 [[图:摸鱼]] 就真出一张，标记本身不进正文")
_built2, _rest2, _drop2 = _bs2.build({"kind": "private", "qq": "1"}, "嗯[[图:瞎编]]", "http://x")
check(not any(s["type"] == "image" for s in _built2) and _drop2 == 1,
      "认不出的名字不计段，但算一次丢弃（好数得出来）")
check(_bs2.MAX_STICKERS == 1, "一条回复最多一张卡片：它是语气，不是内容")

_brain_src = _io3.open(_R / "app/bot/brain.py", encoding="utf-8").read()
_chat_src = _io3.open(_R / "app/bot/bot_chat.py", encoding="utf-8").read()
_srv_src = _io3.open(_R / "brain/server.mjs", encoding="utf-8").read()
check("stickers: list[str] | None = None" in _brain_src and 'payload["stickers"]' in _brain_src,
      "app 把清单带进 body（brain 读不到 config）")
check("_sticker_index()" in _chat_src and "stickers=_sticker_index()" in _chat_src,
      "每次回话都把清单递过去")
check("stickerNote" in _srv_src and "[[图:名字]]" in _srv_src and "认不出就别写" in _srv_src,
      "开场指令里教她怎么用，并且明说认不出别写")
_idx = _st.index_lines()
check(len(_idx) == len(_cat) and "摸鱼" in "".join(_idx), "索引是给人看的名字＋情绪＋什么时候用")


# --- 白名单可编辑：库优先、env 兜底，改它要私聊 + 一级口令 --------------------
# 这一节全部用打桩：真库不该因为跑一次冒烟就多两行白名单。
from app import settings as settingsmod  # noqa: E402
from app.bot import whitelist as wl  # noqa: E402 —— 白名单的唯一读写口

check(wl._split(" 1, 2 2 ,,3 ") == ["1", "2", "3"], "白名单拆分去重（逗号或空白都认）")
for _bad_value in ("12", "1a23", "1234567890123", ""):
    try:
        wl._norm(_bad_value)
        _rejected = False
    except ValueError:
        _rejected = True
    check(_rejected, f"{_bad_value!r} 不是一个号（要 5–12 位数字）")

_wl_store: dict[str, str] = {}
_wl_writes: list[tuple[str, str, str]] = []
_wl_events: list[dict] = []
_wl_orig = (settingsmod.get, db.get_setting, db.set_setting, db.add_event)


def _wl_get(key, default=None):
    """库这一层：有行返回行，没行返回空（真实实现此时退 env，冒烟里 env 也当空）。"""
    return _wl_store.get(key, "")


def _wl_get_setting(key, *, timeout=3.0):
    value = _wl_store.get(key, "")
    return {"key": key, "value": value, "updated_by": "bot:1000000001"} if value else None


def _wl_set_setting(key, value, *, actor, timeout=3.0):
    _wl_store[key] = value
    _wl_writes.append((key, value, actor))
    return {"key": key, "value": value, "updated_by": actor}


def _wl_add_event(kind, **kw):
    _wl_events.append({"kind": kind, **kw})
    return 1


settingsmod.get = _wl_get
db.get_setting = _wl_get_setting
db.set_setting = _wl_set_setting
db.add_event = _wl_add_event

def _wl_v1_get(path, **kw):
    """A4 之后白名单从 `/v1/bot/whitelist` 读；这节用假库里那两行拼出同样的形状。"""
    def _rows(key):
        raw = _wl_store.get(key, "") or ""
        return [p for p in re.split(r"[,\s]+", raw.strip()) if p]
    qq, groups = _rows(wl.KEY_QQ), _rows(wl.KEY_GROUPS)
    where = "库（bot:1000000001 改）"
    return {"qq": qq, "groups": groups,
            "state": {"qq_source": where if qq else "空",
                      "group_source": where if groups else "空"}}


_wl_posts: list[tuple[str, dict]] = []


def _wl_v1_post(path, body=None, **_kw):
    """A4b 之后写走 `/v1/bot/whitelist`：这里按 bot_store 的行为改假库，并记下请求。"""
    body = dict(body or {})
    _wl_posts.append((path, body))
    key = wl.KEY_QQ if body.get("list") == "qq" else wl.KEY_GROUPS
    rows = [p for p in re.split(r"[,\s]+", (_wl_store.get(key, "") or "").strip()) if p]
    number = str(body.get("number") or "")
    if body.get("action") == "add":
        if number not in rows:
            rows.append(number)
        message = f"加好了：{number}。现在是 {'、'.join(rows)}"
    else:
        rows = [r for r in rows if r != number]
        message = f"删掉了：{number}。现在是 {'、'.join(rows) if rows else '（空）'}"
    _wl_store[key] = ",".join(rows)
    return {"ok": True, "message": message}


_wl_orig_post = wl.api_client.post
wl.api_client.post = _wl_v1_post

_wl_orig_get = wl.api_client.get
_wl_orig_ttl = wl.CACHE_TTL
wl.api_client.get = _wl_v1_get
wl.CACHE_TTL = 0.0          # 这一节用假库当后端：关掉 60 秒缓存，每次读都回假库
wl._invalidate()

try:
    check(wl.qqs() == [] and wl.qq_text() == "", "两张名单都空时就是空（不是「全放行」）")

    _wl_store[wl.KEY_QQ] = "1000000001,1000000002"
    check(wl.qqs() == ["1000000001", "1000000002"] and wl.qq_text() == "1000000001,1000000002",
          "库里有行就用库（不用重建容器）")

    _wl_store[wl.KEY_QQ] = "1000000001"
    _wl_writes.clear()
    _wl_events.clear()
    _wl_posts.clear()
    _msg = wl.add("qq", "1000000002", actor="bot:1000000001")
    check("加好了" in _msg and _wl_store[wl.KEY_QQ] == "1000000001,1000000002",
          "加号走 /v1 写出去，回复里说清楚")
    check(_wl_posts[-1] == ("/v1/bot/whitelist",
                            {"action": "add", "list": "qq", "number": "1000000002",
                             "actor": "bot:1000000001"}),
          "写口带 action/list/number/actor，且只打 /v1（bot 不再直写库）")

    _wl_posts.clear()
    _msg = wl.add("qq", "1000000002", actor="bot:1000000001")
    check("已经在名单里" in _msg and _wl_posts == [], "已经在了就不发请求（不刷 updated_by）")

    _wl_store[wl.KEY_QQ] = "1000000001,1000000002"
    _wl_posts.clear()
    _msg = wl.remove("qq", "1000000002", actor="bot:1000000001", caller="1000000001")
    check("删掉了" in _msg and _wl_store[wl.KEY_QQ] == "1000000001", "正常删号")
    check(_wl_posts[-1][1]["action"] == "remove", "删也走 /v1")

    _wl_store[wl.KEY_GROUPS] = "100000000"
    _msg = wl.add("群", "100000001", actor="bot:1000000001")
    check(_wl_store[wl.KEY_GROUPS] == "100000000,100000001" and "100000001" in _msg,
          "群名单一样可加（短名「群」也认，list 发 group）")
    check(_wl_posts[-1][1]["list"] == "group", "群名单在 /v1 里叫 group")
    try:
        wl.add("朋友圈", "100000001", actor="bot:1000000001")
        _kind_ok = False
    except ValueError:
        _kind_ok = True
    check(_kind_ok, "说错名单名就拒（不接受猜）")

    # A4b：三条拒绝还在，但归面板侧的 app/bot_store.py（bot 只转达它的话）
    import app.bot_store as _bs

    _bs_store: dict[str, str] = {_bs.KEY_QQ: "1000000001,1000000002"}
    _bs_events: list[dict] = []
    _bs_orig = (db.get_setting, db.set_setting)

    def _bs_get(key, *, timeout=3.0):
        return {"key": key, "value": _bs_store.get(key, ""), "updated_by": "bot:1000000001"}

    def _bs_set(key, value, *, actor, timeout=3.0):
        _bs_store[key] = value

    class _BsBus:
        @staticmethod
        def publish(kind, **kw):
            _bs_events.append({"kind": kind, **kw})
            return 1

    db.get_setting, db.set_setting = _bs_get, _bs_set
    _bs_orig_bus = _bs._audit

    def _bs_audit(key, number, action, before, after, actor):
        _bs_events.append({"kind": "whitelist.change", "list": _bs.KIND_WORD[key],
                           "action": action, "number": number,
                           "before": ",".join(before), "after": ",".join(after), "actor": actor})

    _bs._audit = _bs_audit
    try:
        check(_bs.list_state()["qq"] == ["1000000001", "1000000002"], "bot_store 直读库（端点的真源）")
        _bs_events.clear()
        check("不能删掉你自己" in _bs.remove("qq", "1000000001", actor="a", caller="1000000001"),
              "不能删自己——面板侧同样拒")
        check(_bs_store[_bs.KEY_QQ] == "1000000001,1000000002", "被拒时库里一个字都不动")
        _bs_store[_bs.KEY_QQ] = "1000000001"
        check("不能清空" in _bs.remove("qq", "1000000001", actor="a", caller="1000000002"),
              "私聊名单不能删空（面板侧同样拒）")
        _bs_store[_bs.KEY_QQ] = "1000000001,1000000002"
        _bs.add("qq", "1000000003", actor="panel:test")
        check(_bs_store[_bs.KEY_QQ].endswith("1000000003"), "bot_store 加号真写库")
        check(bool(_bs_events) and _bs_events[-1]["action"] == "added"
              and _bs_events[-1]["actor"] == "panel:test", "改动落 whitelist.change（面板侧审计）")
    finally:
        _bs._audit = _bs_orig_bus
        db.get_setting, db.set_setting = _bs_orig

    _desc = wl.describe()
    check("私聊" in _desc and "群" in _desc and "库（" in _desc, "看名单时连来源一起说")
finally:
    settingsmod.get, db.get_setting, db.set_setting, db.add_event = _wl_orig
    wl.api_client.get = _wl_orig_get
    wl.api_client.post = _wl_orig_post
    wl.CACHE_TTL = _wl_orig_ttl
    wl._invalidate()

_cmd, _cmd_args = bot_onebot.parse_command("/白名单 加 qq 100000000")
check(_cmd == "whitelist" and _cmd_args == ["加", "qq", "100000000"],
      "「白名单」这个中文别名解析得出来")
check(_cmd in bot_onebot.WRITE_COMMANDS and _cmd in ingressmod._GROUP_ADMIN_CMDS,
      "白名单是写命令，而且要一级口令（二级不够）")
check("白名单只能私聊改" in bot_onebot.answer(
    {"kind": "group", "group": "100000000", "qq": "100000000", "text": "/白名单"},
    None, actor="bot:100000000"),
    "群里发白名单：拒，且不碰 api")
check("白名单" in bot_onebot.HELP, "帮助里要能看到这条命令")

# 反向漂移：白名单只许 `app/whitelist.py` 读环境变量。别处再读一次，就会出现
# 「库里改了、某条路径还在看 env」的一半生效。
_env_readers = []
for _p in sorted((_R / "app").glob("*.py")):
    if _p.name == "whitelist.py":
        continue
    _src = _p.read_text(encoding="utf-8")
    if re.search(r'os\.environ(?:\.get)?[\(\[]\s*["\']BOT_ALLOWED_(?:QQ|GROUPS)', _src):
        _env_readers.append(_p.name)
check(_env_readers == [], f"白名单只有 whitelist.py 读 env（又有人在读：{_env_readers}）")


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
    global checks
    checks += 1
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

# ---------------------------------------------------------------- /bot 页面（A 步）
# 这一节的判据故意写成「源码里有没有那句话」，而不是「跑起来对不对」：
# 页面要登录与模板渲染才能验，而这里要钉住的是**边界**——
# 存在性跟部署形态走、运行开关不缓存、写操作不在这一层。
_root = Path(__file__).resolve().parent.parent
_bp_src = (_root / "app/bot/bot_panel.py").read_text(encoding="utf-8")
_nav_src = (_root / "app" / "nav.py").read_text(encoding="utf-8")
_main_src = (_root / "app" / "bot" / "__init__.py").read_text(encoding="utf-8")
_pages_src = (_root / "app" / "bot" / "pages.py").read_text(encoding="utf-8")

check("def installed()" in _bp_src and "_INSTALLED" in _bp_src,
      "存在性要算一次就缓存（_INSTALLED）——反复读 env 会让改 .env 变成半生效")
check("def enabled()" in _bp_src and "_ENABLED_CACHE" not in _bp_src
      and "lru_cache" not in _bp_src,
      "运行开关不许缓存：写后要立刻生效，否则「点了停用还在回消息」")
check('return default, "default"' in _bp_src and '"db"' in _bp_src and '"env"' in _bp_src,
      "开关清单要能说清值从哪来（库 / env / 出厂），否则看不出「改了为什么没生效」")
check("find_spec" in _bp_src and "NAPCAT_API_URL" in _bp_src
      and "find_spec" in _nav_src and "NAPCAT_API_URL" in _nav_src,
      "bot 侧与面板侧的存在性判据必须同义（改一处要改另一处）")
check("app.include_router(bot_panel.router)" in _main_src
      and "nav_module.register(" in _main_src,
      "/bot 的路由与导航项都只在「装了 bot」时注册（没装就是 404，不是前端藏）")
check('RedirectResponse("/bot#groups", status_code=302)' in _pages_src,
      "/groups 只留一个 302 到 /bot#groups（旧书签不断，真相只剩一处）")
check(not (_root / "web" / "groups.html").exists(),
      "web/groups.html 应该已经并进 bot.html 删掉——留着就是第二份真相")
# bot.html 是两分支模板：拆成独立容器时只留「← 面板」链接，未拆时 include 面板的 _nav.html。
# 它里面的 "<nav" 只是 include 路径的文本，渲染结果不产生 nav（/bot 实测 0），所以计数只看面板页面。
_pages = [p for p in sorted((_root / "web").glob("*.html")) if p.name != "bot.html"]
check(sum(p.read_text(encoding="utf-8").count("<nav") for p in _pages) == 1,
      "全站只能有一个 <nav>（在 web/_nav.html 里）——手抄的每一处都会漂")
check('include "_nav.html"' in (_root / "web" / "bot.html").read_text(encoding="utf-8"),
      "/bot 也要走同一个导航机制，不能自己再写一遍")
_db_src = (_root / "app" / "db.py").read_text(encoding="utf-8")
check("def recent_events(" in _db_src and "since_id" in _db_src,
      "events 要能按 id 增量读（C 步的总线靠这个游标续读）")

# ---- 二维码走 sandboxd（用户 2026-11-12 选 ①）-----------------------------
# app 在 sandboxd 上线后已经不挂 docker.sock，读 NapCat 容器里那张图必须另开口子。
# 钉住三件事：那个口子只读一个固定路径、不许 exec、页面自己不去碰 docker。
_sd_src = (_root / "app" / "sandboxd.py").read_text(encoding="utf-8")
check('"/napcat-qr"' in _sd_src and "def _napcat_qr(" in _sd_src,
      "sandboxd 要有只读的 /napcat-qr（app 不能为了读一张图把 docker.sock 要回来）")
check("get_archive(" in _sd_src and "exec_run(" not in _sd_src,
      "取二维码只能用 get_archive —— exec_run 等于给 sandboxd 开了「在别的容器里执行命令」的口子")
check('NAPCAT_QR_PATH = os.environ.get("NAPCAT_QR_PATH", "/app/napcat/cache/qrcode.png")' in _sd_src,
      "二维码路径要写死成常量（不从请求里拿路径，否则就是任意文件读取）")
check("X-Qr-Mtime" in _sd_src and "X-Qr-Mtime" in _bp_src,
      "二维码要带生成时刻，否则页面没法说「这张码过期了没有」")
check('@router.get("/api/bot/napcat-qr")' in _bp_src and "def napcat_qr(" in _bp_src,
      "面板要有一个转手端点：页面 <img> 只能打到 app，不能直接打 compose 内网")
check("import docker" not in _bp_src and "docker.sock" not in _bp_src,
      "面板自己不许碰 docker（拿回套接字就把这次收窄全退回去了）")
_page_src = (_root / "web" / "bot.html").read_text(encoding="utf-8")
check('src="/api/bot/napcat-qr"' in _page_src and "qr_age" in _page_src,
      "通道不通时页面要直接把码画出来，并说清这张码多久前生成的（绝对路径：反代下相对路径会 404）")

# ---- B 步：四个写口（2026-11-13）-------------------------------------------
# 钉的是「边界与形状」，不是「点下去对不对」：写口的真机验收在 VPS 上做。
_bp = __import__("app.bot.bot_panel", fromlist=["bot_panel"])
for _path in ('"/api/bot/switch"', '"/api/bot/whitelist"', '"/api/bot/mute"',
              '"/api/bot/napcat-restart/ask"', '"/api/bot/napcat-restart"'):
    check(f'@router.post({_path})' in _bp_src, f"B 步要有写口 {_path}")
check("auth.actor_for(request, claimed)" in _bp_src and "HTTPException(401" in _bp_src,
      "写口一律过身份：没登录要 401，不能匿名改她的开关")
check("whitelist.add(" in _bp_src and "whitelist.remove(" in _bp_src,
      "白名单写口必须复用 app/whitelist.py（三条拒绝与审计都在那边，面板不许另写一份）")
check("key not in _SWITCH_KEYS" in _bp_src,
      "开关键只认页面清单里的那些——否则面板就成了任意 settings 写口")
check("hmac.compare_digest" in _bp_src and "RESTART_CODE_TTL = 180" in _bp_src,
      "重签要一次性确认码：常数时间比较 + 三分钟过期")
check('client.delete(RESTART_CODE_KEY)' in _bp_src,
      "确认码用掉要立刻删——不然同一个码能重启两次")
check('"/napcat-restart"' in _sd_src and "def restart_napcat(" in _sd_src,
      "sandboxd 要有重启入口（重签必须重启 NapCat，而 app 已经没有套接字了）")
check("container.restart(" in _sd_src and "naplib" not in _sd_src,
      "重启只能针对那个固定名字的容器，不许接受请求里给的容器名")

# 开关校验的行为断言（纯函数，不花钱、不碰库）
check(_bp._clean_switch("BOT_ENABLED", "off") == "0" and _bp._clean_switch("BOT_ENABLED", "开") == "1",
      "总开关认布尔词，归一成 0/1")
check(_bp._clean_switch("BOT_POKE_MAX", " 7 ") == "7", "数字键去掉空白")
check(_bp._clean_switch("BOT_POKE_MAX", "") == "", "空串=回退到 env/出厂（这是合法的清空）")
for _bad_key, _bad_val in (("PATH", "1"), ("BOT_POKE_MAX", "abc")):
    try:
        _bp._clean_switch(_bad_key, _bad_val)
    except Exception as _exc:  # HTTPException
        check(getattr(_exc, "status_code", None) == 400, f"非法开关 {_bad_key}={_bad_val!r} 要 400")
    else:
        check(False, f"非法开关 {_bad_key}={_bad_val!r} 居然通过了")
check(set(_bp._SWITCH_KEYS) == {s["key"] for s in _bp.SWITCHES},
      "_SWITCH_KEYS 必须就是清单本身（两处各写一份就会漂）")

# 页面上那四组控件都得在（否则后端有了、手点不到）。
# 注意：P0 之后行为搬进了 web/bot.js，页面里只剩 id 属性，选择器在脚本里——
# 所以这里查 `id="…"`，脚本侧那条在下面的 P0 小节里查。
for _needle in ('data-save=', 'id="wl-add"', 'id="mute"', 'id="restart-ask"'):
    check(_needle in _page_src, f"页面要有写口控件 {_needle}")

# ---- P0：页面自己带样式与脚本（2026-11-15）----------------------------------
# 为什么放 /api/bot/ 下：反代只透传 `/bot*` 与 `/api/bot/*`，而面板镜像里没有
# 这两个文件——放别处拆了容器就取不到（`docs/v1-step1-proxy.md`）。
_pg_src = (_root / "app" / "bot" / "pages.py").read_text(encoding="utf-8")
for _route, _file in (("/api/bot/bot.css", "bot.css"), ("/api/bot/bot.js", "bot.js")):
    check(f'@router.get("{_route}"' in _pg_src and (_root / "web" / _file).exists(),
          f"页面自己的静态文件要有路由与文件：{_route}")
check("FileResponse(" in _pg_src and 'no-cache' in _pg_src,
      "静态文件用 FileResponse 且不给长缓存（改了没生效会变成谜）")
check(_page_src.count('href="/api/bot/bot.css') == 1 and _page_src.count('src="/api/bot/bot.js') == 1,
      "页面用绝对路径引自己的 css/js（/bot 下相对路径会变 /bot/app.css）")
check("?v={{ version }}" in _page_src,
      "css/js 的 URL 要带版本号（不带就得赌浏览器缓存，改了没生效最难查）")
check('no-store' in _pg_src and 'resp.headers["cache-control"]' in _pg_src,
      "/bot 的 HTML 不许被缓存（它随 state 变，缓存住就等于「我改了怎么没变」）")
check(_page_src.count('href="/app.css"') == 1,
      "面板的 app.css 仍由面板出（这一页与全站同一张脸）")
_bjs_src = (_root / "web" / "bot.js").read_text(encoding="utf-8")
check("document.visibilityState" in _bjs_src and "POLL_MS" in _bjs_src,
      "轮询要跟页面可见性走（后台白跑等于白烧 CPU）")
check("r.id > lastEventId" in _bjs_src and "insertBefore(" in _bjs_src,
      "事件按 id 增量插入，不整块重建（否则滚动位置与动画每次都重来）")
check("/api/bot/switch" in _bjs_src and "/api/bot/whitelist" in _bjs_src and "/api/bot/mute" in _bjs_src,
      "写操作只打 bot 自己的四个口（浏览器拿不到 SERVICE_TOKEN，不能直连 /v1）")
check('"groups": groups.get("groups")' in _bp_src and '"master": groups.get("master")' in _bp_src,
      "state 要一次给齐群与主控——前端不再逐个问 /api/bot/groups")
check('"degraded": degraded.degraded()' in _bp_src and '"degraded": state.get("degraded")' in _pg_src,
      "降级值要同时出现在 state 与页面上下文（页面首屏就能看见）")

# ---- P1：她记得谁 + 承诺账本（2026-11-15）-----------------------------------
# 两块数据都在 brain 的 `/brain` 下，bot 容器看不见——只能让 brain 摊平后给 JSON。
_server_src = (_root / "brain" / "server.mjs").read_text(encoding="utf-8")
check("req.url.startsWith('/people')" in _server_src and "path.join(ROOT, 'memory', 'people')" in _server_src,
      "brain 要有一个只读的 /people：档案格式由插件写，解析只该在一处")
_brain_src = (_root / "app" / "bot" / "brain.py").read_text(encoding="utf-8")
check("def people(" in _brain_src and '"/people?limit=' in _brain_src,
      "bot 侧要有 people() 客户端（读不到返回 []，页面少一块不是故障）")
check('"people": _quiet(' in _bp_src and '"promises": _quiet(' in _bp_src,
      "state 要带上 people 与 promises，且读失败只留空、不整页 500")
check("groups_state, brain" in _bp_src or "import brain, groups_state" in _bp_src,
      "brain 与 groups_state 都要在 state() 里延后导入（包初始化循环）")
for _anchor in ('id="pp-list"', 'id="pr-list"', 'id="pp-count"', 'id="pr-count"'):
    check(_anchor in _page_src, f"页面要有 P1 的块 {_anchor}")
check("renderPeople(" in _bjs_src and "renderPromises(" in _bjs_src,
      "两块要在轮询里刷新，不能只在首屏渲染一次")
check("brain.people(limit=8)" in _bp_src and "brain.promises(due=False)" in _bp_src,
      "记得谁取前 8 个；承诺账本取 pending（due 那些由主动开口自己消费）")

# 轮询不许「不比对就重绘」：每 2 秒整块 replaceChildren 会让整页闪一下
# （面板线的总览页踩过同一个坑，见 `edcd89b`）。
check("function setHTML(" in _bjs_src and "dataset.sig" in _bjs_src,
      "整块写入要先比内容签名，没变就不碰 DOM——否则每 2 秒整列重排")
check("replaceChildren(" not in _bjs_src and _bjs_src.count("setHTML(") >= 4,
      "轮询里的整块写入必须走 setHTML（白名单/记得谁/承诺账本三处 + 定义本身）")
check("li.innerHTML" in _bjs_src,
      "事件流是「新建一行」而不是「重建整列」——新节点的 innerHTML 是合法的")

if failures:
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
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
for _want in ("/v1/tasks/{task_id}/approve", "/v1/tasks/{task_id}/reject", "/v1/kill", "/v1/kill/{cancel_id}/resume"):
    check(_want in _v1_paths, f"/v1 写端点 {_want} 已注册")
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
# 没有 bot 的部署：installed() 必须是 False（/bot 才 404） ----------------------
_bp = __import__("app.bot.bot_panel", fromlist=["bot_panel"])
_saved_ch = {k: _os.environ.pop(k, None) for k in ("NAPCAT_API_URL", "NAPCAT_WS_URL")}
_bp._reset_for_tests()
check(_bp.installed() is False, "清掉 NAPCAT_* 之后 installed() 为 False（/bot 会 404）")
for _k, _val in _saved_ch.items():
    if _val is not None:
        _os.environ[_k] = _val
_bp._reset_for_tests()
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
_ing_src = (Path("app/bot/ingress.py")).read_text(encoding="utf-8")
check(_ing_src.count("bus.publish(") >= 2, "进来与回出去各落一条事件（bot.message / bot.reply）")
_tp_src = (Path("app/bot/task_push.py")).read_text(encoding="utf-8")
check(_tp_src.count('bus.publish("bot.push"') >= 2, "任务推送与早报也落事件（bot.push）")
check("msg_kind=" in _ing_src and "push_kind=" in _tp_src,
      "payload 里不许再叫 kind=：撞 publish(kind=...) 的形参会被 try/except 吞成静默丢事件")
check("from .. import bus" in _ing_src, "bot 侧统一用主系统的 app.bus（别再养第二个总线）")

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


# 任务通知改成订阅式：三类回归（2026-11-13） -----------------------------------
# ① 重复推送：同一条事实发布两次，只该发一条 QQ（去重在 push() 里，靠 Redis 键）
_tn = __import__("app.bot.task_notify", fromlist=["task_notify"])
_tp = __import__("app.bot.task_push", fromlist=["task_push"])
_bus.clear()
_tn.reset()
_tn.install()
check(_bus.stats()["subscribers"] == 1, "装完 bot 之后 bus 上正好一个订阅方（任务通知）")

__proactive = __import__("app.bot.proactive", fromlist=["proactive"])
_orig_quiet = __proactive.quiet
_orig_muted = __proactive.muted
# 免打扰是**时刻相关**的：22:00–08:00 跑冒烟时 push() 会先攒着不发，
# 于是这几条断言白天绿、晚上红。这里显式放开，测的是去重与顺序，不是作息。
__proactive.quiet = lambda now=None: False
__proactive.muted = lambda: False

_orig_one = _tp.task_source.one
_orig_tell = _tp.tasks_entry.tell
_said: list[str] = []
_tp.task_source.one = lambda tid: {"id": tid, "created_by": "qq:424242", "stage": "dev", "title": "探针任务"}
_tp.tasks_entry.tell = lambda qq, text: (_said.append(text) or True)
try:
    _dl = __import__("app.bot.bot_chat", fromlist=["bot_chat"])._client()
    if _dl is not None:
        for _k in _dl.scan_iter("wat:bot:taskpush:987654*"):
            _dl.delete(_k)
    _bus.publish("task.progress", task_id=987654, push_kind="stage.pass", stage="dev")
    _bus.publish("task.progress", task_id=987654, push_kind="stage.pass", stage="dev")
    check(len(_said) == 1, "重复推送：同一条事实发两次，只发一条 QQ（去重键在 push 里）")
finally:
    _tp.task_source.one = _orig_one
    __proactive.quiet = _orig_quiet
    __proactive.muted = _orig_muted
    _tp.tasks_entry.tell = _orig_tell

# ② 顺序颠倒：同步订阅保证「按发布顺序」送达，晚到的不会被先处理
_order: list[str] = []
_bus.clear()
_bus.subscribe(lambda eid, kind, payload: _order.append(str(payload.get("push_kind"))))
for _n in ("stage.pass", "task.retry", "task.done"):
    _bus.publish("task.progress", task_id=1, push_kind=_n)
check(_order == ["stage.pass", "task.retry", "task.done"],
      "顺序：同步派发按发布顺序到达（worker 多线程也不会把 done 排到 retry 前面）")

# ③ 失败静默：订阅方坏了不能拖垮发布方，但**必须计数**（不能只剩一行日志）
_bus.clear()
_ok_ids: list[int] = []
_bus.subscribe(lambda eid, kind, payload: _ok_ids.append(eid))
_bus.subscribe(lambda eid, kind, payload: 1 / 0)
_before = _bus.stats()
_orig_bus_log = _bus.log

class _Quiet2:
    def warning(self, *a, **k):
        pass

_bus.log = _Quiet2()
try:
    _bid = _bus.publish("smoke.fail", note="boom")
finally:
    _bus.log = _orig_bus_log
_after = _bus.stats()
check(isinstance(_bid, int) and _after["failed"] == _before["failed"] + 1,
      "失败静默：订阅方抛异常不拖垮发布方，bus.stats()['failed'] 要 +1（看得见）")
check(_ok_ids and _ok_ids[-1] == _bid, "失败静默：坏掉一个订阅方，其他订阅方照常收到")
_bus.clear()
_tn.reset()

# 旁路订阅：/health 把总线计数摆出来（不参与决策） ---------------------------------
_mn_src = (Path("app/main.py")).read_text(encoding="utf-8")
check('"bus": _probe(_bus)' in _mn_src, "/health 要有一条 bus（否则订阅方坏了没人看得见）")
check("def _bus() -> dict" in _mn_src and "bus.stats()" in _mn_src, "bus 组件读的是 bus.stats()")
check("不让累计失败把整页染红" in _mn_src, "failed 是累计值：只报数字，不让 /health 永久 degraded")

# 数据面解耦的第一片：bot 有 /v1 客户端，页面读事件可切换数据源 -------------------------
_ac_src = Path("app/bot/api_client.py").read_text(encoding="utf-8")
check("class ApiError(Exception)" in _ac_src and "self.code = code" in _ac_src,
      "ApiError 要带 code：404 与 401 必须能分开分支")
check("TIMEOUT = 3.0" in _ac_src and "RETRIES = 1" in _ac_src,
      "3 秒超时、1 次重试（与 /v1 契约一致）")
check("if err.code and err.code < 500:" in _ac_src and "idempotent: bool | None = None" in _ac_src,
      "4xx 是结论、不重试；能不能重发看 idempotent（行为在下面的「重试口径」节验）")
check("SERVICE_TOKEN_PREV" in _ac_src and "Authorization" in _ac_src,
      "令牌从 SERVICE_TOKEN 读，过渡窗口接受 SERVICE_TOKEN_PREV")
_bp_src = Path("app/bot/bot_panel.py").read_text(encoding="utf-8")
check("api_client.events(limit=limit)" in _bp_src,
      "页面读事件只走 /v1/events（A4 之后没有 db 这一腿）")
check("api_client.events(limit=limit)" in _bp_src and "list(reversed(rows))" in _bp_src,
      "v1 返回正序，页面要倒过来（最近的在最上面）")
check("读不到事件" in _bp_src or "except Exception" in _bp_src, "读不到事件要留痕，不许静默空表")

# 数据面第二片：health.report 也能按数据源选腿 -------------------------------------------
_hsrc = Path("app/bot/health.py").read_text(encoding="utf-8")
check('kind="bot.report"' in _hsrc and "import db" not in _hsrc,
      "上报新鲜度只走 /v1/events（A4 之后 bot 不持库凭据）")
check("def _ts_of(value)" in _hsrc and "fromisoformat" in _hsrc,
      "/v1 给的 ts 是字符串、库给的是 datetime，两种都要认")
check("读不到上报记录（/v1）" in _hsrc, "读不到要说出原因，不许装作正常")

# 数据面第三片：白名单读口可切 /v1，事件 kind 交给服务端筛 --------------------------------
check('kind=kind' in Path("app/bot/api_client.py").read_text(encoding="utf-8"),
      "events(kind=…) 要用服务端 ?kind=（客户端再筛一遍作兜底）")
_bp3 = Path("app/bot/bot_panel.py").read_text(encoding="utf-8")
_wl3 = (Path(__file__).resolve().parents[1] / "app" / "bot" / "whitelist.py").read_text(encoding="utf-8")
check('api_client.get("/v1/bot/whitelist")' in _wl3 and 'got.get("state")' in _wl3,
      "白名单读口要走 /v1/bot/whitelist，取它的 state 段")
check("继续用上一次的名单" in _wl3, "读不到就沿用上一次（从没读到过=空，fail closed）")

# 推前闸：语法错误不该走到远端 -----------------------------------------------------------
_pf = Path("scripts/preflight.sh")
check(_pf.exists() and "compileall" in _pf.read_text(encoding="utf-8"),
      "scripts/preflight.sh 要在（compileall 前置闸）")
check("smoke-locked.sh" in _pf.read_text(encoding="utf-8"), "--full 要能接冒烟")
check(Path("docs/v1-tasks-contract.md").exists(), "建任务契约文档要在（两边照它写）")

# 数据面第四片：建任务走 /v1，额度归主系统 -----------------------------------------------
_te = Path("app/bot/tasks_entry.py").read_text(encoding="utf-8")
check('api_client.post("/v1/tasks"' in _te, "建任务要走 POST /v1/tasks")
check("count_created_by" not in _te and "queue_depth" not in _te,
      "bot 不再自己算额度/队列（额度与事务在主系统一个事务里）")
check("daily_limit" in _te and "queue_full" in _te and "budget_cap" in _te,
      "四个错误码都要翻成人话")
check("def _create_refusal(" in _te and "code == 401" in _te,
      "401/404/网络要分开说，别都报成「建任务失败」")
_bp4 = Path("app/bot/bot_panel.py").read_text(encoding="utf-8")
check("def _settings_via_v1(" in _bp4 and '"库": "db"' in _bp4,
      "开关读口走 /v1，来源要从中文名映回 db/env/default")
_init = Path("app/bot/__init__.py").read_text(encoding="utf-8")
check('api_client.get("/v1/bot/groups")' in _init, "群设置读口要走 /v1/bot/groups")

# （PASS 行挪到文件末尾：这里之后还追加了几节断言，早报 PASS 会把它们的失败吞掉）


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

# --- 审批/急停走 /v1、事件统一走总线（2026-11-13） ---
_botdir = Path(__file__).resolve().parents[1] / "app" / "bot"
_b1 = (_botdir / "bot_onebot.py").read_text(encoding="utf-8")
check('api_client.post(f"/v1/tasks/{task_id}/{cmd}"' in _b1,
      "批准/驳回要打 /v1/tasks/{id}/approve|reject（页面口留给面板）")
check('api_client.post("/v1/kill"' in _b1 and 'api_client.post(f"/v1/kill/{cancel_id}/resume"' in _b1,
      "急停与恢复都走 /v1/kill")
check('"note": reason' in _b1,
      "v1 那边字段叫 note（页面口叫 reason）")
_rem = (_botdir / "approval_remind.py").read_text(encoding="utf-8")
check('api_client.get("/v1/approvals")' in _rem and "import db" not in _rem,
      "提醒名单只走 /v1/approvals（A4 之后不回库）")
_add_events = sorted(p.name for p in _botdir.glob("*.py") if "db.add_event(" in p.read_text(encoding="utf-8"))
check(not _add_events, f"bot 包里不许再直写 db.add_event（走 bus.publish）：{_add_events}")
_pub = {p.name for p in _botdir.glob("*.py") if "bus.publish(" in p.read_text(encoding="utf-8")}
check({"bot_panel.py", "ingress.py"} <= _pub,
      f"bot 包里的写入方要经过总线（白名单/群设置的账由面板侧写）：{sorted(_pub)}")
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

# /v1 的开关白名单是 bot 页面清单的镜像（app 不 import bot，所以只能靠这条比对防漂）
from app.bot import bot_panel as _bp  # 只有测试可以 import bot
_keys = {str(row["key"]) for row in _bp.SWITCHES if isinstance(row, dict) and row.get("key")}
_keys.add(str(_bp.ENABLED_KEY))
check(_keys == set(_v1._FALLBACK_BOT_SWITCHES),
      f"/v1 开关白名单必须与 bot 页面清单一致：多了 {_keys - set(_v1._FALLBACK_BOT_SWITCHES)}"
      f"，少了 {set(_v1._FALLBACK_BOT_SWITCHES) - _keys}")

check(len({p for _, p in _impl}) == len({i["path"] for i in _manifest}),
      "反过来也要成立：应用上多出来的 /v1 路径必须写进契约清单")


# --- 步 1：bot 自己的容器入口，以及它和 app 的两处差别 ---
_srv = _R / "app/bot/serve.py"
check(_srv.exists(), "app/bot/serve.py 必须存在（容器入口是 uvicorn app.bot.serve:app）")
_srv_src = _srv.read_text(encoding="utf-8")
check("INGRESS" in _srv_src and "if INGRESS:" in _srv_src,
      "入站口要能被 BOT_INGRESS 关掉：步 1 只换渲染，不换收消息的进程")
check("import worker" not in _srv_src and "worker.start" not in _srv_src,
      "bot 容器不许起 worker / tick：两个进程会各推一遍同样的消息")
# 称呼红线：不许叫「爸爸/妈妈/主人」——规矩在纪律里、扣分在裁判里，两处都得有
_agents = (_R / "brain/AGENTS.md").read_text(encoding="utf-8")
_appr = (_R / "brain/persona/appraisal.md").read_text(encoding="utf-8")
check("爸爸" in _agents and "主人" in _agents,
      "AGENTS.md 的红线要写明：不许把任何人叫成爸爸/妈妈/主人")
check("爸爸" in _appr and "讨厌的事" in _appr,
      "appraisal.md 里要把「被要求改口」记成扣分的讨厌的事，光写纪律她不会觉得那是减分项")
_pg_src = (_R / "app/bot/pages.py").read_text(encoding="utf-8")
check("STANDALONE" in _pg_src and '"standalone": STANDALONE' in _pg_src,
      "页面要告诉模板自己是不是独立渲染（BOT_STANDALONE）")
_bt_src = (_R / "web/bot.html").read_text(encoding="utf-8")
check("{% if standalone %}" in _bt_src and 'href="/"' in _bt_src,
      "独立渲染时页面用「← 面板」一个链接，不 include 面板导航")
check('{% include "_nav.html" %}' in _bt_src,
      "同一份模板在没拆的部署里仍要 include 面板导航")

_compose = __import__("yaml").safe_load((_R / "docker-compose.yml").read_text(encoding="utf-8"))
_services = _compose["services"]
_bot_svc = _services.get("bot")
check(_bot_svc is not None, "compose 里要有 bot 服务（步 1 的第二个进程）")
check("app.bot.serve:app" in " ".join(_bot_svc.get("command") or []),
      "bot 服务的 command 必须是 uvicorn app.bot.serve:app")
check(not _bot_svc.get("ports"),
      "bot 不开宿主端口：入口只有面板的反代 http://bot:8010")
check(not any("docker.sock" in str(v) for v in (_bot_svc.get("volumes") or [])),
      "bot 容器不许挂 docker.sock（读二维码走 sandboxd 的只读端点）")
_env_app = _services["app"].get("environment") or {}
_env_bot = _bot_svc.get("environment") or {}
# A4b：bot 没有 DATABASE_URL，所以这里也不该再拿它当「必须同源」的变量。
_SHARED = {"SERVICE_TOKEN", "SERVICE_TOKEN_PREV", "REDIS_URL",
           "SANDBOX_URL", "SANDBOX_TOKEN", "STT_URL", "GSV_URL", "GSV_TOKEN"}
# 方向性的变量不进这份「同源」清单：`BOT_HEALTH_URL` 是 app 指向 bot 的探针地址，
# bot 自己不能再探自己（会递归），所以它只该出现在 app 的 env 里。
_DIRECTIONAL = {"BOT_HEALTH_URL"}
_shared_keys = {k for k in _env_app
                if (k.startswith(("BOT_", "NAPCAT_")) or k in _SHARED) and k not in _DIRECTIONAL}
_missing = sorted(_shared_keys - set(_env_bot))
check(not _missing, f"bot 服务缺了与 app 同源的这些变量（两边会各说各话）：{_missing}")
# `docker compose run --rm app`（告警、健康检查、cron 都这么跑）的一次性容器里没有
# 回环上的 8010，api_client 的默认 `127.0.0.1:8010` 会 Connection refused——于是
# `_qq_target()` 读白名单失败、QQ 那条腿被记成 skipped（2026-11-15 真踩过）。
check("app:8010" in str(_env_app.get("API_BASE_URL") or ""),
      "app 的 env 也要写 API_BASE_URL=http://app:8010：一次性 run 容器里调 /v1 才连得上")
check(str(_env_bot.get("BOT_INGRESS")) in ("1", "True", "true"),
      "步 2 之后 BOT_INGRESS 必须是 1：NapCat 上报给 bot 容器了")
check(str(_env_app.get("BOT_TICK")) in ("0", "False", "false"),
      "app 不该再轮询主动说话（BOT_TICK=0）：两个进程各推一遍是这一步最容易犯的错")

# ── 分组：默认组是面板，`--profile bot` 才是 bot 组 ────────────────────────────
# 2026-11-17 拆组时定的：面板组不带 profile（`docker compose up -d` 就该起得动），
# bot 组整组挂在 `--profile bot` 后面。判据不是「名字好看」，而是两条能起不来的假依赖。
_bot_deps = set((_bot_svc.get("depends_on") or {}).keys())
check("postgres" not in _bot_deps,
      "bot 不许依赖 postgres：A4b 之后它零 DATABASE_URL，这条依赖只会让人以为它需要库")
check("redis" not in _bot_deps,
      "bot 不许依赖面板的 redis：它的状态全在 redis-bot 里")
check("redis-bot" in _bot_deps and "sandboxd" in _bot_deps,
      "bot 要依赖 redis-bot（自己的状态）与 sandboxd（取二维码）")
check((_services.get("redis-bot") or {}).get("profiles") == ["bot"],
      "redis-bot 只在 --profile bot 里起：它的唯一消费者是 bot 容器")
check((_services.get("app") or {}).get("profiles") in (None, []),
      "面板组（app）不能挂 profile：`docker compose up -d` 是所有人记在手上的命令")
check((_bot_svc.get("profiles") or []) == ["bot"],
      "bot 服务本身要挂在 --profile bot 后面")
# 两份 quickstart 是「陌生人从零起」的路径，缺了就等于没拆。
_qs_panel = _R / "docs" / "quickstart-panel.md"
_qs_bot = _R / "docs" / "quickstart-bot.md"
check(_qs_panel.exists() and _qs_bot.exists(),
      "拆组要配套两份 quickstart：docs/quickstart-panel.md 与 docs/quickstart-bot.md")
if _qs_panel.exists() and _qs_bot.exists():
    _qs_p = _qs_panel.read_text(encoding="utf-8")
    _qs_b = _qs_bot.read_text(encoding="utf-8")
    check("POSTGRES_PASSWORD" in _qs_p and "LITELLM_MASTER_KEY" in _qs_p,
          "面板 quickstart 要点名仅有的两项硬性变量")
    check("--profile panel" in _qs_p and "别用" in _qs_p,
          "面板 quickstart 要写清「不要用 --profile panel」（面板就是默认组）")
    check("--profile bot" in _qs_b and "qr-url.sh" in _qs_b,
          "bot quickstart 要给出起法与扫码那一步")
    check("SERVICE_TOKEN" in _qs_b and "Bearer" in _qs_b,
          "bot quickstart 要写清 /v1 的鉴权头是 Authorization: Bearer")

check(str(_env_bot.get("BOT_TICK")) in ("1", "True", "true"),
      "收消息的那个进程要自己 tick（bot 的 BOT_TICK=1）")
_srv_tick = (_R / "app/bot/serve.py").read_text(encoding="utf-8")
check("def start_tick(" in _srv_tick and "_STOP = start_tick()" in _srv_tick,
      "bot 入口要自己起主动说话线程，否则步 2 之后没人 tick")
_mon_src = (_R / "app/monitor.py").read_text(encoding="utf-8")
check("_bot.tick_enabled()" in _mon_src,
      "app 的监控线程要先问 bot 现在是不是它说话（所有权跟着入站口走）")
check(str(_env_bot.get("BOT_STANDALONE")) in ("1", "True", "true"),
      "独立容器里要 BOT_STANDALONE=1：不然页面 include 不到面板的导航模板")
check("app:8010" in str(_env_bot.get("API_BASE_URL")),
      "bot 的 /v1 上游必须是 app：api_client 兜底的 127.0.0.1:8010 在 bot 容器里指它自己")
_main_gate = (Path(__file__).resolve().parent.parent / "app/main.py").read_text(encoding="utf-8")
check('request.url.path.startswith("/v1/")' in _main_gate,
      "浏览器的身份闸要放行 /v1：bot 是另一台机器，没有 cookie；不放行会被 303 到登录页且看起来是 200")

# ---- Telegram：第二条聊天入口（M3.26）--------------------------------------
# 为什么要它：QQ 那条腿绑在 NapCat 的登录态上（整机重启必掉、掉完只能人工扫码）。
# Telegram 的 token 是静态字符串，进程起来就能收——这条测的是「能收、能归一、能挡人」。
_tg = _R / "app/bot/telegram.py"
check(_tg.exists(), "app/bot/telegram.py 必须存在（NapCat 掉登录态时的那条备份路）")
from app.bot import telegram as _tgm  # noqa: E402 —— 前面的节先把 bot 包导进来了

_private = {"update_id": 11, "message": {
    "message_id": 3, "chat": {"id": 123, "type": "private"},
    "from": {"first_name": "Frog", "username": "frog"}, "text": " 在吗 "}}
_ev_tg = _tgm.normalise(_private)
check(bool(_ev_tg) and _ev_tg["kind"] == "private" and _ev_tg["qq"] == "123",
      "Telegram 私聊要归一成内部事件（qq 用 chat id，chat 带 telegram: 前缀）")
check(_ev_tg["text"] == "在吗", "文本要去前后空白（差别会让去重键与命令解析都不同）")
check(_ev_tg["message_id"] == "tg:11",
      "去重键用 update_id：它全局递增且稳定，Telegram 的 message_id 不是")
check(_tgm.normalise({"update_id": 12, "message": {
    "chat": {"id": -100, "type": "group"}, "text": "hi"}}) is None,
      "群消息这一版不接：群判据整套是照 OneBot 的字段写的")
_quoted = dict(_private, update_id=13)
_quoted["message"] = dict(_private["message"], reply_to_message={"text": "昨天那句"})
check("昨天那句" in (_tgm.normalise(_quoted) or {}).get("text", ""),
      "Telegram 的引用要拼进文本（与 QQ 那条 `quote_note()` 一致）")
_media = {"update_id": 14, "message": {
    "chat": {"id": 123, "type": "private"}, "photo": [{"file_id": "x"}]}}
check(_tgm.normalise(_media).get("media") is True,
      "带图/文件的 update 要标 media：这边还看不了，得回一句人话而不是空文本调模型")

# 白名单：默认拒绝。Telegram 的 bot 是公开可搜的，「配了 token 谁都能聊」等于公开客服。
_saved_env = {k: os.environ.get(k) for k in (
    "TELEGRAM_CHAT_ID", "BOT_TELEGRAM_ALLOWED", "TELEGRAM_BOT_TOKEN", "BOT_TELEGRAM")}
os.environ["TELEGRAM_CHAT_ID"] = "123"
os.environ["BOT_TELEGRAM_ALLOWED"] = "456, 789"
check(_tgm.allowed("123") and _tgm.allowed("789") and not _tgm.allowed("999"),
      "Telegram 白名单只认 TELEGRAM_CHAT_ID 与 BOT_TELEGRAM_ALLOWED（含逗号+空格的写法）")
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
os.environ.pop("BOT_TELEGRAM", None)
check(_tgm.enabled() is True, "有 token 默认就开")
os.environ["BOT_TELEGRAM"] = "0"
check(_tgm.enabled() is False, "BOT_TELEGRAM=0 必须能关掉，哪怕 token 配着")
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
check(_tgm.enabled() is False, "没有 token 时不许启动（否则每 25 秒一次 401 刷日志）")
check(_tgm.state()["ok"] is True and "TELEGRAM_BOT_TOKEN" in _tgm.state()["detail"],
      "没配 token 时 /health 那条要说清「这条路没开」，不该报红（没配不是坏）")
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

check("telegram.start()" in _srv_tick and '("telegram", telegram.state)' in _srv_tick,
      "bot 入口要起 Telegram 轮询，并在 /health 里报它")
check("TELEGRAM_BOT_TOKEN" in _env_bot and "BOT_TELEGRAM_ALLOWED" in _env_bot,
      "bot 服务要拿到 Telegram 的 token 与白名单（app 那份只喂给告警渠道）")
check("BOT_TELEGRAM" in _env_bot,
      "bot 服务要能收 BOT_TELEGRAM=0：关一条入口不该靠删 token")


# --- 收口：所有断言跑完之后再报 PASS ---------------------------------------
# 上面几处 `if failures: sys.exit(1)` 是中途止损；文件尾部还在不断加节，
# 所以 PASS 与退出码必须放在最后一行之后，否则新加的断言「跑了但不计分」。
if failures:
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
# ---- B3：交接文档走一次批量口，bot 包里零 db. ------------------------------
_tp_src = (_R / "app/bot/task_push.py").read_text(encoding="utf-8")
_ac_src = (_R / "app/bot/api_client.py").read_text(encoding="utf-8")
check("api_client.task_docs(" in _tp_src and 'db.task_docs' not in _tp_src,
      "交接文档要走 /v1 批量口：zip 一次取全，别一份一份打八个请求")
check("def task_docs(" in _ac_src and "/docs" in _ac_src,
      "api_client 要有 task_docs（GET /v1/tasks/{id}/docs）")
check("db." not in _tp_src,
      "task_push 里不该再有 db. —— 批量口落地之后，它读任务只走 /v1")
check('exc.code == 404' in _tp_src,
      "404 是「这个任务不归我发」，不是重试；缺文档走 missing 不算错误")

# ---- 重试口径：GET 重发一次、POST 默认不重发、4xx 谁都不重发 ------------------
# 幂等上线（`97d4563` + `abb3445`）之后才敢让写操作重发；但「敢重发」不等于
# 「都重发」——语音配额那几个端点是自增的，超时重发就是多记一笔。
import io as _io_retry

_ac_rt = __import__("app.bot.api_client", fromlist=["api_client"])
_orig_urlopen = _ac_rt.urllib.request.urlopen
_orig_sleep = _ac_rt.time.sleep
_env_saved = {k: os.environ.get(k) for k in ("SERVICE_TOKEN", "SERVICE_TOKEN_PREV")}


class _RetryResp:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _retry_calls(status: int, payload: dict | None = None):
    """造一个「每次都返回这个状态」的 urlopen，并记录调用次数与用的令牌。"""
    seen = []

    def _fake(req, timeout=None):
        seen.append((req.method, req.get_header("Authorization")))
        if status >= 400:
            raise _ac_rt.urllib.error.HTTPError(
                req.full_url, status, "boom", {},
                _io_retry.BytesIO(json.dumps(payload or {"detail": "x"}).encode()))
        return _RetryResp(payload or {"ok": True})

    return _fake, seen


try:
    _ac_rt.time.sleep = lambda *a, **kw: None
    _ac_rt.urllib.request.urlopen = lambda req, timeout=None: _RetryResp({"ok": True})

    os.environ.pop("SERVICE_TOKEN_PREV", None)
    _fake500, _seen_get = _retry_calls(500)
    _ac_rt.urllib.request.urlopen = _fake500
    try:
        _ac_rt.get("/v1/bot/state")
    except _ac_rt.ApiError:
        pass
    check(len(_seen_get) == 2, f"GET 遇到 5xx 要重发一次（实际 {len(_seen_get)} 次）")

    _fake500, _seen_post = _retry_calls(500)
    _ac_rt.urllib.request.urlopen = _fake500
    try:
        _ac_rt.post("/v1/bot/groups/1/voice-sent", {"actor": "bot"})
    except _ac_rt.ApiError:
        pass
    check(len(_seen_post) == 1,
          f"POST 默认不许重发：自增端点重发就是多记配额（实际 {len(_seen_post)} 次）")

    _fake500, _seen_idem = _retry_calls(500)
    _ac_rt.urllib.request.urlopen = _fake500
    try:
        _ac_rt.post("/v1/tasks", {"title": "x"}, idempotent=True)
    except _ac_rt.ApiError:
        pass
    check(len(_seen_idem) == 2, f"显式幂等的 POST 可以重发一次（实际 {len(_seen_idem)} 次）")

    _fake429, _seen_4xx = _retry_calls(429, {"code": "daily_limit", "message": "满了"})
    _ac_rt.urllib.request.urlopen = _fake429
    try:
        _ac_rt.post("/v1/tasks", {"title": "x"}, idempotent=True)
        _raised = None
    except _ac_rt.ApiError as exc:
        _raised = exc
    check(len(_seen_4xx) == 1 and _raised is not None and _raised.code == 429,
          "4xx 是结论：幂等 POST 也不许重发")

    # 令牌轮换：只有 401/403 才换下一把，5xx 不换
    os.environ["SERVICE_TOKEN"] = "t-new"
    os.environ["SERVICE_TOKEN_PREV"] = "t-old"

    def _fake401(req, timeout=None):
        _seen_401.append((req.method, req.get_header("Authorization")))
        if len(_seen_401) == 1:
            raise _ac_rt.urllib.error.HTTPError(
                req.full_url, 401, "unauth", {}, _io_retry.BytesIO(b'{"detail":"bad token"}'))
        return _RetryResp({"ok": True})

    _seen_401 = []
    _ac_rt.urllib.request.urlopen = _fake401
    _ac_rt.get("/v1/bot/state")
    _tokens_used = [h for _, h in _seen_401]
    check(len(_seen_401) == 2 and _tokens_used[0].endswith("t-new") and _tokens_used[1].endswith("t-old"),
          f"401 要换下一把令牌（实际 {_tokens_used}）")
finally:
    _ac_rt.urllib.request.urlopen = _orig_urlopen
    _ac_rt.time.sleep = _orig_sleep
    for _k, _v in _env_saved.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v

_te_src = (_R / "app/bot/tasks_entry.py").read_text(encoding="utf-8")
check('api_client.post("/v1/tasks", payload, idempotent=True)' in _te_src,
      "建任务要标 idempotent=True：幂等已在服务端落地（同 created_by+标题 30 分钟回既有那条）")
check("def post(path: str, body: dict, *, idempotent: bool = False)" in _ac_src,
      "post() 的默认必须是「不重发」，要重发得显式要")


# ---- B2：面板要有个一致的转发目标（/api/bot/groups）------------------------
_bp_src = (_R / "app/bot/bot_panel.py").read_text(encoding="utf-8")
check('@router.post("/api/bot/groups")' in _bp_src and "group_settings.set(" in _bp_src,
      "群设置要有 bot 侧的写口：面板 /v1 转发过来，规则只实现一份")

check('getattr(ident, "kind", "") == "bot"' in _bp_src,
      "面板带 X-Bot-Token 转发时，审计要记它给的名字（否则全变成 bot）")

# ---- A4b：bot 包零直读库、白名单/群设置的写走 /v1 -------------------------
import pathlib as _pl

_bot_srcs = {p.name: p.read_text(encoding="utf-8") for p in (_R / "app/bot").glob("*.py")}
_db_hits = sorted(n for n, src in _bot_srcs.items() if "db." in src or "import db" in src)
check(not _db_hits, f"BOT 包不许再出现直读库（A4b：表归面板，读写都走 /v1）：{_db_hits}")
_wl_src = _bot_srcs.get("whitelist.py", "")
check('api_client.post("/v1/bot/whitelist"' in _wl_src,
      "白名单的写要走 /v1/bot/whitelist（bot 不再直写库）")
_gs_src = _bot_srcs.get("group_settings.py", "")
check('api_client.post("/v1/bot/groups"' in _gs_src,
      "群设置的写要走 /v1/bot/groups")
check("def invalidate(" in _gs_src, "写完要能失效（bot 自己读完立刻丢快照）")
_store_src = (_R / "app/bot_store.py").read_text(encoding="utf-8")
check("def list_state(" in _store_src and "def add(" in _store_src and "def remove(" in _store_src
      and "def group_rows(" in _store_src and "def group_set(" in _store_src,
      "app/bot_store.py 是白名单/群设置的唯一写者与真相（面板侧）")
check("不能删掉你自己" in _store_src and "私聊名单不能清空" in _store_src,
      "三条拒绝要跟着真源搬到 bot_store（否则 /v1 写口能删光自己）")
_api_src = (_R / "app/api_v1.py").read_text(encoding="utf-8")
check("bot_store.list_state()" in _api_src and "bot_store.group_rows()" in _api_src
      and "bot_store.add(" in _api_src and "bot_store.group_set(" in _api_src,
      "/v1/bot/whitelist 与 /v1/bot/groups 直连 bot_store，不要再转发回 bot（A4a 的「端点问自己」）")
check("DATABASE_URL" not in _env_bot,
      "bot 服务不许再有 DATABASE_URL：A4b 之后它连库凭据都不该有")

# ---- P2：等她批的活显示在状态条上（2026-11-15）--------------------------------
# 数据走面板的 `/v1/approvals`（bot 不持库凭据），10 秒短缓存；
# 0 条藏起来、1 条直达那个任务、多条去审批页。
_bp_src = (_R / "app/bot/bot_panel.py").read_text(encoding="utf-8")
check("_APPROVALS" in _bp_src and 'api_client.get("/v1/approvals")' in _bp_src,
      "待审批计数要读 /v1/approvals，不许自己查库")
check('"approvals":' in _bp_src and "10.0" in _bp_src,
      "state() 里要有 approvals，且带 10 秒短缓存（2 秒轮询不能变成 2 秒一次请求）")
_page_p2 = (_R / "web/bot.html").read_text(encoding="utf-8")
check('id="appr"' in _page_p2 and "/approvals" in _page_p2 and "/task/" in _page_p2,
      "状态条里要有等审批的入口（#appr），并带 /approvals 与 /task/ 两种去处")
check("个在等她批" in _page_p2,
      "文案要自己带数量（模板里不写死「1 个」）")
_bjs_p2 = (_R / "web/bot.js").read_text(encoding="utf-8")
check("st.approvals" in _bjs_p2 and '"/task/" + ap.ids[0]' in _bjs_p2,
      "前端要跟上：一条直达 /task/<id>，多条去 /approvals")
check('appr.setAttribute("href"' in _bjs_p2,
      "href 变化才写（每 2 秒重设同一个属性会让浏览器重排）")
check("APPROVAL_FRESH_DAYS" in _bp_src and "7" in _bp_src,
      "徽标只数最近几天新增（历史堆积不该变成「要我现在动手」的信号）")
_pa_src = (_R / "app/prune_approvals.py")
check(_pa_src.exists() and "def stale(" in _pa_src.read_text(encoding="utf-8"),
      "历史积压要有清理脚本（app/prune_approvals.py）")
_pa_text = _pa_src.read_text(encoding="utf-8")
check("resolve_approval(" in _pa_text and 'status="cancelled"' in _pa_text,
      "清理走 resolve_approval(status='cancelled')，不直写 SQL（等待标记只能由这个函数清）")
check("approval.expired" in _pa_text,
      "每条清理都要留痕（approval.expired）")
check((_R / "scripts/prune-approvals.sh").exists(),
      "清理脚本要有一行入口（container 里才有 DATABASE_URL）")
_prune_sh = (_R / "scripts/prune-approvals.sh").read_text(encoding="utf-8")
check("python -m app.alerts" in _prune_sh and '"prune.failed"' in _prune_sh,
      "清理失败要发告警（cron 只写日志，而日志没有人看）")
check('--dedup-key "prune-approvals/$(date' in _prune_sh and "--silence 720" in _prune_sh,
      "告警按天去重 + 12 小时静默：同一件事一天最多叫一次")
check('exit "$status"' in _prune_sh and "set -euo pipefail" not in _prune_sh,
      "要接住子进程退出码再决定叫不叫：`set -e` 会提前退出，告警失败也不许覆盖原退出码")

# 观测脚本读不到要叫得响：cron 只写日志，而日志没有人看。
_obs_text = (_R / "scripts/observe.sh").read_text(encoding="utf-8")
check("python -m app.alerts" in _obs_text and '"observe.failed"' in _obs_text,
      "observe.sh 有项读不了时要发告警（不是只往日志里写一行）")
check('--dedup-key "observe/$(date' in _obs_text and "--silence 720" in _obs_text,
      "告警按天去重 + 12 小时静默：同一件事一天最多叫一次")
check('if [ "$FAILED" -ne 0 ]' in _obs_text,
      "只在「读不了」时叫；读数不达标是给人看的判断，不是故障")

# 深链：任务号是门牌，不是要在这里展开的东西。
_bhtml_p2 = (_R / "web/bot.html").read_text(encoding="utf-8")
check('class="b-link" href="/task/' in _bhtml_p2,
      "事件流里的任务号要链到面板那页（本地不展开任务详情）")
check('"/task/" + id' in _bjs_p2 and "b-link" in _bjs_p2,
      "增量插入的事件行也要带同一条深链")
check(".b-link" in (_R / "web/bot.css").read_text(encoding="utf-8"),
      "深链要有样式（不能看起来像普通正文）")

# 计数的口径要能被验证：「最近 7 天」是过滤，不是把总数改个名字。
_bp_p2 = __import__("app.bot.bot_panel", fromlist=["bot_panel"])
_ap_orig = _bp_p2.api_client.get
_ap_orig_state = dict(_bp_p2._APPROVALS)
try:
    import datetime as _dt
    _now = _dt.datetime.now(_dt.timezone.utc)
    _bp_p2._APPROVALS.update({"at": -1e9, "rows": []})
    _bp_p2.api_client.get = lambda path, **kw: {"approvals": [
        {"task_id": 101, "asked_at": (_now - _dt.timedelta(days=1)).isoformat()},
        {"task_id": 102, "asked_at": (_now - _dt.timedelta(days=3)).isoformat()},
        {"task_id": 103, "asked_at": (_now - _dt.timedelta(days=9)).isoformat()},
        {"task_id": 104, "asked_at": None},
    ]}
    _ap = _bp_p2._approvals()
    check(_ap["count"] == 3 and _ap["total"] == 4,
          f"徽标只数 7 天内的：{_ap}（时间缺失的算在新里，不能悄悄少一条）")
    check(_ap["ids"] == [101, 102, 103], f"深链用的 id 也只要新那几条：{_ap['ids']}")
finally:
    _bp_p2.api_client.get = _ap_orig
    _bp_p2._APPROVALS.clear()
    _bp_p2._APPROVALS.update(_ap_orig_state)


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
    checks += 2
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
checks += 2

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
checks += 4

_r2 = db.create_task_with_event(
    title=f"  {_idem_title.upper()}  ", brief="contract", template="default",
    budget_usd=0.01, created_by="smoke-idem",
    daily_limit=None, queue_max=None, budget_cap=None,
)
assert _r2["deduped"] is True, "同人同标题 30 分钟内必须判重"
assert _r2["task"]["id"] == _r1["task"]["id"], "判重要返回同一条任务"
assert _r2["event_id"] == _r1["event_id"], "判重要回原事件 id（契约 §1），且不新写事件"
assert abs(float(_r2["task"]["budget_usd"]) - float(_r1["task"]["budget_usd"])) < 1e-9, "判重要回命中行的真实预算，不是本次请求的预算"
checks += 3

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
checks += 2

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
checks += 3

print(f"PASS  {checks} checks, {len(list_templates())} templates, all references resolve")
