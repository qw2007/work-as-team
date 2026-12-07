"""规格里没有单列这一节，但它把「只有某个比赛成立」的常量收在一处。

`config/competitions.yaml` 是唯一事实来源：id 列、标签列、合法标签值、测试行数，
以及**这个比赛的口径**（主指标、CV 切法、验收线）。

四个使用点：

1. `app/submit.py`：校验提交物的列名与标签（提交前），并决定 `-c <competition>`；
2. `app/gates.py`：把 `SANDBOX_COMPETITION` / `SANDBOX_ID_COLUMN` / `SANDBOX_LABELS`
   以及口径三条 `SANDBOX_METRIC` / `SANDBOX_CV` / `SANDBOX_ACCEPTANCE` 注入门禁沙箱；
3. `app/worker.py`：`kaggle` 模板的阶段把 `rubric()` 追加在系统提示后面——
   口径写在配置里，提示词就不用为每个比赛复制一份；
4. 冒烟：换赛题时先在这里加行，再加断言。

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


def daily_submits() -> int:
    """这个比赛在 Kaggle 侧的真实每日提交上限。

    它是**平台事实**，不是我们的策略；`DAILY_SUBMIT_MAX` 是我们的策略，
    策略没设时才退回平台上限。两者关系写在 work-as-team-plan-design/docs/security-rotation.md §5。
    """
    raw = current().get("daily_submits")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 1
    return max(1, value)


def label_values() -> list[str]:
    return [str(v) for v in current()["labels"]]


def sandbox_env() -> dict[str, str]:
    """给门禁沙箱的只读事实。门禁命令不许联网，但可以知道自己在校验哪个比赛。"""
    cur = current()
    return {
        "SANDBOX_COMPETITION": cur["competition"],
        "SANDBOX_ID_COLUMN": str(cur["id_column"]),
        "SANDBOX_LABELS": ",".join(str(v) for v in cur["labels"]),
        "SANDBOX_METRIC": str(cur.get("metric") or ""),
        "SANDBOX_CV": str(cur.get("cv") or ""),
        "SANDBOX_ACCEPTANCE": str(cur.get("acceptance") or ""),
    }


def rubric() -> str:
    """把当前比赛的口径渲染成一小段文字，追加到提示词后面。

    故意只有五条事实：指标、CV 切法、验收线、标签取值、测试行数。
    多写的那些（数据故事、特征清单）属于模型的活，不属于口径。
    """
    cur = current()
    lines = [
        "## 本节比赛的口径（来自 config/competitions.yaml；改口径改那里，不要改提示词）",
        "",
        f"- 比赛：`{cur['competition']}`（id 列 `{cur['id_column']}`，标签列 `{cur['label_column']}`，"
        f"合法标签 {', '.join(str(v) for v in cur['labels'])}，测试集 {cur.get('test_rows', '?')} 行）",
    ]
    if cur.get("metric"):
        lines.append(f"- 主指标：**{cur['metric']}**（本地 CV 也用这个指标，不要换成别的）")
    if cur.get("cv"):
        lines.append(f"- CV 切法：**{cur['cv']}**")
    if cur.get("acceptance"):
        lines.append(f"- 验收线：**{cur['acceptance']}**")
    lines.append("- CV 只做相对比较；绝对分只看榜，不许拿 CV 换算榜分。")
    return "\n".join(lines)


def rubric_for(template_id: str) -> str | None:
    """哪些模板要带比赛口径：只有 `kaggle`。别的模板没有 KAGGLE_COMPETITION 语义。"""
    return rubric() if template_id == "kaggle" else None
