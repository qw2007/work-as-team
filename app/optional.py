"""可选组件：主系统按**名字**找 bot，找不到就当这个部署没装。

为什么单独一个模块：`main.py`、`notify.py`、`monitor.py`、`worker.py`、`api_v1.py`
都要问「bot 在不在」「让它做一件事」，如果各自 `from .bot import ...`，那拆包就白拆了
——删掉 `app/bot/` 还得回来改五处 import。这里只做一件事：按字符串加载，失败返回 None。

不做缓存：importlib 自己有 `sys.modules`，二次调用几乎零成本；缓存反而会让
「装上去之后不重启就永远看不到」这种坑复活。
"""

from __future__ import annotations

import importlib
import logging

# 与 app/main.py 同一约定：root 没有 handler，模块名 logger 的 warning 会被吞。
log = logging.getLogger("uvicorn.error")


def bot():
    """返回 `app.bot` 包，没装（或依赖缺）时返回 None。

    `hasattr(mod, "install")` 这一行不是洁癖：目录被遮成空目录、或者解包到一半
    只留下 `__init__.py` 时，`import_module` 会成功而 `install` 不存在——
    **半个 bot 包会把主系统一起拖崩在启动路径上**。宁可当它没装。
    """
    try:
        mod = importlib.import_module("app.bot")
    except ImportError:
        return None
    if not hasattr(mod, "install"):
        log.warning("app.bot 能导入但没有 install（半个包？），当作没装")
        return None
    return mod
