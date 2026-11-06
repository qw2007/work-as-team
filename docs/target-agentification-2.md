# 目标：阶段级 agent 化（第二版）——和 DSH 那类 super agent 的对照

> 第一版在 `docs/target-agentification.md`（阶段内只读工具循环，已落地：`app/agent.py:440 run_stage_agent`、
> `app/worker.py:419` 按模板 `stage.tools` 分流）。这一版回答的是下一步：**从「阶段内有工具」走到
> 「阶段内能干活、能自查、能派子代理」，以及哪些地方不该学通用 super agent。**

## 1. 先把两边的形状摆出来

| 维度 | 本系统（Work as Team） | DSH 0.2.0-rc.2 这类 super agent |
| --- | --- | --- |
| 谁在循环 | `worker.py` 的阶段循环（外层）＋ `run_stage_agent` 的工具循环（内层，有界轮数） | 单一 agent loop，靠工具与子代理不断推进，轮数由预算与压缩控制 |
| 工具面 | 白名单只读（`read_file/list_files/grep`），写与跑在**门禁**里 | 读写执行全开，权限档位（read-only / workspace-write / danger-full-access）＋审批策略 |
| 验证 | 外部门禁（Q1–Q12 命令）判 pass/fail，模型只交产物 | 模型自证（跑测试、看输出），人类抽查 |
| 上下文 | 每阶段新会话；阶段间靠 `outputs/*.md` 与 `inputs` 传话 | 长会话 + 自动压缩 + 子代理隔离（`subagent_fork` 继承会话） |
| 记忆 | `registry` / DB / 模板是唯一事实来源 | 知识页 + 长期记忆（Hindsight） |
| 并行 | 阶段串行；同模板多任务靠 `SKIP LOCKED` 抢 | 子代理并行、`workflow` 脚本扇出 |
| 成本 | 档位 + 每任务虚拟 Key 预算 + 每轮 `before_round()` 查急停 | token 预算 + 压缩，靠人盯 |

**一句话对照**：DSH 把「验证」放在模型手里（它能跑、能看、能改），我们放在模型外面（门禁只认命令输出）；
所以 DSH 的自由度换来了通用性，我们换来了可审计与便宜。下一步要动的**不是**把门禁交给模型，
而是让模型在门禁**之前**自己能多迭代几轮。

## 2. 缺的四件（这次要加的全部）

### 2.1 阶段内写（`write_file` / `patch`）
只允许写 `sandbox.task_dir` 下的路径（与工具注册表同一套 `_resolve`），写之前要求先 `read_file` 过同一路径——
防「闭眼覆盖」。产物仍然要被 `file:` 块引用才算交付，避免模型自说自话。

### 2.2 阶段内跑（`run`，只跑白名单命令）
不允许任意 shell。允许的只有：模板里 `stage.commands` 声明的命令（例如 `python -m pytest -q`、`python src/run_experiments.py`），
且跑在**同一个沙箱容器**里、有超时与输出截断。这一条是 DSH 与我们的最大差别，必须显式收窄，
否则门禁的「外部判定」就名存实亡。

### 2.3 阶段内自查（把门禁的一部分前移）
阶段循环里允许跑本阶段的 `checks`（Q1 格式化 / Q2 静态检查 / Q3 类型 / Q4 单测），拿到失败输出后**再迭代一轮**。
真正的 `pass/fail` 仍由阶段结束后的 `gates.run` 决定——自查只是让模型少交一次废稿。
记账上：自查跑的轮次进 `spans`，与正式门禁分开统计（同一命令跑两次不能算两次门禁）。

### 2.4 子代理（评审与实验隔离）
像 DSH 的 `subagent` 那样：父阶段把「读完整仓库做评审」这类活派给子会话，子会话有独立上下文与独立预算，
只回一段结构化的结论（JSON），父阶段再决定改还是交。第一批只开两个角色：`review`（Q8 的读侧）与
`probe`（实验脚本的试跑）。**不做**模型自建子代理——角色在白名单里，与 `HOOKS` 一样。

## 3. 四步实施（每步有判据）

| 步 | 做什么 | 判据 |
| --- | --- | --- |
| ① | `write_file` + `patch`（同目录写、先读后写） | 冒烟里能构造「未读先写」被拒；真任务里 `dev` 阶段少一轮重试 |
| ② | `run`（白名单命令，沙箱内、有超时） | 一个人为失败的命令，模型能读到 stderr 并修好，第二次过门禁 |
| ③ | 自查（`stage.checks` 前移） | 同一任务的门禁失败次数下降，且 `spans` 里两类记录可区分 |
| ④ | 子代理 `review` / `probe` | 子会话有自己的 `spans` 与预算；父阶段拿到的只有 JSON 结论 |

回滚方式与第一版一致：模板里把 `tools:` 清空就回到一次性调用，不改代码。

## 4. 明确不做（对照 DSH 之后仍然不做）

- **不给通用 shell**：DSH 靠权限档位约束，我们靠命令白名单；两条路不能同时开。
- **不让模型决定「验不验证」**：门禁是外部事实，DSH 的自证适合开放任务，我们的门禁适合可判定的交付。
- **不做模型自建 agent**：角色写进模板白名单，与规格 §9 一致。
- **不引入长会话**：阶段边界即压缩点，`outputs/*.md` 就是压缩产物；DSH 的自动压缩解决的是我们不需要解决的问题。

## 5. 度量与灰度

- 灰度开关：模板 `stage.tools` / `stage.commands` / `stage.checks` 三项分级开启，默认只开 ①；
- 度量：每个任务的「阶段重试次数」「门禁失败次数」「每阶段工具调用次数」「子代理花费占比」进 `spans` 与任务页；
- 回滚：清空模板字段（不改代码、不改迁移），与第 1 版同一口令。

## 6. 相关位置

- `app/agent.py:307 run_stage`（对照组）、`app/agent.py:440 run_stage_agent`（现有工具循环）
- `app/worker.py:419` 按 `stage.tools` 分流；`app/worker.py:404` 每轮前查急停
- `app/tools.py:145 TOOLS`、`app/tools.py:59 _resolve`（写路径要复用这一处）
- `docs/target-agentification.md` §7 三条铁律、§8 明确不做
- DSH 对照面：`@deepseek-ai/dsh-agent-loop`、`dsh-agent-preset`、`dsh-authorization`、`subagent` / `workflow` 工具（本 harness 侧）
