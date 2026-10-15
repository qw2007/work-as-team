"""流程图的唯一事实来源（规格 §9）。

一条记录 = 一个盒子。控制台的卡片墙、监控的指标、审计的账本全部从
`BOXES` / `EDGES` 派生——要加一个盒子就加一条记录，不要去改前端的图，也不要
在文档里手写 mermaid（§9：D1 之后流程图由图生成）。

这个模块**只有数据，没有逻辑**。状态灯不是写在这里的常量，而是从 `events`
表算出来的（`db.box_activity()`）：所以 D4 之后第一个盒子通电时，这面墙自己
就亮了，一行代码都不用改。

`kind` 的取值：
  - `stage`：六个阶段内的真实工序（G1/DES1/DEV2/…）。
  - `ctrl` / `gate` / `human` / `monitor` / `doc` / `template`：§9 各层的固定
    盒子，数量来自规格，不来自实现。
  - `infra`：图里确实出现、但不是本系统组件的节点（WF 工作流主干、HUMAN 人类、
    GW 网关）。留着是为了让每条边都有落点，不让箭头悬空。
"""

from __future__ import annotations

from dataclasses import dataclass

# 层与配色，逐字抄自 §9 的 classDef 表。前端不再自己定义颜色。
LAYERS: dict[str, dict[str, str]] = {
    "L1": {"name": "编排 Agent", "color": "#4A90D9"},
    "L2": {"name": "需求 Agent", "color": "#50B86C"},
    "L3": {"name": "架构 Agent", "color": "#F5C542"},
    "L4": {"name": "开发 Agent", "color": "#F07B3F"},
    "L5": {"name": "QA Agent", "color": "#E84855"},
    "L6": {"name": "部署 Agent", "color": "#9B59B6"},
    "L7": {"name": "文档 Agent", "color": "#95A5A6"},
    "L8": {"name": "Human", "color": "#2C3E50"},
    "L9": {"name": "可插拔模板", "color": "#1ABC9C"},
    "L10": {"name": "监控告警 Agent", "color": "#FF69B4"},
    "L11": {"name": "紧急终止器", "color": "#8B0000"},
}

KINDS = ("ctrl", "stage", "gate", "human", "monitor", "doc", "template", "infra")

# flow = 主干流转；branch = 条件分支；dotted = 模板挂接（§9 的 5 条虚线）；
# source = 「谁产出谁」（文档层的来源边，不是流转）。
EDGE_KINDS = ("flow", "branch", "dotted", "source")

STAGE_NAMES = {
    1: "目标与约束",
    2: "需求与设计",
    3: "探索与原型",
    4: "迭代开发循环",
    5: "工程化",
    6: "交付与监控",
}


@dataclass(frozen=True)
class Box:
    id: str
    name: str
    layer: str
    kind: str
    stage: int | None
    detail: str


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str
    label: str = ""


