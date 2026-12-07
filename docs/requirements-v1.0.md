# 多 Agent 协同开发与 Kaggle 比赛自动化系统需求文档

| 项目 | 内容 |
|---|---|
| 文档名称 | 多 Agent 协同开发与 Kaggle 比赛自动化系统需求文档 |
| 版本 | v1.0（已冻结） |
| 日期 | 2026-10-08 |
| 适用对象 | 软件工程学生、个人开发者、Kaggle 参赛者 |
| 核心目标 | 在 Linux 服务器上构建一套以 API 调用为主、近乎自动化但保留 Human 最终控制权的多 Agent 协同开发系统 |

---

## 1. 项目背景与目标

### 1.1 背景

用户为软件工程专业学生，计划在云端或本地服务器上构建多 Agent 协同开发系统，用于：

- 日常软件开发
- Kaggle 比赛
- 以 API 调用为主要模型接入方式
- 严格控制系统成本
- 保留 Human 在关键节点的审批与终止权

### 1.2 目标

- 自动排程、任务评定、难度路由、执行、判断、失败升级、预算熔断
- 覆盖普适开发流程，并支持 Kaggle 等可插拔模板
- 内置质量门禁、监控告警、紧急终止、文档管理
- Human 在需求/设计阶段高频交互，执行阶段低频干预
- 每个 Agent 至少配置 2 个可调用 AI 模型，按额度、稳定性、成本动态切换
- 所有关键过程以文本形式交付，并生成 Agent 间交接文档
- 支持定时任务，类似 Muse 的排程能力，但控制权完全自主

### 1.3 设计内核（为什么这么设计）

1. **难度路由 + 降级梯队** = 用成本换吞吐
2. **检查点 + 交接文档** = 把状态外置到数据库而不是模型上下文，这是「任意时刻换模型」的唯一前提
3. **Human Gate 集中在需求/设计/发布** = 人类的注意力是最贵的资源
4. **分层终止 + 检查点** = 先设计刹车，再设计油门
5. **交付物文本化落库** = 审计与恢复的单一事实来源

---

## 2. 总体架构

系统分为五层，外加可插拔模板层：

| 层 | 内容 |
|---|---|
| 1 控制层 | 排程器、时间排程器、任务评定器、难度路由器、执行器、判断器、失败升级器、预算熔断器、模板选择器、紧急终止器 |
| 2 工作流层 | 普适开发主干 6 阶段 ＋ 可插拔模板 |
| 3 质量门禁层 | 格式化、静态分析、类型检查、单元/集成测试、安全扫描、复杂度/架构检查、Agent 评审、自动修复 |
| 4 监控告警层 | 事件采集、额度监控、异常检测、成本监控、告警去重、通知分发、升级熔断、监控日志 |
| 5 文档与交付层 | 日志、工作情况、任务完成度、代码质量书、测试反馈、交接文档、项目文档 |
| 6 模板层 | Kaggle、Web 应用、算法库、自动化脚本、自定义模板 |

**执行底座**：DSH、Codex CLI
**编排框架**：LangGraph（核心）；CrewAI（角色化子流程，可后补）；AutoGen（按需，最多作为单节点内部实现库）
**可选触发器**：Muse/Dot 降级为 Webhook 触发器，不作为排程器

---

## 3. 功能需求

### 3.1 控制层

| 组件 | 职责 | 实现形态（已冻结） |
|---|---|---|
| 排程器 | 任务队列、依赖、优先级、重试 | `tasks` 表 ＋ `SELECT … FOR UPDATE SKIP LOCKED` |
| 时间排程器 | cron/interval/date/event 触发；自然语言解析；策略引擎；运行记录；Web/IM 管理；可选接收 Muse/Dot Webhook | APScheduler(SQLAlchemyJobStore) ＋ `schedules` 表 |
| 任务评定器 | 难度分级（简单/中等/复杂）、置信度、预估成本 | `assess()` 调 `tier=judge` 模型，落 `assessments` |
| 难度路由器 | 按难度选择 Agent 与模型档位 | `tiers.yaml` 查表，纯函数 |
| 执行器 | 调度 Worker Agent | 启停 agent 容器跑 DSH/Codex CLI |
| 判断器 | 结构化判断 | `judge()` 结构化输出（JSON schema 约束），落 `judgments` |
| 失败升级器 | 失败/低置信时升级模型 | `escalate()` 档位上移一档，写 `decisions` |
| 预算熔断器 | 超预算时降级、暂停或转人工 | `can_spend(task)` 读 `v_cost` 四道阈值 |
| 模板选择器 | 按项目类型加载模板 | `pick_template()` 读 `templates/*.yaml` |
| 紧急终止器 | 分层终止（单任务/单分支/项目/全系统）、检查点保存、恢复入口 | `cancels` 表 ＋ **每次 LLM/容器调用前检查 flag** |
| 归档 | 任务完成后的归档与文档生成 | 归档 ＋ 生成 DOC 全套 |

