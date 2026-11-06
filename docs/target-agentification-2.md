# 目标：阶段级 agent 化（第二版）——对着 DeepSeek Harness 的 Super-agent 架构来设计

> 第一版见 `docs/target-agentification.md`（阶段内只读工具循环，已落地：`app/agent.py:440 run_stage_agent`、
> `app/worker.py:419` 按模板 `stage.tools` 分流）。这一版回答两件事：**下一步加什么**，以及
> **和 2026-10-31 DSH 团队公开的 Super-agent 架构比，我们该学哪几条、哪几条不能学**。

## 0. 先把对标对象说准（Super-agent 的四特征与双层）

DSH Super-agent 的核心不是「更聪明的模型」，而是**把人的注意力从 Session 里摘出去**：
Session 变实现细节，事件是输入，Router 判活，Worker 干活。四个特征与对应机制：

| 特征 | 含义 | 机制 |
| --- | --- | --- |
| 连续 | 在 IM、GitHub 等不同信道与同一个 agent 交互 | 多个 Source 汇入同一个 Router |
| 高效 | 并行推进多个复杂任务 | 上下文隔离的 Worker 会话池（一工单一会话一目录） |
| 主动 | 持续观察环境事件、自己找活 | Trigger + 投机执行 |
| 持久 | 始终在线、异常自愈 | 云端无状态计算 + 本地 daemon + Watchdog |

配套三个机制：**两级过滤**（程序层白名单先挡噪音 → 模型语义判断接不接单）、**订阅与直通**
（同一 PR/话题的后续事件直接投给已订阅的 Worker，不再绕回 Router）、**投机执行**（后台先准备，
有用才交）。官方给的边界也很清楚：Router 用轻模型（只做判断），Worker 用最强模型（决定代码质量）。

合成负载实测（约 300 条消息、20 条工作请求、每方案 5 次）：完成时间 **p50 12.4 分钟、p95 15.7 分钟**，
单会话 + 子助手的 p95 是 **29.5 分钟**；官方同时声明这组数字衡量的是调度与协作，不是单任务执行力。

