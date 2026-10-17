"""控制台的服务端。一条曲线：D1 只有 `/health`，D2 加上第 ① 页（活体流程图），
D3 加上第 ⑤ 页（配置：档位 ＋ Key ＋ 模板 ＋ 预算 ＋ 门禁集）和「发 hello 任务」，
D4 加上第 ② 页（任务详情）与**跑任务的 worker**。后面每加一页，都只是在这个文件里多几行。

worker 和 API 同进程：§5 的内存预算把自研 app 算成 500 MB **一个**进程
（API ＋ worker ＋ APScheduler）。要开第二个 worker 不需要改这里——
`db.claim_task()` 用的是 `FOR UPDATE SKIP LOCKED`。

`/health` 的定位不变：它存在的意义不是「有个健康检查」，而是让 D1 的四件事
同时可证：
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
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import contract, db, gateway, registry, templates
from .config import get_settings
from .worker import worker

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


def _worker() -> dict:
    """worker 的存活与进度。

    它进 `/health` 而不是只进日志：worker 线程静默死掉时，API 照常应答、
    页面照常打开，只有队列不再前进——那是这个系统里最难被发现的故障。
    """
    stats = worker.stats()
    return {"ok": bool(stats["alive"]), "detail": f"已跑 {stats['stages_run']} 个阶段", **stats}


@asynccontextmanager
async def lifespan(_: FastAPI):
    worker.start()
    yield
    worker.stop()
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
        "worker": _probe(_worker),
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

    任务队列也挂在这条轮询上，而不是另开一个接口：它们都是「每 2 秒要看一眼」
    的运行期事实，分两个请求只会让页面在两次响应之间自相矛盾。
    """
    try:
        boxes = db.activity()
        decisions = db.recent_decisions()
        tasks = db.recent_tasks(limit=10)
        queue = db.queue_depth()
        ok, detail = True, "ok"
    except Exception as exc:  # noqa: BLE001 —— 数据库挂了也要让墙活着，只是全灰
        boxes, decisions, tasks, queue = {}, [], [], {}
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    return {
        "ok": ok,
        "detail": detail,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "boxes": boxes,
        "recent_decisions": decisions,
        "tasks": tasks,
        "queue": queue,
        "worker": worker.stats(),
    }


# --------------------------------------------------------------- 第 ⑤ 页：配置


class KeyIn(BaseModel):
    """Key 输入的请求体。字段名故意叫 `name`/`value`——环境变量名和它的值，
    而不是 `provider`/`api_key`：页面还不知道你用的是哪家厂商，它只知道
    litellm.yaml 里引用了哪个变量名。
    """

    name: str = Field(..., description="环境变量名，例如 DEEPSEEK_API_KEY")
    value: str = Field(..., description="Key 全文；只写不读，回显一律掩码")


class TaskIn(BaseModel):
    title: str = "hello"
    template: str = "default"


def _template_rows() -> list[dict]:
    """把每个模板读成页面要的形状。

    模板加载失败**不抛**：配置页正是最该看见「这个模板坏了」的地方，
    为此整页 500 就把坏消息换成了没消息。
    """
    rows: list[dict] = []
    for name in templates.list_templates():
        try:
            doc = templates.load_template(name)
        except Exception as exc:  # noqa: BLE001
            rows.append(
                {"id": name, "name": name, "error": f"{type(exc).__name__}: {exc}"}
            )
            continue
        rows.append(
            {
                "id": doc["id"],
                "name": doc.get("name"),
                "description": doc.get("description"),
                "budget_usd": (doc.get("budget") or {}).get("usd"),
                "stages": [
                    {
                        "id": stage["id"],
                        "name": stage.get("name"),
                        "tier": stage.get("tier"),
                        "gates": stage.get("gates") or [],
                        "budget_usd": (stage.get("loop") or {}).get("budget_usd"),
                        "max_iter": (stage.get("loop") or {}).get("max_iter"),
                    }
                    for stage in doc.get("stages") or []
                ],
                "error": None,
            }
        )
    return rows


@app.get("/config", response_class=HTMLResponse)
def config_page(request: Request):
    """第 ⑤ 页：档位 ＋ Key ＋ 模板 ＋ 预算 ＋ 门禁集。

    和总览页一样，服务端只给空壳，数据走 `/api/config`。
    """
    return web.TemplateResponse(request, "config.html", {"version": get_settings().version})


