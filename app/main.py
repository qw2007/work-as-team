"""D1 的应用入口：一个 `/health`。

它存在的意义不是「有个健康检查」，而是让 D1 的四件事同时可证：
  · 容器起来了、依赖装对了、uvicorn 在跑；
  · PostgreSQL 连得上、建表脚本真的执行过；
  · Redis 活着；
  · LiteLLM 网关活着（它自己也连着同一个 PostgreSQL）；
外加两条不需要外部依赖的自证：模板层能加载、四个档位没被改坏。

**永远返回 200**，降级信息在 body 里。理由：容器健康检查要区分「进程死了」
和「依赖暂时不可用」。如果 Redis 重启十秒就把 app 标成 unhealthy，
`restart: unless-stopped` 会跟着把 app 也重启一遍，故障反而被放大。
"""

from __future__ import annotations

import urllib.request
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import redis
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import contract, db, registry, templates
from .config import get_settings

# 控制台的页面文件。app/ 的兄弟目录，容器里就是 /srv/web。
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
web = Jinja2Templates(directory=str(WEB_DIR))


def _probe(fn) -> dict:
    """把任何异常收敛成一条组件记录——探针本身不允许抛。"""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def _postgres() -> dict:
    settings = get_settings()
    ok, detail = db.ping()
    if not ok:
        return {"ok": False, "detail": detail, "dsn": settings.database_url_safe}
    present = db.tables()
    missing = [name for name in db.TABLES if name not in present]
    return {
        "ok": not missing,
        "detail": "ok" if not missing else f"缺表 {missing}",
        "dsn": settings.database_url_safe,
        "tables": present,
        "missing": missing,
    }


def _redis() -> dict:
    settings = get_settings()
    client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
    client.ping()
    info = client.info("memory")
    return {
        "ok": True,
        "detail": "ok",
        "used_memory_human": info.get("used_memory_human"),
        "maxmemory_human": info.get("maxmemory_human"),
    }


def _litellm() -> dict:
    settings = get_settings()
    url = settings.litellm_base_url.rstrip("/") + "/health/liveliness"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {settings.litellm_master_key}"})
    with urllib.request.urlopen(request, timeout=5) as response:
        body = response.read(200).decode("utf-8", "replace")
    return {"ok": True, "detail": body.strip() or "ok", "url": url}


def _templates() -> dict:
    names = templates.list_templates()
    return {"ok": bool(names), "detail": f"{len(names)} 个模板", "names": names}


def _tiers() -> dict:
    return {"ok": len(contract.TIERS) == 4, "detail": "ok", "tiers": list(contract.TIERS)}


def _version() -> dict:
    return {"ok": True, "detail": get_settings().version}


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    db.close_pool()


app = FastAPI(title="Work as Team", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    components = {
        "postgres": _probe(_postgres),
        "redis": _probe(_redis),
        "litellm": _probe(_litellm),
        "templates": _probe(_templates),
        "tiers": _probe(_tiers),
    }
    degraded = [name for name, value in components.items() if not value.get("ok")]
    return {
        "status": "ok" if not degraded else "degraded",
        "degraded": degraded,
        "version": _probe(_version)["detail"],
        "components": components,
    }


@app.get("/", response_class=HTMLResponse)
def wall(request: Request):
    """总览页：活体流程图（§9 控制台第 ① 页）。

    服务端只给一个空壳和一个版本号；层、盒子、边由 `/api/registry` 给，
    状态灯每 2 秒从 `/api/activity` 拉。这样「图」和「灯」是两份东西：
    图是静态事实（改 registry.py 才变），灯是运行期事实（有事件就亮）。
    """
    return web.TemplateResponse(request, "index.html", {"version": get_settings().version})


@app.get("/api/registry")
def api_registry() -> dict:
    """流程图的结构。前端只在加载时取一次，所以它大一点没关系。"""
    return {
        "layers": registry.LAYERS,
        "stages": {str(k): v for k, v in registry.STAGE_NAMES.items()},
        "boxes": [asdict(box) for box in registry.BOXES],
        "edges": [asdict(edge) for edge in registry.EDGES],
        "summary": registry.summary(),
    }


@app.get("/api/activity")
def api_activity() -> dict:
    """运行期状态，**只有状态没有结构**，所以它一直很小、可以每 2 秒拉。

    灯的规则只有一条：最近 24 小时有事件 = 亮，其中出现过 `kind='error'` = 红。
    D2 时 events 表是空的，于是整面墙都是灰的——那不是 bug，是「一个盒子都还
    没通电」的诚实显示。D4 之后有第一个盒子写事件，它自己就绿了。
    """
    try:
        boxes = db.activity()
        decisions = db.recent_decisions()
        ok, detail = True, "ok"
    except Exception as exc:  # noqa: BLE001 —— 数据库挂了也要让墙活着，只是全灰
        boxes, decisions = {}, []
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    return {
        "ok": ok,
        "detail": detail,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "boxes": boxes,
        "recent_decisions": decisions,
    }