参考：[Super-agent 架构详解（含原型实战）](https://eogee.com/article/302)、
[DeepSeek 提出 Router+Worker 双层架构](https://www.ithome.com/1/020/615.htm)、
[开源原型与实验数据](https://aideepthink.cn/news/202611-deepseek-superagent-prototype-router-worker-open-source)。

## 1. 我们的形状 vs 它

| 维度 | 本系统（Work as Team） | Super-agent |
| --- | --- | --- |
| 交互入口 | QQ Bot（私聊/群）+ Web 面板 + 讨论区 | IM、GitHub 评论等多源，全部汇入 Router |
| 判断层 | `intake`（讨论区）判「信息够不够」，人点「采纳」才建任务 | Router 语义评估「接不接单」，可用自动接单 |
| 单元 | **任务**（有阶段、预算、期限、可急停） | **工单**（有授权依据、策略版本、范围） |
| 执行体 | 阶段循环 → 每阶段一次调用（可选工具循环），沙箱容器内跑门禁 | Worker 会话池，每工单一个会话 + 一个目录，工具全开 |
| 上下文 | 每阶段新会话；`outputs/*.md` 当压缩产物 | Worker 独立上下文；后续事件直通同一 Worker |
| 验证 | **外部门禁**（Q1–Q12 命令）判 pass/fail | 模型自证（跑测试、看输出） |
| 并行 | 阶段串行；同模板多任务靠 `SKIP LOCKED` | Worker 池并发（原型默认 3） |
| 持久 | `restart: always` + 宿主 cron `/health` 自检 + QQ 告警 | 无状态云端 + 本地 daemon + Watchdog |
| 成本控制 | 档位 + 每任务虚拟 Key 预算 + 每轮查急停 | 预算 + 压缩；Router 用轻模型省下来 |

**结论先说**：二级过滤、线程直通、上下文隔离这三条我们**已经有了一半**（讨论区就是过滤+语义评估，
任务目录就是隔离，QQ 直通就是跨信道）；真正缺的是**②线程直通到正在跑的任务**、**③Worker 工具面**
（写/跑/自查）、**④子代理隔离**。我们不缺 Router——缺的是 Router 与 Worker 之间的那条线。

## 2. 要补的五件（对应 Super-agent 的机制，不是照抄）

### 2.1 阶段内写（`write_file` / `patch`）
只写 `sandbox.task_dir`，写前必须 `read_file` 过同一路径（防闭眼覆盖）；产物仍要被 `file:` 块引用才算交付。
对应 Worker 的工具面，但收窄到任务目录。

### 2.2 阶段内跑（`run`，白名单命令）
不允许任意 shell：只跑模板 `stage.commands` 声明的命令（`pytest -q`、`python src/run_experiments.py`），
超时 + 输出截断，跑在同一个沙箱容器里。**这条是刻意与 Super-agent 相反的取舍**——它把执行权交给 Worker，
我们把「能不能跑、跑的结果算不算过」留在门禁里，因为我们的交付是可判定的（Q1–Q12 有命令有退出码）。

### 2.3 阶段内自查（门禁前移一半）
循环里可以跑本阶段的 `checks`（Q1–Q4），失败就再迭代一轮；**最终 pass/fail 仍由 `gates.run` 决定**。
账目分开：自查轮进 `spans(kind=selfcheck)`，与正式门禁不混。这是 Super-agent「模型自证」在我们这里的
安全版本：让模型自己少交一次废稿，但别让它给自己发毕业证。

### 2.4 子代理（`review` / `probe`）
对应 Super-agent 的 Worker 池：父阶段把「读全仓做评审」「试跑实验脚本」派给子会话，子会话独立上下文
与独立预算，只回结构化 JSON 结论。**不做**模型自建子代理——角色进模板白名单（与规格 §9 一致）。

### 2.5 线程直通（Thread 订阅）
这是差距最大的一条：现在 QQ 里跟一句「这个任务为什么卡在 dev」，走的是 `intake` 的新讨论，
而**不是**正跑着的那个任务。补法：讨论/回答一旦绑定到任务（`discussions.task_id`），后续消息
直接路由到该任务的阶段上下文（或任务级问答），不再重新建讨论、不再重复确认。对应 Super-agent
的「订阅与直通」，也是它 p95 能压到 15.7 分钟的原因之一（省掉每次决策往返）。

## 3. 明确不学（以及理由）

| 不学 | 理由 |
| --- | --- |
| 通用 shell / 全开工具 | 它有权限档位兜底，我们靠命令白名单；两条路同时开会把门禁架空 |
| 模型自证当验收 | 我们的交付可判定（命令 + 退出码），外部门禁比自证便宜且可审计 |
| 自动接单（默认） | 我们已有「人点采纳」这一步；自动接单要先有范围与授权依据的强约束（它的原型也写明这是研究代码） |
| 云端长驻 daemon | 我们是单机 Compose + systemd 重启 + cron 自检，够用；再往上才需要 Watchdog 那套 |
| 投机执行 | 我们的瓶颈是预算与门禁，不是「准备太慢」；先有度量再说 |

风险面它自己写了，我们也认：**云端被攻破 → 所有挂上去的端侧都可及**；**凭据进上下文 → 正常执行也有泄露路径**。
我们的对应做法是：任务容器只挂任务目录、密钥走虚拟 Key、工具面收窄——这三条都不该为了「更像 Super-agent」而放松。

## 4. 实施顺序与判据

| 步 | 做什么 | 判据 |
| --- | --- | --- |
| ① | `write_file` / `patch` | 冒烟能构造「未读先写」被拒；真任务 `dev` 阶段少一轮重试 |
| ② | `run` 白名单命令 | 人为失败的命令，模型读到 stderr 后修好、第二次过门禁 |
| ③ | 自查（`stage.checks` 前移） | 门禁失败次数下降，`spans` 里两类账分得开 |
| ④ | 子代理 `review` / `probe` | 子会话有自己的 `spans` 与预算；父阶段只收 JSON |
| ⑤ | 线程直通 | QQ 追问不再新建讨论，直接进任务上下文；`decisions` 记「直通」 |

灰度与回滚与第一版一致：模板字段（`stage.tools` / `stage.commands` / `stage.checks`）清空即回到一次性调用，不动代码、不动迁移。

## 5. 相关位置

- `app/agent.py:307 run_stage`（对照组）、`app/agent.py:440 run_stage_agent`（现有工具循环）
- `app/worker.py:419` 按 `stage.tools` 分流；`app/worker.py:404` 每轮前查急停
- `app/tools.py:145 TOOLS`、`app/tools.py:59 _resolve`（写路径必须复用这一处）
- `app/intake.py`（讨论区=两级过滤的语义层）、`app/main.py` 的 `/api/intake/*` 与任务问答
- `docs/target-agentification.md` §7 三条铁律、§8 明确不做