> **实现纲要**：控制层 11 个盒子不是 11 个服务，而是**同一个 Router 节点上的纯函数/查表**。合并成一个 `route(task)` ＋ 一张判定表。

### 3.2 工作流层：普适开发主干 6 阶段

| 阶段 | 产出 |
|---|---|
| 1 目标与约束（需求 Agent） | 假设/实验/验证/误差分析/提交之外的目标、验收标准、约束、预算、合规风险 |
| 2 需求与设计（架构 Agent） | 需求分析、架构设计、接口定义、数据模型、技术栈选型 |
| 3 探索与原型（开发 Agent） | 可行性验证、最小原型、原型评估、方案决策 |
| 4 迭代开发循环（开发 Agent ＋ QA Agent） | 任务拆分、编写代码、质量门禁、集成、验证、评审 |
| 5 工程化（部署 Agent） | 配置管理、构建跟踪、CI/CD、部署 |
| 6 交付与监控（部署 Agent） | 生成交付物、合规检查、发布、监控、回滚/迭代 |

**可插拔模板的领域形态**：

- Kaggle：假设 → 实验 → 验证 → 误差分析 → 提交
- Web 应用：前端 → 后端 → API → 数据库 → 部署
- 算法库：接口 → 实现 → 基准 → 文档 → 发布
- 自动化脚本：输入 → 处理 → 输出 → 调度 → 监控
- 自定义模板

**阶段内流程图与盒子清单**（与 §10 的流程图同源）：

| 阶段 | 盒子链 | Human Gate |
|---|---|---|
| 阶段1 目标与约束 | G1 收集需求 → G2 定义验收标准 → G3 识别约束 → G4 设定预算 → G5 合规风险评估 | HG1 Human 确认 |
| 阶段2 需求与设计 | DES1 需求分析 → DES2 架构设计 → DES3 接口定义 → DES4 数据模型 → DES5 技术栈选型 | HG2 Human 选择 |
| 阶段3 探索与原型 | PRO1 可行性验证 → PRO2 最小原型 → PRO3 原型评估 → PRO4 方案决策 | HG3 Human 确认 |
| 阶段4 迭代开发循环 | DEV1 任务拆分 → DEV2 编写代码 → Q0 质量门禁 → DEV3 集成 → DEV4 验证 → DEV5 评审 | DEV5 未达标 → DEV1；达标 → DEV6 进入交付 |
| 阶段5 工程化 | ENG1 配置管理 → ENG2 构建跟踪 → ENG3 CI/CD → ENG4 部署 | — |
| 阶段6 交付与监控 | DEL1 生成交付物 → DEL2 合规检查 → DEL3 发布 → DEL4 监控 → DEL5 回滚/迭代 | HG5 Human 审批 |
| 阶段间 | G5 → DES1；DES5 → PRO1；PRO4 → DEV1；DEV6 → ENG1；ENG4 → DEL1 | — |

### 3.3 质量门禁

每个任务出口必须通过：

1. 自动格式化（black/ruff）
2. 静态分析（ruff/pylint）
3. 类型检查（mypy/pyright）
4. 单元测试（pytest ＋ 覆盖率）
5. 集成测试
6. 安全与依赖扫描（bandit/pip-audit/trivy）
7. 复杂度/重复/架构检查（radon/jscpd/import-linter）
8. Agent 代码评审
9. 质量门禁判断器（通过/失败/高风险）
10. 自动修复/返回重写

**门禁子图盒子清单**：

| 盒子 | 内容 | 分支 |
|---|---|---|
| Q1 | 格式化 | → Q2 |
| Q2 | 静态分析 | → Q3 |
| Q3 | 类型检查 | → Q4 |
| Q4 | 单元测试 | → Q5 |
| Q5 | 集成测试 | → Q6 |
| Q6 | 安全扫描 | → Q7 |
| Q7 | 复杂度/架构 | → Q8 |
| Q8 | Agent 评审 | → Q9 |
| Q9 | 质量判断 | 通过 → DEV3；失败 → Q10；高风险 → HG4 |
| Q10 | 自动修复/重写 | → Q1 |
| HG4 | Human 审批 | 批准 → DEV3；拒绝 → Q10 |

> **实现形态**：Q1–Q7 是 `gates.yaml` 里声明的命令 ＋ 一个 `run_gate()`，落 `gate_runs` 留证。Q8–Q10 是 LLM 评审 ＋ 阈值判定 ＋ 修复循环（带全局循环预算与「每次修复必须改变一个可观测变量」守卫）。

### 3.4 监控告警

