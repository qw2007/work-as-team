"""PostgreSQL 访问。

D1 只需要两件事：证明连得上（`ping`）和证明表建好了（`tables`）。
D2 加了两个读：卡片墙的 `activity` 和最近决策。
D3 加了队列的写读：`create_task` / `recent_tasks` / `queue_depth`。
D4 加了 worker 要用的那一组：`claim_task` 捞活，`add_run` / `add_span` /
`add_artifact` / `add_event` / `add_decision` 记账，`advance_task` 推进，
`task_detail` 给第 ② 页读。

再多的封装（ORM、迁移框架、仓储层）都要等真正需要它的那天——现在没有第二个
调用方，写出来就是给未来的自己出谜题。
"""

from __future__ import annotations

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .config import get_settings

# 建表脚本 db/init/001_schema.sql 的产物。健康检查按这个名字表核对，
# 而不是「有几张表」——LiteLLM 用的是同一个 database，它会加自己的表。
TABLES = ("tasks", "runs", "events", "spans", "decisions", "artifacts", "gate_runs")

_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    """惰性建池。

    关键细节：`/health` 在 PostgreSQL 没起来时必须返回一个**体面的 degraded**，
    而不是 500。所以池只在第一次真的要查询时才建，建不起来就抛给调用方变成
    一条组件失败记录，进程本身活着。
    """
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().database_url,
            min_size=1,
            max_size=4,  # agent 并发度是 1，4 已经宽出很多
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def ping(timeout: float = 3.0) -> tuple[bool, str]:
    try:
        with get_pool().connection(timeout=timeout) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True, "ok"
    except Exception as exc:  # noqa: BLE001 —— 探针要把任何异常变成一行文本
        return False, f"{type(exc).__name__}: {exc}"


def tables(timeout: float = 3.0) -> list[str]:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
            )
            return [row[0] for row in cur.fetchall()]


def activity(hours: int = 24, timeout: float = 3.0) -> dict[str, dict]:
    """按盒子统计最近的 events——卡片墙的状态灯就是从这里来的。

    盒子 id 从 `payload->>'box'` 取。events 表**故意没有 box 列**：加了列，
    每一处写事件的地方都要记得填它，忘一次就静默丢一格。放在 payload 里，
    写事件时顺手带一个 "box" 键就够；不带，这条事件就不属于任何盒子。

    于是「一个盒子通电了没有」不是写在 registry.py 里的常量，而是「有没有
    人往它上面写过事件」。D4 之后第一个盒子跑起来时，这面墙自己就亮了。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(payload->>'box', '')                  AS box,
                       count(*)                                       AS events,
                       count(*) FILTER (WHERE kind = 'error')         AS errors,
                       max(ts)                                        AS last_at
                FROM events
                WHERE ts >= now() - make_interval(hours => %s)
                GROUP BY 1
                """,
                (hours,),
            )
            rows = cur.fetchall()
    out: dict[str, dict] = {}
    for box, events, errors, last_at in rows:
        if not box:
            continue
        out[box] = {"events": events, "errors": errors, "last_at": last_at.isoformat()}
    return out


