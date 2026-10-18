"""监控告警（MON1–MON8，规格 §3.4）。

规格写得很明确：「MON1–MON8 不是 8 个 Agent，而是 `events` 表（append-only）＋
4 个 SQL 视图 ＋ 一个 1 分钟 cron ＋ `alerts`/`notifications` 表」。这个模块就是
那个 cron 和它的判据；四个视图在 `db/init/001_schema.sql` 末尾（`mon_*`）。

八个盒子在这里各自对应什么，写下来免得以后有人去图里找八个服务：

| 盒子 | 形态 |
|---|---|
| MON1 事件采集器 | `events` 表——worker / 门禁 / 审批本来就在写，这里不重复采集 |
| MON2 额度监控器 | 读网关自报的额度（见 `gateway_budget`）。**不自建余额计算** |
| MON3 异常检测器 | `findings()`：死循环 / 连续失败 / 超时 / 无进展 |
| MON4 成本监控器 | `mon_cost_daily` 的今日花费，阈值 `COST_WARN_USD` |
| MON5 去重与合并 | `db.upsert_alert` 的静默窗口（`SILENCE_MINUTES`） |
| MON6 通知分发 | `notify.dispatch`：`web`（页面就是通知）＋ Telegram（配了才发，没配记 `skipped`）|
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

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

from . import db, notify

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

    读不到就如实说读不到：这一版网关没有接数据库，`/key/info` 直接返回
    `Database not connected`，也就是说那四道线现在其实**没有生效**。
    把这句话显示在面板上，比画一条看起来在工作的余额条有用。
    """
    base = os.environ.get("LITELLM_BASE_URL", "http://litellm:4000").rstrip("/")
    key = os.environ.get("LITELLM_MASTER_KEY", "")
    req = urllib.request.Request(base + "/key/info", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        return {"ok": False, "detail": f"网关返回 {exc.code}：{detail}", "spend": None, "limit": None}
    except Exception as exc:  # noqa: BLE001 —— 额度读不到不该让监控线程死掉
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:200], "spend": None, "limit": None}
    info = (body or {}).get("info") or {}
    return {
        "ok": True,
        "detail": "网关自报",
        "spend": info.get("spend"),
        "limit": info.get("max_budget"),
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
        self.last_scan: str | None = None
        self.last_error: str | None = None
        self.gateway: dict = {"ok": False, "detail": "还没扫过", "spend": None, "limit": None}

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
            self._stop.wait(self._interval)

    def scan(self) -> dict:
        started = time.time()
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
        self.scans += 1
        self.last_scan = time.strftime("%Y-%m-%dT%H:%M:%S")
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
