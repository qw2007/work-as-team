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

from . import auth, api_v1, competitions, contract, db, docs, gateway, gsv, intake, keys, kill, migrate, monitor, nav, notify, registry, sandbox, settings, submit as submitmod, templates
from .bot import bot_chat, bot_media, bot_onebot, bot_panel, bot_segments, brain, debounce, group_gate, group_settings, group_state, proactive, tasks_entry, whitelist
from . import eval as evalmod
from . import runtime as runtimemod  # P5.2 运行时探测：并行池的默认并发取它的推断
from .config import get_settings
from .monitor import monitor as scanner
from . import scheduler as schedmod
from .scheduler import ScheduleError
from .scheduler import scheduler
from .worker import worker

log = logging.getLogger("uvicorn.error")  # 跟 monitor/worker 一路：root 没有 handler

# 控制台的页面文件。app/ 的兄弟目录，容器里就是 /srv/web。
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
web = Jinja2Templates(directory=str(WEB_DIR))
# 导航：机制在 app/nav.py，模板里只写 {% include "_nav.html" %}。
# 注册成 Jinja 全局（而不是每个 TemplateResponse 都塞一遍 context），
# 这样新增页面不会忘带导航项。
web.env.globals["nav_items"] = nav.items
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
    return {"ok": bool(stats["alive"]), "detail": f"已跑 {stats['stages_run']} 个阶段", **stats}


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
    if not (gsv.ready() and bot_media.voice_enabled()):
        return

    def run() -> None:
        try:
            bot_media.speak("嗯")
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
if bot_panel.installed():
    app.include_router(bot_panel.router)
    # 导航项跟页面同生同死：/bot 存在，导航里才有这一项（不是前端藏）。
    nav.register(lambda: {'href': '/bot', 'label': 'Bot', 'order': 90} if bot_panel.installed() else None)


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
    user = os.environ.get("WEB_USER", "").strip() or "wang.qian"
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


