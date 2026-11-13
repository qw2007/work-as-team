"""在等审批超时之后提醒一次——**不替人做决定**。

为什么不自动驳回：驳回会烧掉已经跑完的阶段（钱花了、沙箱删了），
而「人没看手机」和「人不同意」是两件完全不同的事。所以这里只做一件事：
把「还在等」再送到他手上，然后继续等。

为什么不是每条都催：等一天以后才提醒，24 小时内只提醒一次
（Redis 键 `wat:bot:approval:remind:<id>`，**发成功才占坑**——发不出去
（NapCat 掉了）下一次 cron 还要再试，不能因为一次投递失败就静默 24 小时）。

运行：`python -m app.approval_remind`（宿主 cron 每小时一次，09–23 点）。
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from .. import db
from . import api_client
from . import bot_chat, tasks_entry

log = logging.getLogger("wat.approval_remind")

STALE_HOURS = float(os.environ.get("BOT_APPROVAL_STALE_HOURS") or 48)
REMIND_TTL = int(os.environ.get("BOT_APPROVAL_REMIND_TTL") or 24 * 3600)
_KEY = "wat:bot:approval:remind:"


def age_hours(stamp) -> float:
    """`updated_at` 到现在多少小时。解析不出来当 0——宁可晚点催，不要乱催。"""
    try:
        ts = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return 0.0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0


def stale(rows, hours: float | None = None) -> list[dict]:
    limit = STALE_HOURS if hours is None else hours
    return [r for r in rows if age_hours(r.get("updated_at")) >= limit]


def _waiting() -> list[dict]:
    """待审批名单：走 `/v1/approvals`，失败退回直接读库。

    `/v1` 的字段是 `task_id/gate/asked_at`，库里是 `id/waiting_approval/updated_at`，
    这里换回调用方认识的形状。它是独立进程（`docker compose run`）里跑的，
    不在事件循环里，所以自打 HTTP 不会死锁。
    """
    if (os.environ.get("BOT_REMIND_VIA_V1") or "1").strip() != "1":
        return db.waiting_tasks()
    try:
        data = api_client.get("/v1/approvals")
        rows = data.get("approvals") or []
        return [
            {
                "id": int(r.get("task_id")),
                "title": r.get("title") or "",
                "created_by": r.get("created_by") or "",
                "waiting_approval": r.get("gate") or "",
                "updated_at": r.get("asked_at") or r.get("updated_at"),
            }
            for r in rows
            if r.get("task_id") is not None
        ]
    except Exception as exc:  # noqa: BLE001 - 主系统没起来也得能提醒
        log.warning("待审批名单读 /v1 失败，退回直接读库：%s", exc)
        return db.waiting_tasks()


def _text(row: dict, hours: float) -> str:
    code = tasks_entry.approval_code(row["id"], row.get("waiting_approval") or "")
    return (
        f"任务 #{row['id']}「{row.get('title') or ''}」还在等你决定：{row.get('waiting_approval')}，"
        f"已经 {int(hours)} 小时了。\n"
        f"批：批准 {code}\n"
        f"驳：驳回 {code}\n"
        f"我不替你批，也不替你驳回——这两件事都得你说了算。\n"
        f"{tasks_entry.panel_link(row['id'])}"
    )


def remind(*, hours: float | None = None, tell=None) -> list[dict]:
    """返回这一轮真发出去的提醒（`[{"id":…, "ok":…}]`），给日志和冒烟看。"""
    send = tasks_entry.tell if tell is None else tell
    rows = stale(_waiting(), hours)
    if not rows:
        return []
    client = bot_chat._client()
    done: dict[int, bool] = {}
    for row in rows:
        key = f"{_KEY}{row['id']}"
        if client is not None:
            try:
                if client.get(key):
                    continue  # 24 小时内已经催过
            except Exception:  # noqa: BLE001 - Redis 坏了就照发，宁可多催一次
                pass
        waited = age_hours(row.get("updated_at"))
        ok = send(row.get("created_by") or "", _text(row, waited))
        log.info("提醒 #%s（等了 %d 小时）→ %s", row["id"], int(waited), "发出" if ok else "没发出去")
        # 只有发出去才占坑：NapCat 掉了的时候，下一次 cron 要再试，
        # 不能让「一次投递失败」变成「24 小时静默」。
        if ok and client is not None:
            try:
                client.set(key, "1", ex=REMIND_TTL)
            except Exception:  # noqa: BLE001
                pass
        done[row["id"]] = done.get(row["id"], False) or ok
    return [{"id": tid, "ok": ok} for tid, ok in done.items()]


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sent = remind()
    log.info("本轮提醒 %d 条", len(sent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
