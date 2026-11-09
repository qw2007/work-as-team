"""规格 §11：模板接口（已冻结）。

改了这个文件里的三个类型，等于重写整个系统。除此之外的一切都可以换。

设计意图（为什么是这三个类型）：
  - Artifact   —— 产出的唯一形态。文本落库，所以「任意时刻换模型」才有前提。
  - StageIO    —— 进阶段的唯一输入。不可变，所以阶段内部换 CrewAI/AutoGen/自研子图
                  都不影响外面（规格 §13 第 2 条缝）。
  - StageResult—— 出阶段的唯一输出。status 只有四种，路由因此是纯查表。

Runtime 是模板钩子能碰的**全部**能力面，故意很小：能记日志、能发事件、能交产物、
能跑门禁、能问人。不能改图结构，不能开容器，不能读别的任务的库。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

# 四个能力档位。模型只是档位的实现，由 config/tiers.yaml ＋ LiteLLM 网关映射，
# 因此代码里不出现任何模型名（规格 §3.8、§8 第 2 条）。
TIERS = ("planning", "code-strong", "code-cheap", "judge")

# 模板可以挂的三个钩子。名字必须注册在 app/hooks.py，
# 模板只能引用名字，不能带代码进来（规格 §9 模板禁做的第二件事）。
HOOKS = ("setup", "accept", "on_complete")

STATUSES = ("pass", "fail", "need_human", "blocked")


@dataclass(frozen=True)
class Artifact:
    kind: str
    name: str
    format: str = "md"
    path: str | None = None
    content: str | None = None


@dataclass(frozen=True)
class StageIO:
    task_id: str
    stage: str
    template: str = "default"
    tier: str = "code-cheap"
    budget_usd: float = 0.0
    spent_usd: float = 0.0
    inputs: dict = field(default_factory=dict)
    hooks: dict = field(default_factory=dict)
    # P3 交接契约：{上阶段名: notes/handoff-<阶段>.md 全文}，worker 在阶段开始时填。
    handoffs: dict = field(default_factory=dict)


@dataclass(frozen=True)
class StageResult:
    status: Literal["pass", "fail", "need_human", "blocked"]
    artifacts: list = field(default_factory=list)
    cost_usd: float = 0.0
    loops: int = 0
    next_hint: str | None = None
    note: str = ""


class Runtime(Protocol):  # 模板钩子能碰的能力面，故意很小
    def log(self, msg: str) -> None: ...
    def emit(self, kind: str, **data) -> None: ...
    def artifact(self, a: Artifact) -> None: ...
    def run_gate(self, gate_id: str) -> bool: ...
    def ask_human(self, kind: str, summary: str, payload: dict) -> bool: ...