def recent_decisions(limit: int = 10, timeout: float = 3.0) -> list[dict]:
    """最近决策。decisions 是生长缝 4 的那本单一账本（§13 第 4 条）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, ts, kind, actor, reason FROM decisions ORDER BY ts DESC LIMIT %s",
                (limit,),
            )
            return [
                {
                    "id": row[0],
                    "ts": row[1].isoformat(),
                    "kind": row[2],
                    "actor": row[3],
                    "reason": row[4],
                }
                for row in cur.fetchall()
            ]


def create_task(
    title: str,
    template: str = "default",
    stage: str | None = None,
    budget_usd: float = 0.0,
    timeout: float = 3.0,
) -> dict:
    """建一个任务。D3 的「发 hello 任务」按钮就是它。

    只写一行，不做任何调度：`status='queued'` 就是「等 worker 来拿」。
    D4 的 worker 用 `SELECT ... FOR UPDATE SKIP LOCKED` 捞它（§13 缝 6 的
    多实例能力就是从这一行开始成立的）。

    按钮先于 worker 存在是刻意的：先有队列契约，再有消费者。反过来的话，
    worker 会长成一个「既能跑又负责定义任务长什么样」的东西。

    `stage` 是**模板里的阶段 id**（`goal`/`design`/…），不是序号：序号会在模板
    增删阶段时整体错位，而 id 不会。调用方从模板里取第一个阶段 id 传进来；
    传 None 就是「不知道从哪开始」，那时 worker 会自己退回模板的第一个阶段——
    但正常路径不该出现 None，出现就说明模板是空的。

    `budget_usd` 从模板的顶层预算抄下来，而不是留 0：0 在页面上和
    「还没算过」长得一样，而这两件事的处置完全不同。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tasks (title, template, stage, status, budget_usd)
                VALUES (%s, %s, %s, 'queued', %s)
                RETURNING id, created_at
                """,
                (title, template, stage, budget_usd),
            )
            row = cur.fetchone()
    return {
        "id": row[0],
        "title": title,
        "template": template,
        "stage": stage,
        "status": "queued",
        "budget_usd": float(budget_usd),
        "created_at": row[1].isoformat(),
    }


def recent_tasks(limit: int = 10, timeout: float = 3.0) -> list[dict]:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, template, stage, status, budget_usd, spent_usd,
                       created_at, updated_at
                FROM tasks ORDER BY id DESC LIMIT %s
                """,
                (limit,),
            )
            return [
                {
                    "id": row[0],
                    "title": row[1],
                    "template": row[2],
                    "stage": row[3],
                    "status": row[4],
                    "budget_usd": float(row[5]),
                    "spent_usd": float(row[6]),
                    "created_at": row[7].isoformat(),
                    "updated_at": row[8].isoformat(),
                }
                for row in cur.fetchall()
            ]


def waiting_tasks(timeout: float = 3.0) -> list[dict]:
    """所有在等人做决定的任务（审批中心第 ③ 页的数据源）。

    不只 `status='waiting_approval'` 的：预算停、门禁停、阶段出口确认都是同一个
    状态列的不同取值，但**有没有「在等」只由 `waiting_approval` 那一列决定**。
    按 `waiting_approval` 过滤，页面就自动跟着 worker 写的东西走，不用维护第二份名单。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, template, stage, status, waiting_approval,
                       budget_usd, spent_usd, created_at, updated_at
                FROM tasks
                WHERE waiting_approval IS NOT NULL
                ORDER BY updated_at DESC
                """
            )
            return [
                {
                    "id": row[0],
                    "title": row[1],
                    "template": row[2],
                    "stage": row[3],
                    "status": row[4],
                    "waiting_approval": row[5],
                    "budget_usd": float(row[6]),
                    "spent_usd": float(row[7]),
                    "created_at": row[8].isoformat(),
                    "updated_at": row[9].isoformat(),
                }
                for row in cur.fetchall()
            ]


def queue_depth(timeout: float = 3.0) -> dict[str, int]:
    """队列深度，按状态分组。空队列返回 `{}` 而不是补零——「没见过 queued」
    和「queued 是 0」在页面上应该显示成不同的东西。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status, count(*) FROM tasks GROUP BY status")
            return {row[0]: row[1] for row in cur.fetchall()}


# ---------------------------------------------------------------- D4：worker 用的那一组


def claim_task(timeout: float = 3.0) -> dict | None:
    """捞一个待跑的任务；没有就返回 None。

    `FOR UPDATE SKIP LOCKED` 是这一句的全部要点（§13 缝 6）：两个 worker 同时来捞，
    各自拿到不同的行，谁也不等谁。于是「worker 能不能开第二个实例」这个问题
    在这一行就回答完了——不需要分布式锁、不需要选主、不需要 Redis 参与。

    捞和改状态是同一条语句，所以不存在「捞到了但没标记」的窗口：进程正好在
    这一刻被杀，事务回滚，任务仍然是 queued，下次还会被捞起来。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                   SET status = 'running', updated_at = now()
                 WHERE id = (SELECT id
                               FROM tasks
                              WHERE status = 'queued'
                              ORDER BY priority, id
                              LIMIT 1
                                FOR UPDATE SKIP LOCKED)
                RETURNING id, title, template, stage, budget_usd, spent_usd
                """
            )
            row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "title": row[1],
        "template": row[2],
        "stage": row[3],
        "budget_usd": float(row[4]),
        "spent_usd": float(row[5]),
    }


def get_task(task_id: int, timeout: float = 3.0) -> dict | None:
    """只读任务那一行。

    worker 在**每个阶段开始之前**用它重读一次：取消标志（`status='cancelled'`）
    和已花金额都只在这里看得到，而这两件事都可能在上一阶段跑的时候被外面改掉。
    §13 缝 6 说的「每次 LLM/容器调用前检查取消标志」，落到代码就是这个函数。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, template, stage, status, budget_usd, spent_usd, waiting_approval
                FROM tasks WHERE id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0], "title": row[1], "template": row[2], "stage": row[3],
        "status": row[4], "budget_usd": float(row[5]), "spent_usd": float(row[6]),
        "waiting_approval": row[7],
    }


