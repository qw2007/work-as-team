"""模板的加载与校验。

模板是**数据**，不是代码。这个模块的职责就是把「不是数据」的东西挡在门外：
未知字段、非法档位、未注册的钩子、hooks_file —— 一律拒。

字段白名单照规格 §9 抄：

    id / name / description
    stages[{id, name, replaces|extends, prompt, tier, gates, gates_extra, accept,
            loop{max_iter, budget_usd, max_cost_usd}, workspace{rw[], ro[]}}]
    gates_extra / approvals_extra / budget

两处**超出白名单的补充**（都需要你确认）：

- `hooks`。规格 §11 冻结了 `HOOKS = ("setup","accept","on_complete")`，§9 也要求
  「钩子必须注册在 app/hooks.py，模板只引用名字」，但白名单里没有任何字段可以承载
  这个名字。这里把 `hooks` 作为模板级 / 阶段级的可选映射加回来（key ⊆ HOOKS，
  value = app/hooks.py 里注册的名字），否则那三个钩子在数据上无处可挂。
- `workspace`。规格 §3.10（L256–L263）把每个角色的读写范围写成了散文，L265 的冻结
  修正又要求它落成「`:ro`/`:rw` 挂载矩阵」，§13 缝 3 要求「每个盒子一行」。这三句话
  合起来只能是一个阶段级的字段 —— 否则矩阵就得写进 Python，加阶段要改代码。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .contract import HOOKS, TIERS
from .hooks import HOOK_REGISTRY
from . import commands as commands_registry
from . import gates as gates_registry
from . import registry
from . import tools as tools_registry

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# 模板名的合法形状。与文件名一一对应，所以不允许路径分隔符、不允许 `..`。
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

TOP_KEYS = {
    "id",
    "name",
    "description",
    "stages",
    "gates_extra",
    "approvals_extra",
    "budget",
    "hooks",
    "auto_approve",
}
STAGE_KEYS = {
    "id",
    "name",
    "replaces",
    "extends",
    "prompt",
    "tier",
    "gates",
    "gates_extra",
    "accept",
    "loop",
    "hooks",
    "workspace",
    "review",
    "max_tokens",
    "approve",
    "tools",
    "commands",
    "checks",
    "verify",
    "agent",
}
LOOP_KEYS = {"max_iter", "budget_usd", "max_cost_usd"}

# 阶段能用哪些工具：名字的唯一来源是 app/tools.py 的注册表。
# 阶段模板只能引用 scope=stage 的工具：规划者那七件（scope=planner）给了阶段执行器，
# 等于让干活的人自己改计划、自己建子任务。
TOOL_NAMES = {
    name for name, spec in tools_registry.TOOLS.items() if spec.get("scope", "stage") == "stage"
}
# 阶段执行器：单轮 / 自研工具循环 / DSH 会话。缺省是 `llm`（老行为）。
AGENT_KINDS = {"llm", "agent", "dsh"}
WORKSPACE_KEYS = {"rw", "ro"}

# 工作区目录名的合法形状：一级目录名，没有分隔符、没有 `..`。
DIR_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class TemplateError(ValueError):
    """模板不合法。永远在加载期抛，不在运行期。"""


def _gate_ids() -> list[str]:
    """gates.yaml 里登记的门禁 id。模板写 checks 时只允许点名这些。"""
    return sorted(g["id"] for g in gates_registry.load()["gates"])


def _check_hooks(value: Any, where: str) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise TemplateError(f"{where}: must be a mapping of hook -> registered name")
    for hook, name in value.items():
        if hook not in HOOKS:
            raise TemplateError(f"{where}: unknown hook {hook!r}, allowed {HOOKS}")
        if not isinstance(name, str) or name not in HOOK_REGISTRY:
            raise TemplateError(
                f"{where}.{hook}: {name!r} is not registered in app/hooks.py "
                f"(registered: {sorted(HOOK_REGISTRY)})"
            )


def _check_workspace(value: Any, where: str) -> None:
    """阶段的工作区声明：`{rw: [...], ro: [...]}`，值都是**一级目录名**。

    这里真正挡的是路径。`../` 或 `/etc` 一旦漏过去，模板文件就获得了「决定挂宿主
    上哪个目录」的权力 —— 而模板是数据，数据不该有这个权力。
    """
    if value is None:
        return
    if not isinstance(value, dict):
        raise TemplateError(f"{where}: must be a mapping of rw/ro -> list of directory names")

    unknown = set(value) - WORKSPACE_KEYS
    if unknown:
        raise TemplateError(f"{where}: unknown key(s) {sorted(unknown)}, allowed {sorted(WORKSPACE_KEYS)}")

    for mode, dirs in value.items():
        if dirs is None:
            continue
        if not isinstance(dirs, list):
            raise TemplateError(f"{where}.{mode}: must be a list of directory names")
        for name in dirs:
            if not isinstance(name, str) or not DIR_RE.match(name):
                raise TemplateError(
                    f"{where}.{mode}: {name!r} 不是一级目录名（要匹配 {DIR_RE.pattern!r}）"
                    f"—— 工作区只能是任务目录下的一级子目录，不允许路径分隔符或 .."
                )

    both = set(value.get("rw") or []) & set(value.get("ro") or [])
    if both:
        raise TemplateError(f"{where}: {sorted(both)} 同时出现在 rw 和 ro 里")


def validate(doc: Any, *, source: str = "<memory>") -> dict:
    """校验一份模板文档并原样返回。不合法就抛 TemplateError。"""
    if not isinstance(doc, dict):
        raise TemplateError(f"{source}: template must be a mapping")

    # §9 特别点名的一条：模板不能加载任意代码。给出针对性报错，而不是笼统的未知字段。
    if "hooks_file" in doc:
        raise TemplateError(
            f"{source}: hooks_file is forbidden — hooks must be registered in app/hooks.py, "
            "a template may only reference their names (§9)"
        )

    unknown = set(doc) - TOP_KEYS
    if unknown:
        raise TemplateError(f"{source}: unknown top-level key(s) {sorted(unknown)}")

    for key in ("id", "name"):
        if not isinstance(doc.get(key), str) or not doc[key]:
            raise TemplateError(f"{source}: {key!r} is required and must be a non-empty string")

    if "auto_approve" in doc and not isinstance(doc["auto_approve"], bool):
        raise TemplateError(f"{source}: 'auto_approve' must be true/false")

    stages = doc.get("stages")
    if stages is None:
        raise TemplateError(f"{source}: 'stages' is required (an empty list means 'main line as-is')")
    if not isinstance(stages, list):
        raise TemplateError(f"{source}: 'stages' must be a list")

    seen: set[str] = set()
    for i, stage in enumerate(stages):
        where = f"{source}: stages[{i}]"
        if not isinstance(stage, dict):
            raise TemplateError(f"{where}: must be a mapping")
        unknown = set(stage) - STAGE_KEYS
        if unknown:
            raise TemplateError(f"{where}: unknown key(s) {sorted(unknown)}")

        sid = stage.get("id")
        if not isinstance(sid, str) or not sid:
            raise TemplateError(f"{where}: 'id' is required and must be a non-empty string")
        if sid in seen:
            raise TemplateError(f"{where}: duplicate stage id {sid!r}")
        seen.add(sid)

        tier = stage.get("tier", "code-cheap")
        if tier not in TIERS:
            raise TemplateError(f"{where}: tier {tier!r} not in {TIERS}")

        for key in ("replaces", "extends"):
            target = stage.get(key)
            if target is not None and not isinstance(target, list):
                raise TemplateError(f"{where}.{key}: must be a list of stage ids")

        gates = stage.get("gates")
        if gates is not None and not isinstance(gates, list):
            raise TemplateError(f"{where}.gates: must be a list of gate ids")

        prompt = stage.get("prompt")
        if prompt is not None:
            if not isinstance(prompt, str) or not prompt.endswith(".md"):
                raise TemplateError(f"{where}.prompt: must be a path ending in .md")
            if prompt.startswith("/") or ".." in Path(prompt).parts:
                raise TemplateError(f"{where}.prompt: must be a relative path inside the repo")
            # ponytail: 这里只检查形状，不检查文件是否存在。prompts/<stage>.md 与
            # spans.prompt_sha256 是 D4 的活（§8 第 12 条），到那时再加存在性检查。

        # 可选的自定义评审提示词：模板可以给 Q8 换一把卡尺（路径规则与 prompt 相同）。
        # 动机：kaggle 模板的评审把「文档里没给公式出处」判成 fail，连烧两轮钱；
        # 卡尺该由「这个阶段的验收标准」决定，而不是用一把通用尺量所有文档。
        review = stage.get("review")
        if review is not None:
            if not isinstance(review, str) or not review.endswith(".md"):
                raise TemplateError(f"{where}.review: must be a path ending in .md")
            if review.startswith("/") or ".." in Path(review).parts:
                raise TemplateError(f"{where}.review: must be a relative path inside the repo")

        loop = stage.get("loop")
        if loop is not None:
            if not isinstance(loop, dict):
                raise TemplateError(f"{where}.loop: must be a mapping")
            unknown = set(loop) - LOOP_KEYS
            if unknown:
                raise TemplateError(f"{where}.loop: unknown key(s) {sorted(unknown)}")
            cap = loop.get("max_cost_usd")
            if cap is not None:
                try:
                    cap = float(cap)
                except (TypeError, ValueError):
                    raise TemplateError(f"{where}.loop.max_cost_usd: must be a number")
                if not (0.001 <= cap <= 100):
                    raise TemplateError(
                        f"{where}.loop.max_cost_usd: must be within 0.001..100 (got {cap})"
                    )

        # 单次调用的输出上限。默认值在 app/agent.py，这里是「这个阶段胃口多大」的
        # 覆盖项：推理档的思考与产出共用同一个预算，它的天花板比对话档高，所以
        # 一个全局常数只能二选一。上限写死的理由：超过它就不是「预算不够」而是
        # 配置写错了，该在加载模板时拒绝，而不是等网关报 400 才发现。
        budget = stage.get("max_tokens")
        if budget is not None:
            if not isinstance(budget, int) or isinstance(budget, bool):
                raise TemplateError(f"{where}.max_tokens: must be an integer")
            if not 1 <= budget <= 32768:
                raise TemplateError(f"{where}.max_tokens: must be within 1..32768")

        # 阶段内可用工具（`work-as-team-plan-design/docs/target-agentification.md` A 步）。不写 = 空 = 单轮，
        # 行为和以前完全一样；名字写错在这里就拒——静默跳过会让「我给了它 grep」
        # 变成「它其实只有两个工具」，而现场看起来像模型不会用工具。
        wanted_tools = stage.get("tools")
        if wanted_tools is not None:
            if not isinstance(wanted_tools, list):
                raise TemplateError(f"{where}.tools: must be a list of tool names")
            for name in wanted_tools:
                if not isinstance(name, str) or name not in TOOL_NAMES:
                    raise TemplateError(
                        f"{where}.tools: unknown tool {name!r}, allowed {sorted(TOOL_NAMES)}"
                    )

        # 谁来干活：`llm`（单轮，缺省）/ `agent`（自研工具循环）/ `dsh`（DSH 会话）。
        # 写错在这里拒：`dsh-runner` 没起来时，运行期只会得到一次「调不通」的失败。
        executor = stage.get("agent")
        if executor is not None and executor not in AGENT_KINDS:
            raise TemplateError(
                f"{where}.agent: unknown executor {executor!r}, allowed {sorted(AGENT_KINDS)}"
            )

        _check_hooks(stage.get("hooks"), f"{where}.hooks")
        _check_workspace(stage.get("workspace"), f"{where}.workspace")

        # run / check 两件工具「能跑什么」也由模板决定：命令名要登记在
        # config/commands.yaml，门禁 id 要真实存在。写错在加载期就拒——运行期才发现
        # 会变成一次白花钱的失败回合。
        for key, lookup, allowed_hint in (
            ("commands", commands_registry.available, "config/commands.yaml"),
            ("checks", _gate_ids, "config/gates.yaml"),
        ):
            names = stage.get(key)
            if names is None:
                continue
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise TemplateError(f"{where}.{key}: must be a list of names")
            known = set(lookup())
            for name in names:
                if name not in known:
                    raise TemplateError(
                        f"{where}.{key}: unknown name {name!r}, see {allowed_hint}（可用 {sorted(known)}）"
                    )
            if key == "commands" and names and "run" not in (stage.get("tools") or []):
                raise TemplateError(
                    f"{where}: commands 给了名称但 tools 里没有 run —— 两张表得一起写"
                )
            if key == "checks" and names and "check" not in (stage.get("tools") or []):
                raise TemplateError(
                    f"{where}: checks 给了名称但 tools 里没有 check —— 两张表得一起写"
                )

        # 阶段出口的黑盒验收（`work-as-team-plan-design/docs/human-role-and-escalation.md` §1 的 C）。
        # 只允许引用 `config/commands.yaml` 里的命令：验收是「在沙箱里跑一个外部给定的
        # 脚本，退出码说了算」，不给模型新开一条自己能写、自己能判的通道。
        # 键名用 `verify` 而不是 `accept`：`accept` 在模板里已经是「验收标准的一段话」
        # （`accept: 目标、验收标准…`，会进提示词），两个含义共用一词早晚出事。
        verify = stage.get("verify")
        if verify is not None:
            where_a = f"{where}.verify"
            if not isinstance(verify, dict):
                raise TemplateError(f"{where_a}: must be a mapping {{name, expect_exit}}")
            unknown = set(verify) - {"name", "expect_exit"}
            if unknown:
                raise TemplateError(f"{where_a}: unknown key(s) {sorted(unknown)}")
            name = verify.get("name")
            if not isinstance(name, str) or name not in set(commands_registry.available()):
                raise TemplateError(
                    f"{where_a}.name: unknown command {name!r}, see config/commands.yaml"
                    f"（可用 {sorted(commands_registry.available())}）"
                )
            want = verify.get("expect_exit", 0)
            if not isinstance(want, int) or isinstance(want, bool) or not 0 <= want <= 255:
                raise TemplateError(f"{where_a}.expect_exit: must be an int within 0..255")

        # 阶段出口的人工审批点（§3.1 的 HG1/HG2/HG3/HG5）。只允许挂「本阶段的
        # 那一个」人工盒子：HG1 只能挂在阶段 1 的出口，HG5 只能挂在阶段 6。
        # HG4 不走这条路——它在 Q9 之后的分支里（高风险才转人），由门禁循环触发。
        approve = stage.get("approve")
        if approve is not None:
            if not isinstance(approve, str) or not approve:
                raise TemplateError(f"{where}.approve: must be a non-empty box id")
            try:
                box = registry.by_id(approve)
            except KeyError:
                raise TemplateError(f"{where}.approve: {approve!r} is not a box") from None
            if box.kind != "human":
                raise TemplateError(
                    f"{where}.approve: {approve!r} is a {box.kind} box, not human"
                )
            if box.stage != i + 1:
                raise TemplateError(
                    f"{where}.approve: {approve!r} belongs to stage {box.stage}, "
                    f"not {i + 1}"
                )

    _check_hooks(doc.get("hooks"), f"{source}.hooks")
    return doc


def load_template(name: str) -> dict:
    """按名字加载模板。

    D3 起 `name` 会来自 HTTP 请求体（「发 hello 任务」按钮选模板），所以这里
    有一道名字闸：模板名只能是 `[a-z0-9_-]`。没有它，`../` 会让 `TEMPLATES_DIR /`
    变成一次目录穿越——即使后面 validate 恰好把它拒了，那也不是靠设计挡住的。
    """
    if not NAME_RE.match(name):
        raise TemplateError(f"template name must match {NAME_RE.pattern!r}, got {name!r}")
    path = TEMPLATES_DIR / f"{name}.yaml"
    if not path.is_file():
        raise TemplateError(f"template {name!r} not found at {path}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    return validate(doc, source=name)


def list_templates() -> list[str]:
    return sorted(p.stem for p in TEMPLATES_DIR.glob("*.yaml"))


def stage_ids(doc: dict) -> list[str]:
    return [s["id"] for s in doc.get("stages") or []]


def edges(doc: dict) -> list[tuple[str, str]]:
    """阶段之间的内部边：相邻两段连一条 `(前, 后)`。

    现在模板是线性顺序，所以边就是相邻对（长度 = 阶段数 - 1）。把它抽出来是
    为了让「谁接谁」只有一处推导——P1 的图校验、P2 的并行边都从这里长出来，
    而不是各自再写一遍 `stages[i+1]`。
    """
    ids = stage_ids(doc)
    return list(zip(ids, ids[1:]))


def next_stage_id(doc: dict, stage_id: str, *, ids: list[str] | None = None) -> str | None:
    """`stage_id` 的下一个阶段 id；走到最后一个阶段返回 None。

    `ids` 是调用方的可见阶段表（`stage_scope` 过滤后的那几条）。给了它就在边上
    跳过不可见的阶段——子任务只跑自己那几段时，`goal` 的后继是 `dev` 而不是
    `design`。不给则按模板全表走。

    查不到的 id 直接抛——**返回第一个阶段是错的**：那会把一次状态错乱变成
    「从头再跑一遍」，而且账本上看起来像是正常推进。
    """
    succ = dict(edges(doc))
    if stage_id not in stage_ids(doc):
        raise TemplateError(f"stage {stage_id!r} not in template {doc.get('id')!r}")
    allow = set(ids) if ids is not None else None
    cur = stage_id
    while cur in succ:
        cur = succ[cur]
        if allow is None or cur in allow:
            return cur
    return None
