"""任务进展推给建任务的那个人（B2）。

三条纪律，写在代码里而不是靠自觉：

1. **每任务每阶段每类一条**。重复推送比不推更烦人：`/task <id>` 随时能查，
   推送的价值只在「发生变化的那一刻」，所以去重键是「任务 + 阶段 + 类别」。
2. **夜里 22:00–08:00 不推**（复用 `proactive.quiet()`，也认 `/mute`）。但
   **终态打破静默**：`done` / `failed` 是「你现在就该知道」的事，压到早上
   等于让他白等一夜。被静默压掉的条目不丢，攒在 Redis 里，下一次真推的时候
   一句话带过——「攒了多少条」比「每条都补发」有用。
3. **只推给建任务的人**（`tasks.created_by`，形如 `qq:<号>`）。推给群会把
   一个人的实验变成全群的噪音，而且群消息没有「他建的」这层关系。

推不出去（NapCat 掉线、没配 QQ）只是少一句话，不抛异常：`tell()` 已经
保证不抛，这里再兜一层是给「Redis 也坏了」留条路。
"""

from __future__ import annotations

import io
import logging
import os
import zipfile

from .. import bus
from . import api_client, bot_chat, bot_onebot, task_source, tasks_entry

log = logging.getLogger("uvicorn.error")

_TTL = int(os.environ.get("BOT_TASK_PUSH_TTL") or 6 * 3600)
# 交付摘要的长度（B5）：QQ 一条消息能装多少不是重点，重点是「手机上一屏看完」。
SUMMARY_CHARS = int(os.environ.get("BOT_TASK_SUMMARY_CHARS") or 800)
_CLAIM = "wat:bot:taskpush:"
_PENDING = "wat:bot:taskpush:pending:"

_KINDS = (
    "stage.pass",
    "stage.fail",
    "await.approval",
    "task.done",
    "task.failed",
    "task.retry",
)

_TERMINAL = frozenset({"task.done", "task.failed"})


def _client():
    return bot_chat._client()


def _text(row: dict, kind: str, stage: str, note: str) -> str:
    tid = row["id"]
    title = (row.get("title") or "")[:40]
    where = f"任务 #{tid}「{title}」" if title else f"任务 #{tid}"
    if kind == "stage.pass":
        return f"{where}的 {stage} 阶段过了。"
    if kind == "stage.fail":
        head = f"{where}在 {stage} 阶段没过"
        return f"{head}：{note[:150]}" if note else head + "。"
    if kind == "await.approval":
        code = tasks_entry.approval_code(tid, row.get("waiting_approval") or "")
        return (f"{where}的 {stage} 阶段在等你批（短码 {code}）：回「批准 {code}」或"
                f"「驳回 {code} 理由」。")
    if kind == "task.done":
        # B5：交付这一刻说清楚「做完了什么」。摘要用**产物原文截断**，不让模型
        # 再总结一遍——多一次模型调用就多一次可以说错的机会，而这一段本来就存在。
        head = f"{where}做完了。"
        body = (note or "").strip()
        if body:
            return f"{head}\n{body[:SUMMARY_CHARS]}"
        return head
    if kind == "task.retry":
        # 自动重试一次：说清「不是又要你批」，否则他醒来看到两条失败会以为任务废了。
        head = f"{where}在 {stage} 阶段没过，我自动重试一次。"
        return f"{head}\n原因：{note[:150]}" if note else head
    return f"{where}失败了：{note[:150]}" if note else f"{where}失败了。"


def _last_pass_note(task_id: int) -> str:
    """最后一个阶段通过时记下的那条 note——交付摘取的原文来源。

    从库里读而不是靠调用方传：`task.done` 这条事件本身不带 note，
    而「这一阶段产出了什么」只在 `stage.pass` 的 payload 里。
    """
    try:
        detail = task_source.detail(task_id) or {}
    except Exception:  # noqa: BLE001 —— 读不到就没有摘要，别因此不推
        return ""
    for event in reversed(detail.get("events") or []):
        if event.get("kind") == "stage.pass":
            return str((event.get("payload") or {}).get("note") or "")
    return ""


FILES_MAX_BYTES = int(os.environ.get("BOT_TASK_FILES_MAX") or 20 * 1024 * 1024)


