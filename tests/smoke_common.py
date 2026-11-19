"""冒烟共用的地基：路径、计数、失败汇总、额度还原。

拆成两份文件（`tests/test_smoke.py` 面板 / `tests/test_smoke_bot.py` bot）之后，
两份都要的东西放这里——**单一份**，不复制。各节仍然照旧写平铺的 `check(...)`。

一次 import 就把两边都要的模块都拿进来：`from smoke_common import *`。
这样切文件时各节一行都不用改（`db`、`templates`、`bot_chat` 这些名字照旧可用）。
真正拆仓时，bot 那份的这份地基要删掉面板那几个 import —— 那时再看，
现在只要保证两边都跑得通。

三条约定：
- 计数只有一个来源（这里的 `check()` 与 `bump()`），各节不许自己 `checks += N`；
- `FAIL` 与 `PASS` 只由 `finish()` 打印，所以「跑完了」与「都过了」不会混在一起；
- 真人的聊天额度开跑前记下、收尾放回（`wat:bot:brain:<日期>` 是全局计数器）。
"""

from __future__ import annotations

import asyncio  # noqa: F401  —— 有的节自己 import，也有的节靠这里
import atexit
import base64  # noqa: F401
import datetime as _datetime_mod  # noqa: F401
import hashlib  # noqa: F401  —— 各节直接用
import inspect  # noqa: F401
import json  # noqa: F401
import os
import re  # noqa: F401
import shutil  # noqa: F401
import sys
import tempfile  # noqa: F401
import time  # noqa: F401
import uuid  # noqa: F401
import zipfile  # noqa: F401
from datetime import datetime, timedelta, timezone  # noqa: F401
from pathlib import Path

R = Path(__file__).resolve().parent.parent
_R = R  # 老的节用私有名，两套都留着
if str(R) not in sys.path:
    sys.path.insert(0, str(R))

import jinja2  # noqa: E402,F401
from app import (agent, competitions, contract, db, dispatch, docs,  # noqa: E402,F401
                 escalate, gates, gateway, judge, keys, kill, monitor, notify,
                 plan as plan_mod, planner, policies, prompts, registry, scheduler,
                 sandbox, submit as submitmod, templates, tools, worker)
from app import eval as evalmod  # noqa: E402,F401
from app import main as mainmod  # noqa: E402,F401
from app.contract import HOOKS, STATUSES, TIERS  # noqa: E402,F401
from app.templates import TemplateError, list_templates, load_template, validate  # noqa: E402,F401
from app.worker import entry_box  # noqa: E402,F401

# 冒烟里一律直读库：`/v1` 在这台机器上是活的（app 与冒烟同容器），
# 各节用 `db.xxx = lambda …` 打的桩会被真实数据绕过、断言随机红。
os.environ["BOT_DATA_SOURCE"] = "db"
from app.bot import api_client, bot_chat, bot_onebot, ingress as ingressmod, tasks_entry  # noqa: E402,F401
from app.bot import approval_remind  # noqa: E402,F401 —— B4：超时提醒
from app.bot import task_push  # noqa: E402,F401 —— B2：任务进展推送
from app.bot.tasks_entry import approval_code  # noqa: E402,F401

failures: list[str] = []
checks = 0


def check(cond: bool, what: str) -> None:
    global checks
    checks += 1
    if not cond:
        failures.append(what)


def bump(n: int = 1) -> None:
    """少数几节一次验多条（`assert` 串 + `checks += N`），统一走这里。"""
    global checks
    checks += n


def rejects(doc: dict, what: str) -> None:
    """断言这份模板会被 validate 拒绝。"""
    bump()
    try:
        validate(doc, source="<negative case>")
    except TemplateError:
        return
    failures.append(f"{what} — but it was accepted")


def finish(tail: str = "") -> None:
    """收口：有失败就列出来并以 1 退出，否则打 PASS。"""
    if failures:
        print(f"FAIL  {len(failures)} 条 / {checks} checks")
        for item in failures:
            print(f"  - {item}")
        sys.exit(1)
    print(f"PASS  {checks} checks{tail}")


# --- 别吃掉真人今天的聊天额度 ---------------------------------------------------
# `wat:bot:brain:<日期>` 是**全局**计数器（`BOT_BRAIN_DAILY_MSGS`，默认 200），
# 好几节会走到 `bot_chat.reply()` / `poke()`，每次都加一。真机实测：连跑两遍冒烟，
# 剩余额度从 200 掉到 110，当晚真人就被自己的测试挡住了。
_chat_client = None
_chat_key = None
_chat_quota_before = None
try:
    _chat_client = bot_chat._client()
    _chat_key = bot_chat._brain_key()
    _chat_quota_before = _chat_client.get(_chat_key) if _chat_client is not None else None
except Exception:  # noqa: BLE001  —— 记不到原值就不管，冒烟本身不能因此失败
    _chat_client = None


def restore_chat_quota() -> None:
    if not (_chat_client and _chat_key):
        return
    try:
        if _chat_quota_before is None:
            _chat_client.delete(_chat_key)
        else:
            _chat_client.set(_chat_key, _chat_quota_before)
    except Exception:  # noqa: BLE001
        pass


atexit.register(restore_chat_quota)  # 正常跑完 / sys.exit(1) 都会还原
