#!/usr/bin/env python3
"""wat 的只读 MCP server：把 app 自己的接口做成 妲霏雨 能调的工具。

为什么是 MCP 而不是 DSH 插件：同一份 server 将来 worker 阶段里的 agent 也要用，
插件只服务 brain 一个 profile。这里只做一件事——把 HTTP 接口翻成工具，
鉴权、裁剪、错误措辞都在这一层，模型那边看不见 token。

六个工具（公开名是 `mcp__wat__<name>`）：health / status / tasks / task / schedules / docs。
**一个能动手的都没有**——模型喊「帮我停掉」时它手里没有那种工具，这是设计不是遗漏。
`docs` 是唯一不经过 app 的：它直接 grep 容器里的 `/docs` 与 `/brain/knowledge`，
因为「这份文档到底怎么写的」不该由模型自己拼 `bash + grep`（拼错的姿势比不会更糟）。

传输：stdio（DSH `dsh-mcp-client` 用 `StdioClientTransport` 拉起本进程），
一行一条 JSON-RPC 2.0。**不要往 stdout 打别的东西**，日志一律走 stderr。

环境变量：
  WAT_BOT_TOKEN  必填，app 的 `X-Bot-Token`（就是 .env 里的 `BOT_TOKEN`）
  WAT_BASE_URL   默认 http://app:8010
  WAT_TIMEOUT    每次 HTTP 的秒数，默认 10

只用标准库：镜像里只补了一个 python3（见 brain/Dockerfile 的 APT_MIRROR），
不把 app 的依赖拖进来。
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

NAME = "wat"
VERSION = "0.2.0"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

# docs 工具：只认这两个目录，别的一律不读（不读 /brain/memory、不读仓库根，根上有 .env）。
DOC_DIRS = ("/docs", "/brain/knowledge")
DOC_LIMIT = 6          # 一次最多回几条命中
DOC_MAX_MATCHES = 40   # 命中的行最多扫这么多，够了，再多模型也不会看
DOC_CTX = 0            # 每条命中只给那一行，带行号；要上下文让它自己 read 那份文件
DOC_SKIP = (".git", "node_modules", ".venv", "__pycache__")
DOC_MAX_BYTES = 512 * 1024


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


BASE = _env("WAT_BASE_URL", "http://app:8010").rstrip("/")
TOKEN = _env("WAT_BOT_TOKEN")
TIMEOUT = float(_env("WAT_TIMEOUT") or 10)


def _log(*parts: object) -> None:
    print(*parts, file=sys.stderr, flush=True)


def get(path: str) -> dict:
    """GET 一个 app 接口。错误一律变成人话文本，让模型看得懂、也能说出口。"""
    if not TOKEN:
        raise RuntimeError("WAT_BOT_TOKEN 没配，我这个进程连不上 app")
    req = urllib.request.Request(
        BASE + path, headers={"X-Bot-Token": TOKEN, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:200]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"{path} → {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"连不上 app（{BASE}{path}）：{exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{path} 返回的不是 JSON：{exc}") from exc


# ----------------------------------------------------------------- 裁出来的几把工具


def tool_health() -> str:
    data = get("/health")
    parts = [f"状态 {data.get('status', '?')}"]
    if data.get("degraded"):
        parts.append("降级：" + "、".join(map(str, data["degraded"])))
    comps = data.get("components") or {}
    if comps:
        parts.append(
            "组件：" + "，".join(
                f"{k}={'ok' if (v or {}).get('ok') else '坏'}" for k, v in comps.items()
            )
        )
    return "；".join(parts)


def tool_status() -> str:
    data = get("/api/monitor")
    if not data.get("ok"):
        return f"读不到监控：{data.get('detail')}"
    nums = data.get("numbers") or {}
    lines = []
    for key in ("running", "queued", "done", "failed", "waiting_approval",
                "alerts_open", "alerts_high", "bad_runs", "circuits",
                "cost_today_usd", "cost_total_usd"):
        if key in nums:
            value = nums[key]
            if isinstance(value, float):
                value = round(value, 4)
            lines.append(f"{key}={value}")
    budget = data.get("daily_budget") or {}
    if budget:
        lines.append(
            f"日预算 已用 ${round(float(budget.get('spend') or 0), 4)}"
            f" / 上限 ${round(float(budget.get('limit') or 0), 2)}"
        )
    alerts = data.get("alerts") or []
    live = [a for a in alerts if a.get("state") == "open"][:3]
    for a in live:
        note = (a.get("detail") or {}).get("text") or (a.get("detail") or {}).get("message") or ""
        lines.append(f"告警[{a.get('severity')}] {a.get('kind')}：{str(note)[:80]}")
    return "\n".join(lines) or "监控接口没给数字"


def tool_tasks(limit: int = 10) -> str:
    data = get(f"/api/tasks?limit={max(1, min(int(limit), 50))}")
    if not data.get("ok"):
        return f"读不到任务：{data.get('detail')}"
    rows = data.get("tasks") or []
    if not rows:
        return "一条任务都没有"
    out = []
    for t in rows:
        out.append(
            f"#{t['id']} {t.get('title')} · {t.get('stage')} · {t.get('status')}"
            f" · ${round(float(t.get('spent_usd') or 0), 4)} · {t.get('updated_at')}"
        )
    queue = data.get("queue") or {}
    if queue:
        out.append("队列：" + "，".join(f"{k}={v}" for k, v in queue.items()))
    return "\n".join(out)


def tool_task(task_id: int) -> str:
    data = get(f"/api/task/{int(task_id)}")
    task = data.get("task") or {}
    if not task:
        return f"没有任务 {task_id}"
    out = [
        f"#{task.get('id')} {task.get('title')}",
        f"阶段 {task.get('stage')} · 状态 {task.get('status')}"
        f" · 花费 ${round(float(task.get('spent_usd') or 0), 4)}"
        f" / 预算 ${round(float(task.get('budget_usd') or 0), 2)}",
    ]
    if task.get("waiting_approval"):
        out.append(f"卡在：{task['waiting_approval']}")
    events = (data.get("events") or [])[-4:]
    for ev in events:
        payload = ev.get("payload") or {}
        note = payload.get("message") or payload.get("detail") or payload.get("note") or ""
        out.append(f"· {ev.get('ts')} {ev.get('kind')} {str(note)[:70]}")
    bad = [g for g in (data.get("gates") or []) if g.get("result") == "fail"][-3:]
    for g in bad:
        out.append(f"! 门禁 {g.get('gate')} exit {g.get('exit_code')}")
    return "\n".join(out)


def tool_schedules() -> str:
    data = get("/api/schedules")
    rows = data.get("schedules") or []
    if not data.get("ok"):
        return f"读不到日程：{data.get('detail')}"
    if not rows:
        return "没有日程"
    out = []
    for s in rows:
        out.append(
            f"#{s.get('id')} {s.get('name') or s.get('title') or ''}"
            f" · {s.get('trigger')} {s.get('expr')}"
            f" · {'开' if s.get('enabled') else '关'}"
            f" · 下次 {s.get('next_run_at') or '?'}"
            f" · 上次任务 {s.get('last_task_id') or '-'}"
            + (f" · 上次出错 {str(s.get('last_error'))[:60]}" if s.get("last_error") else "")
        )
    return "\n".join(out)


def tool_docs(query: str, limit: int = DOC_LIMIT) -> str:
    """在 /docs 与 /brain/knowledge 里按关键词找行。命中给「文件:行号: 那一行」。"""
    words = [w for w in re.split(r"\s+", str(query or "").strip()) if w]
    if not words:
        raise ValueError("query 不能空——写你要找的词，比如「mem_limit」或「NapCat 掉登录」")
    # 全部词都要出现（AND），大小写不敏感；词之间顺序随意。
    pattern = re.compile("|".join(re.escape(w) for w in words), re.I)
    hits: list[tuple[str, int, str]] = []
    scanned = 0
    for root_dir in DOC_DIRS:
        if not os.path.isdir(root_dir):
            continue
        for base, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d not in DOC_SKIP]
            for name in files:
                if not name.lower().endswith((".md", ".txt", ".yaml", ".yml", ".json")):
                    continue
                path = os.path.join(base, name)
                try:
                    if os.path.getsize(path) > DOC_MAX_BYTES:
                        continue
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        for no, line in enumerate(fh, 1):
                            scanned += 1
                            if not pattern.search(line):
                                continue
                            # AND：每个词都得在这行里
                            low = line.lower()
                            if not all(w.lower() in low for w in words):
                                continue
                            hits.append((path, no, line.strip()[:200]))
                            if len(hits) >= DOC_MAX_MATCHES:
                                break
                except OSError:
                    continue
                if len(hits) >= DOC_MAX_MATCHES:
                    break
            if len(hits) >= DOC_MAX_MATCHES:
                break
        if len(hits) >= DOC_MAX_MATCHES:
            break
    if not hits:
        return (f"在 {'、'.join(DOC_DIRS)} 里没找到「{query}」"
                f"（扫了 {scanned} 行）——要么换个词，要么这份文档里真没写。")
    out = [f"「{query}」命中 {len(hits)} 处（按文件顺序，最多给 {max(1, int(limit))} 条）："]
    for path, no, line in hits[: max(1, min(int(limit), DOC_LIMIT))]:
        out.append(f"{path}:{no}: {line}")
    if len(hits) > int(limit):
        out.append(f"（还有 {len(hits) - int(limit)} 条没列；要看全文就 read 上面那个文件）")
    return "\n".join(out)


TOOLS = [
    {
        "name": "health",
        "description": "看整站现在健康不健康（数据库、网关、worker、监控线程）。回答「它现在正常吗」之前先查这个。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "run": tool_health,
    },
    {
        "name": "status",
        "description": "看今天的开销、跑着的任务数、还有哪些没关的告警。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "run": tool_status,
    },
    {
        "name": "tasks",
        "description": "列出最近的任务（编号、标题、阶段、状态、花费、更新时间）和队列深度。",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50,
                                    "description": "要几条，默认 10"}},
            "additionalProperties": False,
        },
        "run": lambda limit=10: tool_tasks(limit),
    },
    {
        "name": "task",
        "description": "看一个任务的详情：阶段、状态、花了多少、卡在哪、最近几条事件、失败的门禁。",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer", "description": "任务编号"}},
            "required": ["task_id"],
            "additionalProperties": False,
        },
        "run": lambda task_id: tool_task(task_id),
    },
    {
        "name": "schedules",
        "description": "看定时日程：cron、开关、下次什么时候跑。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "run": tool_schedules,
    },
    {
        "name": "docs",
        "description": (
            "在项目文档（/docs）和知识库（/brain/knowledge）里按关键词找原文行。"
            "回答「我们这套系统怎么做的 / 某个配置是多少 / 某件事做了没」之前先查这个，"
            "别凭印象说。命中给「文件:行号: 那一行」，要上下文再 read 那个文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "要找的词，多个词用空格隔开（全部都要出现），比如「NapCat 登录」"},
                "limit": {"type": "integer", "minimum": 1, "maximum": DOC_LIMIT,
                          "description": "最多列几条，默认 6"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "run": lambda query, limit=DOC_LIMIT: tool_docs(query, limit),
    },
]


# --------------------------------------------------------------------- JSON-RPC


def respond(msg_id, result=None, error=None) -> None:
    body = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    sys.stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def text_result(text: str, *, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def handle(method: str, params: dict):
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        return {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": NAME, "version": VERSION},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{k: t[k] for k in ("name", "description", "inputSchema")} for t in TOOLS]}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if tool is None:
            raise KeyError(name)
        try:
            return text_result(tool["run"](**args))
        except TypeError as exc:
            return text_result(f"参数不对：{exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001
            # 错误原样回给模型，不许吞、也不许它自己编一个状态出来。
            return text_result(f"{type(exc).__name__}: {exc}", is_error=True)
    raise NotImplementedError(method)


def main() -> int:
    # Windows 上 stdout 默认是本地代码页，JSON 里的中文会被打成 GBK，对端读到乱码。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if not TOKEN:
        _log(f"[{NAME}] 警告：WAT_BOT_TOKEN 没配，工具会全部报错")
    _log(f"[{NAME}] 起来了：{BASE}（只有只读工具）")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _log(f"[{NAME}] 不是 JSON，跳过：{exc}")
            continue
        method = msg.get("method") or ""
        msg_id = msg.get("id")
        if msg_id is None:  # 通知（notifications/initialized 之类）不回应
            continue
        try:
            respond(msg_id, handle(method, msg.get("params") or {}))
        except KeyError as exc:
            respond(msg_id, error={"code": -32602, "message": f"没有这个工具：{exc.args[0]}"})
        except NotImplementedError:
            respond(msg_id, error={"code": -32601, "message": f"不支持 {method}"})
        except Exception as exc:  # noqa: BLE001
            respond(msg_id, error={"code": -32603, "message": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
