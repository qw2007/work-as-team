"""导航栏：面板提供机制，各功能贡献自己的一项。

为什么要有这个文件：`<nav>` 原来手抄在 9 个模板里，新增一项要改 9 处——
「装了 bot 才显示这一项」因此只能靠前端隐藏，而隐藏会被 URL 直接绕过去。
把导航收成一处之后，注册就一行，`web/_nav.html` 是唯一的 `<nav>`。
"""

from __future__ import annotations

import importlib.util
import os
from typing import Callable

# 每项固定形状：{"href": "/bot", "label": "Bot", "order": 90}
# 提供商只给数据，不拼 HTML；href 是站内绝对路径。
Item = dict
Provider = Callable[[], Item | None]

_PROVIDERS: list[Provider] = []

#: 面板自己的固定项。顺序即导航顺序，`order` 留给功能项插空。
CORE: tuple[Item, ...] = (
    {"href": "/", "label": "总览", "order": 10},
    {"href": "/approvals", "label": "审批", "order": 20},
    {"href": "/monitor", "label": "监控", "order": 30},
    {"href": "/kill", "label": "急停", "order": 40},
    {"href": "/deliverables", "label": "交付物", "order": 50},
    {"href": "/schedule", "label": "日程", "order": 60},
    {"href": "/config", "label": "配置", "order": 70},
)


def register(provider: Provider) -> None:
    """注册一个导航提供商；它返回 None 表示「这个功能没装」。"""
    if provider not in _PROVIDERS:
        _PROVIDERS.append(provider)


def clear() -> None:
    """只给测试用。"""
    _PROVIDERS.clear()


def items() -> list[dict]:
    """把每个提供商调一次，丢掉 None，按 order 排序后返回。"""
    out = [dict(it) for it in CORE]
    for provider in list(_PROVIDERS):
        try:
            got = provider()
        except Exception:  # 某个功能坏了不该让整页导航跟着坏
            continue
        if isinstance(got, dict) and got.get("href") and got.get("label"):
            out.append(dict(got))
    out.sort(key=lambda it: (int(it.get("order") or 100), str(it.get("label"))))
    return out


def bot_installed() -> bool:
    """存在性只看部署形态：有没有 NapCat 配置、有没有 bot 模块。

    运行开关（`BOT_ENABLED`）是另一层：它决定「现在开不开」，不影响这一项是否存在。
    """
    try:  # 拆仓后 app.bot 不在面板仓：找不到就当作没有这个入口
        if importlib.util.find_spec("app.bot.bot_onebot") is None:
            return False
    except (ImportError, ModuleNotFoundError, ValueError):
        return False
    return bool(os.environ.get("NAPCAT_API_URL") or os.environ.get("NAPCAT_WS_URL"))


def bot_item() -> dict | None:
    """bot 的导航项：装了就出现，没装就 None（不藏、不占位）。"""
    if not bot_installed():
        return None
    return {"href": "/bot", "label": "Bot", "order": 90}
