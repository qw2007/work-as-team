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

import json
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .config import get_settings

# 建表脚本 db/migrations/001_schema.sql 的产物。健康检查按这个名字表核对，
# 而不是「有几张表」——LiteLLM 用的是同一个 database，它会加自己的表。
TABLES = (
    "tasks", "runs", "events", "spans", "decisions", "artifacts", "gate_runs",
    "alerts", "notifications", "cancels", "schedules", "scheduler_lease", "submissions",
)

_pool: ConnectionPool | None = None


def _text(value):
    """PostgreSQL 的 text/jsonb 收不了 NUL（0x00），门禁输出里常带。

    #3851 实测：Q4 单元测试的 stdout 含 NUL → `add_event` 抛
    `DataError: PostgreSQL text fields cannot contain NUL (0x00) bytes`，
    整条任务被记成 failed，而真正的原因是门禁输出——不是模型，也不是代码。
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_text(v) for v in value]
    if isinstance(value, dict):
        return {k: _text(v) for k, v in value.items()}
    return value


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
    brief: str = "",
    template: str = "default",
    stage: str | None = None,
    budget_usd: float = 0.0,
    schedule_id: int | None = None,
    created_by: str = "",
    parent_id: int | None = None,
    depends_on: list[int] | None = None,
    stage_scope: list[str] | None = None,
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

    `brief` 是任务内容原文，与 title 分开：title 进列表、brief 进提示词。

    `created_by` 是身份别名（`qq:100000000` / `web:王谦` / `cron`），B1 起必填：
    「谁建的」决定了推送发给谁、这个人今天还能建几个。不给就是空串，旧调用方照旧能跑。

    `parent_id` / `depends_on` / `stage_scope` 是 P4 的拆分派发（006 迁移）：子任务
    挂在父任务下、等前置子任务 `done` 才被 worker 捞走、只跑 `stage_scope` 里那几段。
    三个都不给时行为与 P4 之前完全一致。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tasks (title, brief, template, stage, status, budget_usd,
                                   schedule_id, created_by, parent_id, depends_on, stage_scope)
                VALUES (%s, %s, %s, %s, 'queued', %s, %s, %s, %s, %s, %s)
                RETURNING id, created_at
                """,
                (title, brief, template, stage, budget_usd, schedule_id, created_by,
                 parent_id, depends_on or [], stage_scope),
            )
            row = cur.fetchone()
    return {
        "id": row[0],
        "title": title,
        "brief": brief,
        "template": template,
        "stage": stage,
        "status": "queued",
        "budget_usd": float(budget_usd),
        "created_by": created_by,
        "parent_id": parent_id,
        "created_at": row[1].isoformat(),
    }


def count_created_by(created_by: str, *, hours: int = 24, timeout: float = 3.0) -> int:
    """`created_by` 这个身份最近 N 小时建了几个任务（B1 的第一条闸）。

    按**滚动 24 小时**算，不按自然日：跨零点连建 5+5 个，对按自然日计的限额
    等于没有限额；而「24 小时内最多几个」这句话人对人也说得通。
    """
    if not created_by:
        return 0
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM tasks
                 WHERE created_by = %s
                   AND created_at > now() - make_interval(hours => %s)
                """,
                (created_by, int(hours)),
            )
            return int(cur.fetchone()[0])


def count_events(task_id: int, kind: str, timeout: float = 3.0) -> int:
    """这个任务身上某类事件有几条（自动重试靠它判「试过几次了」）。

    不新加列：重试次数属于「发生了什么」，`events` 本来就是这本账。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM events WHERE task_id = %s AND kind = %s",
                (task_id, kind),
            )
            return int(cur.fetchone()[0])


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
                       budget_usd, spent_usd, created_at, updated_at, created_by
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
                    "created_by": row[10] or "",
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


def claim_task(timeout: float = 3.0, worker_id: str | None = None) -> dict | None:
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
                   SET status = 'running', updated_at = now(),
                       worker_id = COALESCE(%s, worker_id)
                 WHERE id = (SELECT t.id
                               FROM tasks t
                              WHERE t.status = 'queued'
                                -- 已经有孩子的父任务不再参与调度（#3851）：
                                -- 派发完就该等收口，再捞起来会把它自己的阶段
                                -- 从头跑一遍，等于把孩子的活重做一次。
                                AND NOT (t.plan IS NOT NULL
                                         AND EXISTS (SELECT 1 FROM tasks c
                                                      WHERE c.parent_id = t.id))
                                -- P4：依赖没就绪的子任务不派发。依赖是任务 id 数组，
                                -- 「全部 done」才算就绪；failed 的依赖会永远等下去，
                                -- 由父任务收口时一并判失败（dispatch.settle_parent）。
                                AND NOT EXISTS (
                                    SELECT 1 FROM unnest(t.depends_on) AS dep_id
                                     JOIN tasks d ON d.id = dep_id
                                     WHERE d.status <> 'done')
                              ORDER BY t.priority, t.id
                              LIMIT 1
                                FOR UPDATE SKIP LOCKED)
                RETURNING id, title, brief, template, stage, budget_usd, spent_usd,
                          created_by, parent_id, depends_on, stage_scope, plan
                """,
                (worker_id,),
            )
            row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "title": row[1],
        "brief": row[2],
        "template": row[3],
        "stage": row[4],
        "budget_usd": float(row[5]),
        "spent_usd": float(row[6]),
        # B1 起带上：第一条推送要发给建任务的人，而 worker 只看得见这一行。
        "created_by": row[7] or "",
        "parent_id": row[8],
        "depends_on": list(row[9] or []),
        "stage_scope": list(row[10] or []) or None,
        "plan": row[11],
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
                SELECT id, title, template, stage, status, budget_usd, spent_usd,
                       waiting_approval, created_by, parent_id, depends_on, stage_scope, plan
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
        "waiting_approval": row[7], "created_by": row[8] or "",
        "parent_id": row[9], "depends_on": list(row[10] or []),
        "stage_scope": list(row[11] or []) or None,
        "plan": row[12],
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


def set_plan(task_id: int, plan: dict, *, timeout: float = 3.0) -> None:
    """把规划结果落到 `tasks.plan`（P4）。

    单独一个函数而不是塞 `advance_task`：`plan` 是 JSONB，`advance_task` 的签名
    是「一个阶段推进一格」，把结构化文档塞进去会让它变成万能函数。
    """
    import json as _json

    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE tasks SET plan = %s::jsonb, updated_at = now() WHERE id = %s",
                (_json.dumps(plan, ensure_ascii=False), task_id),
            )


def children(parent_id: int, *, timeout: float = 3.0) -> list[dict]:
    """父任务下的子任务（含状态与花费），按建的时间排。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, status, stage, budget_usd, spent_usd, depends_on, stage_scope
                  FROM tasks WHERE parent_id = %s ORDER BY id
                """,
                (parent_id,),
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "title": r[1], "status": r[2], "stage": r[3],
         "budget_usd": float(r[4]), "spent_usd": float(r[5]),
         "depends_on": list(r[6] or []), "stage_scope": list(r[7] or [])}
        for r in rows
    ]


def subtree_ids(task_id: int, *, timeout: float = 3.0) -> list[int]:
    """这个任务和它所有子孙的 id（含自己）。

    急停的语义是「这棵树停下」，不是「停这一行」——#4006 现场：父任务被拆成
    #4007/#4008 之后，只停父行会让两个子任务继续烧预算、还会弹出审批卡。
    层级上限是 3（迁移 006），递归 CTE 一条查询拿全，不做额外防护。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH RECURSIVE t AS (
                    SELECT id FROM tasks WHERE id = %s
                    UNION ALL
                    SELECT c.id FROM tasks c JOIN t ON c.parent_id = t.id
                )
                SELECT id FROM t
                """,
                (task_id,),
            )
            return [int(r[0]) for r in cur.fetchall()]


def ancestor_ids(task_id: int, *, timeout: float = 3.0) -> list[int]:
    """这个任务的上级链（不含自己），由近到远。

    `stop_reason` 用它回答「管住我祖先的那条旗子管不管得到我」——没有它，
    父任务上的急停对已经在跑的子任务是隐形的。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH RECURSIVE up AS (
                    SELECT id, parent_id FROM tasks WHERE id = %s
                    UNION ALL
                    SELECT p.id, p.parent_id FROM tasks p JOIN up ON p.id = up.parent_id
                )
                SELECT id FROM up WHERE id <> %s
                """,
                (task_id, task_id),
            )
            return [int(r[0]) for r in cur.fetchall()]


def children_budget(parent_id: int, *, timeout: float = 3.0) -> float:
    """已经分出去的预算之和。父任务再加子任务前要用它做校验。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(sum(budget_usd), 0) FROM tasks WHERE parent_id = %s",
                (parent_id,),
            )
            return float(cur.fetchone()[0] or 0.0)


