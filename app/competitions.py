"""规格里没有单列这一节，但它把「只有某个比赛成立」的常量收在一处。

`config/competitions.yaml` 是唯一事实来源：id 列、标签列、合法标签值、测试行数。
三个使用点：

1. `app/submit.py`：校验提交物的列名与标签（提交前），并决定 `-c <competition>`；
2. `app/gates.py`：把 `SANDBOX_COMPETITION` / `SANDBOX_LABELS` / `SANDBOX_ID_COLUMN`
   注入门禁沙箱，Q12 据此断言形状（门禁是数据，但「哪个比赛的形状」不是常量）；
3. 冒烟：换赛题时先在这里加行，再加断言。

换赛题 = 改 `.env` 的 `KAGGLE_COMPETITION`，不需要改代码；没有这一行则退回
`default`（titanic），并在 `/api/config` 里如实显示当前生效值。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config" / "competitions.yaml"


class CompetitionError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def load() -> dict:
    try:
        doc = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as exc:
        raise CompetitionError(f"找不到 {CONFIG}；换赛题必须靠它") from exc
    comps = doc.get("competitions") or {}
    if not comps:
        raise CompetitionError(f"{CONFIG} 里没有 competitions 段")
    return {"default": str(doc.get("default") or "titanic"), "competitions": comps}


def ids() -> list[str]:
    return sorted(load()["competitions"])


def current() -> dict:
    """当前生效的比赛：.env 的 KAGGLE_COMPETITION，缺省用 default。"""
    doc = load()
    want = (os.environ.get("KAGGLE_COMPETITION") or doc["default"]).strip()
    if want not in doc["competitions"]:
        raise CompetitionError(
            f"KAGGLE_COMPETITION={want!r} 不在 {CONFIG} 里（已登记：{'、'.join(ids())}）"
        )
    return {"competition": want, **doc["competitions"][want]}


def label_values() -> list[str]:
    return [str(v) for v in current()["labels"]]


def sandbox_env() -> dict[str, str]:
    """给门禁沙箱的只读事实。门禁命令不许联网，但可以知道自己在校验哪个比赛。"""
    cur = current()
    return {
        "SANDBOX_COMPETITION": cur["competition"],
        "SANDBOX_ID_COLUMN": str(cur["id_column"]),
        "SANDBOX_LABELS": ",".join(str(v) for v in cur["labels"]),
    }
