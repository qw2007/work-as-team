"""阶段内工具：让模型自己看文件、改文件、跑白名单命令、跑一条门禁自检。

与 `app/registry.py` 同一条纪律：**一条工具一条记录，加工具就是加一行**，
不在阶段代码里临时长 if。这个文件只做四件事：声明工具、把参数落到任务目录、
把会起容器的两件（run/check）转给 `sandbox` / `gates`、把输出裁到能进上下文的长度。

工具分四类，边界各不相同：

- **读**（read_file / list_files / grep）：只读任务目录，路径必须相对、不含 `..`；
- **写**（write_file / patch）：只写任务目录，且**必须先读过**——同名文件没读过就
  拒写。理由不是洁癖：模型看不到的那份内容里可能正躺着上一轮的结论，覆盖掉它
  比多一次 read_file 贵得多。写盘仍然受 worker 的读写矩阵约束（`_materialise`），
  工具只负责「任务目录内」，不负责「这个阶段允许写」；
- **跑**（run）：只跑 `config/commands.yaml` 登记过的命令，参数只能追加、不过 shell；
- **自检**（check）：**只读地跑一条门禁**，把 pass/fail 与输出给模型看，好让它自己
  发现要失败；它不写 events/gates 表，也不算「过了门禁」——那仍然是 `gates.run` 的活。

安全边界（四条，少一条就成了任意文件/任意命令）：
1. 路径必须是相对路径、不含 `..`；解析后用 `resolve()` 再确认仍在任务目录内；
2. 单次输出截断（`TOOL_OUTPUT_LIMIT`），中段丢掉的写清楚；
3. 二进制不读（含 NUL 就当二进制），避免把半张图片喂进上下文；
4. run/check 需要的上下文（任务号、挂载、允许的命令）由 worker 通过 `ctx` 传进来，
   工具自己不猜——没有 ctx 的 run/check 直接拒绝，而不是悄悄降级成「跑不了」。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

from . import notes, plan as plan_mod

DEFAULT_OUTPUT_LIMIT = 8000
MAX_LIST_ENTRIES = 200
MAX_GREP_MATCHES = 50
MAX_SCAN_BYTES = 2 * 1024 * 1024
MAX_WRITE_BYTES = 256 * 1024

# 这一次进程里「读过的文件」。写盘前拿它当闸：没读过就不许覆盖已存在的内容。
# 进程级而不是阶段级，是刻意的——模型在上一轮读过、这一轮还想改，是正常用法。
_SEEN: set[str] = set()


def seen_paths() -> set[str]:
    """给测试与排错看：当前进程记住了哪些读过/写过的路径。"""
    return set(_SEEN)


def output_limit() -> int:
    """单次工具输出给模型的字节上限。`TOOL_OUTPUT_LIMIT=0` 表示不截断（只给排错用）。"""
    raw = os.environ.get("TOOL_OUTPUT_LIMIT")
    try:
        limit = int(raw) if raw not in (None, "") else DEFAULT_OUTPUT_LIMIT
    except (TypeError, ValueError):
        return DEFAULT_OUTPUT_LIMIT
    return max(0, limit)


def clip(text: str) -> str:
    """截断到上限，保留头部与尾部，并把「中间丢了」写在明面上。

    只保留头部会让模型以为文件到那里就结束了；只保留尾部会丢掉上下文。
    两头加一句标记是唯一能让它知道自己看到的不是全部的做法。
    """
    limit = output_limit()
    if limit == 0 or len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    dropped = len(text) - limit
    return (
        f"{text[:head]}\n\n…（此处省略 {dropped} 字符，输出上限 {limit}）…\n\n"
        f"{text[-tail:]}"
    )


def _resolve(root: Path, rel: str) -> Path:
    """把模型给的相对路径解析成任务目录内的绝对路径，越界就抛。

    先看形状（绝对路径、`..`、空串），再解析符号链接后复查前缀——
    只做前者时，一个指向外面的符号链接就绕过去了。
    """
    raw = (rel or "").strip().replace("\\", "/")
    parts = [p for p in raw.split("/") if p]
    if not raw or raw.startswith("/") or ".." in parts or "." in parts:
        raise ValueError(f"路径必须是任务目录内的相对路径：{rel!r}")
    base = root.resolve()
    target = (base / "/".join(parts)).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"路径越界（解析后不在任务目录内）：{rel!r}")
    return target


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    if b"\x00" in data[:4096]:
        raise ValueError(f"{path.name} 看起来是二进制文件，我不读它")
    return data.decode("utf-8", "replace")


def read_file(args: dict[str, Any], root: Path) -> str:
    path = _resolve(root, str(args.get("path") or ""))
    if not path.is_file():
        raise ValueError(f"没有这个文件：{args.get('path')}")
    text = _read_text(path)
    _SEEN.add(str(path))
    if args.get("offset") or args.get("limit"):
        lines = text.splitlines()
        start = max(0, int(args.get("offset") or 0))
        count = int(args.get("limit") or 0) or len(lines)
        text = "\n".join(lines[start:start + count]) + "\n"
    return clip(text)


def list_files(args: dict[str, Any], root: Path) -> str:
    base = _resolve(root, str(args.get("path") or ".")) if args.get("path") else root.resolve()
    if not base.is_dir():
        raise ValueError(f"没有这个目录：{args.get('path')}")
    rows: list[str] = []
    for item in sorted(base.rglob("*")):
        rel = item.relative_to(root.resolve()).as_posix()
        if rel.startswith(".git/") or "/.git/" in rel:
            continue
        rows.append(rel + ("/" if item.is_dir() else ""))
        if len(rows) >= MAX_LIST_ENTRIES:
            rows.append(f"…（只列前 {MAX_LIST_ENTRIES} 项）")
            break
    return clip("\n".join(rows) or "（空目录）")


def grep(args: dict[str, Any], root: Path) -> str:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        raise ValueError("pattern 不能为空")
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"正则不合法：{exc}") from exc
    scope = _resolve(root, str(args["path"])) if args.get("path") else root.resolve()
    targets = [scope] if scope.is_file() else sorted(scope.rglob("*"))
    hits: list[str] = []
    for item in targets:
        if not item.is_file() or ".git/" in item.as_posix():
            continue
        try:
            if item.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = _read_text(item)
        except (OSError, ValueError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                hits.append(f"{item.relative_to(root.resolve()).as_posix()}:{lineno}: {line.strip()[:200]}")
                if len(hits) >= MAX_GREP_MATCHES:
                    hits.append(f"…（只列前 {MAX_GREP_MATCHES} 处）")
                    return clip("\n".join(hits))
    return clip("\n".join(hits) or "（没有匹配）")


def _guard_overwrite(path: Path) -> None:
    """覆盖已有内容前必须读过它。新建文件不受这条限制。"""
    if path.exists() and path.is_file() and str(path) not in _SEEN:
        raise ValueError(
            f"{path.name} 已经存在，但这次会话没有读过它。先用 read_file 看一眼再改"
            "（覆盖别人写的结论比多读一次贵）"
        )


def write_file(args: dict[str, Any], root: Path) -> str:
    path = _resolve(root, str(args.get("path") or ""))
    if "content" not in args:
        raise ValueError("content 不能为空；要建空文件就传空字符串")
    text = str(args["content"])
    raw = text.encode("utf-8")
    if len(raw) > MAX_WRITE_BYTES:
        raise ValueError(f"单次写入上限 {MAX_WRITE_BYTES} 字节，这次是 {len(raw)}")
    _guard_overwrite(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    _SEEN.add(str(path))
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    return f"已写入 {path.relative_to(root.resolve()).as_posix()}（{len(raw)} 字节，{lines} 行）"


def patch(args: dict[str, Any], root: Path) -> str:
    path = _resolve(root, str(args.get("path") or ""))
    old = str(args.get("old") or "")
    new = str(args.get("new") or "")
    if not old:
        raise ValueError("old 不能为空：整文件覆盖请用 write_file")
    if not path.is_file():
        raise ValueError(f"没有这个文件：{args.get('path')}")
    _guard_overwrite(path)
    text = _read_text(path)
    hits = text.count(old)
    if hits == 0:
        raise ValueError(f"没找到要替换的原文（{len(old)} 字符）。先 read_file 确认它还在")
    if hits > 1:
        raise ValueError(f"要替换的原文出现了 {hits} 次，不唯一；把 old 写长一点")
    out = text.replace(old, new, 1)
    raw = out.encode("utf-8")
    if len(raw) > MAX_WRITE_BYTES:
        raise ValueError(f"改完之后超过单文件上限 {MAX_WRITE_BYTES} 字节")
    path.write_bytes(raw)
    _SEEN.add(str(path))
    return f"已改 {path.relative_to(root.resolve()).as_posix()}（换掉 {len(old)} 字符，写入 {len(new)} 字符）"


def delegate(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> tuple[str, bool]:
    """把 brief 交给一个独立上下文的评审，只回 JSON。

    入口是 worker/agent 注入的 `ctx["delegate"]`：工具层不该知道怎么调模型。
    """
    fn = (ctx or {}).get("delegate")
    if not callable(fn):
        raise ValueError("delegate 需要 worker 注入子代理入口，这里没有")
    role = str(args.get("role") or "review")
    brief = str(args.get("brief") or "").strip()
    if not brief:
        raise ValueError("brief 不能为空：它看不见你的对话，写清要评什么、依据在哪")
    text, cost = fn(role, brief)
    body = clip(text)
    bad = body.lstrip().startswith("{\"error\"") or '"error"' in body[:60]
    return (f"{body}\n\n（独立评审花费 ${cost:.4f}）", bad)



def _sandbox_ctx(ctx: dict[str, Any] | None, what: str) -> dict[str, Any]:
    if not ctx or not ctx.get("task_id") or not ctx.get("mounts"):
        raise ValueError(f"{what} 需要 worker 传入任务上下文（任务号与挂载），这里没有")
    return ctx


def run(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> tuple[str, bool]:
    """跑一条白名单命令。返回 `(文本, 是否失败)`；退出码非 0 算失败但不算异常。"""
    from . import commands as commands_mod, sandbox

    ctx = _sandbox_ctx(ctx, "run")
    name = str(args.get("command") or "")
    allowed = list(ctx.get("allowed_commands") or [])
    if name not in allowed:
        raise ValueError(
            f"这个阶段没有允许的命令 {name!r}；本阶段允许：{allowed or '（无）'}"
            "—— 要加命令先改模板的 commands 字段与 config/commands.yaml"
        )
    extra = args.get("args") or []
    if not isinstance(extra, list):
        raise ValueError("args 必须是字符串列表")
    argv, spec_timeout = commands_mod.build(name, [str(a) for a in extra])
    timeout = min(spec_timeout, int(ctx.get("timeout") or spec_timeout))
    got = sandbox.run(ctx["task_id"], ctx["mounts"], command=argv, timeout=timeout)
    code = got.get("exit_code")
    body = (
        f"命令 {name} 退出码 {code}（{got.get('seconds', 0):.1f}s，上限 {timeout}s）\n"
        + clip(str(got.get("output") or "（没有输出）"))
    )
    return body, code != 0


def check(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> tuple[str, bool]:
    """只读地跑一条门禁，把结果给模型看。不记账、不算「过了」。"""
    from . import gates as gates_mod

    ctx = _sandbox_ctx(ctx, "check")
    gate_id = str(args.get("gate") or "")
    allowed = list(ctx.get("allowed_checks") or [])
    if gate_id not in allowed:
        raise ValueError(
            f"这个阶段没有允许的自检 {gate_id!r}；本阶段允许：{allowed or '（无）'}"
        )
    spec = gates_mod.gate(gate_id)
    got = gates_mod.run_one(spec, task_id=ctx["task_id"], mounts=ctx["mounts"])
    return (
        f"自检 {gate_id} → {got.get('result')}（退出码 {got.get('exit_code')}）\n"
        + clip(str(got.get("output") or "（没有输出）")),
        got.get("result") == "fail",
    )



def finish(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    """声明「本阶段的工具活干完了」。

    它不是「交付完成」——交付物还是模型在最后一轮里写的正文；它的作用是
    **提前结束工具循环**，把剩下的轮次让给写文档。没有它，模型会在轮次上限
    那里被强制收尾，而那一次收尾往往来不及把刚跑出来的数写进文档（P1 实测：
    被截断的那几轮都是「还在读/还在跑」）。
    """
    if ctx is None:
        return ("缺少任务上下文：finish 需要在 worker 里跑。", True)
    ctx["finished"] = True
    left = str(args.get("summary") or "").strip()
    tail = f"（你写的收尾说明：{left}）" if left else ""
    return f"收到：本阶段工具活到此为止{tail}。接下来只写交付物，不要再调工具。"


def _planner(args: dict[str, Any], ctx: dict[str, Any] | None):
    """规划者工具的公共前置：拿不到规划上下文就明确报错，而不是静默返回空。"""
    if ctx is None or not isinstance(ctx.get("plan"), dict):
        return None, "缺少规划上下文：这些工具只在规划会话里可用。"
    return ctx["plan"], None


def read_brief(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    task = st["task"]
    out = [f'# 任务 #{task["id"]}：{task["title"]}', "", "## 简报", task.get("brief") or "（空）"]
    contract = notes.read(notes.contract_path(st["task_dir"])) if st.get("task_dir") else ""
    if contract:
        out += ["", "## 契约（notes/contract.md）", contract]
    return "\n".join(out)


def read_memory(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    text = notes.read(notes.memory_path(st["task_dir"])) if st.get("task_dir") else ""
    return text or "（memory 还是空的：这一单没有踩过的坑被记下来）"


def list_templates(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    # 延迟导入：`app/templates.py` 反过来要读 `tools.TOOLS` 做白名单，
    # 模块级互相导入会在 `python -c "import app.tools"` 时就死锁。
    from . import templates as templates_mod

    rows = []
    for tid in templates_mod.list_templates():
        doc = templates_mod.load_template(tid)
        stages = " → ".join(
            f'{s["id"]}（{s.get("name") or s["id"]}，门禁 {",".join(s.get("gates") or []) or "无"}）'
            for s in doc.get("stages") or []
        )
        rows.append(f"- {tid}：{stages}")
    return "\n".join(rows)


def create_subtask(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    drafts = st.setdefault("drafts", [])
    drafts.append({
        "title": str(args.get("title") or "").strip(),
        "brief": str(args.get("brief") or "").strip(),
        "stages": list(args.get("stages") or []),
        "budget": args.get("budget"),
    })
    return (
        f'记下第 {len(drafts)} 个子任务草稿：{drafts[-1]["title"] or "（还没标题）"}。'
        "草稿不会立刻建任务——set_plan 一次性校验并落库，所以现在还来得及改。"
    )


def set_plan(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    raw = args.get("plan")
    if raw is None and st.get("drafts"):
        raw = {"subtasks": st["drafts"], "notes": args.get("notes") or ""}
    if isinstance(raw, str):
        import json as _json

        try:
            raw = _json.loads(raw)
        except ValueError as exc:
            return (f"plan 不是合法 JSON：{exc}", True)
    try:
        plan = plan_mod.validate(
            raw,
            template=st["template"],
            budget_usd=st["budget_usd"],
            spent_usd=st.get("spent_usd") or 0.0,
            planner_cost=st.get("planner_cost") or 0.0,
            allocated_usd=st.get("allocated_usd") or 0.0,
        )
    except plan_mod.PlanError as exc:
        return (f"plan 不合法：{exc}", True)
    persist = st.get("persist")
    if persist is None:
        return ("缺少落库入口：set_plan 需要在规划会话里跑。", True)
    created = persist(plan) or []
    st["plan"] = plan
    st["saved"] = True
    st["drafts"] = []
    ids = "、".join(f"#{i}" for i in created)
    return f"规划已落库：{plan_mod.summarize(plan)}；建好的子任务 {ids or '（无）'}。"


def ask_human(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    question = str(args.get("question") or "").strip()
    if not question:
        return ("question 不能为空", True)
    st["asked"] = question
    return (
        f"问题已记下：{question}\n"
        "任务会停在等人回答这一步；人回答之前不要再调工具。"
    )


def finish_plan(args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None) -> str:
    st, err = _planner(args, ctx)
    if err:
        return (err, True)
    st["note"] = str(args.get("note") or "").strip()
    st["finished"] = True
    if not st.get("saved"):
        return ("记下了收尾说明。但还没有 set_plan——规划不落库等于没规划。", True)
    return "规划到此结束。"


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


TOOLS: dict[str, dict[str, Any]] = {
    "read_file": {
        "title": "读一个文本文件",
        "kind": "read",
        "description": "读任务目录里的一个文件。path 是相对任务目录的路径，例如 src/main.py。",
        "schema": _schema(
            {
                "path": {"type": "string", "description": "相对路径"},
                "offset": {"type": "integer", "description": "从第几行开始（0 起，可不填）"},
                "limit": {"type": "integer", "description": "读多少行（可不填）"},
            },
            ["path"],
        ),
        "run": read_file,
    },
    "list_files": {
        "title": "列出目录",
        "kind": "read",
        "description": "列出任务目录（或其中某个子目录）下的文件与目录。",
        "schema": _schema({"path": {"type": "string", "description": "相对路径，可不填"}}, []),
        "run": list_files,
    },
    "grep": {
        "title": "正则搜索",
        "kind": "read",
        "description": "在任务目录里按正则搜索行，返回 文件:行号: 内容。",
        "schema": _schema(
            {
                "pattern": {"type": "string", "description": "Python 正则"},
                "path": {"type": "string", "description": "限定文件或目录，可不填"},
            },
            ["pattern"],
        ),
        "run": grep,
    },
    "write_file": {
        "title": "写一个文件（新建或整份覆盖）",
        "kind": "write",
        "description": (
            "在任务目录里写文件：父目录会自动建。覆盖已有文件前必须先 read_file 读过它。"
            "path 是相对任务目录的路径，例如 src/main.py。"
        ),
        "schema": _schema(
            {
                "path": {"type": "string", "description": "相对路径"},
                "content": {"type": "string", "description": "完整文件内容"},
            },
            ["path", "content"],
        ),
        "run": write_file,
    },
    "patch": {
        "title": "改一处（精确替换）",
        "kind": "write",
        "description": (
            "把文件里的 old 换成 new，old 必须唯一出现。适合改几行，不适合整份重写。"
            "覆盖前同样必须先 read_file。"
        ),
        "schema": _schema(
            {
                "path": {"type": "string", "description": "相对路径"},
                "old": {"type": "string", "description": "要替换的原文（必须唯一）"},
                "new": {"type": "string", "description": "替换成什么（可为空串＝删除）"},
            },
            ["path", "old", "new"],
        ),
        "run": patch,
    },
    "run": {
        "title": "跑一条白名单命令",
        "kind": "command",
        "description": (
            "在沙箱容器里跑模板允许的命令（名字见阶段说明），参数只能追加。"
            "返回退出码与输出；退出码非 0 不是异常，是结果。"
        ),
        "schema": _schema(
            {
                "command": {"type": "string", "description": "命令名，例如 pytest"},
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "追加到命令后面的参数（可选）",
                },
            },
            ["command"],
        ),
        "run": run,
        "needs_ctx": True,
    },
    "check": {
        "title": "跑一条门禁自检",
        "kind": "command",
        "description": (
            "只读地跑一条门禁（例如 Q2 静态分析），把它的 pass/fail 与输出拿回来，"
            "好让你在结束前自己先修。它不记账，也不代表阶段已经过门禁。"
        ),
        "schema": _schema({"gate": {"type": "string", "description": "门禁 id，例如 Q2"}}, ["gate"]),
        "run": check,
        "needs_ctx": True,
    },
    "finish": {
        "title": "本阶段的工具活干完了",
        "kind": "control",
        "description": (
            "声明工具活到此为止：之后的轮次只用来写交付物，不再调工具。"
            "当你已经把要跑的都跑完、要改的都改完时调它——"
            "不调的话会在轮次上限处被强制收尾，写文档那一步可能来不及。"
        ),
        "schema": _schema(
            {"summary": {"type": "string", "description": "一句话说明这阶段做了什么（可选）"}},
            [],
        ),
        "run": finish,
        "needs_ctx": True,
    },
    "delegate": {
        "title": "交给一个独立评审",        "kind": "think",
        "description": (
            "把一份 brief 交给一个**看不见本次对话**的独立评审，只回 JSON"
            '（{"verdict","issues","evidence"}）。适合在交卷前让另一双眼睛挑问题。'
            "它不会改文件，也不会继承你的上下文——写给它的 brief 必须自带全部信息。"
        ),
        "schema": _schema(
            {
                "role": {"type": "string", "description": "角色，目前只有 review"},
                "brief": {"type": "string", "description": "要它评的东西，自带上下文"},
            },
            ["role", "brief"],
        ),
        "run": delegate,
        "needs_ctx": True,
    },
    # ---------------------------------------------------------------- 规划者（P4）
    # 这七件的 `scope` 是 `planner`：它们不出现在模板的 `tools:` 白名单里
    # （`app/templates.py` 的 TOOL_NAMES 只收 scope=stage），因为阶段执行器
    # 不该能给自己改计划、也不该能凭空建子任务。
    "read_brief": {
        "title": "读任务简报与契约",
        "kind": "read",
        "scope": "planner",
        "description": "读这个任务的标题、简报，以及 notes/contract.md（如果已经写了）。",
        "schema": _schema({}, []),
        "run": read_brief,
        "needs_ctx": True,
    },
    "read_memory": {
        "title": "读任务级 memory",
        "kind": "read",
        "scope": "planner",
        "description": "读 notes/memory.md：这一单踩过的坑、被推翻的判断。没有就是空的。",
        "schema": _schema({}, []),
        "run": read_memory,
        "needs_ctx": True,
    },
    "list_templates": {
        "title": "看模板与阶段",
        "kind": "read",
        "scope": "planner",
        "description": "列出可用模板、每个模板的阶段与门禁，用来判断这次任务该跑哪几段。",
        "schema": _schema({}, []),
        "run": list_templates,
        "needs_ctx": True,
    },
    "create_subtask": {
        "title": "记一个子任务草稿",
        "kind": "write",
        "scope": "planner",
        "description": (
            "把一块活记成草稿（title/brief/stages/budget）。草稿不立刻建任务："
            "set_plan 会一次性校验预算与阶段，落库时才真正建子任务。最多 3 块。"
        ),
        "schema": _schema(
            {
                "title": {"type": "string", "description": "一句话标题"},
                "brief": {"type": "string", "description": "这一块的验收要求，写清做什么、怎么算完成"},
                "stages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "这一段要跑模板里的哪些阶段（按模板顺序）",
                },
                "budget": {"type": "number", "description": "这一块的预算（美元）"},
            },
            ["title", "stages", "budget"],
        ),
        "run": create_subtask,
        "needs_ctx": True,
    },
    "set_plan": {
        "title": "落规划结果",
        "kind": "write",
        "scope": "planner",
        "description": (
            "把规划结果一次校验并落库：写 tasks.plan、notes/plan.json，并建出子任务。"
            "不合法（阶段不在模板里、子任务超过 3 个、预算总和超过任务剩余）会被拒，"
            "按错误里给的数字改完再调一次。"
        ),
        "schema": _schema(
            {
                "plan": {
                    "type": "object",
                    "description": '{"subtasks": [{title, brief, stages, budget}], "notes": "为什么这么拆"}',
                },
            },
            [],
        ),
        "run": set_plan,
        "needs_ctx": True,
    },
    "ask_human": {
        "title": "问人一个问题",
        "kind": "control",
        "scope": "planner",
        "description": "卡在需要人拍板的地方（范围太大、要求互相矛盾）时问一句，任务会停在这里等人。",
        "schema": _schema({"question": {"type": "string"}}, ["question"]),
        "run": ask_human,
        "needs_ctx": True,
    },
    "finish_plan": {
        "title": "规划结束",
        "kind": "control",
        "scope": "planner",
        "description": "交代「为什么这么拆、哪一步最可能失败」。没 set_plan 就调它会被提醒。",
        "schema": _schema({"note": {"type": "string"}}, []),
        "run": finish_plan,
        "needs_ctx": True,
    },
}

READ_TOOLS = ("read_file", "list_files", "grep")
WRITE_TOOLS = ("write_file", "patch")
COMMAND_TOOLS = ("run", "check")
PLANNER_TOOLS = (
    "read_brief", "read_memory", "list_templates",
    "create_subtask", "set_plan", "ask_human", "finish_plan",
)


def names(scope: str = "stage") -> list[str]:
    """某一类工具的名字。缺省 `stage`——阶段模板能引用的那一套。

    `planner` 这一类（`PLANNER_TOOLS`）只给规划者会话用，阶段模板写进去会被
    `templates` 的校验拒掉：两套工具面不能混着数，否则「工具面就是这九个」
    这个断言迟早消失。
    """
    return [name for name, spec in TOOLS.items() if spec.get("scope", "stage") == scope]


def spec(names_wanted: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    """把模板里的工具名翻成 OpenAI tools 数组。不认识的名字直接抛。

    抛而不是跳过：模板写错一个名字，静默跳过会让「我给了它 grep」变成
    「它其实只有两个工具」，而失败现场看起来像模型不会用。
    """
    out: list[dict[str, Any]] = []
    for name in names_wanted:
        entry = TOOLS.get(name)
        if entry is None:
            raise ValueError(f"未注册的工具 {name!r}，可用：{sorted(TOOLS)}")
        out.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": entry["description"],
                    "parameters": entry["schema"],
                },
            }
        )
    return out


def execute(
    name: str, args: dict[str, Any], root: Path, ctx: dict[str, Any] | None = None
) -> tuple[str, bool, bool]:
    """跑一个工具，返回 `(给模型的文本, 是否出错, 是否被截断)`。

    出错**不抛**：错误原文要回到模型手上（它得知道读失败是因为路径不存在还是越界），
    所以这里把它变成一次带 `isError` 的结果。抛出去只会变成一次阶段失败，
    模型连自己错在哪都看不到。

    工具自己也可以返回 `(文本, 是否失败)`：`run` 的退出码非 0、`check` 的 fail 都属于
    「跑成功了，但结果是坏的」——那要让模型看见失败原文，而不是当成工具坏了。
    """
    entry = TOOLS.get(name)
    if entry is None:
        return (f"没有这个工具：{name}", True, False)
    runner: Callable[..., Any] = entry["run"]
    try:
        out = runner(args or {}, root, ctx) if entry.get("needs_ctx") else runner(args or {}, root)
    except (OSError, ValueError, TypeError) as exc:
        return (f"{type(exc).__name__}: {exc}", True, False)
    if isinstance(out, tuple):
        text, bad = out
        return (text, bool(bad), len(text) >= output_limit() > 0)
    return (out, False, len(out) >= output_limit() > 0)