def abandon_unreachable(*, timeout: float = 3.0, rounds: int = 4) -> list[dict]:
    """把「上游已经 failed/cancelled」的排队子任务标成 cancelled。

    #657 的教训：`claim_task` 只认「依赖全部 done」才算就绪，所以上游 failed 之后
    下游会永远 queued，父任务永远收不齐、也收不了口。这里顺着依赖链往下清，
    最多 `rounds` 轮（子任务层级上限是 3，多留一轮余量），返回被清掉的行。
    """
    killed: list[dict] = []
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            for _ in range(max(1, rounds)):
                cur.execute(
                    """
                    UPDATE tasks t
                       SET status = 'cancelled', updated_at = now()
                     WHERE t.status = 'queued'
                       AND EXISTS (
                           SELECT 1 FROM unnest(t.depends_on) AS dep_id
                             JOIN tasks d ON d.id = dep_id
                            WHERE d.status IN ('failed', 'cancelled'))
                    RETURNING t.id, t.parent_id, t.title
                    """,
                )
                rows = cur.fetchall()
                if not rows:
                    break
                killed.extend(
                    {"id": int(r[0]), "parent_id": r[1], "title": r[2]} for r in rows
                )
    return killed


def settle_parent(parent_id: int, *, timeout: float = 3.0) -> dict | None:
    """子任务全部有结论后收口父任务。

    规则（`work-as-team-plan-design/docs/target-agentification-4.md` §4）：全部 `done` → 父任务 `done`；
    任一 `failed`/`cancelled` → 父任务 `failed` 并写明是哪一个。还有在跑的 → 不动。
    父任务的 `spent_usd` 取「自己的 + 子任务之和」，因为预算本来就是按父任务批的。
    """
    kids = children(parent_id, timeout=timeout)
    if not kids:
        return None
    bad = [k for k in kids if k["status"] in ("failed", "cancelled")]
    pending = [k for k in kids if k["status"] not in ("done", "failed", "cancelled")]
    total = round(sum(k["spent_usd"] for k in kids), 6)
    if pending:
        # 孩子全都在等人批：父任务不是「还在跑」，而是「卡在人手里」。
        # 停在 waiting_children 会让人以为它永远不会结束（#3937 现场），
        # 所以把父任务也标成 waiting_approval，并注明是在等孩子。
        if not bad and all(k["status"] == "waiting_approval" for k in pending):
            with get_pool().connection(timeout=timeout) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE tasks
                           SET status = 'waiting_approval',
                               waiting_approval = 'children',
                               spent_usd = greatest(spent_usd, %s),
                               updated_at = now()
                         WHERE id = %s AND status NOT IN ('done', 'failed', 'cancelled')
                        """,
                        (total, parent_id),
                    )
            return {
                "status": "waiting_approval",
                "waiting_approval": "children",
                "pending": len(pending),
                "total": total,
            }
        return {"status": "pending", "pending": len(pending), "total": total}
    status = "failed" if bad else "done"
    note = ""
    if bad:
        note = "子任务失败：" + "、".join(f'#{k["id"]} {k["title"]}' for k in bad)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                   SET status = %s, spent_usd = greatest(spent_usd, %s), updated_at = now()
                 WHERE id = %s
                """,
                (status, total, parent_id),
            )
    return {"status": status, "total": total, "note": note, "children": len(kids)}


def reopen_parent(task_id: int, *, timeout: float = 3.0) -> bool:
    """恢复急停时，把「因为子任务被停而收了口的父任务」放回等待。

    没有它，`kill.cancel` 停掉整棵子树、父任务被 `settle_parent` 判成 failed 之后，
    一次 `resume` 只会把子任务放回队列，父任务却永远躺在 failed 里——账上就成了
    「孩子还在跑，父亲已经死了」。只动有子任务且状态是 failed 的行。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks t
                   SET status = 'waiting_children', waiting_approval = NULL, updated_at = now()
                 WHERE t.id = %s
                   AND t.status = 'failed'
                   AND EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id = t.id)
                """,
                (task_id,),
            )
            return cur.rowcount > 0


def rerun_stage(task_id: int, stage: str, *, timeout: float = 3.0) -> bool:
    """把已判死的任务放回队列，从指定阶段重跑。返回有没有改到行。

    这是第三个「人改任务状态」的入口，与 `resolve_approval` 并列：
    批准是「阶段卡住了，放它重跑一次」；这里是「任务已经 failed/cancelled，
    人让它从某个阶段再来」。两者都**不清 `spent_usd`**——那是钱已花掉的记录，
    重跑不是撤销；也都不动 `kill` 旗子，急停由 `kill.resume` 管。

    带 `AND status IN (...)` 是故意的：worker 正在跑的任务、或已经 done 的任务
    不能被人在背后改回队列，否则同一次执行会出现两条互相矛盾的记录。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                   SET status='queued', stage=%s, waiting_approval=NULL, updated_at=now()
                 WHERE id=%s AND status IN ('failed', 'cancelled', 'blocked')
                """,
                (stage, task_id),
            )
            return cur.rowcount > 0


def rerun_stage_reason(task_id: int, stage: str, *, timeout: float = 3.0) -> str | None:
    """`rerun_stage()` 会返回 False 的理由；`None` 表示按理该成功。

    为什么不改返回值：`rerun_stage()` 被 API、冒烟、脚本三处按 bool 用，改成元组
    是静默破坏。这里只读一次，把「到底为什么不行」说清楚——「状态在检查之后变了」
    既没说现在是 `queued` 还是 `running`，也没说该等还是该人工处理。
    """
    task = get_task(task_id, timeout=timeout)
    if task is None:
        return "task_not_found"
    if task["status"] not in ("failed", "cancelled", "blocked"):
        return f"status_{task['status']}"
    return None


def spend_by_task(task_id: int, *, timeout: float = 3.0) -> dict:
    """任务页「各阶段花费」的本系统账，按阶段分开。

    口径与 `today_spend()` 一致：`runs.cost_usd` 求和（网关 spend logs 的落库副本）。
    与网关对账时**以网关为准**——本表漏记只会让差额为正，所以差额有意义、绝对值没有。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT stage, count(*) AS runs, coalesce(sum(cost_usd), 0) AS usd
                  FROM runs WHERE task_id = %s
                 GROUP BY stage ORDER BY stage
                """,
                (task_id,),
            )
            rows = [
                {"stage": r[0], "runs": int(r[1]), "usd": round(float(r[2]), 6)}
                for r in cur.fetchall()
            ]
    return {"stages": rows, "total_usd": round(sum(r["usd"] for r in rows), 6)}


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
                (task_id, run_id, stage, gate, kind, _text(command), exit_code, result, _text(output), seconds, iteration),
            )
            return cur.fetchone()[0]


def add_event_idem(
    kind: str,
    *,
    client_id: str,
    task_id: int | None = None,
    run_id: int | None = None,
    box: str | None = None,
    timeout: float = 3.0,
    **payload,
) -> tuple[int, bool]:
    """幂等写事件：同一个 `(kind, client_id)` 只落一行。

    返回 `(id, duplicate)`。重复投递时回库里已有的 id、`duplicate=True`——
    调用方（`POST /v1/events` 的 bot 兜底路径）靠它把「回包超时后重发」
    变成一次无害的重放，而不是页面上多一行。
    """
    import json as _json

    data = dict(payload)
    sql = (
        "INSERT INTO events (kind, task_id, run_id, client_id, payload) "
        "VALUES (%s, %s, %s, %s, %s::jsonb) "
        "ON CONFLICT (kind, client_id) WHERE client_id IS NOT NULL DO NOTHING "
        "RETURNING id"
    )
    with get_pool().connection(timeout=timeout) as conn, conn.cursor() as cur:
        cur.execute(sql, (kind, task_id, run_id, client_id, _json.dumps(_text(data), ensure_ascii=False)))
        row = cur.fetchone()
        if row:
            return int(row[0]), False
        cur.execute("SELECT id FROM events WHERE kind = %s AND client_id = %s", (kind, client_id))
        hit = cur.fetchone()
        return (int(hit[0]) if hit else 0), True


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
    # 超预算的 payload 在这里就削掉并留痕（`payload_truncated`），别等到查询时才发现
    # 一条事件把整页撑爆。lazy import：`event_retention` 反过来要用本模块的 SQL 助手。
    from .event_retention import trim_payload  # noqa: PLC0415

    data = trim_payload(data)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO events (task_id, run_id, kind, payload) VALUES (%s, %s, %s, %s) RETURNING id",
                (task_id, run_id, kind, Jsonb(data)),
            )
            return cur.fetchone()[0]


def recent_events(
    limit: int = 20,
    *,
    since_id: int | None = None,
    timeout: float = 3.0,
) -> list[dict]:
    """最近的事件，按 id 倒序（新→旧）。

    `since_id` 是给订阅方续读的游标：给了就只要比它新的，仍按倒序返回。
    为什么要有这个函数而不是各处自己写 SQL：`payload` 是 jsonb，取出来必须保证是
    dict，页面上直接 `.get()` 才不会因为一行脏数据把整页打挂。
    """
    limit = max(1, min(int(limit or 20), 200))
    sql = "SELECT id, ts, task_id, run_id, kind, payload FROM events"
    args: list = []
    if since_id is not None:
        sql += " WHERE id > %s"
        args.append(int(since_id))
    sql += " ORDER BY id DESC LIMIT %s"
    args.append(limit)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(args))
            rows = cur.fetchall()
    out = []
    for row in rows:
        payload = row[5] if isinstance(row[5], dict) else {}
        out.append({
            "id": row[0],
            "ts": row[1].isoformat() if hasattr(row[1], "isoformat") else str(row[1]),
            "task_id": row[2],
            "run_id": row[3],
            "kind": row[4],
            "payload": payload,
        })
    return out