@app.post("/api/bot/onebot")
async def api_bot_onebot(request: Request, event: dict = Body(...)):
    """NapCat 的 HTTP 上报端点（M2）。

    它不在登录门后面——NapCat 不会带 Access 头，所以鉴权只认 `X-Bot-Token`。
    事件不是消息、发信人不在白名单时返回 200 空处理：给 NapCat 一个 4xx 只会让它
    重试，而重试一条群聊广告没有意义。

    M3.6 起这里是一个分流口：`/` 开头（或第一个词是别名）走命令，**其他私聊走聊天**。
    聊天不能在这里 await——模型一轮十几秒，NapCat 的上报请求等不了那么久，它一超时
    就会重发，重发就是聊两遍。所以聊天丢进后台任务，先回 200。
    """
    raw = await request.body()
    token = auth.bot_header_token(request.headers) or request.query_params.get("access_token")
    # 上报认的是 `NAPCAT_REPORT_TOKEN`（没配才退回 BOT_TOKEN）：BOT_TOKEN 留给
    # 我们自己调 NapCat，两把轮换互不牵连——换 NapCat 那把要重启，重启就掉登录态。
    signed = auth.signature_ok(auth.report_secret(), raw, request.headers.get("x-signature"))
    if not (auth.report_token_ok(token) or signed):
        raise HTTPException(401, "bot token 不对")
    ev = bot_onebot.parse_event(event)
    if ev is None:
        return {"ok": True, "handled": False}
    # 白名单：库优先、env 兜底（`app/whitelist.py` 是唯一读口）。以前这里直接读
    # `os.environ`，于是「谁能跟她说话」这件事改一次要重建容器。
    if not bot_onebot.allowed(ev, whitelist.qq_text(), whitelist.group_text()):
        return {"ok": True, "handled": False}
    # 群分权（M3.10）：白名单只回答「要不要理这个群」，这里回答「能不能动手」。
    # 判据读环境变量（`BOT_OPERATOR_GROUPS`），结果挂在事件上——answer() 是纯函数，
    # 不读环境变量才测得住。
    ev["readonly"] = not bot_onebot.can_operate(
        ev["kind"], ev["group"], os.environ.get("BOT_OPERATOR_GROUPS", ""))

    # 群聊 B 批 #6/#7：先判断「这句到底是不是在跟她说话」。不投递 = 不进历史、不花一分钱，
    # 这是过滤而不是限速——限速是「她听到了但不理」，过滤是「她压根没听见」。
    # 只有在真的叫她时，这个群才醒一会儿（`group.awakeSeconds`，出厂 600 秒）。
    if ev["kind"] == "group":
        # 丢到线程里：叫法匹配要问 brain 一次（`POST /alias-match`），同步 urllib 不能压在事件循环上。
        deliver, why = await asyncio.to_thread(group_gate.should_deliver, ev)
        if not deliver:
            return {"ok": True, "handled": False, "detail": f"群里没叫她（{why}）"}
        group_state.wake(ev["group"])

    # 同一条消息只回一次（M3.22）：app 重启期间 NapCat 会把上报重发一遍，
    # 不挡就变成「同一句话她答两遍」——20:41 那次真机上就是这么冒出两条一样的。
    if not bot_chat.mark_seen(ev.get("message_id")):
        return {"ok": True, "handled": False, "detail": "这条处理过了"}

    # 上报新鲜度：`_bot_report` 读这一条（60 秒内只记一次，不按消息条数写事件表）
    _mark_report()

    if ev.get("poke"):
        # 被戳一下（M3.17/M3.18）：先想一句（大脑），想不出来再回固定句。
        # 不在这里 await：戳是轻动作，让 NapCat 的 HTTP 立刻拿到 200，回话在后台发。
        # 群里戳不进来：allowed() 要求群里 @ 了才算，这条是有意的（群里高频回话=封号风险）。
        _spawn(_poke_reply(ev))
        return {"ok": True, "handled": True, "mode": "poke"}

    if ev["kind"] == "private" and (ev.get("images") or ev.get("files") or ev.get("records")):
        # 图从 M3.13 起是真能看的，文件从 M3.19 起能抽正文：取下来送给 brain 的
        # `inbox/`，把路径（文件的正文另存一份 `.txt`）拼进文本，模型自己去读。
        # 放在 route() 之前——route() 靠文本判断走聊天还是命令，
        # 而"只发一张图/一个文件"在它眼里是空文本。
        # 只处理私聊：群里高频回话是拿小号换封号，群里的图与文件照旧只回一句提示。
        # 取不到也不拦：prepare() 把失败写成一句话，用户重发就是了。
        note = await asyncio.to_thread(bot_media.prepare, ev)
        # 语音（M3.20）：转成文字同样拼进文本。`spoke` 记在事件上——对方用嘴说的，
        # 她也尽量用嘴回（产品要求 ①：跟着对方的形式），这件事 reply() 那边要用。
        voice_note, spoke = await asyncio.to_thread(bot_media.prepare_voice, ev)
        ev["spoke"] = spoke
        # 引用（M3.22）：入站只有被引用那条的 id，内容要问 NapCat 换回来。
        # 拼进文本而不是另开字段：模型读的是「一段话」，引用本来就是这句话的一部分。
        quote_note = await asyncio.to_thread(bot_media.quote_note, ev)
        note = "\n".join(x for x in (note, voice_note, quote_note) if x)
        if note:
            ev["text"] = ((ev.get("text") or "") + "\n" + note).strip()

    if ev["kind"] == "private" and ev.get("quotes") and not (
            ev.get("images") or ev.get("files") or ev.get("records")):
        # 纯文字的引用（B4）：人「引用那条审批提醒」再回一句「批准」，
        # 被引用的原文里才有 `#382`。不把它拼进文本，「批哪个」就只能靠人记任务号。
        # 有媒体那支上面已经拼过了，别拼两遍。
        note = await asyncio.to_thread(bot_media.quote_note, ev)
        if note:
            ev["text"] = ((ev.get("text") or "") + "\n" + note).strip()

    # 任务入口（B1）：`/new`、自然语言「帮我跑一下 …」、以及「确认 <码>」都在这里接。
    # 必须放在 route() 之前——这三句在 route() 眼里分别是命令、聊天、聊天，
    # 而「确认」被当成聊天就会去问模型「确认什么」，白花一次钱还答不到点上。
    # 群里也先过一遍：那边一律回「请私聊」，免得模型热情地答应「好我这就建」。
    said = await asyncio.to_thread(tasks_entry.handle, ev)
    if said:
        await asyncio.to_thread(bot_onebot.send,
                                os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000"),
                                os.environ.get("NAPCAT_TOKEN", ""), ev, said)
        if ev["kind"] == "private":
            await asyncio.to_thread(bot_chat.remember_command, ev, said)
        return {"ok": True, "handled": True, "mode": "task"}

    if ev["kind"] == "private":
        # 聊天是唯一的入口（M3.11）：命令藏在口令后面，不再按「是不是 / 开头」切两条路。
        # 只私聊这样：群里高频回话是拿小号换封号，那条线不开。
        action, says = await asyncio.to_thread(bot_chat.route, ev)
        if action != "command":
            if _buffered(ev, action, says):
                return {"ok": True, "handled": True, "mode": action, "buffered": True}
            _spawn(_chat_reply(ev, action, says))
            return {"ok": True, "handled": True, "mode": action}

    # 群设置的授权入口：私聊里拿短码 → 群里发「授权 <码>」→ 这个群 10 分钟归你管。
    # **必须排在群聊聊天线之前**：`授权 …` 不是命令、也不该被当成聊天——真机第一版放在
    # 聊天线后面，结果她拿这句去问模型（「没解开啊 qw。这串不像口令」），授权永远走不到。
    if ev["kind"] == "group":
        code = _grant_code(ev.get("text") or "")
        if code:
            ok = await asyncio.to_thread(
                bot_chat.redeem_grant, code,
                str(ev.get("group") or ""), str(ev.get("qq") or ""))
            said = (f"可以了：{bot_chat.unlock_minutes():g} 分钟内这个群的设置归你管——\n"
                    "群图 开 / 群语音 开 / 群设置") if ok else \
                "这个短码不对、已经用过，或者不是发给你的。私聊我重新要一个。"
            await asyncio.to_thread(
                bot_onebot.send,
                os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000"),
                os.environ.get("NAPCAT_TOKEN", ""), ev, said)
            return {"ok": True, "handled": True, "mode": "group-grant"}

    # 群聊 B 批 #8：群里被叫到（@ / 引用 / 叫名字 / 醒着接话，都由 group_gate 判过）
    # 就正常聊天，而不是把话扔进命令线回一句「可用命令」。
    # 只聊命令以外的话：`/status` 这类在群里照旧走命令线，权限由 readonly 卡。
    if ev["kind"] == "group" and not bot_onebot.is_command(ev.get("text") or ""):
        if _buffered(ev):
            return {"ok": True, "handled": True, "mode": "chat", "buffered": True}
        _spawn(_chat_reply(ev))
        return {"ok": True, "handled": True, "mode": "chat"}

    if ev["kind"] == "group" and not await asyncio.to_thread(
            bot_chat.gate, bot_chat.chat_key(ev)):
        # 群里的只读命令曾绕过「系统内容只在活跃态可谈」：`write_guard` 只拦写命令，
        # 而 `/状态` 这类一执行就把项目状态吐进群里。口令那层本来就只对私聊生效，
        # 所以这里直接挡：群里要查，请私聊解锁。
        await asyncio.to_thread(
            bot_onebot.send,
            os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000"),
            os.environ.get("NAPCAT_TOKEN", ""), ev,
            "群里不查这些：私聊我，口令解锁后再看。")
        return {"ok": True, "handled": True, "mode": "group-locked"}

    api = bot_onebot.HttpApi(os.environ.get("SELF_BASE_URL", "http://127.0.0.1:8010"),
                             os.environ.get("BOT_TOKEN", ""))
    actor = os.environ.get("BOT_ACTOR") or os.environ.get("WEB_ACTOR") or "bot"
    # 这些调用是同步 urllib，打进的是**本进程自己**的 8010。在 async 处理器里直接
    # 调会把事件循环堵死（自己等自己），实测 TimeoutError: timed out。放到线程里。
    try:
        cmd, args = (bot_onebot.parse_command(ev["text"])
                     if bot_onebot.is_command(ev["text"]) else ("", []))
        if cmd == "reset":
            text = await asyncio.to_thread(_forget, ev)
        elif cmd in _GROUP_ADMIN_CMDS:
            # 改群设置是「给她换嗓子」，二级口令不够：要一级（管理员口令）解锁。
            level = await asyncio.to_thread(bot_chat.gate, bot_chat.chat_key(ev))
            if level != "admin":
                text = "改群设置要一级口令（管理员口令）解锁——二级口令不够。"
            else:
                text = await asyncio.to_thread(bot_onebot.answer, ev, api, actor=actor)
        else:
            # 写命令去重：手抖连发两次「急停 3」会插两根旗子、恢复两次会互相抵消。
            # 放在 answer() 前面，这样被拦下的那次连 api 都不碰。
            blocked = await asyncio.to_thread(bot_chat.write_guard, ev, cmd, args)
            text = blocked or await asyncio.to_thread(bot_onebot.answer, ev, api, actor=actor)
    except Exception as exc:  # noqa: BLE001 —— 一条命令失败不该让 NapCat 重试整条事件
        import traceback
        traceback.print_exc()
        text = f"处理失败：{type(exc).__name__}: {exc}"
    if ev["kind"] == "private":
        # 命令结果也进聊天记忆：「命令被聊天包含」靠的就是这一句，下一轮它才知道刚才查了什么。
        await asyncio.to_thread(bot_chat.remember_command, ev, text)
    try:
        await asyncio.to_thread(bot_onebot.send,
                                os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000"),
                                os.environ.get("NAPCAT_TOKEN", ""), ev, text)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"回复发送失败：{type(exc).__name__}: {exc}"}
    return {"ok": True, "handled": True}