# id, 名字, 层, kind, 阶段, 职责（§3.1 / §3.2 / §3.3 / §3.4 / §3.5 / §3.6 / §9）
_ROWS: tuple[tuple[str, str, str, str, int | None, str], ...] = (
    # ---- 控制层（§3.1）。11 个盒子不是 11 个服务，是同一个 Router 节点上的
    #      纯函数/查表；KS 按 §9 的图例单独占 L11。----
    ("SCH", "时间排程器", "L1", "ctrl", None, "cron/interval/date/event 触发、自然语言解析、运行记录"),
    ("S", "排程器", "L1", "ctrl", None, "任务队列、依赖、优先级、重试"),
    ("AS", "任务评定器", "L1", "ctrl", None, "难度分级（简单/中等/复杂）、置信度、预估成本"),
    ("RT", "难度路由器", "L1", "ctrl", None, "按难度选择 Agent 与模型档位"),
    ("E", "执行器", "L1", "ctrl", None, "调度 Worker Agent，启停 agent 容器"),
    ("J", "判断器", "L1", "ctrl", None, "结构化判断（JSON schema 约束）"),
    ("UP", "失败升级器", "L1", "ctrl", None, "失败/低置信时档位上移一档"),
    ("CB", "预算熔断器", "L1", "ctrl", None, "超预算时降级、暂停或转人工"),
    ("T", "模板选择器", "L1", "ctrl", None, "按项目类型加载模板"),
    ("DONE", "归档", "L1", "ctrl", None, "任务完成后的归档与文档生成"),
    ("CP", "检查点", "L1", "ctrl", None, "紧急终止时保存的恢复点"),
    # ---- 图里的粘合节点 ----
    ("WF", "工作流主干", "L1", "infra", None, "六个阶段的整体；E 与 T 的落点"),
    ("GW", "API 网关", "L1", "infra", None, "LiteLLM；切断 = 撤销虚拟 key"),
    ("HUMAN", "人类", "L8", "infra", None, "定时/手动触发、审批、暂停转人工"),
    # ---- 阶段 1 目标与约束（需求 Agent）----
    ("G1", "收集需求", "L2", "stage", 1, "假设/实验/验证/误差分析/提交之外的目标"),
    ("G2", "定义验收标准", "L2", "stage", 1, "可判定的验收条件"),
    ("G3", "识别约束", "L2", "stage", 1, "时间、算力、数据、合规上的边界"),
    ("G4", "设定预算", "L2", "stage", 1, "美元预算与循环次数上限"),
    ("G5", "合规风险评估", "L2", "stage", 1, "许可、数据来源、提交规则"),
    # ---- 阶段 2 需求与设计（架构 Agent）----
    ("DES1", "需求分析", "L3", "stage", 2, "把目标拆成可实现的条目"),
    ("DES2", "架构设计", "L3", "stage", 2, "模块划分与数据流"),
    ("DES3", "接口定义", "L3", "stage", 2, "对外契约"),
    ("DES4", "数据模型", "L3", "stage", 2, "表/结构/生命周期"),
    ("DES5", "技术栈选型", "L3", "stage", 2, "并给出为什么不是别的"),
    # ---- 阶段 3 探索与原型（开发 Agent）----
    ("PRO1", "可行性验证", "L4", "stage", 3, "先证伪最贵的假设"),
    ("PRO2", "最小原型", "L4", "stage", 3, "能跑通的最小切片"),
    ("PRO3", "原型评估", "L4", "stage", 3, "对着验收标准量一遍"),
    ("PRO4", "方案决策", "L4", "stage", 3, "定稿并写下被否掉的方案"),
    # ---- 阶段 4 迭代开发循环（开发 Agent ＋ QA Agent）----
    ("DEV1", "任务拆分", "L4", "stage", 4, "一次只推进一步"),
    ("DEV2", "编写代码", "L4", "stage", 4, "产生可观测的变更"),
    ("Q0", "质量门禁", "L5", "stage", 4, "Q1–Q10 子图的入口"),
    ("DEV3", "集成", "L4", "stage", 4, "把通过门禁的变更并回主干"),
    ("DEV4", "验证", "L4", "stage", 4, "端到端复验"),
    ("DEV5", "评审", "L4", "stage", 4, "未达标回 DEV1，达标交 DEV6"),
    ("DEV6", "进入交付", "L4", "stage", 4, "阶段 4 的出口"),
    # ---- 阶段 5 工程化（部署 Agent）----
    ("ENG1", "配置管理", "L6", "stage", 5, "环境变量、密钥、镜像标签"),
    ("ENG2", "构建跟踪", "L6", "stage", 5, "构建产物与可复现性"),
    ("ENG3", "CI/CD", "L6", "stage", 5, "流水线定义与执行"),
    ("ENG4", "部署", "L6", "stage", 5, "上线与冒烟"),
    # ---- 阶段 6 交付与监控（部署 Agent）----
    ("DEL1", "生成交付物", "L6", "stage", 6, "DOC 全套"),
    ("DEL2", "合规检查", "L6", "stage", 6, "许可与提交规则复查"),
    ("DEL3", "发布", "L6", "stage", 6, "对外可见的动作"),
    ("DEL4", "监控", "L6", "stage", 6, "上线后的观测"),
    ("DEL5", "回滚/迭代", "L6", "stage", 6, "出问题时的退路"),
    # ---- 门禁子图（§3.3）----
    ("Q1", "格式化", "L5", "gate", None, "black / ruff"),
    ("Q2", "静态分析", "L5", "gate", None, "ruff / pylint"),
    ("Q3", "类型检查", "L5", "gate", None, "mypy / pyright"),
    ("Q4", "单元测试", "L5", "gate", None, "pytest ＋ 覆盖率"),
    ("Q5", "集成测试", "L5", "gate", None, "跨模块路径"),
    ("Q6", "安全扫描", "L5", "gate", None, "bandit / pip-audit / trivy"),
    ("Q7", "复杂度/架构", "L5", "gate", None, "radon / jscpd / import-linter"),
    ("Q8", "Agent 评审", "L5", "gate", None, "LLM 评审，不是命令"),
    ("Q9", "质量判断", "L5", "gate", None, "通过 / 失败 / 高风险"),
    ("Q10", "自动修复/重写", "L5", "gate", None, "每次修复必须改变一个可观测变量"),
    # ---- Human Gate（§3.6）。Human 不是 6 个节点，是一个参数化的 gate(type)
    #      ＋ approvals 表；这里按图上实际出现的 5 个编号登记。----
    ("HG1", "需求确认", "L8", "human", 1, "目标/验收/约束"),
    ("HG2", "架构选择", "L8", "human", 2, "架构/接口/技术栈"),
    ("HG3", "方案决策", "L8", "human", 3, "原型定稿"),
    ("HG4", "高风险审批", "L8", "human", None, "公共接口/依赖引入/发布/提交"),
    ("HG5", "发布审批", "L8", "human", 6, "对外可见前最后一道"),
    # ---- 监控告警（§3.4）。8 个盒子不是 8 个 Agent，是 events 表 ＋ 视图 ＋ 1 分钟 cron。----
    ("MON1", "事件采集器", "L10", "monitor", None, "任务状态、循环次数、错误"),
    ("MON2", "额度监控器", "L10", "monitor", None, "API 余额、时间额度、Kaggle 配额"),
    ("MON3", "异常检测器", "L10", "monitor", None, "死循环（同一循环 ≥8 次）、连续失败、超时、无进展"),
    ("MON4", "成本监控器", "L10", "monitor", None, "每小时 API 费用、预算阈值"),
    ("MON5", "告警去重与合并", "L10", "monitor", None, "静默窗口、摘要"),
    ("MON6", "通知分发器", "L10", "monitor", None, "邮件、IM、Webhook、短信"),
    ("MON7", "升级与熔断请求", "L10", "monitor", None, "请求排程器暂停分支"),
    ("MON8", "监控日志", "L10", "monitor", None, "事件、告警、审批历史"),
    # ---- 文档与交付物（§3.5）。8 个盒子是同一张 artifacts 表的 8 个 kind。----
    ("DOC1", "项目章程/需求", "L7", "doc", None, "来源 HG1"),
    ("DOC2", "架构文档", "L7", "doc", None, "来源 HG2"),
    ("DOC3", "原型报告", "L7", "doc", None, "来源 HG3"),
    ("DOC4", "质量报告/测试报告", "L7", "doc", None, "来源 Q0 / DEV5"),
    ("DOC5", "构建/部署/监控日志", "L7", "doc", None, "来源 ENG3 / DEL4 / MON8"),
    ("DOC6", "README/CHANGELOG/技术债", "L7", "doc", None, "来源 DOC1–DOC8"),
    ("DOC7", "评定/路由/升级记录", "L7", "doc", None, "来源 AS / RT / UP / CB"),
    ("DOC8", "终止/恢复记录", "L7", "doc", None, "来源 KS"),
    # ---- 可插拔模板（§9 的 5 条虚线）----
    ("TPL1", "Kaggle", "L9", "template", None, "替换阶段 3-4 → PRO，并替换阶段 4 → DEV"),
    ("TPL2", "Web 应用", "L9", "template", None, "扩展阶段 4-5 → DEV"),
    ("TPL3", "算法库", "L9", "template", None, "扩展阶段 2-4 → DES"),
    ("TPL4", "自动化脚本", "L9", "template", None, "扩展阶段 4-6 → DEL"),
    ("TPL5", "自定义", "L9", "template", None, "任意挂接 → WF"),
    # ---- 紧急终止器（§9 图例给它单独一层）----
    ("KS", "紧急终止器", "L11", "ctrl", None, "分层终止（单任务/单分支/项目/全系统）、检查点、恢复"),
)

