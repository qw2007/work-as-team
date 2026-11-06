# 把 DSH 接进 pipeline：落点清单

> 目标：让「阶段」的执行者可以是 DSH（它自带工具循环、技能、子代理、上下文压缩），
> pipeline 只保留契约、沙箱矩阵、门禁裁定、记账与人工审批点。

## 0. 先分清两件事

- **不是**把 LiteLLM 换成 DSH。DSH 不是模型网关，它自己也要一个模型（`deepseek-reasoner`）。
- **是**把「阶段执行器」多开一条路：`run_stage`（单轮）/ `run_stage_agent`（自研工具循环）之外，加 `run_stage_dsh`（DSH 会话）。

这样回退成本 = 模板里删一行 `agent: dsh`。

## 1. 五个落点（按改动顺序）

| # | 文件 / 组件 | 改什么 |
| --- | --- | --- |
| 1 | `app/templates.py:54` `STAGE_KEYS` | 加 `"agent"`，取值 `llm`（默认）/ `dsh`；非法值在加载期就拒（与 `tools`/`checks` 同一套校验风格） |
| 2 | `app/agent.py`（`run_stage_agent` 之后，:472 起） | 新增 `run_stage_dsh(io, prompt_rel, *, root, mounts, task_dir, timeout_s=1200, max_tokens=None) -> tuple[StageResult, list[Call]]`：把简报写成临时文件放进任务目录，起 sidecar，解析返回，折成 `StageResult`（`cost_usd` 用 DSH 的 usage，`loops` 用轮次，`note` 记未决问题） |
| 3 | `app/worker.py:430/442` | 分支加第三条：`elif stage.get("agent") == "dsh": result, calls = agent.run_stage_dsh(...)`；其后的门禁（`:488 gates.run`）、急停、记账、审批点**一行不动** |
| 4 | `sidecar/dsh-runner/server.mjs`（新，我们自己的，**不动 `brain/`**） | `POST /run`：`spawn('dsh', ['--profile','pipeline','--json','--cwd',taskDir, prompt])`，解析 NDJSON（做法照 `brain/server.mjs:147-181`），返回 `{final, toolCalls, usage, exit}`；只监听 127.0.0.1，不识字也不识网 |
| 5 | `docker-compose.yml`（新服务 `dsh-runner`） | `node:22-alpine` + `npm i -g @deepseek-ai/dsh`，挂 `./workspaces:/root/work-as-team/workspaces`、独立 `DSH_HOME=/root/.dsh-pipeline`（**不要和 bot 的 headless profile 共用**），`network_mode: host` 或只加入内网 |

## 2. 隔离怎么不被 DSH 破掉

DSH 自带 shell/写文件工具，直接跑会在 app 容器里为所欲为，绕过 `sandbox.matrix` 的挂载矩阵。所以：

- 在 `pipeline` profile 里**关掉 DSH 的原生 shell 与写文件工具**；
- 改为经 **MCP** 暴露三件受控工具（新文件 `app/mcp_gate_server.py`，stdio MCP）：
  - `run_command(name, extra)` → `commands.build` 白名单 + `sandbox.run(...)`（无网、超时、只读挂载策略全部沿用）；
  - `check_gate(id)` → `gates.run_one(...)`（只读，不算过门禁）；
  - `read_task_file(rel)` / `write_task_file(rel, text)` → `tools` 里那套边界（只写任务目录、先读后写）。
- profile 里把这三件挂上即可；DSH 的其它工具（plugin_manager、mcp_connector、bash）保持关闭。

这样「谁在执行」变了，「能碰什么」没变——挂载矩阵、白名单、门禁裁定仍在我们的进程里。

## 3. 记账与审计

- DSH 返回的 usage → `StageResult.cost_usd`；`worker` 现有的 `total_cost` 与预算闸不用改；
- 每次工具调用 emit 一条 `stage.tool`（payload 里加 `"executor":"dsh"`），面板与冒烟都按现有格式读；
- `stderr` 落 `workspaces/task-<id>/logs/dsh-<stage>.log`，超时直接 kill 并记 `fail`。

## 4. 三期推进（每期都能回退）

| 期 | 范围 | 改动 | 判据 |
| --- | --- | --- | --- |
| **P0** | 只接 `dev` 阶段（`templates/default.yaml` dev 加 `agent: dsh`） | 上面 1–5，约 350 行 + compose 服务 | 跑一个历史 dev 任务：`stage.tool` 出现且 `executor=dsh`，门禁判定与旧路一致，成本 ≤ 1.5× |
| **P1** | kaggle `experiment` + `prototype` | 只改模板 + sidecar 加 `network=none` 校验 | 实验阶段能读 `data/`、跑 `run-experiments`，读数落到实验报告 |
| **P2** | 讨论环节（intake L0）与逐阶段全量 | `app/intake.py` 的 `say()` 切到 DSH（可选）+ 全部阶段 | 讨论轮次可查工具账；全阶段跑通一个模板 |

## 5. 为什么不把 DSH 直接装进 app 镜像

- 镜像 +600 MB（node + dsh + 依赖），当前盘 40 GiB 已用 85%；
- 更关键：DSH 与 app 同容器时，它的 shell 工具就在**有挂载矩阵的那个容器里**，隔离失效；放 sidecar + MCP 才能把「能跑什么」留在我们的进程。
