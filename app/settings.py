"""运行时开关：**库优先、env 兜底**。

面板上能改的那几个开关（讨论区开关、自动提交开关、日配额、日预算）以前只活在 `.env`：
改一次要 ssh、要 `up -d`，而重启 app 会把正在跑的任务判成「进程重启中断」。搬进库之后
改一行、下一次读就生效。

三条边界：

1. **只放非密钥**。密钥永远不进这张表，面板只能显示「已设置」。
2. **读失败就退回 env**：库连不上时不能让整个功能判定成关闭，那等于把数据库故障升级成功能故障。
3. **谁能改要留痕**：`set_value()` 的 `actor` 必填（面板传 Access 邮箱），写库同时由调用方记 `decisions`。
"""

from __future__ import annotations

import os

from . import db

# 白名单：键 → (类型, 缺省值, 说明)。白名单之外的键一律拒绝写，
# 这样「面板写入」不会变成「任意改 .env 的入口」。
WHITELIST: dict[str, tuple[str, str, str]] = {
    "INTAKE_ENABLED": ("bool", "1", "建任务前的讨论区；0 = 关（两处入口都会灰掉）"),
    "INTAKE_MAX_TURNS": ("int", "8", "一条讨论最多几轮"),
    "INTAKE_MAX_COST_USD": ("float", "0.02", "一条讨论最多花多少美元"),
    "SUBMIT_ENABLED": ("bool", "0", "真提交总闸；0 = 只允许 dry_run"),
    "DAILY_SUBMIT_MAX": ("int", "", "每天最多真提交几次（空 = 用比赛自己的上限）"),
    "UI_THEME": ("str", "dark", "主题：dark 或 light"),
    "BG_IMAGE": ("str", "", "背景图外链（https://…）；空 = 用 BG_DIR 里的上传图或 web/bg.*"),
    "BG_NAME": ("str", "", "背景图名字：取 BG_DIR/bg-<名字>.<ext>；空 = 用旧的 bg.*"),
    "BG_VIDEO": ("str", "", "背景视频外链（https://…）；空 = 用 web/bg.webm|mp4"),
    "DAILY_BUDGET_USD": ("float", "0", "日预算上限；0 = 不设闸"),
}


def _coerce(key: str, raw: str) -> str:
    """把面板传进来的值规整成库里的字符串形态；非法值抛 ValueError。

    `DAILY_SUBMIT_MAX` 允许空串（= 用比赛自己的上限），别的数字键不允许。
    """
    kind = WHITELIST[key][0]
    text = (raw or "").strip()
    if kind == "bool":
        if text == "":
            # 空串 = 清掉这一行，回到 env/缺省；`0` 才是「明确关掉」。
            # 两者不能合并：合并之后面板「清空」永远等于关，功能再也开不回来。
            return ""
        low = text.lower()
        if low in {"1", "true", "yes", "on"}:
            return "1"
        if low in {"0", "false", "no", "off"}:
            return "0"
        raise ValueError(f"{key} 只接受 1/0，收到 {raw!r}")
    if kind == "int":
        if text == "":
            if key == "DAILY_SUBMIT_MAX":
                return ""
            raise ValueError(f"{key} 需要一个整数")
        number = int(text)
        if number < 0:
            raise ValueError(f"{key} 不能为负")
        return str(number)
    if kind == "float":
        number = float(text or 0)
        if number < 0:
            raise ValueError(f"{key} 不能为负")
        return str(number)
    if kind == "str":
        # 文本键（主题、外链）：只做长度与协议检查，空串 = 清掉这行、回到 env/缺省。
        if len(text) > 500:
            raise ValueError(f"{key} 太长了（上限 500 字符）")
        # BG_NAME 存的是「上传图的名字」（probe-one），不是网址，不能按 URL 校；
        # 其余 str 键（BG_IMAGE / BG_VIDEO / UI_THEME …）仍要求 http(s):// 或白名单前缀。
        if text and key not in ("BG_NAME", "BG_VIDEO") and not text.startswith(("http://", "https://", "dark", "light", "/")):
            raise ValueError(f"{key} 需要 http(s):// 开头的网址")
        return text
    raise ValueError(f"{key} 的类型未知")


def get(key: str, default: str | None = None) -> str:
    """库 → env → default。读库失败时静默退回 env（不让数据库故障变成功能故障）。"""
    try:
        row = db.get_setting(key)
    except Exception:  # noqa: BLE001
        row = None
    if row and row.get("value") not in (None, ""):
        return str(row["value"])
    env = (os.environ.get(key) or "").strip()
    if env:
        return env
    if default is not None:
        return default
    return WHITELIST.get(key, ("str", "", ""))[1]


def flag(key: str) -> bool:
    # 注意别写成 get(key, "0")：那会把「库里是空、env 也没配」判成关，
    # 而白名单的缺省是 1（讨论区默认开着）。空/缺 → 用 WHITELIST 的缺省。
    return get(key).strip().lower() not in {"0", "false", "no", "off"}


def as_int(key: str, default: int) -> int:
    try:
        return int(get(key, str(default)))
    except (TypeError, ValueError):
        return default


def as_float(key: str, default: float) -> float:
    try:
        return max(0.0, float(get(key, str(default))))
    except (TypeError, ValueError):
        return default


def set_value(key: str, value: str, actor: str) -> dict:
    """写一个开关。键必须在白名单里；写库失败直接抛给调用方（面板要看到失败）。"""
    if key not in WHITELIST:
        raise ValueError(f"{key} 不在可写白名单里（面板只能改运行开关，不能改密钥）")
    cleaned = _coerce(key, value)
    return db.set_setting(key, cleaned, actor=actor)


def snapshot() -> list[dict]:
    """给配置页用：每个白名单键的当前值 + 来源（库 / env / 默认）。密钥不在这里。"""
    rows = []
    try:
        stored = {row["key"]: row for row in db.list_settings()}
    except Exception:  # noqa: BLE001
        stored = {}
    for key, (kind, default, note) in WHITELIST.items():
        row = stored.get(key)
        env = (os.environ.get(key) or "").strip()
        if row and row.get("value") not in (None, ""):
            value, source = str(row["value"]), f"库（{row.get('updated_by') or '?'} 改）"
        elif env:
            value, source = env, ".env"
        else:
            value, source = default, "默认"
        rows.append({"key": key, "kind": kind, "value": value, "source": source, "note": note})
    return rows


def source(key: str) -> str:
    """这个键现在是从哪儿读出来的：`db` / `env` / `default`。

    `/v1` 契约要把它报给调用方，让人一眼看出「页面上改的值到底生效了没有」。
    """
    for entry in snapshot():
        if entry.get("key") == key:
            return str(entry.get("source") or "default")
    return "default"