_BG: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """后台任务要留个引用：不留的话 CPython 可能在它跑完前把它回收掉。"""
    task = asyncio.create_task(coro)
    _BG.add(task)
    task.add_done_callback(_BG.discard)


def _buffered(ev: dict, action: str = "chat", says: str = "") -> bool:
    """把连发的几句合成一段再答（防抖）。返回 True = 已收进窗口，别在调用方再回一遍。

    真机上连发三条「在吗 / 那个报错 / 修好了没」，她会答三遍，每一遍只看自己那句——
    看起来就像记不住上一句。合并窗口见 `app/debounce.py`：私聊静默 5 秒、群里 3 秒、
    总等待 20 秒封顶，都能用 `BOT_BATCH_SILENCE` / `BOT_BATCH_MAX` 调（设 0 = 关掉）。

    三种不进窗口：
    · 固定话术（`action == "reply"`）：解锁提示这类必须确定、必须不花钱，等 5 秒只是让它更晚；
    · 带图/文件/语音的那条：它本来就要先下载再单独看，并进窗口只会让它更慢；
    · 命令：早就在 route() 那一步分走了。
    """
    if action != "chat":
        return False
    if ev.get("images") or ev.get("files") or ev.get("records"):
        return False
    is_group = ev.get("kind") == "group"
    chat = bot_chat.chat_key(ev)
    # 群聊按人分开：两个人的话并成一段，回复就 @ 错人了。
    key = f"{chat}:{ev.get('qq')}" if is_group else chat
    return debounce.push(
        key, ev, group=is_group,
        deliver=lambda merged: _spawn(_chat_reply(merged, action, says)))