def advance_task(
    task_id: int,
    *,
    status: str | None = None,
    stage: str | None = None,
    spent_delta: float = 0.0,
    waiting_approval: str | None = None,
    timeout: float = 3.0,
) -> None:
    """推进一个任务的进度。传 None 的字段原样不动。

    `waiting_approval` 用的是 COALESCE，所以**这个函数清不掉它**——清它的是
    `resolve_approval()`（D6 的 HG 审批）：那是人的决定，不是流水线的决定。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                   SET status          = COALESCE(%s, status),
                       stage           = COALESCE(%s, stage),
                       spent_usd       = spent_usd + %s,
                       waiting_approval = COALESCE(%s, waiting_approval),
                       updated_at      = now()
                 WHERE id = %s
                """,
                (status, stage, spent_delta, waiting_approval, task_id),
            )


def resolve_approval(
    task_id: int,
    *,
    status: str,
    stage: str | None = None,
    timeout: float = 3.0,
) -> bool:
    """把一���停在 `waiting_approval` 的任务放回队列（或就地判死）。返回有没有改到行。

    这是 `advance_task` 的兄弟，不是它的参数：那两件事看起来都是「改 tasks 一行」，
    但**清除等待标记是人的决定**（批准），而推进阶段是流水线的决定。挤进同一个函数
    就会有一天出现「worker 顺手把人的等待标记清掉了」这种事故。

    带 `AND status = 'waiting_approval'` 是故意的：双击批准、两个人同时批准、
    或者任务其实已经跑了，都只会有一个赢，第二个拿 0 行并得到 False——
    调用方据此回 409，而不是假装成功。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                   SET status           = %s,
                       stage            = COALESCE(%s, stage),
                       waiting_approval = NULL,
                       updated_at       = now()
                 WHERE id = %s AND status = 'waiting_approval'
                """,
                (status, stage, task_id),
            )
            return cur.rowcount > 0


def add_run(
    *,
    task_id: int,
    stage: str,
    template: str,
    tier: str,
    status: str,
    cost_usd: float = 0.0,
    loops: int = 0,
    started_at=None,
    timeout: float = 3.0,
) -> int:
    """写一条**已经结束**的阶段执行记录，返回 run id。

    `runs` 没有 'running' 这个状态，这是刻意的：当前进度是 `tasks.status` 的事，
    `runs` 是完成记录。否则每行都要先 INSERT 再 UPDATE，而「谁在跑」（一直在变）
    和「跑完的结果」（要拿去做评测，不该变）就混进了同一张表。

    所以 `started_at` 必须由调用方显式传：默认的 now() 记的是**写这一行的时刻**，
    比真实开始时间晚了几十秒，而后面要看的正是这些秒数。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO runs (task_id, stage, template, tier, status,
                                  loops, cost_usd, started_at, ended_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()), now())
                RETURNING id
                """,
                (task_id, stage, template, tier, status, loops, cost_usd, started_at),
            )
            return cur.fetchone()[0]