@app.get("/api/config")
def api_config() -> dict:
    """配置页的全部数据。

    档位这一块是三份数据对出来的结果（gateway.tier_bindings）：**页面上
    不改「档位 → 模型」**——那个映射必须和网关读的是同一个文件，从网页改它
    等于往一个带注释的 yaml 里塞第二个写入者。改它是改 `config/litellm.yaml`
    再重启网关，页面把这件事连命令一起说清楚。页面负责的是 Key：那是唯一
    一件「必须由人来填、且不该进 git」的东西。
    """
    purposes = gateway.tier_purposes()
    fallbacks = gateway.fallbacks()
    tiers = []
    for row in gateway.tier_bindings():
        merged = dict(row)
        merged["purpose"] = (purposes.get(row["tier"]) or {}).get("purpose")
        merged["fallback"] = (purposes.get(row["tier"]) or {}).get("fallback")
        merged["gateway_fallback"] = fallbacks.get(row["tier"], [])
        tiers.append(merged)

    gates = [
        {"id": box.id, "name": box.name, "detail": box.detail}
        for box in registry.BOXES
        if box.kind == "gate"
    ]
    return {
        "tiers": tiers,
        "providers": gateway.configured(),
        "templates": _template_rows(),
        "gates": gates,
        "gateway_reload": gateway.RELOAD_HINT,
        "env_path": str(gateway.ENV_PATH),
        "litellm_yaml": str(gateway.LITELLM_YAML),
    }


@app.post("/api/config/keys")
def api_set_key(body: KeyIn) -> dict:
    """写一把 provider Key。

    这是整个控制台唯一写秘密的地方，所以两道闸：环境变量名必须是大写字母、
    数字、下划线（太宽会让 env_file 解析出奇怪的东西），值不能是空的
    （填空值等于悄悄删掉一把正在用的 Key）。

    **返回值里永远没有 Key 全文**，只有掩码——日志、浏览器历史、截图里都不该
    出现第二份明文。
    """
    name = body.name.strip().upper()
    if not gateway.valid_name(name):
        raise HTTPException(400, "环境变量名只能是大写字母、数字、下划线，且以字母开头")
    value = body.value.strip()
    if not value:
        raise HTTPException(400, "Key 不能为空")
    gateway.set_env(name, value)
    return {
        "ok": True,
        "name": name,
        "masked": gateway.mask(value),
        "gateway_reload": gateway.RELOAD_HINT,
    }


@app.post("/api/tasks")
def api_create_task(body: TaskIn) -> dict:
    """「发 hello 任务」按钮。

    模板不存在就 400，**不把脏行写进队列**：队列里出现一行 template 指不到的
    任务，worker 要么崩、要么得自己写一套容错，两条路都比在这里挡下来差。

    入队时就把**第一个阶段**和**总预算**写死进任务行。不是缓存——是那一刻的判断：
    之后模板被改了，已经在队列里的任务应当继续按它入队时的样子跑完，
    否则「这个任务当初按什么跑的」就没有答案了。
    """
    title = body.title.strip() or "hello"
    try:
        doc = templates.load_template(body.template)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"模板不可用：{type(exc).__name__}: {exc}") from exc
    stages = doc.get("stages") or []
    if not stages:
        raise HTTPException(400, f"模板 {doc['id']} 里没有阶段，任务跑不起来")
    budget = float((doc.get("budget") or {}).get("usd") or 0.0)
    try:
        task = db.create_task(title, template=doc["id"], stage=stages[0]["id"], budget_usd=budget)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"入队失败：{type(exc).__name__}: {exc}") from exc
    return {"ok": True, "task": task}


@app.get("/api/tasks")
def api_tasks(limit: int = 20) -> dict:
    try:
        return {"ok": True, "tasks": db.recent_tasks(limit=limit), "queue": db.queue_depth()}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "tasks": [],
            "queue": {},
        }


# ----------------------------------------------------------- 第 ③ 页：审批中心


@app.get("/approvals", response_class=HTMLResponse)
def approvals_page(request: Request):
    """第 ③ 页：审批中心（HG1–HG5 等所有等着的任务）。

    单独一页而不是只靠任务详情里的按钮：等审批的任务**可能不止一个**，而在
    详情页里要一个一个点进去才看得见有几个在等——那等于让人用「记得去看」当提醒。
    """
    return web.TemplateResponse(request, "approvals.html",
                                {"version": get_settings().version})


@app.get("/api/approvals")
def api_approvals() -> dict:
    try:
        return {"ok": True, "tasks": db.waiting_tasks()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}", "tasks": []}


# ----------------------------------------------------------- 第 ② 页：任务详情


@app.get("/task/{task_id}", response_class=HTMLResponse)
def task_page(request: Request, task_id: int):
    """第 ② 页：任务详情。

    和总览页同一个理由做成空壳 ＋ 轮询：任务**正在跑**，页面不该是打开那一刻的快照。
    任务 id 从 URL 里取，不由服务端嵌进模板——那会让「刷新」和「导航」变成两件事。
    """
    return web.TemplateResponse(request, "task.html", {"version": get_settings().version})


