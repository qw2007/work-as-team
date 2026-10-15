"""钩子注册表（规格 §9：模板禁做的第二件事——不能加载任意代码）。

模板 yaml 里只能出现**已注册的钩子名字**。想让模板做别的事，改的是这个文件，
不是模板文件——这样「模板」永远是一份数据，不是一段可执行的东西。

D1 里注册表是空的，这是对的：现在还没有任何钩子有活可干。
tests/test_smoke.py 用一个**假名字**验证「未注册的钩子会被拒」，机制本身因此
是被证明过的，而不是被假设的。
"""

from __future__ import annotations

from typing import Callable

HOOK_REGISTRY: dict[str, Callable] = {}


def register(name: str) -> Callable[[Callable], Callable]:
    """把一个函数登记为可被模板引用的钩子名字。"""

    def deco(fn: Callable) -> Callable:
        if name in HOOK_REGISTRY:
            raise ValueError(f"hook {name!r} is already registered")
        HOOK_REGISTRY[name] = fn
        return fn

    return deco
