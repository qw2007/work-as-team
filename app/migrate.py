"""数据库迁移：`db/migrations/*.sql` 按文件名排序执行，已执行的记在 `schema_version`。

为什么要有它（2026-10-28 升级演练实测）：schema 原来只挂在
`/docker-entrypoint-initdb.d` 上，那个目录**只在数据卷为空时**执行一次。升级到
带新表的版本时没人记得手动 `psql -f db/init/001_schema.sql`，第一次碰到新表的
请求就是 500（演练里 `relation "submissions" does not exist`）。

现在的分工：
  - `db/init/001_schema.sql` 只建 `schema_version` 台账；
  - `db/migrations/00N_*.sql` 是全部变更，语句必须幂等（`IF NOT EXISTS`）；
  - app 每次启动先对账，缺哪份跑哪份，跑完写台账。

一条硬约束：**迁移只在 app 启动时跑**，不做后台热跑——两个实例同时启会抢，
而单实例是这套系统的既定前提（参见 work-as-team-plan-design/docs/archive/upgrade-rehearsal.md）。
"""
from __future__ import annotations

import logging
from pathlib import Path

import psycopg

from .config import get_settings

log = logging.getLogger("wat.migrate")

ROOT = Path(__file__).resolve().parent.parent

LEDGER = (
    "CREATE TABLE IF NOT EXISTS schema_version ("
    " version TEXT PRIMARY KEY,"
    " applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


def directory() -> Path:
    return ROOT / "db" / "migrations"


def files() -> list[Path]:
    return sorted(p for p in directory().glob("*.sql") if p.is_file())


def run(dsn: str | None = None) -> list[str]:
    """把没跑过的迁移跑一遍，返回这次执行的文件名（按执行顺序）。"""
    target = dsn or get_settings().database_url
    applied: list[str] = []
    with psycopg.connect(target, autocommit=False) as conn:
        conn.execute(LEDGER)
        have = {row[0] for row in conn.execute("SELECT version FROM schema_version")}
        for path in files():
            if path.name in have:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_version (version) VALUES (%s) ON CONFLICT DO NOTHING",
                (path.name,),
            )
            applied.append(path.name)
        conn.commit()
    if applied:
        log.info("迁移：执行了 %d 份 %s", len(applied), applied)
    return applied


def status(dsn: str | None = None) -> dict:
    """给 /health 用：已执行几份、最新一份是什么、还有几份没跑。"""
    target = dsn or get_settings().database_url
    with psycopg.connect(target) as conn:
        conn.execute(LEDGER)
        conn.commit()
        rows = [r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY version")]
    names = [p.name for p in files()]
    return {
        "applied": len(rows),
        "total": len(names),
        "latest": rows[-1] if rows else None,
        "pending": [n for n in names if n not in rows],
    }
