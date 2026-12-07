"""事件的保留策略：谁活得长、谁先走、切掉的怎么标。

为什么要有这个文件（而不是在 `db.py` 里加一句 `DELETE`）：

1. **一刀切会把审计证据裁掉**。`stage.pass` / `stage.fail` / `stage.verify` /
   `decision` / `policy` / `planner.plan` / `task.depends.abandoned` 这七类是
   「为什么这么判」的唯一来源——页面复盘与 signals 归因都要用；而 `bot.*`、
   `group.*`、`llm.*`、`stage.tool` 是高频流水，30 天足够。
2. **截断要留痕**。`payload` 超限时写 `payload_truncated: true`，不能静默丢——
   否则页面上是半截证据却看不出来。
3. **`stage.verify` 的尾巴单独整段保留**。它是「这轮为什么没过」的唯一来源；
   它跟别的字段挤在同一个 2 KB 预算里，必然第一个被切。

判断依据来自 `work-as-team-plan-design/docs/bot-panel-decouple.md` §9.4（2026-11-12 拍板）。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from typing import Any

from . import db

log = logging.getLogger("uvicorn.error")

#: `payload` 的软上限（字节，UTF-8）。超过就截断并打标记。
MAX_PAYLOAD_BYTES = 2048

#: `verify_tail` 的硬上限。它是唯一被「整段保留」的字段，但「整段」不等于「无限」：
#: 一次 pytest 的尾巴可能上万字，全留下来会把 events 表变成日志文件。
MAX_VERIFY_TAIL_BYTES = 16 * 1024

#: 保留天数：按 kind 精确指定。不在这张表里的 kind 走 `DEFAULT_DAYS`。
POLICY_DAYS: dict[str, int] = {
    # 高频流水：30 天
    "stage.tool": 30,
    # 审计证据：半年
    "stage.pass": 180,
    "stage.fail": 180,
    "stage.verify": 180,
    "decision": 180,
    "policy": 180,
    "planner.plan": 180,
    "task.depends.abandoned": 180,
}

#: 按前缀归到 30 天那档的高频事件。
SHORT_PREFIXES: tuple[str, ...] = ("bot.", "group.", "llm.")

#: 没被上面两条命中的 kind 用这个（偏保守：不认识的证据宁可多留）。
DEFAULT_DAYS = 180

#: 一次最多删多少行，避免一条 SQL 锁表太久（cron 每天跑，删不完明天继续）。
CHUNK = 5000


def days_for(kind: str) -> int:
    """一个 kind 该活多少天。前缀优先于精确表以外的一切。"""
    if kind in POLICY_DAYS:
        return POLICY_DAYS[kind]
    for prefix in SHORT_PREFIXES:
        if kind.startswith(prefix):
            return 30
    return DEFAULT_DAYS


def _fit(piece: str, limit: int) -> tuple[str, bool]:
    raw = piece.encode("utf-8")
    if len(raw) <= limit:
        return piece, False
    # 按字节切会把多字节字符切坏，所以按字符二分退到预算内。
    keep = piece
    while keep and len(keep.encode("utf-8")) > limit:
        cut = max(1, int(len(keep) * (limit / max(1, len(keep.encode("utf-8"))))))
        keep = keep[:cut]
    return keep, True


def trim_payload(data: dict[str, Any]) -> dict[str, Any]:
    """超过预算就把 `payload` 削到能存，并留下「被削过」的证据。

    规则：
    - 先把 `verify_tail`（或 `tail`）单独抽出来，单独给 `MAX_VERIFY_TAIL_BYTES`；
    - 其余字段：短的留着，长的截到 300 字符，嵌套结构 dump 成字符串再截；
    - 打上 `payload_truncated: true` 与原始字节数 `payload_bytes`。
    """
    raw = json.dumps(data, ensure_ascii=False, default=str)
    size = len(raw.encode("utf-8"))
    if size <= MAX_PAYLOAD_BYTES:
        return data

    tail_key = "verify_tail" if data.get("verify_tail") else ("tail" if data.get("tail") else "")
    out: dict[str, Any] = {}
    if tail_key:
        tail, tail_cut = _fit(str(data[tail_key]), MAX_VERIFY_TAIL_BYTES)
        out["verify_tail"] = tail
        if tail_cut:
            out["verify_tail_truncated"] = True

    for key, value in data.items():
        if key in (tail_key, "verify_tail", "tail"):
            continue
        if isinstance(value, str):
            kept, cut = _fit(value, 300)
            out[key] = kept
            if cut:
                out[f"{key}_truncated"] = True
        elif isinstance(value, (int, float, bool)) or value is None:
            out[key] = value
        else:
            dumped = json.dumps(value, ensure_ascii=False, default=str)
            kept, cut = _fit(dumped, 300)
            out[key] = kept
            if cut:
                out[f"{key}_truncated"] = True

    out["payload_truncated"] = True
    out["payload_bytes"] = size
    return out


def plan(now: float | None = None) -> dict[str, Any]:
    """算一遍「按现在的策略，哪些 kind 各留到什么时候」。给 `--dry-run` 与文档用。"""
    now = time.time() if now is None else now
    buckets: dict[int, list[str]] = {}
    for kind, days in sorted(POLICY_DAYS.items()):
        buckets.setdefault(days, []).append(kind)
    return {
        "now": now,
        "buckets": {days: sorted(kinds) for days, kinds in sorted(buckets.items())},
        "prefixes": {p: 30 for p in SHORT_PREFIXES},
        "default_days": DEFAULT_DAYS,
        "max_payload_bytes": MAX_PAYLOAD_BYTES,
    }


def _buckets() -> list[tuple[int, list[str], list[str]]]:
    """(天数, 精确 kind 列表, 前缀列表)。前缀只在 30 天那档出现。"""
    by_days: dict[int, list[str]] = {}
    for kind, days in POLICY_DAYS.items():
        if days == 30:
            continue  # 30 天那档由「精确 + 前缀」合并，见下
        by_days.setdefault(days, []).append(kind)
    out: list[tuple[int, list[str], list[str]]] = []
    short_kinds = [k for k, d in POLICY_DAYS.items() if d == 30]
    out.append((30, sorted(short_kinds), list(SHORT_PREFIXES)))
    for days, kinds in sorted(by_days.items()):
        out.append((days, sorted(kinds), []))
    # 兜底档：既不在精确表里、也不匹配任何前缀的 kind
    out.append((DEFAULT_DAYS, [], []))
    return out


def prune(dry_run: bool = False, now: float | None = None) -> dict[str, int]:
    """按策略删事件，返回 {kind: 删了多少}。

    `dry_run=True` 只统计不删；`now` 可以往前拨，用来在冒烟里造出「都过期了」的场景。
    """
    now = time.time() if now is None else now
    deleted: dict[str, int] = {}
    for days, kinds, prefixes in _buckets():
        cutoff = now - days * 86400
        conds: list[str] = []
        args: list[Any] = []
        if kinds:
            conds.append("kind = ANY(%s)")
            args.append(kinds)
        for prefix in prefixes:
            conds.append("kind LIKE %s")
            args.append(prefix + "%")
        if not conds:  # 兜底档：排掉上面所有命中
            conds.append("NOT (kind = ANY(%s))")
            args.append(sorted(POLICY_DAYS))
            for prefix in SHORT_PREFIXES:
                conds.append("kind NOT LIKE %s")
                args.append(prefix + "%")
        conds.append("ts < to_timestamp(%s)")
        args.append(cutoff)
        where = " AND ".join(conds)
        sql_args = tuple(args)
        try:
            counts = db.event_counts_by_kind(where, tuple(sql_args), CHUNK)
        except Exception as exc:  # noqa: BLE001
            log.warning("[prune] 统计失败（%s 天档）：%s", days, exc)
            continue
        for kind, n in counts.items():
            deleted[kind] = deleted.get(kind, 0) + n
        if dry_run or not counts:
            log.info("[prune] %d 天档：%s", days,
                     "（干跑）" + "、".join(f"{k} {n}" for k, n in sorted(counts.items())) if counts else "没有要删的")
            continue
        try:
            db.delete_events_where(where, tuple(sql_args), CHUNK)
        except Exception as exc:  # noqa: BLE001
            log.warning("[prune] 删除失败（%s 天档）：%s", days, exc)
            continue
        log.info("[prune] %d 天档：删了 %d 条（%s）", days, sum(counts.values()),
                 "、".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按保留策略清理 events 表")
    parser.add_argument("--dry-run", action="store_true", help="只统计不删")
    parser.add_argument("--plan", action="store_true", help="只打印策略，不碰库")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.plan:
        print(json.dumps(plan(), ensure_ascii=False, indent=2))
        return 0
    result = prune(dry_run=args.dry_run)
    total = sum(result.values())
    print(("干跑：会删 " if args.dry_run else "删了 ") + f"{total} 条")
    for kind, n in sorted(result.items()):
        print(f"  {kind}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