def event_counts_by_kind(where: str, args: tuple, chunk: int = 5000) -> dict[str, int]:
    """按 `where` 条件数一遍事件，返回 {kind: 条数}，最多看 `chunk` 行。

    给 `app/event_retention.py` 的保留策略用：删之前先知道「删的是什么」——
    日志里只写「删了 N 条」等于没写，出问题时没法判断删错没删错。
    """
    sql = (
        "SELECT kind, count(*) FROM ("
        f"  SELECT kind FROM events WHERE {where} LIMIT %s"
        ") t GROUP BY kind"
    )
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (*args, int(chunk)))
            return {row[0]: row[1] for row in cur.fetchall()}


def delete_events_where(where: str, args: tuple, chunk: int = 5000) -> int:
    """删掉满足 `where` 的事件，一次最多 `chunk` 行；返回实际删掉的行数。

    分块是为了不长时间锁表：cron 每天跑一次，删不完明天继续，
    这比「一条大 DELETE 把表锁住几十秒」安全得多。
    """
    sql = (
        "DELETE FROM events WHERE id IN ("
        f"  SELECT id FROM events WHERE {where} LIMIT %s"
        ")"
    )
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (*args, int(chunk)))
            return cur.rowcount or 0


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
                SELECT id, title, brief, template, stage, status, priority, budget_usd, spent_usd,
                       waiting_approval, created_at, updated_at,
                       parent_id, depends_on, plan, stage_scope
                FROM tasks WHERE id = %s
                """,
                (task_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            task = {
                "id": row[0], "title": row[1], "brief": row[2], "template": row[3],
                "stage": row[4], "status": row[5], "priority": row[6],
                "budget_usd": float(row[7]), "spent_usd": float(row[8]),
                "waiting_approval": row[9],
                "created_at": row[10].isoformat(), "updated_at": row[11].isoformat(),
                # P4：家谱与计划。面板要能直接说「这一单拆成了哪几块、谁在等谁」，
                # 而不是让人去 psql 里翻 parent_id。
                "parent_id": row[12],
                "depends_on": list(row[13] or []),
                "plan": row[14],
                "stage_scope": list(row[15] or []),
            }

            cur.execute(
                """
                SELECT id, stage, tier, status, loops, cost_usd, started_at, ended_at,
                       human_minutes, human_cost_usd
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
                    "human_minutes": float(r[8]) if r[8] is not None else None,
                    "human_cost_usd": float(r[9]) if r[9] is not None else None,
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
                "SELECT id, ts, kind, actor, reason, payload FROM decisions WHERE task_id = %s ORDER BY id",
                (task_id,),
            )
            decisions = [
                {"id": d[0], "ts": d[1].isoformat(), "kind": d[2], "actor": d[3], "reason": d[4], "payload": d[5]}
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

    # 每个阶段花了多少：runs 里已有 stage + cost_usd，按阶段求和就是答案。
    # 页面用它回答「这一阶段贵不贵」，不需要再看 spans 明细。
    by_stage: dict[str, dict] = {}
    for _r in runs:
        agg = by_stage.setdefault(_r["stage"], {"stage": _r["stage"], "runs": 0, "cost_usd": 0.0, "loops": 0})
        agg["runs"] += 1
        agg["cost_usd"] = round(agg["cost_usd"] + _r["cost_usd"], 6)
        agg["loops"] += _r["loops"] or 0

    return {
        "task": task,
        "runs": runs,
        "cost_by_stage": list(by_stage.values()),
        "spans": spans,
        "artifacts": artifacts,
        "events": events,
        "decisions": decisions,
        "gates": gates,
    }


def stage_documents(task_id: int, timeout: float = 5.0) -> list[dict]:
    """这一任务的阶段文档正文（`kind='document'`），供 DOC1–DOC8 渲染引用。

    `task_detail` 里只带 `length(content)`——页面不需要把几万字塞进轮询响应。
    渲染交接文档时正好相反：要的就是正文。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, stage, name, content
                FROM artifacts
                WHERE task_id = %s AND kind = 'document'
                ORDER BY id
                """,
                (task_id,),
            )
            return list(cur.fetchall())


def replace_docs(task_id: int, docs: list[dict], timeout: float = 10.0) -> int:
    """用新渲染的 DOC1–DOC8 替换旧的。

    交接文档是**状态的投影**，不是历史记录：同一份状态渲染两次必须得到同一份文本，
    所以覆盖旧的是安全的，也是必需的——留着上一版会让人分不清哪份是现在的。
    阶段的 document/file 不受影响（那才是历史）。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM artifacts WHERE task_id = %s AND kind ~ '^DOC[1-8]$'",
                (task_id,),
            )
            for d in docs:
                cur.execute(
                    """
                    INSERT INTO artifacts (task_id, run_id, stage, kind, name, format, path, content)
                    VALUES (%s, NULL, NULL, %s, %s, 'md', NULL, %s)
                    """,
                    (task_id, d["kind"], d["name"], d["content"]),
                )
    return len(docs)


def task_docs(task_id: int, timeout: float = 3.0) -> list[dict]:
    """一个任务的交接文档（DOC1–DOC8），给 B5 打包发文件用。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT kind, name, content FROM artifacts
                WHERE task_id = %s AND kind ~ '^DOC[1-8]$'
                ORDER BY kind
                """,
                (task_id,),
            )
            return list(cur.fetchall())


def tasks_since(hours: int = 12, timeout: float = 3.0) -> list[dict]:
    """最近 N 小时里有过动作的任务（早间摘要用）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, title, status, waiting_approval, created_by, updated_at
                FROM tasks
                WHERE updated_at > now() - make_interval(hours => %s)
                ORDER BY updated_at DESC
                LIMIT 50
                """,
                (int(hours),),
            )
            return list(cur.fetchall())


def done_tasks(timeout: float = 3.0) -> list[dict]:
    """已经跑完的任务，以及它们各有几份交接文档（第 ⑥ 页用）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT t.id, t.title, t.template, t.stage, t.spent_usd, t.updated_at,
                       (SELECT count(*) FROM artifacts a
                         WHERE a.task_id = t.id AND a.kind ~ '^DOC[1-8]$') AS docs,
                       (SELECT sum(r.human_minutes) FROM runs r WHERE r.task_id = t.id)
                         AS human_minutes,
                       (SELECT sum(r.human_cost_usd) FROM runs r WHERE r.task_id = t.id)
                         AS human_cost_usd
                FROM tasks t
                WHERE t.status = 'done'
                ORDER BY t.updated_at DESC
                LIMIT 50
                """
            )
            # NUMERIC 默认被编码成字符串（页面那边 `(t.spent_usd || 0).toFixed` 会直接
            # 抛 TypeError，整个轮询停摆）；recent_tasks 早就转成 float 了，这里对齐。
            return [
                {
                    **row,
                    "spent_usd": float(row["spent_usd"]),
                    "human_minutes": (
                        float(row["human_minutes"]) if row["human_minutes"] is not None else None
                    ),
                    "human_cost_usd": (
                        float(row["human_cost_usd"])
                        if row["human_cost_usd"] is not None
                        else None
                    ),
                }
                for row in cur.fetchall()
            ]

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


# --------------------------------------------------------------------- D7 监控
# 这里的每个函数都只做一次往返。监控是唯一「每 60 秒无条件跑一遍」的代码路径，
# 一个探测器一次查询叠加起来会在 8 GiB 的机器上变成噪音。


def upsert_alert(
    *,
    kind: str,
    dedup_key: str,
    severity: str = "warn",
    task_id: int | None = None,
    stage: str | None = None,
    detail: dict | None = None,
    silence_minutes: float = 10.0,
    timeout: float = 3.0,
) -> dict:
    """告警去重与合并（MON5）。

    静默窗口内同一个 `dedup_key` 再响一次**不新增行**：`count +1`、`last_ts` 推后，
    返回 `created=False`。理由写在 001_schema.sql 那张表的注释里——告警风暴不是
    「更详细」，它会把真正的告警淹掉。

    先用 UPDATE ... RETURNING 试吞，吞不到才 INSERT：两条语句一次往返，
    而且并发下最多两个扫描器同时 INSERT 同一个 key（`db/monitor` 只有一个线程，
    这里不为它加锁）。
    """
    payload = Jsonb(detail or {})
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE alerts
                   SET count = count + 1, last_ts = now(), detail = %s
                 WHERE dedup_key = %s AND state = 'open'
                   AND last_ts > now() - (%s * interval '1 minute')
                RETURNING id, count
                """,
                (payload, dedup_key, silence_minutes),
            )
            row = cur.fetchone()
            if row is not None:
                return {"alert_id": row[0], "count": row[1], "created": False}
            cur.execute(
                """
                INSERT INTO alerts (kind, severity, task_id, stage, dedup_key, detail)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (kind, severity, task_id, stage, dedup_key, payload),
            )
            return {"alert_id": cur.fetchone()[0], "count": 1, "created": True}


def add_notification(
    *,
    alert_id: int | None,
    channel: str = "web",
    target: str | None = None,
    status: str = "sent",
    note: str | None = None,
    timeout: float = 3.0,
) -> int:
    """一条通知（MON6）。D7 只有 `web` 渠道——页面就是通知本身。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO notifications (alert_id, channel, target, status, note)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (alert_id, channel, target, status, note),
            )
            return cur.fetchone()[0]


