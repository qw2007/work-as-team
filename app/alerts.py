"""造一条告警的命令行入口（给宿主 cron / 运维脚本用，不走 HTTP）。

为什么要有它：`scripts/healthcheck.sh` 跑在**宿主** cron 上（`/etc/cron.d/wat-health`，
每 5 分钟一次）。它发现 `/health` 不对时，原来只能往日志里写一行——而没有人会去看
日志。这个入口让它把同一件事送进 `alerts` ＋ `notifications`：面板第 ④ 页亮起来、
QQ 收到一条私聊，重复的告警还会被静默窗口合掉。

**为什么不加一个 HTTP 端点**：端点要鉴权、要处理并发、要在 app 活着的时候才存在。
而这条链最重要的场景恰恰是「app 不太对」。`docker compose run --rm app` 能用同一个
镜像、同一个网络、同一份环境变量把告警送出去，和监控线程走的是同一个函数
（`db.upsert_alert` → `notify.dispatch`），不是第二套投递逻辑。

用法（宿主上）：

    docker compose run --rm -T app python -m app.alerts \\
        --kind health --detail "DOWN 连不上 http://127.0.0.1:8010/health" --severity warn

退出码：0 记下了；1 库连不上／参数不对。
"""

from __future__ import annotations

import argparse
import sys

from . import db, notify

DEFAULT_SILENCE_MINUTES = 10.0     # 和 monitor.SILENCE_MINUTES 默认值一致
DETAIL_LIMIT = 2000                # QQ/Telegram 那条消息塞不下更多；截断比整条丢掉好


def raise_alert(
    kind: str,
    detail: str,
    *,
    severity: str = "warn",
    dedup_key: str | None = None,
    silence_minutes: float = DEFAULT_SILENCE_MINUTES,
) -> dict:
    """落一条告警，新建时才投递。返回 `{alert_id, count, created, notify}`。

    `created=False` 表示静默窗口里已经有同一条了——**这时不投递**，只把 `count +1`。
    和 `monitor._raise()` 完全一样的纪律：重复的通知等于把真告警淹掉。
    """
    detail = (detail or "").strip()
    if not detail:
        raise ValueError("detail 不能为空——一条没有内容的告警只会教人忽略告警")
    if len(detail) > DETAIL_LIMIT:
        detail = detail[: DETAIL_LIMIT - 1] + "…"

    got = db.upsert_alert(
        kind=kind,
        dedup_key=dedup_key or f"{kind}/cli",
        severity=severity,
        detail={"text": detail},
        silence_minutes=silence_minutes,
    )
    rows: list[dict] = []
    if got["created"]:
        db.add_event(
            "alert.raised",
            box="MON3",
            alert_kind=kind,
            severity=severity,
            message=detail,
        )
        rows = notify.dispatch(got["alert_id"], detail, severity=severity)
        for row in rows:
            db.add_event(
                "alert.notified",
                box="MON6",
                alert_id=got["alert_id"],
                channel=row["channel"],
                status=row["status"],
            )
    return {**got, "notify": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m app.alerts",
        description="从命令行造一条告警（面板 + QQ/Telegram 一起亮）。",
    )
    ap.add_argument("--kind", required=True, help="告警类别，例如 health / backup")
    ap.add_argument("--detail", required=True, help="一句话说清发生了什么")
    ap.add_argument("--severity", default="warn", choices=("info", "warn", "error"))
    ap.add_argument("--dedup-key", default=None, help="默认 <kind>/cli")
    ap.add_argument("--silence", type=float, default=DEFAULT_SILENCE_MINUTES,
                    help="静默窗口（分钟）：窗口内重复的不再投递")
    # 真跑一次投递，但只在看得见的地方；`--dry-run` 只落库不叫人，用于测管道。
    ap.add_argument("--dry-run", action="store_true", help="落库但不投递（测管道用）")
    args = ap.parse_args(argv)

    try:
        if args.dry_run:
            got = db.upsert_alert(
                kind=args.kind,
                dedup_key=args.dedup_key or f"{args.kind}/cli",
                severity=args.severity,
                detail={"text": args.detail[:DETAIL_LIMIT]},
                silence_minutes=args.silence,
            )
        else:
            got = raise_alert(
                args.kind, args.detail,
                severity=args.severity,
                dedup_key=args.dedup_key,
                silence_minutes=args.silence,
            )
    except Exception as exc:  # noqa: BLE001 —— cron 里要的是退出码和一句话
        print(f"alerts: 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"alerts: alert_id={got['alert_id']} created={got['created']} "
          f"count={got['count']}")
    for row in got.get("notify") or []:
        print(f"  {row['channel']}: {row['status']}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
