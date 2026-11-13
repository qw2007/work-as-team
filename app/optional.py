"""可选组件：主系统按**名字**找 bot，找不到就当这个部署没装。

为什么单独一个模块：`main.py`、`notify.py`、`monitor.py`、`worker.py`、`api_v1.py`
都要问「bot 在不在」「让它做一件事」，如果各自 `from .bot import ...`，那拆包就白拆了
——删掉 `app/bot/` 还得回来改五处 import。这里只做一件事：按字符串加载，失败返回 None。

不做缓存：importlib 自己有 `sys.modules`，二次调用几乎零成本；缓存反而会让
「装上去之后不重启就永远看不到」这种坑复活。
"""

from __future__ import annotations

import importlib


def bot():
    """返回 `app.bot` 包，没装（或依赖缺）时返回 None。"""
    try:
        return importlib.import_module("app.bot")
    except ImportError:
        return None