_GRANT_RE = re.compile(r"授权\s*([A-Za-z0-9]{4,10})\b")

# 这三条命令改的是「她能在哪个群、以什么形式说话」，所以要一级口令，
# 和「改二级口令」同级——不是二级的「能发命令就行」。
# `whitelist` 从白名单可编辑起在这里：它改的是「谁可以跟她说话」这道最外层的闸，
# 拿二级口令能改它，就等于留了一条自我扩权的路。
_GROUP_ADMIN_CMDS = frozenset({"groupimage", "groupvoice", "grant", "whitelist"})


def _grant_code(text: str) -> str:
    """从群里那句话里抠短码：「@妲霏雨 授权 7F3K9Q」→ `7F3K9Q`；没有就空串。"""
    hit = _GRANT_RE.search(text or "")
    return hit.group(1).upper() if hit else ""


def _on(name: str) -> bool:
    """开关型环境变量：留空 / 0 / false / off 都算关，只有显式写开才算开。

    默认关是刻意的：`BOT_GROUP_IMAGES`、`BOT_GROUP_VOICE` 这类「在群里表演」的
    能力，该由人来打开，不该由「配了另一个变量」顺带打开。
    """
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _forget(ev: dict) -> str:
    """/reset：忘掉这个会话的历史。放在这里而不是 `bot_onebot.answer`——那是个纯函数，
    不碰 Redis，才能被冒烟测试直接喂假事件。"""
    dropped = bot_chat.reset(bot_chat.chat_key(ev))
    return f"好，忘了 {dropped} 条。" if dropped else "本来也没记着什么。"


