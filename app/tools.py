"""阶段内只读工具：让模型自己看沙箱里的文件，而不是猜。

与 `app/registry.py` 同一条纪律：**一条工具一条记录，加工具就是加一行**，
不在阶段代码里临时长 if。这个文件只做三件事：声明工具、把参数落到文件系统、
把输出裁到能进上下文的长度。

**只有只读**。写盘仍然走原来那条路——模型在回复里写 ` ```file: <路径> ` 块，
worker 按该阶段的读写矩阵决定落不落盘（`agent._split_files` + `worker._materialise`）。
这条现成的路已经解决「写哪里合法」，工具化写盘要复制一遍同样的权限判断，
在没有证据说明它更好之前不值得。

安全边界（三条，缺一条就成了任意文件读取）：
1. 路径必须是相对路径、不含 `..`；解析后用 `resolve()` 再确认仍在任务目录内；
2. 单次输出截断（`TOOL_OUTPUT_LIMIT`），中段丢掉的写清楚；
3. 二进制不读（含 NUL 就当二进制），避免把半张图片喂进上下文。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

DEFAULT_OUTPUT_LIMIT = 8000
MAX_LIST_ENTRIES = 200
MAX_GREP_MATCHES = 50
MAX_SCAN_BYTES = 2 * 1024 * 1024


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
}

READ_TOOLS = tuple(TOOLS)


def names() -> list[str]:
    return list(TOOLS)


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


def execute(name: str, args: dict[str, Any], root: Path) -> tuple[str, bool, bool]:
    """跑一个工具，返回 `(给模型的文本, 是否出错, 是否被截断)`。

    出错**不抛**：错误原文要回到模型手上（它得知道读失败是因为路径不存在还是越界），
    所以这里把它变成一次带 `isError` 的结果。抛出去只会变成一次阶段失败，
    模型连自己错在哪都看不到。
    """
    entry = TOOLS.get(name)
    if entry is None:
        return (f"没有这个工具：{name}", True, False)
    run: Callable[..., str] = entry["run"]
    try:
        text = run(args or {}, root)
    except (OSError, ValueError, TypeError) as exc:
        return (f"{type(exc).__name__}: {exc}", True, False)
    return (text, False, len(text) >= output_limit() > 0)
