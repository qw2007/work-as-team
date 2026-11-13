"""QQ 的上报入口：OneBot 事件进来之后到「她回了一句」之间的全部逻辑。

搬出 `main.py` 的理由不是行数，是方向：这条链路只对 bot 有意义（验签、白名单、
两级口令、群聊判断、戳一戳、防抖、分条），放在主系统里等于让主系统知道
「群聊每天 30 条」这种细节。搬完之后主系统只认 `app.bot` 这个名字。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import auth, db
from .. import bus
from . import bot_chat, bot_media, bot_onebot, bot_segments, debounce, group_gate, group_settings, group_state, tasks_entry, whitelist

# 跟 monitor/worker 一路：root 没有 handler，info 会被吞。
log = logging.getLogger("uvicorn.error")

# 上一次上报的时间戳（秒）。健康探针靠它算「多久没动静」。
_LAST_REPORT = 0.0

router = APIRouter()

@router.post("/api/bot/onebot")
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

    # 事件总线（C 步第三步）：每一条真的进来的消息落一条 `bot.message`。
    # 先落表再派发，订阅者（将来的实时面板）立刻回读也查得到；`bot.` 前缀按保留策略
    # 只留 30 天（`app/event_retention.py`），不会把库里堆满。
    try:
        bus.publish("bot.message", chat=bot_chat.chat_key(ev),
                       msg_kind=ev["kind"], qq=str(ev.get("qq") or ""),
                       chars=len(ev.get("text") or ""))
    except Exception:  # noqa: BLE001
        log.warning("bot.message 落库失败（消息照常处理）", exc_info=True)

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
        if bot_chat.is_failure(text):
            # 补的那次也只是把「模型那头出错了」再拿回来一遍——那不是补上了，别发。
            log.warning("后台补的那次还是失败话术，这条消息就到此为止")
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
            continue
        # 回出去的那一刻也留一条（谁收到、多长），与 journal 是两件事：
        # journal 记内容，事件表记「发生过一次投递」。
        try:
            bus.publish("bot.reply", chat=bot_chat.chat_key(ev),
                           chars=len(piece or ""), pieces=len(pieces))
        except Exception:  # noqa: BLE001
            log.warning("bot.reply 落库失败（回消息照常）", exc_info=True)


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
