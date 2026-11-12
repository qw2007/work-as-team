"""升级链：把「出问题了」变成一条有层号、有动作、有证据的决定。

三层纪律，坏在这三处最难查：

1. **分层只在配置里定义**（`config/escalation.yaml`）。代码只做「匹配 → 选层 →
   执行该层允许的动作」。把阈值写进代码，下次调阈值就会顺手改权限。
2. **每一条判断都要落账**（`decisions` 带 `layer`）。没有层号的「系统处理了」
   事后无法区分「L0 自动重试成功」和「L2 重规划碰巧成功」。
3. **这里没有任何「改门禁 / 把未通过标成通过」的动作**。门禁只会由 `gates.run`
   和 `sandbox.run` 的退出码说话；升级链能做的最多是「再试一次」或「停下来问人」。

动作是五个枚举值，多一个都不许加（见 `config/escalation.yaml` 顶部注释）：
`retry` / `rework` / `replan` / `grant` / `ask_human`。

## L0/L1 真的会动手，L2/L3 只记

- L0/L1 的 `retry`/`grant` 会改 `tasks`（放回队列、加预算）。这两种改动都可逆，
  且都在预算内。
- L2 的 `replan` 目前**只落账不执行**：重规划要清掉 `plan` 并让父任务重新进规划器，
  而「父任务已有子任务」的状态没有回滚路径。等 P4 补上「重规划」的清理逻辑再开。
- L3 只有 `ask_human`：把任务设成 `waiting_approval` 并写一条 decisions，等人。
"""

from __future__ import annotations

import logging
import os
import time
from functools import lru_cache
from pathlib import Path

import yaml

from . import db, notes, sandbox

log = logging.getLogger(__name__)

CONFIG = Path(__file__).resolve().parent.parent / "config" / "escalation.yaml"

# 信号保留：每小时最多清一次库。清的是「已处理 + 超过 30 天 + 不在最近 5000 行」，
# 未处理的一条都不动——那是升级链的待办，删掉等于把事私了。
_PRUNE_EVERY_S = float(os.environ.get("SIGNALS_PRUNE_EVERY_S") or 3600)
_last_prune = 0.0


def _maybe_prune() -> None:
    global _last_prune
    now = time.monotonic()
    if _PRUNE_EVERY_S <= 0 or now - _last_prune < _PRUNE_EVERY_S:
        return
    _last_prune = now
    try:
        removed = db.prune_signals()
    except Exception as exc:  # noqa: BLE001 —— 清理失败不能拖住升级链
        log.warning("信号清理失败：%s: %s", type(exc).__name__, exc)
        return
    if removed:
        log.info("信号清理：删掉 %s 条已处理的旧信号", removed)

# 每个任务每种信号最多被自动处理这么多次，超过就升一层。这个数不进配置：
# 它是「升级」这件事本身的定义（同一种毛病试太多次就不是重试，是计划错了）。
UPGRADE_AFTER = 2


class EscalationError(RuntimeError):
    """配置读不懂或动作越界。宁可停手，也不猜。"""


@lru_cache(maxsize=1)
def layout() -> dict:
    """读配置并按 key 排序稳定输出（`rules` 的顺序就是匹配优先级，不能排序）。"""
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    layers = raw.get("layers") or {}
    if not layers:
        raise EscalationError(f"{CONFIG} 里没有 layers")
    for name, spec in layers.items():
        actions = spec.get("actions") or []
        bad = [a for a in actions if a not in ACTIONS]
        if bad:
            raise EscalationError(f"{name} 里出现了不允许的动作：{bad}")
    rules = raw.get("rules") or []
    for rule in rules:
        if rule.get("layer") not in layers:
            raise EscalationError(f"规则指向了不存在的层：{rule}")
    return {
        "layers": layers,
        "rules": rules,
        "default_layer": raw.get("default_layer") or "L3",
    }


ACTIONS = ("retry", "rework", "replan", "grant", "ask_human")


def _rework_brief(kind: str, payload: dict) -> str:
    """把信号变成「下一轮要改什么」的一页纸。

    只写事实：这次是什么检查没过、命令是什么、退出码和期望值、输出尾巴。
    不写「可能是网络问题」这类猜测——猜测会把 agent 引到错误的方向。
    """
    lines = [f"- 上一轮没过的是：{kind}"]
    for key in ("command", "exit_code", "expect_exit", "reason"):
        if payload.get(key) not in (None, ""):
            lines.append(f"- {key}: {payload.get(key)}")
    tail = str(payload.get("tail") or payload.get("output") or "").strip()
    if tail:
        lines.append(f"- 输出尾巴：{tail[:1200]}")
    lines.append("")
    lines.append("这次换一种做法：先修掉上面这条证据指向的问题，再写文档；"
                 "不要原样重复上一轮的输出。")
    return "\n".join(lines)


def layer_for(kind: str, severity: str = "warn") -> str:
    """这条信号该进哪一层。first match 生效；没匹配上不猜，走 default（L3）。"""
    conf = layout()
    for rule in conf["rules"]:
        match = rule.get("match") or {}
        if match.get("kind") and match["kind"] != kind:
            continue
        if match.get("severity") and match["severity"] != severity:
            continue
        return rule["layer"]
    return conf["default_layer"]