def recent_alerts(limit: int = 20, timeout: float = 3.0) -> list[dict]:
    """最近的告警，新的在前。页面上要能看出「这一条响过几次、最后一次是什么时候」。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, ts, last_ts, count, kind, severity, task_id, stage, state, detail
                FROM alerts ORDER BY last_ts DESC LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0], "ts": r[1].isoformat(), "last_ts": r[2].isoformat(), "count": r[3],
            "kind": r[4], "severity": r[5], "task_id": r[6], "stage": r[7],
            "state": r[8], "detail": r[9],
        }
        for r in rows
    ]


def monitor_numbers(timeout: float = 5.0) -> dict:
    """页面 ④ 与 `/metrics` 共用的那一份数字，一次往返。

    共用是为了让两处读到的不是两个时刻的宇宙：`/metrics` 被 Prometheus 刮一次、
    页面被浏览器轮询一次，如果它们各自算一遍，「面板上 3 个在跑、指标里 2 个」
    这种对话会反复发生。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  (SELECT count(*) FROM tasks),
                  (SELECT count(*) FROM tasks WHERE status = 'queued'),
                  (SELECT count(*) FROM tasks WHERE status = 'running'),
                  (SELECT count(*) FROM tasks WHERE waiting_approval IS NOT NULL),
                  (SELECT count(*) FROM tasks WHERE status = 'done'),
                  (SELECT count(*) FROM tasks WHERE status = 'failed'),
                  (SELECT count(*) FROM tasks WHERE status = 'cancelled'),
                  (SELECT count(*) FROM runs),
                  (SELECT count(*) FROM spans),
                  (SELECT count(*) FROM events),
                  (SELECT count(*) FROM decisions),
                  (SELECT count(*) FROM decisions WHERE kind IN ('circuit', 'escalate')),
                  (SELECT coalesce(sum(cost_usd), 0) FROM spans WHERE ts >= date_trunc('day', now())),
                  (SELECT coalesce(sum(cost_usd), 0) FROM spans),
                  (SELECT count(*) FROM gate_runs WHERE result = 'fail'),
                  (SELECT count(*) FROM gate_runs WHERE result = 'pass'),
                  (SELECT count(*) FROM alerts WHERE state = 'open'),
                  (SELECT count(*) FROM alerts WHERE state = 'open' AND severity = 'high'),
                  (SELECT count(*) FROM notifications),
                  (SELECT coalesce(max(max_iteration), 0) FROM mon_task_health),
                  (SELECT coalesce(max(streak), 0) FROM mon_fail_streak),
                  (SELECT coalesce(sum(bad_runs), 0) FROM mon_task_health)
                """
            )
            r = cur.fetchone()
    keys = (
        "tasks", "queued", "running", "waiting", "done", "failed", "cancelled",
        "runs", "spans", "events", "decisions", "circuits",
        "cost_today_usd", "cost_total_usd",
        "gates_failed", "gates_passed", "alerts_open", "alerts_high",
        "notifications", "max_iteration", "max_fail_streak", "bad_runs",
    )
    return {k: (float(v) if k.startswith("cost_") else int(v or 0)) for k, v in zip(keys, r)}


# ----------------------------------------------------------------- D7 紧急终止
# `cancels` 是一张**只追加**的旗子表：一行 = 一次终止决定，`active=false` 才是撤销。
# 不删行是因为「谁在什么时候停过、后来谁恢复的」本身就是要留下来的东西
# —— 急停之后追责的第一个问题永远是「当时是谁停的」。


def add_cancel(
    *,
    scope: str,
    target: str | None,
    actor: str,
    reason: str = "",
    timeout: float = 3.0,
) -> int:
    """插一条终止旗子。`target` 的含义随 `scope` 变：task → 任务 id，branch → 阶段名。

    全体 / 全项目急停没有目标，schema 里用 `'*'` 当占位（`target TEXT NOT NULL DEFAULT '*'`）。
    显式传 None 会绕过那个默认值，直接撞 not-null 约束——第 ⑦ 页选「全体」点停报
    `HTTP 500` 就是这么来的。
    """
    target = target or "*"
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO cancels (scope, target, actor, reason)
                VALUES (%s, %s, %s, %s) RETURNING id
                """,
                (scope, target, actor, reason),
            )
            return cur.fetchone()[0]


def active_cancels(timeout: float = 3.0) -> list[dict]:
    """所有还在生效的旗子。worker 每次调用前查这一份，页面也显示这一份。

    整张表最多几行（人亲手点出来的），所以不做缓存：缓存唯一的作用是让
    「点了急停但还在跑」变成可能。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, ts, scope, target, actor, reason
                FROM cancels WHERE active ORDER BY id
                """
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(), "scope": r[2], "target": r[3],
         "actor": r[4], "reason": r[5]}
        for r in rows
    ]


def recent_cancels(limit: int = 20, timeout: float = 3.0) -> list[dict]:
    """历史（含已恢复的），页面下半部分用。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, ts, scope, target, actor, reason, active, resumed_at, resume_actor
                FROM cancels ORDER BY id DESC LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(), "scope": r[2], "target": r[3], "actor": r[4],
         "reason": r[5], "active": r[6],
         "resumed_at": r[7].isoformat() if r[7] else None, "resume_actor": r[8]}
        for r in rows
    ]


def cancels_list(*, active: bool | None = None, target: str | None = None,
                 limit: int = 100, timeout: float = 3.0) -> list[dict]:
    """`/v1/kills` 用的清单：**倒序**、可过滤、带 limit。

    为什么单独开一个而不是复用 `active_cancels()`：那个函数是给 worker 的「有没有
    生效中的旗子」，判据只有存在性，所以正序、不截断都无所谓；客户端拿它当清单用
    就会踩「新旗子排在最后、被 `[:20]` 截掉、刚 kill 完就查不到」——2026-11-27
    bot 侧真机验出来的就是这个。
    """
    sql = ("SELECT id, ts, scope, target, actor, reason, active, resumed_at, resume_actor "
           "FROM cancels")
    where, args = [], []
    if active is True:
        where.append("active")
    elif active is False:
        where.append("NOT active")
    if target:
        where.append("target = %s")
        args.append(str(target))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT %s"
    args.append(int(limit))
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(args))
            rows = cur.fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(), "scope": r[2], "target": r[3], "actor": r[4],
         "reason": r[5], "active": bool(r[6]),
         "resumed_at": r[7].isoformat() if r[7] else None, "resume_actor": r[8]}
        for r in rows
    ]


def resume_cancel(cancel_id: int, *, actor: str, timeout: float = 3.0) -> bool:
    """撤销一条旗子。返回 False 表示它本来就不在生效（重复点、或已被别人恢复）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE cancels SET active = false, resumed_at = now(), resume_actor = %s
                 WHERE id = %s AND active
                """,
                (actor, cancel_id),
            )
            return cur.rowcount > 0


def requeue_cancelled(*, scope: str, target: str | None, since: str | None = None,
                      timeout: float = 3.0) -> int:
    """把被这条旗子停下的任务放回队列，返回放回了几个。

    只动 `status='cancelled'` 的行：`failed` 和 `done` 不该因为一次「恢复」而重跑
    —— 恢复的意思是「继续之前被我叫停的事」，不是「把失败过的重新试一遍」。

    `since` 是这条旗子的插入时间：全体 / 全项目 / 全阶段级的恢复按作用域筛，
    不加时间下界会把历史上早就被别的旗子停掉的任务一起复活（实测：一条
    `system` 级恢复把 23 条旧任务全放回了队列）。

    `task` 级按**子树**恢复：停的时候是整棵停下，恢复时只放回父任务会让它
    永远收不齐（子任务还躺在 cancelled 里）。
    """
    if scope == "task":
        where, params = "id = ANY(%s)", ([subtree_ids(int(target), timeout=timeout)],)
    else:
        where = {
            "branch": "stage = %s",
            "project": "true",
            "system": "true",
        }[scope]
        params = () if where == "true" else (target,)
    if since is not None:
        where = f"({where}) AND updated_at >= %s::timestamptz"
        params = params + (since,)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE tasks SET status = 'queued', waiting_approval = NULL, updated_at = now() "
                f"WHERE status = 'cancelled' AND {where}",
                params,
            )
            return cur.rowcount


def stop_tasks(*, scope: str, target: str | None, timeout: float = 3.0) -> int:
    """把这条旗子管得到的、**还没在跑**的任务立刻标成 cancelled，返回改了几个。

    只管 `queued` 与 `waiting_approval`：在跑的那一个 worker 手里，它会在下一次
    调用前自己看见旗子并收尾（那里才知道这个阶段已经花了多少钱）。在这里把它改成
    cancelled 会让 worker 的收尾写回一个不一致的状态。

    `task` 级按**子树**停：父任务被拆成子任务之后，只停父行会让子任务继续跑
    （#4006 现场：`{'stopped': 0}`，两个子任务里还有一个已经弹出审批卡）。
    """
    if scope == "task":
        where, params = "id = ANY(%s)", ([subtree_ids(int(target), timeout=timeout)],)
    else:
        where = {
            "branch": "stage = %s",
            "project": "true",
            "system": "true",
        }[scope]
        params = () if where == "true" else (target,)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE tasks SET status = 'cancelled', waiting_approval = NULL, updated_at = now() "
                f"WHERE status IN ('queued', 'waiting_approval') AND {where}",
                params,
            )
            return cur.rowcount


def set_human_effort(
    run_id: int,
    *,
    minutes: float | None = None,
    cost_usd: float | None = None,
    timeout: float = 3.0,
) -> bool:
    """记一次「人做同样的活花了多久 / 多少钱」，返回是否改到了行。

    规格 L385 决策 C：这两个列 D1 就建好了，`human_minutes` / `human_cost_usd` 一直
    是 NULL——因为这个系统自己不会替人干活，只有真的有人做过才能填。评测报告里
    这一列写「缺」比写 0 诚实：0 分钟会让人以为机器 2 分钱的成本可以直接和人对标。

    允许只填一个（有人只记得时间）：两个都 None 就什么都不改，返回 False——一次
    「什么也没记」的成功比一次静默的空写更难查。
    """
    if minutes is None and cost_usd is None:
        return False
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE runs SET human_minutes = COALESCE(%s, human_minutes), "
                "human_cost_usd = COALESCE(%s, human_cost_usd) WHERE id = %s",
                (minutes, cost_usd, run_id),
            )
            return cur.rowcount > 0


def last_run_id(task_id: int, timeout: float = 3.0) -> int | None:
    """任务最后一条 run 的 id——人工基线记在它上面。没有 run 时返回 None。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM runs WHERE task_id = %s ORDER BY id DESC LIMIT 1", (task_id,)
            )
            row = cur.fetchone()
    return row[0] if row else None


