"""阶段内 run 工具的命令白名单：`config/commands.yaml` 是唯一来源。

与 `config/tiers.yaml`、`config/gates.yaml` 同一条纪律：**能用什么命令写在配置里**，
模板只写名字，代码里不出现具体命令。这样换比赛、换测试框架不用改 Python。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config" / "commands.yaml"

# 参数里出现这些字符就拒：我们不走 shell，但也没必要让模型把一串 `&&` 当参数塞进
# 某个程序里——那等于把「绕过白名单」的活交给下游程序的解析器。
_FORBIDDEN = ("\x00",)


class CommandError(ValueError):
    """命令声明不合法，或者名字没登记。"""


@lru_cache(maxsize=4)
def load(path: str | Path | None = None) -> dict[str, dict]:
    """读白名单并校验形状。不合法就在加载期抛。"""
    target = Path(path) if path else CONFIG
    if not target.exists():
        raise CommandError(f"找不到命令白名单：{target}")
    doc = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise CommandError(f"{target}: 顶层必须是映射（名字 → 定义）")
    out: dict[str, dict] = {}
    for name, spec in doc.items():
        if not isinstance(name, str) or not name.replace("-", "").replace("_", "").isalnum():
            raise CommandError(f"{target}: 命令名 {name!r} 不合法（字母数字与 -_）")
        if not isinstance(spec, dict):
            raise CommandError(f"{target}: {name} 必须是映射")
        unknown = set(spec) - {"description", "argv", "timeout"}
        if unknown:
            raise CommandError(f"{target}: {name} 有未知字段 {sorted(unknown)}")
        argv = spec.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise CommandError(f"{target}: {name}.argv 必须是非空字符串列表")
        timeout = spec.get("timeout", 300)
        if not isinstance(timeout, int) or not 1 <= timeout <= 7200:
            raise CommandError(f"{target}: {name}.timeout 必须是 1..7200 的整数")
        out[name] = {"argv": list(argv), "timeout": timeout,
                     "description": str(spec.get("description") or "")}
    if not out:
        raise CommandError(f"{target}: 至少登记一条命令")
    return out


def available() -> list[str]:
    return sorted(load())


def get(name: str) -> dict:
    spec = load().get(name)
    if spec is None:
        raise CommandError(f"没有登记过的命令 {name!r}：可用 {available()}")
    return spec


def build(name: str, extra: list[str] | None = None) -> tuple[list[str], int]:
    """拼出最终 argv 与超时。extra 只能**追加**参数，不能换掉 argv[0]。"""
    spec = get(name)
    argv = list(spec["argv"])
    for arg in extra or []:
        if not isinstance(arg, str):
            raise CommandError(f"run 的 args 只能是字符串：{arg!r}")
        if any(ch in arg for ch in _FORBIDDEN):
            raise CommandError("参数里不能有 NUL")
        argv.append(arg)
    return argv, spec["timeout"]