async def _poke_reply(ev: dict) -> None:
    """被戳了想一句回话（M3.18）。想不出来、发不出去，都只记日志。

    为什么单独一个函数：这条路的失败语义与聊天不同——聊天失败可以说「模型出错了」，
    被戳时发一句报错比不说话更怪，所以失败落到固定的 `poke_reply()`。
    """
    napcat = os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000")
    token = os.environ.get("NAPCAT_TOKEN", "")
    try:
        text = await asyncio.to_thread(bot_chat.poke, ev)
    except Exception:  # noqa: BLE001
        log.exception("戳回去这句没想出来，用固定句")
        text = bot_onebot.poke_reply()
    if not text:
        # 她决定这次不吭声（连戳超过五下之后的静默期）。
        log.info("被戳了但不回应（静默期内）")
        return
    try:
        await asyncio.to_thread(bot_onebot.send, napcat, token, ev, text)
    except Exception as exc:  # noqa: BLE001
        log.warning("戳回去没发出去：%s: %s", type(exc).__name__, exc)


async def _late_reply(ev: dict, napcat: str, token: str) -> None:
    """这一轮没回上来时：先发一句人话，后台再补一次。

    为什么不是「重试到成功」：一条消息回两次比回得慢更糟，所以**只补一次**。
    为什么先发而不是等：`/ask` 的超时是 100 秒，人盯着聊天窗口的那 100 秒里
    什么都看不到，和「她挂了」没法区分；先说一句「我在弄」，再补真话，
    两头都不骗人。补的那条开头标一句「刚才那条」，人一眼看得懂是同件事的后续。
    """
    try:
        await asyncio.to_thread(
            bot_onebot.send, napcat, token, ev,
            "这条我一时没答上来（大概卡住了），先跟你回一句——马上再补一次。")
    except Exception as exc:  # noqa: BLE001
        log.warning("先回一句也没发出去：%s: %s", type(exc).__name__, exc)
        return

    async def retry() -> None:
        try:
            text = await asyncio.to_thread(bot_chat.reply, ev)
        except Exception:  # noqa: BLE001 —— 第二次也不行就算了，日志里已经有两条
            log.warning("后台补的那次也没成，这条消息就到此为止")
            return
        if not text or text == "。":
            return
        try:
            await asyncio.to_thread(
                bot_onebot.send, napcat, token, ev, "刚才那条：\n" + bot_segments.strip(text))
            log.info("后台补上了，长度 %d", len(text))
        except Exception as exc:  # noqa: BLE001
            log.warning("后台补上了但没发出去：%s: %s", type(exc).__name__, exc)

    _spawn(retry())