def files_enabled() -> bool:
    """交付文件发不发。默认发；`BOT_TASK_FILES=0` 关掉（发文件是唯一会动到 QQ 上传接口的动作）。"""
    return (os.environ.get("BOT_TASK_FILES") or "").strip().lower() not in ("0", "false", "no", "off")


def handoff_zip(task_id: int) -> tuple[bytes, str] | None:
    """八份交接文档打成一个 zip（走 `/v1` 批量口，主系统一次给全）。

    四种情况都不是错误、都返回 None：任务号不存在（404，说明这个任务不归我发）、
    `docs` 是空的（deliver 还没跑完）、超过大小上限、接口连不上。
    **发文件是锦上添花，不能把推送弄崩。**
    """
    try:
        got = api_client.task_docs(task_id)
    except api_client.ApiError as exc:
        if exc.code == 404:
            log.info("交接文档：任务 #%s 不存在（%s），不发", task_id, exc.detail)
        else:
            log.warning("读交接文档失败：#%s %s: %s", task_id, exc.code, exc.detail)
        return None
    except Exception as exc:  # noqa: BLE001 —— 附加动作不该把推送弄崩
        log.warning("读交接文档失败：#%s %s: %s", task_id, type(exc).__name__, exc)
        return None
    docs = got.get("docs") or {}
    if not docs:
        log.info("交接文档：#%s 还没有渲染出来的文档，这次不发", task_id)
        return None
    missing = got.get("missing") or []
    if missing:
        log.info("交接文档：#%s 缺 %s（不是错误）", task_id, "、".join(str(m) for m in missing))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in docs.items():
            zf.writestr(str(name), text or "")
    data = buf.getvalue()
    if len(data) > FILES_MAX_BYTES:
        log.warning("交接文档 zip 太大 %d 字节，这次不发：#%s", len(data), task_id)
        return None
    return data, f"task-{task_id}-handoff.zip"


def send_handoff(task_id: int, created_by: str) -> bool:
    """把 zip 发到发起人的私聊。返回发没发出去（只用于日志与冒烟）。"""
    if not files_enabled() or not created_by.startswith("qq:"):
        return False
    got = handoff_zip(task_id)
    if not got:
        return False
    data, name = got
    napcat = os.environ.get("NAPCAT_API_URL", "http://127.0.0.1:3000")
    token = os.environ.get("NAPCAT_TOKEN", "")
    try:
        bot_onebot.upload_file(napcat, token, created_by.split(":", 1)[1], data, name)
        log.info("交接文档发出去了：#%s %s（%d 字节）", task_id, name, len(data))
        return True
    except Exception as exc:  # noqa: BLE001 —— 文件没发出去，文字那条已经发了
        log.warning("交接文档没发出去：#%s %s: %s", task_id, type(exc).__name__, exc)
        return False