# ------------------------------------------------------ 日程（D11 · 第 ⑧ 页）
# 表的语义写在 db/migrations/001_schema.sql 的 `schedules` 段：表是唯一事实来源，
# APScheduler 只当 cron/时区计算器。这里只管读写，不含任何时间判断——
# 下一次触发时刻由 app/scheduler.py 算，因为那是纯函数、能被测试直接调。

def list_schedules(timeout: float = 3.0) -> list[dict]:
    """第 ⑧ 页的数据源：全部日程，最近的在前。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, name, title, brief, template, trigger, expr, timezone,
                       enabled, misfire_grace_sec, max_concurrent, created_by,
                       created_at, next_run_at, last_run_at, last_task_id, last_error
                FROM schedules ORDER BY id DESC LIMIT 100
                """
            )
            rows = cur.fetchall()
    for row in rows:
        for key in ("created_at", "next_run_at", "last_run_at"):
            if row.get(key) is not None:
                row[key] = row[key].isoformat()
    return rows


def create_schedule(
    *,
    name: str,
    title: str,
    brief: str = "",
    template: str = "default",
    trigger: str,
    expr: str,
    timezone_name: str = "Asia/Shanghai",
    enabled: bool = True,
    misfire_grace_sec: int = 300,
    max_concurrent: int = 1,
    next_run_at: datetime | None,
    created_by: str,
    timeout: float = 3.0,
) -> dict:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO schedules
                    (name, title, brief, template, trigger, expr, timezone, enabled,
                     misfire_grace_sec, max_concurrent, next_run_at, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, created_at
                """,
                (name, title, brief, template, trigger, expr, timezone_name, enabled,
                 misfire_grace_sec, max_concurrent, next_run_at, created_by),
            )
            row = cur.fetchone()
    return {"id": row["id"], "created_at": row["created_at"].isoformat()}


def update_schedule(
    schedule_id: int,
    *,
    name: str,
    title: str,
    brief: str,
    template: str,
    trigger: str,
    expr: str,
    timezone_name: str,
    enabled: bool,
    misfire_grace_sec: int,
    max_concurrent: int,
    next_run_at: datetime | None,
    timeout: float = 3.0,
) -> bool:
    """改一条日程。`updated_at` 跟着动，页面上能回答「这条什么时候被改过」。

    `name` 也在可改之列：脚本名是给人认的标签，不是主键；改名要记账本，
    调用方（API）负责补那条事件。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE schedules
                   SET name = %s, title = %s, brief = %s, template = %s, trigger = %s,
                       expr = %s, timezone = %s, enabled = %s, misfire_grace_sec = %s,
                       max_concurrent = %s, next_run_at = %s, updated_at = now()
                 WHERE id = %s
                """,
                (name, title, brief, template, trigger, expr, timezone_name, enabled,
                 misfire_grace_sec, max_concurrent, next_run_at, schedule_id),
            )
            return cur.rowcount == 1


def set_schedule_enabled(
    schedule_id: int, enabled: bool, next_run_at: datetime | None,
    *,
    error: str | None = None,
    timeout: float = 3.0,
) -> bool:
    """暂停时把 `next_run_at` 清掉、恢复时写回新值：一条关着的日程没有「下次」。

    `error` 非空表示这次切换失败（例如表达式坏了、算不出下一次），
    写进 `last_error` 让页面说得出为什么恢复不了；成功后传 None 把它清掉。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE schedules SET enabled = %s, next_run_at = %s, last_error = %s, "
                "updated_at = now() WHERE id = %s",
                (enabled, next_run_at, error, schedule_id),
            )
            return cur.rowcount == 1


def delete_schedule(schedule_id: int, timeout: float = 3.0) -> bool:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM schedules WHERE id = %s", (schedule_id,))
            return cur.rowcount == 1


def due_schedules(timeout: float = 3.0) -> list[dict]:
    """到点且启用的日程。调度线程只有一个，所以不加 `SKIP LOCKED`；
    多实例时这里会各触发一次——那一天的修法在 app/scheduler.py 注释里。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT * FROM schedules
                 WHERE enabled AND next_run_at IS NOT NULL AND next_run_at <= now()
                 ORDER BY next_run_at
                 LIMIT 20
                """
            )
            return [dict(row) for row in cur.fetchall()]


def mark_schedule(
    schedule_id: int,
    *,
    next_run_at: datetime | None,
    task_id: int | None = None,
    error: str | None = None,
    timeout: float = 3.0,
) -> None:
    """触发/跳过之后记账。`task_id is None` 表示这次没有建任务（跳过），
    那时 `last_run_at` 不动——「上次真的跑了」和「上次该跑但被跳过」不是一回事。

    两个 `%s` 都显式写成 `::bigint`：跳过时 `task_id` 是 None，而 `NULL` 在
    `CASE WHEN %s IS NULL` 里没有类型上下文，Postgres 会直接报
    `IndeterminateDatatype: could not determine data type of parameter $1`——
    这条路径只在「错过就跳过」时走到，纯函数测试和正常触发都碰不到它。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE schedules
                   SET last_run_at = CASE WHEN %s::bigint IS NULL THEN last_run_at ELSE now() END,
                       last_task_id = COALESCE(%s::bigint, last_task_id),
                       next_run_at = %s,
                       last_error = %s
                 WHERE id = %s
                """,
                (task_id, task_id, next_run_at, error, schedule_id),
            )


def running_for_schedule(schedule_id: int, timeout: float = 3.0) -> int:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM tasks WHERE schedule_id = %s AND status = 'running'",
                (schedule_id,),
            )
            return int(cur.fetchone()[0])


def schedule_counts(timeout: float = 3.0) -> dict:
    """页头那三个数：总共几条、线上几条、今天触发了几次。

    「今天」按服务器本地日期算（`now()::date`），和页面上看到的日期是同一个——
    用 UTC 的话北京时间早上 8 点前会显示成「昨天」。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*), count(*) FILTER (WHERE enabled) FROM schedules")
            total, enabled = cur.fetchone()
            cur.execute(
                "SELECT count(*) FROM events WHERE kind = 'schedule.fire' "
                "AND ts >= now()::date"
            )
            today = int(cur.fetchone()[0])
    return {"total": int(total), "enabled": int(enabled), "today": today}


def schedule_running_counts(timeout: float = 3.0) -> dict[int, int]:
    """每条日程当前正在跑几条任务，一次查完，页面按它排序。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT schedule_id, count(*) FROM tasks "
                "WHERE schedule_id IS NOT NULL AND status = 'running' "
                "GROUP BY schedule_id"
            )
            return {int(sid): int(n) for sid, n in cur.fetchall()}


