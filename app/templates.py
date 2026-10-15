"""模板的加载与校验。

模板是**数据**，不是代码。这个模块的职责就是把「不是数据」的东西挡在门外：
未知字段、非法档位、未注册的钩子、hooks_file —— 一律拒。

字段白名单照规格 §9 抄：

    id / name / description
    stages[{id, name, replaces|extends, prompt, tier, gates, gates_extra, accept,
            loop{max_iter, budget_usd}}]
    gates_extra / approvals_extra / budget

一处**超出白名单的补充**（需要你确认）：`hooks`。规格 §11 冻结了
`HOOKS = ("setup","accept","on_complete")`，§9 也要求「钩子必须注册在 app/hooks.py，
模板只引用名字」，但白名单里没有任何字段可以承载这个名字。这里把 `hooks` 作为
模板级 / 阶段级的可选映射加回来（key ⊆ HOOKS，value = app/hooks.py 里注册的名字），
否则那三个钩子在数据上无处可挂。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .contract import HOOKS, TIERS
from .hooks import HOOK_REGISTRY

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
}
LOOP_KEYS = {"max_iter", "budget_usd"}


class TemplateError(ValueError):
    """模板不合法。永远在加载期抛，不在运行期。"""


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

        loop = stage.get("loop")
        if loop is not None:
            if not isinstance(loop, dict):
                raise TemplateError(f"{where}.loop: must be a mapping")
            unknown = set(loop) - LOOP_KEYS
            if unknown:
                raise TemplateError(f"{where}.loop: unknown key(s) {sorted(unknown)}")

        _check_hooks(stage.get("hooks"), f"{where}.hooks")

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