def push(task_id: int, kind: str, *, stage: str = "", note: str = "",
         attempt: int = 0) -> bool:
    """推一条。返回「这次真的发出去了吗」。"""
    if kind not in _KINDS:
        raise ValueError(f"未知的任务推送类别：{kind!r}（只认 {', '.join(_KINDS)}）")
    try:
        row = task_source.one(task_id)
    except Exception as exc:  # noqa: BLE001 —— 读不到任务只是少一句推送
        # 别只 `return False`：静默吞掉的 NameError 让「推送一条都没发」这件事
        # 在冒烟里表现为「某个列表是空的」，在真机上表现为「她突然不说话了」。
        log.warning("读任务 #%s 失败，这条推送省略：%s: %s",
                    task_id, type(exc).__name__, exc)
        return False
    if not row:
        return False
    created_by = str(row.get("created_by") or "")
    if not created_by.startswith("qq:"):
        return False

    stage = stage or str(row.get("stage") or "")
    if kind == "task.done" and not note:
        note = _last_pass_note(task_id)
    client = _client()
    # 自动重试会让同一个 (任务, 阶段, 类别) 出现两次：不把第几次算进去，
    # 第二次（也就是最终那次）失败会被去重键吞掉，人看到的永远是「我自动重试一次」。
    key = f"{_CLAIM}{task_id}:{stage}:{kind}" + (f":r{attempt}" if attempt else "")
    try:
        if client is not None and not client.set(key, "1", nx=True, ex=_TTL):
            return False
    except Exception:  # noqa: BLE001 —— 闸坏了放行，宁可多一条也别漏
        client = None

    text = _text(row, kind, stage, note) + "\n" + tasks_entry.panel_link(task_id)

    if kind not in _TERMINAL:
        from . import proactive

        try:
            sleep = proactive.quiet() or proactive.muted()
        except Exception:  # noqa: BLE001
            sleep = False
        if sleep:
            try:
                if client is not None:
                    pend = f"{_PENDING}{created_by}"
                    client.incr(pend)
                    client.expire(pend, _TTL)
            except Exception:  # noqa: BLE001
                pass
            return False

    if client is not None:
        try:
            pend = f"{_PENDING}{created_by}"
            backlog = int(client.get(pend) or 0)
            if backlog > 0:
                text = f"（夜里还攒了 {backlog} 条进展，都归到这一条里）\n" + text
                client.delete(pend)
        except Exception:  # noqa: BLE001
            pass

    sent = tasks_entry.tell(created_by, text)
    if sent:
        # 事件总线（C 步第三步）：推成功也落一条，面板与将来的实时订阅者据此计数。
        # 落库失败不影响已经发出去的那条消息——只警告。
        try:
            bus.publish("bot.push", task_id=int(task_id), push_kind=str(kind),
                           chat=str(created_by), stage=str(stage or ""))
        except Exception:  # noqa: BLE001
            log.warning("bot.push 落库失败（消息已发）", exc_info=True)
    if sent and kind == "task.done":
        # B5：文字那条发了才发文件——文件是附加，不是替代。
        # 顺序反过来（先文件后文字）会让「只有文件没有一句话」的情况更难查。
        send_handoff(task_id, created_by)
    return sent


MORNING_HOURS = int(os.environ.get("BOT_TASK_MORNING_HOURS") or 12)
MORNING_MAX_LINES = int(os.environ.get("BOT_TASK_MORNING_LINES") or 5)


def morning_rows(hours: int | None = None) -> dict[str, list[dict]]:
    """按发起人分组：最近 N 小时里有动作的任务。只查库，不发消息。"""
    hours = hours or MORNING_HOURS
    try:
        rows = task_source.since(hours)
    except Exception as exc:  # noqa: BLE001 —— 早报失败不该吵人
        log.warning("早间摘要查库失败：%s: %s", type(exc).__name__, exc)
        return {}
    out: dict[str, list[dict]] = {}
    for row in rows:
        who = str(row.get("created_by") or "")
        if not who.startswith("qq:"):
            continue
        out.setdefault(who, []).append(row)
    return out


def morning(dry: bool = False, hours: int | None = None) -> list[dict]:
    """给每个发起人发一条早报。返回每人的结果（谁、几行、发没发）。"""
    got = morning_rows(hours)
    results: list[dict] = []
    for who, rows in got.items():
        lines = []
        for row in rows[:MORNING_MAX_LINES]:
            status = row.get("status") or "?"
            waiting = row.get("waiting_approval")
            tail = f"在等审批（{waiting}）" if waiting else {"done": "做完了", "failed": "失败了"}.get(status, status)
            lines.append(f"· #{row['id']} {row.get('title') or ''} — {tail}")
        more = len(rows) - len(lines)
        body = "早。夜里这些有动静：\n" + "\n".join(lines)
        if more > 0:
            body += f"\n（还有 {more} 条，面板上看）"
        body += f"\n{tasks_entry.PANEL_BASE}/deliverables"
        if dry:
            results.append({"who": who, "n": len(rows), "sent": False, "text": body})
            continue
        sent = tasks_entry.tell(who, body)
        if sent:
            try:
                bus.publish("bot.push", task_id=0, push_kind="task.morning",
                               chat=str(who), rows=len(rows))
            except Exception:  # noqa: BLE001
                log.warning("bot.push 落库失败（早报已发）", exc_info=True)
        results.append({"who": who, "n": len(rows), "sent": sent})
    return results


if __name__ == "__main__":  # python -m app.task_push --morning [--dry]
    import sys

    if "--morning" in sys.argv:
        for item in morning(dry="--dry" in sys.argv):
            print(item if "--dry" in sys.argv else {k: v for k, v in item.items() if k != "text"})


__all__ = ["push", "_KINDS", "_TERMINAL", "morning", "morning_rows", "files_enabled", "handoff_zip", "send_handoff"]