def claim_scheduler_lease(holder: str, ttl_seconds: int = 60, timeout: float = 3.0) -> bool:
    """抢调度租约（多实例闸门）：拿到返回 True，别人持有返回 False。

    只有一个调用方（调度线程每轮开头），所以不做「谁抢得快」的调优——
    一条 `ON CONFLICT ... WHERE` 就够了，抢不到的那一方安静地当备用。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO scheduler_lease (id, holder, expires_at)
                VALUES (1, %s, now() + make_interval(secs => %s))
                ON CONFLICT (id) DO UPDATE
                   SET holder = EXCLUDED.holder, expires_at = EXCLUDED.expires_at
                 WHERE scheduler_lease.holder = EXCLUDED.holder
                    OR scheduler_lease.expires_at < now()
                RETURNING holder
                """,
                (holder, ttl_seconds),
            )
            return cur.fetchone() is not None


def release_scheduler_lease(holder: str, timeout: float = 3.0) -> None:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM scheduler_lease WHERE id = 1 AND holder = %s", (holder,))


def scheduler_lease_holder(timeout: float = 3.0) -> str | None:
    """现在谁在扫（过期的不算）。页面与 /health 都拿它说「谁真正在触发」。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT holder FROM scheduler_lease WHERE id = 1 AND expires_at > now()"
            )
            row = cur.fetchone()
            return row[0] if row else None

def abandon_running(reason: str) -> list[dict]:
    """把重启前仍处于 running 的任务标成 failed，并各写一条 decisions。

    为什么必须做：worker 的「在跑」是**进程内状态**，app 重启后那个进程已经不存在，
    但 tasks.status 还停在 running。不收拾的话，面板上会永远挂一个「在跑」的任务，
    预算与配额闸门也会一直把它算进去（D16 之后要加日预算闸门，这是前置条件）。

    单实例部署下这是安全的：app 容器重启后，之前那次 running 不可能还活着。
    多实例部署要先看 scheduler_lease 的思路——本函数**不做**跨实例判断。
    """
    with get_pool().connection(timeout=3.0) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "UPDATE tasks SET status = 'failed', updated_at = now() "
                "WHERE status = 'running' RETURNING id, stage"
            )
            rows = list(cur.fetchall())
            for row in rows:
                cur.execute(
                    "INSERT INTO decisions (task_id, kind, actor, reason, payload) "
                    "VALUES (%s, 'restart', 'auto', %s, %s)",
                    (row["id"], reason, Jsonb({"stage": row["stage"]})),
                )
    return [dict(r) for r in rows]# ---------------------------------------------------------------- 日预算闸门（D）
def today_spend(timeout: float = 3.0) -> float:
    """今天（按数据库本地日切）已花的钱，runs.cost_usd 求和。

    为什么不用 LiteLLM 的账本：那个账本是「团队周期预算」，按 budget_duration
    滚动、可能跨天；日闸门要的是「今天花了多少」，只有自己的 runs 能回答。
    两者互不替代——网关管单次请求，这里管一天的总量。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT coalesce(sum(cost_usd), 0) FROM runs "
                "WHERE started_at >= date_trunc('day', now())"
            )
            return float(cur.fetchone()[0])

def submissions_today(competition: str, *, timeout: float = 3.0) -> int:
    """今天已经真交了几次（`ok` 与 `failed` 都算）。

    `dry_run` 不算：它没碰平台，不该吃掉当天的额度。失败的也照算，
    因为「多试几次总有一次成」正是配额要挡的那种花法。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM submissions WHERE competition = %s "
                "AND ts >= date_trunc('day', now()) AND status IN ('ok', 'failed')",
                (competition,),
            )
            return int(cur.fetchone()[0])


def record_submission(
    task_id: int,
    *,
    competition: str,
    file: str,
    sha256: str,
    rows: int,
    status: str,
    actor: str,
    message: str | None = None,
    lb_score: float | None = None,
    ref: int | None = None,
    reason: str = "",
    timeout: float = 3.0,
) -> int:
    """记一次提交。返回新行 id。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions
                    (task_id, competition, file, sha256, rows, status, message, lb_score, ref, actor, reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (task_id, competition, file, sha256, rows, status, message, lb_score, ref, actor, reason),
            )
            return int(cur.fetchone()[0])


def list_submissions(task_id: int, limit: int = 10, *, timeout: float = 3.0) -> list[dict]:
    """某任务的提交记录，新的在上。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT id, ts, task_id, competition, status, rows, sha256, lb_score, ref, message, actor "
                "FROM submissions WHERE task_id = %s ORDER BY id DESC LIMIT %s",
                (task_id, limit),
            )
            return [{**r, "lb_score": None if r["lb_score"] is None else float(r["lb_score"])}
                    for r in cur.fetchall()]


def set_submission_scores(scores: dict[int, float], *, timeout: float = 3.0) -> int:
    """按平台提交号回填 `lb_score`，返回真正被改的行数。

    为什么要按 ref 对而不是按任务：一个任务可能交过多次，榜单上每条都有自己的分数；
    「最近一次交的那份」不一定是「榜单上最高那份」。回填只认平台给的号。
    """
    if not scores:
        return 0
    refs = list(scores.keys())
    values = list(scores.values())
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE submissions AS s SET lb_score = v.score "
                "FROM unnest(%s::bigint[], %s::double precision[]) AS v(ref, score) "
                "WHERE s.ref = v.ref AND (s.lb_score IS NULL OR s.lb_score <> v.score)",
                (refs, values),
            )
            return int(cur.rowcount or 0)


def gates_passed(task_id: int, gates: tuple[str, ...], *, timeout: float = 3.0) -> set[str]:
    """这些门禁里，哪些最近一次的结果是 pass。

    看「最近一次」而不是「曾经通过过」：一轮修复之后门禁可能又失败，
    用历史最好成绩做提交前置条件等于让旧证据替新结果背书。
    """
    if not gates:
        return set()
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (gate) gate, result
                  FROM gate_runs
                 WHERE task_id = %s AND gate = ANY(%s)
                 ORDER BY gate, id DESC
                """,
                (task_id, list(gates)),
            )
            return {row[0] for row in cur.fetchall() if row[1] == "pass"}


# ---- 讨论区（D1） ---------------------------------------------------------
# 只有两个写入口：`append_turn`（追加一轮对话）与 `update_discussion`（改草稿/记账）。
# 任务行不在这里建——`accept_discussion` 只记「哪条讨论生成了哪个任务」，
# 真建任务仍走 `create_task`，否则「谁能建任务」会散成两处。

DISCUSSION_DRAFT_FIELDS = ("title", "brief", "template", "priority", "budget_usd", "acceptance")


def create_discussion(
    kind: str,
    *,
    actor: str = "",
    tier: str = "code-cheap",
    task_id: int | None = None,
    timeout: float = 3.0,
) -> dict:
    """开一个新讨论：`kind='intake'` 不挂任务，`kind='task'` 必须挂。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO discussions (kind, task_id, tier, actor)
                VALUES (%s, %s, %s, %s)
                RETURNING id, created_at
                """,
                (kind, task_id, tier, actor),
            )
            return cur.fetchone()


def get_discussion(discussion_id: int, *, timeout: float = 3.0) -> dict | None:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, kind, task_id, tier, actor, transcript, title, brief,
                       template, priority, budget_usd::float8 AS budget_usd,
                       acceptance, turns, cost_usd::float8 AS cost_usd,
                       accepted_at, created_task_id, created_at, updated_at
                  FROM discussions WHERE id = %s
                """,
                (discussion_id,),
            )
            return cur.fetchone()


def list_discussions(task_id: int, *, limit: int = 20, timeout: float = 3.0) -> list[dict]:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, kind, task_id, tier, turns, cost_usd::float8 AS cost_usd,
                       title, template, accepted_at, created_task_id, created_at, updated_at
                  FROM discussions
                 WHERE task_id = %s
                 ORDER BY id DESC LIMIT %s
                """,
                (task_id, max(1, int(limit))),
            )
            return list(cur.fetchall())


def append_turn(discussion_id: int, role: str, content: str, *, timeout: float = 3.0) -> int:
    """追加一轮对话，返回新的轮次计数。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE discussions
                   SET transcript = transcript || jsonb_build_array(
                           jsonb_build_object('role', %s::text, 'content', %s::text, 'at', now())),
                       turns = turns + 1,
                       updated_at = now()
                 WHERE id = %s
                 RETURNING turns
                """,
                (role, content, discussion_id),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def update_discussion(
    discussion_id: int,
    *,
    draft: dict | None = None,
    cost_usd: float | None = None,
    timeout: float = 3.0,
) -> dict | None:
    """改草稿 / 累加花费。草稿只认 `DISCUSSION_DRAFT_FIELDS` 里的键。"""
    sets: list[str] = ["updated_at = now()"]
    params: list[object] = []
    if draft:
        for key in DISCUSSION_DRAFT_FIELDS:
            if key not in draft:
                continue
            sets.append(f"{key} = %s")
            params.append(draft[key])
    if cost_usd is not None:
        sets.append("cost_usd = cost_usd + %s")
        params.append(float(cost_usd))
    if len(sets) == 1:
        return None
    params.append(discussion_id)
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"UPDATE discussions SET {', '.join(sets)} WHERE id = %s "
                "RETURNING id, turns, accepted_at",
                params,
            )
            return cur.fetchone()


