# 交接单 A：向多 agent 进化（含操作规范）

> 用途：把「多 agent 进化目标」交给另一个会话执行，**不用回头读代码就能开工**。
> 姊妹文档：`docs/block-composition-feasibility.md`（块化 DIY 的可行性与 P0–P4 路线）、
> `docs/handoff-b-extensions.md`（拓展项）。
>
> 图例：✅ 已完成（含验收证据位置）｜🟡 部分（缺的具体是什么）｜⬜ 未做（做法与验收）
>
> 三条贯穿约束：
> 1. **验证在模型外**：任何"agent 自评通过"都不算数，必须有门禁/verify/checks 的机器读数。
> 2. **钱要能算清**：新链路要么走 `runs.cost_usd` 记账，要么明确标"不记费"，不能既不算也不说。
> 3. **可回滚**：每一步都要能在不改数据的前提下回退（关开关、换模板、停调度），不做不可逆迁移。

---

## A1 阶段可插执行器 ✅

**证据**：`app/agent.py` 的 `run_stage_agent(..., ctx)`，`agent: llm|agent|dsh`；`AGENT_KINDS = {"llm","agent","dsh"}`。

**留给后来者的规范**
- 加第四种执行器 = 在 `AGENT_KINDS` 加一个值 + 一个 `run_<kind>` 分支 + 冒烟断言；**不要**在 worker 里写 `if kind == ...` 的分支塔。
- 新执行器必须接受同一个 `ctx`（task_id/mounts/allowed_commands/allowed_checks/timeout），否则工具与沙箱语义会分叉。

---

## A2 阶段可用工具 ✅

**证据**：`app/tools.py` 8 件（`read_file`/`list_files`/`grep`/`write_file`/`patch`/`run`/`check`/`delegate`），只读+写操作分开授权。

**规范**：加工具 = 在 `app/tools.py` 注册 + 在 `scope=stage` 的授权表里显式列 + 冒烟断言"未授权时拒绝"。**不要**让工具自己读环境变量决定权限。

---

## A3 命令白名单 ✅

**证据**：`config/commands.yaml` + `app/commands.py` 的 `build(name, extra) -> (argv, timeout)`，`extra` 只能追加、不过 shell。

**规范**：新增命令必须给 `timeout` 与 `argv` 模板；禁止 `sh -c` 形式的命令（等于开 shell）。白名单之外一律拒，**不提供 `allow_all` 开关**。

---

## A4 出口验收（verify）✅

**证据**：模板键 `verify: {name, expect_exit}`；`worker._verify_stage()` 在全部门禁绿后跑，失败先给执行者**一次修复回合**（`stage.verify.retry`），再失败才 `escalate.emit("verify.failed")`。

**规范**：verify 命令必须**幂等且不贵**（读文件、跑一次脚本）；禁止把"调外部 API 花钱"的命令放进 verify。

---

## A5 升级链 L0–L3 ✅

**证据**：`config/escalation.yaml` + `app/escalate.py`（`ACTIONS = ("retry","rework","replan","grant","ask_human")`，`UPGRADE_AFTER=2`）；修复回合计入 `attempts`（`db.record_attempt`，`layer` 写 NULL 而不是 0）。

**规范**：加一档 = 加 YAML 条目 + 在 `escalate` 里实现动作 + 断言"动作是枚举之一"。**任何让模型自选动作的改动都算破坏第 1 条约束**（A7 的边界就在这）。

---

## A6 规划者 ✅

**证据**：`app/planner.py` + `app/plan.py`（`MIN_SUBTASK_USD`、`MAX_SUBTASKS`、`validate()` 校验"阶段 ⊆ 模板且按序、Σ 预算 ≤ 任务预算"）+ `app/dispatch.py`。

**规范**：规划者的输出必须过 `validate()`；**它只能选子集/拆子任务/分预算/排序，不能新增阶段节点**（§9 白名单）。加字段要同时改 `validate()`。

---

## A7 调度 agent（未做，且建议保持未做）

**为什么没做**：现有 `escalate`（规则化：连续失败 → 换档/重跑/重规划/找人）已经覆盖 90% 场景；让模型在运行中自决"重试还是换档"会与"验证在模型外"直接冲突——它可以在门禁没绿时宣称"再试一次会好"。

**若一定要做，唯一可接受的形状**
1. 只允许它从**枚举**里选动作（就是 `ACTIONS`），输入是结构化信号（`gate_history`、`cost`、`attempts`），输出必须带"依据引用"（哪条信号导致这个判断）。
2. 硬上限：同一任务最多触发 N 次（`max_iter` 已有），且**不能改预算**。
3. 每次决策落 `decisions(kind='route.agent')`，可回放。

**验收**：造一个"门禁永远红"的任务，调度 agent 选择 `ask_human` 而不是无限重试；`decisions` 里能看到它的依据。

---

## A8 并行执行 ✅

**证据**：`WORKER_THREADS`（4C8G 定值 4）、`SANDBOX_CONCURRENCY`（`threading.Semaphore`）、`tasks.worker_id`。

**规范**：并发的上限是**两个**闸（线程池 + 沙箱信号量），改一个必须同时看另一个；新增存储/外部依赖时先估算连接数（8 并发时 `pg_stat_activity` 到过 18）。

---

## A9 交接契约 ✅

**证据**：`app/notes.py` 写 `notes/handoff-<stage>.md`、`contract.md`、`memory.md`；`StageIO.handoffs` 注入上游页（上限 8000 字符、单页 3000）。

**规范**：加"交给下游的东西"必须走 `notes/`，不要塞进 prompt 字符串；超长截断要在页面上可见（现在有"被截断"提示）。

---