| 组件 | 职责 |
|---|---|
| 事件采集器（MON1） | 任务状态、循环次数、错误 |
| 额度监控器（MON2） | API 余额、时间额度、Kaggle 配额 |
| 异常检测器（MON3） | 死循环（同一循环 ≥8 次）、连续失败、超时、无进展 |
| 成本监控器（MON4） | 每小时 API 费用、预算阈值 |
| 告警去重与合并（MON5） | 静默窗口、摘要 |
| 通知分发器（MON6） | 邮件、IM、Webhook、短信 |
| 升级与熔断请求（MON7） | 请求排程器暂停分支 |
| 监控日志（MON8） | 事件、告警、审批历史 |

**监控内部边**：MON1/MON2/MON4 → MON3；MON3 → MON5 → MON6；MON3 → MON7 → S；MON1 → MON8；MON5 → MON8。

> **实现形态**：MON1–MON8 不是 8 个 Agent，而是 `events` 表（append-only）＋ 4 个 SQL 视图 ＋ 一个 1 分钟 cron ＋ `alerts`/`notifications` 表。核心只是三个列：`same_action_count`、`consecutive_failures`、`cost_today`。

### 3.5 文档与交付物

所有交付物以文本形式（JSON ＋ Markdown）生成，存入 PostgreSQL，通过 IM/Web 推送。

| 交付物 | 内容 |
|---|---|
| 日志 | JSON Lines ＋ 人类可读摘要，含时间、Agent、任务、模型、token、成本、事件 |
| 工作情况 | 当前阶段、活跃 Agent、当前任务、状态、今日完成、阻塞、成本、余额、循环次数 |
| 任务完成度 | 任务列表、阶段、状态、完成度、负责 Agent、依赖、备注、总进度、预计完成 |
| 代码质量书 | 指标表、评审意见、趋势 |
| 测试反馈 | 测试类型、通过/失败/跳过、覆盖率、失败详情、覆盖率变化、性能、结论 |
| 交接文档 | 从/到 Agent、任务、目标、验收标准、约束、已完成、进行中、剩余、关键决策、产出、已知问题、下一步、预算（13 字段） |

**文档层盒子清单**：

| 盒子 | 内容 | 数据来源 |
|---|---|---|
| DOC1 | 项目章程/需求 | HG1 |
| DOC2 | 架构文档 | HG2 |
| DOC3 | 原型报告 | HG3 |
| DOC4 | 质量报告/测试报告 | Q0 / DEV5 |
| DOC5 | 构建/部署/监控日志 | ENG3 / DEL4 / MON8 |
| DOC6 | README/CHANGELOG/技术债 | DOC1–DOC8 |
| DOC7 | 评定/路由/升级记录 | AS / RT / UP / CB |
| DOC8 | 终止/恢复记录 | KS |

> **实现形态**：DOC1–DOC8 是同一张 `artifacts` 表的 8 个 `kind`，用 Jinja2 模板渲染。不单独设计 13 字段的交接文档——交接文档 = 当前 task state 的导出。

### 3.6 Human Gate

以下节点必须人类确认：

- 需求确认（目标/验收/约束）
- 架构选择（架构/接口/技术栈）
- 方案决策
- 高风险审批（公共接口/依赖引入/发布/提交）
- 发布审批
- 紧急终止入口
- 日程确认（新增/修改/删除定时任务）

交互方式：Web 控制台、IM 机器人、邮件。

> **实现形态**：Human 不是 6 个节点，而是一个参数化的 `gate(type)` 节点 ＋ `approvals` 表。**必须能挂 8 小时不超时**——跨阶段审批用 `tasks` 表的 `waiting_approval` 状态行（连图都不用挂），阶段内审批用 LangGraph `interrupt` ＋ `PostgresSaver`。绝不用内存态等待。

### 3.7 时间排程器

- 基于 APScheduler ＋ FastAPI
- 自然语言解析器：用便宜模型将「每天凌晨2点」转 cron（需人工确认）
- 存储：Schedule、Job、Run、Trigger、Policy、Dependency
- 策略：时区、幂等、错过执行（`misfire_grace_time`）、并发限制、重试、预算熔断、紧急终止、审计
- 触发后调用 LangGraph 启动工作流
- 可选接收 Muse/Dot 作为外部 Webhook 触发器