def accept_discussion(discussion_id: int, *, task_id: int, timeout: float = 3.0) -> bool:
    """标成「已采纳」并记下生成的任务；重复采纳返回 False。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE discussions
                   SET accepted_at = now(), created_task_id = %s, updated_at = now()
                 WHERE id = %s AND accepted_at IS NULL
                 RETURNING id
                """,
                (task_id, discussion_id),
            )
            return cur.fetchone() is not None


def prune_discussions(days: int = 7, *, timeout: float = 5.0) -> int:
    """删掉「最后更新早于 N 天」的讨论，返回删了几行。

    按 `updated_at` 而不是 `created_at`：谈了三天的讨论仍该留着，
    而挂在旧任务上的对话七天后确实没人再翻。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM discussions WHERE updated_at < now() - make_interval(days => %s::int)",
                (max(1, int(days)),),
            )
            return cur.rowcount or 0


def get_setting(key: str, *, timeout: float = 3.0) -> dict | None:
    """运行时开关的一行；没有返回 None（调用方自己退回 env）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT key, value, updated_at, updated_by FROM settings WHERE key = %s",
                (key,),
            )
            return cur.fetchone()


def list_settings(*, timeout: float = 3.0) -> list[dict]:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT key, value, updated_at, updated_by FROM settings ORDER BY key")
            return list(cur.fetchall())


def set_setting(key: str, value: str, *, actor: str, timeout: float = 3.0) -> dict:
    """写一个开关并返回写入后的行。actor 必填：面板上谁点的，账本里要能回答。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "INSERT INTO settings (key, value, updated_at, updated_by) "
                "VALUES (%s, %s, now(), %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
                "updated_at = now(), updated_by = EXCLUDED.updated_by "
                "RETURNING key, value, updated_at, updated_by",
                (key, value, actor),
            )
            row = cur.fetchone()
        conn.commit()
        return row

# ---------------------------------------------------------------------------
# 升级信号（007_signals.sql）
#
# 为什么这几个函数放在 db.py：它们是「取数/写一行」，不是判据。哪类信号进哪一层
# 是 `config/escalation.yaml` 的事，别混进来。
# ---------------------------------------------------------------------------

def add_signal(
    *,
    kind: str,
    source: str = "monitor",
    severity: str = "warn",
    task_id: int | None = None,
    stage: str | None = None,
    dedup_key: str | None = None,
    payload: dict | None = None,
    timeout: float = 3.0,
) -> int | None:
    """写一条升级信号；同一 dedup_key 同一分钟只留一条，重复时返回 None。

    去重是**表上的唯一索引**在做（`signals_dedup_idx`），这里只负责 `ON CONFLICT
    DO NOTHING`：巡检每分钟都看到同一个停滞任务，不去重就会把升级链刷成噪音。
    """
    key = dedup_key or f"{source}:{kind}:{task_id or 0}:{stage or '-'}"
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO signals (task_id, stage, source, kind, severity, dedup_key, payload)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                (task_id, stage, source, kind, severity, key,
                 json.dumps(_text(payload) or {}, ensure_ascii=False)),
            )
            row = cur.fetchone()
            return int(row[0]) if row else None


def open_signals(limit: int = 20, timeout: float = 3.0) -> list[dict]:
    """还没人处理的信号，老的在前（先来的问题先解决）。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, ts, task_id, stage, source, kind, severity, payload
                FROM signals
                WHERE handled_at IS NULL
                  -- 没有任务号的信号不是「某个任务卡住了」，是测试/探针留下的记录。
                  -- 把它们放进升级链，L0 会对着空任务号狂调 requeue（2026-11-10 实测
                  -- 冒烟跑一遍就留下七条 note='smoke' 的 verify.failed）。
                  AND task_id IS NOT NULL
                ORDER BY ts
                LIMIT %s
                """,
                (max(1, min(int(limit), 200)),),
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(), "task_id": r[2], "stage": r[3],
         "source": r[4], "kind": r[5], "severity": r[6], "payload": r[7]}
        for r in rows
    ]


def mark_signal(signal_id: int, *, layer: str | None = None, action: str | None = None,
                note: str = "", timeout: float = 3.0) -> bool:
    """标记一条信号已被处理。写 `handled_at` 是它退出队列的唯一方式。"""
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE signals
                SET layer = %s, action = %s, note = %s, handled_at = now()
                WHERE id = %s AND handled_at IS NULL
                """,
                (layer, action, note[:500], signal_id),
            )
            return cur.rowcount > 0


def record_attempt(kind: str, *, task_id: int | None, stage: str | None = None,
                   note: str = "", timeout: float = 3.0) -> int | None:
    """记一次「试过了」，但不产生待处理信号。

    升级链用 `signal_attempts()` 数 `handled_at IS NOT NULL` 的行来决定
    「同一种毛病还能不能再自动重试」；所以这里直接写一行**已完成**的记录：
    它不进未处理队列（扫描不会对它动作），只是把计数 +1。

    验收的修复回合就是这种动作——模型已经拿着证据又试了一次，代价已经付了，
    只是这次尝试没走到 `escalate.emit`。不把它计入 attempts，系统就会在同一
    阶段上多花一整轮才承认「这不是手误」。
    """
    if not task_id:
        return None
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                -- layer 留 NULL：它表示「这是一次尝试、没有走到任何一层」。
                -- 写 0 会读成「L0 处理过」，和真正的 L0 重试混在一起；NULL 在
                -- `select ... where layer is null` 里自解释。
                INSERT INTO signals (task_id, stage, source, kind, severity, dedup_key,
                                     payload, layer, action, note, handled_at)
                VALUES (%s, %s, 'escalate', %s, 'info', %s, '{}'::jsonb, NULL, %s, %s, now())
                RETURNING id
                """,
                (task_id, stage, kind, f"attempt:{kind}:{task_id}:{uuid4().hex[:8]}",
                 "attempt", note[:200]),
            )
            row = cur.fetchone()
            return int(row[0]) if row else None


def signal_attempts(*, kind: str, task_id: int | None, timeout: float = 3.0) -> int:
    """同一任务同一种信号已经被自动处理过几次——升级链用它决定「还能不能再试」。"""
    if not task_id:
        return 0
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM signals WHERE task_id = %s AND kind = %s AND handled_at IS NOT NULL",
                (task_id, kind),
            )
            return int(cur.fetchone()[0])


def requeue_failed(task_id: int, timeout: float = 3.0) -> bool:
    """把 failed 的任务原样放回队列（升级链的 `retry`）。

    只动 `failed`：`cancelled` 是人的决定（`requeue_cancelled` 管那条路），
    `done` 不该因为一次升级重跑。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE tasks SET status = 'queued', waiting_approval = NULL WHERE id = %s AND status = 'failed'",
                (task_id,),
            )
            return cur.rowcount > 0


def rework_stage(task_id: int, stage: str | None, timeout: float = 3.0) -> bool:
    """把 failed 的任务放回队列，**保留阶段**（升级链的 `rework`）。

    与 `requeue_failed`（`retry`）的区别只在语义：retry 是「原样再试」，
    rework 是「带上上一轮失败的证据，在同一阶段换一次做法」。实现上都要把任务
    放回队列，但 rework 要求调用方先写好 `notes/rework-<stage>.md`——那一页
    就是「换做法」的全部内容，不写它，rework 退化成 retry。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks SET status = 'queued', stage = COALESCE(%s, stage),
                                 waiting_approval = NULL
                WHERE id = %s AND status = 'failed'
                """,
                (stage, task_id),
            )
            return cur.rowcount > 0


def grant_budget(task_id: int, ratio: float, timeout: float = 3.0) -> float | None:
    """给任务加预算（升级链的 `grant`）。返回新预算；没加成返回 None。

    `ratio` 由调用方按层配置决定，这里只做乘法——上限由 `config/escalation.yaml`
    的 `max_grant_ratio` 保证，不在这里再编一个上限（两个上限早晚对不上）。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks SET budget_usd = round((budget_usd * (1 + %s))::numeric, 4)
                WHERE id = %s AND status IN ('failed', 'queued', 'running')
                RETURNING budget_usd
                """,
                (float(ratio), task_id),
            )
            row = cur.fetchone()
            return float(row[0]) if row else None