## A10 块化 DIY 图（未做，见可行性文档）

**状态**：评估完成（`docs/block-composition-feasibility.md`），路线 P0–P4 已定，**未开工**。

**开工顺序（照抄即可）**
1. P0：`app/templates.py` 加载时把 `stages` 列表展开成内部 `edges`；`app/worker.py` 的 `for stage in stages` 换成拓扑排序 + 就绪队列。**行为零变化**是验收线：11 个模板冒烟全绿、`events` 里阶段开始顺序与改造前逐条一致。
2. P1：`app/plan.py` 加 `validate_graph(edges, stages)`（六条校验）+ `POST /v1/plans/validate`（纯函数）。
3. P2：模板 v2 支持显式 `edges`（无 edges = 顺序）。
4. P3：图编辑器 UI（节点来自 `registry`，端口来自 `contract`）。

**禁止**：运行期加载第三方节点、块内子图、审批挂边上、图级循环（理由见可行性文档 §6）。

---

## A11 多 agent 协商 🟡

**现状**：有 `review` 键（阶段可指定 reviewer 档位，通常是 `judge`）与 `judge` 档位，但**没有对等协商协议**（两个 agent 多轮互评直到收敛）。

**缺的三件**
1. **轮次上限**：协商必须有 `max_rounds`（建议 3），否则两个模型可以永远"再改一版"。
2. **收敛判据**：不能靠"reviewer 说可以"，要靠**机器判据**（评审输出必须命中预设的检查项，如"发现 ≥1 个具体问题且每条带文件:行号"）。
3. **仲裁**：第三轮不收敛 → `ask_human`（复用 A5 的 `ask_human`），不要自动取最后一个版本。

**验收**：同一份产物跑两轮 review，第二轮必须给出与第一轮**不同的**问题列表或明确"无新增问题"；`decisions` 里 `review.round=1|2|3` 可回放。

**坑**：两个 agent 用同档位会互相吹捧（`judge` 档存在的理由就是"要稳定、不要聪明"），协商双方**不要都用 planning 档**。

---

## A12 长期记忆 🟡

**现状**：`memory.md` 是**任务级**（每次任务重写）；跨任务的偏好（"我不喜欢 pytest，用 unittest"）没有落点。

**缺的两层**
1. **偏好层**：一份 `notes/preferences.md`，人工维护、每阶段注入（上限 1000 字符），任务结束不覆盖。
2. **事实层**：从 `notes/handoff-*.md` 里抽取"稳定事实"（环境、路径、账号类型），需人工确认才入库。

**验收**：改一次 `preferences.md` → 下一个任务的 prompt 里出现该偏好；任务结束不改动它。

**坑**：不要让模型自动写"长期记忆"——那会把一次错误的推断固化成所有任务的先验。

---

# 附录：执行规范（P0–P4 具体怎么动）

## 通用

- 一次提交一件事；改完跑：`docker compose exec -T app python tests/test_smoke.py`。
- 改 `/v1` 必同步 `docs/v1-endpoints.json`（冒烟双向比对）。
- 改执行顺序相关的代码，必须先跑一个真任务取证（不是只看冒烟）：`events` 里 `stage.start` 顺序、`runs` 行数、`tasks.spent_usd` 三项对齐才算"行为不变"。
- 回滚：P0/P1/P2 都是代码级改动，`git revert` 即可；**不要**在这一阶段做表结构迁移。

## P0：顺序 → 内部边

改：
- `app/templates.py`：加载后计算 `edges: [(i, i+1)]`，存进内存对象（不写回 YAML）。
- `app/worker.py`：`for stage in stages` → `ready = edges 里入度为 0 的节点`，循环取出、执行、删边。
- 新增冒烟断言：`edges` 展开后与 `stages` 等长 - 1，首尾一致。

验收：11 个模板冒烟全绿；跑一个 `default` 模板的真任务，`events` 顺序与改造前逐条一致（导出两份 `stage.start` 列表比 diff）。

## P1：校验器 + 接口

改：
- `app/plan.py` 加 `validate_graph(stages, edges) -> {ok, errors[], warnings[]}`（六条：无环/可达/端口匹配/审批完备/预算可分配/沙箱可满足）。
- `app/api_v1.py` 加 `POST /v1/plans/validate`（纯函数，不落库、不执行）。
- `docs/v1-endpoints.json` 加一行。

验收：六类非法图各一条单测；接口对合法图返回 `{ok: true, warnings: []}`。

## P2：模板 v2

改：
- `app/templates.py`：`edges` 可选；缺省 = 顺序。
- 校验：加载时若同时有 `edges` 与"顺序假设"的冲突（如 `edges` 跳过了 `design` 却说 `dev` 需要它），按端口校验报错。

验收：一张"design 与 prototype 并行"的图跑通，两个阶段 `worker_id` 不同，账本不串（`runs` 各一行）。

## P3：图编辑器 UI

改：
- 新增 `web/graph.html` + `web/graph.js`：左侧节点面板读 `GET /v1/registry`（如无此端点，先加，只读）；右侧属性面板读 `STAGE_KEYS` 的 schema；连线只允许连端口类型匹配的插槽。
- 保存前先调 `/v1/plans/validate`，`ok` 才允许保存。

验收：390px 下能"选 3 块、连 2 边、保存、运行"；非法连线在 UI 层就被拒绝（不依赖服务端兜底）。

# 一句话给下一位

> A1–A6、A8–A9 已经能跑，A10 是唯一"从零到一"的大件，A7/A11/A12 是"想清楚边界再做"的三件。
> 动任何一条之前先读 `docs/block-composition-feasibility.md` §3 的三条不可破约束——那三条就是这台机器不出事故的原因。
