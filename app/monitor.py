"""监控告警（MON1–MON8，规格 §3.4）。

规格写得很明确：「MON1–MON8 不是 8 个 Agent，而是 `events` 表（append-only）＋
4 个 SQL 视图 ＋ 一个 1 分钟 cron ＋ `alerts`/`notifications` 表」。这个模块就是
那个 cron 和它的判据；四个视图在 `db/migrations/001_schema.sql` 末尾（`mon_*`）。

八个盒子在这里各自对应什么，写下来免得以后有人去图里找八个服务：

| 盒子 | 形态 |
|---|---|
| MON1 事件采集器 | `events` 表——worker / 门禁 / 审批本来就在写，这里不重复采集 |
| MON2 额度监控器 | 读团队账本（与调度侧 `keys.team()` 同一端点，见 `gateway_budget`）。**不自建余额计算** |
| MON3 异常检测器 | `findings()`：死循环 / 连续失败 / 超时 / 无进展 |
| MON4 成本监控器 | `mon_cost_daily` 的今日花费，阈值 `COST_WARN_USD` |
| MON5 去重与合并 | `db.upsert_alert` 的静默窗口（`SILENCE_MINUTES`） |
| MON6 通知分发 | `notify.dispatch`：`web`（页面就是通知）＋ Telegram ＋ QQ（NapCat 私聊），没配的渠道记 `skipped`|
| MON7 升级与熔断 | `escalate()`：把分支停在新阶段开始之前 |
| MON8 监控日志 | `alerts` ＋ `notifications` ＋ `decisions` 三张表本身就是日志 |

几条判据的来源要说清楚，否则以后只能靠猜：

- **死循环 ≥8 次**是规格 §3.4 的原文（「死循环（同一循环 ≥8 次）」），不是选出来的。
- **连续失败 3 次**是这一版定的：门禁自身允许 `max_iter: 8` 轮修复，两轮都失败还
  可以解释成「模型还在改」；到第三次仍没有一次通过，就不像在收敛了。
- **单次调用 180 秒**：实测最慢的一次 design 调用是 91 秒（`deepseek-reasoner`
  写 18873 个 token），180 秒已经把「比已知最慢还慢一倍」当作异常。
- **无进展 15 分钟**：一个阶段的实测时长在 10–40 秒之间，15 分钟不更新只可能是
  卡死（`ponytail:` 这里没有心跳表，用 `tasks.updated_at` 近似；真要分辨「在跑但慢」
  和「死了」得让 worker 定期写心跳，等有了再做）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone

from . import db
from . import escalate as escalate_mod, escalate, keys, notify
from . import optional

log = logging.getLogger("uvicorn.error")

LOOP_LIMIT = 8            # 规格 §3.4 原文：同一循环 ≥8 次
FAIL_STREAK_LIMIT = 3     # 连续三次没通过，不像在收敛
SLOW_MS = 180_000         # 单次调用超过 3 分钟
STALL_MINUTES = 15        # 任务 running 但 15 分钟没更新
COST_WARN_USD = float(os.environ.get("COST_WARN_USD", "5"))
SILENCE_MINUTES = 10.0    # 同一告警 10 分钟内只算一次，count +1
SCAN_INTERVAL_S = 60.0    # 规格：一分钟 cron
RECENT_MINUTES = 60       # 「慢调用」只看最近一小时，否则历史会永久报警

# MON7 会动手的两种异常：循环不收敛、连续失败。其余三种只报警不改状态——
# 一个超时提醒不该让整个分支停下来。
ESCALATING = ("loop", "failures")


def _q(sql: str, params: tuple = ()) -> list[tuple]:
    """跑一条监控查询。

    这几条 SELECT 留在 monitor.py 而不是 db.py：它们是**判据**（阈值和 SQL 一起改），
    不是别处也要用的取数接口。db.py 里那些是「谁都能调的取数」，
    混在一起会让阈值和数据访问分居两个文件。
    """
    with db.get_pool().connection(timeout=5.0) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def findings() -> list[dict]:
    """四个探测器的结论。空列表是正常状态，不是故障。"""
    out: list[dict] = []

    # ---- 死循环。mon_gate_loops 是 (task, stage, iteration) 的明细，
    # 这里只关心「转到第几轮了」。已结束的任务不再报：那是历史，不是异常。
    # `iteration` 从 0 开始，所以「转过几轮」是 max(iteration) + 1。这个 +1 不是修辞：
    # 少了它，阈值 8 就等于 worker 自己的 loop.max_iter（默认也是 8，只跑到 iteration=7），
    # 报警永远等不到那一刻 —— 变成一条永远不会亮的高优先级告警。
    for task_id, stage, iters, fails in _q(
        """
        SELECT g.task_id, g.stage, max(g.iteration) + 1 AS rounds, sum(g.fails) AS fails
        FROM mon_gate_loops g
        JOIN tasks t ON t.id = g.task_id
        WHERE t.status IN ('running', 'queued', 'waiting_approval')
        GROUP BY 1, 2
        HAVING max(g.iteration) + 1 >= %s
        """,
        (LOOP_LIMIT,),
    ):
        out.append({
            "kind": "loop",
            "severity": "high",
            "task_id": task_id,
            "stage": stage,
            "dedup_key": f"loop:{task_id}:{stage}",
            "detail": {"task_id": task_id, "stage": stage, "rounds": iters, "fails": int(fails or 0)},
            "message": f"任务 {task_id} 的 {stage} 阶段已经转过 {iters} 轮：同一循环上限 {LOOP_LIMIT} 次",
        })

    # ---- 连续失败。mon_fail_streak 数的是「最后一次通过之后又跑了几次」。
    for task_id, streak, stage, status in _q(
        """
        SELECT s.task_id, s.streak, t.stage, t.status
        FROM mon_fail_streak s JOIN tasks t ON t.id = s.task_id
        WHERE s.streak >= %s AND t.status IN ('running', 'queued', 'failed')
        """,
        (FAIL_STREAK_LIMIT,),
    ):
        out.append({
            "kind": "failures",
            "severity": "high" if streak >= FAIL_STREAK_LIMIT * 2 else "warn",
            "task_id": task_id,
            "stage": stage,
            "dedup_key": f"failures:{task_id}:{stage}",
            "detail": {"task_id": task_id, "stage": stage, "streak": streak, "status": status},
            "message": f"任务 {task_id} 连续 {streak} 次没有一次通过（现在是 {status}）",
        })

    # ---- 超时。只看最近一小时，且只看「比已知最慢还慢一倍」的调用。
    for task_id, stage, ms, calls in _q(
        """
        SELECT task_id, stage, max(latency_ms) AS ms, count(*) AS calls
        FROM spans
        WHERE ts > now() - (%s * interval '1 minute') AND latency_ms IS NOT NULL
        GROUP BY 1, 2 HAVING max(latency_ms) >= %s
        """,
        (RECENT_MINUTES, SLOW_MS),
    ):
        out.append({
            "kind": "slow",
            "severity": "warn",
            "task_id": task_id,
            "stage": stage,
            "dedup_key": f"slow:{task_id}:{stage}",
            "detail": {"task_id": task_id, "stage": stage, "ms": ms, "calls": calls},
            "message": f"任务 {task_id} 的 {stage} 阶段有一次调用花了 {ms} ms（阈值 {SLOW_MS} ms）",
        })

    # ---- 无进展。running 但 updated_at 不动。
    for task_id, stage, updated_at in _q(
        """
        SELECT id, stage, updated_at FROM tasks
        WHERE status = 'running' AND updated_at < now() - (%s * interval '1 minute')
        """,
        (STALL_MINUTES,),
    ):
        out.append({
            "kind": "stalled",
            "severity": "high",
            "task_id": task_id,
            "stage": stage,
            "dedup_key": f"stalled:{task_id}",
            "detail": {"task_id": task_id, "stage": stage, "updated_at": updated_at.isoformat()},
            "message": f"任务 {task_id} 停在 running 超过 {STALL_MINUTES} 分钟没有任何更新",
        })

    # ---- 成本。今日累计，跨任务。
    for (cost,) in _q(
        "SELECT cost_usd FROM mon_cost_daily WHERE day = date_trunc('day', now())"
    ):
        if float(cost or 0) >= COST_WARN_USD:
            out.append({
                "kind": "cost",
                "severity": "warn",
                "task_id": None,
                "stage": None,
                "dedup_key": "cost:today",
                "detail": {"usd": float(cost), "limit_usd": COST_WARN_USD},
                "message": f"今天已花 ${float(cost):.4f}，达到预警线 ${COST_WARN_USD:.2f}",
            })
    return out


def record(f: dict) -> dict:
    """把一条发现落成告警，新告警顺带发一条通知（MON5 + MON6）。"""
    got = db.upsert_alert(
        kind=f["kind"],
        dedup_key=f["dedup_key"],
        severity=f["severity"],
        task_id=f.get("task_id"),
        stage=f.get("stage"),
        detail=f["detail"],
        silence_minutes=SILENCE_MINUTES,
    )
    if not got["created"]:
        return got
    # 注意 payload 里不能叫 `kind`：那是 add_event 自己的位置参数名。
    db.add_event(
        "alert.raised",
        task_id=f.get("task_id"),
        box="MON3",
        alert_kind=f["kind"],
        severity=f["severity"],
        message=f["message"],
    )
    # MON6：每个渠道写一行 notifications。没配 Telegram 时 channels() 里只有 web，
    # 配了但发不出去时那一行是 failed —— 两种都比「什么都没写」有用。
    for row in notify.dispatch(got["alert_id"], f["message"], severity=f["severity"]):
        db.add_event(
            "alert.notified",
            box="MON6",
            alert_id=got["alert_id"],
            channel=row["channel"],
            status=row["status"],
        )
    # 告警只解决「人看见」；signals 解决「谁接手」。两条路都写，互不阻塞：
    # 升级链自己出错不该让一轮巡检失败（sweep 内部已经兜底，这里再兜一层）。
    try:
        escalate_mod.emit(
            f["kind"],
            task_id=f.get("task_id"),
            stage=f.get("stage"),
            severity=f["severity"],
            source="monitor",
            message=f["message"],
            detail=f["detail"],
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("写升级信号失败：%s: %s", type(exc).__name__, exc)
    log.warning("告警 %s（%s）：%s", f["kind"], f["severity"], f["message"])
    return got


def escalate(f: dict) -> str | None:
    """MON7：把出问题的分支停在新阶段开始之前。

    只对 `queued` 的任务动手。`running` 的任务正在某个阶段里，停下来要靠取消标志
    （规格 §2「每次 LLM/容器调用前检查 flag」），那是取消开关那一层的事；
    这里**如实记一条决策说「停不了，只能等它到这个阶段结束」**，
    而不是假装已经停住了它。

    返回实际做了什么，`None` 表示没动。
    """
    rows = _q("SELECT status FROM tasks WHERE id = %s", (f["task_id"],))
    if not rows:
        return None
    status = rows[0][0]
    if status == "queued":
        db.advance_task(f["task_id"], status="waiting_approval", waiting_approval="circuit")
        db.add_event("circuit.paused", task_id=f["task_id"], box="MON7", reason=f["kind"])
        db.add_decision(
            "circuit", "auto",
            f"{f['message']}；分支停在新阶段开始之前，等人决定",
            task_id=f["task_id"],
        )
        return "paused"
    db.add_decision(
        "escalate", "auto",
        f"{f['message']}；任务正在阶段内（{status}），这一阶段结束后才会停",
        task_id=f["task_id"],
    )
    return "noted"


def gateway_budget() -> dict:
    """MON2：网关自报的额度。

    规格 §3.11 的冻结修正把 20/10/5/1% 四道线交给 LiteLLM 的 `max_budget` / `rpm` /
    `fallbacks`，**不自建额度监控器**。所以这里只去读它自报的数字，不自己算余额。

    **读团队账本，不读某把 key 的账本**：调度侧的四道线读的是 `team/info`
    （`keys.team()` 里那个端点，`budget_duration: 1d` 由网关按天重置），面板读同一份
    才和实际生效的账对得上。`/key/info` 不带 `key=` 在 D10 接库之后只会回
    `Key not found in database`——看起来像「额度读不到」，其实是读错了端点。

    读不到（网关抖了 / 还没建团队）就如实说读不到，不编一个 0 当余额：0 会被读成
    「已经用光」，而实际是「不知道」。
    """
    try:
        book = keys.team()
    except keys.KeysError as exc:  # noqa: BLE001 —— 额度读不到不该让监控线程死掉
        return {"ok": False, "detail": str(exc)[:200], "spend": None, "limit": None}
    if not book.get("team_id"):
        return {
            "ok": False,
            "detail": "网关里还没有团队账本（今天没建额度）：四道线读不到预算，调度侧按「充足」放行",
            "spend": None,
            "limit": None,
        }
    return {
        "ok": True,
        "detail": "网关自报（团队账本，按天重置）",
        "spend": book.get("spend"),
        "limit": book.get("max_budget"),
    }


def _spend_meta(row: dict) -> dict:
    """网关把我们的坐标放在**两层**里，两个位置都要认。

    实测（2026-12-02，LiteLLM 落库的 `metadata`）：
    `{"spend_logs_metadata": {"stage": "experiment", "task_id": 5782}, "litellm_model_name": …, "usage_object": …}`。

    第一版只读 `metadata["task_id"]`，于是 6947 行里命中 0 行、任务页画出
    「网关 0 / 本系统 2.7 / 差额 -2.7」——一个纯属读错层的假差额。
    """
    meta = row.get("metadata") or {}
    if not isinstance(meta, dict):
        return {}
    inner = meta.get("spend_logs_metadata")
    if isinstance(inner, dict) and inner:
        return inner
    return meta


def gateway_spend_by_task(task_id: int, *, since: str | None = None) -> dict:
    """网关账本里属于这个任务的消费：按 `metadata.spend_logs_metadata.task_id` 过滤。

    为什么要按任务切：任务页的「各阶段花费」是本系统的账（`runs.cost_usd`），
    它对不上网关时只有一种解释——有调用没落进 `runs`。切到任务粒度才看得出
    「是这个任务漏了」还是「全库都漏」。

    `since`（`YYYY-MM-DD`）由调用方按任务创建日给：网关的 `/spend/logs` 默认只
    回**今天**，只查今天会让昨天的任务显示成「网关 0」——这比读不到更容易骗人。

    读不到（网关抖了 / 版本不认这个端点）就返回 `ok: False`，让页面不画差额，
    而不是拿 0 去和本系统相减——0 会把「不知道」显示成「网关没记账」，更误导。
    """
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        # **不带日期参数**：这个网关版本的 `start_date`/`end_date` 过滤是坏的
        # （实测传 2026-11-30..今天只回 3 行，不传回 6953 行）。所以拉全量、
        # 自己按 `created_at` 的日期前缀过滤——用错的过滤会显示成「网关 0」。
        rows = keys.spend_logs()
    except keys.KeysError as exc:  # noqa: BLE001 —— 对账读不到不该让页面 500
        return {"ok": False, "detail": str(exc)[:200], "usd": None, "calls": None}
    hit = [r for r in rows if str(_spend_meta(r).get("task_id")) == str(task_id)]
    if since:
        hit = [r for r in hit if str(r.get("created_at") or "")[:10] >= str(since)[:10]]
    if not hit:
        # 分清「这个任务真没花钱」与「这批日志根本没带坐标」：后者是网关侧缺字段，
        # 页面该说「对不了账」，而不是报一个漂亮的 0。
        tagged = sum(1 for r in rows if _spend_meta(r).get("task_id") is not None)
        return {
            "ok": True,
            "usd": round(sum(float(r.get("spend") or 0) for r in hit), 6),
            "calls": 0,
            "reason": "no_task_coordinates" if tagged == 0 else "no_calls_for_task",
            "tagged_rows": tagged,
            "scanned_rows": len(rows),
        }
    return {
        "ok": True,
        "usd": round(sum(float(r.get("spend") or 0) for r in hit), 6),
        "calls": len(hit),
    }


class Monitor:
    """一分钟跑一遍的扫描器。形状和 `worker.Worker` 一样，理由也一样：
    线程静默死掉时 API 照常应答，只有队列和告警不再前进。"""

    def __init__(self, *, interval: float = SCAN_INTERVAL_S) -> None:
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.scans = 0
        self.alerts = 0
        self.escalated = 0
        self.last_scan: str | None = None
        self.last_error: str | None = None
        self.gateway: dict = {"ok": False, "detail": "还没扫过", "spend": None, "limit": None}
        # 讨论区清理：每小时一次就够——7 天前的草稿不会在某一分钟突然变成垃圾。
        self.last_prune: str | None = None
        self.pruned_total = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="wat-monitor", daemon=True)
        self._thread.start()
        log.info("监控起来了（每 %.0f 秒扫一遍）", self._interval)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def stats(self) -> dict:
        return {
            "alive": bool(self._thread and self._thread.is_alive()),
            "scans": self.scans,
            "alerts": self.alerts,
            "last_scan": self.last_scan,
            "last_error": self.last_error,
            "gateway": self.gateway,
        }

    def _loop(self) -> None:
        # 起来先等 10 秒：app 刚启动时数据库可能还没接受连接，
        # 而一次「连不上」的扫描会留下一条毫无意义的告警。
        self._stop.wait(10.0)
        while not self._stop.is_set():
            try:
                self.scan()
            except Exception as exc:  # noqa: BLE001 —— 一次扫描失败不该让线程退出
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("监控这一轮失败：%s", self.last_error)
            # 主动说话搭这趟车：它要知道「有没有任务刚落地」，而这里本来就是
            # 每轮扫一遍任务的地方。单独 try：说一句话失败不该算「监控坏了」，
            # 更不能让监控线程退出。
            try:
                # 谁收消息谁说话：拆仓之后入站口在 bot 容器，面板默认**不再 tick**
                # （`BOT_TICK_IN_PANEL=0`）。单仓部署把 bot 装在本进程里时才需要打开它。
                if os.environ.get("BOT_TICK_IN_PANEL", "0") == "1":
                    _bot = optional.bot()
                    if _bot is not None and _bot.tick_enabled():
                        _bot.tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("主动说话这一轮失败：%s: %s", type(exc).__name__, exc)
            self._stop.wait(self._interval)

    def _prune_discussions(self) -> None:
        """把过期的讨论清掉（`prune_discussions(7)`）。失败只记日志，不算监控坏了。

        为什么挂在监控里而不是写 cron：讨论区和「每分钟扫一遍」本来就同一个生命周期，
        多一个 cron 就多一处「它到底跑没跑」的疑问。
        """
        from . import intake  # 局部导入：monitor 在 import 链的前面，模块级导入会绕回去

        if self.last_prune:
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(self.last_prune)
                if age.total_seconds() < 3600:
                    return
            except ValueError:
                pass
        deleted = intake.prune(intake.KEEP_DAYS)
        self.pruned_total += int(deleted or 0)
        self.last_prune = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if deleted:
            db.add_event("discussion.prune", box="MON1", deleted=int(deleted))

    def scan(self) -> dict:
        started = time.time()
        try:
            self._prune_discussions()
        except Exception as exc:  # noqa: BLE001 —— 清理失败不该让扫描失败
            log.warning("讨论区清理这一轮失败：%s: %s", type(exc).__name__, exc)
        found = findings()
        created = merged = escalated = 0
        for f in found:
            got = record(f)
            self.alerts += 1 if got["created"] else 0
            created += 1 if got["created"] else 0
            merged += 0 if got["created"] else 1
            if f["kind"] in ESCALATING and f.get("task_id"):
                if escalate(f):
                    escalated += 1
        try:
            self.gateway = gateway_budget()
        except Exception as exc:  # noqa: BLE001
            self.gateway = {"ok": False, "detail": f"{type(exc).__name__}: {exc}", "spend": None, "limit": None}
        # 升级链：把上一轮攒下的信号过一遍（L0/L1 会动手，L2/L3 只落账）。
        # 放在 scan 末尾：先发现、再处理，同一轮里不会出现「刚报的错已经被处理」。
        try:
            self.escalated += len([h for h in escalate_mod.sweep() if h.get("applied")])
        except Exception as exc:  # noqa: BLE001
            log.warning("升级链这一轮失败：%s: %s", type(exc).__name__, exc)
        self.scans += 1
        self.last_scan = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return {
            "found": len(found),
            "created": created,
            "merged": merged,
            "escalated": escalated,
            "seconds": round(time.time() - started, 2),
        }


monitor = Monitor()


def metrics_text(numbers: dict, extra: dict | None = None) -> str:
    """Prometheus 文本格式。

    不用 `prometheus_client`：这里要暴露的是十个已有的整数，那个库会带来一整套
    注册表与装饰器，为了十行文本装一个依赖不值得。等有了直方图与标签组合爆炸再说。
    """
    lines: list[str] = []

    def gauge(name: str, help_text: str, value, **labels) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        if labels:
            tag = ",".join(f'{k}="{v}"' for k, v in labels.items())
            lines.append(f"{name}{{{tag}}} {value}")
        else:
            lines.append(f"{name} {value}")

    gauge("wat_tasks", "任务数（按状态）", numbers["tasks"])
    for status in ("queued", "running", "done", "failed", "cancelled"):
        gauge("wat_tasks_by_status", "任务数（按状态）", numbers.get(status, 0), status=status)
    gauge("wat_tasks_waiting", "等审批的任务数", numbers["waiting"])
    gauge("wat_runs_total", "阶段执行次数", numbers["runs"])
    gauge("wat_spans_total", "模型调用次数", numbers["spans"])
    gauge("wat_cost_usd_today", "今天的花费（美元）", numbers["cost_today_usd"])
    gauge("wat_cost_usd_total", "累计花费（美元）", numbers["cost_total_usd"])
    gauge("wat_gates_total", "门禁执行次数", numbers["gates_passed"], result="pass")
    lines.append(f'wat_gates_total{{result="fail"}} {numbers["gates_failed"]}')
    gauge("wat_alerts_open", "未关闭的告警数", numbers["alerts_open"])
    lines.append(f'wat_alerts_open{{severity="high"}} {numbers["alerts_high"]}')
    gauge("wat_notifications_total", "通知条数", numbers["notifications"])
    gauge("wat_max_gate_iteration", "当前最深的门禁轮次", numbers["max_iteration"])
    gauge("wat_max_fail_streak", "当前最长的连续失败", numbers["max_fail_streak"])
    for name, value in (extra or {}).items():
        gauge(f"wat_{name}", name, value)
    return "\n".join(lines) + "\n"