> **落地（D11）**：`schedules` 表 ＋ 15 秒一扫的调度线程，`/schedule` 是第 ⑧ 页。与上文的偏差：**没有用 `SQLAlchemyJobStore`**——APScheduler 只承担 cron / 时区换算（`app/scheduler.py:next_run()` 是纯函数），下次触发时刻只记在 `schedules.next_run_at`。理由：JobStore 会在同一个库里再存一份作业状态，「下次什么时候跑」于是有两个答案。取舍随之确定：错过不补跑（`misfire_grace_sec` 之外只记 `schedule.skip`）、`max_concurrent` 到了跳过本次、系统级急停生效时不触发。**日常操作面**：建、改（`PUT` 改表达式立刻重算下次）、停/启用（恢复时重算；算不出下一次就保持暂停并把原因写进 `last_error`）、立即触发、删除；保存前用 `scheduler.validate()` 校验触发方式/表达式/时区，暂停的日程也算得出来。已知限制：单实例（多进程会各触发一次）、重启后 interval 相位重算。自然语言转 cron、Webhook 触发、策略引擎仍未做。

### 3.8 模型与 Agent 分配

> **注意**：下表是 v1.0 的原始写法。**已冻结的抽象是把模型名从架构里移除**——模型只是四个能力档位的实现，由 `config/tiers.yaml` ＋ LiteLLM 网关映射。原表保留作为档位映射的初始取值参考。

| 任务/Agent | 主力模型 | 主力接入 | 备选模型 | 备选接入 | 切换条件 |
|---|---|---|---|---|---|
| 编排 Agent | DeepSeek V4 Pro | DSH | ChatGPT GPT-5.6 Sol | Codex | 需极强规划时切 Sol |
| 需求/设计 Agent | ChatGPT GPT-5.6 Sol | Codex | DeepSeek V4 Pro / Kimi K2.7 | DSH | Sol 额度耗尽 |
| 开发 Agent（简单） | DeepSeek V4 Flash | DSH | Qwen3.5 Plus | DSH | Flash 限流 |
| 开发 Agent（中等） | Qwen3.5 Plus | DSH | DeepSeek V4 Pro / Kimi K2.7 | DSH | Qwen 不稳定 |
| 开发 Agent（复杂） | ChatGPT GPT-5.6 Sol | Codex | Kimi K2.7 Code / DeepSeek V4 Pro | DSH | Sol 额度用尽 |
| QA Agent（判断） | Jev | API 直调 | DeepSeek V4 Flash | DSH | Jev 不可用 |
| QA Agent（评审） | ChatGPT GPT-5.6 Sol | Codex | Kimi K2.7 Code | DSH | Sol 额度用尽 |
| 文档 Agent | DeepSeek V4 Flash | DSH | Qwen3.5 Plus | DSH | Flash 不可用 |
| 监控告警（规则） | 纯代码 | 代码 | — | — | — |
| 监控告警（模糊） | Jev | API 直调 | DeepSeek V4 Flash | DSH | Jev 不可用 |

**四个能力档位**：

| 档位 | 用途 |
|---|---|
| `planning` | 编排、需求、架构——要极强的规划能力 |
| `code-strong` | 复杂开发、QA 评审——要正确性 |
| `code-cheap` | 简单/中等开发、文档——要吞吐 |
| `judge` | 判断器、任务评定——要稳定，不要聪明 |

### 3.9 编排框架与执行底座

| 框架 | 定位 |
|---|---|
| LangGraph | 核心编排层，状态图、条件路由、检查点、Human-in-the-loop |
| CrewAI | 角色化子流程，简单/中等开发、文档（P3 再引入） |
| AutoGen | 按需引入，深度辩论场景。**最多作为单个节点内部的实现库** |
| DSH | 执行底座，文件编辑、Shell 执行、子 Agent 调度 |
| Codex CLI | 执行底座，复杂任务攻坚 |

### 3.10 API Key 与工作区隔离

- 每个 Agent 独立 API Key，禁止共享
- 每个 Agent 独立 `CODEX_HOME` 目录，通过环境变量注入专属 Key
- Docker 容器隔离：每个 Agent 一个容器，只挂载必需目录
- 工作区按能力切分：
  - 需求/架构 Agent：读写 `docs/`，只读 `src/`
  - 开发 Agent：读写 `src/`、`tests/`、`config/`，只读 `docs/`
  - QA Agent：读写 `tests/`、`reports/`，只读 `src/`
  - 部署/文档 Agent：读写 `deploy/`、`scripts/` 和文档文件

> **已冻结的修正**：形态改为**一个镜像 ＋ 容器按需启停 ＋ `:ro`/`:rw` 挂载矩阵 ＋ 容器内非 root**，而不是每 Agent 一个镜像/常驻容器/独立 CODEX_HOME。凭据改为：**1 个 provider 真实 Key 存在 LiteLLM 网关里，每个 Agent 发一个 LiteLLM 虚拟 Key（带自己的预算）**。

### 3.11 额度管理与模型切换

- 监控额度：剩余 20% 预警，10% 停止新任务，5% 强制切换，1% 暂停
- 每次调用后保存检查点：任务状态、已完成、进行中、剩余、上下文、关键决策、产出
- 切换时生成交接文档，新模型读检查点后续跑
- 降级梯队：Sol → Kimi → V4 Pro → Flash → Qwen
- **不重写已验证部分**，只接手未完成部分
- Human 兜底：全不可用时暂停，通知人类决定

