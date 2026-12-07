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

import asyncio
import base64

import json
import logging
import os
import random
import re
import sys
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import redis
from fastapi import Body, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import auth, api_v1, bot_probe, competitions, contract, db, docs, gateway, gsv, intake, keys, kill, migrate, monitor, nav, notify, optional, registry, sandbox, settings, submit as submitmod, templates
from . import eval as evalmod
from . import runtime as runtimemod  # P5.2 运行时探测：并行池的默认并发取它的推断
from .config import get_settings
from .monitor import monitor as scanner
from . import scheduler as schedmod
from .scheduler import ScheduleError
from .scheduler import scheduler
from .worker import gate_state as worker_gate_state
from .worker import worker

log = logging.getLogger("uvicorn.error")  # 跟 monitor/worker 一路：root 没有 handler

# 控制台的页面文件。app/ 的兄弟目录，容器里就是 /srv/web。
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
web = Jinja2Templates(directory=str(WEB_DIR))
# 导航：机制在 app/nav.py，模板里只写 {% include "_nav.html" %}。
# 注册成 Jinja 全局（而不是每个 TemplateResponse 都塞一遍 context），
# 这样新增页面不会忘带导航项。
web.env.globals["nav_items"] = nav.items
# 主题是配置项（settings.UI_THEME），页面只渲染当前值；切换走 /api/config/switch。
web.env.globals["ui_theme"] = lambda: settings.get("UI_THEME") or "dark"

# 静态资源版本号：Cloudflare 会按扩展名缓存 .css（默认 4 小时），
# 光靠源站 no-cache 挡不住边缘。把 mtime 拼进 URL，改一次就是一个新地址。


def _asset_v() -> str:
    try:
        return str(int((WEB_DIR / "app.css").stat().st_mtime))
    except OSError:
        return "0"


web.env.globals["asset_v"] = _asset_v

# nav.register(nav.bot_item)  # C 步：/bot 页面注册之后再放这一项，否则导航指向 404

# 进程起来的时刻：调度线程的「第一次扫描还没发生」要用它区分「刚启动」和「卡死」。
APP_STARTED = time.time()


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
    gate = worker_gate_state()
    return {
        "ok": bool(stats["alive"]),
        "detail": f"已跑 {stats['stages_run']} 个阶段",
        # 闸门关着的时候队列不动，但进程一切正常——不把这件事发到 /health，
        # 排查就只能靠考古日志（2026-11-30 花半小时才想到日预算）。
        "gate": gate,
        **stats,
    }


def _monitor() -> dict:
    """监控线程的存活。

    和 worker 同一个理由进 `/health`，但它更隐蔽：扫描线程死了以后，页面照常显示
    上一次的数字，**看上去一切正常**——一个不再更新的面板比没有面板更容易骗人。
    """
    stats = scanner.stats()
    return {
        "ok": bool(stats["alive"]),
        "detail": f"已扫 {stats['scans']} 轮，最近一次 {stats['last_scan'] or '还没开始'}",
        "gateway": stats["gateway"],
        "last_error": stats["last_error"],
    }


def _scheduler() -> dict:
    """第 ⑧ 页背后的那个线程。

    它进 `/health` 的理由和 worker/monitor 一样：线程静默死掉之后，第 ⑧ 页照常
    显示「下次 02:00 跑」，而那个时刻永远不会到——不扫的面板比没有面板更骗人。

    光看 `alive` 不够：卡死在线程里（例如每轮都失败）的调度器也「活着」。
    所以 alive 还要加一条「最近一次扫描没超过两个扫描周期」。
    """
    stats = scheduler.stats()
    alive = bool(stats["alive"])
    if stats.get("standby"):
        holder = ""
        try:
            holder = db.scheduler_lease_holder() or ""
        except Exception:  # noqa: BLE001
            holder = ""
        detail = f"备用：调度租约在 {holder or '别的实例'} 手里（本进程不触发）"
        return {
            "ok": alive,
            "detail": detail,
            "standby": True,
            "instance": stats.get("instance"),
            "last_scan": stats["last_scan"],
            "last_error": stats["last_error"],
        }
    budget = 2 * int(schedmod.SCAN_SECONDS) + 30
    last_scan = stats.get("last_scan")
    if last_scan:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(last_scan)).total_seconds()
            stale = age > budget
        except ValueError:
            stale = True
    else:
        stale = time.time() - APP_STARTED > budget
    ok = alive and not stale
    error = stats.get("last_error")
    if not alive:
        detail = f"故障：调度线程停了（{error or '没有错误信息'}）"
    elif stale:
        detail = f"故障：上一次扫描失败（{error or '线程未上报'}）"
    else:
        detail = f"已扫 {stats['runs']} 轮，触发 {stats['fired']} 次，跳过 {stats['skipped']} 次"
    if len(detail) > 50:
        detail = detail[:47] + "…"
    return {
        "ok": ok,
        "detail": detail,
        "standby": False,
        "instance": stats.get("instance"),
        "last_scan": stats["last_scan"],
        "last_error": error,
    }


@asynccontextmanager
def _warm_voice() -> None:
    """启动后合成一句最短的话，把千夏的模型提前装进内存（C4）。

    不预热的代价是**第一条语音要等 46 秒**（模型加载占大头），而那正好是用户第一次
    试语音的时候。放后台线程、失败只记日志：预热没成功最多是第一条慢，不该拖住建站。
    """
    if BOT is None or not (gsv.ready() and BOT.voice_ready()):
        return

    def run() -> None:
        try:
            BOT.warm_voice()
            log.info("千夏预热完成（第一条语音不用再等模型加载）")
        except Exception as exc:  # noqa: BLE001
            log.info("千夏没预热成功（不影响后面）：%s: %s", type(exc).__name__, exc)

    threading.Thread(target=run, name="gsv-warm", daemon=True).start()


async def lifespan(_: FastAPI):
    # 进程重启后 tasks.status 里可能还留着上一次的 running（worker 的「在跑」是进程内状态）。
    # 不收拾就会永远挂一个假在跑的任务，并且把预算闸门一起骗过去。
    # 但清理失败**不能**把服务拖进崩溃循环：这里是启动路径，`raise` 的后果是整站不可用
    # （实测过一次：函数里写错一个名字，app 每 3 秒重启一次，面板与 bot 一起没了）。
    # 收拾不干净最坏是面板上多一个假「在跑」，比整站下线轻得多。
    # 迁移先跑：新版本的表/列只有跑完才存在，晚于 worker 起就会出现
    # 「表不存在」的 500（2026-10-28 升级演练实测）。失败同样不阻止启动——
    # 表缺失时的表现是具体接口报错、/health 里能看到 schema 的 pending，不是整站下线。
    try:
        done = migrate.run()
        if done:
            log.warning("迁移：本次执行 %s", done)
    except Exception:  # noqa: BLE001
        log.exception("迁移失败（新表可能缺失，/health 的 schema 会显示 pending）")
    try:
        abandoned = db.abandon_running("应用重启：运行中的任务无法跨进程恢复，已就地标停")
    except Exception:  # noqa: BLE001
        log.exception("重启清理失败（不影响启动，但面板上可能留着一个假『在跑』）")
        abandoned = []
    if abandoned:
        log.warning("重启清理：%d 个任务停在 running，已标为 failed：%s", len(abandoned), [r["id"] for r in abandoned])
    worker.start()
    scanner.start()
    scheduler.start()
    _warm_voice()
    yield
    scheduler.stop()
    scanner.stop()
    worker.stop()
    db.close_pool()


app = FastAPI(title="Work as Team", lifespan=lifespan)

# `/bot`：bot 自己的只读页面。**存在性只看部署形态**（`bot_panel.installed()`，
# 启动算一次就缓存）——没装 bot 的部署里这一页是 404，不是「导航藏一项」：
# 藏起来的东西 URL 还能直接进，404 才算真的不存在。
# 运行开关（`BOT_ENABLED`）是另一层：它只让页面显示「已停用」，不能让页面消失，
# 否则从页面关掉之后就再也点不回来了。
if api_v1.enabled():
    # /v1：给程序与 bot 的版本化只读契约；没配服务令牌就整体不注册。
    app.include_router(api_v1.router)

# 步 1：`/bot` 与 `/api/bot/*` 交给 bot 容器（`BOT_UPSTREAM` 为空时完全不生效）
from . import bot_proxy  # noqa: E402

bot_proxy.install(app)
def _optional_bot():
    """按名字找 bot 包；找不到就当这个部署没装 bot。

    为什么用 importlib 而不是 `from .bot import ...`：拆包之后主系统不该在源码里
    写死 bot 的模块路径——那样「删掉 bot 目录」还得回来改一行 import，等于没解耦。
    找不到时这里返回 None，路由与导航项一起不存在（`/bot` 就是 404）。
    """
    return optional.bot()


BOT = _optional_bot()
# 拆进程的部署里，`/bot` 与 `/api/bot/*` 由 bot 容器出、app 只做反代——
# 这时**不**再把 bot 的路由挂到 app 上（挂了也是死路由，白占一张表）。
# 没拆的部署（`BOT_UPSTREAM` 为空）保持原样：bot 包自己挂路由、自己加导航项。
if BOT is not None and not bot_proxy.upstream():
    BOT.install(app, nav)
elif bot_probe.upstream():
    # 路由在对面，导航项还得有：只要知道 bot 容器地址就算「装了 bot」。
    nav.register(lambda: ({"href": "/bot", "label": "Bot", "order": 90}
                          if bot_probe.upstream() else None))


def _actor(request: Request, claimed: str | None) -> str:
    """M0：把请求体里的自称和认证身份对齐。

    Cloudflare Access 头、bot token、登录会话都能给出身份；只有本机回环
    才继续信请求体里的 `actor`（冒烟测试与容器内脚本走这条）。其余情况下
    认证身份覆盖自称——否则「谁批的」这一列可以被请求体随手改掉。
    """
    try:
        return auth.actor_for(request, claimed)
    except PermissionError as exc:
        raise HTTPException(401, "未登录") from exc


