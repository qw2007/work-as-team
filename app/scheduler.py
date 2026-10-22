"""SCH 时间排程器（D11 · 规格 §3.7 · 第 ⑧ 页）。

规格冻结的是 `APScheduler(SQLAlchemyJobStore) ＋ schedules 表`；这里只保留后半句。
**表是唯一事实来源**，APScheduler 退化成 cron / 时区的计算器：它的 `CronTrigger`
把 `0 2 * * *` 换算成「带时区的下一次触发时刻」，而这恰好是自己写最容易写错、
又最不需要我们发明的那部分。调度循环、记账、语义仍然在本进程里，和 worker /
monitor 是同一个模式（同一个镜像里三个线程，没有第四种进程形态）。

为什么不上 `SQLAlchemyJobStore`：它会在同一个库里再存一份作业状态，于是「这条日程
下次什么时候跑」有两个答案。cancels 已经演过一次两份账本对不上（见交接文档第五节），
而 JobStore 那份还藏在别的表里、第 ⑧ 页看不见。

三条语义（同样写在 001_schema.sql 的 `schedules` 段）：

- **错过就跳过，不补跑。** `misfire_grace_sec` 之内算准时；超了就只记一条事件，
  直接算下一次。一次重启后补跑十条日程，等于让预算熔断在几秒内连拒十次——它挡住的
  其实是一次意外，而不是十次需求。
- **`max_concurrent` 到了就跳过本次**，不排队：排队会让「每分钟一条」在卡住时
  堆出一串要花钱的任务，而日程的本意是「到时候做一次」。
- **系统级急停生效时不触发**（scope 为 `project` / `system` 的旗子）。一条日程在
  人被叫停之后还自己建任务，是仪表盘撒谎的另一种形态。
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# 按模块名（而不是 from apscheduler.triggers.cron import CronTrigger）导入一次：
# 本文件里有个类也叫 Scheduler，`from apscheduler.schedulers.background import
# Scheduler` 会把它盖掉，之后 `self.scheduler` / 类型注解就会指向错的类。
import apscheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import db, templates

log = logging.getLogger("wat.scheduler")

# 与 worker 的 2 秒不同：cron 的最小粒度是分钟，扫得太勤只是空转。
SCAN_SECONDS = 15.0
# 租约要比一个扫描周期长，又不能长到实例崩了要等很久才有人接手：
# 两个周期 + 30 秒，正好是 /health 判断「卡住」的那条线。
LEASE_SECONDS = int(2 * SCAN_SECONDS) + 30
TRIGGERS = ("cron", "interval")


class ScheduleError(ValueError):
    """日程写错了（表达式、时区、触发方式），要给人看的那句人话。"""


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo((name or "").strip() or "Asia/Shanghai")
    except Exception as exc:  # noqa: BLE001 —— ZoneInfo 抛的是 ZoneInfoNotFoundError
        raise ScheduleError(f"时区不认识：{name!r}") from exc


def interval_seconds(expr: str) -> int:
    """"90s" / "30m" / "2h" → 秒。最小 60 秒：更密的日程只会把队列当 cron 用。"""
    text = (expr or "").strip().lower()
    units = {"s": 1, "m": 60, "h": 3600}
    unit = text[-1:] if text else ""
    if unit not in units:
        raise ScheduleError(f"interval 要写成 90s / 30m / 2h，收到 {expr!r}")
    try:
        amount = int(text[:-1])
    except ValueError as exc:
        raise ScheduleError(f"interval 的数字读不出来：{expr!r}") from exc
    seconds = amount * units[unit]
    if seconds < 60:
        raise ScheduleError(f"interval 最少 60 秒，收到 {expr!r}")
    return seconds


def next_run(trigger: str, expr: str, timezone_name: str, after: datetime | None = None) -> datetime:
    """下一次触发时刻（UTC，带时区）。`after` 之后的**严格下一次**，不含 after 本身。

    纯函数：不碰数据库，测试可以直接钉死时间断言返回值。
    """
    tz = _tz(timezone_name)
    now = (after or datetime.now(timezone.utc)).astimezone(tz)
    text = (expr or "").strip()
    if trigger == "cron":
        try:
            cron = CronTrigger.from_crontab(text, timezone=tz)
        except ValueError as exc:
            raise ScheduleError(f"cron 写错了：{expr!r}（{exc}）") from exc
        fire = cron.get_next_fire_time(None, now)
    elif trigger == "interval":
        # 两个参数都别省：start_date 不给时触发器把「构造它的那一刻」当起点，
        # previous_fire_time 传 None 时它直接把 start_date 当下一次（也就是"现在"），
        # 只有传 now 才得到「now + 间隔」——正是 next_run 承诺的语义。
        fire = IntervalTrigger(seconds=interval_seconds(text), timezone=tz, start_date=now
                               ).get_next_fire_time(now, now)
    else:
        raise ScheduleError(f"trigger 只能是 {' / '.join(TRIGGERS)}，收到 {trigger!r}")
    if fire is None:
        raise ScheduleError(f"这个表达式算不出下一次触发：{expr!r}")
    return fire.astimezone(timezone.utc)


def validate(trigger: str, expr: str, timezone_name: str) -> None:
    """落表前的体检：触发方式、表达式、时区三者都过一遍，错了抛 ScheduleError。

    `next_run()` 也做同样的事，但它算的是「下一次」，页面在保存一条**暂停的**日程时
    不该为了校验去算一个用不上的时刻。这里只做解析，不关心起点。
    """
    if trigger not in TRIGGERS:
        raise ScheduleError(f"trigger 只能是 {' / '.join(TRIGGERS)}，收到 {trigger!r}")
    _tz(timezone_name)
    text = (expr or "").strip()
    if not text:
        raise ScheduleError("表达式不能为空")
    if trigger == "cron":
        try:
            CronTrigger.from_crontab(text)
        except ValueError as exc:
            raise ScheduleError(f"cron 写错了：{expr!r}（{exc}）") from exc
    else:
        interval_seconds(text)


def describe(trigger: str, expr: str, timezone_name: str) -> str:
    """给人看的一句话。页面和决策账本共用，免得两处各写一种说法。"""
    if trigger == "cron":
        return f"cron {expr}（{timezone_name}）"
    return f"每 {interval_seconds(expr)} 秒（{timezone_name}）"


def _blocked_by_kill() -> str | None:
    """系统级急停生效时返回一句为什么，否则 None。

    只看 `project` / `system`：`task` / `branch` 级旗子管不到「还没建出来的任务」，
    拿它们挡住一条日程等于让一条旗子悄悄关掉一个功能。
    """
    try:
        rows = db.active_cancels()
    except Exception:  # noqa: BLE001 —— 读不到就不拦，下一轮再说
        return None
    for row in rows:
        if row.get("scope") in ("project", "system"):
            who = row.get("actor") or "?"
            return f"急停生效中（{row['scope']} {row.get('target') or '全部'}，{who}）"
    return None


class Scheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # 多实例闸门用的身份：同一进程不变，抢租约时用来续租、退出时用来归还。
        self.instance_id = uuid.uuid4().hex[:8]
        self.standby = False
        self.runs = 0
        self.fired = 0
        self.skipped = 0
        self.last_scan: str | None = None
        self.last_error: str | None = None

    # -- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()
        log.info("调度线程已启动（%s）：单实例，%.0f 秒扫一次，错过就跳过",
                 id(self._thread), SCAN_SECONDS)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        try:
            db.release_scheduler_lease(self.instance_id)
        except Exception:  # noqa: BLE001 —— 关进程时数据库可能已经先关了
            pass

    def stats(self) -> dict:
        return {
            "alive": bool(self._thread and self._thread.is_alive()),
            "instance": self.instance_id,
            "standby": self.standby,
            "runs": self.runs,
            "fired": self.fired,
            "skipped": self.skipped,
            "last_scan": self.last_scan,
            "last_error": self.last_error,
        }

    def _loop(self) -> None:
        # 起来先等 5 秒：和 worker/monitor 一样，让数据库先接受连接，
        # 也避免「刚拉起就重启」时抢在别人前面触发。
        self._stop.wait(5.0)
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 —— 一轮失败不该让线程退出
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("排程这一轮失败：%s", self.last_error)
            self._stop.wait(SCAN_SECONDS)

    # -- 一轮 -------------------------------------------------------------
    def run_once(self) -> dict:
        """扫一次到期日程。返回本轮做了什么，给测试和 /health 看。

        开头先抢调度租约：抢不到说明另一个实例在扫，这一轮什么都不做。
        这不是「性能优化」，是正确性——两个进程各扫一次同一条 due 行，
        就会建出两条一模一样的任务、各花一套模型调用。
        """
        self.runs += 1
        try:
            mine = db.claim_scheduler_lease(self.instance_id, ttl_seconds=LEASE_SECONDS)
        except Exception as exc:  # noqa: BLE001 —— 库读不到时宁可当备用，也不重复触发
            self.standby = True
            self.last_error = f"抢调度租约失败：{type(exc).__name__}: {exc}"
            return {"due": 0, "fired": 0, "skipped": 0, "standby": True}
        self.standby = not mine
        if not mine:
            return {"due": 0, "fired": 0, "skipped": 0, "standby": True}

        self.last_scan = datetime.now(timezone.utc).isoformat(timespec="seconds")
        due = db.due_schedules()
        fired = skipped = 0
        for row in due:
            try:
                done = self.fire(row)
            except Exception as exc:  # noqa: BLE001 —— 一条坏日程不该拖住其他条
                done = False
                self.last_error = f"schedule {row.get('id')}: {type(exc).__name__}: {exc}"
                log.warning("日程 %s 触发失败：%s", row.get("id"), self.last_error)
                try:
                    db.mark_schedule(
                        row["id"],
                        next_run_at=next_run(row["trigger"], row["expr"], row["timezone"]),
                        error=self.last_error,
                    )
                except Exception:  # noqa: BLE001
                    pass
            if done:
                fired += 1
                self.fired += 1
            else:
                skipped += 1
                self.skipped += 1
        return {"due": len(due), "fired": fired, "skipped": skipped}

    def fire(self, row: dict) -> bool:
        """触发一条日程。返回是否真的建了任务（False = 跳过，原因会进事件）。"""
        now = datetime.now(timezone.utc)
        reason = _blocked_by_kill()
        if reason:
            self._skip(row, reason, now)
            return False

        if int(row.get("max_concurrent") or 1) <= db.running_for_schedule(row["id"]):
            self._skip(row, f"并发已满（{row.get('max_concurrent')}）", now)
            return False

        next_at = row.get("next_run_at")
        if next_at is not None:
            late = (now - next_at).total_seconds()
            if late > float(row.get("misfire_grace_sec") or 300):
                self._skip(row, f"错过 {int(late)} 秒，超过宽限，跳过不补跑", now)
                return False

        task = self._create_task(row)
        following = next_run(row["trigger"], row["expr"], row["timezone"], after=now)
        db.mark_schedule(row["id"], task_id=task["id"], next_run_at=following)
        db.add_event("schedule.fire", task_id=task["id"], box="SCH",
                     schedule_id=row["id"], next_run_at=following.isoformat())
        db.add_decision("schedule", row.get("created_by") or "auto",
                        f"日程「{row['name']}」触发", task_id=task["id"],
                        schedule_id=row["id"], why=describe(row["trigger"], row["expr"], row["timezone"]))
        log.info("日程 %s 触发任务 #%s", row["id"], task["id"])
        return True

    def _skip(self, row: dict, why: str, now: datetime) -> None:
        try:
            following = next_run(row["trigger"], row["expr"], row["timezone"], after=now)
        except ScheduleError as exc:
            db.mark_schedule(row["id"], next_run_at=None, error=str(exc))
            return
        db.mark_schedule(row["id"], next_run_at=following)
        db.add_event("schedule.skip", box="SCH", schedule_id=row["id"], why=why)

    def _create_task(self, row: dict) -> dict:
        """与 `POST /api/tasks` 同一套校验：模板读得出来、有阶段、预算从模板抄。"""
        try:
            doc = templates.load_template(row.get("template") or "default")
        except Exception as exc:  # noqa: BLE001
            raise ScheduleError(f"模板不可用：{type(exc).__name__}: {exc}") from exc
        stages = doc.get("stages") or []
        if not stages:
            raise ScheduleError(f"模板 {doc['id']} 里没有阶段，任务跑不起来")
        budget = float((doc.get("budget") or {}).get("usd") or 0.0)
        return db.create_task(
            row["title"],
            brief=row.get("brief") or "",
            template=doc["id"],
            stage=stages[0]["id"],
            budget_usd=budget,
            schedule_id=row["id"],
        )


scheduler = Scheduler()