> **已冻结的修正**：①20/10/5/1% 四道线改为 LiteLLM 的 `max_budget` / `rpm` / `fallbacks` 声明式配置，不自建额度监控器；②**切换只发生在循环边界**——DEV 一轮跑完且门禁通过之后、下一个 task 创建之前；任何一次 agent 调用内部绝不换模型。

### 3.12 前端与交互

- **Web 控制台**：任务进度、审批按钮、紧急终止红色按钮、成本面板、日程管理页
- **监控面板**：Grafana/Prometheus 或 Streamlit，看余额、成本、循环、成功率
- **IM 机器人**：告警通知、审批回复、`/kill` 指令、日程管理命令
- **Web 报告页（可选）**：文档可浏览

> **已冻结的修正**：控制台不做成表格后台，**做成那张流程图本身**（8 个页面各对应一层盒子，见 §10）。技术选型 FastAPI ＋ Jinja2 ＋ 原生 fetch **2 秒轮询**；不上 React、不装 Node、不加构建步骤。Grafana/Prometheus/Langfuse 放进 `docker-compose --profile observability`，默认不启。

---

## 4. 非功能需求

| 项 | 要求 |
|---|---|
| 服务器 | Linux Ubuntu 22.04/24.04 LTS，4C8G 起步，16G 更稳，NVMe SSD 80GB 起，无需 GPU |
| 部署 | Docker ＋ Docker Compose |
| 数据库 | PostgreSQL（状态、任务、实验、日程、文档）＋ Redis（分布式锁、缓存） |
| 公网访问 | 域名 ＋ Nginx，或 Tailscale/Cloudflare Tunnel |
| 成本 | 除域名（约 30–100 元/年）外，优先使用免费/开源组件；API 混合方案月成本控制在 $60–80 |
| 安全 | 独立 Key、最小权限、审计留痕、非 root 运行 |
| 可靠性 | 7×24 运行，断点续跑，紧急终止，监控告警 |
| 可扩展 | 可插拔模板、模型路由、框架分层 |

> **已冻结的修正**：删除「Redis 承接事件流」这句自相矛盾的表述——事件与 span 留 PostgreSQL（append-only，只 INSERT 不 UPDATE）＋ 一份 JSONL 文件作为独立事实源（PG 是查询副本，文件是账本），`events` 90 天清理。不上 Loki/ClickHouse（8 GiB 上是负资产），量级真上来再换。

---

## 5. 服务器与部署建议

- **推荐配置**：4 核 8G 云服务器（腾讯云轻量应用服务器 / 阿里云 u2a），16G 内存更稳
- **操作系统**：Ubuntu 22.04/24.04 LTS
- **容器**：Docker ＋ Docker Compose
- **存储**：NVMe SSD，80GB 起步
- **网络**：自带公网 IP，可部署网站、Web 控制台、监控面板、Webhook 服务
- **备案**：中国内地节点绑定域名需 ICP 备案，香港等境外节点无需备案
- **GPU**：不需要

**4C8G 内存实测预算**：

| 组件 | 预算 |
|---|---|
| OS ＋ dockerd ＋ Caddy | 700 MB |
| PostgreSQL（`shared_buffers=256MB, work_mem=8MB, max_connections=40`） | 500 MB |
| Redis（`maxmemory 128mb --maxmemory-policy allkeys-lru`） | 40 MB |
| LiteLLM（`--num_workers 1`） | 400 MB |
| 自研 app（API ＋ worker ＋ APScheduler 同进程，单 worker） | 500 MB |
| **小计** | **≈ 2.2 GB** |
| agent 容器（`--memory=4g --cpus=1.5 --pids-limit=512`） | 4 GB |
| swap 兜底（`fallocate -l 2G /swapfile`） | 2 GB |

**agent 并发度 = 1**（4 核本来也跑不动两个数据科学容器同时训练）。

---

## 6. 预算

| 项目 | 费用 |
|---|---|
| 域名 | 约 30–100 元/年 |
| ChatGPT Plus | $20/月 |
| DeepSeek/Qwen/Kimi API | 约 $40–60/月 |
| 服务器 | 学生优惠或轻量服务器，约 450–900 元/年 |
| 免费/开源 | LangGraph、CrewAI、AutoGen、DSH、Codex CLI、PostgreSQL、Redis、Grafana OSS、Prometheus、APScheduler、Cloudflare Tunnel、Let's Encrypt、LiteLLM |

> **成本是一等约束**：$60–80/月 ≈ 每天 $2 ≈ 每天 0.2 个复杂任务。预算熔断是能否开机的前提，粒度是任务级预估 ＋ 硬上限 ＋ 事后归因。

