"""`/v1`：给程序与 bot 用的版本化契约。

和 `/api/*` 的区别不是路径，是**承诺**：

- `/v1/*`：字段只增不改；改要升 `/v2`。鉴权用服务令牌（`Authorization: Bearer`），
  不认会话 cookie；`/api/*` 反过来只认 cookie。两条门互不降级（见
  `work-as-team-plan-design/docs/decoupling-bot-web.md` §5）。
- 这里只放**只读**端点；写操作（approve/reject/kill/resume）等 bot 侧切完读口再接，
  一次只动一层，出问题时知道是哪一层。
"""

from __future__ import annotations

import json as jsonmod
import urllib.error
import urllib.request
import os
import hashlib
from pathlib import Path
import re
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi import Body  # noqa: E402 —— 写端点的 body 参数

from . import db

#: 面板自己的文档目录（`GET /v1/docs{,/name}` 只读这里，路径锁死）。
_DOCS_ROOT = Path(__file__).resolve().parent.parent / "docs"
from . import settings as settingsmod
from .docs import NAMES as _DOC_NAMES
from datetime import datetime, timedelta, timezone
from . import sandbox
from . import templates

router = APIRouter(prefix="/v1")


def _tokens() -> list[str]:
    out = [os.environ.get("SERVICE_TOKEN") or "", os.environ.get("SERVICE_TOKEN_PREV") or ""]
    return [t.strip() for t in out if t and t.strip()]


def enabled() -> bool:
    """没有配服务令牌时 `/v1` 整体不注册——不给一个「谁都能进」的口子。"""
    return bool(_tokens())


def _authorised(request: Request) -> bool:
    got = (request.headers.get("authorization") or "").strip()
    if not got.lower().startswith("bearer "):
        return False
    value = got[7:].strip()
    return any(secrets.compare_digest(value, t) for t in _tokens())


def _guard(request: Request) -> None:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌（Authorization: Bearer）")


def _money(value) -> str | None:
    """金额一律十进制字符串：float 在跨语言时会出现 0.30000000000000004。"""
    if value is None:
        return None
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return None


@router.get("/health")
def health(request: Request) -> JSONResponse:
    _guard(request)
    from .config import get_settings

    snapshot = {"status": "ok", "version": get_settings().version}
    return JSONResponse(
        {
            "status": snapshot.get("status"),
            "degraded": snapshot.get("degraded") or [],
            "version": snapshot.get("version"),
        }
    )


@router.get("/tasks")
def tasks(request: Request, status: str | None = None, limit: int = 20,
          since_hours: int | None = None) -> JSONResponse:
    _guard(request)
    # `since_hours` 不传 = 与老行为完全一致（最近 limit 条）；传了才按时间窗口过滤。
    rows = db.recent_tasks(limit=max(1, min(int(limit), 100)))
    if since_hours is not None:
        hours = max(1, min(int(since_hours), 24 * 30))
        rows = [r for r in rows if _within_hours(r.get("updated_at"), hours)]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    return JSONResponse(
        {
            "tasks": [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                    "stage": r["stage"],
                    "template": r.get("template"),
                    "spent_usd": _money(r.get("spent_usd")),
                    "updated_at": r.get("updated_at"),
                }
                for r in rows
            ]
        }
    )


_HANDOFF_DOCS = frozenset(_DOC_NAMES.values())


def _within_hours(value, hours: int) -> bool:
    """`updated_at` 这类值可能是 ISO 字符串、datetime 或 None。判不清就当「不在窗口内」。"""
    if not value:
        return False
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp >= datetime.now(timezone.utc) - timedelta(hours=hours)


def _handoff_docs(task_id: int | None) -> list[dict]:
    """八份交接文档：直接数 `docs/` 目录里的**文件**（不放宽到阶段自述文档）。

    为什么不从 `artifacts` 里挑：deliver 的 `docs.render()` 把文件写进
    `<task_dir>/docs/`，那不是任何阶段的 rw 挂载目录，所以没进 artifacts
    （实测 1119 的 44 条 artifacts 里一个交接文档都没有）。数目录才是真实状态。
    """
    if not task_id:
        return []
    try:
        root = sandbox.task_dir(task_id) / "docs"
    except Exception:  # noqa: BLE001
        return []
    out = []
    for name in sorted(_HANDOFF_DOCS):
        path = root / name
        try:
            out.append({"name": name, "chars": len(path.read_text(encoding="utf-8"))})
        except OSError:
            continue
    return out


