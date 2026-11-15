"""把放了太久的 `waiting_approval` 任务就地标停。

为什么要有它：`db.waiting_tasks()` 会如实返回所有「还在等」的任务，而一个任务一旦
停在 `waiting_approval` 上，既不会自己往前走，也不会自己消失——没人批、也没人驳，
它就一直在那里。时间一长，库里的等待值和页面上的「有几条在等她批」都失去意义
（2026-11-15 实测 747 条，最早的放了一两个月）。

**这是「就地判死」，不是「替人批准」**：`status='cancelled'` 表示这条流水线到此为止，
要接着跑就重新建任务。判据只有一个——`waiting_approval` 非空，且 `updated_at`
早于 N 天前（默认 14 天）。没有别的猜测，也不看标题与内容。

每条改动都留痕：`bus.publish("approval.expired", ...)` 写进 events，带 id、标题、
放了多少天。回滚靠 id 清单 + `db.reset_task` 的反向操作（`status='queued'`），
但**不自动做**——真需要时人看着改，比脚本猜安全。

用法：

    python -m app.prune_approvals --dry-run      # 只列出来（默认就是这个）
    python -m app.prune_approvals --apply        # 真的标停
    python -m app.prune_approvals --apply --days 30
"""

from __future__ import annotations

import argparse
import logging

from . import bus, db

log = logging.getLogger("uvicorn.error")  # 项目约定：root 没有 handler，模块名 logger 会被吞

#: 多久没动过就算「放了太久」。14 天足够覆盖「人真的还没来看」的正常延迟，
#: 又不至于把上周刚停下的活清掉。
STALE_DAYS = 14


def stale(days: float = STALE_DAYS, limit: int = 5000, created_by: str | None = None) -> list[dict]:
    """列出放了超过 `days` 天、且还挂着等待标记的任务（只读）。

    `created_by` 用来按来源收窄。2026-11-15 的实测数据显示：752 条等待里有 734 条是
    `created_by='smoke'`（冒烟自己跑出来的），它们**永远是** `status='waiting_approval'`，
    没有任何人会去批。按来源清比按时间清准得多。
    """
    with db.get_pool().connection(timeout=5.0) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, stage, updated_at, created_by,
                       EXTRACT(EPOCH FROM (now() - updated_at)) / 86400.0
                  FROM tasks
                 WHERE waiting_approval IS NOT NULL
                   AND updated_at < now() - make_interval(days => %s)
                   AND (%s::text IS NULL OR created_by = %s)
                 ORDER BY updated_at
                 LIMIT %s
                """,
                (int(days), created_by, created_by, int(limit)),
            )
            return [
                {
                    "id": r[0], "title": r[1], "stage": r[2], "updated_at": r[3],
                    "created_by": r[4], "days": float(r[5] or 0),
                }
                for r in cur.fetchall()
            ]


def prune(days: float = STALE_DAYS, apply: bool = False, created_by: str | None = None) -> dict:
    """标停（`apply=True`）或只报数。返回 `{found, cancelled, days, applied, created_by}`。"""
    rows = stale(days, created_by=created_by)
    cancelled = 0
    if apply:
        for row in rows:
            ok = db.resolve_approval(int(row["id"]), status="cancelled")
            if not ok:
                # 期间有人批了/任务自己动了 —— 不是错，记一行就够
                log.info("[prune-approvals] #%s 已经不在等待状态，跳过", row["id"])
                continue
            cancelled += 1
            try:
                bus.publish(
                    "approval.expired",
                    task_id=int(row["id"]),
                    title=str(row.get("title") or ""),
                    stage=str(row.get("stage") or ""),
                    waiting_days=round(float(row.get("days") or 0), 1),
                    rule_days=int(days),
                    rule_creator=created_by or "",
                    actor="prune-approvals",
                )
            except Exception as exc:  # noqa: BLE001 —— 留痕失败不回滚判死，但要喊出来
                log.warning("[prune-approvals] #%s 已标停，但事件没记上：%s: %s", row["id"], type(exc).__name__, exc)
    log.info(
        "[prune-approvals] %s：找到 %s 条（>%s 天%s），%s %s 条",
        "干跑" if not apply else "真跑",
        len(rows),
        int(days),
        f"，来源 {created_by}" if created_by else "",
        "会标停" if not apply else "已标停",
        len(rows) if not apply else cancelled,
    )
    return {
        "found": len(rows), "cancelled": cancelled, "days": int(days),
        "applied": bool(apply), "created_by": created_by or "",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把放了太久的 waiting_approval 任务标停")
    parser.add_argument("--apply", action="store_true", help="真的写库（默认只报数）")
    parser.add_argument("--days", type=float, default=STALE_DAYS, help=f"超过多少天算太久（默认 {STALE_DAYS}）")
    parser.add_argument("--created-by", default=None, help="只清某个来源（例如 smoke）；不传=所有来源")
    args = parser.parse_args(argv)

    rows = stale(args.days, created_by=args.created_by)
    for row in rows[:20]:
        print(
            f"  #{row['id']:>5}  {row['days']:5.1f} 天  "
            f"{(row.get('created_by') or '-'):<10}  {row.get('stage') or '-':<12}  {row.get('title') or ''}"
        )
    if len(rows) > 20:
        print(f"  …另有 {len(rows) - 20} 条")

    result = prune(args.days, apply=args.apply, created_by=args.created_by)
    print(
        "干跑：会标停 %(found)s 条" % result
        if not args.apply
        else "已标停 %(cancelled)s 条（找到 %(found)s 条）" % result
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