def handle(signal: dict, task: dict | None = None) -> dict:
    """处理一条信号：选层 → 执行该层允许的第一个可用动作 → 落账。

    返回 `{layer, action, note, applied}`。`applied=False` 表示只落账没动手。
    """
    conf = layout()
    kind = signal["kind"]
    severity = signal.get("severity") or "warn"
    task_id = signal.get("task_id")
    layer = layer_for(kind, severity)
    spec = conf["layers"][layer]
    allowed = spec.get("actions") or []

    attempts = db.signal_attempts(kind=kind, task_id=task_id)
    if attempts >= UPGRADE_AFTER:
        # 同一种毛病已经自动处理过 UPGRADE_AFTER 次：再自动重试就是拿钱买同一堵墙。
        layer = "L3"
        spec = conf["layers"][layer]
        allowed = spec.get("actions") or []

    action, note, applied = "ask_human", "", False
    if task is None and task_id:
        task = db.get_task(task_id)
    status = (task or {}).get("status")

    if "rework" in allowed and status == "failed":
        # 换做法：同一阶段再跑一次，但把这次失败的证据放在它眼前。
        # 证据来自信号自身的 payload（verify 的命令/退出码/期望值），不臆造理由。
        stage_id = signal.get("stage") or (task or {}).get("stage")
        action = "rework"
        if not task_id or not stage_id:
            note = "没有任务号或阶段号，没法换做法"
        else:
            text = _rework_brief(kind, signal.get("payload") or {})
            try:
                notes.write_rework(sandbox.task_dir(task_id), stage_id, text)
            except OSError as exc:       # 盘写不了就退化成 retry，别把任务卡死
                note = f"写换做法说明失败（{exc}），按原样重试"
                applied = db.requeue_failed(task_id)
                action = "retry"
            else:
                applied = db.rework_stage(task_id, stage_id)
                note = (f"阶段 {stage_id} 带证据再跑一次" if applied
                        else "任务不在 failed，没动")
    elif "retry" in allowed and status == "failed":
        action = "retry"
        applied = db.requeue_failed(task_id)
        note = "原样放回队列再试一次" if applied else "任务不在 failed，没动"
    elif "grant" in allowed and status in ("failed", "cancelled"):
        ratio = float(spec.get("max_grant_ratio") or 0.0)
        if ratio > 0 and task_id:
            action = "grant"
            new_budget = db.grant_budget(task_id, ratio)
            applied = new_budget is not None
            note = f"预算加 {ratio:.0%}（{new_budget}）" if applied else "预算没加成"
        else:
            action = "ask_human"
            note = "这一层不给加预算"
    elif "replan" in allowed:
        action = "replan"
        got = db.replan(task_id) if task_id else None
        applied = bool(got)
        note = (f"退回根任务 {got['root']} 重新规划，作废 {got['cancelled']} 个子任务"
                if got else "树已结束或不存在，没东西可重规划")
    else:
        action = "ask_human"
        applied = bool(task_id) and db.ask_human(task_id, f"升级到 {layer}：{kind}，需要人看一眼")
        note = "已停到 waiting_approval" if applied else "任务已结束或不存在，没东西可停"

    # `signals.layer` 是 SMALLINT（0..3）：层号是结构，不是文案；`L0` 只用于显示。
    db.mark_signal(signal["id"], layer=int(layer[1:]), action=action, note=note)
    db.add_decision(
        "escalate",
        "auto",
        f"{layer}：{kind} → {action}{'（' + note + '）' if note else ''}",
        task_id=task_id,
        layer=layer,
        action=action,
        signal_id=signal["id"],
        applied=bool(applied),
    )
    log.warning("升级 %s：%s → %s（applied=%s）", layer, kind, action, applied)
    return {"layer": layer, "action": action, "note": note, "applied": bool(applied)}


def sweep(limit: int = 20, *, run: bool = True) -> list[dict]:
    """把未处理的信号过一遍。`run=False` 只分类不动手（冒烟和排查用）。"""
    out: list[dict] = []
    for signal in db.open_signals(limit):
        if not run:
            out.append({"id": signal["id"], "layer": layer_for(signal["kind"], signal["severity"]),
                        "action": None, "applied": False})
            continue
        try:
            out.append(handle(signal))
        except Exception as exc:  # noqa: BLE001 —— 升级链自己不能把 worker/monitor 拖死
            log.warning("信号 %s 处理失败：%s: %s", signal.get("id"), type(exc).__name__, exc)
            db.mark_signal(signal["id"], layer=3, action="ask_human",
                           note=f"处理异常：{type(exc).__name__}: {exc}"[:200])
    if run:
        _maybe_prune()
    return out


def emit(kind: str, *, task_id: int | None = None, stage: str | None = None,
         severity: str = "warn", source: str = "monitor", detail: str = "",
         **payload) -> int | None:
    """写一条信号（去重靠 dedup_key + 一分钟窗口）。返回 id，重复则 None。"""
    body = dict(payload)
    if detail:
        body.setdefault("detail", detail)
    return db.add_signal(
        source=source, kind=kind, severity=severity, task_id=task_id, stage=stage,
        dedup_key=f"{source}:{kind}:{task_id or 0}:{stage or '-'}", payload=body,
    )


def enabled() -> bool:
    return (os.environ.get("ESCALATION_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off")