def add_span(
    *,
    task_id: int | None,
    run_id: int | None,
    stage: str | None,
    tier: str | None,
    provider: str | None,
    model: str | None,
    prompt_version: str | None,
    prompt_sha256: str | None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    cost_usd: float = 0.0,
    latency_ms: int | None = None,
    status: str | None = None,
    error: str | None = None,
    timeout: float = 3.0,
) -> int:
    """一次 LLM / 容器调用一行。只 INSERT，从不 UPDATE（规格 §4 冻结修正）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO spans (task_id, run_id, stage, tier, provider, model,
                                   prompt_version, prompt_sha256, tokens_in, tokens_out,
                                   cost_usd, latency_ms, status, error)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    task_id, run_id, stage, tier, provider, model,
                    prompt_version, prompt_sha256, tokens_in, tokens_out,
                    cost_usd, latency_ms, status, error,
                ),
            )
            return cur.fetchone()[0]


def add_artifact(
    *,
    task_id: int,
    run_id: int | None,
    stage: str | None,
    kind: str,
    name: str,
    content: str | None,
    format: str = "md",
    path: str | None = None,
    timeout: float = 3.0,
) -> int:
    """阶段产出落库。正文进 content 列——契约里 Artifact 的文本就是唯一形态。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO artifacts (task_id, run_id, stage, kind, name, format, path, content)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (task_id, run_id, stage, kind, name, format, path, content),
            )
            return cur.fetchone()[0]


def add_gate_run(
    *,
    task_id: int,
    run_id: int | None,
    stage: str | None,
    gate: str,
    kind: str,
    result: str,
    command: str | None = None,
    exit_code: int | None = None,
    output: str | None = None,
    seconds: float | None = None,
    iteration: int = 0,
    timeout: float = 3.0,
) -> int:
    """一条门禁的执行记录（规格 §3.3「落 gate_runs 留证」）。

    `result` 的三种取值见 001_schema.sql 里那张表的注释：pass / fail / skip。
    这一列之所以不是布尔，是因为「不适用」既不是通过也不是失败。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO gate_runs
                    (task_id, run_id, stage, gate, kind, command, exit_code, result, output, seconds, iteration)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (task_id, run_id, stage, gate, kind, command, exit_code, result, output, seconds, iteration),
            )
            return cur.fetchone()[0]


def add_event(
    kind: str,
    *,
    task_id: int | None = None,
    run_id: int | None = None,
    box: str | None = None,
    timeout: float = 3.0,
    **payload,
) -> int:
    """写一条事件。

    `box` 是卡片墙认的那个键（见 `activity`）。不传就是一条不属于任何盒子的事件——
    worker 的启停就属于这一类，它不该点亮流程图里的任何一个格子。
    """
    data = dict(payload)
    if box:
        data["box"] = box
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO events (task_id, run_id, kind, payload) VALUES (%s, %s, %s, %s) RETURNING id",
                (task_id, run_id, kind, Jsonb(data)),
            )
            return cur.fetchone()[0]


def add_decision(
    kind: str,
    actor: str,
    reason: str = "",
    *,
    task_id: int | None = None,
    run_id: int | None = None,
    timeout: float = 3.0,
    **payload,
) -> int:
    """往 `decisions` 那本单一账本写一行（§13 缝 4）。

    actor 只有三种：`auto`（确定性代码按规则决定）、`model`（模型自己决定）、
    `human`（人决定的）。分不清就不该写——那说明这个决定还没有归属。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO decisions (task_id, run_id, kind, actor, reason, payload)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (task_id, run_id, kind, actor, reason, Jsonb(dict(payload))),
            )
            return cur.fetchone()[0]