async def _chat_reply(ev: dict, action: str = "chat", says: str = "") -> None:
    """聊天或「一句话回复」：取话 → 按长度切块发回。失败只留日志，不重试（重试＝重复回话）。

    `action == "reply"` 时 `says` 已经是要发的话（口令解锁、锁着时提示先解锁），
    不调模型——那些话必须确定、必须不花钱。
    """
    napcat = os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000")
    token = os.environ.get("NAPCAT_TOKEN", "")
    if action == "reply":
        text = says
    else:
        try:
            text = await asyncio.to_thread(bot_chat.reply, ev)
        except Exception as exc:  # noqa: BLE001
            log.warning("这一轮没回上来（%s: %s），先回一句再后台补一次",
                        type(exc).__name__, exc)
            await _late_reply(ev, napcat, token)
            return
        if bot_chat.is_failure(text):
            # `reply()` 把模型层的失败变成了一句话（不是异常），所以这里也要当成「没答上来」：
            # 直接把 `模型那头出错了：TimeoutError: …` 发给用户，等于把我们自己的报错贴到聊天窗口。
            log.warning("这一轮回的是失败话术，先回一句再后台补一次：%s", text[:120])
            await _late_reply(ev, napcat, token)
            return
    # 语音回话（M3.20）：两条触发——
    # ① 对方是用语音说的（ev["spoke"]）：跟着对方的形式，这是产品定的默认；
    # ② 模型自己写了 [[语音]]：短句、有情绪时它才会写。
    # 长回复不转语音：TTS 一句要 1–2 秒，而且一长串语音没人愿意听。上限见 BOT_VOICE_MAX_CHARS。
    spoken = bot_segments.strip(text)
    is_group = ev.get("kind") == "group"
    # 群里默认只打字（#8），要开就在 QQ 里授权（群语音 开，落 group_settings 表），
    # 环境变量 BOT_GROUP_VOICE 退成总闸：设 0 时群里永远不发语音。
    gid = ev.get("group") if is_group else None
    group_voice = is_group and group_settings.voice_allowed(gid)
    if group_voice and group_settings.voice_quota_left(gid) <= 0:
        group_voice = False   # 这个群的语音额度用完了，今天剩下的话都打字
    want_voice = (not is_group or group_voice) and (ev.get("spoke") or bot_segments.wants_voice(text)) and spoken
    if want_voice and bot_media.voice_enabled():
        try:
            limit = int(os.environ.get("BOT_VOICE_MAX_CHARS") or 25)
        except ValueError:
            limit = 120
        line = spoken[: max(1, limit)]
        try:
            silk = await asyncio.to_thread(bot_media.speak, line)
        except Exception as exc:  # noqa: BLE001 —— TTS 挂了就打字，别让这条回复消失
            log.warning("语音没生成出来，退回文字：%s: %s", type(exc).__name__, exc)
        else:
            try:
                await asyncio.to_thread(
                    bot_onebot.send_segments, napcat, token, ev,
                    [{"type": "record", "data": {"file": "base64://" + base64.b64encode(silk).decode()}}])
                log.info("语音发出去了：%d 字，%d 字节 silk", len(line), len(silk))
                if is_group:
                    group_settings.note_voice_sent(gid)
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("语音没发出去，退回文字：%s: %s", type(exc).__name__, exc)
    pieces = bot_chat.split(text)
    for idx, piece in enumerate(pieces):
        # 她自己写了 [[分条]] 就按句发：条与条之间停半秒多，连成一串会像机器人在刷屏。
        if idx:
            await asyncio.sleep(0.6 + random.random() * 0.6)
        # 标记（表情/图片/引用）只在第一块里翻译：切块是为了长回复，媒体不该被复制成好几份。
        segments: list[dict] = []
        if piece is not None:
            segments, _said, dropped = bot_segments.build(
                ev, piece, os.environ.get("BOT_BRAIN_URL", ""))
            if dropped:
                log.info("丢了 %d 个消息标记（不认识或超上限）", dropped)
        if is_group:
            # 群里先 @ 回去：308 人的群里没人知道她在跟谁说话。
            # 图要不要发由群设置决定（QQ 里授权过、落库里；BOT_GROUP_IMAGES=0 是总闸）。
            allow_images = group_settings.images_allowed(gid)
            body = segments if allow_images else [s for s in segments if s["type"] != "image"]
            if not body:
                continue
            segments = [{"type": "at", "data": {"qq": str(ev.get("qq") or "")}}] + body
        payload = segments if any(s["type"] != "text" for s in segments) else None
        try:
            if payload:
                await asyncio.to_thread(bot_onebot.send_segments, napcat, token, ev, payload)
            else:
                await asyncio.to_thread(bot_onebot.send, napcat, token, ev, piece)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            return