---

## 7. 开发优先级

| 优先级 | 内容 |
|---|---|
| P0 | Linux 服务器 ＋ Docker ＋ LangGraph ＋ DeepSeek API ＋ Jev ＋ 最小控制层 ＋ 简单开发 Agent ＋ APScheduler 定时 ＋ **质量门禁（ruff/mypy/pytest/pre-commit）** |
| P1 | 质量门禁流水线 ＋ QA Agent ＋ 文档 Agent ＋ Web 控制台 |
| P2 | 监控告警 Agent ＋ 预算熔断 ＋ 紧急终止器 ＋ IM 通知 ＋ 日程管理 |
| P3 | Kaggle 模板 ＋ Web/算法库模板 ＋ CrewAI 子流程 ＋ 自然语言排程 |
| P4 | 难度路由 ＋ 失败升级 ＋ AutoGen 按需 ＋ 监控面板 ＋ Muse/Dot 可选触发器 |

> **已冻结的修正**：质量门禁从 P1 提到 **P0**——它是 Agent 唯一能自我纠错的机制，没有它整个循环就是烧钱。

---

## 8. 已冻结的整改决策（13 条 ＋ ABC）

原始设计评审提出 13 条整改。逐条裁决结果：

| # | 整改内容 | 状态 |
|---|---|---|
| 1 | 只留 LangGraph 做编排，AutoGen 最多作为单节点内部实现库 | ✅ 落到文件与步骤 |
| 2 | 模型版本 → 四个能力档位，模型只是实现 | ✅ `config/tiers.yaml` ＋ LiteLLM |
| 3 | 每 Agent 一容器 → 同镜像 ＋ 挂载矩阵 ＋ 容器内非 root | 机制待补（挂载矩阵已定，D4 落地） |
| 4 | 日志迁出 PG | ⚠️ **不照做**，见下方决策 B |
| 5 | 按任务粒度切模型 | ✅ 精确化为「只发生在循环边界」 |
| 6 | 主干只保留 3 个不可变契约（输入/产物/验收） | ✅ `app/contract.py` |
| 7 | 强制 per-task worktree ＋ per-run 分支，主干只接受过门禁的 PR | ✅ 见决策 A |
| 8 | 点状审批 → 策略化预授权 | 机制待补（`config/policies.yaml`，D5） |
| 9 | 最小门禁进 P0（ruff ＋ mypy ＋ pytest ＋ pre-commit） | ✅ |
| 10 | 先攒 10 个历史任务 ＋ 人工基线作为裁判 | 机制待补（`runs` 表 D1 就带 `human_minutes`） |
| 11 | 禁止 Agent 读 leaderboard 做决策，只用本地 CV | 机制待补（`no-lb-read` 门禁，D8） |
| 12 | prompt 当代码管理（版本化 ＋ 回归） | 机制待补（`prompts/<stage>.md` ＋ `spans.prompt_sha256`，D4） |
| 13 | Human Gate 必须能挂 8 小时不超时 | ✅ checkpointer ＋ `interrupt`／`waiting_approval` 状态行 |

### 已冻结的三项决策

- **决策 A（第 7 条合并纪律）**：本地裸仓库为 origin，per-run 分支 ＋ 门禁通过后快进合并到 main（`merge_run()`）；GitHub PR 形态只对托管在 GitHub 的项目启用。
- **决策 B（第 4 条事件存储）**：留 PostgreSQL ＋ JSONL 双写 ＋ 90 天清理，不上 Loki。`events`/`spans` 只 INSERT 不 UPDATE。
- **决策 C（第 10 条评测收集时点）**：D1 建表就带 `human_minutes` / `human_cost_usd`，从第一个真实任务起持续收集，D9 做 A/B 与裁判。

### 策略化预授权的数据结构（第 8 条，`config/policies.yaml`）

```yaml
- {scope: task, kind: license,    rule: allowlist, limit: [MIT, Apache-2.0, BSD-3], action: auto_pass}
- {scope: task, kind: dependency, rule: denylist,  limit: [GPL-3.0, AGPL-3.0],      action: need_human}
- {scope: day,  kind: submission, rule: rate,      limit: 2, window: 1d,            action: block}
- {scope: task, kind: budget,     rule: cap,       limit_usd: 3,                    action: pause}
```

落成 `can_proceed(kind, payload)` 一个函数：**策略命中就自动通过，未命中才转人**。HG4 因此从「每次点批准」变成「只点例外」。

---

## 9. 流程图：盒子全量清单

> 流程图的唯一事实来源是 `app/registry.py`（一条记录 = 一个盒子）。**D1 之后由图生成，不手工维护 mermaid**——这样流程图、控制台卡片、监控指标不会脱节。

