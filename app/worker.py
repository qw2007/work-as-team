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
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from . import agent, db, registry, sandbox, templates
from .contract import StageIO

# 用 uvicorn 的 logger，不是偷懒：`docker compose logs` 里出现的东西是 uvicorn
# 配置好的那几个 logger，另起一个根 logger 的话，INFO 级别会被静默丢掉——
# 而「日志看起来正常、实际什么都没记」是最难发现的一类故障。
log = logging.getLogger("uvicorn.error")

IDLE_SLEEP_S = 2.0


def entry_box(position: int) -> str | None:
    """阶段 N 的**入口盒子** id（G1 / DES1 / PRO1 / DEV1 / ENG1 / DEL1）。

    模板里的阶段顺序就是 registry 里的阶段编号，所以这里按下标查表。
    查不到返回 `None`：一条事件不带 box 只是不点亮任何格子；而编一个 box 出来
    会在墙上点亮一个不存在的组件，后者更难发现。
    """
    ids = [b.id for b in registry.BOXES if b.kind == "stage" and b.stage == position]
    return ids[0] if ids else None


class Worker:
    def __init__(self, *, idle_sleep: float = IDLE_SLEEP_S) -> None:
        self._idle_sleep = idle_sleep
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.claims = 0
        self.stages_run = 0
        self.last_error: str | None = None
        self.last_activity: str | None = None

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="wat-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def stats(self) -> dict:
        return {
            "alive": bool(self._thread and self._thread.is_alive()),
            "claims": self.claims,
            "stages_run": self.stages_run,
            "last_activity": self.last_activity,
            "last_error": self.last_error,
        }

    def _loop(self) -> None:
        log.info("worker 起来了（空闲每 %s 秒扫一次队列）", self._idle_sleep)
        while not self._stop.is_set():
            try:
                if not self.run_once():
                    self._stop.wait(self._idle_sleep)
            except Exception as exc:  # noqa: BLE001 —— 循环本身绝不允许死掉
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("worker 循环出错，%s 秒后重试", self._idle_sleep)
                self._stop.wait(self._idle_sleep)
        log.info("worker 停了")

    # ---------------------------------------------------------------- 一次 claim
    def run_once(self) -> bool:
        """捞一个任务跑一个阶段。捞到返回 True。"""
        # ponytail: 没有 reaper——进程正好在这个阶段中途被杀，任务就永远停在
        # 'running'。现在靠人在控制台看见并重发（D4 阶段没有真数据，不值得为它
        # 写一个超时回收线程）；D7 做急停／恢复动作时一起定「卡多久算死」。
        task = db.claim_task()
        if task is None:
            return False
        self.claims += 1
        task_id = task["id"]
        try:
            outcome = self.run_task(task)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("任务 %s 跑挂了", task_id)
            db.add_event("error", task_id=task_id, error=f"{type(exc).__name__}: {exc}")
            db.add_decision("route", "auto", f"任务 {task_id} 抛异常，标记为 failed", task_id=task_id)
            db.advance_task(task_id, status="failed")
            outcome = "failed"
        self.last_activity = f"task {task_id} → {outcome}"
        log.info("任务 %s 本次结果：%s", task_id, outcome)
        return True

    def run_task(self, task: dict) -> str:
        """跑**一个**阶段。这就是「一个 task = 一个大阶段」的物理形态。"""
        task_id = task["id"]
        doc = templates.load_template(task["template"])
        stages = list(doc.get("stages") or [])
        if not stages:
            db.add_event("error", task_id=task_id, error="模板里没有阶段")
            db.advance_task(task_id, status="failed")
            return "failed"

        ids = [s["id"] for s in stages]
        position = ids.index(task["stage"]) if task["stage"] in ids else 0
        stage = stages[position]

        # ---- 阶段边界：运行期唯一允许改变决定的地方（§13 缝 6）
        row = db.get_task(task_id) or {}
        if row.get("status") == "cancelled":
            db.add_event("task.cancelled", task_id=task_id, box="KS")
            db.add_decision("circuit", "human", "任务在阶段边界被取消，不再开始新阶段", task_id=task_id)
            return "cancelled"

        spent = float(row.get("spent_usd") or 0.0)
        budget = float(row.get("budget_usd") or 0.0)
        if budget > 0 and spent >= budget:
            reason = f"已花 ${spent:.4f}，达到预算 ${budget:.4f}；停在新阶段开始之前"
            db.add_event("budget.blocked", task_id=task_id, box="CB", spent_usd=spent, budget_usd=budget)
            db.add_decision("circuit", "auto", reason, task_id=task_id, spent_usd=spent, budget_usd=budget)
            db.advance_task(task_id, status="waiting_approval", waiting_approval="budget")
            return "waiting_approval"

        tier = stage.get("tier") or "code-cheap"
        box = entry_box(position + 1)
        io = StageIO(
            task_id=str(task_id),
            stage=stage["id"],
            template=doc.get("id") or task["template"],
            tier=tier,
            budget_usd=float((stage.get("loop") or {}).get("budget_usd") or 0.0),
            spent_usd=spent,
            inputs={
                "title": task["title"],
                "stage_name": stage.get("name") or stage["id"],
                "prior": self._prior(task_id, ids, position),
            },
        )

        started = datetime.now(timezone.utc)
        db.add_event("stage.start", task_id=task_id, box=box, stage=stage["id"], tier=tier)
        log.info("任务 %s 阶段 %s（档位 %s）开始", task_id, stage["id"], tier)

        # 沙箱要在花模型钱之前跑（§3.10）：先把这个阶段的工作区摆好，并让容器
        # 自己证明模板里那份挂载矩阵真的生效。
        self._sandbox(task_id, stage)

        result, calls = agent.run_stage(io, stage["prompt"])

        run_id = db.add_run(
            task_id=task_id, stage=stage["id"], template=io.template, tier=tier,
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

        if result.status != "pass":
            db.add_event("stage." + result.status, task_id=task_id, run_id=run_id, box=box,
                         stage=stage["id"], note=result.note)
            # 卡片墙的红色只认 kind='error'。这里再补一条，是为了让「哪个阶段失败了」
            # 在墙上直接可见，而不需要点进任务详情才发现。
            db.add_event("error", task_id=task_id, run_id=run_id, box=box,
                         stage=stage["id"], note=result.note)
            db.add_decision("route", "auto", f"阶段 {stage['id']} 结果是 {result.status}，停在原地",
                            task_id=task_id, run_id=run_id, note=result.note)
            db.advance_task(
                task_id,
                status="waiting_approval" if result.status == "need_human" else "failed",
                spent_delta=result.cost_usd,
            )
            return result.status

        next_stage = ids[position + 1] if position + 1 < len(ids) else None
        db.add_event("stage.pass", task_id=task_id, run_id=run_id, box=box,
                     stage=stage["id"], note=result.note)
        db.add_decision(
            "route", "auto",
            f"阶段 {stage['id']} 通过，前进到 {next_stage or '（没有下一阶段，任务完成）'}",
            task_id=task_id, run_id=run_id,
        )
        db.advance_task(
            task_id,
            status="done" if next_stage is None else "queued",
            stage=next_stage,
            spent_delta=result.cost_usd,
        )
        if next_stage is None:
            db.add_event("task.done", task_id=task_id, box="DONE")
            return "done"
        return "pass"

    @staticmethod
    def _sandbox(task_id: int, stage: dict) -> None:
        """把这个阶段的工作区摆好，再起一个 agent 容器跑自检（§3.10 / L265）。

        **沙箱失败不让阶段失败**：这一阶段的产品是一份文档，而文档住在数据库里，
        不依赖工作区。但失败也不许是无声的 —— 发一条 `kind='error'` 让卡片墙变红，
        人到第 ② 页看得见。它到底该不该让阶段停下来，等 D5 有了真门禁再定。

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
