"""bot 访问主系统数据面的唯一出口（`/v1`）。

为什么要有这一层：bot 搬进自己的包之后还在直读 `db`，那是「结构上解耦、数据上没解耦」——
主系统的表结构一动，bot 会悄悄错，而且错在语义上（读到一半的旧字段），不会抛异常。

三条规矩（来自 `docs/decoupling-bot-web.md` 与 `docs/v1-bot-data.md`）：

1. 只用 `/v1`。新代码不许再写 `db.`；存量按 `docs/v1-bot-data.md` 的清单逐步迁。
2. **4xx 是结论，5xx 与网络是暂时失败**。超时 3 秒、重试 1 次；`ApiError.code` 给调用方
   分支用（`404` 与 `401` 要分开处理：前者是「没有」，后者是「令牌不对」）。
3. 令牌只从环境读：`SERVICE_TOKEN`，过渡窗口内也接受 `SERVICE_TOKEN_PREV`。
   没配令牌时 `/v1` 整体不注册（面板线的选择），这时调用会得到 404——不是「权限不足」。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 3.0
RETRIES = 1


class ApiError(Exception):
    """`/v1` 这次没成。`code` 是 HTTP 状态码，网络/超时为 0——调用方按它分支。"""

    def __init__(self, code: int, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"HTTP {code}: {detail}" if code else str(detail))


def base() -> str:
    return (os.environ.get("API_BASE_URL") or "http://127.0.0.1:8010").rstrip("/")


def _tokens() -> list[str]:
    out = [os.environ.get("SERVICE_TOKEN") or "",
           os.environ.get("SERVICE_TOKEN_PREV") or ""]
    return [t.strip() for t in out if t and t.strip()]


def _detail(raw: bytes, code: int) -> str:
    try:
        body = json.loads(raw.decode() or "{}")
    except ValueError:
        return (raw[:200].decode("utf-8", "replace") or f"HTTP {code}")
    if isinstance(body, dict):
        # 主系统的拒绝形如 `{"code": "daily_limit", "message": "…"}`。
        # 码要留下来：调用方靠它翻人话，只留一句中文就只能靠猜。
        code_word = str(body.get("code") or "").strip()
        text = str(body.get("detail") or body.get("message") or body)[:200]
        return f"{code_word}: {text}" if code_word else text
    return str(body)[:200]


def request(method: str, path: str, *, params: dict | None = None,
            body: dict | None = None) -> dict:
    """打一次 `/v1`。成功返回解析后的 JSON；失败抛 `ApiError`。"""
    url = base() + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    payload = None if body is None else json.dumps(body).encode("utf-8")
    tokens = _tokens() or [""]
    last = ApiError(0, "没发出请求")
    for attempt in range(RETRIES + 1):
        for token in tokens:
            req = urllib.request.Request(url, data=payload, method=method)
            if token:
                req.add_header("Authorization", "Bearer " + token)
            if payload is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    return json.loads(resp.read().decode("utf-8") or "{}")
            except urllib.error.HTTPError as exc:
                detail = _detail(exc.read(), exc.code)
                # 4xx 是结论（没这个任务、令牌不对），重试没有意义
                if exc.code < 500:
                    raise ApiError(exc.code, detail) from None
                last = ApiError(exc.code, detail)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                last = ApiError(0, f"{type(exc).__name__}: {exc}")
        if attempt < RETRIES:
            time.sleep(0.2)
    raise last


def get(path: str, **params) -> dict:
    return request("GET", path, params=params)


def post(path: str, body: dict) -> dict:
    return request("POST", path, body=body)


# —— 已有端点的小包装（只包 bot 真会用的那几个） -------------------------------------

def events(since_id: int | None = None, limit: int = 50,
           kind: str | None = None) -> list[dict]:
    """事件按 id **正序**（`/v1/events` 的约定：订阅方从头往后追）。

    `kind` 交给服务端的 `?kind=`（`db06955f` 起支持），客户端再筛一遍兜底老版本。
    """
    data = get("/v1/events", since_id=since_id, limit=limit, kind=kind)
    rows = [r for r in (data.get("events") or []) if isinstance(r, dict)]
    if kind:
        # 服务端（`db06955f`）已经支持 ?kind=；这里再筛一遍是兜底：
        # 老版本主系统会忽略这个参数，直接返回全量。
        rows = [r for r in rows if r.get("kind") == kind]
    return rows


def bot_state() -> dict:
    return get("/v1/bot/state")


def tasks(status: str | None = None, limit: int = 20,
          since_hours: int | None = None) -> list[dict]:
    """任务列表。`since_hours` 不传 = 与老行为一致（最近 limit 条）。"""
    data = get("/v1/tasks", status=status, limit=limit, since_hours=since_hours)
    rows = data.get("tasks") or data.get("items") or []
    return [r for r in rows if isinstance(r, dict)]


def task_docs(task_id: int) -> dict:
    """一次取八份交接文档（`GET /v1/tasks/{id}/docs`）。

    返回 `{"task_id":…, "docs": {名字: 正文}, "missing": [缺的名字]}`。
    **缺文档不是错误**（deliver 没跑完就是这样），只有任务号不存在才 404 →
    调用方按 `ApiError.code == 404` 处理成「这个任务不归我发」，不要重试。
    """
    return get(f"/v1/tasks/{int(task_id)}/docs")


def task(task_id: int) -> dict:
    """单任务详情。返回 `{"task": …, "artifacts": …, "gates": …, "decisions": …}`。"""
    return get(f"/v1/tasks/{int(task_id)}")
