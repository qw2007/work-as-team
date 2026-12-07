"""worker：把队列里的任务，一个阶段一个阶段地跑完。

## 它和 API 同进程

§5 的内存预算表里，自研 app 是 500 MB 一个进程（API ＋ worker ＋ APScheduler）。
所以这里就是一个后台线程，不是第二个服务。

**多实例能力不靠这个文件**，靠 `db.claim_task()` 里的 `FOR UPDATE SKIP LOCKED`：
多开一个进程，两边的循环各自捞各自的，不需要任何协调。所以这里没有任何锁、
没有选主、没有「谁在跑」的注册表——那些东西都是为一个不需要它们的问题写的。

## 一次 claim 只跑一个阶段

「一个 task = 一个大阶段」（§13 缝 1）落到代码就是这个形状：跑完一个阶段，
把 `tasks.stage` 推进一步再 `status='queued'`，然后**放手**。下一个阶段是下一次
claim 的事，可能落在另一个进程上。

这不是为了好看。两个直接后果：进程在中途死掉，重启后从 `tasks.stage` 接着跑；
以及取消和预算检查天然发生在每个阶段**开始之前**，而不是埋在某个调用链中间。

## 阶段边界是唯一允许改变决定的地方

`run_task` 开头那几行（读一次任务、看取消标志、看已花金额）就是 §13 缝 6 的落点，
也是 §3.11「切换只发生在循环边界」的落点。任何一次模型调用**内部**都不做这些判断：
一次调用跑到一半换模型或掉头，产出的东西无法归因到任何一个决定。

## 沙箱在模型之前

`_sandbox()` 排在 `agent.run_stage()` **前面**：它要花的是一次容器启动（约 0.3 秒），
而模型调用要花钱。顺序反过来等于「先付钱，再发现工作区没摆好」。

## 门禁在阶段内部（D5）

带门禁的阶段（规格 §3.3）在**阶段内部**长出一个循环：跑 → 跑门禁 → 不通就带着门禁
的原话再跑一次。阶段外面看见的形状一点没变——一次 claim 仍然只处理一个阶段，成功
仍然推进 `tasks.stage`。这就是 §13 缝 1 说的「图活在阶段内部」：加进循环的东西只在
`run_task` 里面，`StageIO` / `StageResult` 一个字都没改。

循环有三个出口，缺一个都会变成无限重试：**次数用完**、**预算用完**、
**修复没有改变任何可观测的东西**。第三个是针对这类循环最阴的失效方式写的：
模型每次都认真重写一遍、每次都不通过、每次的理由还都一样，而账在一直烧。
"""

from __future__ import annotations

import hashlib
import json
import re
import os
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import agent, commands, competitions, db, dispatch, docs, escalate, gates, judge, keys, kill, notes, optional, planner, policies, registry, sandbox, templates
from . import optional
from .contract import StageIO

# 用 uvicorn 的 logger，不是偷懒：`docker compose logs` 里出现的东西是 uvicorn
# 配置好的那几个 logger，另起一个根 logger 的话，INFO 级别会被静默丢掉——
# 而「日志看起来正常、实际什么都没记」是最难发现的一类故障。
log = logging.getLogger("uvicorn.error")


def _push(task_id: int, kind: str, **kwargs) -> None:
    """任务进展推给建任务的人。

    没装 bot 的部署里没有收件人，这条推送直接跳过——推送是锦上添花，
    不能因为「没装 bot」把流水线本身弄挂。
    """
    payload = {"task_id": int(task_id), "push_kind": str(kind)}
    for name in ("stage", "note", "attempt"):
        if kwargs.get(name) not in (None, ""):
            payload[name] = kwargs[name]
    # 订阅式（2026-11-13）：worker 只陈述事实，发不发、怎么发归 bot 的订阅方
    # （`app/bot/task_notify.py`）。没装 bot 时这条只是账本里多一条事件。
    try:
        from . import bus

        bus.publish("task.progress", **payload)
    except Exception:  # noqa: BLE001 —— 推送是锦上添花，不能把流水线弄挂
        log.warning("task.progress 落库失败（任务照常跑）", exc_info=True)
    # 拆进程的部署里订阅方在 bot 容器，进程内总线送不到——补一条单向 HTTP。
    # `forward()` 在没有 bot 容器地址时返回 None（不拆的部署不经过这里）。
    try:
        from . import bot_push

        bot_push.forward(int(task_id), str(kind), stage=kwargs.get("stage") or "",
                         note=kwargs.get("note") or "",
                         attempt=int(kwargs.get("attempt") or 0))
    except Exception:  # noqa: BLE001
        log.warning("推送给 bot 容器时出错（任务照常跑）", exc_info=True)

IDLE_SLEEP_S = 2.0

# P5.1：同一个进程里开几个 worker 线程。
#
# 为什么是线程不是副本：领取的正确性靠 `claim_task` 的 `FOR UPDATE SKIP LOCKED`，
# 与「几个进程」无关；线程省掉拆 web/worker、改 compose、改健康检查那一整套运维面。
# 代价是崩溃半径共享（一个线程把进程弄崩，全死）——单机单用户的规模下可以接受。
# 缺省 1 = 行为与之前完全一致；上限 8，防止有人一激动把连接池打空。
WORKER_THREADS = max(1, min(int(os.environ.get("WORKER_THREADS") or 1), 8))

# 一次任务允许自动重试几次。默认 1：第一次失败多半是偶发（网关抽风、扫描超时），
# 第二次还失败就是这条流水线本身的问题，再自动烧钱没有意义。
RETRY_MAX = int(os.environ.get("TASK_RETRY_MAX") or 1)
# 一次模型尝试的最低成本（P4 的 #654 实测：dev 一轮 $0.02–0.05）。任务余额低于
# 这个数就别再开新一轮了——开了也是半途因为网关拒绝而停在原地，还不如直接交给人。
MIN_ATTEMPT_USD = float(os.environ.get("MIN_ATTEMPT_USD") or 0.005)

# 四道线读一次网关账本，管这么久。理由见 `_budget_gate`：它是分钟级的判断，
# 而 worker 每 2 秒扫一次队列。
BUDGET_TTL_S = 30.0

# 日预算闸门的上限来自环境变量；0 或没设 = 不设闸门（默认）。
DAILY_BUDGET_ENV = "DAILY_BUDGET_USD"

def daily_allows(spend: float, limit: float) -> bool:
    """日预算闸门的判定本身。单独拎出来是为了能被冒烟直接断言。"""
    return limit <= 0 or spend < limit


# 闸门「关着」的时候，队列看着像没人管：worker 每 2 秒空转一次、什么都没写。
# 2026-11-30 我为了这件事查了半小时——先怀疑 worker 死了，再怀疑 SQL，最后才
# 想到日预算。所以闸门状态要能被看见：一个模块级快照给 `/health` 读，一条
# 5 分钟节流的事件给时间线读（不节流就是每 2 秒一条，把真假告警淹掉）。
_GATE: dict = {"gate": None, "since": None, "spend": None, "limit": None, "events": 0}
_GATE_EVENT_AT = 0.0
GATE_EVENT_EVERY_S = 300.0


def gate_state() -> dict:
    """当前有没有闸门把领取挡着（`gate=None` 表示没挡）。"""
    return dict(_GATE)


def _mark_gate(gate: str, spend: float, limit: float) -> None:
    global _GATE_EVENT_AT
    if _GATE["gate"] != gate:
        _GATE.update({"gate": gate, "since": datetime.now(timezone.utc).isoformat()})
    _GATE.update({"spend": spend, "limit": limit})
    now = time.monotonic()
    if now - _GATE_EVENT_AT < GATE_EVENT_EVERY_S:
        return
    _GATE_EVENT_AT = now
    _GATE["events"] = int(_GATE.get("events") or 0) + 1
    try:
        db.add_event("worker.gated", box="E", gate=gate,
                     spend_usd=round(float(spend), 6), limit_usd=round(float(limit), 6))
    except Exception as exc:  # noqa: BLE001 —— 记不下来也不该让闸门崩掉
        log.warning("闸门事件没写进库：%s", exc)


def _clear_gate() -> None:
    if _GATE["gate"] is not None:
        _GATE.update({"gate": None, "since": None, "spend": None, "limit": None})


GATE_LOG_DIR = "reports/gates"


def dump_gate_outputs(task_dir: Path, stage_id: str, got: list[dict]) -> list[str]:
    """把门禁输出落到 `<task>/reports/gates/<stage>-<gate>.log`，返回写过的路径。

    为什么必须落盘：`Q10` 的读数是**门禁跑出来的**，只存在数据库里。下一阶段
    （evaluate）的输入是文件，它看不到 `gate_runs`——于是模型只能写「未验证」，
    评审再拿这句话判它不合格。把输出写进工作区，下一阶段才有东西可引用。
    同一 `<stage>-<gate>` 只保留最近一次：读数是当轮的，不是历史账本。
    """
    path = task_dir / GATE_LOG_DIR
    path.mkdir(parents=True, exist_ok=True)
    written = []
    for g in got:
        text = g.get("output")
        if not text:
            continue
        target = path / f"{stage_id}-{g['gate']}.log"
        target.write_text(
            f"# {stage_id} / {g['gate']} / {g['result']} / exit={g.get('exit_code')}\n"
            + str(text).rstrip()
            + "\n",
            encoding="utf-8",
        )
        written.append(str(target))
    return written


def entry_box(position: int) -> str | None:
    """阶段 N 的**入口盒子** id（G1 / DES1 / PRO1 / DEV1 / ENG1 / DEL1）。

    模板里的阶段顺序就是 registry 里的阶段编号，所以这里按下标查表。
    查不到返回 `None`：一条事件不带 box 只是不点亮任何格子；而编一个 box 出来
    会在墙上点亮一个不存在的组件，后者更难发现。
    """
    ids = [b.id for b in registry.BOXES if b.kind == "stage" and b.stage == position]
    return ids[0] if ids else None


