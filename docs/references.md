# 可借鉴的开源项目与论文

记录本文档评审阶段识别出的可复用资源。**目的是防止遗忘**——下次设计某个组件前先翻这里，别重新造。

## 核验状态

> **2026-10-12 用已登录的 `gh`（`api.github.com`）逐个核验完毕。**
>
> 核验手段：`gh api repos/<owner>/<repo>` 取 license / stars / `pushed_at` / `archived`；ambiguity 的 license 直接读 `repos/<o>/<r>/license` 原文；关键 API 名用 `gh search code` 确认存在于源码；Python 包用 PyPI JSON API 确认存在与版本。
>
> 全部 24 个仓库**均存在、均未归档**。本文件已按核验结果更正名称与 license。

## 图例

| 标记 | 含义 |
|---|---|
| `[已核验]` | 2026-10-12 用 `gh api` / `gh search code` / PyPI 确认 |
| **依赖** | 直接装进 compose / requirements，当成组件用 |
| **抄设计** | 读源码学结构，不引入依赖 |
| **备选** | 是一整条替代路线，选它就意味着放弃自研主干 |

## 三处名称变更（原清单是错的，已更正）

| 原写法 | **正确名称** | 说明 |
|---|---|---|
| `All-Hands-AI/OpenHands` | **`OpenHands/OpenHands`** | 组织改名（GitHub 会重定向，但写新名） |
| `geekan/MetaGPT` | **`FoundationAgents/MetaGPT`** | 组织改名 |
| `princeton-nlp/SWE-bench` | **`SWE-bench/SWE-bench`** | 组织改名 |

## License 警告（**直接影响选型，必读**）

规格 §5 写的是「除域名外**优先使用免费/开源组件**」。核验后有三个项目的 license **不是标准开源**，要么避开，要么想清楚边界：

| 项目 | 实际 license | 影响 |
|---|---|---|
| **n8n-io/n8n** | **Sustainable Use License（非 OSI 开源）**，LICENSE 原文写明「Content of branches other than the main branch are not licensed」 | 自用可以，**不能当成开源组件对待**；且它是「整条替代路线」，选了就等于放弃自研 |
| **Arize-ai/phoenix** | **Elastic License 2.0 (ELv2)** | 非开源，禁止作为托管服务对外提供 |
| **SakanaAI/AI-Scientist** | 自定义 *The AI Scientist Source Code License v1.0*（基于 Responsible AI Source Code License v1.1） | 非标准开源，使用前读条款 |

**混合 license（核心 MIT/Apache，企业目录另算）**——正常使用核心部分没问题，但**不要 git submodule 整个仓库**、不要依赖 `ee/` / `enterprise/` 目录：

| 项目 | 结构 |
|---|---|
| `BerriAI/litellm` | `enterprise/` 目录另 license，其余 **MIT** |
| `activepieces/activepieces` | `packages/ee/` 另 license，其余 MIT 系 |
| `langfuse/langfuse` | `ee/`、`web/src/ee/`、`worker/src/ee/` 另 license，其余 MIT（Copyright 现属 **ClickHouse, Inc.**） |
| `windmill-labs/windmill` | **Apache-2.0 或 AGPLv3**（双授权）+ 企业特性 proprietary |
| `modelcontextprotocol/servers` | 正在从 MIT 迁移到 **Apache-2.0** |
| `openai/mle-bench` | **MIT**（干净） |
| `humanlayer/humanlayer` | **Apache-2.0**（干净） |

---

## 1. 编排与持久化（对应规格 §4.9、§4.6、§4.11）

