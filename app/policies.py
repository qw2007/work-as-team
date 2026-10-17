"""规格 §8 第 8 条：策略化预授权。`config/policies.yaml` 的读取与判定。

一个函数，`can_proceed(kind, payload)`：**策略命中就自动通过，未命中才转人。**

这个方向很容易被写反。直觉是「列表里的东西要拦下来」，于是 denylist 变成唯一的规则
形态，默认变成放行——那样一个新出现的许可证（比如某个没人见过的 SPDX id）会**自动
通过**，而这正是最不该自动通过的情况。规格的原话是未命中转人，所以这里的默认动作
是 `need_human`，只有 allowlist 命中、denylist 未命中、或显式声明了别的动作才会偏离它。

设计立场：
  - 判定是纯函数（给定规则和 payload 就有答案），不查库。需要计数的规则（rate）
    由调用方把 `count` 递进来——查库会让这个函数没法在测试里跑，而策略判定恰恰是
    那种「错了很久才发现」的逻辑。
  - 这个模块不写 `decisions`。它返回结论，由调用方记账（和 gates/agent 一致）。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
POLICIES_YAML = CONFIG_DIR / "policies.yaml"

RULES = ("allowlist", "denylist", "rate", "cap")
ACTIONS = ("auto_pass", "need_human", "block", "pause")
SCOPES = ("task", "day")

_WINDOW_RE = re.compile(r"^(\d+)([smhd])$")
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class PolicyError(RuntimeError):
    """policies.yaml 不合法，或调用方没给判定所需的输入。"""


def window_seconds(rule: dict) -> int:
    """`1d` → 86400。rate 规则的计数窗口由调用方的计数器使用。"""
    raw = str(rule.get("window") or "")
    m = _WINDOW_RE.match(raw)
    if not m:
        raise PolicyError(f"window 必须形如 30m / 12h / 1d，收到 {raw!r}")
    return int(m.group(1)) * _UNIT_S[m.group(2)]


def _validate(doc: object, source: str) -> list[dict]:
    if not isinstance(doc, list) or not doc:
        raise PolicyError(f"{source}: 顶层必须是策略数组")
    for i, raw in enumerate(doc):
        where = f"{source}[{i}]"
        if not isinstance(raw, dict):
            raise PolicyError(f"{where}: 必须是映射")
        if raw.get("scope") not in SCOPES:
            raise PolicyError(f"{where}.scope 必须是 {SCOPES} 之一，收到 {raw.get('scope')!r}")
        if not isinstance(raw.get("kind"), str) or not raw["kind"]:
            raise PolicyError(f"{where}.kind 必须是非空字符串")
        if raw.get("rule") not in RULES:
            raise PolicyError(f"{where}.rule 必须是 {RULES} 之一，收到 {raw.get('rule')!r}")
        if raw.get("action") not in ACTIONS:
            raise PolicyError(f"{where}.action 必须是 {ACTIONS} 之一，收到 {raw.get('action')!r}")
        rule = raw["rule"]
        if rule in ("allowlist", "denylist"):
            limit = raw.get("limit")
            if not isinstance(limit, list) or not all(isinstance(x, str) for x in limit):
                raise PolicyError(f"{where}.limit 必须是字符串数组")
        elif rule == "rate":
            if not isinstance(raw.get("limit"), int) or raw["limit"] < 1:
                raise PolicyError(f"{where}.limit 必须是正整数")
            window_seconds(raw)  # 早失败比在判定时失败好
        else:  # cap
            if not isinstance(raw.get("limit_usd"), (int, float)):
                raise PolicyError(f"{where}.limit_usd 必须是数字")
    return doc


def load(path: Path | None = None) -> list[dict]:
    p = Path(path or POLICIES_YAML)
    if not p.exists():
        raise PolicyError(f"策略文件不存在：{p}")
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PolicyError(f"{p}: YAML 解析失败：{exc}") from exc
    return _validate(doc, str(p))


def can_proceed(
    kind: str,
    payload: dict,
    *,
    scope: str = "task",
    count: int | None = None,
    path: Path | None = None,
) -> tuple[str, str]:
    """返回 `(action, reason)`。action ∈ ACTIONS。

    `count` 只对 rate 规则有意义：调用方要先把「这个窗口里已经发生了几次」算出来。
    没给就抛错，而不是当成 0——把「没数过」当成「零次」会让限流静默失效。
    """
    rules = [r for r in load(path) if r["kind"] == kind and r["scope"] == scope]
    if not rules:
        return "need_human", f"没有针对 {scope}/{kind} 的策略，转人"

    for rule in rules:
        action = rule["action"]
        if rule["rule"] in ("allowlist", "denylist"):
            value = payload.get("value")
            if not isinstance(value, str) or not value.strip():
                raise PolicyError(f"{kind} 的 payload 必须带 value 字符串")
            hit = value.strip().lower() in {x.lower() for x in rule["limit"]}
            if rule["rule"] == "allowlist":
                if hit:
                    return "auto_pass", f"{value} 在 allowlist 里"
                # allowlist 的缺省方向必须是**转人**：写了 allowlist 的意思就是
                # 「只有这些可以自动过」，不是「只有这些需要人看」。反过来用，
                # 一个没人见过的 SPDX id 会自动通过 —— 那正是最不该自动通过的情况。
                return "need_human", f"{value} 不在 allowlist 里，转人"
            # denylist
            if hit:
                return action, f"{value} 在 denylist 里"
            return "auto_pass", f"{value} 不在 denylist 里"

        if rule["rule"] == "rate":
            if count is None:
                raise PolicyError(f"rate 规则需要 count，{scope}/{kind} 没有给")
            if count >= rule["limit"]:
                return action, f"{scope}/{kind} 在窗口内已发生 {count} 次，上限 {rule['limit']}"
            return "auto_pass", f"{scope}/{kind} 已发生 {count} 次，未到上限 {rule['limit']}"

        # cap
        usd = payload.get("usd")
        if not isinstance(usd, (int, float)):
            raise PolicyError(f"{kind} 的 payload 必须带数字 usd")
        if usd > rule["limit_usd"]:
            return action, f"${usd:.4f} 超过上限 ${rule['limit_usd']}"
        return "auto_pass", f"${usd:.4f} 未超过上限 ${rule['limit_usd']}"

    return "need_human", f"没有针对 {scope}/{kind} 的策略，转人"