def _iso(value):
    """datetime → ISO8601 字符串；None 原样回去（契约里 null 有意义）。"""
    if value is None:
        return None
    try:
        return value.isoformat()
    except AttributeError:
        return str(value)


def task_payload(detail: dict) -> dict:
    """把 `db.task_detail()` 的嵌套结构翻成 /v1 的形状（纯函数，可单测）。"""
    task = dict(detail["task"])
    task["spent_usd"] = _money(task.get("spent_usd"))
    task["budget_usd"] = _money(task.get("budget_usd"))
    return {
            "task": task,
            "artifacts": detail.get("artifacts") or [],
            # 交付物（八份交接文档）：bot 的 task_push 直接把任务终态的文件发出去，
            # 所以这里给「名字 + 字符数」，不给正文——正文单独走文件/下载口。
            "docs": _handoff_docs(task.get("id")),
            # 最近 ≤20 条事件：bot 要能说「它卡在哪一步」，但不该一次拖走整条流水。
            "events": [
                {"id": e.get("id"), "kind": e.get("kind"), "ts": e.get("ts"),
                 "payload": e.get("payload")}
                for e in (detail.get("events") or [])[-20:]
            ],
            "gates": detail.get("gates") or [],
            "decisions": detail.get("decisions") or [],
    }


@router.get("/tasks/{task_id}")
def task_detail(request: Request, task_id: int) -> JSONResponse:
    _guard(request)
    detail = db.task_detail(task_id)
    if not detail:
        raise HTTPException(status_code=404, detail="task_not_found")
    return JSONResponse(task_payload(detail))


@router.get("/approvals")
def approvals(request: Request) -> JSONResponse:
    _guard(request)
    rows = db.waiting_tasks()
    return JSONResponse(
        {
            "approvals": [
                {
                    "task_id": r["id"],
                    "title": r["title"],
                    "stage": r["stage"],
                    "gate": r.get("waiting_approval"),
                    "asked_at": r.get("updated_at"),
                }
                for r in rows
            ]
        }
    )