BOXES: tuple[Box, ...] = tuple(Box(*row) for row in _ROWS)

# src, dst, kind, 边上的字（逐字来自 §9 的控制流、紧急终止、模板挂接三段）
_EDGE_ROWS: tuple[tuple[str, str, str, str], ...] = (
    # 控制流
    ("HUMAN", "SCH", "flow", "定时/手动"),
    ("SCH", "S", "flow", ""),
    ("S", "AS", "flow", ""),
    ("AS", "RT", "flow", ""),
    ("RT", "E", "branch", "简单|中等|复杂"),
    ("E", "WF", "flow", ""),
    ("Q0", "J", "flow", ""),
    ("J", "S", "branch", "通过"),
    ("J", "UP", "branch", "失败/低置信"),
    ("UP", "RT", "flow", ""),
    ("J", "HG4", "branch", "需审批"),
    ("J", "T", "branch", "切换模板"),
    ("T", "WF", "flow", ""),
    ("J", "DONE", "branch", "完成"),
    ("MON2", "CB", "flow", ""),
    ("MON4", "CB", "flow", ""),
    ("AS", "CB", "flow", ""),
    ("CB", "S", "branch", "超预算"),
    ("CB", "RT", "branch", "降级"),
    ("CB", "HUMAN", "branch", "暂停/转人工"),
    # 紧急终止
    ("HUMAN", "KS", "flow", "一键终止"),
    ("KS", "E", "branch", "停止"),
    ("KS", "S", "branch", "冻结"),
    ("KS", "GW", "branch", "切断"),
    ("KS", "CP", "branch", "保存"),
    ("KS", "DOC8", "branch", "记录"),
    ("KS", "MON6", "branch", "通知"),
    ("CP", "S", "flow", "恢复"),
    # 阶段 1
    ("G1", "G2", "flow", ""),
    ("G2", "G3", "flow", ""),
    ("G3", "G4", "flow", ""),
    ("G4", "G5", "flow", ""),
    # 阶段 2
    ("DES1", "DES2", "flow", ""),
    ("DES2", "DES3", "flow", ""),
    ("DES3", "DES4", "flow", ""),
    ("DES4", "DES5", "flow", ""),
    # 阶段 3
    ("PRO1", "PRO2", "flow", ""),
    ("PRO2", "PRO3", "flow", ""),
    ("PRO3", "PRO4", "flow", ""),
    # 阶段 4
    ("DEV1", "DEV2", "flow", ""),
    ("DEV2", "Q0", "flow", ""),
    ("DEV3", "DEV4", "flow", ""),
    ("DEV4", "DEV5", "flow", ""),
    ("DEV5", "DEV1", "branch", "未达标"),
    ("DEV5", "DEV6", "branch", "达标"),
    # 阶段 5
    ("ENG1", "ENG2", "flow", ""),
    ("ENG2", "ENG3", "flow", ""),
    ("ENG3", "ENG4", "flow", ""),
    # 阶段 6
    ("DEL1", "DEL2", "flow", ""),
    ("DEL2", "DEL3", "flow", ""),
    ("DEL3", "DEL4", "flow", ""),
    ("DEL4", "DEL5", "flow", ""),
    # 阶段间（Human Gate 挂在接口上）
    ("G5", "HG1", "flow", ""),
    ("HG1", "DES1", "flow", ""),
    ("DES5", "HG2", "flow", ""),
    ("HG2", "PRO1", "flow", ""),
    ("PRO4", "HG3", "flow", ""),
    ("HG3", "DEV1", "flow", ""),
    ("DEV6", "ENG1", "flow", ""),
    ("ENG4", "DEL1", "flow", ""),
    ("DEL5", "HG5", "flow", ""),
    # 门禁子图
    ("Q1", "Q2", "flow", ""),
    ("Q2", "Q3", "flow", ""),
    ("Q3", "Q4", "flow", ""),
    ("Q4", "Q5", "flow", ""),
    ("Q5", "Q6", "flow", ""),
    ("Q6", "Q7", "flow", ""),
    ("Q7", "Q8", "flow", ""),
    ("Q8", "Q9", "flow", ""),
    ("Q9", "DEV3", "branch", "通过"),
    ("Q9", "Q10", "branch", "失败"),
    ("Q9", "HG4", "branch", "高风险"),
    ("Q10", "Q1", "branch", "修复后重跑"),
    ("HG4", "DEV3", "branch", "批准"),
    ("HG4", "Q10", "branch", "拒绝"),
    # 监控内部边
    ("MON1", "MON3", "flow", ""),
    ("MON2", "MON3", "flow", ""),
    ("MON4", "MON3", "flow", ""),
    ("MON3", "MON5", "flow", ""),
    ("MON5", "MON6", "flow", ""),
    ("MON3", "MON7", "flow", ""),
    ("MON7", "S", "flow", ""),
    ("MON1", "MON8", "flow", ""),
    ("MON5", "MON8", "flow", ""),
    # 模板挂接（§9 的 5 条虚线）
    ("TPL1", "PRO1", "dotted", "替换阶段 3-4"),
    ("TPL1", "DEV1", "dotted", "替换阶段 4"),
    ("TPL2", "DEV1", "dotted", "扩展阶段 4-5"),
    ("TPL3", "DES1", "dotted", "扩展阶段 2-4"),
    ("TPL4", "DEL1", "dotted", "扩展阶段 4-6"),
    ("TPL5", "WF", "dotted", "任意挂接"),
    # 文档来源（source 边：谁产出谁，不是流转）
    ("HG1", "DOC1", "source", ""),
    ("HG2", "DOC2", "source", ""),
    ("HG3", "DOC3", "source", ""),
    ("Q0", "DOC4", "source", ""),
    ("DEV5", "DOC4", "source", ""),
    ("ENG3", "DOC5", "source", ""),
    ("DEL4", "DOC5", "source", ""),
    ("MON8", "DOC5", "source", ""),
    ("DOC1", "DOC6", "source", ""),
    ("DOC2", "DOC6", "source", ""),
    ("DOC3", "DOC6", "source", ""),
    ("DOC4", "DOC6", "source", ""),
    ("DOC5", "DOC6", "source", ""),
    ("DOC7", "DOC6", "source", ""),
    ("DOC8", "DOC6", "source", ""),
    ("AS", "DOC7", "source", ""),
    ("RT", "DOC7", "source", ""),
    ("UP", "DOC7", "source", ""),
    ("CB", "DOC7", "source", ""),
)

