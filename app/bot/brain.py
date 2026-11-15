"""妲霏雨 的大脑：一个跑着 DSH headless 的 sidecar，替掉 app 内那个单轮接口。

为什么是一个 HTTP 客户端而不是把 DSH 拉进进程：DSH 是 Node 程序，app 是 Python。
这一层只做「发一句话、收一段话」，会话、记忆、工具全在对面。

灰度：`BOT_BRAIN_URL` 留空 = 没接（聊天走老路 `agent.ask`）；填了才转。
出事就把那一行清空再 `docker compose up -d app`——**记忆文件不会丢**，它们本来就在仓库里。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

PROFILE = "headless"
DEFAULT_TIMEOUT = 100.0


def url() -> str:
    return (os.environ.get("BOT_BRAIN_URL") or "").strip().rstrip("/")


def ready() -> bool:
    return bool(url())


def timeout() -> float:
    raw = os.environ.get("BOT_BRAIN_TIMEOUT")
    try:
        return max(5.0, float(raw)) if raw else DEFAULT_TIMEOUT
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT


def ask(chat: str, text: str, from_qq: str = "", unlocked: bool = False,
        stickers: list[str] | None = None) -> dict:
    """把一句话交给大脑，返回 {"reply", "ms", "usage"}。失败抛 RuntimeError。

    `from_qq`：群里这条消息是谁说的（QQ 号）。`chat` 仍是会话编号（一个群一段历史），
    发言人只走 `from`——混成一个会让群聊变成「一个人一段历史」。私聊与主动开口传空。

    `unlocked`：这个会话现在是不是「活跃态」（被口令解锁、默认 10 分钟）。
    它决定开场指令里要不要列系统事实与项目状态——`False` 时大脑那边还会补一句
    「不要说系统细节」。不传时 body 与改造前逐字节相同（老调用方不受影响）。

    `stickers`：她能发的表情卡片索引（`名字｜情绪｜什么时候用`）。清单在 app 这边的
    `config/bot/stickers.json`，brain 读不到 config，所以由这里带过去；空列表等于「这一轮没图」。
    """
    base = url()
    if not base:
        raise RuntimeError("没配 BOT_BRAIN_URL")
    payload = {"chat": str(chat), "text": text}
    if from_qq:
        payload["from"] = str(from_qq)
    if unlocked:
        payload["unlocked"] = True
    if stickers:
        payload["stickers"] = list(stickers)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/ask",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout()) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(raw).get("detail") or raw
        except ValueError:
            detail = raw
        raise RuntimeError(f"大脑回了 {exc.code}：{str(detail)[:200]}") from exc
    except Exception as exc:  # noqa: BLE001 —— 连不上就是连不上，别伪装成回答
        raise RuntimeError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc

    if not data.get("ok"):
        raise RuntimeError(str(data.get("detail") or "大脑没给出 ok")[:200])
    reply = (data.get("reply") or "").strip()
    if not reply:
        raise RuntimeError("大脑回了空话")
    return {
        "reply": reply,
        "ms": data.get("ms"),
        "usage": data.get("usage") or {},
        "timing": data.get("timing") or {},
    }


def persona(timeout: float | None = None) -> dict:
    """人格包的生效数值（`GET /persona`）。读不到就返回 {}——主动开口退回出厂值，不影响聊天。

    为什么是 HTTP 而不是直接读文件：app 只挂了 `./config` 与 `./workspaces`，看不见 `/brain`；
    包里的数值由 brain 那边解析（它自己就是读 `brain/persona/pack.json` 的那一方）。
    """
    base = url()
    if not base:
        return {}
    try:
        with urllib.request.urlopen(base + "/persona", timeout=timeout or 5) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 —— 人格包读不到不是故障，退回出厂值继续跑
        return {}


def aliases(timeout: float | None = None) -> dict:
    """叫法映射（`GET /aliases`）：QQ 号 → 他有时候被叫什么。

    读不到返回 `{}`——叫法读不到只是「少认几种叫法」，群聊照旧能靠 @ 与大名被叫到。
    解析格式的活不在这里：app 看不见 `brain/memory/`，那份文件由 brain 读（它自己就挂在那里），
    格式定义在插件里（`readAliases`），我们只消费结果——两边各写一份解析就是 ORDER 事故同款。
    """
    base = url()
    if not base:
        return {}
    try:
        with urllib.request.urlopen(base + "/aliases", timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        return {}
    rows = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {str(k): [str(x) for x in (v or []) if str(x).strip()] for k, v in rows.items()}


def timing(days: int = 1, timeout: float | None = None) -> dict:
    """今天的延迟与 token 汇总（`GET /timing?days=1`）。读不到返回 {}。

    数据由 brain 落盘（`brain/memory/timing.jsonl`）——容器日志活不过一次重启，
    而「今天花了多少、每条多慢」要跨重启看。费用不在这里算：大脑直连厂商，
    网关账本里没有这一路，硬编码单价等于把模型名搬进代码。
    """
    base = url()
    if not base:
        return {}
    try:
        with urllib.request.urlopen(base + f"/timing?days={int(days)}", timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 —— 面板少一块数不是故障
        return {}
    return data if isinstance(data, dict) else {}


def promises(due: bool = True, timeout: float | None = None) -> list[dict]:
    """到点的承诺/追问（`GET /promises?due=1`）。读不到返回 []。

    为什么失败不算故障：到点没兑现只是「少说一句」，把主动说话那一轮弄崩才是故障。
    """
    base = url()
    if not base:
        return []
    path = "/promises?due=1" if due else "/promises"
    try:
        with urllib.request.urlopen(base + path, timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        return []
    rows = data.get("list") if isinstance(data, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)]


def promise_done(pid: str, timeout: float | None = None) -> bool:
    """标记一条已兑现（`POST /promise-done`）。返回改成功了没有。"""
    base = url()
    if not base or not str(pid or "").strip():
        return False
    body = json.dumps({"id": str(pid)}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/promise-done",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        return False
    return bool(data.get("ok"))


def alias_matches(
    text: str, names: list[str] | dict, timeout: float | None = None
) -> list[str] | None:
    """这句里有没有人在叫他们（`POST /alias-match`）。**问不到返回 `None`**，没叫到返回 `[]`。

    判定规则在插件里（`matchesAlias`），我们只发一次请求——app 看不见 `memory/aliases.md`，
    而跨语言各写一份「叫法边界」正则，两份必然漂（「老张飞起来了」就是本地近似版漏的那条）。

    `names` 可以是名字列表，也可以是 `{qq: [叫法]}`（旧调用形状），后者在这里摊平。
    `None` 与 `[]` 必须分开：`[]` 是「问过了，没人叫她」，`None` 是「没问到」——后者调用方
    要退回本地那点判断（至少认她自己的名字），否则 brain 一挂她就聋了。
    """
    base = url()
    if not base or not text:
        return None
    if isinstance(names, dict):
        names = [n for row in names.values() for n in (row or [])]
    body = json.dumps({"text": text, "aliases": list(names or [])}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/alias-match",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 - 问不到 ≠ 没叫她，交给调用方决定怎么退
        return None
    if not isinstance(data, dict) or not data.get("ok"):
        return None
    hits = data.get("hits")
    return [str(h) for h in (hits or []) if str(h).strip()]


def people(limit: int = 8, timeout: float | None = None) -> list[dict]:
    """她记得谁（`GET /people?limit=N`）。读不到返回 []。

    为什么由 brain 解析：这份档案在 `brain/memory/people/<qq>.md`，bot 容器只挂了
    `config/bot`，看不见 `/brain`；而档案格式（头一行的 HTML 注释 + `- 条目`）由插件写，
    我们自己再解析一遍就是第二份格式。这里只消费 brain 摊平后的读数。
    """
    base = url()
    if not base:
        return []
    try:
        with urllib.request.urlopen(base + f"/people?limit={int(limit)}", timeout=timeout or 5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 —— 页面少一块，不影响聊天
        return []
    rows = data.get("people") if isinstance(data, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)]


def state() -> dict:
    """给 /api/monitor 用：大脑接没接、超时多少。不探活（探活会把 3 秒冷启动摊到页面上）。"""
    base = url()
    if not base:
        return {"ok": False, "detail": "没接（BOT_BRAIN_URL 空着，聊天走 app 内老路）", "url": None}
    return {"ok": True, "detail": f"已接（{base}，profile {PROFILE}）", "url": base}