def _bot_http(method: str, path: str, timeout: float = 3.0):
    """把 `/v1/bot/state` 传给 bot 容器（app 不 import 任何 bot 模块）。带 `X-Bot-Token`，失败 502。"""
    from . import bot_proxy
    base = bot_proxy.upstream()
    if not base:
        return 503, {"code": "bot_unconfigured", "message": "面板没配 PANEL_BOT_UPSTREAM"}
    req = urllib.request.Request(base.rstrip("/") + path, method=method)
    token = os.environ.get("BOT_TOKEN") or ""
    if token:
        req.add_header("X-Bot-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (jsonmod.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, (jsonmod.loads(raw) if raw.strip() else {})
        except ValueError:
            return exc.code, {"detail": raw}
    except (urllib.error.URLError, TimeoutError, OSError):
        return 502, {"code": "bot_unreachable", "message": f"{method} {path} 打不通 bot"}


@router.get("/bot/state")
def bot_state(request: Request) -> JSONResponse:
    """bot 页面的只读快照：转发给 bot 容器（成功体原样透传，形状以 bot 为准）。"""
    _guard(request)
    code, payload = _bot_http("GET", "/api/bot/state")
    if code == 200:
        return JSONResponse(payload if isinstance(payload, dict) else {})
    body = {"code": (payload.get("code") if isinstance(payload, dict) else None) or "bot_unreachable"}
    if isinstance(payload, dict) and payload.get("detail"):
        body["detail"] = payload["detail"]
    return JSONResponse(status_code=code, content=body)


@router.post("/tasks/{task_id}/approve")
def v1_approve(task_id: int, request: Request, body: dict = Body(...)) -> dict:
    _need(request)
    from . import main as mainmod

    actor = str(body.get("actor") or "service")
    return mainmod._resolve(
        task_id,
        mainmod.ApproveIn(actor=actor, note=str(body.get("note") or "")),
        status="queued",
        kind="approve",
        note=str(body.get("note") or "approve via /v1"),
    )


@router.post("/tasks/{task_id}/reject")
def v1_reject(task_id: int, request: Request, body: dict = Body(...)) -> dict:
    _need(request)
    from . import main as mainmod

    actor = str(body.get("actor") or "service")
    return mainmod._resolve(
        task_id,
        mainmod.ApproveIn(actor=actor, note=str(body.get("note") or "")),
        status="failed",
        kind="reject",
        note=str(body.get("note") or "reject via /v1"),
    )


@router.post("/kill")
def v1_kill(request: Request, body: dict = Body(...)) -> dict:
    _need(request)
    from . import kill as killmod
    from . import db as dbmod

    if str(body.get("scope") or "task") == "task":
        try:
            target_id = int(body.get("target") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="target 要是任务号")
        if not dbmod.get_task(target_id):
            raise HTTPException(status_code=404, detail=f"任务 {target_id} 不存在")

    return killmod.cancel(
        scope=str(body.get("scope") or "task"),
        target=body.get("target"),
        actor=str(body.get("actor") or "service"),
        reason=str(body.get("reason") or ""),
    )


@router.post("/kill/{cancel_id}/resume")
def v1_resume(cancel_id: int, request: Request, body: dict = Body(...)) -> dict:
    """撤一条旗子。

    v0.4.2 起**默认只撤旗**，不碰任何任务状态；要让任务重新跑，另外调
    `POST /kill/{cancel_id}/requeue`（或过渡期传 `also_requeue: true` 一次做完）。
    `actor` 必填：没有它，`decisions` 里就分不清「谁解的」，而那正是账本存在的理由。
    """
    _need(request)
    from . import kill as killmod

    actor = str(body.get("actor") or "").strip()
    if not actor:
        raise HTTPException(status_code=400, detail="actor_required")
    try:
        return killmod.resume(cancel_id, actor=actor,
                              also_requeue=bool(body.get("also_requeue")))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/kill/{cancel_id}/requeue")
def v1_requeue(cancel_id: int, request: Request, body: dict = Body(...)) -> dict:
    """把一条**已撤销**的旗子停下的任务放回队列。

    旗子还生效时返回 403 `kill_still_active`：那时回队，worker 的下一个检查点会立刻
    再停一次，账单照付。
    """
    _need(request)
    from . import kill as killmod

    actor = str(body.get("actor") or "").strip()
    if not actor:
        raise HTTPException(status_code=400, detail="actor_required")
    try:
        return killmod.requeue(cancel_id, actor=actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except PermissionError:
        raise HTTPException(status_code=403, detail="kill_still_active") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

@router.get("/events")
def events(request: Request, since_id: int | None = None, limit: int = 50, kind: str | None = None) -> dict:
    """给 bot 的事件流：订阅方自己记游标，按 id 去重。

    `since_id` 是「只要比它新的」。返回按 id **正序**（旧→新），因为订阅方是从头往后追；
    页面上那些倒序列表走 `/api/*`，两边方向不同是刻意的。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    rows = db.recent_events(limit=max(limit, 1) * 5 if kind else limit, since_id=since_id)
    if kind:
        rows = [r for r in rows if r.get("kind") == kind][: max(limit, 1)]
    rows.reverse()
    return {"events": rows, "next_since_id": (rows[-1]["id"] if rows else since_id)}

# --- bot 需要的读口与开关写口

#: 拿不到 bot 包时的兜底白名单（与 `app/bot/bot_panel.py` 的 SWITCHES 保持同一批键）。
#: 它只用来在「包结构变了/导不进来」时**仍然拒绝**口令与白名单类键，不用于放宽。
_FALLBACK_BOT_SWITCHES = frozenset({
    "BOT_ENABLED", "BOT_TASK_DAILY", "BOT_TASK_QUEUE_MAX", "BOT_TASK_BUDGET_CAP",
    "BOT_CHAT_DAILY_USD", "BOT_CHAT_RATE_SECONDS", "BOT_BATCH_SILENCE", "BOT_BATCH_MAX",
    "BOT_GROUP_TURNS", "BOT_UNLOCK_MINUTES", "BOT_DUP_SECONDS",
    "BOT_POKE_MAX", "BOT_POKE_WINDOW_SECONDS", "BOT_PROACTIVE_DAILY", "BOT_VOICE_MAX_CHARS",
    # 余额下限：bot 侧按它决定「还够不够再跑一轮」；显式列举，前缀匹配一律不放行。
    "BOT_BALANCE_MIN_CNY",
})


def _bot_switch_keys() -> set[str]:
    """bot 开关的可写键：只认下面那份镜像常量（app 不 import 任何 bot 模块）。

    `BOT_` 前缀下还有 `BOT_ADMIN_PASSPHRASE`、`BOT_ALLOWED_QQ/GROUPS`，前缀匹配等于
    「拿到服务令牌就能改门禁」，所以只能显式列举；与 bot 页面清单的一致性由冒烟比对兜住。
    """
    return set(_FALLBACK_BOT_SWITCHES)


@router.get("/bot/settings")
def bot_settings(request: Request) -> dict:
    """开关快照：面板自己的白名单 + bot 的开关白名单，逐项带来源。

    为什么要把两边的键合起来：`POST` 能写 `BOT_BALANCE_MIN_CNY` 这类 bot 开关，
    而 `settingsmod.snapshot()` 只覆盖 `settings.WHITELIST` 里那六个面板键。
    只回后者的话，bot 页面写成功的值永远读不回来（它会退到 env / 出厂值），
    表现是「页面显示已保存、实际不生效」——2026-11-26 在 `/bot` 上实测到过。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    items = list(settingsmod.snapshot())
    listed = {str(row.get("key") or "") for row in items}
    for key in sorted(_bot_switch_keys()):
        if key in listed:  # 面板自己也认的键不重复出现
            continue
        try:
            row = db.get_setting(key) or {}
            value = str(row.get("value") or "").strip()
        except Exception:  # noqa: BLE001 —— 读库失败不该把整张表变成 500
            value = ""
        if not value:
            value = (os.environ.get(key) or "").strip()
        source = _setting_source(key)  # 库（谁改的）/ env / default
        items.append({
            "key": key,
            "kind": "bot",
            "value": value,
            "source": {"env": ".env", "default": "默认"}.get(source, source),
            "note": "bot 的运行开关",
        })
    return {"items": items}


@router.get("/bot/whitelist")
def bot_whitelist(request: Request) -> dict:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    from . import bot_store

    snap = bot_store.list_state()
    return {"qq": snap["qq"], "groups": snap["groups"], "state": snap}


@router.get("/bot/groups")
def bot_groups(request: Request) -> dict:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    from . import bot_store

    rows = bot_store.group_rows()
    # 只要有一行的 used_today 是降级值（Redis 不可用 → 只能是 0），整份响应就带 degraded，
    # 让 bot 知道「这个 0 不是真的 0」。
    return {"groups": rows, "degraded": any(bool(r.get("degraded")) for r in rows)}


@router.get("/templates")
def templates_list(request: Request) -> dict:
    """模板清单（给已经独立的 bot 仓用）。

    为什么不给 bot 一份硬编码：模板是**面板资产**，加一个模板不该改两处。
    bot 侧只拿 `id` 去建任务；`stages` / `auto_approve` 是给它做提示用的，可选读。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    items = []
    for name in templates.list_templates():
        try:
            doc = templates.load_template(name)
        except Exception:  # 单个模板坏掉不该让整张清单 500
            items.append({"id": name, "name": name, "stages": [],
                          "budget": {"usd": None}, "ok": False})
            continue
        # budget 必须是对象：bot 侧读的是 `(doc.get("budget") or {}).get("usd")`，
        # 裸数字会在那边 AttributeError（tasks_entry.py:259）。budget_usd 保留给老客户端。
        # 模板 yaml 里的写法是 `budget: {usd: 20.0}`；老字段 budget_usd 只是兼容读法。
        try:
            _usd = float((doc.get("budget") or {}).get("usd", doc.get("budget_usd")))
        except (TypeError, ValueError, AttributeError):
            _usd = None
        items.append({
            "id": name,
            "name": doc.get("name") or name,
            "stages": [str(s.get("id")) for s in doc.get("stages", [])],
            "auto_approve": bool(doc.get("auto_approve")),
            "budget": {"usd": _usd},
            "budget_usd": _usd,
            "ok": True,
        })
    return {"items": items}


@router.get("/docs")
def docs_catalog(request: Request) -> dict:
    """八份交接文档的编号 → 文件名。

    与 `GET /v1/tasks/{id}/docs` 返回的 key 是同一套名字；单独给一份清单是为了让
    bot 在**还不知道任务 id** 的时候就能把「会收到哪八份」写进帮助文案。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    return {"items": [{"id": k, "name": v} for k, v in _DOC_NAMES.items()],
            "files": _docs_files()}


def _docs_files() -> list[dict]:
    """`docs/` 顶层的 md 清单：bot 拆掉 `./docs:/docs:ro` 挂载后靠这个判断要不要重取。"""
    out = []
    for f in sorted(_DOCS_ROOT.glob("*.md")):
        try:
            st = f.stat()
            blob = f.read_bytes()
        except OSError:  # 读不到就跳过，不让整张清单 500
            continue
        out.append({
            "name": f.name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            "sha256": hashlib.sha256(blob).hexdigest(),
        })
    return out


_DOC_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


@router.get("/docs/{name}")
def docs_file(name: str, request: Request):
    """单份文档正文。ETag=sha256，支持 If-None-Match → 304（bot 每次轮询不必重传）。"""
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    if not _DOC_NAME_RE.match(name) or ".." in name:
        raise HTTPException(status_code=400, detail="文档名只许 [A-Za-z0-9._/-]，且不许 ..")
    target = (_DOCS_ROOT / name).resolve()
    try:
        target.relative_to(_DOCS_ROOT.resolve())
    except ValueError:
        raise HTTPException(status_code=400, detail="路径跑出 docs/ 了")
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"没有这份文档：{name}")
    blob = target.read_bytes()
    digest = hashlib.sha256(blob).hexdigest()
    etag = f'"{digest}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=blob,
        media_type="text/markdown; charset=utf-8",
        headers={"ETag": etag, "X-Content-Sha256": digest},
    )