EDGES: tuple[Edge, ...] = tuple(Edge(*row) for row in _EDGE_ROWS)

_BY_ID: dict[str, Box] = {box.id: box for box in BOXES}


def _validate() -> None:
    """导入期自检。

    一个拼错的盒子 id 不会让任何测试变红，只会让图里少一个节点、多一条悬空的
    箭头——那种错会静静地活到演示当天。所以在这里一次性拦住。
    """
    if len(_BY_ID) != len(BOXES):
        seen: set[str] = set()
        dupes = sorted({b.id for b in BOXES if b.id in seen or seen.add(b.id)})
        raise ValueError(f"registry: 盒子 id 重复 {dupes}")
    for box in BOXES:
        if box.layer not in LAYERS:
            raise ValueError(f"registry: 盒子 {box.id} 的层 {box.layer} 不在 LAYERS 里")
        if box.kind not in KINDS:
            raise ValueError(f"registry: 盒子 {box.id} 的 kind {box.kind} 非法")
        if box.kind == "stage" and box.stage not in STAGE_NAMES:
            raise ValueError(f"registry: 阶段盒子 {box.id} 没有合法阶段号")
    for edge in EDGES:
        if edge.kind not in EDGE_KINDS:
            raise ValueError(f"registry: 边 {edge.src}->{edge.dst} 的 kind {edge.kind} 非法")
        for end in (edge.src, edge.dst):
            if end not in _BY_ID:
                raise ValueError(f"registry: 边 {edge.src}->{edge.dst} 指向不存在的盒子 {end}")


_validate()


def by_id(box_id: str) -> Box:
    return _BY_ID[box_id]


def summary() -> dict:
    """给卡片墙和 /api/registry 用的计数。没有状态灯——灯是运行期算的。"""
    by_layer: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    by_stage: dict[str, int] = {}
    for box in BOXES:
        by_layer[box.layer] = by_layer.get(box.layer, 0) + 1
        by_kind[box.kind] = by_kind.get(box.kind, 0) + 1
        if box.stage is not None:
            by_stage[str(box.stage)] = by_stage.get(str(box.stage), 0) + 1
    return {
        "boxes": len(BOXES),
        "edges": len(EDGES),
        "by_layer": by_layer,
        "by_kind": by_kind,
        "by_stage": by_stage,
    }
