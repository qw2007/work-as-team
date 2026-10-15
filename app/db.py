"""PostgreSQL 访问。

D1 只需要两件事：证明连得上（`ping`）和证明表建好了（`tables`）。
D2 加了两个读：卡片墙的 `activity` 和最近决策。
D3 加了队列的写读：`create_task` / `recent_tasks` / `queue_depth`。

再多的封装（ORM、迁移框架、仓储层）都要等真正需要它的那天——现在没有第二个
调用方，写出来就是给未来的自己出谜题。
"""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from .config import get_settings

# 建表脚本 db/init/001_schema.sql 的产物。健康检查按这个名字表核对，
# 而不是「有几张表」——LiteLLM 用的是同一个 database，它会加自己的表。
TABLES = ("tasks", "runs", "events", "spans", "decisions")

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
    title: str, template: str = "default", stage: str = "1", timeout: float = 3.0
) -> dict:
    """建一个任务。D3 的「发 hello 任务」按钮就是它。

    只写一行，不做任何调度：`status='queued'` 就是「等 worker 来拿」。
    D4 的 worker 用 `SELECT ... FOR UPDATE SKIP LOCKED` 捞它（§13 缝 6 的
    多实例能力就是从这一行开始成立的）。

    按钮先于 worker 存在是刻意的：先有队列契约，再有消费者。反过来的话，
    worker 会长成一个「既能跑又负责定义任务长什么样」的东西。
    """
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tasks (title, template, stage, status)
                VALUES (%s, %s, %s, 'queued')
                RETURNING id, created_at
                """,
                (title, template, stage),
            )
            row = cur.fetchone()
    return {
        "id": row[0],
        "title": title,
        "template": template,
        "stage": stage,
        "status": "queued",
        "created_at": row[1].isoformat(),
    }


def recent_tasks(limit: int = 10, timeout: float = 3.0) -> list[dict]:
    with get_pool().connection(timeout=timeout) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, template, stage, status, created_at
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
                    "created_at": row[5].isoformat(),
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