def _setting_source(key: str) -> str:
    """这一格的当前来源：库（谁改的）/ env / default。

    为什么不用 `settingsmod.source()`：它只认 `settings.WHITELIST` 里那六个键，
    `BOT_*` 不在其中，写成功也会报 default（实测 `switch` 返回 `"source":"default"`）。
    """
    try:
        row = db.get_setting(key) or {}
    except Exception:  # noqa: BLE001 —— 读来源失败不该把写操作变成 500
        row = {}
    if str(row.get("value") or "").strip():
        return f"库（{row.get('updated_by') or '?'} 改）"
    return "env" if (os.environ.get(key) or "").strip() else "default"


@router.post("/bot/settings")
def bot_set_setting(request: Request, body: dict = Body(...)) -> dict:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    key = str(body.get("key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="缺 key")
    actor = str(body.get("actor") or "service")
    value = str(body.get("value") or "")
    try:
        if key in getattr(settingsmod, "WHITELIST", ()):  # 面板自己的运行开关
            result = settingsmod.set_value(key, value, actor=actor)
        elif key in _bot_switch_keys():  # bot 的运行开关：显式列举，不按前缀
            result = db.set_setting(key, value, actor=actor)
        else:
            raise HTTPException(status_code=400, detail=f"{key} 不在可写名单里")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "key": key, "source": _setting_source(key), "changed": result}

@router.post("/tasks")
def v1_create_task(request: Request, body: dict = Body(...)) -> JSONResponse:
    """建任务（bot 的 `tasks_entry` 走这条）。

    额度/队列/预算上限都在 `db.create_task_with_event` 的同一事务里判，这里只做
    「参数形状 + 错误码翻译」——契约见 `docs/v1-tasks-contract.md`。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="缺 title")
    template = str(body.get("template") or "default")
    if template not in templates.list_templates():
        return JSONResponse(status_code=400, content={"code": "unknown_template", "message": f"没有模板 {template}"})
    actor = str(body.get("created_by") or body.get("actor") or "service")
    try:
        task = db.create_task_with_event(
            title=title,
            brief=str(body.get("brief") or ""),
            template=template,
            budget_usd=float(body.get("budget_usd") or 0.0),
            created_by=actor,
            daily_limit=settingsmod.as_int("BOT_TASK_DAILY", 5),
            queue_max=settingsmod.as_int("BOT_TASK_QUEUE_MAX", 20),
            budget_cap=settingsmod.as_float("BOT_TASK_BUDGET_CAP", 25.0),
        )
    except db.TaskCreateError as exc:
        status = 429 if exc.code in ("daily_limit", "queue_full") else 400
        return JSONResponse(status_code=status, content={"code": exc.code, "message": exc.message})
    code = 200 if task.get("deduped") else 201
    return JSONResponse(status_code=code, content={"task": task["task"], "event_id": task.get("event_id"), "deduped": bool(task.get("deduped"))})

@router.get("/tasks/{task_id}/docs")
def task_docs(request: Request, task_id: int) -> dict:
    """一次回八份交接文档（给 bot 打交接 zip 用，省掉 8 次单文档请求）。

    返回 `{"task_id": N, "docs": {name: text}, "missing": [name, ...]}`。
    缺的文档不编造、也不报错——列在 `missing` 里；任务不存在才 404 `task_not_found`。
    """
    _guard(request)
    if db.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="task_not_found")
    root = sandbox.task_dir(task_id) / "docs"
    docs: dict[str, str] = {}
    missing: list[str] = []
    for name in sorted(_HANDOFF_DOCS):
        try:
            docs[name] = (root / name).read_text(encoding="utf-8")
        except OSError:
            missing.append(name)
    return {"task_id": int(task_id), "docs": docs, "missing": missing}


@router.get("/tasks/{task_id}/docs/{name}")
def task_doc(request: Request, task_id: int, name: str) -> PlainTextResponse:
    """一份交接文档的正文（text/plain）。`name` 只认那八份，其余一律 404。"""
    _guard(request)
    if name not in _HANDOFF_DOCS:
        raise HTTPException(status_code=404, detail="doc_not_found")
    try:
        path = sandbox.task_dir(task_id) / "docs" / name
        return PlainTextResponse(path.read_text(encoding="utf-8"))
    except OSError:
        raise HTTPException(status_code=404, detail="doc_not_found") from None

@router.get("/kills")
def v1_kills(request: Request, active: int = 1, limit: int = 100,
             target: str | None = None) -> dict:
    """急停清单（bot 的 `/resume` 与 `/requeue` 靠它拿 cancel_id）。

    **默认只回生效中的、倒序（新→旧）、limit 默认 100（上限 500）**。这三条都是
    2026-11-27 真机暴露出来的：旧版走 `active_cancels()`（正序、无 limit）再 `[:20]`
    截断，新旗子排在最后被截掉，客户端看到的结果是「刚 kill 完，它说没有生效中的急停」。

    `active=-1` 表示两种都要；`target` 按作用对象过滤；一页装不下时 `truncated: true`
    ——客户端要据此说「还有更多」，而不是「没有」。
    """
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    n = max(1, min(int(limit), 500))
    want = None if int(active) < 0 else bool(int(active))
    rows = db.cancels_list(active=want, target=(target or None), limit=n + 1)
    truncated = len(rows) > n
    out = [{
        "id": int(r["id"]),
        "scope": r.get("scope"),
        "target": r.get("target"),
        "reason": r.get("reason") or "",
        "actor": r.get("actor") or "",
        "created_at": _iso(r.get("ts")),
        "active": bool(r.get("active")),
        "resumed_at": _iso(r.get("resumed_at")),
    } for r in rows[:n]]
    return {"kills": out, "truncated": truncated, "limit": n}


@router.post("/events")
def v1_add_event(request: Request, body: dict = Body(...)) -> JSONResponse:
    """写一条事件（bot 拆出去以后唯一的写口）。走 bus.publish，进程内订阅方也收得到。"""
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    kind = str(body.get("kind") or "").strip()
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"code": "bad_payload", "message": "payload 必须是对象"})
    if not (kind.startswith("bot.") or kind.startswith("group.") or kind.startswith("whitelist.")):
        return JSONResponse(status_code=400, content={"code": "bad_kind", "message": "只接受 bot./group./whitelist. 前缀"})
    if "kind" in payload:
        return JSONResponse(status_code=400, content={"code": "bad_payload", "message": "payload 里不许有 kind"})
    client_id = str(body.get("client_id") or "").strip()
    if len(client_id) > 64:
        return JSONResponse(status_code=400, content={"code": "bad_client_id", "message": "client_id 最长 64 字符"})
    from . import bus as busmod
    if client_id:
        # 幂等写：同一个 (kind, client_id) 重复投递只落一行，回已有的 id。
        # 用途是「写成功了但回包超时」的重放——不然 bot 兜底路径每重试一次就多一行。
        # payload 里的 task_id / run_id 是「列」不是「内容」：bot 的
        # `bus.publish("bot.push", task_id=…)` 会把它一起塞进 payload 发过来，
        # 这里得先摘出来当关键字参数传——否则 add_event_idem 收到两份 task_id，
        # 抛 TypeError → 500，事件就这么静默丢了（2026-11-14 真机撞到过）。
        cols: dict[str, int] = {}
        payload = dict(payload)
        for _col in ("task_id", "run_id"):
            _val = payload.pop(_col, None)
            if _val is None:
                _val = body.get(_col)
            if _val is not None:
                cols[_col] = int(_val)
        event_id, duplicate = db.add_event_idem(
            kind, client_id=client_id, **cols, **payload)
        if not duplicate:
            try:
                busmod.fanout(kind, payload, event_id)
            except Exception:  # noqa: BLE001 —— 派发失败不回滚事件
                pass
        return JSONResponse(status_code=200 if duplicate else 201,
                            content={"id": event_id, "duplicate": duplicate})
    event_id = busmod.publish(kind, **payload)
    return JSONResponse(status_code=201, content={"id": event_id})


@router.post("/bot/whitelist")
def v1_bot_whitelist_write(request: Request, body: dict = Body(...)) -> JSONResponse:
    """白名单写口。只验形状，「不能删自己」这类业务规则留在 bot。"""
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    from . import bot_store
    action = str(body.get("action") or "")
    kind = str(body.get("list") or "")
    number = str(body.get("number") or "")
    actor = str(body.get("actor") or "")
    if action not in ("add", "remove"):
        return JSONResponse(status_code=400, content={"code": "bad_action", "message": "action 只认 add/remove"})
    if kind not in ("qq", "group"):
        return JSONResponse(status_code=400, content={"code": "bad_list", "message": "list 只认 qq/group"})
    if not re.match(r"^\d{5,12}$", number):
        return JSONResponse(status_code=400, content={"code": "bad_number", "message": "number 要 5–12 位数字"})
    if not actor:
        return JSONResponse(status_code=400, content={"code": "bad_actor", "message": "缺 actor"})
    try:
        if action == "add":
            message = bot_store.add(kind, number, actor)
        else:
            message = bot_store.remove(kind, number, actor)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"code": "bad_number", "message": str(exc)})
    snap = bot_store.list_state()
    return JSONResponse(content={
        "ok": True, "message": message,
        "qq": snap["qq"], "groups": snap["groups"], "state": snap,
    })


@router.post("/bot/groups/{gid}/voice-sent")
def v1_bot_voice_sent(gid: str, request: Request) -> dict:
    """记一条语音已发出（计数的唯一写口；bot 发完就调这里）。"""
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    from . import bot_store

    if not re.match(r"^\d{5,12}$", gid):
        raise HTTPException(status_code=400, detail="gid 要 5–12 位数字")
    return bot_store.note_voice_sent(int(gid))


@router.post("/bot/groups")
def v1_bot_groups_write(request: Request, body: dict = Body(...)) -> JSONResponse:
    """群设置写口：只改传了的字段。"""
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")
    from . import bot_store
    gid = str(body.get("gid") or "")
    if not re.match(r"^\d{5,12}$", gid):
        return JSONResponse(status_code=400, content={"code": "bad_gid", "message": "gid 要 5–12 位数字"})
    images = body.get("images")
    voice = body.get("voice")
    daily = body.get("voice_daily")
    if images is not None and not isinstance(images, bool):
        return JSONResponse(status_code=400, content={"code": "bad_value", "message": "images 必须是布尔"})
    if voice is not None and not isinstance(voice, bool):
        return JSONResponse(status_code=400, content={"code": "bad_value", "message": "voice 必须是布尔"})
    if daily is not None and (not isinstance(daily, int) or isinstance(daily, bool) or not 0 <= daily <= 99):
        return JSONResponse(status_code=400, content={"code": "bad_value", "message": "voice_daily 要是 0–99 的整数"})
    actor = str(body.get("actor") or "service")
    via = str(body.get("via") or "bot")
    row = bot_store.group_set(
        int(gid), images=images, voice=voice, voice_daily=daily, actor=actor, via=via,
    )
    return {
        "gid": gid,
        "images": row.get("images"),
        "voice": row.get("voice"),
        "voice_daily": row.get("voice_daily"),
        "updated_by": row.get("updated_by"),
        "updated_at": _iso(row.get("updated_at")),
    }


def _need(request: Request) -> None:
    if not _authorised(request):
        raise HTTPException(status_code=401, detail="需要服务令牌")