@app.middleware("http")
async def access_gate(request: Request, call_next):
    """进门先定身份：没身份时 HTML 去登录页、API 回 401。

    开这个门的原因写在 app/auth.py 顶部：8010 一旦挂到 Cloudflare Tunnel 上，
    `/api/kill` 就是公网可调的真按钮。
    """
    if auth.public(request.url.path):
        return await call_next(request)
    # `/v1/*` 自带鉴权（`Authorization: Bearer <SERVICE_TOKEN>`，见 app/api_v1.py），
    # 不能再套一层「浏览器身份」：bot 拆成独立容器之后它就是另一台机器——
    # 没有 cookie、也没有 Access 来的身份，套上去只会被 303 到 /login，
    # 客户端拿到的是登录页 HTML 并当作 200 —— 这比 401 难查得多。
    if request.url.path == "/v1" or request.url.path.startswith("/v1/"):
        return await call_next(request)
    if auth.identify(request) is None:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "未登录"}, status_code=401)
        return RedirectResponse(f"/login?next={quote(request.url.path)}", status_code=303)
    return await call_next(request)


def _secure(request: Request) -> bool:
    """Cookie 的 Secure 位：本地 http 会把它藏起来，隧道 https 才带上。"""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return proto == "https"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    return web.TemplateResponse(request, "login.html", {
        "version": get_settings().version, "next": next, "error": "",
    })


@app.post("/login")
def do_login(request: Request, password: str = Form(...), next: str = Form("/")):
    """单账号口令登录。口令用 scrypt 存（`python -m app.auth hash <pw>` 生成）。"""
    if not auth.password_configured():
        return web.TemplateResponse(request, "login.html", {
            "version": get_settings().version, "next": next,
            "error": "服务端没配口令：WEB_PASSWORD 或 WEB_PASSWORD_HASH",
        }, status_code=503)
    if not auth.check_password(password):
        return web.TemplateResponse(request, "login.html", {
            "version": get_settings().version, "next": next, "error": "口令不对",
        }, status_code=401)
    user = os.environ.get("WEB_USER", "").strip() or "owner"
    target = next if next.startswith("/") and not next.startswith("//") else "/"
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(auth.COOKIE, auth.make_session(user), max_age=auth.SESSION_TTL,
                        httponly=True, samesite="lax", secure=_secure(request))
    return response


@app.post("/logout")
def do_logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.COOKIE)
    return response


@app.get("/app.css", include_in_schema=False)
def app_css() -> FileResponse:
    """样式表。七个页面都链它，而没有这一条路由时它们全是裸 HTML。

    之前只有 Jinja2Templates、没有静态目录，`/app.css` 一直 404——而**页面本身
    照常渲染**，所以这件事从服务端看不出来：探针取的是 HTML，不会去取它引用的 CSS。
    是浏览器访问日志里那两行 `GET /app.css 404` 才让它现形。
    """
    # 没有 Cache-Control 时浏览器会按 Last-Modified 做启发式缓存（可达数小时），
    # 改完样式用户还在看旧版——2026-11-14 就因此以为镜像没更新。
    # 这里显式要求每次回源校验：仍然有 ETag，命中时只是 304，不重传。
    return FileResponse(
        WEB_DIR / "app.css",
        media_type="text/css",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


def _schema() -> dict:
    """迁移台账：已执行/总数/最新一份。用于一眼区分「新表没建」和「代码坏了」。

    返回组件记录的同一形状（`_probe` 不包异常进 dict，probe 自己负责形状）。
    """
    st = migrate.status()
    detail = "已执行 %d/%d，最新 %s" % (st["applied"], st["total"], st["latest"])
    if st["pending"]:
        return {"ok": False, "detail": detail + "；待执行：" + ", ".join(st["pending"])}
    return {"ok": True, "detail": detail}


_LAST_REPORT = 0.0


def _intake() -> dict:
    """讨论区一行：开没开、进行中有几条、清理开关。"""
    if not intake.enabled():
        return {"ok": True, "detail": "关闭（INTAKE_ENABLED=0）"}
    try:
        with db.get_pool().connection(timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM discussions WHERE accepted_at IS NULL")
                open_rows = int(cur.fetchone()[0])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "detail": f"开 · 进行中 {open_rows} 条 · 上限 {intake.max_turns()} 轮/${intake.max_cost():.2f}",
    }

def _backup() -> dict:
    """备份到底跑没跑。

    为什么单独一条：cron/systemd timer 没跑时系统看起来一切正常——`/root/backups`
    里躺着上周的 dump 也照样「能恢复」。判据只看最新一份 `wat-*.dump` 的年龄，
    超过 `BACKUP_MAX_AGE_H`（默认 26 小时，给「每天 03:15」留 2 小时抖动）就报警。
    """
    root = (os.environ.get("BACKUP_DIR") if "BACKUP_DIR" in os.environ else "/srv/backups").strip()
    if not root:
        return {"ok": True, "detail": "BACKUP_DIR 为空：本机没启用备份检查"}
    try:
        dumps = sorted(Path(root).glob("wat-*.dump"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return {"ok": True, "detail": "没挂备份目录（本地开发，不算故障）"}
    if not dumps:
        return {"ok": False, "detail": "%s 里没有任何 wat-*.dump" % root}
    age_h = (time.time() - dumps[-1].stat().st_mtime) / 3600.0
    limit = float(os.environ.get("BACKUP_MAX_AGE_H") or 26)
    return {"ok": age_h <= limit, "detail": "最新 %s，%.1f 小时前" % (dumps[-1].name, age_h)}


def _offsite() -> dict:
    """异地那一份到底存不存在。

    为什么要单独一条：`scripts/offsite-backup.sh` 在没配 BUCKET 时**跳过并返回 0**，
    所以 `systemctl status wat-backup` 永远是绿的，而异地副本从来没存在过——
    这正是「静默成功」的典型形态。脚本现在无论走哪条路都写 `${SRC}/.offsite.json`，
    这一条把它读出来：没配、跑失败、太久没成功，都要在 `/health` 上看得见。
    """
    root = (os.environ.get("BACKUP_DIR") if "BACKUP_DIR" in os.environ else "/srv/backups").strip()
    if not root:
        return {"ok": True, "detail": "BACKUP_DIR 为空：本机没启用备份检查"}
    stamp = Path(root) / ".offsite.json"
    if not stamp.exists():
        return {"ok": False, "detail": (
            "从来没跑过异地备份（%s 不在）。本地那份照常，但机器没了就只剩这份——"
            "配好 OSS 后跑 `BUCKET=<名字> scripts/offsite-backup.sh`" % stamp)}
    try:
        data = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "detail": "状态戳读不出来（%s: %s）" % (type(exc).__name__, exc)}
    state = str(data.get("state") or "")
    detail = str(data.get("detail") or "")
    if state == "unconfigured":
        return {"ok": False, "detail": "异地没开：" + detail + "（配 OSS 即可，见 work-as-team-plan-design/docs/deploy-vps.md §备份）"}
    if not data.get("ok"):
        return {"ok": False, "detail": "上一次异地备份失败：" + (detail or state or "原因没写")}
    at = float(data.get("at") or 0)
    age_h = (time.time() - at) / 3600.0 if at else 1e9
    limit = float(os.environ.get("BACKUP_MAX_AGE_H") or 26)
    if age_h > limit:
        return {"ok": False, "detail": "最近一次异地成功是 %.1f 小时前（阈值 %.0f 小时）：%s" % (
            age_h, limit, detail)}
    return {"ok": True, "detail": "%.1f 小时前成功：%s" % (age_h, detail)}

def _stt() -> dict:
    """语音转文字那个容器在不在（`GET /health` 的 `ready`）。

    为什么不靠「收到语音才知道」：STT 挂了的表现是她回一句「我听不了」——
    看起来像她不想听，不像故障。首条语音还要等模型加载（16.9 秒），也是这里能看出来的。
    """
    base = (os.environ.get("STT_URL") or "").strip().rstrip("/")
    if not base:
        return {"ok": True, "detail": "没配 STT_URL（收语音只回一句听不了）"}
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "连不上 STT（%s: %s）：语音会回「我听不了」" % (
            type(exc).__name__, str(exc)[:80])}
    if not data.get("ready"):
        return {"ok": False, "detail": "STT 在跑但模型还没进内存（首条语音要等加载）"}
    return {"ok": True, "detail": "在，模型已进内存"}


def _gsv() -> dict:
    """千夏音色的合成服务（宿主 / compose 里的 gsv）。坏了的唯一表现是「换成微软音色」。"""
    return gsv.probe()


def _memory() -> dict:
    """她的运行时记忆文件还在不在。

    为什么值得单列一条：2026-10-30 `git rm` 把 `memory/state.md`、`memory/facts.md`、
    `memory/people/*.md` 与 `persona/appraisal.md` 从库里删掉，磁盘上的也跟着没了。
    插件读不到文件时的行为是**跳过**——好感、上次聊到哪、这个人是谁，全部静默回到「第一次见」，
    没有任何一处报错。这一条把「缺文件」变成 `/health` 里看得见的 degraded。
    """
    base = (os.environ.get("BOT_BRAIN_URL") or "").strip()
    if not base:
        return {"ok": True, "detail": "没配 BOT_BRAIN_URL（不查运行时记忆）"}
    req = urllib.request.Request(base.rstrip("/") + "/memory")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "查不到 brain 的 /memory（%s: %s）" % (
            type(exc).__name__, str(exc)[:100])}
    missing = data.get("missing") or []
    if missing:
        return {"ok": False, "detail": (
            "运行时记忆缺 %s。git rm 会连磁盘一起删；恢复：`scripts/pull-brain-memory.sh --restore <快照>`,"
            " 再 `chown -R 10001:10001 brain/memory brain/persona`"
            % "、".join(missing))}
    detail = "记忆文件齐（people %d 份）" % len(data.get("people") or [])
    soft = data.get("expected_missing") or []
    if soft:
        # 期望级（persona/memory.md）：缺了只降级——她会退回自己 edit 记忆文件，人还在、规矩松了，
        # 所以不报红，但要在 detail 里留一句，免得没人知道。
        detail += "；期望的 %s 缺失（只降级，不报红）" % "、".join(soft)
    return {"ok": True, "detail": detail}


