# agent 化的迁移说明（给运维 / bot / 前端 plugin）

> 面向 P2–P4 这次升级。**先说结论：对外行为不变，新能力默认关闭。**
> 现有任务照旧跑 `run_stage`（单轮），页面、接口、账单口径都不动；打开开关才走新路，随时可退回。

## 0. 谁该读什么

| 读者 | 读哪几节 | 要带走的东西 |
| --- | --- | --- |
| 运维 / 我 | §1 §2 §5 §6 | 升级顺序、开关、回滚、验收命令 |
| bot（千夏 / example-owner） | §3（可直接当提示词贴） | 新能力的正确口吻、不能瞎说的边界 |
| 前端 / plugin（web/*.js） | §4 | 接口不变、新增字段怎么展示、降级兼容 |
| 规划者实现 | §5.3 | 子任务与预算的硬约束 |

## 1. 一句话变更

- **新增**：任务可被「规划者」拆成子任务（父子/依赖），阶段可指定 `agent: llm | dsh | planner`，阶段内可用 `write_file / patch / run / check / finish / delegate`。
- **不变**：`/api/*` 的形状、页面路由、`tasks.status` 状态机、门禁与审批、账单与预算口径、bot 的话术常量。
- **默认**：所有新能力**关着**——模板不写 `agent:` 就走原路；不建子任务就还是单任务。

## 2. 运维：迁移步骤（可回滚）

1. **数据库**：`db/migrations/006_task_dag.sql`（新增 `tasks.parent_id`、`depends_on`、`plan JSONB`、`stage_scope TEXT[]`），app 启动时 `app/migrate.py` 自动执行；`/health` 的 `schema` 应显示 `6/6`。
2. **compose**：新增 `dsh-runner` 服务（node:22-alpine，`npm i -g @deepseek-ai/dsh`，挂 `./workspaces`，独立 `DSH_HOME=/root/.dsh-pipeline`）；不启用 DSH 时可不加，`agent: dsh` 会直接报「dsh-runner 未就绪」。
3. **运行时开关**（配置页可改，不用重启）：`AGENT_DSH_ENABLED`（默认 0）、`PLANNER_ENABLED`（默认 0）、`SUBAGENT_ENABLED`（默认 1，只影响 `delegate` 工具）。
4. **回滚**：把模板里的 `agent:` 去掉即可回到单轮；`PLANNER_ENABLED=0` 后已拆的子任务仍能跑完（父任务只做汇总）。
5. **验收**（见 §5）。

## 3. 给 bot 的告知（可直接进提示词）

> 从这次升级起，系统多了一条「按阶段分工」的路子：
>
> - 一个任务可能被拆成**子任务**（`parent_id`），每个子任务跑自己的阶段；也可能只有一条主任务。
> - 阶段里 agent 可以**自己写文件、跑命令、跑检查**，这些动作记在 `events.kind = 'stage.tool'` 里。
> - 任务页会有「计划」块，显示规划者选定的阶段与预算；子任务在任务列表里带「子」标记。
>
> **你可以说的**：
> - 「这个任务被规划者拆成了 3 个子任务，第 2 个还在跑」——前提是你在任务详情里看到了 `plan` / 子任务列表。
> - 「这一阶段实际跑了 `pytest`，退出码 0」——前提是 `events` 里有对应的 `stage.tool`。
> - 「规划者把实验预算定在 $0.05」——前提是 `plan.budget` 里有这个数。
>
> **你不能说的**（说了就是编）：
> - 不要说「agent 自己检查通过了」——**通过与否永远由门禁裁定**，你只能说「门禁 Q9 判了 pass/fail」。
> - 不要把 CV 或历史读数换算成「榜分预期」。
> - 不要在没看到 `stage.tool` 时说「跑过测试/跑过实验」。
> - 不要自己决定加预算、跳阶段、取消任务；这些要么是人的决定（`decisions` 有记录），要么根本没有发生。
>
> **用户问「这个任务为什么卡住/花了多少」**：查 `/api/task/<id>` 与 `/api/task/<id>/events`，按字段回答；查不到就说「账本里没有这条」。
>
> **失败时的口径不变**：先回一句（用现成的失败话术），再后台补一次；不要因为叙事好看而重试。

## 4. 给前端 / plugin 的告知

- **接口不变**：`/api/tasks`、`/api/task/{id}`、`/api/task/{id}/events`、`/api/run/{id}/human` 的既有字段一个不改；只**新增**可选字段：
  - `task.parent_id`、`task.depends_on[]`、`task.plan`（`{"stages": [...], "budget": {...}, "rationale": "..."}`）；
  - 事件里新增 `kind` 取值：`planner.plan`、`planner.subtask`、`stage.tool`、`stage.selfcheck`。
- **展示建议（都可选）**：
  - 任务页阶段区上方加「计划」块：阶段子集 + 预算；没有 `plan` 就整块不渲染；
  - 时间线对 `stage.tool` 显示成一行 `run: pytest（exit 0, 12s）`，对 `planner.plan` 显示成 `阶段：goal → dev（预算 $0.05）`；
  - 任务列表对 `parent_id != null` 的行加一个「子」标。
- **降级兼容**：所有新增字段按「缺省即无」处理，不要 `undefined` 报错；`plan` 为空对象与 `null` 等价。
- **不要做的事**：前端不要自己判断「过没过门禁」或「超没超预算」——一律显示后端算出来的值。

## 5. 验收（迁移完成后跑一遍）

1. `docker compose exec -T app python tests/test_smoke.py` → `PASS`（本机基线 1408，之后随功能增长）。
2. `/health` → `schema 6/6`，`degraded` 里不应出现 `schema`。
3. 老任务回归：任取一个历史任务点「重跑」，页面与 `/api/task/{id}` 字段和升级前一致。
4. 新路单开：模板加 `agent: dsh` 跑一个 hello 任务，`events` 里有 `stage.tool`，任务能走到 `done`。
5. 双路一致：同一简报分别用 `agent: llm` 与 `agent: dsh` 各跑一次，`/api/task/{id}` 与页面截图**结构一致**，差异只允许出现在耗时与成本。

## 6. 回滚

| 想退掉什么 | 怎么做 |
| --- | --- |
| DSH 执行器 | 模板去掉 `agent: dsh`；`AGENT_DSH_ENABLED=0` |
| 规划者 / 子任务 | `PLANNER_ENABLED=0`；不动已有子任务，父任务照常汇总 |
| 子代理评审 | `SUBAGENT_ENABLED=0` 或模板去掉 `delegate` |
| 数据库 | 006 是纯加列，回滚只需忽略这些列（不删数据） |