**配色（classDef）**：

| 层 | 色值 |
|---|---|
| 编排 Agent | `#4A90D9` |
| 需求 Agent | `#50B86C` |
| 架构 Agent | `#F5C542` |
| 开发 Agent | `#F07B3F` |
| QA Agent | `#E84855` |
| 部署 Agent | `#9B59B6` |
| 文档 Agent | `#95A5A6` |
| Human | `#2C3E50` |
| 可插拔模板 | `#1ABC9C` |
| 监控告警 Agent | `#FF69B4` |
| 紧急终止器 | `#8B0000` |

**图例（LEGEND）**：L1 编排 Agent ｜ L2 需求 Agent ｜ L3 架构 Agent ｜ L4 开发 Agent ｜ L5 QA Agent ｜ L6 部署 Agent ｜ L7 文档 Agent ｜ L8 Human ｜ L9 可插拔模板 ｜ L10 监控告警 Agent ｜ L11 紧急终止器。

**控制层（CTRL：编排 Agent）**：SCH 时间排程器（cron/自然语言/事件）、S 排程器（队列/依赖/优先级/重试）、AS 任务评定器（难度/置信度/预估成本）、RT 难度路由器（简单/中等/复杂）、E 执行器（Worker 调度）、J 判断器（结构化判断）、UP 失败升级器（升级模型）、CB 预算熔断器（降级/暂停/转人工）、T 模板选择器（按项目类型加载）、KS 紧急终止器（分层终止/恢复）、DONE 归档。

**控制流**：

```
HUMAN --(定时/手动)--> SCH --> S --> AS --> RT --(简单|中等|复杂)--> E --> WF
Q0 --> J
J --(通过)--> S
J --(失败/低置信)--> UP --> RT
J --(需审批)--> HG4
J --(切换模板)--> T --> WF
J --(完成)--> DONE
MON2 --> CB ;  MON4 --> CB ;  AS --> CB
CB --(超预算)--> S ;  CB --(降级)--> RT ;  CB --(暂停/转人工)--> HUMAN
```

**紧急终止**：

```
HUMAN --(一键终止)--> KS
KS --(停止)--> E ;  KS --(冻结)--> S ;  KS --(切断)--> API 网关
KS --(保存)--> CP 检查点 ;  KS --(记录)--> DOC8 ;  KS --(通知)--> MON6
CP --(恢复)--> S
```

**模板挂接（5 条虚线）**：TPL1 Kaggle 替换阶段3-4 → PRO 且替换阶段4 → DEV；TPL2 Web 应用 扩展阶段4-5 → DEV；TPL3 算法库 扩展阶段2-4 → DES；TPL4 自动化脚本 扩展阶段4-6 → DEL；TPL5 自定义 任意挂接 → WF。

> **已冻结的修正**：模板**不能改图结构**。模板可声明的只有 `id / name / description / stages[{id,name,replaces|extends|prompt,tier,gates,gates_extra,accept,loop{max_iter,budget_usd}}] / gates_extra / approvals_extra / budget`。模板禁做三件事：①不能改图结构；②不能加载任意代码（钩子必须注册在 `app/hooks.py`，模板只引用名字）；③不能引入新 Agent 角色。

**控制台 8 个页面（每页对应一层盒子）**：①总览：活体流程图（卡片墙，状态灯/今日调用数/最近决策/错误）②任务详情：阶段 1–6、Q0–Q10、DEV 循环、检查点、交接文档 ③审批中心：HG1–HG5 ④监控面板：MON1–MON8（含 20/10/5/1% 四道线）⑤配置：档位 ＋ Key ＋ 模板 ＋ 预算 ＋ 门禁集 ⑥交付物：DOC1–DOC8 ＋ JSONL 下载 ⑦紧急终止：KS（四层作用域 ＋ 恢复入口）⑧日程管理：SCH。

---

## 10. 附录：模型接入速查

| 模型 | 默认接入 | 说明 |
|---|---|---|
| ChatGPT GPT-5.6 Sol | Codex | 每个 Agent 独立 `CODEX_HOME` |
| DeepSeek V4 Pro / Flash | DSH | DSH 内置 DeepSeek Provider |
| Qwen3.5 Plus | DSH | DSH 内置 Qwen Provider |
| Kimi K2.7 Code | DSH | DSH 内置 Kimi Provider；可走 Codex 桥接 |
| Jev | API 直调 | 窄判断专用 |

---

## 11. 模板接口（已冻结）

模板接口 = **三个不可变类型 ＋ 一份 yaml ＋ 三个钩子**。改了这三个类型就是重写整个系统。