def task_detail(task_id: int, timeout: float = 3.0) -> dict | None:
    """第 ② 页要的全部东西。

    七个小查询而不是一个 JOIN：它们的基数完全不同（一次任务 → 若干执行 → 每次执行
    若干次调用），JOIN 出来是笛卡尔积，页面上还得自己去重。七个往返比一次错读便宜。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, template, stage, status, priority, budget_usd, spent_usd,
                       waiting_approval, created_at, updated_at
                FROM tasks WHERE id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            task = {
                "id": row[0], "title": row[1], "template": row[2], "stage": row[3],
                "status": row[4], "priority": row[5],
                "budget_usd": float(row[6]), "spent_usd": float(row[7]),
                "waiting_approval": row[8],
                "created_at": row[9].isoformat(), "updated_at": row[10].isoformat(),
            }

            cur.execute(
                """
                SELECT id, stage, tier, status, loops, cost_usd, started_at, ended_at
                FROM runs WHERE task_id = %s ORDER BY id
                """,
                (task_id,),
            )
            runs = [
                {
                    "id": r[0], "stage": r[1], "tier": r[2], "status": r[3], "loops": r[4],
                    "cost_usd": float(r[5]),
                    "started_at": r[6].isoformat(),
                    "ended_at": r[7].isoformat() if r[7] else None,
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT id, ts, stage, tier, model, prompt_version, prompt_sha256,
                       tokens_in, tokens_out, cost_usd, latency_ms, status, error
                FROM spans WHERE task_id = %s ORDER BY id
                """,
                (task_id,),
            )
            spans = [
                {
                    "id": s[0], "ts": s[1].isoformat(), "stage": s[2], "tier": s[3],
                    "model": s[4], "prompt_version": s[5],
                    "prompt_sha256": (s[6] or "")[:12],
                    "tokens_in": s[7], "tokens_out": s[8], "cost_usd": float(s[9]),
                    "latency_ms": s[10], "status": s[11], "error": s[12],
                }
                for s in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT id, ts, stage, kind, name, format, path, length(content)
                FROM artifacts WHERE task_id = %s ORDER BY id
                """,
                (task_id,),
            )
            artifacts = [
                {
                    "id": a[0], "ts": a[1].isoformat(), "stage": a[2], "kind": a[3],
                    "name": a[4], "format": a[5], "path": a[6], "chars": a[7],
                }
                for a in cur.fetchall()
            ]

            cur.execute(
                "SELECT id, ts, kind, payload FROM events WHERE task_id = %s ORDER BY id",
                (task_id,),
            )
            events = [
                {"id": e[0], "ts": e[1].isoformat(), "kind": e[2], "payload": e[3]}
                for e in cur.fetchall()
            ]

            cur.execute(
                "SELECT id, ts, kind, actor, reason FROM decisions WHERE task_id = %s ORDER BY id",
                (task_id,),
            )
            decisions = [
                {"id": d[0], "ts": d[1].isoformat(), "kind": d[2], "actor": d[3], "reason": d[4]}
                for d in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT id, ts, stage, gate, kind, command, exit_code, result, output, seconds, iteration
                FROM gate_runs WHERE task_id = %s ORDER BY id
                """,
                (task_id,),
            )
            gates = [
                {
                    "id": g[0], "ts": g[1].isoformat(), "stage": g[2], "gate": g[3],
                    "kind": g[4], "command": g[5], "exit_code": g[6], "result": g[7],
                    "output": g[8], "seconds": g[9], "iteration": g[10],
                }
                for g in cur.fetchall()
            ]

    return {
        "task": task,
        "runs": runs,
        "spans": spans,
        "artifacts": artifacts,
        "events": events,
        "decisions": decisions,
        "gates": gates,
    }


def artifact_content(artifact_id: int, timeout: float = 3.0) -> dict | None:
    """单份交付物的正文。列表页只列名字和字数，正文按需取——
    六份文档的正文一次塞进一个小页面，是很便宜的坏事，但没有理由做它。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, stage, kind, name, format, content FROM artifacts WHERE id = %s",
                (artifact_id,),
            )
            row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0], "stage": row[1], "kind": row[2],
        "name": row[3], "format": row[4], "content": row[5],
    }


def stage_artifact(task_id: int, stage: str, timeout: float = 3.0) -> dict | None:
    """某个阶段产出的文档，给下一阶段当输入。

    取「最后一份」（`ORDER BY id DESC`）而不是「唯一一份」：将来一个阶段因为门禁不通过
    而重跑、写出第二份文档时，下一阶段要接的显然是新的那份。现在每个阶段只写一份，
    但把这条写对的地方只有这里，不必等到重跑那天再回来找。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT stage, name, content FROM artifacts
                WHERE task_id = %s AND stage = %s AND kind = 'document'
                ORDER BY id DESC LIMIT 1
                """,
                (task_id, stage),
            )
            row = cur.fetchone()
    if row is None:
        return None
    return {"stage": row[0], "name": row[1], "content": row[2]}