def _digest() -> dict:
    """上一次记忆整理（`/digest`）跑成没跑成、花了多久。

    为什么值得单列一条：整理是后台活，没人等它。失败的唯一痕迹是 brain 日志里一行
    `digest 失败： timeout 超时`，而宿主 cron 的那枚 stamp 只记「跑过」（还是不带 `-f` 时的
    假成功）。2026-10-30 就是这个组合：一次假 stamp 压掉 20 小时的重试，没人发现记忆已经
    好些天没整理。正常一次 100–135 秒（2026-10-31 实测 104 秒与 134 秒）。
    """
    base = (os.environ.get("BOT_BRAIN_URL") or "").strip()
    if not base:
        return {"ok": True, "detail": "没配 BOT_BRAIN_URL（不查记忆整理）"}
    req = urllib.request.Request(base.rstrip("/") + "/health")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "查不到 brain 的 /health（%s: %s）" % (
            type(exc).__name__, str(exc)[:100])}
    st = data.get("digest") or {}
    if not st.get("known"):
        # 还没跑过第一次属正常：cron 每天 9–23 点每小时看一眼，装完不必立刻有数。
        return {"ok": True, "detail": "还没整理过（第一次 cron 之前属正常）"}
    secs = float(st.get("ms") or 0) / 1000.0
    hours = float(st.get("age_s") or 0) / 3600.0
    head = "最近一次整理%s，%.0f 秒，%.1f 小时前" % ("成功" if st.get("ok") else "失败", secs, hours)
    if st.get("stale"):
        return {"ok": False, "detail": head + "——超过 26 小时没成功过（cron 20 小时去重 + 一轮余量）；"
                "手工试一次：`curl -sSf -X POST http://127.0.0.1:8088/digest`"}
    if secs > 300:
        return {"ok": False, "detail": head + "——超过 300 秒会被 `BRAIN_DIGEST_TIMEOUT_MS` 砍在半路"}
    # 区间是实测的：53 秒（刚整完一轮，没什么新流水）/ 104 秒 / 134 秒（攒了十几个小时）。
    # 写区间而不是写死一个数，免得「53 秒」看起来像异常。
    return {"ok": True, "detail": head + "（正常区间 50–140 秒，取决于这轮有多少新流水）"}


def _sandbox() -> dict:
    """起容器的那条腿还通不通。

    为什么单独一条：`sandboxd` 死了，任务的每个阶段都会在 `SandboxError` 上失败，
    但 app 自己活着、`/health` 照样 ok——**所有任务都跑不动，页面却一片绿**。
    判据只打 `/health`（不真起容器），确认「能连上、镜像名一致、宿主根目录认得出来」。
    """
    try:
        info = sandbox.probe()
    except sandbox.SandboxError as exc:
        return {"ok": False, "detail": f"{exc}——`docker compose ps sandboxd` 看一眼，它死了任务就全都跑不动"}
    return {"ok": True, "detail": "在（镜像 %s，宿主根 %s）" % (info.get("agent_image"), info.get("host_root"))}

def _bus() -> dict:
    """事件总线的派发计数（旁路订阅，不参与任何决策）。

    为什么要一条：订阅方坏了只会打一行 warning，应用照常跑——这正是「失败静默」。
    `failed` 长期不为 0 说明订阅方在坏；它**不让 /health 变红**（累计值一旦非 0
    会永久 degraded），只把数字摆出来。
    """
    from . import bus

    try:
        s = bus.stats()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"读不到总线计数：{type(exc).__name__}: {exc}"}
    return {"ok": True,
            "detail": "发布 %s / 送达 %s / 派发失败 %s，订阅方 %s 个"
                      % (s.get("published"), s.get("delivered"),
                         s.get("failed"), s.get("subscribers"))}


def _guard() -> dict:
    """每天一次的两条收尾检查（PII 扫描 + 历史逐值）跑到哪一步了。

    为什么不放 CI：Actions 按分钟计费，额度耗尽后 CI 直接不跑，而「没跑」
    在页面上和「通过」长得一样。`scripts/guard.sh` 由宿主 cron 每天跑一次，
    这里只读它写的状态戳：没跑过 / 有失败 / 超过 48 小时没跑，都要看得见。
    """
    stamp = Path(os.environ.get("GUARD_STATE") or "/srv/workspaces/.guard/state.json")
    if not stamp.exists():
        return {"ok": True, "detail": (
            "守卫还没跑过（%s 不在）。装上 cron 后每天一次；`GUARD_STATE` 可改路径" % stamp)}
    try:
        data = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "detail": "状态戳读不出来（%s: %s）" % (type(exc).__name__, exc)}
    at = float(data.get("at") or 0)
    age_h = (time.time() - at) / 3600 if at else 1e9
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else "未知"
    bad = [k for k in ("pii_ok", "history_ok") if not data.get(k)]
    if bad:
        return {"ok": False, "detail": "上次检查（%s）有失败：%s；pii=%s history=%s" % (
            when, "、".join(bad), data.get("pii") or "-", data.get("history") or "-")}
    if age_h > 48:
        return {"ok": False, "detail": "已经 %.0f 小时没跑（阈值 48）；看 cron 或 `scripts/guard.sh`" % age_h}
    return {"ok": True, "detail": "上次 %s 全绿（耗时 %ss；pii=%s history=%s）" % (
        when, data.get("took_seconds"), data.get("pii") or "-", data.get("history") or "-")}


@app.get("/health")
def health() -> dict:
    components = {
        "postgres": _probe(_postgres),
        "redis": _probe(_redis),
        "litellm": _probe(_litellm),
        "templates": _probe(_templates),
        "tiers": _probe(_tiers),
        "worker": _probe(_worker),
        "monitor": _probe(_monitor),
        "scheduler": _probe(_scheduler),
        "schema": _probe(_schema),
        # 运行时记忆：文件被删了插件会静默当「第一次见」，这里让它变成 degraded
        "memory": _probe(_memory),
        # 记忆整理：后台活没人等它，失败的唯一痕迹原本只有 brain 日志里一行
        "digest": _probe(_digest),
        # 语音两条腿：STT 挂了只剩「听不了」，千夏挂了只剩微软音色——两种都不报错
        "stt": _probe(_stt),
        "gsv": _probe(_gsv),
        # 新鲜度也是「在不在工作」：备份没跑、上报断了，容器照样 Up
        "backup": _probe(_backup),
        # 异地那一份：脚本在没配 BUCKET 时会「跳过并返回 0」，只能靠这一条说出来
        "offsite": _probe(_offsite),
        # 讨论区：关掉之后页面照常开、但每轮都 400；在 /health 里写清「是关着」而不是「坏了」
        "intake": _probe(_intake),
        # 沙箱执行器：它死了所有任务阶段都会失败，但 app 自己活着
        "sandbox": _probe(_sandbox),
    # 事件总线：只报计数，不让累计失败把整页染红
    "bus": _probe(_bus),
    # 守卫：PII 与历史逐值两条收尾检查，每天由宿主 cron 跑一次
    "guard": _probe(_guard),
    }
    # bot 的组件由它自己报（`napcat`：登录态、`bot`：最后一次上报）——
    # 名字与探测逻辑都跟着 bot 走，没装 bot 时 `/health` 里就没有这两条。
    # 走 `bot_probe`：能 HTTP 问 bot 容器就走 HTTP，问不到再退回进程内探针，
    # 这样拆镜像（app 里没有 bot 包）之后面板看到的仍是同样的两行。
    for _name, _fn in bot_probe.components(BOT).items():
        components[_name] = _probe(_fn)
    degraded = [name for name, value in components.items() if not value.get("ok")]
    return {
        "status": "ok" if not degraded else "degraded",
        "degraded": degraded,
        "version": _probe(_version)["detail"],
        "components": components,
    }


def _bg_dir() -> Path:
    """背景图落盘目录。

    `web/` 是**打进镜像**的只读副本（实测 PermissionError: '/srv/web/bg.png'），
    所以上传必须落到卷里；`/srv/workspaces` 已经是卷，给它一个子目录。
    """
    d = Path(os.environ.get("BG_DIR") or "/srv/workspaces/.bg")
    d.mkdir(parents=True, exist_ok=True)
    return d


_BG_NO_STORE = {"Cache-Control": "no-store, max-age=0"}


_BG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _bg_items() -> list[dict]:
    """列出可选的背景图：`bg-<name>.<ext>`（上传的）与 `bg.<ext>`（单张旧约定）。"""
    out, seen = [], set()
    for f in sorted(_bg_dir().glob("bg-*.*")):
        stem, ext = f.stem[len("bg-"):], f.suffix.lstrip(".").lower()
        if ext not in ("webp", "jpg", "jpeg", "png", "gif") or not _BG_NAME_RE.match(stem):
            continue
        if stem in seen:
            continue
        seen.add(stem)
        out.append({"name": stem, "file": f.name, "bytes": f.stat().st_size})
    return out


def _bg_pick() -> str:
    return (settings.get("BG_NAME") or "").strip()