```python
TIERS = ("planning", "code-strong", "code-cheap", "judge")
HOOKS = ("setup", "accept", "on_complete")

@dataclass(frozen=True)
class Artifact:
    kind: str; name: str; format: str = "md"; path: str | None = None; content: str | None = None

@dataclass(frozen=True)
class StageIO:
    task_id: str; stage: str; template: str = "default"; tier: str = "code-cheap"
    budget_usd: float = 0.0; spent_usd: float = 0.0
    inputs: dict = field(default_factory=dict); hooks: dict = field(default_factory=dict)
    # P3 交接契约（2026-11-09 增补）：`{阶段名: notes/handoff-<阶段>.md 全文}`。
    # 只读、由 worker 在阶段开始时填；阶段之间靠它传「结论与证据」，而不是靠被剪断的正文。
    handoffs: dict = field(default_factory=dict)

@dataclass(frozen=True)
class StageResult:
    status: Literal["pass", "fail", "need_human", "blocked"]
    artifacts: list = field(default_factory=list); cost_usd: float = 0.0; loops: int = 0
    next_hint: str | None = None; note: str = ""

class Runtime(Protocol):          # 模板钩子能碰的能力面，故意很小
    def log(self, msg: str) -> None: ...
    def emit(self, kind: str, **data) -> None: ...
    def artifact(self, a: Artifact) -> None: ...
    def run_gate(self, gate_id: str) -> bool: ...
    def ask_human(self, kind: str, summary: str, payload: dict) -> bool: ...
```

**接口可用的可执行证明**（两个模板 ＋ 一个自检脚本）：

- `templates/noop.yaml`（`stages: []`）——证明主干不需要模板也能跑，模板是可选覆盖不是必需依赖
- `templates/default.yaml`（完整 6 阶段）——证明主干能读满所有字段
- `tests/test_smoke.py`——加载两份、校验字段、校验 tier 合法（`python tests/test_smoke.py`，不需要 pytest）

真实的五个模板（kaggle/webapp/algo/script/custom）留到 D8。

---

## 12. 交付路线 D1–D9

每一步都能在服务器上打开浏览器看到东西。

| 步骤 | 内容 |
|---|---|
| D1 | compose（PostgreSQL/Redis/LiteLLM）＋ 建表（`runs` 表带 `human_minutes`/`human_cost_usd`）＋ `/health` |
| D2 | `registry.py` ＋ 卡片墙 ＋ 2 秒轮询刷新 ＋ `/api/*` JSON 契约 |
| D3 | 档位配置页 ＋ Key 输入 ＋「发 hello 任务」按钮 |
| D4 | `tasks` 表 ＋ worker ＋ 一个真实 Agent 跑通（挂载矩阵、`spans.prompt_sha256` 在此定） |
| D5 | 门禁 Q1–Q10 ＋ 判断器 ＋ 修复循环 ＋ `policies.yaml` |
| D6 | 6 阶段串起来 ＋ HG1–HG5 审批中心 |
| D7 | 监控 8 件套 ＋ 告警 ＋ 紧急终止 ＋ 恢复 ＋ `notifications` 表 ＋ `/metrics` |
| D8 | 模板层（先 Kaggle，含 `no-lb-read` 门禁）＋ DOC1–8 ＋ Telegram |
| D9 | eval（10 个历史任务 ＋ 人工基线 ＋ A/B 裁判） |

**v1 验收边界（L1）**：接任务（手动或 cron）→ 单 Agent 带门禁跑完一个小任务 → 超预算自动停 → 人能在 Web/IM 批准或 `/kill` → 全过程有 trace 可查。

**L1 vs L2**：**L1 全盒子通电**（逻辑闭环齐、每格跑通一次、浏览器里能看到全流程图在动）＝ D1–D9 交付；**L2 全盒子可信**（每格有测试/阈值/回归）需要评测 ＋ 时间。验收按 L1。

---

## 13. 六个「生长缝」

决定系统是「生长」还是「重写」的六处结构，必须在 D1–D3 定对：

1. **task = 一个大阶段**——阶段间靠 `tasks.stage` 队列推进，LangGraph 图只活在阶段内
2. **`StageIO` / `StageResult` 不可变类型**——阶段内部可换 CrewAI/AutoGen/自研子图
3. **`registry.py` 一盒子一条记录**——加功能 = 加一行
4. **`decisions` 单一决策账本**——判定/路由/升级/熔断/审批同表，自动进 UI/审计/eval
5. **tier ＋ LiteLLM 档位**——换模型 = 改 yaml
6. **cancel flag**——DB 标志 ＋ 每次 LLM/容器调用前检查

缝解决不了、必须真实投入的三件事：**评测集**、**多机**（worker 用 `SKIP LOCKED` 天然可多实例；跨机需把 `run_agent` 抽成 agent 服务）、**模板领域逻辑**（Kaggle CV/LB gap、防 leaderboard 过拟合、提交配额）。