@app.get("/api/task/{task_id}")
def api_task(task_id: int) -> dict:
    try:
        detail = db.task_detail(task_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读任务失败：{type(exc).__name__}: {exc}") from exc
    if detail is None:
        raise HTTPException(404, f"没有任务 {task_id}")
    # 阶段清单跟着任务一起给：页面要画的「六个阶段走到哪了」来自模板，
    # 而模板读失败不该让整页 404——那时候真正的问题在模板，页面照常显示
    # 已有的执行记录反而更有用。
    try:
        doc = templates.load_template(detail["task"]["template"])
        stages = [
            {"id": s.get("id"), "name": s.get("name"), "tier": s.get("tier"),
             "gates": s.get("gates") or []}
            for s in (doc.get("stages") or [])
        ]
    except Exception as exc:  # noqa: BLE001
        stages = []
        detail["stages_error"] = f"{type(exc).__name__}: {exc}"
    return {"ok": True, "stages": stages, **detail}


class ApproveIn(BaseModel):
    """批准或驳回一个等着的任务。

    `actor` 必填：`decisions` 账本存在的意义就是「谁决定的」，一个匿名的批准
    在事后无法和「系统自己放行」区分开。
    """

    actor: str = Field(..., min_length=1, description="谁做的这个决定")
    reason: str = Field("", description="为什么；驳回时尤其要写，否则下一个修的人只能猜")


@app.post("/api/task/{task_id}/approve")
def api_approve(task_id: int, body: ApproveIn) -> dict:
    """批准。结局取决于它在等什么（见 `_resolve`）：

    - 阶段出口的人工确认（`human:HG#`）：阶段已经过门禁，前进到下一阶段；
    - 阶段内部卡住（门禁没过 / 评审高风险 / 预算用完）：**从同一个阶段重跑**。

    后者不是「跳过这个阶段」——那样门禁和人都白做了；也不是「直接进下一阶段」——
    这个阶段还没产出通过门禁的东西。让 worker 重跑一遍是唯一诚实的选项。
    """
    return _resolve(task_id, body, status="queued", kind="approve",
                    note="人批准了卡住的阶段，任务回到队列")


@app.post("/api/task/{task_id}/reject")
def api_reject(task_id: int, body: ApproveIn) -> dict:
    """驳回：判死这个任务。

    刻意不是「再跑一次」——驳回的意思是人已经看过产出并且不接受，再跑一次只会得到
    同一类东西。要重来就新建一个任务，这样账本上「旧的那个为什么停」不会被覆盖。
    """
    return _resolve(task_id, body, status="failed", kind="reject",
                    note="人驳回了卡住的阶段，任务就地终止")


def _resolve(task_id: int, body: ApproveIn, *, status: str, kind: str, note: str) -> dict:
    """两类等待，两种结局。

    `waiting_approval='human:HG#'` 是**阶段出口**的人工确认（HG1/HG2/HG3/HG5）：
    阶段已经跑完并通过门禁，人点批准的意思是「这份产出我认了，继续」。所以
    批准 = 前进到下一阶段（最后一个阶段则任务完成）。

    其余（`gate`、`budget`、没有标记）是**阶段内部**卡住：门禁没过、评审高风险、
    预算用完。这时批准的意思是「照原样再跑一次」，阶段不变。

    两件事分开写在这里而不是交给调用方传参：判断依据是 `tasks.waiting_approval`
    这一列，它由 worker 写、由这里读，中间没有第三个地方可以改主意。
    """
    try:
        task = db.get_task(task_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读任务失败：{type(exc).__name__}: {exc}") from exc
    if task is None:
        raise HTTPException(404, f"任务 {task_id} 不存在")

    waiting = task.get("waiting_approval") or ""
    stage = None
    if kind == "approve" and waiting.startswith("human:"):
        try:
            doc = templates.load_template(task.get("template") or "default")
            next_id = templates.next_stage_id(doc, task["stage"])
        except templates.TemplateError as exc:
            raise HTTPException(409, f"模板读不出来，没法算下一阶段：{exc}") from exc
        stage = next_id
        if next_id is None:
            status = "done"

    try:
        ok = db.resolve_approval(task_id, status=status, stage=stage)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"写命令失败：{type(exc).__name__}: {exc}") from exc
    if not ok:
        # 0 行有两种可能：任务不存在，或者它不在等待状态（已经被人批过、或者还在跑）。
        # 两种都不该被当成成功——「你以为批了，其实没批」比报错难查得多。
        raise HTTPException(409, f"任务 {task_id} 不在等待审批状态（可能已经处理过）")
    db.add_decision(kind, body.actor, body.reason or note, task_id=task_id)
    db.add_event(f"human.{kind}", task_id=task_id, actor=body.actor, note=note)
    if status == "done":
        db.add_event("task.done", task_id=task_id, box="DONE", note="人批准了最后一份产出")
    return {"ok": True, "task_id": task_id, "status": status, "stage": stage or task["stage"]}


@app.get("/api/artifact/{artifact_id}")
def api_artifact(artifact_id: int) -> dict:
    """交付物正文按需取。列表页只给名字和字数，正文点开才拉——
    六份文档的正文一次塞进一个小页面，是很便宜的坏事，但没有理由做它。
    """
    try:
        row = db.artifact_content(artifact_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读交付物失败：{type(exc).__name__}: {exc}") from exc
    if row is None:
        raise HTTPException(404, f"没有交付物 {artifact_id}")
    return {"ok": True, **row}