def _retry_attempts(task_id: int) -> int:
    """这个任务已经自动重试过几次（读 `task.retry` 事件，不另加列）。"""
    try:
        return db.count_events(task_id, "task.retry")
    except Exception:  # noqa: BLE001 —— 读不到就当没重试过，最坏是多试一次
        return 0


class Worker:
    def __init__(self, *, idle_sleep: float = IDLE_SLEEP_S) -> None:
        self._idle_sleep = idle_sleep
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.claims = 0
        # 没有单独的 stages_run：一次领取就是跑一个阶段，claims 就是它。
        self.last_error: str | None = None
        self.last_activity: str | None = None
        # 四道线的当前一格。只用来「变化时记一行日志」——每 2 秒刷一次同样的
        # 「还剩 6%」会把真正有用的那几行淹掉。
        self._budget_text = ["unknown"]
        self._budget_at = 0.0
        # 日预算告警的去重时刻：同一根告警 10 分钟只响一次。
        self._day_alert_at = 0.0

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._threads and any(t.is_alive() for t in self._threads):
            return
        self._stop.clear()
        # 每个线程一个名字（`wat-worker-1`…），这个名字会写进 tasks.worker_id，
        # 于是「卡在 running 的任务是谁在跑」不用再靠猜。
        self._threads = []
        for i in range(1, WORKER_THREADS + 1):
            self._threads.append(
                threading.Thread(target=self._loop, args=(f"wat-worker-{i}",),
                                 name=f"wat-worker-{i}", daemon=True))
        for t in self._threads:
            t.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads or []:
            t.join(timeout=timeout)
        self._threads = []

    def stats(self) -> dict:
        alive = [t for t in (self._threads or []) if t.is_alive()]
        return {
            "alive": bool(alive),
            "threads": len(alive),
            "configured_threads": WORKER_THREADS,
            "thread_names": [t.name for t in alive],
            "claims": self.claims,
            "stages_run": self.claims,
            "last_activity": self.last_activity,
            "last_error": self.last_error,
            # 四道线的一格：`ok` / `warn` / `stop_new` / `switch` / `pause`，
            # 以及 `unknown`（网关的管理接口读不到）。
            "budget_line": self._budget_text[0],
        }

    def _loop(self, name: str = "wat-worker-1") -> None:
        log.info("worker 起来了（%s，空闲每 %s 秒扫一次队列）", name, self._idle_sleep)
        while not self._stop.is_set():
            try:
                if not self.run_once(worker_id=name):
                    self._stop.wait(self._idle_sleep)
            except Exception as exc:  # noqa: BLE001 —— 循环本身绝不允许死掉
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("worker 循环出错（%s），%s 秒后重试", name, self._idle_sleep)
                self._stop.wait(self._idle_sleep)
        log.info("worker 停了（%s）", name)

    # ---------------------------------------------------------------- 一次 claim
    def run_once(self, worker_id: str | None = None) -> bool:
        """捞一个任务跑一个阶段。捞到返回 True。"""
        # ponytail: 没有 reaper——进程正好在这个阶段中途被杀，任务就永远停在
        # 'running'。现在靠人在控制台看见并重发（D4 阶段没有真数据，不值得为它
        # 写一个超时回收线程）；D7 做急停／恢复动作时一起定「卡多久算死」。
        #
        # §3.11 的四道线里有一条是**调度侧**的决定：「剩余不足 10% 就停止接新任务」。
        # 它不是网关的字段，所以查在这里——但读的是网关的账本（keys.team），
        # 不是自己另记一份。这就是「不自建额度监控器」的边界。
        if not self._daily_gate():
            return False
        if not self._budget_gate():
            return False
        task = db.claim_task(worker_id=worker_id)
        if task is None:
            return False
        self.claims += 1
        task_id = task["id"]
        # 虚拟 Key 在 claim 之后、花任何模型钱之前签发：它的 max_budget 是
        # 「这个任务还剩多少」，所以超预算由网关在发请求那一刻拒绝。
        api_key = self._issue_key(task)
        try:
            if dispatch.should_plan(task):
                outcome = self._plan_then_run(task, api_key=api_key)
            else:
                outcome = self.run_task(task, api_key=api_key)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("任务 %s 跑挂了", task_id)
            db.add_event("error", task_id=task_id, error=f"{type(exc).__name__}: {exc}")
            db.add_decision("route", "auto", f"任务 {task_id} 抛异常，标记为 failed", task_id=task_id)
            db.advance_task(task_id, status="failed")
            _push(task_id, "task.failed", note=f"跑挂了：{type(exc).__name__}: {exc}")
            outcome = "failed"
        finally:
            # 一个阶段一把 key：阶段结束就回收。留在库里的是 `LiteLLM_SpendLogs`
            # 里逐次调用的账，不是 key 本身。
            if api_key:
                keys.revoke(api_key)
            # P4：这一条如果是子任务，它刚落到终态（done/failed/cancelled 之一），
            # 这时才谈得上「父任务的子任务是不是都齐了」。
            try:
                dispatch.settle_child(task_id)
            except Exception as exc:  # noqa: BLE001 —— 收口失败不回头改子任务的结论
                log.warning("任务 %s 的父任务收口失败：%s", task_id, exc)
        self.last_activity = f"task {task_id} → {outcome}"
        log.info("任务 %s 本次结果：%s", task_id, outcome)
        return True

    # ------------------------------------------------------- 预算四道线 ／ 虚拟 Key
    def _daily_gate(self) -> bool:
        """今天的总花费到上限了吗。到点就不再领新任务。

        与 `_budget_gate` 的分工：那条读网关的团队账本（按 budget_duration 滚动，
        可能跨天），这条读自己的 `runs`（只算今天）。网关管单次请求，这里管一天
        的总量——两者互补，不能互相替代。

        读不到数据库时**放行**，理由同 `_budget_gate`：这是省钱闸门，不是安全
        边界，不该拥有让整个流水线停摆的否决权。
        """
        limit = float(os.environ.get(DAILY_BUDGET_ENV) or 0)
        if limit <= 0:
            return True
        try:
            spend = db.today_spend()
        except Exception as exc:  # noqa: BLE001 —— 见上面的理由
            self.last_error = f"日预算读不到：{type(exc).__name__}: {exc}"
            log.warning("日预算读不到，本轮回退为放行：%s", self.last_error)
            return True
        if daily_allows(spend, limit):
            _clear_gate()
            return True
        now = time.monotonic()
        _mark_gate("daily", spend, limit)
        if now - self._day_alert_at > 600:
            self._day_alert_at = now
            log.warning("今日已花 %.4f / 上限 %.2f，暂停领取新任务", spend, limit)
            try:
                db.upsert_alert(
                    kind="budget",
                    dedup_key="budget:daily",
                    severity="warn",
                    detail={"spend_today": spend, "limit": limit},
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("日预算告警没写进库：%s", exc)
        return False
    def _budget_gate(self) -> bool:
        """还能不能接新任务。网关的管理接口坏掉时**放行**并留一条 error 事件。

        放行的理由：这条线是为了省钱，不是为了安全。管理接口挂了就把整条流水线
        停住，等于让一个附加功能拥有否决主干的能力。

        结果缓存 `_budget_ttl` 秒：worker 每 2 秒扫一次队列，每次扫两次 HTTP 是
        白花；而四道线本来就是「分钟级」的判断，2 秒的精度没有意义。
        """
        now = time.monotonic()
        if now - self._budget_at < BUDGET_TTL_S:
            return self._budget_text[0] in ("ok", "warn", "switch")
        try:
            state = keys.state()
        except Exception as exc:  # noqa: BLE001 —— 见上面的理由
            self._budget_text[0] = "unknown"
            self._budget_at = now
            return True
        name = state.get("line") or "ok"
        if name != self._budget_text[0]:
            self._budget_text[0] = name
            log.info("预算四道线：%s（剩余 %s）", name, state.get("ratio"))
        self._budget_at = now
        return name in ("ok", "warn", "switch")

    def _issue_key(self, task: dict) -> str | None:
        """按「任务还剩多少」签一把 key。签不出来就回落到 master key。"""
        budget = float(task.get("budget_usd") or 0.0)
        spent = float(task.get("spent_usd") or 0.0)
        remaining = (budget - spent) if budget > 0 else 0.0
        try:
            issued = keys.mint(
                alias=f"task-{task['id']}-{task['stage']}",
                budget_usd=remaining,
                metadata={"task_id": task["id"], "stage": task["stage"]},
            )
        except Exception as exc:  # noqa: BLE001
            db.add_event("error", task_id=task["id"], box="CB",
                         error=f"虚拟 key 没签成，这一阶段用 master key：{exc}")
            return None
        if issued.get("key"):
            db.add_event("budget.key", task_id=task["id"], box="CB",
                         max_budget=issued.get("max_budget"), rpm=issued.get("rpm"))
        return issued.get("key")

    def _plan_then_run(self, task: dict, *, api_key: str | None = None) -> str:
        """先让规划者拆一次，拆成就把任务变成「容器」，拆不成就按老路跑。

        三条出口，都写进账本：
        - `dispatched`：规划落库、子任务已建；父任务自己不跑阶段；
        - `waiting_approval`：规划者用 `ask_human` 问了人；
        - 其余：规划失败或没拆出东西——**回退**到 `run_task`，不因为规划挂了而
          让一个本来能跑的任务失败（规划是优化项，不是前置条件）。
        """
        task_id = int(task["id"])
        row = db.get_task(task_id) or {}
        enriched = {
            **task,
            "spent_usd": float(row.get("spent_usd") or task.get("spent_usd") or 0.0),
            "task_dir": str(sandbox.task_dir(task_id)),
        }
        try:
            out = planner.run(enriched, api_key=api_key)
        except Exception as exc:  # noqa: BLE001 —— 见方法注释：规划是优化项
            log.exception("任务 %s 规划抛异常，回退到不拆", task_id)
            out = {"ok": False, "cost": 0.0, "note": f"{type(exc).__name__}: {exc}"}
        cost = float(out.get("cost") or 0.0)
        if cost:
            db.advance_task(task_id, spent_delta=cost)
        if out.get("asked") and not out.get("ok"):
            db.advance_task(task_id, status="waiting_approval", waiting_approval="planner")
            db.add_event("human.waiting", task_id=task_id, box="PL", stage="planner",
                         question=out["asked"][:500])
            _push(task_id, "await.approval", stage="planner")
            return "waiting_approval"
        if out.get("ok"):
            created = list(out.get("created") or [])
            db.add_event("planner.dispatched", task_id=task_id, box="PL",
                         children=created, cost_usd=cost)
            # 父任务从这一刻起「在等孩子」，不能继续停在 running：
            # running 是「本进程正在跑这一条」的意思，而父任务自己已经不跑了。
            # 停在 running 的后果实测过一次（#3702）：十分钟后一旦 app 重启，
            # `db.abandon_running()` 把所有 running 一律标 failed，于是
            # 「孩子 done、父任务 failed」这种假失败就出现了。
            db.advance_task(task_id, status="waiting_children")
            # 推送类别是 bot 侧的枚举（`task_push.KINDS`），规划这件事还没有类别；
            # 硬塞一个未知值会让 `push()` 抛 ValueError，然后被 `run_once` 的兜底
            # 记成「任务跑挂了」——#649 就是这么把规划成功的父任务标成 failed 的。
            # 所以这里只落账本，等 bot 侧加了类别再接。
            return "dispatched"
        log.warning("任务 %s 规划没拆出结果（%s），按不拆继续", task_id, out.get("note"))
        db.add_event("planner.fallback", task_id=task_id, box="PL",
                     note=str(out.get("note") or "")[:500], cost_usd=cost)
        # 落一份「试过规划、没拆」的空计划：`planner.allowed()` 见到 plan 就不再进
        # 规划，否则每个阶段被 worker 领一次就会重花一次规划钱（#648 实测每阶段一次）。
        db.set_plan(task_id, {"skipped": True, "note": str(out.get("note") or "")[:500]})
        return self.run_task(enriched, api_key=api_key)

    def run_task(self, task: dict, *, api_key: str | None = None) -> str:
        """跑**一个**阶段。这就是「一个 task = 一个大阶段」的物理形态。"""
        task_id = task["id"]
        doc = templates.load_template(task["template"])
        stages = list(doc.get("stages") or [])
        if not stages:
            db.add_event("error", task_id=task_id, error="模板里没有阶段")
            db.advance_task(task_id, status="failed")
            return "failed"

        ids = [s["id"] for s in stages]
        # P4：子任务只跑 `stage_scope` 里那几段。过滤后 `ids` 就是它自己的顺序表，
        # 末尾自然收口（`next_stage is None` → done），不需要另外记「跳过几段」。
        scope = task.get("stage_scope") or None
        if scope:
            ids = [sid for sid in ids if sid in scope]
            if not ids:
                db.add_event("error", task_id=task_id,
                             error=f"stage_scope {scope} 与模板阶段没有交集")
                db.advance_task(task_id, status="failed")
                return "failed"
        by_id = {s["id"]: s for s in stages}
        position = ids.index(task["stage"]) if task["stage"] in ids else 0
        stage = by_id[ids[position]]

        # ---- 阶段边界：运行期唯一允许改变决定的地方（§13 缝 6）
        row = db.get_task(task_id) or {}
        if row.get("status") == "cancelled":
            db.add_event("task.cancelled", task_id=task_id, box="KS")
            db.add_decision("circuit", "human", "任务在阶段边界被取消，不再开始新阶段", task_id=task_id)
            return "cancelled"
        reason = kill.stop_reason(task_id, stage["id"])
        if reason:
            return self._cancel(task_id, stage, box=None, reason=reason, total_cost=0.0)

        spent = float(row.get("spent_usd") or 0.0)
        budget = float(row.get("budget_usd") or 0.0)
        if budget > 0 and spent >= budget:
            reason = f"已花 ${spent:.4f}，达到预算 ${budget:.4f}；停在新阶段开始之前"
            db.add_event("budget.blocked", task_id=task_id, box="CB", spent_usd=spent, budget_usd=budget)
            db.add_decision("circuit", "auto", reason, task_id=task_id, spent_usd=spent, budget_usd=budget)
            db.advance_task(task_id, status="waiting_approval", waiting_approval="budget")
            return "waiting_approval"

        # 「日额度剩余不足 1%：暂停」。它与上面那条的区别是**谁的预算**：
        # 上面是这个任务自己的钱花完了（等一个人决定要不要加），这条是整个团队
        # 今天的钱快花完了（所有任务一起停）。两条都停在这里，因为阶段边界是
        # 唯一能安全停下来的地方。
        if self._budget_text[0] == "pause":
            reason = "今天团队额度剩余不足 1%：暂停推进，任务停在阶段边界"
            db.add_event("budget.blocked", task_id=task_id, box="CB", line="pause")
            db.add_decision("circuit", "auto", reason, task_id=task_id, line="pause")
            db.advance_task(task_id, status="waiting_approval", waiting_approval="budget")
            return "waiting_approval"

        tier = stage.get("tier") or "code-cheap"
        # 「剩余不足 5%：强制切换」在这里生效。规格的措辞是「切换只发生在循环边界」，
        # 阶段边界比循环边界更保守——一个阶段内部一次都不换。
        if self._budget_text[0] == "switch" and tier not in ("code-cheap", "judge"):
            db.add_decision(
                "route", "auto",
                f"日额度剩余不足 5%：档位 {tier} → code-cheap（只在阶段边界换）",
                task_id=task_id, from_tier=tier, to_tier="code-cheap",
            )
            tier = "code-cheap"
        box = entry_box(position + 1)
        template_id = doc.get("id") or task["template"]
        gate_ids = [g for g in (stage.get("gates") or [])]
        loop_cfg = stage.get("loop") or {}
        max_iter = max(1, int(loop_cfg.get("max_iter") or 1))
        loop_budget = float(loop_cfg.get("budget_usd") or 0.0)
        # §3 的阶段预算：一个阶段烧穿它就该停，而不是等到 max_iter 或任务总预算。
        # 默认 0.08 来自 #633 的教训：dev 一次 dsh 尝试 $0.01–0.05，原来 0.30 的闸
        # 要等到第四次尝试才拦，一个没收敛的 dev 就烧到 $0.61。模板可用
        # `loop: {max_cost_usd: …}` 覆盖（实验类阶段需要更大就给更大的数）。
        #
        # **还要和「这个任务还剩多少」取小**：拆分子任务之后，一个 $0.03 的子任务
        # 照样会被 0.08 的闸放过（#654 实测花了 $0.1045，是预算的 3.5 倍）。
        # 阶段闸管「一轮别太贵」，任务余额管「这条任务总共别超」，两者都要生效。
        raw_cap = float(loop_cfg.get("max_cost_usd") or 0.08)
        # run_id 在这一阶段真正记账之后才有值（见下面 `_record`）。但「余额不够
        # 任何一次尝试」这一条要在开跑之前判、也会走 `_failed`，所以先占位：
        # 否则就是 #661 那个 `UnboundLocalError: cannot access local variable
        # 'run_id'`——它在最该省钱的检查点上把任务炸掉了。
        run_id: int | None = None
        row_now = db.get_task(task_id) or {}
        task_left = round(
            float(row_now.get("budget_usd") or 0.0) - float(row_now.get("spent_usd") or 0.0), 6
        )
        if 0 < task_left < MIN_ATTEMPT_USD:
            return self._failed(
                task_id, stage, run_id, box, "need_human",
                f"任务剩余预算 ${task_left:.4f} 已不够任何一次尝试（<$ {MIN_ATTEMPT_USD}），"
                f"停在这里而不是把闸花穿",
                total_cost, terminal=True,
            )
        stage_cap = min(raw_cap, task_left) if task_left > 0 else raw_cap
        stage_cost = 0.0
        # 同一个门禁、同一句原话连续出现两次就停：换汤不换药的重试是纯烧钱。
        # （#633 的教训：第三次还一样的时候，第四次不会自动变好；让它交给人。）
        last_gate_sig = ""
        same_gate_repeat = 0
        verify_repairs = 0
        verify_cfg = stage.get("verify")
        accept_ok = False
        base_inputs = {
            "title": task["title"],
            "brief": task.get("brief") or "",
            "stage_name": stage.get("name") or stage["id"],
            "prior": self._prior(task_id, ids, position),
            "writable": sorted(
                d for d, mode in sandbox.matrix(stage.get("workspace")).items() if mode == "rw"
            ),
        }

        db.add_event("stage.start", task_id=task_id, box=box, stage=stage["id"], tier=tier)
        log.info("任务 %s 阶段 %s（档位 %s）开始", task_id, stage["id"], tier)

        # B1 的最小推送：第一阶段开始要让建任务的人看得见——不然他只能隔一会儿
        # 去面板刷。只在 position == 0 发一条；B2 才做每阶段限流与静默时段。
        _bot = optional.bot()
        if position == 0 and task.get("created_by") and _bot is not None:
            # 没装 bot 的部署里「建任务入口」也不存在，这条推送自然没有收件人。
            _bot.tell(
                task["created_by"],
                f"任务 #{task_id} 开始跑了：{stage.get('name') or stage['id']}（{tier}）\n"
                f"{_bot.panel_link(task_id)}",
            )

        # 沙箱要在花模型钱之前跑（§3.10）：先把这个阶段的工作区摆好，并让容器
        # 自己证明模板里那份挂载矩阵真的生效。
        self._sandbox(task_id, stage)
        mounts = sandbox.matrix(stage.get("workspace"))
        task_dir = sandbox.task_dir(task_id)
        # run / check 两件工具要向 worker 借「任务号 + 挂载 + 这个阶段放行的名字」：
        # 工具自己不去读模板（那是模板的事），也不自己猜挂载（猜错就是挂错目录）。
        tool_ctx = {
            "task_id": task_id,
            "mounts": mounts,
            "stage": stage["id"],
            "allowed_commands": list(stage.get("commands") or []),
            "allowed_checks": list(stage.get("checks") or []),
            "timeout": 1800,
        }

        total_cost = 0.0
        iteration = 0
        # 升级链的 `rework` 会在上一轮失败时留一页「这次换什么做法」。
        # 读完就删：它只对紧接着的这一轮有效，留着会让后面的正常重跑也背着旧结论。
        feedback: str | None = notes.read_rework(task_dir, stage["id"]) or None
        if feedback:
            notes.clear_rework(task_dir, stage["id"])
        prev_sig: str | None = None
        result = None
        run_id = None

        while True:
            # 规格 L79 的原文是「每次 LLM / 容器调用前检查 flag」。一次 run_stage 就是
            # 一次 LLM 调用，所以检查放在循环开头；gates.run 之前再检查一次（那是容器）。
            # 停在这里是唯一能省下钱的位置：等到阶段边界，这一轮已经花完了。
            reason = kill.stop_reason(task_id, stage["id"])
            if reason:
                return self._cancel(task_id, stage, box, reason, total_cost)

            io = StageIO(
                task_id=str(task_id),
                stage=stage["id"],
                template=template_id,
                tier=tier,
                budget_usd=loop_budget,
                spent_usd=spent + total_cost,
                inputs=dict(base_inputs, feedback=feedback, iteration=iteration + 1),
                handoffs=notes.read_all(task_dir, ids[:position]),
            )
            # 账本坐标：这两行决定了 LiteLLM spend logs 里能不能按阶段对账。
            agent.set_spend_meta({
                "task_id": io.task_id, "stage": io.stage, "template": io.template,
            })
            started = datetime.now(timezone.utc)
            tool_hits: list[dict] = []
            if stage.get("agent") == "dsh":
                # 第三条路：整个阶段交给 DSH 会话。契约不变——产物、门禁、记账、
                # 审批、急停都在下面原样发生，变的只是「谁来干活」。
                result, calls = agent.run_stage_dsh(
                    io,
                    stage["prompt"],
                    task_dir=task_dir,
                    # DSH 直接写盘，产物得从它被允许写的目录里收（见 _collect_artifacts）
                    dirs=[d for d, mode in mounts.items() if mode == "rw"],
                    timeout_s=int(os.environ.get("DSH_STAGE_TIMEOUT_S") or 1200),
                )
            elif stage.get("tools") and agent.tool_rounds() > 0:
                result, calls = agent.run_stage_agent(
                    io,
                    stage["prompt"],
                    tool_names=stage["tools"],
                    root=sandbox.task_dir(task_id),
                    max_tokens=stage.get("max_tokens"),
                    api_key=api_key,
                    before_round=lambda: kill.stop_reason(task_id, stage["id"]),
                    on_tool=tool_hits.append,
                    ctx=tool_ctx,
                )
            else:
                result, calls = agent.run_stage(
                    io,
                    stage["prompt"],
                    max_tokens=stage.get("max_tokens"),
                    api_key=api_key,
                    extra_system=competitions.rubric_for(template_id),
                )
            run_id = self._record(task_id, stage, template_id, started, result, calls)
            total_cost += result.cost_usd
            stage_cost += result.cost_usd
            # 子代理的花费不在这条 StageResult 里（它是工具层发起的调用），
            # 但钱要从同一个预算池里扣；漏掉它就是「预算看起来没超、账单超了」。
            sub_cost = sum(tool_ctx.pop("cost_sink", []) or [])
            total_cost += sub_cost
            stage_cost += sub_cost
            # 止损就查在**这一次调用回来之后**：一次 dsh 会话可能自己就花掉 $1.24
            # （2026-11-08 #577 的实测），等到下一次重试边界才查，等于多花一倍。
            if stage_cost >= stage_cap:
                return self._failed(
                    task_id, stage, run_id, box, "need_human",
                    f"阶段预算 ${stage_cap:.2f} 已用完（本阶段已花 ${stage_cost:.4f}，"
                    f"这一次 ${result.cost_usd:.4f}），停止循环",
                    total_cost, terminal=True,
                )
            self._materialise(task_id, stage, result, run_id)
            for hit in tool_hits:
                self._record_tool(task_id, stage, run_id, hit)

            # 模型调用是整条链路上最长的一步（15–90 秒），而它不可打断。急停如果只查在
            # 调用之前，在这个窗口里插的旗子要等到**下一次**调用才会生效 —— 那一步可能
            # 已经把这一阶段的活干完了，人按了停却看到它在往前走。所以调用一回来立刻
            # 再查一次：产物已经记账、文件已经落盘，然后停在这里。
            reason = kill.stop_reason(task_id, stage["id"])
            if reason:
                return self._cancel(task_id, stage, box, reason, total_cost)

            if result.status != "pass":
                # 「产物不可用」不是「交付了但不够好」：截断、空答复都属于没交付。
                # 它们恰恰是「把话说短一点」就能修好的失败，所以带原话重跑一次，
                # 与门禁失败共用 max_iter 的预算；重跑时上一版正文在 note 里。
                if iteration + 1 < max_iter and result.note:
                    feedback = result.note
                    iteration += 1
                    log.info("任务 %s 阶段 %s 产物不可用（%s），带原话重跑第 %d 次",
                             task_id, stage["id"], result.status, iteration + 1)
                    continue
                return self._failed(task_id, stage, run_id, box, result.status,
                                    result.note, total_cost)

            if not gate_ids:
                # 没有门禁的阶段（探针、ping 这类）也要过出口验收：验收不是
                # 「门禁的附加项」，而是最后一个关。少了这一段，`verify` 会被
                # 静默跳过（2026-11-10 发现：把验收挪进循环后，gates: [] 的
                # 模板直接 break 掉，等于没验收）。
                if verify_cfg:
                    ok, detail = Worker._verify_stage(task_id, stage, mounts)
                    db.add_event("stage.verify", task_id=task_id, run_id=run_id, box=box,
                                 stage=stage["id"], ok=ok,
                                 command=detail.get("command"),
                                 exit_code=detail.get("exit_code"),
                                 expect_exit=detail.get("expect_exit"),
                                 seconds=detail.get("seconds"), tail=detail.get("tail"))
                    if ok:
                        accept_ok = True
                        break
                    if (verify_repairs < 1 and iteration + 1 < max_iter
                            and stage_cost < stage_cap):
                        verify_repairs += 1
                        iteration += 1
                        # 这一轮修复尝试也计入 attempts：代价已经付了，系统应该在
                        # 同一阶段上更早承认「不是手误」，而不是等下一次 emit 才数。
                        try:
                            db.record_attempt("verify.failed", task_id=task_id,
                                              stage=stage["id"], note="验收修复回合")
                        except Exception as exc:  # noqa: BLE001
                            log.warning("记修复回合出错：%s: %s", type(exc).__name__, exc)
                        db.add_event("stage.verify.retry", task_id=task_id, run_id=run_id,
                                     box=box, stage=stage["id"],
                                     command=detail.get("command"),
                                     exit_code=detail.get("exit_code"),
                                     expect_exit=detail.get("expect_exit"))
                        feedback = (Worker._verify_feedback(detail)
                                    + self._previous_text(result.artifacts))
                        log.info("任务 %s 阶段 %s 验收没过，带着命令与退出码重跑第 %d 次",
                                 task_id, stage["id"], iteration + 1)
                        continue
                    return self._verify_failed(task_id, stage, run_id, box, detail, total_cost)
                break

            reason = kill.stop_reason(task_id, stage["id"])
            if reason:
                return self._cancel(task_id, stage, box, reason, total_cost)

            # ---- Q1–Q7：命令门禁；scan（如 no-lb-read）也在这里。一条一容器，
            # 第一条失败就停（规格 §3.3 的箭头链）。
            got = gates.run(
                gate_ids,
                task_id=task_id,
                mounts=mounts,
                task_dir=task_dir,
                iteration=iteration,
                stop_on_fail=True,
                # 扫描门禁要连这一阶段的文档一起看：「代码去拉 leaderboard」与
                # 「答案里写着按 LB 调参」是同一件事的两种形态。
                documents=tuple(
                    a.content for a in result.artifacts
                    if a.kind == "document" and a.content
                ),
            )
            for g in got:
                self._record_gate(task_id, run_id, stage["id"], g, iteration)
            # 读数落盘，下一阶段才读得到（理由见 `dump_gate_outputs`）。
            dump_gate_outputs(task_dir, stage["id"], got)

            if any(g["result"] == "fail" for g in got):
                note = self._gate_feedback(got) + self._previous_text(result.artifacts)
                documents = ()
            else:
                # ---- Q8 评审 ＋ Q9 判定：两条都通过，这一阶段才算过了门禁
                verdict, note = self._review(task_id, run_id, stage, base_inputs["title"],
                                             iteration, result, got, api_key=api_key)
                if verdict == "pass":
                    # ---- 出口验收：由系统在沙箱里跑，退出码说了算。放在
                    # 「门禁与评审都过了」之后、`break` 之前——它才是最后一关。
                    if verify_cfg:
                        ok, detail = Worker._verify_stage(task_id, stage, mounts)
                        db.add_event("stage.verify", task_id=task_id, run_id=run_id, box=box,
                                     stage=stage["id"], ok=ok,
                                     command=detail.get("command"),
                                     exit_code=detail.get("exit_code"),
                                     expect_exit=detail.get("expect_exit"),
                                     seconds=detail.get("seconds"), tail=detail.get("tail"))
                        if ok:
                            accept_ok = True
                            break
                        # 没过：先给执行者一次「看着报错改」的机会。它能拿到的不是
                        # 一句「没过」，而是命令、退出码、期望值与输出尾部——没有
                        # 这些，模型只能瞎猜，而瞎猜通常表现为「重写一遍同样的东西」
                        # （#661 那种）。只给一次：第二次还不过，交给升级链。
                        if (verify_repairs < 1 and iteration + 1 < max_iter
                                and stage_cost < stage_cap):
                            verify_repairs += 1
                            iteration += 1
                            # 同前面：修复回合也要计数，升级链才能早一步升 L3。
                            try:
                                db.record_attempt("verify.failed", task_id=task_id,
                                                  stage=stage["id"], note="验收修复回合")
                            except Exception as exc:  # noqa: BLE001
                                log.warning("记修复回合出错：%s: %s",
                                            type(exc).__name__, exc)
                            db.add_event("stage.verify.retry", task_id=task_id, run_id=run_id,
                                         box=box, stage=stage["id"],
                                         command=detail.get("command"),
                                         exit_code=detail.get("exit_code"),
                                         expect_exit=detail.get("expect_exit"))
                            feedback = (Worker._verify_feedback(detail)
                                        + self._previous_text(result.artifacts))
                            log.info("任务 %s 阶段 %s 验收没过，带着命令与退出码重跑第 %d 次",
                                     task_id, stage["id"], iteration + 1)
                            continue
                        return self._verify_failed(task_id, stage, run_id, box, detail,
                                                   total_cost)
                    break
                if verdict != "fail":
                    # need_human / error：这不是代码的问题，再用模型烧钱也修不出来
                    return self._failed(task_id, stage, run_id, box, verdict, note, total_cost)
                # 评审失败时被修的是**文档**，所以文档要算进指纹。
                documents = tuple(result.artifacts)

            # ---- §3 阶段预算与「同一句原话」止损
            # 这里比 max_iter 更早生效：一次 dsh 尝试可能就花掉 $0.05，
            # 等到第 8 次才停是 8 倍的冤枉钱。
            failed_gate = next((g for g in got if g["result"] == "fail"), None)
            reason_sig = (
                self._reason_sig(failed_gate) if failed_gate
                else f"Q8:{str(note)[:120]}"
            )
            if reason_sig == last_gate_sig:
                same_gate_repeat += 1
            else:
                last_gate_sig, same_gate_repeat = reason_sig, 1
            if same_gate_repeat >= 2:
                return self._failed(
                    task_id, stage, run_id, box, "need_human",
                    f"同一门禁同一原因连续 {same_gate_repeat} 次，不会再试第二次：{reason_sig}",
                    total_cost, terminal=True,
                )
            if stage_cost >= stage_cap:
                return self._failed(
                    task_id, stage, run_id, box, "need_human",
                    f"阶段预算 ${stage_cap:.2f} 已用完（本阶段已花 ${stage_cost:.4f}）：{note}",
                    total_cost, terminal=True,
                )

            # ---- 还没通过：先看还有没有资格再来一次
            if iteration + 1 >= max_iter:
                return self._failed(
                    task_id, stage, run_id, box, "fail",
                    f"门禁重试 {iteration + 1} 次仍未通过：{note}", total_cost,
                )
            if loop_budget > 0 and total_cost >= loop_budget:
                return self._failed(
                    task_id, stage, run_id, box, "need_human",
                    f"阶段循环预算 ${loop_budget:.2f} 已用完，仍未通过门禁：{note}", total_cost,
                )
            sig = self._signature(got, task_dir, documents)
            if sig == prev_sig:
                # 规格 §3.3 那条守卫。没有它，这个循环最典型的坏法就是「每次都很认真
                # 地重写、每次都不过、每次的理由一模一样」，而账一直在烧。
                return self._failed(
                    task_id, stage, run_id, box, "need_human",
                    "修复没有改变任何可观测的东西（被检查的文件与门禁裁决都没变），停止循环",
                    total_cost,
                )
            prev_sig = sig
            feedback = note + self._previous_text(result.artifacts)
            iteration += 1
            log.info("任务 %s 阶段 %s 第 %d 次尝试未通过门禁，带着门禁原话重跑",
                     task_id, stage["id"], iteration)

        # 谁接谁只问 templates 一处：给了 `ids`（stage_scope 过滤后的可见表），
        # 越出自己范围的阶段会被跳过。
        next_stage = templates.next_stage_id(doc, stage["id"], ids=ids)
        db.add_event("stage.pass", task_id=task_id, run_id=run_id, box=box,
                     stage=stage["id"], note=result.note, iterations=iteration + 1)
        self._write_handoff(task_dir, stage, result, iteration + 1, total_cost)
        # 推送放在「记账之后、结果之前」：他手机上收到的顺序应该和库里一致。
        # 最后一阶段不单独推一条「这个阶段过了」——紧接着就是 task.done，
        # 两条连着发等于同一件事说两遍。
        if next_stage is not None:
            _push(task_id, "stage.pass", stage=stage["id"])

        # 阶段出口的人工审批（§3.1 的 HG1/HG2/HG3/HG5）。停在这里而不是「先前进
        # 再挂标记」：`tasks.stage` 就是「人现在该看哪一份文档」，提前挪到下一阶段
        # 会让审批人对着一个还没开始跑的阶段点批准。
        #
        # 例外（v5 P5.3）：模板给了 `accept` 且验收脚本真的 exit=0 → **自动放行**。
        # 无人值守的前提就是这个：正常路径上人不出现，出现时一定是「系统承认无解」。
        if accept_ok:
            db.add_decision(
                "accept", "auto",
                f"阶段 {stage['id']} 的出口验收通过（系统在沙箱里跑的），自动放行（不等人点批准）",
                task_id=task_id, run_id=run_id,
            )

        hg = stage.get("approve")
        # 模板声明 auto_approve 时，HG 由系统放行——只给无人值守的场景（压测、批量复跑）。
        # 与 `accept_ok` 放行不是一回事：那条有验收脚本作证据，这条只有模板里的声明。
        tpl_auto = bool(templates.load_template(task["template"]).get("auto_approve"))
        if hg and tpl_auto and not accept_ok:
            db.add_decision(
                "approve_auto", "auto",
                f"模板 {task['template']} 声明了 auto_approve，阶段 {stage['id']} 的 {hg} 由系统放行"
                "（无人值守场景；生产模板不要开）",
                task_id=task_id, run_id=run_id,
            )
        if hg and accept_ok:
            db.add_decision(
                "approve_auto", "auto",
                f"阶段 {stage['id']} 验收通过，{hg} 由系统自动放行（证据：stage.accept exit=0）",
                task_id=task_id, run_id=run_id,
            )
        if hg and not accept_ok and not tpl_auto:
            db.add_event("human.waiting", task_id=task_id, run_id=run_id, box=hg,
                         stage=stage["id"], next=next_stage or "")
            db.add_decision(
                "approve_wait", "auto",
                f"阶段 {stage['id']} 通过（第 {iteration + 1} 次尝试），"
                f"等 {hg} 确认后才进 {next_stage or '（任务完成）'}",
                task_id=task_id, run_id=run_id,
            )
            db.advance_task(
                task_id,
                status="waiting_approval",
                waiting_approval=f"human:{hg}",
                spent_delta=total_cost,
            )
            log.info("任务 %s 阶段 %s 通过，等 %s 审批", task_id, stage["id"], hg)
            _push(task_id, "await.approval", stage=stage["id"])
            return "waiting_approval"

        db.add_decision(
            "route", "auto",
            f"阶段 {stage['id']} 通过（第 {iteration + 1} 次尝试），"
            f"前进到 {next_stage or '（没有下一阶段，任务完成）'}",
            task_id=task_id, run_id=run_id,
        )
        db.advance_task(
            task_id,
            status="done" if next_stage is None else "queued",
            stage=next_stage,
            spent_delta=total_cost,
        )
        if next_stage is None:
            db.add_event("task.done", task_id=task_id, box="DONE")
            _push(task_id, "task.done", stage=stage["id"], note=result.note)
            # 交接文档（DOC1–DOC8）在这里生成：任务刚完成的那一刻状态是最终态，
            # 渲染出来的就是「这次交付的全部」。等人来点才生成的话，文档里的
            # 监控数字与账本统计会和真正交付时不一致。
            try:
                made = docs.store(task_id)
                log.info("任务 %s 的交接文档已生成：%d 份", task_id, made)
            except Exception as exc:  # noqa: BLE001
                # 文档坏了不该把已经跑完的任务判成失败：它是导出物，不是交付物。
                # 但要留痕，而且第 ⑥ 页可以重新生成。
                log.warning("任务 %s 的交接文档生成失败：%s", task_id, exc)
                db.add_event("error", task_id=task_id, box="DOC6",
                             error=f"交接文档渲染失败：{exc}")
            return "done"
        return "pass"

    @staticmethod
    def _record(task_id: int, stage: dict, template_id: str, started: datetime,
                result, calls) -> int:
        """把一次尝试记全：`runs` 一行、每次模型调用一行 `spans`、每个产物一份 `artifacts`。

        `runs.status` 里没有 `running`（001_schema.sql 的 CHECK 只认四个终态），所以
        这一行是**跑完之后**写的，`started_at` 由调用方显式传进来。
        """
        tier = calls[0].tier if calls else (stage.get("tier") or "code-cheap")
        run_id = db.add_run(
            task_id=task_id, stage=stage["id"], template=template_id, tier=tier,
            status=result.status, cost_usd=result.cost_usd, loops=result.loops,
            started_at=started,
        )
        for call in calls:
            db.add_span(
                task_id=task_id, run_id=run_id, stage=stage["id"], tier=call.tier,
                provider=call.provider, model=call.model, prompt_version=call.prompt_version,
                prompt_sha256=call.prompt_sha256, tokens_in=call.tokens_in,
                tokens_out=call.tokens_out, cost_usd=call.cost_usd,
                latency_ms=call.latency_ms, status=call.status, error=call.error,
            )
            db.add_event(
                "llm.call", task_id=task_id, run_id=run_id, box="E", stage=stage["id"],
                tier=call.tier, model=call.model, tokens_in=call.tokens_in,
                tokens_out=call.tokens_out, reasoning_tokens=call.reasoning_tokens,
                latency_ms=call.latency_ms,
                prompt_version=call.prompt_version, prompt_sha256=call.prompt_sha256[:12],
                status=call.status, cost_usd=call.cost_usd,
            )
        for artifact in result.artifacts:
            db.add_artifact(
                task_id=task_id, run_id=run_id, stage=stage["id"], kind=artifact.kind,
                name=artifact.name, content=artifact.content, format=artifact.format,
                path=artifact.path,
            )
        return run_id

    @staticmethod
    def _record_tool(task_id: int, stage: dict, run_id: int, hit: dict) -> None:
        """一次工具调用记一条事件（`stage.tool`）。

        为什么要记：模型「自己看了一眼 src/」和「凭空写的」在产物上长得一样，
        而这两种情况的成本、可信度、该不该重跑都不一样。事后要能回答「这一阶段
        它到底读没读过代码」，只能靠这条账。

        输出只留前 300 字：事件表是给人扫的，不是给程序读的；全量留在产物里。
        """
        db.add_event(
            "stage.tool", task_id=task_id, run_id=run_id, stage=stage["id"],
            round=hit.get("round"), tool=hit.get("tool"),
            args=hit.get("args"), ok=hit.get("ok"),
            bytes=hit.get("bytes"), truncated=hit.get("truncated"),
            output=(hit.get("output") or "")[:300],
        )

    @staticmethod
    def _materialise(task_id: int, stage: dict, result, run_id: int) -> None:
        """把模型声明的文件落到工作区，**只落在这一阶段 rw 的目录里**。

        权限判断放在这里而不是解析器里：解析器不知道阶段，worker 知道。越界的文件
        不是「错误」——模型可能真想改一个它不该改的地方——但必须让人看见，所以跳过
        的同时发一条 `kind='error'` 事件，而不是静默丢掉。
        """
        files = [a for a in result.artifacts if a.kind == "file"]
        if not files:
            return
        rw = {d for d, mode in sandbox.matrix(stage.get("workspace")).items() if mode == "rw"}
        root = sandbox.task_dir(task_id).resolve()
        for a in files:
            rel = (a.path or a.name or "").strip()
            head = rel.split("/")[0] if rel else ""
            target = (root / rel).resolve() if rel else root
            if head not in rw or target == root or root not in target.parents:
                db.add_event(
                    "error", task_id=task_id, run_id=run_id, stage=stage["id"],
                    error=f"模型想写 {rel or '（空路径）'}，但这一阶段没有写 {head or '（无）'} 的权限",
                )
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                target.write_text(a.content or "", encoding="utf-8")
            except PermissionError as err:
                # 两种来源都会走到这里：
                # ① 目录属主是沙箱 uid（10001），app 不是它的属主，改不了目录位；
                # ② 目标文件是沙箱写的 0600，app 连截断都做不到。
                # 顺序是「先删文件、再放宽目录、最后重试」——只放宽目录对 ② 无效，
                # 而删除不需要文件写权限，只需要目录写权限（目录是 0777）。
                try:
                    if target.exists():
                        target.unlink()
                    try:
                        os.chmod(target.parent, 0o777)
                    except OSError:
                        pass  # 目录已经 0777 或属主不是我们：写一次再看
                    target.write_text(a.content or "", encoding="utf-8")
                except OSError:
                    db.add_event(
                        "error", task_id=task_id, run_id=run_id, stage=stage["id"],
                        error=f"落盘 {rel} 失败：{err}",
                    )

    @staticmethod
    def _record_gate(task_id: int, run_id: int, stage_id: str, g: dict, iteration: int) -> None:
        """一条门禁落两处：`gate_runs` 是证据（评测要读它），`events` 是给卡片墙看的。"""
        db.add_gate_run(
            task_id=task_id, run_id=run_id, stage=stage_id, gate=g["gate"], kind=g["kind"],
            result=g["result"], command=g.get("command"), exit_code=g.get("exit_code"),
            output=g.get("output"), seconds=g.get("seconds"), iteration=iteration,
        )
        db.add_event(
            "gate.run", task_id=task_id, run_id=run_id, box=g.get("box") or g["gate"], stage=stage_id,
            gate=g["gate"], result=g["result"], exit_code=g.get("exit_code"),
            seconds=g.get("seconds"), iteration=iteration,
            output=(g.get("output") or "")[-600:],
        )
        if g["result"] == "fail":
            db.add_event(
                "error", task_id=task_id, run_id=run_id, box=g.get("box") or g["gate"], stage=stage_id,
                note=f"门禁 {g['gate']} 未通过（{g['name']}）",
            )

    def _review(self, task_id: int, run_id: int, stage: dict, title: str, iteration: int,
                result, command_results: list[dict], *, api_key: str | None = None) -> tuple[str, str]:
        """Q8 评审 ＋ Q9 判定 ＋ 策略。返回 `(verdict, note)`。

        verdict 是 `pass / fail / need_human / error` 四个之一，和 `StageResult.status`
        同一套词：`fail` 还能靠重试救，`need_human` / `error` 不能。
        """
        documents = [{"name": a.name, "content": a.content or "", "kind": a.kind}
                     for a in result.artifacts]
        try:
            doc, call = judge.review(
                title=title, stage=stage["id"], documents=documents,
                # 模板可以用 `review:` 换一把评审卡尺；不写则用通用那把。
                path=stage.get("review") or judge.REVIEW_PROMPT,
                api_key=api_key,
            )
        except judge.JudgeError as exc:
            # 评审跑不起来是**量具故障**，不是这份代码不合格（of-0001 同一条纪律）。
            # 把它记成 fail 会让修复循环去修一个不存在的问题，而且模型每次都修不好。
            db.add_gate_run(task_id=task_id, run_id=run_id, stage=stage["id"], gate="Q8",
                            kind="llm", result="fail", output=str(exc), iteration=iteration)
            db.add_event("error", task_id=task_id, run_id=run_id, box="Q8",
                         stage=stage["id"], note=f"评审没跑起来：{exc}")
            return "error", f"评审没跑起来：{exc}"

        db.add_span(
            task_id=task_id, run_id=run_id, stage=stage["id"], tier=call.tier,
            provider=call.provider, model=call.model, prompt_version=call.prompt_version,
            prompt_sha256=call.prompt_sha256, tokens_in=call.tokens_in,
            tokens_out=call.tokens_out, cost_usd=call.cost_usd,
            latency_ms=call.latency_ms, status=call.status, error=call.error,
        )
        db.add_event(
            "llm.call", task_id=task_id, run_id=run_id, box="E", stage=stage["id"],
            tier=call.tier, model=call.model, tokens_in=call.tokens_in,
            tokens_out=call.tokens_out, reasoning_tokens=call.reasoning_tokens,
            latency_ms=call.latency_ms, prompt_version=call.prompt_version,
            prompt_sha256=call.prompt_sha256[:12], status=call.status, cost_usd=call.cost_usd,
        )

        verdict, reason = judge.threshold(command_results, doc)
        db.add_gate_run(
            task_id=task_id, run_id=run_id, stage=stage["id"], gate="Q8", kind="llm",
            result="fail" if doc.get("verdict") == "fail" else "pass",
            output=json.dumps(doc, ensure_ascii=False)[:4000], iteration=iteration,
        )
        db.add_gate_run(
            task_id=task_id, run_id=run_id, stage=stage["id"], gate="Q9", kind="threshold",
            result="pass" if verdict == "pass" else "fail",
            output=reason, iteration=iteration,
        )
        db.add_event(
            "gate.run", task_id=task_id, run_id=run_id, box="Q9", stage=stage["id"],
            gate="Q9", result="pass" if verdict == "pass" else "fail",
            iteration=iteration, output=reason[:600],
        )
        if verdict == "fail":
            db.add_event("error", task_id=task_id, run_id=run_id, box="Q9",
                         stage=stage["id"], note=reason)
            return "fail", reason

        # ---- 策略：只点例外（spec L396「命中就自动通过，未命中才转人」）
        findings = [("license", x) for x in (doc.get("licenses") or [])]
        findings += [("dependency", x) for x in (doc.get("dependencies") or [])]
        blocked: list[str] = []
        for kind, value in findings:
            action, why = policies.can_proceed(kind, {"value": value})
            db.add_decision(
                "policy", "auto", f"{kind} {value} → {action}：{why}",
                task_id=task_id, run_id=run_id, value=value, action=action,
            )
            if action != "auto_pass":
                blocked.append(f"{value}（{action}：{why}）")

        if verdict == "high_risk":
            # 高风险照规格应当转人（→HG4）。策略能自动放行的只有「有名字的条目」
            # （许可证、依赖）；一条都拿不出来时，风险的内容是策略读不懂的，
            # 那就只能人来看 —— 宁可多问一次，不要让「全自动通过」覆盖一整类风险。
            if not findings:
                return "need_human", f"评审判为高风险，但没有可交给策略的条目：{reason}"
            if blocked:
                return "need_human", "高风险项需要人看：" + "；".join(blocked)
            return "pass", f"评审判为高风险，但所有条目都被策略自动放行：{reason}"

        if blocked:
            return "need_human", "策略要求人决定：" + "；".join(blocked)
        return "pass", reason

    @staticmethod
    def _write_handoff(task_dir, stage: dict, result, iterations: int, cost: float) -> None:
        """阶段通过后落一页 `notes/handoff-<阶段>.md`（P3）。

        为什么不问模型「写个交接」：它会写「已完成、质量良好」这种话，下游用不上。
        这里从**已经发生的事实**里拼——产物清单、各自字节数、本轮花多少、第几次过，
        再加一句模型自己写的 note（那已经是它对本阶段最凝练的自述）。
        """
        try:
            lines = [
                f"# 阶段 {stage['id']} 交接",
                "",
                f"- 阶段名：{stage.get('name') or stage['id']}",
                f"- 轮次：第 {iterations} 次尝试通过",
                f"- 本阶段花费：${cost:.4f}",
                f"- 门禁自述：{result.note or '(无)'}",
                "",
                "## 产物",
                "",
            ]
            for a in result.artifacts or []:
                size = len(a.content or "")
                where = f" `{a.path}`" if a.path else ""
                lines.append(f"- `{a.name}`（{a.kind}，{size} 字符）{where}")
            if not result.artifacts:
                lines.append("- （本阶段没有产出文档：这是设计如此，还是漏了？下游要能判断）")
            lines += ["", "## 下游怎么用这一页", "",
                      "- 把它当既定前提，不要重新论证；要改先去改上游，不要在这里覆盖。",
                      "- 细节去任务目录读产物原文；这一页只负责「结论 + 证据在哪」。"]
            notes.write_handoff(task_dir, stage["id"], "\n".join(lines))
            if stage["id"] == "goal":
                for a in result.artifacts or []:
                    if (a.content or "").strip():
                        notes.write_contract(task_dir, a.content)
                        break
        except OSError as exc:  # 交接页写不动不该打挂任务，但要留痕
            log.warning("阶段 %s 的交接页没写成：%s", stage.get("id"), exc)

    @staticmethod
    def _previous_text(artifacts, limit: int = 12000) -> str:
        """把上一轮的产物原文附进反馈，让重跑是「改」，不是「重写」。

        不附的话，模型只能凭记忆重写文件：它会以为 README 里写了某几行，其实上一版
        就没写进去；评审指出的每个字面量它都答不上来，然后 8 轮里反复复现同一个缺陷
        （8 GiB 验收的任务 #58 就是这样，评审说「正文与附件不一致」，模型到最后一轮
        也没看见过自己写的那份附件）。
        """
        blocks: list[str] = []
        used = 0
        for a in artifacts:
            content = (a.content or "").strip()
            if not content:
                continue
            room = limit - used
            if room <= 0:
                blocks.append("（还有产物因字数预算未附上；完整内容在工作区与账本里）")
                break
            if len(content) > room:
                content = content[:room] + "\n\n（此件被截断：超出附加上限）"
            used += len(content)
            blocks.append(f"### {a.name}（{a.kind}）\n\n{content}")
        if not blocks:
            return ""
        return "\n\n## 上一版产物（原文，直接改，不要重写）\n\n" + "\n\n".join(blocks)

    @staticmethod
    def _verify_feedback(detail: dict) -> str:
        """把验收失败的原话整理成给执行者看的一段。

        只贴事实（命令、退出码、期望值、输出尾部），不贴评价：模型对「你不对」
        这种话几乎不增加信息量，对「退出码 5，期望 7，输出是这些」会立刻行动。
        """
        lines = ["验收没通过。下面是系统在沙箱里实际执行的证据，不是评审意见："]
        if detail.get("command"):
            lines.append(f"命令：{detail['command']}")
        if detail.get("error"):
            lines.append(f"错误：{detail['error']}")
        if detail.get("exit_code") is not None:
            lines.append(f"退出码：{detail.get('exit_code')}（期望 {detail.get('expect_exit')}）")
        tail = (detail.get("tail") or "").strip()
        if tail:
            lines.append("输出尾部：\n" + tail[-1200:])
        lines.append("只修真正让它失败的地方，改完直接交付修好的产物。")
        return "\n".join(lines)

    @staticmethod
    def _reason_sig(gate: dict) -> str:
        """「同一个原因」的指纹：只取**失败的身份**，不取带行号的原文。

        2026-11-30 实测踩到的坑：`reason_sig` 原来取输出前 120 字，而 pytest 的
        输出里有 `tests/x.py:64: AssertionError`、ruff 的 diff 里有 `@@ -26,6 +26,7 @@`
        ——代码每轮挪一行，签名就变一次，「同一原因连续 2 次就停」永远不触发，
        模型可以拿同一个错烧到预算上限。

        这里只留能跨行号稳定的东西：pytest 的 `FAILED path::test_name`、ruff 的规则码
        （`I001`/`RUF046`），都没有时退化成「去掉数字后的前 120 字」。
        """
        out = str(gate.get("output") or "")
        failed = sorted(set(re.findall(r"FAILED\s+(\S+::\S+)", out)))
        if failed:
            return f'{gate["gate"]}:{",".join(failed)}'
        codes = sorted(set(re.findall(r"\b([A-Z]{1,3}\d{3})\b", out)))
        if codes:
            return f'{gate["gate"]}:{",".join(codes)}'
        return f'{gate["gate"]}:' + re.sub(r"\d+", "#", out[:120])

    @staticmethod
    def _gate_feedback(results: list[dict]) -> str:
        """把门禁的原话整理成下一轮的输入。

        只贴原话，不贴评价：这一块会作为 `inputs.feedback` 进系统提示词，而模型的
        自我评价没有任何信息量——它上一轮也是这么评价自己的。

        末尾那句「只改失败的那一处」是 2026-11-30 A 验收加上的：Q4 连 5 轮报同一个
        断言，模型每轮都把 `src/run_experiments.py` 整体重写一遍，`rates` 的算法却
        一个字没动，白烧 $1.1。
        """
        parts = []
        for g in results:
            if g["result"] != "fail":
                continue
            parts.append(
                f"[{g['gate']} {g['name']}] 命令 `{g['command']}` 退出码 {g['exit_code']}\n"
                f"{g['output'] or '(没有输出)'}"
            )
        if not parts:
            return "（门禁未通过，但没有更多信息）"
        return "\n\n".join(parts) + (
            "\n\n只改让它失败的那一处（出错的文件/函数），不要把已经通过的文件整体重写；"
            "改完把门禁命令原样再跑一遍，确认它真的过了再交。"
        )

    @staticmethod
    def _signature(results: list[dict], task_dir, documents=()) -> str:
        """这一轮「有没有进展」的指纹：被检查的文件 ＋ 门禁裁决（可选：文档正文）。

        比的是**被修的东西**，不是**模型说了什么**：

        * 命令门禁失败时，要修的是磁盘上的文件。这时文档不算进指纹——模型每次
          都会换一种说法重写 `dev.md`，那是**输出**不是**修复**。2026-10-17 实测
          就是这样白跑了 8 轮：`src/sample.py` 一个字没动，`dev.md` 每轮都不同，
          指纹于是一直在变，`max_iter` 被烧完才发现什么都没修好。
        * 评审（Q8/Q9）失败时，要修的**就是**文档，所以那时把 `documents` 传进来。

        门禁的**输出原文不参与**指纹：ruff 把 diff 写 stdout、把「1 file would be
        reformatted」写 stderr，两股流合进一个字符串时的先后顺序每次可能不同，
        同样的代码会得到不同指纹。裁决（pass/fail/skip）已经够了，原文留给人看。
        """
        h = hashlib.sha256()
        for g in results:
            h.update(f"{g['gate']}:{g['result']}".encode("utf-8"))
        root = Path(task_dir)
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    h.update(path.relative_to(root).as_posix().encode("utf-8"))
                    h.update(path.read_bytes())
        for artifact in documents:
            h.update((artifact.content or "").encode("utf-8"))
        return h.hexdigest()

    def _failed(self, task_id: int, stage: dict, run_id: int, box: str | None,
                status: str, note: str, total_cost: float, *,
                terminal: bool = False) -> str:
        """所有「这一阶段停在这里」的出口共用的收尾。

        有一个例外必须分开：**网关说钱不够**不是缺陷。那说明四道线里的 `pause`
        抢在调度前面拒绝了（两个任务抢同一份额度，或额度在阶段中途被花穿）。
        把它标成 `failed` 会让人去翻一段压根没跑起来的代码，所以这里改成
        「停在原地等钱」——`waiting_approval='budget'`，并且不点红灯。
        """
        if keys.is_budget_refusal(note):
            db.add_event("stage." + status, task_id=task_id, run_id=run_id, box=box,
                         stage=stage["id"], note=note)
            db.add_event("budget.blocked", task_id=task_id, run_id=run_id, box="CB",
                         stage=stage["id"], note=note, source="gateway")
            db.add_decision("circuit", "auto", "网关拒绝：额度不够，停在原地等钱",
                            task_id=task_id, run_id=run_id, note=note)
            db.advance_task(task_id, status="waiting_approval",
                            waiting_approval="budget", spent_delta=total_cost)
            _push(task_id, "await.approval", stage=stage["id"], note=note)
            return status

        db.add_event("stage." + status, task_id=task_id, run_id=run_id, box=box,
                     stage=stage["id"], note=note)
        # 卡片墙的红色只认 kind='error'。这里再补一条，是为了让「哪个阶段失败了」
        # 在墙上直接可见，而不需要点进任务详情才发现。
        db.add_event("error", task_id=task_id, run_id=run_id, box=box,
                     stage=stage["id"], note=note)
        db.add_decision("route", "auto", f"阶段 {stage['id']} 结果是 {status}，停在原地",
                        task_id=task_id, run_id=run_id, note=note)
        human = status in ("need_human", "error") and not terminal
        # `terminal=True` 是给「止损」用的：钱花穿、或同一句原话重复两次，这类停法
        # **不该再等人按批准**。等批准会被自动化脚本一按就再跑一轮，于是变成
        # 「批准 → 再烧一次 → 再停」的循环（#654 实测）。它们该直接落 failed，
        # 人要看从失败卡片进；`need_human` 留给评审/策略那种「人看错了才知道」的。
        # 自动重试一次（只在「门禁/评审判定 fail」时）：`need_human` / `error` 重跑
        # 也修不出来，那两类照旧停在原地等人。三条前提缺一不可——
        # 没试过、还有钱、没人急停。钱按「这次花完还剩多少」算，不是看总量。
        attempt = 0
        if status == "fail":
            attempt = _retry_attempts(task_id)
        if status == "fail" and attempt < RETRY_MAX and not kill.stop_reason(
                task_id, stage["id"]):
            row = db.get_task(task_id) or {}
            left = float(row.get("budget_usd") or 0.0) - float(
                row.get("spent_usd") or 0.0) - total_cost
            if left > 0:
                db.add_event("task.retry", task_id=task_id, run_id=run_id, box=box,
                             stage=stage["id"], attempt=attempt + 1, note=note)
                db.add_decision(
                    "route", "auto",
                    f"阶段 {stage['id']} 没过，自动重试一次（第 {attempt + 1} 次）",
                    task_id=task_id, run_id=run_id, note=note)
                db.advance_task(task_id, status="queued", spent_delta=total_cost)
                _push(task_id, "task.retry", stage=stage["id"], note=note)
                return status
        db.advance_task(
            task_id,
            status="waiting_approval" if human else "failed",
            waiting_approval="gate" if human else None,
            spent_delta=total_cost,
        )
        # 失败要推；「停下来等人看」也算一种该让他知道的结果，但它不是终态，
        # 夜里会被静默压住——那是刻意的，等他早上看到一条攒起来的。
        _push(task_id, "stage.fail", stage=stage["id"], note=note,
                       attempt=attempt)
        if not human:
            _push(task_id, "task.failed", stage=stage["id"], note=note,
                           attempt=attempt)
        return status

    def _cancel(
        self,
        task_id: int,
        stage: dict,
        box: str | None,
        reason: str,
        total_cost: float,
    ) -> str:
        """把一个任务停在原地，并把这一阶段已经花掉的钱记上。

        检查点保存就是这一行 `spent_delta=total_cost`：急停之后人看到的是「它在
        哪个阶段、花了多少」，而不是「它不见了」。恢复时从这里接着跑，不重来。
        """
        db.add_event("task.cancelled", task_id=task_id, box="KS", stage=stage["id"], reason=reason)
        db.add_decision(
            "circuit", "human", reason, task_id=task_id, stage=stage["id"],
            spent_usd=round(total_cost, 6),
        )
        db.advance_task(task_id, status="cancelled", spent_delta=total_cost)
        log.info("任务 %s 在阶段 %s 被急停：%s", task_id, stage["id"], reason)
        return "cancelled"

    def _verify_failed(self, task_id: int, stage: dict, run_id: int, box: str | None,
                       detail: dict, total_cost: float):
        """验收没过、且已经给过一次修复机会：写信号、按失败收尾。

        验收失败是升级链最干净的输入——有命令、有退出码、有期望值，不用再猜
        「是代码错了还是计划错了」。信号先落库，再由 L0/L1/L2 决定要不要重试。
        """
        try:
            escalate.emit(
                "verify.failed",
                task_id=task_id,
                stage=stage["id"],
                severity="warn",
                source="verify",
                command=detail.get("command"),
                exit_code=detail.get("exit_code"),
                expect_exit=detail.get("expect_exit"),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("写验收失败信号出错：%s: %s", type(exc).__name__, exc)
        return self._failed(
            task_id, stage, run_id, box, "gate",
            f"验收没过：{detail.get('command')} 退出码 {detail.get('exit_code')}"
            f"（期望 {detail.get('expect_exit')}）"
            + (f"；{detail.get('error')}" if detail.get("error") else "")
            + (f"；输出尾部 {(detail.get('tail') or '')[-160:]}" if detail.get("tail") else ""),
            total_cost,
        )

    @staticmethod
    def _verify_stage(task_id: int, stage: dict, mounts: dict) -> tuple[bool, dict]:
        """阶段出口的黑盒验收：在沙箱里跑模板指定的命令，退出码说了算。

        为什么必须走 `sandbox.run` 而不是让模型在回复里说「我验收过了」：
        模型可以写验收脚本，但**由系统执行、由退出码裁决**——这是「验收永远在
        模型之外」这条红线的具体实现（`work-as-team-plan-design/docs/human-role-and-escalation.md` §1）。

        返回 `(ok, detail)`；`detail` 里有命令、退出码、耗时与输出尾部，直接进
        `events`/`decisions`，方便人 30 秒内看懂为什么卡住。
        """
        if stage.get("id") == "deliver":
            # 交付阶段的八份文档是**渲染**出来的（`docs.render`），先把它们落进
            # `docs/`，再让 `docs-eight` 去数——这样「八份齐」验的是真文件，
            # 不是「渲染函数没抛异常」。
            try:
                target = sandbox.task_dir(task_id) / "docs"
                target.mkdir(parents=True, exist_ok=True)
                for item in docs.render(task_id):
                    path = target / item["name"]
                    path.write_text(item["content"], encoding="utf-8")
                    path.chmod(0o644)
            except (docs.DocError, OSError) as exc:
                return False, {"command": "docs.render", "error": f"八份文档没能落盘：{exc}"}

        verify = stage.get("verify") or {}
        name = verify.get("name")
        want = int(verify.get("expect_exit", 0))
        try:
            argv, timeout = commands.build(str(name))
        except commands.CommandError as exc:
            return False, {"command": name, "error": f"命令白名单里没有它：{exc}"}
        try:
            outcome = sandbox.run(task_id, mounts, command=argv, timeout=timeout)
        except sandbox.SandboxError as exc:
            return False, {"command": argv, "error": f"沙箱起不来：{exc}"}
        ok = int(outcome["exit_code"]) == want
        return ok, {
            "command": " ".join(argv),
            "exit_code": outcome["exit_code"],
            "expect_exit": want,
            "seconds": outcome["seconds"],
            "tail": (outcome.get("output") or "")[-600:],
        }

    @staticmethod
    def _sandbox(task_id: int, stage: dict) -> None:
        """把这个阶段的工作区摆好，再起一个 agent 容器跑自检（§3.10 / L265）。

        **沙箱失败不让阶段失败**：这一阶段的产品是一份文档，而文档住在数据库里，
        不依赖工作区。但失败也不许是无声的 —— 发一条 `kind='error'` 让卡片墙变红，
        人到第 ② 页看得见。**它和门禁不是一回事**：门禁（`gates.run`）失败会让阶段停，
        这一条只报警 —— 自检失败说明工作区没按矩阵摆好，而摆错了照样能写出字来，
        没有理由因此把这一阶段的产物丢掉。

        每个阶段跑一次、而不是每个任务一次：模板里的矩阵是**数据**，数据会写错，
        而写错的矩阵不报任何错 —— 它只是让某个阶段多了一点写权限。代价约 0.3 秒。
        """
        mounts = sandbox.matrix(stage.get("workspace"))
        if not mounts:
            return

        try:
            outcome = sandbox.run(task_id, mounts)
        except sandbox.SandboxError as exc:
            db.add_event("error", task_id=task_id, stage=stage["id"], error=str(exc))
            log.warning("任务 %s 阶段 %s 的沙箱起不来：%s", task_id, stage["id"], exc)
            return

        tail = outcome["output"][-800:]
        db.add_event(
            "sandbox.run", task_id=task_id, stage=stage["id"],
            exit_code=outcome["exit_code"], seconds=outcome["seconds"],
            rw=sorted(d for d, m in mounts.items() if m == "rw"),
            ro=sorted(d for d, m in mounts.items() if m == "ro"),
            output=tail,
        )
        if outcome["exit_code"] != 0:
            db.add_event("error", task_id=task_id, stage=stage["id"],
                         error=f"沙箱自检没通过（exit {outcome['exit_code']}）", output=tail)
            log.warning("任务 %s 阶段 %s 沙箱自检 exit=%s\n%s",
                        task_id, stage["id"], outcome["exit_code"], outcome["output"])
        else:
            log.info("任务 %s 阶段 %s 沙箱自检通过（%.1fs）",
                     task_id, stage["id"], outcome["seconds"])

    @staticmethod
    def _prior(task_id: int, ids: list[str], position: int) -> dict | None:
        """紧邻的上一阶段产物。

        **只传上一份**，不传全部历史：六个阶段各带全部历史，会让后面的输入无限膨胀，
        而上一阶段已经把前面的结论浓缩过了——那正是流水线存在的意思。真的需要更早的
        上下文时，那说明上游阶段漏写了东西，该回去补 prompt，而不是在这里加窗口。
        """
        if position == 0:
            return None
        return db.stage_artifact(task_id, ids[position - 1])


# 进程里只有一个。main.py 在 lifespan 里 start / stop 它。
worker = Worker()