@app.get("/app.css", include_in_schema=False)
def app_css() -> FileResponse:
    """样式表。七个页面都链它，而没有这一条路由时它们全是裸 HTML。

    之前只有 Jinja2Templates、没有静态目录，`/app.css` 一直 404——而**页面本身
    照常渲染**，所以这件事从服务端看不出来：探针取的是 HTML，不会去取它引用的 CSS。
    是浏览器访问日志里那两行 `GET /app.css 404` 才让它现形。
    """
    return FileResponse(WEB_DIR / "app.css", media_type="text/css")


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


def _mark_report() -> None:
    """记一条「刚收到 QQ 上报」，供 `/health` 的 bot 探针读。

    只记 60 秒内的第一条：上报按消息走，一条一条写事件表会把账本淹掉。
    """
    global _LAST_REPORT
    now = time.time()
    if now - _LAST_REPORT < 60:
        return
    _LAST_REPORT = now
    try:
        db.add_event("bot.report", box=None)
    except Exception:  # noqa: BLE001
        pass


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
        return {"ok": False, "detail": "异地没开：" + detail + "（配 OSS 即可，见 docs/deploy-vps.md §备份）"}
    if not data.get("ok"):
        return {"ok": False, "detail": "上一次异地备份失败：" + (detail or state or "原因没写")}
    at = float(data.get("at") or 0)
    age_h = (time.time() - at) / 3600.0 if at else 1e9
    limit = float(os.environ.get("BACKUP_MAX_AGE_H") or 26)
    if age_h > limit:
        return {"ok": False, "detail": "最近一次异地成功是 %.1f 小时前（阈值 %.0f 小时）：%s" % (
            age_h, limit, detail)}
    return {"ok": True, "detail": "%.1f 小时前成功：%s" % (age_h, detail)}

def _bot_report() -> dict:
    """最后一次 QQ 上报是几点。

    `_napcat` 证明「NapCat 自己登录着」，这条证明「它真的把事件送到 app 了」——
    两者会分叉：token 配错、上报地址写错时，NapCat 登录正常、app 一条也收不到。
    """
    try:
        with db.get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT max(ts) FROM events WHERE kind = 'bot.report'")
                row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "查不到上报记录：%s" % str(exc)[:120]}
    last = row[0] if row else None
    if last is None:
        return {"ok": True, "detail": "还没收到过上报（通道没开）"}
    age_h = (time.time() - last.timestamp()) / 3600.0
    limit = float(os.environ.get("BOT_REPORT_MAX_AGE_H") or 48)
    return {"ok": age_h <= limit, "detail": "最后一次上报 %.1f 小时前" % age_h}