def _sniff_image(data: bytes) -> str | None:
    """只认魔数，不信文件名也不信 Content-Type。返回扩展名，不认识就 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    return None


@app.get("/api/config/bg", include_in_schema=False)
def api_bg_items() -> dict:
    """可选背景图清单 + 当前选中的那张。"""
    return {"items": _bg_items(), "picked": _bg_pick(), "legacy": [
        f.name for f in _bg_dir().glob("bg.*") if f.suffix.lstrip(".").lower()
        in ("webp", "jpg", "jpeg", "png", "svg", "gif")
    ]}


@app.post("/api/config/bg", include_in_schema=False)
async def api_upload_bg(request: Request) -> dict:
    """上传一张背景图，落成 `web/bg.<ext>`，并把 `BG_IMAGE` 清空（本地优先）。

    为什么收原始字节而不是 multipart：面板只有这一处收文件，为它引一个表单解析器
    不值得；前端用 `fetch(url, {body: file})` 即可，浏览器会自己带 Content-Type。
    校验只认魔数——扩展名与 Content-Type 都能伪造，文件头不能。
    """
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="超过 8MB：背景图不需要这么大，压一下再传")
    ext = _sniff_image(data)
    if not ext:
        raise HTTPException(status_code=400, detail="只收 PNG / JPEG / WebP / GIF（按文件头判断）")
    d = _bg_dir()
    name = (request.query_params.get("name") or "").strip().lower()
    if name:
        if not _BG_NAME_RE.match(name):
            raise HTTPException(status_code=400, detail="名字只许小写字母/数字/连字符，1–32 位")
        for old in ("webp", "jpg", "jpeg", "png", "gif"):
            (d / f"bg-{name}.{old}").unlink(missing_ok=True)
        target = d / f"bg-{name}.{ext}"
    else:
        for old in ("webp", "jpg", "jpeg", "png", "svg", "gif"):
            (d / f"bg.{old}").unlink(missing_ok=True)
        target = d / f"bg.{ext}"
    target.write_bytes(data)
    # 本地文件优先：不清掉外链，/bg 会一直 302 到旧地址，用户会以为上传没生效
    try:
        settings.set_value("BG_IMAGE", "", actor="panel")
    except Exception:
        pass
    return {"ok": True, "name": target.name, "bytes": len(data), "kind": ext,
            "pick": name or None, "items": _bg_items()}


def _bgv_items() -> list[dict]:
    """列出可选背景视频：`bgv-<name>.<ext>`。"""
    out, seen = [], set()
    for f in sorted(_bg_dir().glob("bgv-*.*")):
        stem, ext = f.stem[len("bgv-"):], f.suffix.lstrip(".").lower()
        if ext not in ("webm", "mp4") or not _BG_NAME_RE.match(stem):
            continue
        if stem in seen:
            continue
        seen.add(stem)
        out.append({"name": stem, "file": f.name, "bytes": f.stat().st_size})
    return out


def _bgv_pick() -> str:
    return (settings.get("BG_VIDEO") or "").strip()


def _sniff_video(data: bytes) -> str | None:
    """只认文件头：WebM 是 EBML（1A 45 DF A3），MP4 第 4 字节起是 ftyp。"""
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "mp4"
    return None


@app.get("/api/config/bgv", include_in_schema=False)
def api_bgv_items() -> dict:
    """可选背景视频清单 + 当前选中项。"""
    return {"items": _bgv_items(), "picked": _bgv_pick()}


@app.post("/api/config/bgv", include_in_schema=False)
async def api_upload_bgv(request: Request) -> dict:
    """上传一段背景视频（原始字节，<= 30MB，只认 WebM/MP4 文件头）。"""
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail="超过 30MB。手机端流量吃不消，先压一版（建议 <= 15MB / 1080p / 20s 循环）",
        )
    ext = _sniff_video(data)
    if not ext:
        raise HTTPException(status_code=400, detail="只收 WebM / MP4（按文件头判断）")
    name = (request.query_params.get("name") or "").strip().lower()
    if not name or not _BG_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="名字只许小写字母/数字/连字符，1-32 位")
    d = _bg_dir()
    for old in ("webm", "mp4"):
        (d / f"bgv-{name}.{old}").unlink(missing_ok=True)
    target = d / f"bgv-{name}.{ext}"
    target.write_bytes(data)
    # 上传即选中：用户刚传的那条就是他想要的
    try:
        settings.set_value("BG_VIDEO", name, actor="panel")
    except Exception:
        pass
    return {"ok": True, "name": name, "file": target.name, "bytes": len(data),
            "kind": ext, "items": _bgv_items()}


@app.delete("/api/config/bgv", include_in_schema=False)
def api_delete_bgv(name: str = "") -> dict:
    """删一条背景视频；删的正是当前选中项时，顺手清空 BG_VIDEO。"""
    name = (name or "").strip().lower()
    if not name or not _BG_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="名字不合法")
    d = _bg_dir()
    removed = []
    for ext in ("webm", "mp4"):
        f = d / f"bgv-{name}.{ext}"
        if f.is_file():
            f.unlink()
            removed.append(f.name)
    if not removed:
        raise HTTPException(status_code=404, detail="没有这条视频")
    if _bgv_pick() == name:
        try:
            settings.set_value("BG_VIDEO", "", actor="panel")
        except Exception:
            pass
    return {"ok": True, "removed": removed, "items": _bgv_items(),
            "picked": _bgv_pick()}


@app.delete("/api/config/bg", include_in_schema=False)
def api_delete_bg(name: str = "") -> dict:
    """删一张背景图；删的正是当前选中项时清空 BG_NAME。"""
    name = (name or "").strip().lower()
    if not name or not _BG_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="名字不合法")
    d = _bg_dir()
    removed = []
    for ext in ("webp", "jpg", "jpeg", "png", "gif"):
        f = d / f"bg-{name}.{ext}"
        if f.is_file():
            f.unlink()
            removed.append(f.name)
    if not removed:
        raise HTTPException(status_code=404, detail="没有这张图")
    if _bg_pick() == name:
        try:
            settings.set_value("BG_NAME", "", actor="panel")
        except Exception:
            pass
    return {"ok": True, "removed": removed, "items": _bg_items(),
            "picked": _bg_pick()}


@app.get("/bgv", include_in_schema=False)
def app_bg_video():
    """背景视频：选中项 → 上传过的 bgv.* → 内置 web/bg.webm|mp4；都没有 404。"""
    url = (settings.get("BG_VIDEO") or "").strip()
    if url.startswith(("http://", "https://")):
        return RedirectResponse(url, status_code=302)
    pick = _bgv_pick()
    if pick and _BG_NAME_RE.match(pick):
        for ext in ("webm", "mp4"):
            f = _bg_dir() / f"bgv-{pick}.{ext}"
            if f.is_file():
                return FileResponse(f, headers=_BG_NO_STORE)
    for name in ("bgv.webm", "bgv.mp4"):
        up = _bg_dir() / name
        if up.is_file():
            return FileResponse(up, headers=_BG_NO_STORE)
    for name in ("bg.webm", "bg.mp4"):
        p = WEB_DIR / name
        if p.is_file():
            return FileResponse(p, headers=_BG_NO_STORE)
    raise HTTPException(status_code=404, detail="没有背景视频")


@app.get("/bg", include_in_schema=False)
def app_bg():
    """背景图：配置里有外链就 302 过去（浏览器直连 CDN/图床），否则用 web/bg.*。"""
    url = (settings.get("BG_IMAGE") or "").strip()
    if url.startswith(("http://", "https://")):
        return RedirectResponse(url, status_code=302)
    pick = _bg_pick()
    if pick and _BG_NAME_RE.match(pick):
        for ext in ("webp", "jpg", "jpeg", "png", "gif"):
            f = _bg_dir() / f"bg-{pick}.{ext}"
            if f.is_file():
                return FileResponse(f, headers=_BG_NO_STORE)
    for name in ("bg.webp", "bg.jpg", "bg.png", "bg.svg"):
        up = _bg_dir() / name
        if up.is_file():
            return FileResponse(up, headers=_BG_NO_STORE)
        p = WEB_DIR / name
        if p.is_file():
            return FileResponse(p)
    raise HTTPException(status_code=404, detail="没有背景图")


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
        # 首页页头也要一条「监控真的在扫」的证据：D7 之后监控线程是独立线程，它死了
        # 卡片墙照样显示上一次的数字——所以把它的心跳挂在每 2 秒一次的状态轮询上。
        monitor_state = monitor.monitor.stats()
    except Exception as exc:  # noqa: BLE001 —— 数据库挂了也要让墙活着，只是全灰
        boxes, decisions, tasks, queue = {}, [], [], {}
        monitor_state = {"alive": False, "scans": 0, "last_scan": None}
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
        "monitor": monitor_state,
    }


# --------------------------------------------------------------- 第 ⑤ 页：配置


class KeyIn(BaseModel):
    """Key 输入的请求体。字段名故意叫 `name`/`value`——环境变量名和它的值，
    而不是 `provider`/`api_key`：页面还不知道你用的是哪家厂商，它只知道
    litellm.yaml 里引用了哪个变量名。
    """

    name: str = Field(..., description="环境变量名，例如 DEEPSEEK_API_KEY")
    value: str = Field(..., description="Key 全文；只写不读，回显一律掩码")


class SwitchIn(BaseModel):
    """运行时开关的写入体。

    只有 `app/settings.WHITELIST` 里的键能写；`actor` 必填（面板传 Access 邮箱），
    因为「谁把自动提交关了」这个问题事后必须能从账本里回答。
    """

    key: str = Field(..., description="开关名，例如 INTAKE_ENABLED")
    value: str = Field("", description="新值；布尔用 1/0，数字键传数字，空串=清空回 env")
    actor: str = Field(..., min_length=1, description="谁改的（写进 decisions）")


class TaskIn(BaseModel):
    title: str = "hello"
    # 任务内容原文。与 title 分开是两个字段各自要装的东西不同：title 进列表一列，
    # brief 进提示词；把需求写进 title 会让列表被撑爆、也让字段名说谎。
    brief: str = ""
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


def _competition_block() -> dict:
    """配置页显示「当前在哪个比赛上提交」：换赛题是部署级开关，页面上要说清。"""
    try:
        cur = competitions.current()
    except competitions.CompetitionError as exc:
        return {"ok": False, "detail": str(exc), "known": []}
    return {
        "ok": True,
        "active": cur["competition"],
        "id_column": cur["id_column"],
        "label_column": cur["label_column"],
        "labels": list(cur["labels"]),
        "daily_submits": competitions.daily_submits(),
        "submits_today": db.submissions_today(cur["competition"]),
        "known": competitions.ids(),
    }


@app.get("/", response_class=HTMLResponse)
def wall(request: Request):
    # 讨论深链的规范地址是 /talk/<id>；老地址 /?talk=<id> 直接 302 过去，
    # 免得同一条讨论有两套入口（两页各渲染一遍，谁改都会忘另一边）。
    talk_q = request.query_params.get("talk")
    if talk_q and talk_q.isdigit():
        return RedirectResponse(f"/talk/{talk_q}", status_code=302)
    """总览页：活体流程图（§9 控制台第 ① 页）。

    服务端只给一个空壳和一个版本号；层、盒子、边由 `/api/registry` 给，
    状态灯每 2 秒从 `/api/activity` 拉。这样「图」和「灯」是两份东西：
    图是静态事实（改 registry.py 才变），灯是运行期事实（有事件就亮）。
    """
    return web.TemplateResponse(request, "index.html", {"version": get_settings().version})


@app.get("/talk.js")
def talk_js():
    """讨论区脚本（从 index.html 抽出），总览页与 /talk 共用。"""
    return FileResponse(WEB_DIR / "talk.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/talk", response_class=HTMLResponse)
def talk_page(request: Request, talk: str = ""):
    """讨论页：不带 id 就是新开一条；带 id 用 /talk/<id>。"""
    return web.TemplateResponse(request, "talk.html", {
        "title": "讨论",
        "summary": ("会话 #" + talk) if talk else "新开一条",
        "talk_id": talk or "",
    })


@app.get("/talk/{talk_id}", response_class=HTMLResponse)
def talk_page_one(request: Request, talk_id: int):
    return web.TemplateResponse(request, "talk.html", {
        "title": "讨论",
        "summary": "会话 #%d" % talk_id,
        "talk_id": str(talk_id),
    })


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
    # §3.11 的四道线：这一块**不在本进程里算**，读的是网关的团队账本。
    # 读不到就把错误原样带回去 —— 页面显示「读不到」比显示一个 0% 强得多。
    try:
        budget = keys.state()
    except Exception as exc:  # noqa: BLE001
        budget = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "tiers": tiers,
        "providers": gateway.configured(),
        "templates": _template_rows(),
        "gates": gates,
        "gateway_reload": gateway.RELOAD_HINT,
        "env_path": str(gateway.ENV_PATH),
        "litellm_yaml": str(gateway.LITELLM_YAML),
        "budget": budget,
        "competition": _competition_block(),
        # 运行时开关：白名单内的非密钥项，值 + 来源（库 / .env / 默认）。
        # 密钥不在这张表里，面板只显示「已设置」。
        "switches": settings.snapshot(),
        # 这台机器现在能承受多少活：并行池的默认值就取这里的 suggested_workers。
        "runtime": runtimemod.facts(),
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


@app.put("/api/config/switch")
def api_set_switch(body: SwitchIn) -> dict:
    """改一个运行时开关（库优先、env 兜底）。

    为什么这里**不重启容器**、也不写 `.env`：以前改一个开关要 ssh 上去编辑文件再
    `up -d`，而重启 app 会把正在跑的任务判成「进程重启中断」。搬进库之后，改一行、
    下一次读就生效。

    `actor` 必填，并且同时记一条 `decisions(kind=config)`——「谁把自动提交关了」
    必须能从账本里回答。密钥类永远不在白名单里。
    """
    actor = body.actor.strip()
    try:
        row = settings.set_value(body.key.strip(), body.value, actor)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"写不进账本：{type(exc).__name__}: {exc}") from exc
    try:
        db.add_decision(
            "config",
            actor,
            f"把 {row['key']} 改成 {row['value'] or '（清空）'}",
            payload={"key": row["key"], "value": row["value"]},
        )
    except Exception:  # noqa: BLE001
        # 记账失败不回滚开关：开关已经生效，回滚反而让人以为没改。
        pass
    return {"ok": True, "switch": {"key": row["key"], "value": row["value"], "updated_by": actor}}


@app.get("/api/templates")
def api_templates() -> dict:
    """模板清单，给总览页那个「建任务」下拉用。

    与 `/api/config` 里的 `templates` 是同一份，但**不跟着它一起读网关**：
    提交任务不需要知道档位绑到了哪个模型，把这个页面绑到网关的可用性上，
    只会让网关抖一下的时候连任务都建不了。模板加载失败照旧不抛（`error` 字段），
    否则一个坏模板会让整个下拉消失。
    """
    return {"ok": True, "templates": _template_rows()}


@app.post("/api/tasks")
def api_create_task(body: TaskIn) -> dict:
    """建一个任务：标题 + 内容原文 + 模板。

    模板不存在就 400，**不把脏行写进队列**：队列里出现一行 template 指不到的
    任务，worker 要么崩、要么得自己写一套容错，两条路都比在这里挡下来差。

    入队时就把**第一个阶段**和**总预算**写死进任务行。不是缓存——是那一刻的判断：
    之后模板被改了，已经在队列里的任务应当继续按它入队时的样子跑完，
    否则「这个任务当初按什么跑的」就没有答案了。
    """
    title = body.title.strip() or "hello"
    brief = body.brief.strip()
    try:
        doc = templates.load_template(body.template)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"模板不可用：{type(exc).__name__}: {exc}") from exc
    stages = doc.get("stages") or []
    if not stages:
        raise HTTPException(400, f"模板 {doc['id']} 里没有阶段，任务跑不起来")
    budget = float((doc.get("budget") or {}).get("usd") or 0.0)
    try:
        task = db.create_task(
            title, brief=brief, template=doc["id"], stage=stages[0]["id"], budget_usd=budget
        )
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
    # 提交记录跟着任务一起给：页面上「交过几次、成没成」来自这张表，
    # 单独再拉一次会让首屏多一个空窗期。
    try:
        detail["submissions"] = db.list_submissions(task_id)
    except Exception:  # noqa: BLE001 - 表还没建时不该让任务页 500
        detail["submissions"] = []
    # P4 家谱：父任务、子任务、依赖。读失败也不该让整页 404——这时候页面还能
    # 展示这个任务自己的执行记录，比整页报错有用。
    try:
        detail["children"] = db.children(task_id)
    except Exception:  # noqa: BLE001
        detail["children"] = []
    try:
        pid = (detail.get("task") or {}).get("parent_id")
        detail["parent"] = db.get_task(pid) if pid else None
    except Exception:  # noqa: BLE001
        detail["parent"] = None
    # 「各阶段花费」加一条对账：本系统记的 `runs.cost_usd` 与网关 spend logs 的差额。
    # 差额恒为正且随调用次数增长时是漏记；为负说明网关那边有本系统不知道的消费
    # （别的手工调用、别的租户 key）。两者都读不到时给 None，页面就不画这一行。
    try:
        local = db.spend_by_task(task_id)
        # 网关 `/spend/logs` 默认只回今天：按任务创建日往前拉，否则隔夜任务一律显示成
        # 「网关 0 / 差额 -X」——那不是漏记，是我们自己只问了今天。
        created = str((db.get_task(task_id) or {}).get("created_at") or "")[:10]
        gw = monitor.gateway_spend_by_task(task_id, since=created or None)
        if gw and gw.get("ok"):
            calls = int(gw.get("calls") or 0)
            gw_usd = gw.get("usd") if calls else None   # 0 次调用 ≠ 网关记了 0 元
            detail["spend"] = {
                "local_usd": local["total_usd"],
                "gateway_usd": (round(float(gw_usd), 6) if gw_usd is not None else None),
                "calls": calls,
                "diff_usd": (round(float(gw_usd) - local["total_usd"], 6)
                             if gw_usd is not None else None),
                "reason": gw.get("reason"),
            }
        else:
            detail["spend"] = {"local_usd": local["total_usd"], "gateway_usd": None,
                               "calls": None, "diff_usd": None,
                               "reason": (gw or {}).get("detail") or "gateway_unreachable"}
    except Exception:  # noqa: BLE001 —— 对账坏了不该让任务页 500
        detail["spend"] = None
    return {"ok": True, "stages": stages, **detail}


class SubmitIn(BaseModel):
    """请求把任务产物交到比赛平台。

    `dry_run` 默认 True：真交是不可撤销的外部动作，必须由调用方显式说「不是预演」，
    再叠一层部署侧的 `SUBMIT_ENABLED=1`。两层都是刻意的——一层是「这个人想交」，
    另一层是「这台机器允许交」。
    """

    actor: str = Field(..., min_length=1, description="谁让它交的")
    reason: str = Field("", description="为什么交；写清对照关系更好")
    dry_run: bool = Field(True, description="True = 只登记不发送")


@app.post("/api/task/{task_id}/submit")
def api_submit(task_id: int, body: SubmitIn, request: Request) -> dict:
    """提交一次（E2）。配额与前置条件在 `app/submit.py` 里，这里只做身份与透传。"""
    actor = _actor(request, body.actor)
    try:
        return submitmod.submit(task_id, actor=actor, reason=body.reason, dry_run=body.dry_run)
    except submitmod.SubmitError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/task/{task_id}/submissions")
def api_submissions(task_id: int) -> dict:
    return {"ok": True, "items": db.list_submissions(task_id)}


@app.post("/api/task/{task_id}/scores")
def api_task_scores(task_id: int) -> dict:
    """拉一次榜单回填分数。只读平台、只写 `lb_score`，不占提交配额。"""
    try:
        return submitmod.refresh_scores(task_id)
    except submitmod.SubmitError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


class ApproveIn(BaseModel):
    """批准或驳回一个等着的任务。

    `actor` 必填：`decisions` 账本存在的意义就是「谁决定的」，一个匿名的批准
    在事后无法和「系统自己放行」区分开。
    """

    actor: str = Field(..., min_length=1, description="谁做的这个决定")
    reason: str = Field("", description="为什么；驳回时尤其要写，否则下一个修的人只能猜")


@app.post("/api/task/{task_id}/approve")
def api_approve(task_id: int, body: ApproveIn, request: Request) -> dict:
    """批准。结局取决于它在等什么（见 `_resolve`）：

    - 阶段出口的人工确认（`human:HG#`）：阶段已经过门禁，前进到下一阶段；
    - 阶段内部卡住（门禁没过 / 评审高风险 / 预算用完）：**从同一个阶段重跑**。

    后者不是「跳过这个阶段」——那样门禁和人都白做了；也不是「直接进下一阶段」——
    这个阶段还没产出通过门禁的东西。让 worker 重跑一遍是唯一诚实的选项。
    """
    body = body.model_copy(update={"actor": _actor(request, body.actor)})
    return _resolve(task_id, body, status="queued", kind="approve",
                    note="人批准了卡住的阶段，任务回到队列")


@app.post("/api/task/{task_id}/reject")
def api_reject(task_id: int, body: ApproveIn, request: Request) -> dict:
    """驳回：判死这个任务。

    刻意不是「再跑一次」——驳回的意思是人已经看过产出并且不接受，再跑一次只会得到
    同一类东西。要重来就新建一个任务，这样账本上「旧的那个为什么停」不会被覆盖。
    """
    body = body.model_copy(update={"actor": _actor(request, body.actor)})
    return _resolve(task_id, body, status="failed", kind="reject",
                    note="人驳回了卡住的阶段，任务就地终止")


class RerunIn(BaseModel):
    """让一个已经判死的任务从某个阶段重跑。

    `actor` 与 `reason` 都进 `decisions` 账本：重跑会再花一次钱，事后必须能回答
    「是谁、为什么让它再花一次」。
    """

    actor: str = Field(..., min_length=1, description="谁做的这个决定")
    reason: str = Field("", description="为什么重跑")
    stage: str = Field(..., min_length=1, description="从这个阶段开始重跑")


@app.post("/api/task/{task_id}/rerun")
def api_rerun(task_id: int, body: RerunIn, request: Request) -> dict:
    """失败/取消/阻塞的任务，指定一个阶段放回队列。

    刻意不复用 `/approve`：批准问的是「这个卡住的阶段要不要再跑一次」（任务本身还活着），
    重跑问的是「这个任务已经判死了，从哪一阶段再来」（前面阶段的产物仍在工作区里，
    不清空——模型能看到上一版自己写的东西，修起来比从零开始更容易）。
    """
    actor = _actor(request, body.actor)
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 #{task_id} 不存在")
    if task["status"] not in ("failed", "cancelled", "blocked"):
        raise HTTPException(
            status_code=409,
            detail=f"只有 failed / cancelled / blocked 的任务能重跑，现在是 {task['status']}",
        )
    doc = templates.load_template(task["template"])
    ids = [s["id"] for s in (doc.get("stages") or [])]
    if body.stage not in ids:
        raise HTTPException(
            status_code=400,
            detail=f"模板 {task['template']} 里没有阶段 {body.stage}；可选：{', '.join(ids)}",
        )
    reason = kill.stop_reason(task_id, body.stage)
    if reason:
        raise HTTPException(
            status_code=409,
            detail=f"这个任务还有生效的急停旗子（{reason}），先恢复再重跑",
        )
    if not db.rerun_stage(task_id, body.stage):
        # 走到这里只剩两种情况：状态在两次读之间被改了，或任务刚被另一个会话
        # 放回队列。把「现在到底是什么状态」说出来——只说「变了」等于让人重刷猜。
        now_status = (db.get_task(task_id) or {}).get("status")
        raise HTTPException(
            status_code=409,
            detail=f"没能放回队列：现在是 {now_status}（只有 failed/cancelled/blocked 能重跑）",
        )
    note = f"人让任务从「{body.stage}」重跑" + (f"：{body.reason}" if body.reason else "")
    db.add_decision("retry", actor, note, task_id=task_id, stage=body.stage)
    db.add_event("task.rerun", task_id=task_id, box="KS", stage=body.stage, actor=actor)
    return {"ok": True, "task_id": task_id, "stage": body.stage, "status": "queued"}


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

    # 父任务已经落终态的子任务不许被救回（#3885）：
    # 子任务当时是 cancelled，`settle_parent` 据此把父任务收口成 failed；
    # 之后人工批准把子任务放回队列，父任务却没有任何路径重新打开——
    # 于是面板上出现「子任务在跑、父任务已判死」。
    # 先禁掉这条路径，比「救回时重开父任务」简单，也不会让父任务的结论反复横跳。
    parent_id = task.get("parent_id")
    if kind == "approve" and parent_id:
        parent = db.get_task(int(parent_id)) or {}
        if (parent.get("status") or "") in ("done", "failed", "cancelled"):
            raise HTTPException(
                409,
                f"父任务 #{parent_id} 已经 {parent.get('status')}；"
                f"先处理父任务（新建一个任务重跑），别把子任务单独救回来——"
                f"否则会出现「孩子在跑、爹已判死」的状态。",
            )

    waiting = task.get("waiting_approval") or ""
    stage = None
    if kind == "approve" and waiting.startswith("human:"):
        try:
            doc = templates.load_template(task.get("template") or "default")
            # P4：子任务只跑 `stage_scope` 里那几段，「下一阶段」必须在这个范围内找。
            # 越界推进不会报错，而是**重跑当前阶段**：worker 里
            # `ids.index(task["stage"]) if in ids else 0` 会把越界阶段归零，于是
            # design 批一次、跑一次、再批一次……#661 就这么把 4 × $0.006 花在同一个
            # design 上，最后撞上 `run_id` 未赋值的崩溃。
            scope = [s for s in (task.get("stage_scope") or []) if s]
            all_ids = templates.stage_ids(doc)
            ids = [sid for sid in all_ids if sid in scope] if scope else all_ids
            if not task.get("stage"):
                # 还没进任何阶段就停在 human:* 的任务（典型是规划者还没跑、
                # 或者规划要人先确认）。此时「下一阶段」就是范围内第一阶段；
                # 以前这里拿 None 去查 next_stage_id，直接抛 409，/v1 的批准
                # 永远过不去（#3143 就是这个形状），而面板走的是另一条判定。
                next_id = ids[0] if ids else None
            else:
                if scope and task["stage"] not in ids:
                    raise templates.TemplateError(
                        f"阶段 {task['stage']} 不在本任务的 stage_scope {scope} 里")
                i = ids.index(task["stage"])
                next_id = ids[i + 1] if i + 1 < len(ids) else None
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


# ------------------------------------------------------- 第 ⑥ 页：交付物（DOC1–DOC8）


@app.get("/deliverables", response_class=HTMLResponse)
def deliverables_page(request: Request):
    """第 ⑥ 页：已跑完的任务与它们的八份交接文档。"""
    return web.TemplateResponse(
        request, "deliverables.html", {"version": get_settings().version}
    )


@app.get("/api/deliverables")
def api_deliverables() -> dict:
    try:
        return {"ok": True, "tasks": db.done_tasks(), "docs": docs.DOCS}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


@app.post("/api/task/{task_id}/docs")
def api_render_docs(task_id: int) -> dict:
    """重新渲染交接文档。

    存在的理由：文档是状态的投影，而状态会在文档生成之后继续变（人批准了、
    急停恢复了、监控又报了一条）。没有这个入口，想看最新的就只能重跑一遍任务——
    那要花钱，而且会改掉状态本身。
    """
    try:
        written = docs.store(task_id)
    except docs.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"渲染失败：{type(exc).__name__}: {exc}") from exc
    return {"ok": True, "task_id": task_id, "written": written}


@app.get("/api/task/{task_id}/jsonl")
def api_task_jsonl(task_id: int) -> PlainTextResponse:
    """整条任务的 JSONL 导出（规格 L451：第 ⑥ 页要有 JSONL 下载）。

    一行一条记录，用 `_type` 区分。不嵌套：嵌套的结构导出去以后，别人要用
    pandas 读就得先展开，而展开规则只有我们知道。
    """
    try:
        detail = db.task_detail(task_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读任务失败：{type(exc).__name__}: {exc}") from exc
    if detail is None:
        raise HTTPException(404, f"没有任务 {task_id}")

    lines: list[str] = []
    for key, rows in detail.items():
        items = rows if isinstance(rows, list) else [rows]
        for row in items:
            lines.append(json.dumps({"_type": key, **row}, ensure_ascii=False, default=str))
    body = "\n".join(lines) + "\n"
    return PlainTextResponse(
        body,
        headers={"Content-Disposition": f'attachment; filename="task-{task_id}.jsonl"'},
    )


# ------------------------------------------------------------------ 评测（D9）


class AbIn(BaseModel):
    """A/B 裁判的入参。`task_id` + `stage` 指到「同一阶段有 ≥2 份文档」的地方。"""

    task_id: int
    stage: str


class HumanIn(BaseModel):
    """人工基线：人做同样的活花了多久 / 多少钱。两个都空就等于什么也没记。"""

    minutes: float | None = Field(None, ge=0)
    cost_usd: float | None = Field(None, ge=0)


@app.get("/api/eval")
def api_eval(limit: int = 10) -> dict:
    """评测报告：最近 N 个真的跑过阶段的历史任务 ＋ 汇总。

    读账本，不跑任务：跑出来的结果不可重复，而这台机器上已经有二十多次真实执行。
    """
    try:
        rep = evalmod.report(limit=max(1, min(100, limit)))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, **rep}


@app.get("/api/eval/pairs")
def api_eval_pairs(limit: int = 3) -> dict:
    """能拿去做 A/B 的位置（同一任务同一阶段有 ≥2 份文档）。不花钱。"""
    try:
        got = evalmod.pairs(limit=max(1, min(20, limit)))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "pairs": [
            {"task_id": p["task_id"], "stage": p["stage"], "n": p["n"],
             "first_id": p["first"]["id"], "last_id": p["last"]["id"]}
            for p in got
        ],
    }


@app.post("/api/eval/ab")
def api_eval_ab(body: AbIn) -> dict:
    """跑一次盲 A/B。**这一步会花钱**（一次判断器调用，约 $0.002），所以是 POST。"""
    try:
        got = evalmod.pairs(limit=50)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读文档失败：{type(exc).__name__}: {exc}") from exc
    pair = next(
        (p for p in got if p["task_id"] == body.task_id and p["stage"] == body.stage), None
    )
    if pair is None:
        raise HTTPException(404, f"任务 {body.task_id} 的 {body.stage} 阶段没有两份以上文档可比")
    detail = db.task_detail(body.task_id) or {}
    title = ((detail.get("task") or {}).get("title") or "")
    try:
        got_ab = evalmod.ab(pair, title=title)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"判断器调用失败：{type(exc).__name__}: {exc}") from exc
    return {"ok": True, **got_ab}


@app.post("/api/run/{run_id}/human")
def api_run_human(run_id: int, body: HumanIn) -> dict:
    """记一次人工基线（规格 L385 决策 C）。

    这个系统不会替人干活，所以这一列只能由人填；填不上时评测报告显示「缺」，
    而不是 0。
    """
    try:
        changed = db.set_human_effort(run_id, minutes=body.minutes, cost_usd=body.cost_usd)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"写不进账本：{type(exc).__name__}: {exc}") from exc
    if not changed:
        raise HTTPException(409, f"run {run_id} 没有改动（不存在，或者两个字段都是空的）")
    return {"ok": True, "run_id": run_id}


@app.post("/api/task/{task_id}/human")
def api_task_human(task_id: int, body: HumanIn) -> dict:
    """按任务记人工基线（规格 L385 决策 C，页面上的「人工投入」）。

    口径是**一个任务记一次**，挂在它最后一次调用上：人做完审批或复盘，记下「同样的活
    我自己要花多久/多少钱」。按阶段逐条记会逼人猜每次调用的分摊，记出来的数不会比这个更真。
    没有 run 的任务直接拒——把数字挂到一个不存在的执行上，比不记更糟。
    """
    try:
        run_id = db.last_run_id(task_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读不到任务的调用记录：{type(exc).__name__}: {exc}") from exc
    if run_id is None:
        raise HTTPException(409, f"任务 {task_id} 还没有任何阶段运行过，没法记人工投入")
    try:
        changed = db.set_human_effort(run_id, minutes=body.minutes, cost_usd=body.cost_usd)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"写不进账本：{type(exc).__name__}: {exc}") from exc
    if not changed:
        raise HTTPException(409, "分钟和金额都是空的，等于什么也没记")
    return {"ok": True, "task_id": task_id, "run_id": run_id}


# ------------------------------------------------------------- 第 ④ 页：监控面板


@app.get("/monitor", response_class=HTMLResponse)
def monitor_page(request: Request):
    """第 ④ 页：监控面板（MON1–MON8）。

    和其它几页同一套做法：空壳 ＋ 2 秒轮询。这一页有个额外的要求——它必须能显示
    「监控自己是否活着」（`scanner` 的扫描轮次与最近一次时间），
    否则一个停摆的监控面板会长得和正常的一模一样。
    """
    return web.TemplateResponse(request, "monitor.html", {"version": get_settings().version})


def _daily_budget() -> dict:
    """日预算闸门的两个数字。读不到库只影响展示，不影响闸门本身。"""
    out = {"spend": None, "limit": settings.as_float("DAILY_BUDGET_USD", 0.0)}
    try:
        out["spend"] = db.today_spend()
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out

@app.get("/api/monitor")
def api_monitor() -> dict:
    """页面 ④ 的数据源：一份数字 ＋ 最近的告警 ＋ 网关自报的额度。"""
    try:
        numbers = db.monitor_numbers()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "detail": f"读监控数字失败：{type(exc).__name__}: {exc}",
            "numbers": {},
            "alerts": [],
            "daily_budget": {},
            "scanner": scanner.stats(),
        }
    try:
        alerts = db.recent_alerts(20)
    except Exception as exc:  # noqa: BLE001
        alerts = []
        numbers["alerts_error"] = f"{type(exc).__name__}: {exc}"
    # 日预算闸门（D）的状态：它把任务拦在队列里时，面板上必须能看见
    # 「今天花了多少 / 上限多少」，否则和「worker 卡死」长得一模一样。
    try:
        signals = db.recent_signals(20)
    except Exception as exc:  # noqa: BLE001 - 007 迁移没跑时页面照常显示
        signals = []
        numbers["signals_error"] = f"{type(exc).__name__}: {exc}"
    return {
        "ok": True,
        "daily_budget": _daily_budget(),
        "numbers": numbers,
        "alerts": alerts,
        # 升级链的账：哪一层接手、做了什么、有没有真动手。没这一块，
        # 「系统自己重试了」和「没人管」在页面上长得一模一样。
        "signals": signals,
        "scanner": scanner.stats(),
        "notify": notify.state(),
        # M3.12：聊天是走 app 内那个单轮接口，还是转给了 DSH 那个大脑。
        # 灰度期间必须能一眼看出来——「它答得不像人」和「它压根没被接上」是两回事。
        "brain": BOT.brain_state() if BOT is not None else {"ok": False, "detail": "没装 bot"},
        # 今天（北京时间）按来源分：私聊/群聊/主动开口各几条、多少 token、多慢。
        # 数据在 brain 那边落盘（timing.jsonl），这里只转发——重启不丢才有累计可言。
        "today": BOT.timing(1) if BOT is not None else {},
        "limits": {
            "loop": monitor.LOOP_LIMIT,
            "fail_streak": monitor.FAIL_STREAK_LIMIT,
            "slow_ms": monitor.SLOW_MS,
            "stall_minutes": monitor.STALL_MINUTES,
            "cost_warn_usd": monitor.COST_WARN_USD,
            "silence_minutes": monitor.SILENCE_MINUTES,
            # 主动开口一天最多几条：来自人格包 `persona/pack.json` 的 proactive.perDay
            #（env BOT_PROACTIVE_DAILY 显式设了就以 env 为准）。面板要能看见这个数，
            # 否则「今天为什么没主动说话」永远是个谜。
            "daily_limit": BOT.daily_limit() if BOT is not None else 0,
        },
    }

@app.get("/api/backup")
def api_backup() -> dict:
    """最近几份备份（M3.10）。

    备份是宿主上的 `scripts/backup.sh` 写的（`/root/backups`），容器里看不到，
    所以 compose 把那个目录**只读**挂进来。读不到就说读不到：一份都没有的时候
    「备份正常」和「cron 从来没跑过」长得一模一样，那正是这条要防的。
    """
    directory = os.environ.get("BACKUP_DIR", "/srv/backups")
    rows = []
    try:
        for path in Path(directory).iterdir():
            if path.is_file():
                st = path.stat()
                rows.append({"name": path.name, "mb": round(st.st_size / 1048576, 1),
                             "ts": datetime.fromtimestamp(st.st_mtime).isoformat()})
    except FileNotFoundError:
        return {"ok": False, "dir": directory,
                "detail": "目录不存在——宿主上还没备份过，或者没挂进来"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "dir": directory, "detail": f"{type(exc).__name__}: {exc}"}
    rows.sort(key=lambda r: r["ts"], reverse=True)
    return {"ok": True, "dir": directory, "count": len(rows), "files": rows[:5]}


@app.get("/metrics")
def metrics() -> PlainTextResponse:
    """Prometheus 文本格式（D7）。

    `/metrics` 和页面 ④ 读同一份 `db.monitor_numbers()`：两处各自算一遍的话，
    「面板上 3 个在跑、指标里 2 个」这种对话会反复发生。
    """
    try:
        numbers = db.monitor_numbers()
    except Exception as exc:  # noqa: BLE001
        # 指标端点是给 Prometheus 刮的。它 200 + 一条 UP=0 比 500 有用：
        # 500 会让刮取失败，而失败只告诉你「抓不到」，不告诉你「数据库连不上」。
        return PlainTextResponse(f"# wat 读数字失败：{type(exc).__name__}: {exc}\nwat_up 0\n")
    extra = {
        "up": 1,
        "worker_alive": 1 if worker.stats()["alive"] else 0,
        "monitor_alive": 1 if scanner.stats()["alive"] else 0,
        "monitor_scans": scanner.stats()["scans"],
    }
    return PlainTextResponse(monitor.metrics_text(numbers, extra))

# ------------------------------------------------------------------ D7 紧急终止
# 规格 L79 / L451 的第 ⑦ 页：四层作用域 ＋ 恢复入口。页面本身不判断任何东西，
# 判据都在 app/kill.py 里——这里只做「收参数、转成一句话、报错变 400」。


@app.get("/kill", response_class=HTMLResponse)
def kill_page(request: Request):
    """第 ⑦ 页：急停与恢复。"""
    return web.TemplateResponse(request, "kill.html", {"version": get_settings().version})


@app.get("/api/kill")
def api_kill() -> dict:
    """生效中的旗子 ＋ 历史 ＋ 每个作用域要填什么。"""
    try:
        state = kill.state()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"读终止记录失败：{type(exc).__name__}: {exc}",
                "active": [], "history": []}
    return {"ok": True, **state, "help": kill.SCOPE_HELP}


class KillIn(BaseModel):
    scope: str = Field(..., description="task / branch / project / system")
    target: str | None = Field(None, description="task → 任务 id；branch → 阶段名")
    actor: str = Field(..., min_length=1)
    reason: str = Field("", description="为什么要停")


@app.post("/api/kill")
def api_kill_switch(body: KillIn, request: Request) -> dict:
    try:
        result = kill.cancel(scope=body.scope, target=body.target,
                             actor=_actor(request, body.actor), reason=body.reason)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/kill/{cancel_id}/resume")
def api_kill_resume(cancel_id: int, body: ApproveIn, request: Request,
                    also_requeue: bool = False) -> dict:
    """撤旗。v0.4.2 起默认不动任务状态，`?also_requeue=true` 才顺带回队。"""
    try:
        result = kill.resume(cancel_id, actor=_actor(request, body.actor),
                             also_requeue=also_requeue)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/kill/{cancel_id}/requeue")
def api_kill_requeue(cancel_id: int, body: ApproveIn, request: Request) -> dict:
    try:
        result = kill.requeue(cancel_id, actor=_actor(request, body.actor))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"ok": True, **result}


# ------------------------------------------------------------------ D11 日程（⑧）
# 规格 §3.7 / §9 的第 ⑧ 页。页面不判断任何时间：下一次触发时刻由
# `app/scheduler.py:next_run()` 这个纯函数算，这里只做「收参数 → 校验 → 落表 → 记账」。

TIMEZONES = (
    "Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore", "Europe/London",
    "America/New_York", "UTC",
)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _schedule_form() -> dict:
    """page 的静态部分：模板名、时区、触发方式。和 `/api/config` 一样不抛。"""
    try:
        template_names = templates.list_templates()
    except Exception:  # noqa: BLE001 —— 模板坏了不该让第 ⑧ 页 500
        template_names = ["default"]
    return {
        "templates": template_names,
        "timezones": list(TIMEZONES),
        "triggers": [
            {"id": "cron", "label": "cron（五个字段，本地时区）", "example": "0 2 * * *"},
            {"id": "interval", "label": "固定间隔（90s / 30m / 2h，最小 60 秒）", "example": "2h"},
        ],
    }


def _schedule_row(schedule_id: int) -> dict:
    for row in db.list_schedules():
        if row["id"] == schedule_id:
            return row
    raise HTTPException(404, f"没有这条日程：#{schedule_id}")


def _check_schedule(body: "ScheduleIn") -> dict:
    """把表单校验成「能落表的一行」。错误信息直接给人看。"""
    if not NAME_RE.match(body.name or "") or len(body.name) > 60:
        raise HTTPException(400, "名字要匹配 ^[a-z0-9][a-z0-9_-]*$、不超过 60 字符")
    if not (body.title or "").strip():
        raise HTTPException(400, "标题不能为空：它是任务列表里显示的那一句")
    try:
        doc = templates.load_template(body.template)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"模板不可用：{type(exc).__name__}: {exc}") from exc
    if not (doc.get("stages") or []):
        raise HTTPException(400, f"模板 {doc['id']} 里没有阶段，日程建出来的任务跑不起来")
    try:
        schedmod.validate(body.trigger, body.expr, body.timezone)
        first = schedmod.next_run(body.trigger, body.expr, body.timezone)
    except ScheduleError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"template": doc["id"], "next_run_at": first}


class ScheduleIn(BaseModel):
    """新建一条日程的请求体。

    `actor` 必填的理由和审批一样：decisions 账本要能回答「谁让这条日程每周跑」。
    """

    name: str = Field(..., description="脚本名；^[a-z0-9][a-z0-9_-]*$，唯一")
    title: str = Field(..., description="任务标题，也是列表里显示的那一句")
    brief: str = Field("", description="任务内容原文，进提示词")
    template: str = Field("default", description="用哪个模板跑")
    trigger: str = Field("cron", description="cron / interval")
    expr: str = Field(..., description="cron 五字段，或 90s / 30m / 2h")
    timezone: str = Field("Asia/Shanghai", description="cron 按哪个时区读")
    enabled: bool = Field(True, description="建好就启用")
    max_concurrent: int = Field(1, ge=1, le=5, description="同时在跑几条就跳过本次")
    misfire_grace_sec: int = Field(300, ge=0, le=86400, description="晚多久还算准时")
    actor: str = Field(..., min_length=1, description="谁建的")


class ScheduleToggleIn(BaseModel):
    enabled: bool
    actor: str = Field(..., min_length=1)


@app.get("/schedule", response_class=HTMLResponse)
def schedule_page(request: Request):
    """第 ⑧ 页：日程管理。"""
    return web.TemplateResponse(request, "schedule.html", {"version": get_settings().version})


@app.get("/api/schedules")
def api_schedules() -> dict:
    """列表 ＋ 表单的静态部分 ＋ 线程心跳。

    读失败也返 200：页面自己把错误画在横幅里，比整页 500 好判断。
    """
    try:
        rows = db.list_schedules()
        counts = db.schedule_counts()
        running = db.schedule_running_counts()
        ok, detail = True, "ok"
    except Exception as exc:  # noqa: BLE001
        rows, counts, running = [], {"total": 0, "enabled": 0, "today": 0}, {}
        ok, detail = False, f"读日程失败：{type(exc).__name__}: {exc}"
    for row in rows:
        try:
            row["describe"] = schedmod.describe(row["trigger"], row["expr"], row["timezone"])
        except ScheduleError:
            row["describe"] = f"{row['trigger']} {row['expr']}（算不出来）"
        row["running_tasks"] = running.get(row["id"], 0)
    # 正在跑的那几条排最上面：一张「下次」的表，先回答「现在谁在动」。
    rows.sort(key=lambda r: (r["running_tasks"], r["id"]), reverse=True)
    return {
        "ok": ok,
        "detail": detail,
        "schedules": rows,
        "form": _schedule_form(),
        "stats": scheduler.stats(),
        "counts": counts,
    }


@app.post("/api/schedules")
def api_create_schedule(body: ScheduleIn, request: Request) -> dict:
    actor = _actor(request, body.actor)
    checked = _check_schedule(body)
    try:
        created = db.create_schedule(
            name=body.name,
            title=body.title.strip(),
            brief=body.brief,
            template=checked["template"],
            trigger=body.trigger,
            expr=body.expr.strip(),
            timezone_name=body.timezone,
            enabled=body.enabled,
            misfire_grace_sec=body.misfire_grace_sec,
            max_concurrent=body.max_concurrent,
            next_run_at=checked["next_run_at"] if body.enabled else None,
            created_by=actor,
        )
    except (ScheduleError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 —— 唯一约束冲突也在这一类
        raise HTTPException(409, f"没建成：{type(exc).__name__}: {exc}") from exc
    db.add_event("schedule.create", box="SCH", schedule_id=created["id"], name=body.name)
    db.add_decision("schedule", actor, f"新建日程「{body.name}」",
                    schedule_id=created["id"], next_run_at=str(checked["next_run_at"]))
    return {"ok": True, **created}


@app.put("/api/schedules/{schedule_id}")
def api_update_schedule(schedule_id: int, body: ScheduleIn, request: Request) -> dict:
    """改一条日程。与新建同一套校验，区别只在「下次」按新表达式现算。

    改表达式后必须立刻重算 `next_run_at`：否则页面上写着 02:00，而线程还按旧时刻走，
    表现和「日程没生效」一模一样。暂停中的日程不填 next（关着的一条没有「下次」）。
    """
    actor = _actor(request, body.actor)
    row = _schedule_row(schedule_id)
    checked = _check_schedule(body)
    following = checked["next_run_at"] if body.enabled else None
    changed = db.update_schedule(
        schedule_id,
        name=body.name,
        title=body.title.strip(),
        brief=body.brief,
        template=checked["template"],
        trigger=body.trigger,
        expr=body.expr.strip(),
        timezone_name=body.timezone,
        enabled=body.enabled,
        misfire_grace_sec=body.misfire_grace_sec,
        max_concurrent=body.max_concurrent,
        next_run_at=following,
    )
    if not changed:
        raise HTTPException(409, "保存时这条日程已经不在了")
    db.add_event("schedule.update", box="SCH", schedule_id=schedule_id, name=body.name)
    db.add_decision("schedule", actor, f"修改日程「{body.name}」",
                    schedule_id=schedule_id, next_run_at=str(following))
    return {"ok": True, "id": schedule_id,
            "next_run_at": following.isoformat() if following else None}


@app.post("/api/schedules/{schedule_id}/toggle")
def api_toggle_schedule(schedule_id: int, body: ScheduleToggleIn, request: Request) -> dict:
    actor = _actor(request, body.actor)
    row = _schedule_row(schedule_id)
    if bool(row["enabled"]) == body.enabled:
        raise HTTPException(409, f"日程「{row['name']}」已经{'启用' if body.enabled else '暂停'}")
    try:
        following = schedmod.next_run(row["trigger"], row["expr"], row["timezone"]) if body.enabled else None
    except ScheduleError as exc:
        # 恢复失败时保持暂停并把原因写回表：一条「启用着但没有下次」的日程
        # 会安静地永不触发，比报错更难发现。
        db.set_schedule_enabled(schedule_id, False, None, error=str(exc))
        raise HTTPException(409, f"恢复不了：{exc}（日程保持暂停）") from exc
    db.set_schedule_enabled(schedule_id, body.enabled, following)
    db.add_event("schedule.toggle", box="SCH", schedule_id=schedule_id, enabled=body.enabled)
    db.add_decision("schedule", actor,
                    f"{'启用' if body.enabled else '暂停'}日程「{row['name']}」",
                    schedule_id=schedule_id, next_run_at=str(following))
    return {"ok": True, "id": schedule_id, "enabled": body.enabled,
            "next_run_at": following.isoformat() if following else None}


@app.post("/api/schedules/{schedule_id}/run")
def api_run_schedule(schedule_id: int, body: ApproveIn, request: Request) -> dict:
    """立即触发一次（事件账本记成一次人工推到队首，不是「改时间」）。"""
    actor = _actor(request, body.actor)
    row = _schedule_row(schedule_id)
    task = scheduler._create_task(row)
    following = schedmod.next_run(row["trigger"], row["expr"], row["timezone"])
    db.mark_schedule(schedule_id, task_id=task["id"], next_run_at=following)
    db.add_event("schedule.run", task_id=task["id"], box="SCH", schedule_id=schedule_id)
    db.add_decision("schedule", actor, f"手动触发日程「{row['name']}」",
                    task_id=task["id"], schedule_id=schedule_id,
                    next_run_at=following.isoformat())
    return {"ok": True, "task_id": task["id"], "next_run_at": following.isoformat()}


@app.delete("/api/schedules/{schedule_id}")
def api_delete_schedule(schedule_id: int, actor: str, request: Request) -> dict:
    actor = _actor(request, actor)
    row = _schedule_row(schedule_id)
    if not db.delete_schedule(schedule_id):
        raise HTTPException(409, "删除时这条日程已经不在了")
    db.add_event("schedule.delete", box="SCH", schedule_id=schedule_id, name=row["name"])
    db.add_decision("schedule", actor or "human", f"删除日程「{row['name']}」",
                    schedule_id=schedule_id)
    return {"ok": True, "id": schedule_id}

# ---- 讨论区（D1） ---------------------------------------------------------
# 建任务前先谈清楚：`/api/discussions` 开会话，`/messages` 谈，`/accept` 才建任务。
# 为什么 accept 单独一个接口而不是「聊天里说建就建」：建任务是一次**人**的决定，
# 它要留下 `decisions` 里的一行（谁、什么时候、按哪份草稿），聊天消息留不下这个。

class DiscussionIn(BaseModel):
    kind: str = "intake"
    tier: str = "code-cheap"
    task_id: int | None = None
    actor: str = ""


class DiscussionMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    actor: str = ""


class DiscussionAcceptIn(BaseModel):
    actor: str = ""


def _intake_call(fn, *args, **kwargs):
    """把 IntakeError 翻成 400：讨论区拒绝服务不是服务器坏了。"""
    try:
        return fn(*args, **kwargs)
    except intake.IntakeError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/discussions")
def api_create_discussion(body: DiscussionIn, request: Request) -> dict:
    actor = _actor(request, body.actor)
    return _intake_call(
        intake.create, kind=body.kind, actor=actor, tier=body.tier, task_id=body.task_id
    )


@app.get("/api/discussions/{discussion_id}")
def api_get_discussion(discussion_id: int) -> dict:
    return _intake_call(intake.get, discussion_id)


@app.post("/api/discussions/{discussion_id}/messages")
def api_discussion_message(discussion_id: int, body: DiscussionMessageIn, request: Request) -> dict:
    actor = _actor(request, body.actor)
    return _intake_call(intake.say, discussion_id, body.text, actor=actor)


@app.post("/api/discussions/{discussion_id}/accept")
def api_discussion_accept(
    discussion_id: int, request: Request, body: DiscussionAcceptIn | None = None
) -> dict:
    actor = _actor(request, body.actor if body else "")
    return _intake_call(intake.accept, discussion_id, actor=actor)


@app.get("/api/task/{task_id}/discussions")
def api_task_discussions(task_id: int) -> dict:
    return {"discussions": db.list_discussions(task_id)}


@app.get("/api/intake/facts")
def api_intake_facts() -> dict:
    return {**intake.facts(), "enabled": intake.enabled(), "turns_max": intake.max_turns(), "cost_max": intake.max_cost()}

# ---------------------------------------------------------------- 群设置（面板）
# 和 QQ 里「群图 开」「群语音 开」写的是同一张表 `group_settings`：面板不是第二份
# 真相，也就不会出现「面板显示开着、她在群里还只打字」这种两边各记一份的事故。
class GroupSettingIn(BaseModel):
    gid: int = Field(..., description="群号")
    images: bool | None = Field(None, description="能不能发图；不传 = 不改这一项")
    voice: bool | None = Field(None, description="能不能发语音；不传 = 不改这一项")
    voice_daily: int | None = Field(None, ge=1, le=50, description="这个群每天最多几条语音")
    actor: str = Field(..., min_length=1, description="谁改的（写进 group.setting 事件）")




@app.get("/api/groups")
def api_groups() -> dict:
    if BOT is None:
        return {"groups": [], "master": {"awakeSeconds": 0, "groupPerDay": 0, "maxDelta": 0}}
    return BOT.groups_state()


@app.post("/api/groups")
def api_groups_set(body: GroupSettingIn, request: Request) -> dict:
    """开 / 关某个群的发图与语音。

    没传的字段不动（`set()` 里 None 即「别碰」），所以两个按钮可以各管一格。
    写库同时记一条 `group.setting` 事件，`via="panel"` 与 `via="bot:group"` 分得开。
    """
    actor = _actor(request, body.actor)
    if BOT is None:
        raise HTTPException(503, "没装 bot：群设置无处可写")
    data = BOT.set_group(
        body.gid,
        images=body.images,
        voice=body.voice,
        voice_daily=body.voice_daily,
        actor=actor,
        via="panel",
    )
    return {"ok": True, "group": data, "master": BOT.groups_state()["master"]}
