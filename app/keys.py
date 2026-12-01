"""虚拟 Key 与预算四道线：§L265 第二半 ＋ §3.11。

**为什么一个任务一个 key**：规格把「每个 Agent 发一个 LiteLLM 虚拟 Key（带自己的
预算）」冻结成了形态。本系统里一个任务的每次模型调用都由同一个进程代跑，所以
「一个 Agent」落成「一个任务」——库里每行 span 记着它那次调用用的是哪个 key。

**为什么预算交给网关而不是自己算**：§3.11 的冻结修正写得很清楚——四道线改为
LiteLLM 的 `max_budget` / `rpm` 声明式配置，不自建额度监控器。自己算的账永远是
**事后**的，而网关是在**发起调用的那一刻**拒掉超额请求。这两者的区别在出事那天
才看得见；平时都显示成「差不多超了」。

**我们只保留一件自己做的事**：四道线的阈值语义。「剩余 10% 就不再接新任务」
不是网关的字段，它是调度侧的决策；而它读的是网关的账本（`team/info`），
不是自己另记一份。

**账本分两层**：
    team（日额度）  一个「团队」装今天所有的花费，`budget_duration: 1d` 自动重置
    task key        一个任务一个，`max_budget` = 这个任务还剩多少

所以「今天已经花完了」由 team 的 `max_budget` 兜底，「这个任务超了」由 task key
的 `max_budget` 兜底。二者都是网关拒绝，不是我们拒绝。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .config import get_settings

TIMEOUT_S = 15.0

# 规格 §3.11 的四道线，阈值写成人能读的比例（**剩余**，不是已用）。
WARN_AT = 0.20         # 剩余 20% 预警
STOP_NEW_AT = 0.10     # 剩余 10% 停止新任务
SWITCH_AT = 0.05       # 剩余 5% 强制切换（降到更便宜的档位）
PAUSE_AT = 0.01        # 剩余 1% 暂停

# 从最严重到最轻：查表时第一个命中的就是答案，顺序错了会把「暂停」读成「预警」。
LINES = (
    ("pause", PAUSE_AT),
    ("switch", SWITCH_AT),
    ("stop_new", STOP_NEW_AT),
    ("warn", WARN_AT),
)

LINE_TEXT = {
    "ok": "额度充足",
    "warn": "剩余不足 20%：预警",
    "stop_new": "剩余不足 10%：停止接新任务",
    "switch": "剩余不足 5%：强制降到便宜的档位",
    "pause": "剩余不足 1%：暂停",
}

# 团队别名固定，不按天改：`budget_duration: 1d` 会让它的 spend 自己按天重置。
TEAM_ALIAS = "work-as-team"


class KeysError(RuntimeError):
    """网关侧的动作没做成。**不要**把它当成「预算用完了」——那是 422 且带明文。"""


# 网关拒绝时的正文特征。放在这个模块里，因为「预算」这个词的用法归预算模块管。
BUDGET_REFUSAL = "Budget has been exceeded"


def is_budget_refusal(note: str | None) -> bool:
    """这次失败是不是「钱不够」，而不是「代码/模型不对」。

    这个区分是给调度用的：钱不够不是缺陷，把任务标成 `failed` 会让人去查
    一段根本没跑起来的代码；正确结局是停在原地等人决定（加额度或放弃）。
    网关那边四道线的 `pause` 是**计划内**的闸门，而这里是它抢在调度之前
    拒绝（两个任务抢同一个额度、或者额度在一阶段中途被花穿），两种都要落成
    「等钱」，不是「坏了」。
    """
    return bool(note) and BUDGET_REFUSAL in str(note)


def line(ratio: float) -> str:
    """剩余比例 → 四道线里的一条。纯函数，测试用不着网关。"""
    for name, threshold in LINES:
        if ratio <= threshold:
            return name
    return "ok"


def _base() -> str:
    return get_settings().litellm_base_url.rstrip("/")


def _master() -> str:
    key = get_settings().litellm_master_key
    if not key:
        raise KeysError("没有 LITELLM_MASTER_KEY，网关的管理接口用不了")
    return key


def _request(method: str, path: str, body: dict | None = None, *, key: str | None = None) -> dict:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        _base() + path,
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {key or _master()}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            raw = reply.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise KeysError(f"网关 {method} {path} 返回 {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise KeysError(f"网关 {method} {path} 连不上：{type(exc).__name__}: {exc}") from exc
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise KeysError(f"网关 {method} {path} 回的不是 JSON：{raw[:200]!r}") from exc


def _seconds(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _normalise(spend: object, budget: object) -> dict:
    """把网关的两种账本形状归一成同一份读数。

    `max_budget` 为 None 表示**没设上限**，不是「上限 0」。这里的 `ratio` 因此
    在没上限时是 1.0（额度充足），而不是除零或者 0（读成「已经用光」）。
    """
    spent = _seconds(spend)
    limit = _seconds(budget)
    if limit <= 0:
        return {"spend": spent, "max_budget": None, "remaining": None, "ratio": 1.0}
    remaining = max(limit - spent, 0.0)
    return {
        "spend": round(spent, 6),
        "max_budget": round(limit, 6),
        "remaining": round(remaining, 6),
        "ratio": round(remaining / limit, 4),
    }


def team() -> dict:
    """团队（＝今天的额度）的账本。没建过就返回 `{"team_id": None}`。"""
    listing = _request("GET", "/team/list")
    rows = listing if isinstance(listing, list) else listing.get("teams", [])
    for row in rows or []:
        if isinstance(row, dict) and row.get("team_alias") == TEAM_ALIAS:
            detail = _request("GET", f"/team/info?team_id={row['team_id']}")
            info = detail.get("team_info", detail)
            numbers = _normalise(info.get("spend"), info.get("max_budget"))
            return {"team_id": row["team_id"], **numbers, "budget_duration": info.get("budget_duration")}
    return {"team_id": None, "spend": 0.0, "max_budget": None, "remaining": None, "ratio": 1.0}


def ensure_team(budget_usd: float | None = None) -> dict:
    """建出（或纠正）今天的额度。幂等：已存在就只补预算，不重建。"""
    limit = get_settings().daily_budget_usd if budget_usd is None else budget_usd
    current = team()
    if current["team_id"]:
        if limit > 0 and abs((current["max_budget"] or 0.0) - limit) > 1e-9:
            _request("POST", "/team/update", {"team_id": current["team_id"], "max_budget": limit})
            return team()
        return current
    if limit <= 0:
        return current
    created = _request(
        "POST",
        "/team/new",
        {
            "team_alias": TEAM_ALIAS,
            "max_budget": limit,
            "budget_duration": "1d",
            # 团队预算按天重置；重置时刻由网关算，不需要我们存「今天」是哪天。
            "metadata": {"note": "§3.11 的四道线读这里"},
        },
    )
    return team() if created.get("team_id") else current


def mint(*, alias: str, budget_usd: float, rpm: int | None = None, metadata: dict | None = None) -> dict:
    """给一个任务发一把带预算的 key。

    `budget_usd <= 0` 时**不发**（返回 `{"key": None}`）：预算未知不等于无限预算，
    也不等于零预算——前者会让一个失控任务跑到底，后者会让一个正常任务立刻撞墙。
    调用方在没有 key 时回落到 master key，行为与 D9 之前一致。
    """
    if budget_usd <= 0:
        return {"key": None, "max_budget": None, "reason": "任务没设预算，不签发虚拟 key"}
    info = ensure_team()
    body: dict = {
        "key_alias": alias,
        "max_budget": round(budget_usd, 6),
        "rpm_limit": rpm or get_settings().task_rpm,
        "metadata": {"alias": alias, **(metadata or {})},
    }
    if info.get("team_id"):
        body["team_id"] = info["team_id"]
    reply = _request("POST", "/key/generate", body)
    token = reply.get("key")
    if not token:
        raise KeysError(f"网关没返回 key：{reply}")
    return {"key": token, "max_budget": body["max_budget"], "rpm": body["rpm_limit"], "team_id": info.get("team_id")}


def spend(key: str) -> dict:
    """一把 key 的账本。这是**权威**花费，不是响应头里的估算。"""
    reply = _request("GET", f"/key/info?key={key}")
    info = reply.get("info", reply)
    return _normalise(info.get("spend"), info.get("max_budget"))


def spend_logs(*, start_date: str | None = None, end_date: str | None = None) -> list[dict]:
    """网关的逐次调用账本（`/spend/logs`）。按日期过滤时两端都含。

    为什么读它而不是只读团队总额：团队总额只能回答「花了多少」，回答不了「花在哪个
    任务上」。任务页要的是后者，而 `metadata` 里正好有 `task_id`——`app/agent.py`
    每次调用都把这个头带给网关，就是为这件事留的口子。

    网关版本之间这里有差异：有的回裸数组，有的包一层 `{"data": [...]}`。两种都接，
    认不出来就当空账（空账让页面显示「读不到」，比编一个 0 诚实）。
    """
    params = {}
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    path = "/spend/logs"
    if params:
        path = f"{path}?{urllib.parse.urlencode(params)}"
    reply = _request("GET", path)
    rows = reply if isinstance(reply, list) else (reply.get("data") or [])
    return [r for r in rows if isinstance(r, dict)]


def revoke(key: str) -> bool:
    """回收。key 已经不在（或网关抖了）时返回 False，不抛——收尾路径不该再炸一次。"""
    try:
        _request("POST", "/key/delete", {"keys": [key]})
        return True
    except KeysError:
        return False


def state() -> dict:
    """给第 ⑤ 页看的一段：今天的额度、已花、还剩几成、现在在第几道线。"""
    try:
        numbers = ensure_team()
    except KeysError as exc:
        return {"ok": False, "error": str(exc)}
    name = line(numbers["ratio"])
    return {
        "ok": True,
        "team_alias": TEAM_ALIAS,
        "team_id": numbers.get("team_id"),
        "spend": numbers["spend"],
        "max_budget": numbers["max_budget"],
        "remaining": numbers["remaining"],
        "ratio": numbers["ratio"],
        "line": name,
        "line_text": LINE_TEXT[name],
        "lines": [{"name": n, "at": t, "text": LINE_TEXT[n]} for n, t in LINES],
    }