def _napcat() -> dict:
    """QQ 通道到底能不能收消息。

    为什么必须单独一条：NapCat 掉登录态时，它的 OneBot HTTP 服务**根本不监听**，
    app 的 /health 却照样是 ok（依赖都在），容器 `Up`、`docker compose ps` 也漂亮。
    结果就是「bot 不理人」永远不会被发现——2026-10-26、10-28、10-30 三次重启都这样。

    判据只看 `get_login_info` 的 retcode 与 user_id：能返回这两个值才叫登录着。
    """
    base = (os.environ.get("NAPCAT_API_URL") or "").strip()
    if not base:
        return {"ok": True, "detail": "没配 NAPCAT_API_URL（QQ 通道没开，不算故障）"}
    token = os.environ.get("NAPCAT_TOKEN") or ""
    req = urllib.request.Request(
        base.rstrip("/") + "/get_login_info",
        headers={"Authorization": "Bearer " + token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": (
            "连不上/没登录（%s: %s）。恢复：ssh -N -L 6099:127.0.0.1:6099 开 WebUI 扫码，"
            "或从 `docker compose logs napcat | grep 二维码解码URL` 取那张码"
            % (type(exc).__name__, str(exc)[:120]))}
    info = data.get("data") or {}
    if int(data.get("retcode") or 0) != 0 or not info.get("user_id"):
        return {"ok": False, "detail": "NapCat 说没登录：retcode=%s %s" % (
            data.get("retcode"), str(data.get("message") or "")[:100])}
    return {"ok": True, "detail": "已登录 %s（%s）" % (
        info.get("user_id"), info.get("nickname") or "")}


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
        # QQ 通道：掉登录态时能在这里露出来（否则「bot 不理人」永远没人知道）
        "napcat": _probe(_napcat),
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
        "bot": _probe(_bot_report),
        # 讨论区：关掉之后页面照常开、但每轮都 400；在 /health 里写清「是关着」而不是「坏了」
        "intake": _probe(_intake),
        # 沙箱执行器：它死了所有任务阶段都会失败，但 app 自己活着
        "sandbox": _probe(_sandbox),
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
        raise HTTPException(
            status_code=409, detail="状态在检查之后变了（可能被别的会话改过），刷新再看"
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
            next_id = templates.next_stage_id(doc, task["stage"])
            scope = [s for s in (task.get("stage_scope") or []) if s]
            if scope:
                ids = [sid for sid in templates.stage_ids(doc) if sid in scope]
                if task["stage"] not in ids:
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
        "brain": brain.state(),
        # 今天（北京时间）按来源分：私聊/群聊/主动开口各几条、多少 token、多慢。
        # 数据在 brain 那边落盘（timing.jsonl），这里只转发——重启不丢才有累计可言。
        "today": brain.timing(1),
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
            "daily_limit": proactive.daily_limit(),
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
def api_kill_resume(cancel_id: int, body: ApproveIn, request: Request) -> dict:
    try:
        result = kill.resume(cancel_id, actor=_actor(request, body.actor))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not result.get("changed"):
        raise HTTPException(409, result.get("detail") or "这条旗子已经不在生效")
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


@app.get("/bot", response_class=HTMLResponse)
def bot_page(request: Request):
    """Bot 的页面：通道状态、开关清单、群设置、最近事件。

    为什么要有这一页：bot 的开关原来一个都不在面板上（`/config` 只认
    `app/settings.py` 那五个系统键），NapCat 掉登录态只能 SSH 看日志。
    这一页只读——写操作（白名单、群设置、静音、重签）是 B 步的事，都要二次确认。

    存在性由部署形态决定：没装 bot 的部署里 `app/bot_panel.py` 的 router 不会注册，
    这里自然 404；`/groups` 是它的旧入口，见下一个函数。
    """
    state = bot_panel.state()
    channel = _probe(_napcat)
    # 只有「通道不通」时才发现二维码：走 sandboxd 读 NapCat 容器里那张图，
    # app 自己不握 docker.sock（A 步上线时定下的边界）。
    qr_age = None
    if not channel.get("ok"):
        png, _mtime, _detail = bot_panel.napcat_qr()
        if png is None:
            channel = dict(channel, qr_detail=_detail)
        else:
            qr_age = int(max(0.0, time.time() - _mtime))
    return web.TemplateResponse(request, "bot.html", {
        "version": get_settings().version,
        "enabled": state["enabled"],
        "muted": bool(state.get("muted")),
        "channel": channel,
        "qr_age": qr_age,
        "switches": state["switches"],
        "wl": state.get("whitelist") or {},
        "events": state["events"],
    })


@app.get("/groups")
def groups_page():
    """旧入口：群设置并进 `/bot` 了，这里只留一个 302。

    用 302 不用 301：今天只有 GET，302 足够且不缓存，将来还能改主意。
    锚点 `#groups` 让旧书签落在群设置那一段上，而不是页面顶部。
    """
    return RedirectResponse("/bot#groups", status_code=302)


@app.get("/api/groups")
def api_groups() -> dict:
    return {"groups": group_settings.all_rows(), "master": group_settings.master()}


@app.post("/api/groups")
def api_groups_set(body: GroupSettingIn, request: Request) -> dict:
    """开 / 关某个群的发图与语音。

    没传的字段不动（`set()` 里 None 即「别碰」），所以两个按钮可以各管一格。
    写库同时记一条 `group.setting` 事件，`via="panel"` 与 `via="bot:group"` 分得开。
    """
    actor = _actor(request, body.actor)
    data = group_settings.set(
        body.gid,
        images=body.images,
        voice=body.voice,
        voice_daily=body.voice_daily,
        actor=actor,
        via="panel",
    )
    return {"ok": True, "group": data, "master": group_settings.master()}