def ask_human(task_id: int, reason: str, timeout: float = 3.0) -> bool:
    """升级链 L3：把任务停在「等人看」的地方（`waiting_approval`）。

    为什么不是一个新状态：`waiting_approval` 已经是面板、推送、审批 API 都认的那个
    「等你决定」——再造一个并列状态，页面和 bot 都得跟着改两处，而升级链的 L3 本来
    就是「人来做原来那个人做的事」。

    只动还没结束的任务：`done`/`cancelled` 是终态，把终态改回待审批等于凭空复活。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                SET status = 'waiting_approval',
                    waiting_approval = %s,
                    updated_at = now()
                WHERE id = %s AND status NOT IN ('done', 'cancelled')
                """,
                (reason[:300], task_id),
            )
            return cur.rowcount > 0
def replan(task_id: int, timeout: float = 3.0) -> dict | None:
    """升级链 L2：把一棵任务树退回「重新规划」。

    为什么是退到根、而不是就地清 plan：规划是**父任务**的一次性决定（`plan` 存在父行上），
    子任务是它的产物。只清子任务或只清父任务都会留下「计划是新的、子任务是旧的」这种
    半截状态——那种状态下 `dispatch.settle` 会立刻把父任务收口成 done/failed。

    做的三件事（顺序不能换）：
    1. 把还没结束的子任务标 `cancelled`（它们执行的是旧计划）；
    2. 清掉根任务的 `plan` / `stage_scope`，`status` 回 `queued` —— 这样 `planner.should_plan`
       才会再次为真；
    3. 不清 `spent_usd` / `budget_usd`：钱已经花掉、预算也是人给的，重规划不该顺手改账。

    返回 `{root, cancelled}`；根任务已结束或不存在时返回 None。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, parent_id, status FROM tasks WHERE id = %s", (task_id,))
            row = cur.fetchone()
            if not row:
                return None
            root = row[1] or row[0]
            cur.execute("SELECT status FROM tasks WHERE id = %s", (root,))
            root_row = cur.fetchone()
            if not root_row or root_row[0] in ("done", "cancelled"):
                return None
            cur.execute(
                """
                UPDATE tasks
                SET status = 'cancelled', waiting_approval = NULL, updated_at = now()
                WHERE parent_id = %s AND status NOT IN ('done', 'cancelled')
                """,
                (root,),
            )
            cancelled = cur.rowcount
            cur.execute(
                """
                UPDATE tasks
                SET plan = NULL, stage_scope = NULL, status = 'queued',
                    waiting_approval = NULL, updated_at = now()
                WHERE id = %s AND status NOT IN ('done', 'cancelled')
                """,
                (root,),
            )
            if cur.rowcount == 0:
                return None
            return {"root": root, "cancelled": cancelled}


def recent_signals(limit: int = 20, timeout: float = 3.0) -> list[dict]:
    """最近的信号（含已处理），新的在前——给监控页看「升级链到底做了什么」。

    `open_signals` 是给升级链自己消费的（只捞未处理、无任务号的不要），
    这里相反：页面要看的是历史，包括那些已经处理过的和只记了一笔 attempt 的。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, ts, task_id, stage, kind, severity, layer, action, note, handled_at
                FROM signals
                ORDER BY id DESC
                LIMIT %s
                """,
                (max(1, min(int(limit), 200)),),
            )
            rows = cur.fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(), "task_id": r[2], "stage": r[3], "kind": r[4],
         "severity": r[5], "layer": r[6], "action": r[7], "note": r[8],
         "handled": r[9].isoformat() if r[9] else None}
        for r in rows
    ]


def prune_signals(keep_days: int = 30, keep_rows: int = 5000, timeout: float = 5.0) -> int:
    """删掉已处理的旧信号：超过 `keep_days` 天，或者超出最近 `keep_rows` 条。

    两条规则是「或」不是「与」——它们是两个独立的保留目的：
    时间管「别留两年前的现场」，行数管「别让高频告警把库撑爆」。
    若写成「与」，小系统里的旧行永远删不掉（行数没超上限），保留策略等于没做。
    未处理的行一条都不动：那是升级链的待办，删掉等于把事私了。
    """
    days = max(1, min(int(keep_days), 3650))
    rows = max(100, min(int(keep_rows), 100000))
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM signals
                WHERE handled_at IS NOT NULL
                  AND (
                        ts < now() - make_interval(days => %s)
                     OR id < (SELECT COALESCE(MIN(id), 0) FROM (
                            SELECT id FROM signals
                            WHERE handled_at IS NOT NULL
                            ORDER BY id DESC LIMIT %s
                        ) keep)
                  )
                """,
                (days, rows),
            )
            return cur.rowcount


class TaskCreateError(Exception):
    """建任务被拒。`code` 是契约里固定的那四个之一（见 docs/v1-tasks-contract.md）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def create_task_with_event(
    *,
    title: str,
    brief: str = "",
    template: str = "default",
    budget_usd: float = 0.0,
    created_by: str = "",
    daily_limit: int | None = None,
    queue_max: int | None = None,
    budget_cap: float | None = None,
    event_kind: str = "task.created",
    dedupe_minutes: float = 30.0,
    timeout: float = 5.0,
) -> dict:
    """建任务 + 写事件，**一个事务**。额度与队列长度也在同一个事务里算。

    为什么要一次拿同一个连接：`create_task` 与 `add_event` 各自 `get_pool().connection()`，
    串起来就是两次提交——中间崩一次就出现「有任务没事件」或「有事件没任务」，而额度
    判断建在计数之上，两次提交之间还能被别的请求插进来。三个毛病都只有同一个事务能治。

    拒绝用 `TaskCreateError`（带契约里的 code），不返回 None：
    `429 daily_limit` / `429 queue_full` / `400 budget_cap`。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            # 计数 + 插入之间的竞态：READ COMMITTED 下两个并发请求都能读到「没超」。
            # 队列上限是全局量 → 固定 key；日额度是每人一个数 → 按 created_by 分 key。
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended('wat:queue', 0))")
            if created_by:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"wat:create:{created_by}",),
                )
            # 幂等：同一个人、同一个标题、窗口内**还活着**的任务 → 返回既有那条（契约 §3）。
            # 排除终态：取消/失败/完成后，用户想在窗口内用同一个标题重来，不能被旧行挡住。
            if dedupe_minutes and created_by:
                cur.execute(
                    """
                    SELECT id, title, stage, status, created_by, budget_usd
                      FROM tasks
                     WHERE created_by = %s
                       AND lower(btrim(title)) = lower(btrim(%s))
                       AND created_at > now() - make_interval(secs => %s)
                       AND status NOT IN ('cancelled', 'failed', 'done')
                     ORDER BY id DESC
                     LIMIT 1
                    """,
                    (created_by, title, float(dedupe_minutes) * 60.0),
                )
                hit = cur.fetchone()
                if hit:
                    # 契约要求回「原事件 id」：取该任务最早的 task.created，
                    # 调用方可以拿它当 /v1/events?since_id= 的起点。
                    cur.execute(
                        "SELECT id FROM events WHERE task_id = %s AND kind = 'task.created'"
                        " ORDER BY id ASC LIMIT 1",
                        (hit[0],),
                    )
                    ev = cur.fetchone()
                    return {
                        "deduped": True,
                        "event_id": ev[0] if ev else None,
                        "task": {
                            "id": hit[0],
                            "title": hit[1],
                            "stage": hit[2],
                            "status": hit[3],
                            # 命中行的真实预算，不是本次请求的值
                            "budget_usd": float(hit[5] or 0.0),
                            "created_by": hit[4],
                        },
                    }
            if daily_limit is not None and created_by:
                cur.execute(
                    "SELECT count(*) FROM tasks WHERE created_by = %s"
                    " AND created_at > now() - interval '24 hours'",
                    (created_by,),
                )
                if cur.fetchone()[0] >= int(daily_limit):
                    raise TaskCreateError("daily_limit", f"{created_by} 24 小时内建的任务已达上限 {daily_limit}")
            if queue_max is not None:
                cur.execute("SELECT count(*) FROM tasks WHERE status = 'queued'")
                if cur.fetchone()[0] >= int(queue_max):
                    raise TaskCreateError("queue_full", f"队列里已有 {queue_max} 个待跑任务")
            if budget_cap is not None and float(budget_usd) > float(budget_cap):
                raise TaskCreateError(
                    "budget_cap", f"预算 {budget_usd} 超过单任务上限 {budget_cap}"
                )
            cur.execute(
                """
                INSERT INTO tasks (title, brief, template, status, budget_usd, created_by)
                VALUES (%s, %s, %s, 'queued', %s, %s)
                RETURNING id, stage
                """,
                (title, brief, template, budget_usd, created_by),
            )
            task_id, stage = cur.fetchone()
            event_id = None
            cur.execute(
                "INSERT INTO events (task_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
                (task_id, event_kind, Jsonb({"title": title, "template": template, "created_by": created_by})),
            )
            event_id = cur.fetchone()[0]
    return {
        "deduped": False,
        "event_id": event_id,
        "task": {
            "id": task_id,
            "title": title,
            "stage": stage,
            "status": "queued",
            "budget_usd": float(budget_usd),
            "created_by": created_by,
        },
    }