| 项目 | license | stars | 最后 push | 用途 / 借鉴点 | 方式 |
|---|---|---|---|---|---|
| [`langchain-ai/langgraph`](https://github.com/langchain-ai/langgraph) | MIT | 43,135 | 2026-10-12 | 唯一编排框架。源码确认存在 `libs/checkpoint-postgres/langgraph/checkpoint/postgres/__init__.py` 与 `libs/prebuilt/langgraph/prebuilt/interrupt.py` —— **`PostgresSaver` + `interrupt()` 直接满足 §4.6 Human Gate 与 §4.11 检查点，不要自研检查点** | 依赖 |
| [`temporalio/temporal`](https://github.com/temporalio/temporal) | MIT | 23,634 | 2026-10-12 | 持久化执行的理论参照：确定性重放 + **副作用只允许出现在 activity 里**。这是「恢复后不会重复扣 Kaggle 提交配额」的解法 | 抄设计 |
| [`agronholm/apscheduler`](https://github.com/agronholm/apscheduler) | MIT | 7,652 | 2026-10-11 | 时间排程器（§4.7）。必须用 `SQLAlchemyJobStore`；必须**单调度器 + 分布式锁**，否则多 worker 会重复触发 | 依赖 |
| [`windmill-labs/windmill`](https://github.com/windmill-labs/windmill) | Apache-2.0 / AGPLv3 | 18,162 | 2026-10-12 | 整条替代路线，自带定时 + 人工审批 + UI | 备选 |
| [`n8n-io/n8n`](https://github.com/n8n-io/n8n) | ⚠️ Sustainable Use | 207,092 | 2026-10-12 | 同上 | 备选 |
| [`activepieces/activepieces`](https://github.com/activepieces/activepieces) | MIT + `ee/` | 25,022 | 2026-10-12 | 同上 | 备选 |

**为什么不选自研检查点**：检查点必须区分「可重放状态」（消息历史、文件 diff、迁移脚本）与「不可重放副作用」（Kaggle 每日提交配额、已 push 的分支、已花的钱）。LangGraph 的 checkpointer 解决前者，后者要靠幂等键 + 外部副作用台账（outbox / saga），这套语义 Temporal 已经想了十年。

**Python 版本约束（本机 3.14.7，全部满足）**：`langgraph` 1.2.14（>=3.10）、`langgraph-checkpoint-postgres` 3.1.2（>=3.10）、`apscheduler` 3.11.3（>=3.8）。

---

## 2. 模型网关 / 额度 / 成本 / 可观测（对应规格 §4.8、§4.11、§4.4）

| 项目 | license | stars | 最后 push | 用途 / 借鉴点 | 方式 |
|---|---|---|---|---|---|
| [`BerriAI/litellm`](https://github.com/BerriAI/litellm) | MIT（`enterprise/` 除外） | 61,060 | 2026-10-12 | **最该引入的单个组件**。源码确认存在 `max_budget`（`litellm/proxy/auth/auth_checks.py`、`max_budget_per_session_limiter.py`）与 `fallbacks`（`RouterSettings/Fallbacks/*`）——§4.11 的 20/10/5/1% 阈值与降级梯队几乎可以**声明式配置**，不必自写熔断器 | 依赖 |
| [`langfuse/langfuse`](https://github.com/langfuse/langfuse) | MIT + `ee/` | 35,694 | 2026-10-12 | trace / token / 成本 / prompt 版本。**v3 需要 ClickHouse + Redis 队列 + S3/MinIO，最低约 4 GB，吃光 8 GiB 的余量**；v2 已 EOL | 备选 |
| [`Arize-ai/phoenix`](https://github.com/Arize-ai/phoenix) | ⚠️ ELv2 | 11,807 | 2026-10-12 | 同上，比 Langfuse v3 轻，但非开源 | 备选 |
| [`zilliztech/GPTCache`](https://github.com/zilliztech/GPTCache) | MIT | 8,209 | 2026-09-22 | 语义缓存 | 备选 |

**已定决策**：Langfuse 走**云免费版**，或直接用自建 `spans` 表（控制台本来就要做，trace 放自己 UI 里对 demo 更好看）。**不在 8 GiB 上自建 v3。**

**用 LiteLLM 取代的两个大子系统**（这是砍掉工作量最多的一处）：
- §4.10「每 Agent 独立真实 API Key + 独立 `CODEX_HOME`」→ **1 个 provider 真实 Key 存在网关，每个 Agent 发一个 LiteLLM 虚拟 Key**（各自带预算）
- §4.11「自建额度监控 + 降级梯队 + 熔断器」→ **LiteLLM 的 `max_budget` / `rpm` / `fallbacks` 配置**

**Python 版本约束**：`litellm` 1.105.0 要求 `>=3.10,<3.15` —— **本机 3.14.7 可用，但踩在边界上**，未来升到 3.15 会装不上。

---

## 3. 质量门禁（对应规格 §4.3，**必须在 P0**）

| 项目 | license | stars | 最后 push | 用途 / 借鉴点 | 方式 |
|---|---|---|---|---|---|
| [`pre-commit/pre-commit`](https://github.com/pre-commit/pre-commit) | MIT | 15,623 | 2026-10-09 | P0 最小门禁。一个 `.pre-commit-config.yaml` 串起 black / ruff / mypy / bandit。**最省力的门禁实现**，不用自己写 runner | 依赖 |
| [`semgrep/semgrep`](https://github.com/semgrep/semgrep) | LGPL-2.1 | 16,999 | 2026-10-12 | 静态安全扫描，规则可自定义，比 bandit 表达力强 | 依赖 |
| [`promptfoo/promptfoo`](https://github.com/promptfoo/promptfoo) | MIT | 25,933 | 2026-10-12 | **判断器回归集**。§4.3 的 Q8 Agent 评审 / §4.1 判断器必须有回归集，否则判断器的错误率被放大到全系统 | 依赖 |
| [`github/codeql`](https://github.com/github/codeql) | MIT | 10,192 | 2026-10-12 | 深度安全分析。重；单机 8 GiB 上属于负资产 | 备选 |
| [`SonarSource/sonarqube`](https://github.com/SonarSource/sonarqube) | LGPL-3.0 | 11,064 | 2026-10-12 | 复杂度 / 架构 / 重复。自带全套指标与 UI，但要 JVM + 数据库，重 | 备选 |

`pre-commit` 4.6.2 要求 Python `>=3.10`（本机 3.14.7 满足）。

**门禁的表达力原则**：门禁就是「任意 shell 命令」。任何领域校验（Kaggle 的 CV 泄漏检查、Web 的 API 契约测试、算法库的 benchmark 阈值）都能表达成一条 gate 命令 + 一个 `accept` 谓词。**模板的表达力由「能跑任意命令」保证，不由「能改图」保证。**

---

## 4. 自动开发 Agent（工作流层）

| 项目 | license | stars | 最后 push | 用途 / 借鉴点 | 方式 |
|---|---|---|---|---|---|
| [`SWE-agent/SWE-agent`](https://github.com/SWE-agent/SWE-agent) | MIT | 20,533 | 2026-10-06 | **最重要的一个**。论文：*SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering*，[arXiv:2405.15793](https://arxiv.org/abs/2405.15793)。核心洞见 **ACI = Agent-Computer Interface**：Agent 成败很大程度取决于**工具接口设计**，而非模型选择。pass@1 12.5% on SWE-bench、87.7% HumanEvalFix | 抄设计 |
| [`OpenHands/OpenHands`](https://github.com/OpenHands/OpenHands) | MIT | 90,702 | 2026-10-12 | 论文 [arXiv:2407.16741](https://arxiv.org/abs/2407.16741)。抄两点：**每任务一个沙箱**、**事件流（event stream）作为唯一状态源** | 抄设计 |
| [`FoundationAgents/MetaGPT`](https://github.com/FoundationAgents/MetaGPT) | MIT | 70,818 | **2026-01-21** ⚠️ | **角色间以文档交接**的格式值得抄——直接对应 §4.5 的交接文档。已 9 个月无提交 | 抄设计 |
| [`SakanaAI/AI-Scientist`](https://github.com/SakanaAI/AI-Scientist) | ⚠️ 自定义 | 14,703 | **2025-12-19** ⚠️ | 假设 → 实验 → 记录 → 评审的闭环结构。已 10 个月无提交 | 抄设计 |

**这条给规格带来的修正**：难度路由（§4.1 `RT`）假设「难任务 = 换更强的模型」。SWE-agent 的结论指出**工具接口设计的影响可能大于模型档位**——所以 `RT` 除了选 tier，还应当能选「用哪套工具接口」。

---

## 5. Kaggle / 数据科学模板（模板层）

### 5.1 已有两个可用参照

| 项目 | license | stars | 最后 push | 用途 | 方式 |
|---|---|---|---|---|---|
| [`openai/mle-bench`](https://github.com/openai/mle-bench) | **MIT** | 1,771 | 2026-04-24 | **唯一硬标尺**。75 个 Kaggle 竞赛的离线评测集。验证「Kaggle 模板到底有没有用」只能靠它 | 依赖 |
| [`WecoAI/aideml`](https://github.com/WecoAI/aideml) | MIT | 1,571 | 2026-09-03 | 实验搜索。树搜索 + **每次只改一处** + 按验证分数剪枝。代码短，适合直接抄 | 抄设计 |

### 5.2 「D8 前必须先找到它」——**已找到，但结论是：不存在值得抄的成熟项目**

上一版本文档里记着一个「用 LangGraph 写的 Kaggle 多 Agent，含 CV/LB gap 与 self-healing 循环」。核验结果：

| 项目 | stars | 最后 push | 结论 |
|---|---|---|---|
| [`Krish3na/kaggle-multi-agent-system`](https://github.com/Krish3na/kaggle-multi-agent-system) | **0** | 2025-11-30 | LangGraph 写法的玩具项目 |
| [`pkohei/kaggle-multi-agent-workflow`](https://github.com/pkohei/kaggle-multi-agent-workflow) | **0** | 2025-07-06 | **文件树与上一个完全相同**（`agents/` `graph/` `tools/` `utils/` 逐文件一致）——是复制品，不是独立实现 |
| [`MSNP1381/kaggle-Agent`](https://github.com/MSNP1381/kaggle-Agent) | 86 | 2026-09-06 | 该关键词下**星标最高**，仍是个人项目 |
| [`Soham-47/kaggle-agent`](https://github.com/Soham-47/kaggle-agent) | 5 | 2026-08-21 | 描述里写了 *submits only after you approve* —— 与 §4.6 Human Gate 同构 |
| [`AteneaLabs/adsa`](https://github.com/AteneaLabs/adsa) | 5 | 2026-08-26 | Autonomous Data Scientist Agent |
| [`cgpadwick/mle-beast`](https://github.com/cgpadwick/mle-beast) | 3 | 2026-07-02 | actor/critic hill-climbing |
| [`byteB8/mle-agent`](https://github.com/byteB8/mle-agent) | 0 | 2026-09-29 | sandboxed code execution + tool loop + evaluation harness + trajectory distillation |

**这是一个有价值的负面结论**：Kaggle-Agent 开源生态基本由 hackathon capstone 组成，最高 86 星，**没有一个能当基础依赖**。所以 Kaggle 模板只能自己写，mle-bench 是唯一的客观标尺。

**值得花 10 分钟读的唯一一份**：`Krish3na/kaggle-multi-agent-system` 的目录结构。它不是好代码，但结构选择可参考：

```
agents/competition_analyzer.py  agents/model_strategy_agent.py  agents/performance_analyzer.py
graph/state.py  graph/workflow.py
tools/data_tools.py  tools/kaggle_tools.py  tools/ml_tools.py
utils/llm_utils.py  utils/logger.py  utils/submission_tracker.py
configs/competitions.yaml
```

注意它单独有个 **`utils/submission_tracker.py`** —— 独立实现者也会第一时间撞上「提交配额必须记账」这件事，与我们 §4.11 的副作用台账判断一致。

### 5.3 Kaggle 特有的坑（必须写进模板，否则会过拟合）

- **禁止 Agent 读 leaderboard 做决策**（LB 探测）。只能依据本地 CV。
- 提交配额走策略表（`{scope: day, kind: submission, rule: rate, limit: 2, window: 1d, action: block}`），**不能**让 Agent 自由提交。
- 已提交的 LB 分数只写进 `artifacts` 作**事后记录**，不进入决策回路。

---

## 6. 评测（对应规格 §8 与整改清单第 10 条）

外部基准用 `openai/mle-bench`（MIT），判断器回归用 `promptfoo/promptfoo`（MIT）——两个 license 都干净，可以放心依赖。

**已定决策 C**：`runs` 表在 **D1 建表时就带 `human_minutes` / `human_cost_usd` 两列**，从 D4 跑通后第一个真实任务起持续收集；D9 只做 A/B 与裁判。**收集点在 D1，裁判点在 D9。**

理由：新仓库里「10 个历史任务」根本不存在，把评测收集放到 D9 就等于永远收不到。没有评测集，「完成」只等于「能跑」。

---

## 7. 明确不引入（附理由，省得以后重新讨论）

| 不引入 | 理由 |
|---|---|
| **CrewAI / AutoGen 作为框架层** | 三层框架并用会导致状态同步灾难。只留 LangGraph；AutoGen 的 group chat 最多作为**单个节点内部**的实现库，不做框架间状态同步 |
| **Temporal 本体** | 语义正确但运维太重，4 vCPU / 8 GiB 上不划算。**只抄它的「副作用只在 activity」原则** |
| **自建 Loki / ClickHouse 日志** | 4 vCPU / 8 GiB / 单用户 / 单机，最狠估计约 1.2 万行事件/天 `[推算]`，PG 几年轻松扛住；Loki 自身 300–500 MB 常驻 + 一个新查询语言，是负资产。**替代**：PG 存 `events`/`spans`（只 INSERT 不 UPDATE）+ 同时落一份 JSONL 文件作独立账本 + 90 天清理；量级真上来再换 ClickHouse，表结构不变 |
| **Prometheus + Grafana** | 约 0.5–1 GB，且指标全部来自自己的 PG，属于搬运。**替代**：控制台「监控面板」页直接查 PG 视图（0 MB）。放进 `--profile observability`，默认不启动 |
| **自建 Langfuse v3** | 需要 ClickHouse + Redis 队列 + S3/MinIO，最低约 4 GB，直接吃光余量。**替代**：云免费版 或 自建 `spans` 表 |
| **每 Agent 独立镜像 + 容器常驻** | 4 GiB 容器上限 + 8 GiB 主机 + 并发 1，容器常驻必然 OOM。**替代**：**一个镜像**、容器**按需启停**、git worktree 做隔离、`:ro` 只读挂载做权限切分 |
| **A2A 协议** | 会造出**第二套状态源**，与本系统「状态外置到 DB、不活在 Agent 上下文里」的内核直接冲突。将来若真要用，只允许出现在 `E 执行器` 层做 adapter，且**远端结果必须落 `artifacts`**，与本地 Agent 走同一条路 |
| **GPTCache**（默认不开） | 与「每次调用落 span」的审计需求冲突。先想清楚什么能缓存、缓存命中如何记账，再开 |
| **phoenix** | ELv2 非开源，且与 Langfuse 二选一即可 |

---

## 8. MCP（接入层，不是架构决策）

DSH 本身是 MCP host，读文件 / 跑 shell / 子 Agent 已经是 MCP 语义。有意义的引入场景 = 给 Agent 新的外部能力（GitHub、Kaggle API、浏览器、数据库）。

参考实现：[`modelcontextprotocol/servers`](https://github.com/modelcontextprotocol/servers)（91,166 stars，2026-10-12，正在 MIT → Apache-2.0 迁移）。

**唯一真问题**：MCP server = 外部代码 + 外部凭据，而 §4.10 要求「每 Agent 独立 Key + 最小权限」。server 拿到的权限往往比 Agent 需要的宽。

**规则**：server 按需启、跑在容器里、凭据由 Host 注入而非写进 server 配置、按 §4.10 挂载矩阵限权。

**时机**：D4 之后任意一次「接入新外部能力」。**不是架构决策，是工具接入决策。**

---

## 9. 其他已核验条目

| 项目 | license | stars | 最后 push | 可能用途 |
|---|---|---|---|---|
| [`humanlayer/humanlayer`](https://github.com/humanlayer/humanlayer) | **Apache-2.0** | 11,689 | 2026-06-19 | Human-in-the-loop 的 API 设计参照（§4.6） |
| [`SWE-bench/SWE-bench`](https://github.com/SWE-bench/SWE-bench) | **MIT** | 6,009 | 2026-09-18 | 代码 Agent 的评测基准 |

---

## 附：本系统自己写的部分

以下是**不引入外部项目、自己写**的组件（每个都是纯函数 + 一行注册表记录，不是服务）：

`app/registry.py`（唯一事实来源）、`app/contract.py`（`StageIO` / `StageResult` / `Artifact` / `Runtime` / `TIERS` / `HOOKS`）、`app/worker.py`（队列 + APScheduler + 监控 cron，**同进程**）、`app/graph.py`（LangGraph 阶段内流程）、`app/components/`（每个盒子一个纯函数）、`app/views.sql`（监控层的 4 个视图）、`config/{tiers,gates,budgets,providers,policies}.yaml`、`templates/{default,noop}.yaml`。

**四个能力档位**：`planning` / `code-strong` / `code-cheap` / `judge`。**模型只是档位的实现，模型名不出现在代码里。**

---

*核验日期：2026-10-12 ｜ 核验工具：`gh api` / `gh search code` / PyPI JSON API*
