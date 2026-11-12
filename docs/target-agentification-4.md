# agent 化 v4：三层角色 + DSH 执行器 + 规划者，并入 P1–P4

> 2026-11-06。本文把两件事合到一起：① `docs/dsh-integration.md` 的 DSH 接入；② 任务级规划者（读任务、选阶段、拆子任务、审阅、提交）。
> 前置：`docs/target-agentification-3.md`（P1–P5 与七个拍板项）。

## 0. 三层角色（先把「谁在下决定」说清）

| 层 | 角色 | 在哪跑 | 能做什么 | 不能做什么 |
| --- | --- | --- | --- | --- |
| L1 | **规划者 planner** | DSH sidecar，profile `planner` | 读简报/契约/memory；从模板允许的阶段里**选子集、排顺序、配预算**；把工作拆成子任务；调 `ask_human`；写 `notes/plan.json` | 不能新增阶段节点、不能改模板/门禁、不能跑阶段代码、不能宣布任务完成 |
| L2 | **阶段执行者** | 三选一：`llm`（单轮）/ `agent`（自研循环）/ `dsh`（DSH 会话） | 读、写、跑白名单命令、只读自查、调子代理 | 不能过门禁（只有 worker 的 `gates.run` 能）、不能改自己的预算/轮次 |
| L3 | **子代理** | 同 L2 进程内（`delegate`）或 DSH 的子代理 | 评审/探针，只回结构化结论 | 没有写权限（默认只读） |

一句话：**L1 决定「做哪些、各花多少」，L2 干活，L3 挑错；门禁与验收永远在 L1–L3 外面（worker）。**

## 1. 规划者的边界（关键约束，来自规格）

模板的图是冻结的（`docs/requirements-v1.0.md` §9 白名单：不能加阶段节点、不能加载代码、不能引入新角色）。所以规划者的权力只有四种：

1. **选子集**：模板 `default` 有 6 个阶段，规划者可以决定跳过 `prototype`（例如需求明确的小改动）；
2. **拆子任务**：把契约拆成 2–N 个子任务（每个子任务绑定同一模板的**一段连续阶段**），建设 `parent_id` / `depends_on`；
3. **配预算**：在任务总预算内给每个子任务/阶段分额度（`plan.budget`），worker 按额度闸；
4. **排顺序**：声明依赖（B 依赖 A），派发器只在依赖 `done` 后才取。

「新增阶段」不在此列——要新阶段得先改规格与模板图，那是人的事。

## 2. 工具注册表怎么改

现在 `app/tools.py` 是一个平面 `TOOLS` 字典（8 件，全是阶段工具）。改成**按作用域分**，但仍是同一张表（少一处真相）：

```python
# app/tools.py
TOOLS = {
  "read_file":   {"scope": "stage",   "needs_ctx": False, ...},
  ...
  "create_subtask": {"scope": "planner", "needs_ctx": True, ...},
}
def names(scope="stage") -> tuple[str, ...]: ...
```

新增 `app/planner.py`（规划者的工具实现 + 一次规划会话）：

| 工具 | 作用 | 实现要点 |
| --- | --- | --- |
| `read_brief` | 读任务简报 + 契约 | 只读 `tasks.brief` / `notes/contract.md` |
| `read_memory` | 读任务级 memory | 只读 `notes/memory.md` |
| `list_templates` | 列模板与阶段 | 读 `templates/*.yaml`，只回 id/阶段/门禁名 |
| `create_subtask(title, brief, stages, budget)` | 建子任务 | 只允许 `stages` ⊆ 模板阶段且连续；`budget` 不超过父任务剩余额度；写 `tasks`（`parent_id`） |
| `set_plan(plan)` | 落规划结果 | 写 `tasks.plan`（JSONB）+ `notes/plan.json`，一条 `decisions` 记录 |
| `ask_human(question)` | 卡住时问人 | 复用审批通道（`need_human`），不新增表 |
| `finish_plan(note)` | 结束规划 | 交代「为什么这么拆、哪一步最可能失败」 |

**规划者没有**：shell、写任意文件、改模板、改预算上限、跑门禁。

## 3. 预算分配

- 任务总预算 `tasks.budget_usd`（现在就有）→ 规划者 `set_plan` 时给出分配，存 `tasks.plan.budget = {"stage": {...}, "subtask": {...}}`；
- worker 每阶段开工前读 `plan.budget[stage]`（缺省回落到档位默认：`$0.02` / dev `$0.05` / kaggle experiment `$0.08`）；
- **规划会话自身**额度：任务预算的 5%，上限 `$0.02`；超了直接停并 `ask_human`（防止规划烧掉干活的钱）；
- 分配不合法（和 > 总预算、某项 < `$0.005`）在 `set_plan` 当场拒并回错误文本，让它自己改。

## 4. 数据模型（迁移 `006_task_dag.sql`）

```sql
ALTER TABLE tasks ADD COLUMN parent_id BIGINT NULL;
ALTER TABLE tasks ADD COLUMN depends_on BIGINT[] NULL;
ALTER TABLE tasks ADD COLUMN plan JSONB NULL;
ALTER TABLE tasks ADD COLUMN stage_scope TEXT[] NULL;  -- 子任务只跑这一段阶段
CREATE INDEX ON tasks (parent_id);
```

父任务收口：全部子任务 `done` → 父任务 `done`；任一子任务 `failed` → 父任务 `failed` 并写明是哪一个（`tasks.note`）。

## 5. 合并后的 P1–P4

| 期 | 目标 | 包含 | 代码量 | 判据 |
| --- | --- | --- | --- | --- |
| **P1 真跑** | 证明工具真在干活 | 不加功能；跑 3 个历史任务，查 `stage.tool` | 0 | 每任务 ≥3 条 `stage.tool`，`read→write→run→check` 出现；成本 ≤1.5× |
| **P2 DSH 执行器 + finish** | 让「阶段」可以是 agent（DSH）而不是一次性作文 | `STAGE_KEYS.agent`、`run_stage_dsh`、`sidecar/dsh-runner`、`app/mcp_gate_server.py`（run_command/check_gate/read/write）、`finish` 工具、门禁失败先修一轮 | ~470 行 + 1 个服务 | dev 阶段跑一个历史任务：`stage.tool` 里有 `executor=dsh`；门禁结论与旧路一致；成本 ≤1.5×；`finish` 能提前收尾省轮次 |
| **P3 交接契约** | 下游拿得到上一步的结论而不是被剪断的正文 | `StageIO.handoffs`（先改规格）、`notes/handoff-<stage>.md`、`notes/contract.md`、`notes/memory.md` | ~180 行 | 撤掉 12000 字符剪枝后下游门禁通过率不降；同一任务不重复踩同一个坑 |
| **P4 规划者 + 拆分派发** | 讨论→契约→拆分→派发全在本项目内 | `app/planner.py`（7 件工具）、`006_task_dag.sql`、`app/dispatch.py`、`tasks.plan` 预算闸、面板显示父子/依赖 | ~400 行 | 一个契约拆 2–3 子任务；依赖就绪才派发；父任务收口正确；规划花费 ≤5% 任务预算 |

P5（模板 DIY 面）保持最后，可不到：先把「选子集/拆任务/配预算」跑稳，再谈让面板编辑模板。

## 6. 新增的三个拍板项

| # | 问题 | 建议 |
| --- | --- | --- |
| 8 | 规划者能不能跳过阶段 | **能跳可选阶段，不能跳门禁**（`goal`/门禁挂的阶段不可跳；`prototype` 可跳） |
| 9 | 规划者能不能建超过 3 个子任务 | **默认上限 3**，要更多走 `ask_human` |
| 10 | 规划者用哪个模型 | `deepseek-reasoner`（与 `planning` 档位一致），单次规划上限 `$0.02` |

## 7. 风险与对策

- **规划者胡说**：它的输出只是 `plan.json`，worker 校验「阶段 ⊆ 模板」「预算 ≤ 总预算」才执行；不合法就退回让它改，改两次仍不合法 → `need_human`；
- **拆太碎**：子任务上限 3 + 每个子任务至少 1 个真阶段；
- **DSH 越过沙箱**：sidecar 里关原生 shell，只留 MCP 三件受控工具（见 `docs/dsh-integration.md` §2）；
- **成本翻倍**：P2/P4 各设「成本 ≤1.5× 旧路」的判据，超了就回退 `agent: llm`。

## 8. P1 实测结果（2026-11-06，本机栈）

三个任务（自建，简报对齐历史任务），`default` 模板，dev 阶段开满七件工具：

| 任务 | 简报 | 旧路成本 | 新路成本 | 倍数 | `stage.tool` | 结局 |
| --- | --- | --- | --- | --- | --- | --- |
| #456 | hello（对齐 #60） | $0.0213 | **$0.0282** | 1.32× | 35 | done |
| #457 | hello + README（对齐 #65） | $0.0261 | **$0.0530** | 2.03× | 73 | **cancelled**（dev 被 Q9 驳回 6 次） |
| #458 | strkit + pytest（等价规模） | — | $0.0351 | — | 37 | done |

工具序列（#456，真实事件顺序）：`list_files ×4 → write_file ×2 → run ×3 → check → patch → read_file → run ×3 → check ×2 → run ×2 → write_file`——**read→write→run→check→patch→再跑** 的闭环成立，不再是「一次性写作文」。

门禁分布：三个任务的 Q1–Q7 每轮全过（Q5 因无外部依赖 skip），差异全在 **Q9（文档/评审）**：#456、#458 各被驳回 2 次后通过；#457 被驳回 6 次仍未收敛，最后止损取消。

### 结论

1. **工具链确实在干活**（判据 1 成立）：三条任务都有 ≥3 条工具事件，且都出现 read→write→run→check；
2. **成本判据只有 2/3 成立**：合格样本 1.32×、1.35×，失败样本 2.03×；
3. **最高频失败原因不是写不好代码，是文档里写没跑过的数**——Q9 驳回原话两次都是「§0 声称 15 字节，实际 14 字节」「把没跑过的 pytest 当既定前提」。工具给了它跑的能力，但它仍会照着模板编数字。

### 对 P2 的两条修正（已并入计划）

- 提示词加硬约束：文档里出现的每个数字/退出码必须来自 `run`/`check` 的真实输出，写之前先跑；
- Q9 的检查清单加一条：凡「声称跑过」必须能在同阶段 `stage.tool` 里找到对应命令。

## 9. P3 落地结果（2026-11-09，VPS 203.0.113.10）

**改动**（`34949a1` + `fa72152`）：

| 件 | 位置 | 说明 |
| --- | --- | --- |
| 规格先行 | `docs/requirements-v1.0.md` 的 `StageIO` | 加 `handoffs: dict`；`app/contract.py` 同步——契约文件不再「悄悄改」 |
| 交接页 | `app/notes.py`（新） | `notes/handoff-<阶段>.md` / `contract.md` / `memory.md`；`read(limit=)` 截断时明说 |
| 谁来写 | `app/worker.py::_write_handoff` | 阶段通过后由 worker 从**已发生的事实**拼：产物清单、字节数、本阶段花费、第几次过、门禁自述 |
| 谁来读 | `app/agent.py::_user_message` | `io.handoffs` 拼成「上游交接页」段，整体 8000 字符、单页 3000 |
| 谁填 | `app/worker.py` 的 `StageIO(...)` 构造 | 每阶段开头 `notes.read_all(task_dir, ids[:position])` |

**验收（#633）**：

- `workspaces/task-633/notes/` 有 `contract.md`（4394 字节，goal 产物原文）与 `handoff-goal.md` / `handoff-design.md` / `handoff-prototype.md`；
- 交接页写的是真事实：`阶段名 / 第 1 次尝试通过 / 本阶段花费 $0.0012 / 产物 goal.md（document，2164 字符）`；
- `dev` 阶段开跑时三页都在，`StageIO.handoffs` 有内容，说明「下游拿上游结论」这条通了（冒烟 `PASS 1474`）。

**顺手修掉的真 bug**：`sandbox.prepare()` 只放宽顶层目录，而 `src/`、`tests/` 是沙箱（uid 10001）建的子目录——下一轮 app 往里写就 `EACCES`，#633 因此连续三轮失败。改成 `_open_up()` 递归 4 层；`_materialise` 遇 `PermissionError` 先放宽父目录再写一次。

**没解决**：`dev` 仍会循环（#633 跑到 12 次 dsh 调用、$0.61 被我急停），根因是 Q4/Q9 反复不过 + 每轮重写。P4 的预算闸（父预算 = 子预算之和）要一并管住。

## 10. dev 循环按住（2026-11-09，`c74bb57`）

#633 已经把问题摊开了：阶段闸 0.30、止损 3 次，两个都太松——一次 dsh 尝试 $0.01–0.05，`max_iter: 8` 意味着「跑八轮才知道不对」。

| 闸 | 原来 | 现在 | 写在哪儿 |
| --- | --- | --- | --- |
| 阶段预算 `stage_cap` | 0.30 | **0.08** | `app/worker.py:369` 的默认值；模板可覆盖 `loop: {max_cost_usd: …}` |
| 同一门禁同一原因 | 连 3 次停 | **连 2 次停** | `app/worker.py:570`（`same_gate_repeat >= 2`） |
| 显式配置 | 无 | `default.yaml` dev 0.08、`kaggle.yaml` experiment 0.20 | 模板里写死，冒烟钉住（`tests/test_smoke.py` 的两条 check） |

`max_cost_usd` 现在是模板 `loop` 的合法键（`app/templates.py` 的 `LOOP_KEYS`），越界（0 或 >100 或非数字）在加载期就拒，不等跑到一半才发现。

**验收（#646，VPS，同一套 `agent: dsh` 模板）**：`done`，**$0.0235**，各阶段 `goal $0.0007 / design $0.0061 / prototype $0.0034 / dev $0.0086（12 次内部调用）/ eng $0.0022 / deliver $0.0026`——dev 这次没进循环，成本离 0.08 的闸还有 10 倍余量，闸不是靠触发才生效的「限速器」。冒烟本机 `PASS 1478`（VPS 卡在一条 bot 侧的既有断言，与本改动无关）。

## 11. P4 落地与首次真跑（2026-11-09，`eb99234` → `5b292eb`）

### 落地了什么

| 文件 | 作用 |
| --- | --- |
| `db/migrations/006_task_dag.sql` | `parent_id` / `depends_on` / `plan` / `stage_scope` 四列 + `tasks_parent_idx`、`tasks_depends_idx`（GIN） |
| `app/plan.py` | `validate()`：阶段必须 ∈ 模板且按模板序、≤3 块、单块 ≥ `$0.005`、**Σ 子预算 ≤ 预算 − 已花 − 规划费 − 已分配** |
| `app/tools.py` | 规划者 7 件工具（`scope: planner`）；`names(scope="stage")` 缺省只返回阶段工具，模板里写规划工具会被校验拒 |
| `app/planner.py` | 规划会话，预算上限 `min($0.02, 任务预算 × 5%)`，`ROUNDS=4` |
| `app/dispatch.py` | `should_plan()` / `is_parent()` / `settle()` |
| `app/worker.py` | `_plan_then_run()` 三出口；`run_task()` 支持 `stage_scope`；`finally` 里收口父任务 |

### 规划者什么时候会被叫到（这条最容易记错）

`should_plan()` 要求**四条同时成立**：

1. `PLANNER_ENABLED` 打开（`docker-compose.yml` 里显式接到 app 容器，缺省 `0`）；
2. `planner.allowed(task)`：`parent_id is None`、**`plan` 字段为空**、`budget_usd > 0`；
3. `planner.budget_for(task) > 0`；
4. 这个任务还没有子任务（`db.children(id)` 为空）。

第 2 条里的「`plan` 为空」是唯一的「试过了吗」记录。所以规划**失败也要落一份 plan**（`{"skipped": true, "note": …}`），否则 worker 每领到一个阶段就会重试一次规划——#648 实测每个阶段各试一次（`planner.fallback × 5`）。

### 两个必须记住的口径

- `is_parent()` 判的是 **`plan.subtasks` 非空**，不是「`plan` 非空」：`{"skipped": true}` 的任务仍然是普通任务，要自己跑阶段。
- 规划成功后**不推** bot 消息：`task_push.push()` 只认它自己的类别枚举，硬塞 `planner.plan` 会抛 `ValueError`，被 `run_once` 的兜底记成「任务跑挂了」——#649 的父任务就是这么被误标 `failed` 的。规划只落 `events` + `decisions`。

### 三次真跑的证据

| 任务 | 规划 | 结局 | 学到什么 |
| --- | --- | --- | --- |
| #648 | 每次都 `fallback`（提示词缺版本头） | `done` $0.0601 | 规划失败要落 `skipped`，否则每阶段重试一次 |
| #649 | 拆 3 块、分配 $0.30、$0.0047 | 父任务**被误标 failed** | 规划成功不能推 bot 未注册的类别 |
| #653 | 拆 3 块、父任务保持 `running`、子任务按依赖排队 | 手动取消 | ①子任务 `dev` 花 $0.1045（预算 $0.03）②止损停 `waiting_approval` 与自动批准形成循环 |

### 随后补的四刀

1. `stage_cap = min(模板闸, 任务剩余)`；剩余 < `MIN_ATTEMPT_USD`（$0.005）直接 `failed: need_human`，不再开一轮必然被网关拒的尝试。
2. 止损（阶段预算花穿、同一门禁同一原话连续 2 次）的出口从 `waiting_approval` 改成 **`failed`**：`_failed(..., terminal=True)`。等人按批准会被自动化脚本一按就再跑一轮，等于给了循环一个合法的继续。
3. **单块下限 $0.005 → $0.02**，并在 `prompts/planner.md` 里给出各阶段实测成本表（goal 0.001–0.002 / design 0.006–0.010 / dev 0.010–0.030 / eng、deliver 0.002–0.004），要求「预算 = 各阶段之和 × 1.5 倍余量」。#657 的教训：design 分到 $0.01，一次调用 $0.0108，子任务开局即超支。
4. **依赖失败传播**：`db.abandon_unreachable()` 顺着依赖链把「上游已 failed/cancelled」的 `queued` 子任务标 `cancelled`（最多 4 轮），`dispatch._propagate()` 在收口前调用它、并顺手收口这些任务的父任务。否则上游失败后下游永远排队、父任务永远停在 `running`（#656 实测）。

### 第四次真跑的证据（#656 家谱）

| 任务 | 结局 | 数字 | 说明 |
| --- | --- | --- | --- |
| #656 父 | `running`（手动取消） | $0.0023 | 依赖链卡住：`settle_parent` 只在「子任务全部有结论」时收口 |
| #657 design | `failed` | $0.0108 / 预算 $0.01 | **terminal 生效**：不再回 `waiting_approval`，没有被自动批准循环唤醒 |
| #658 dev | `queued` | — | 上游 657 failed 后永远等不到（第 4 刀要解决的形态） |
| #659 deliver | `queued` | — | 同上 |

修完第 4 刀后，同一形态应该表现为：657 `failed` → 658/659 自动 `cancelled` → 656 自动 `failed`，全程不需要人工取消。




## 12. erify：出口验收由退出码裁定（2026-11-10，6a75c8e →  6b6089）

模板阶段可写 erify: {name: <commands.yaml 里登记的命令>, expect_exit: 0}。门禁全绿之后、人工审批点之前，worker 用 sandbox.run() 跑这条命令：

- **exit == expect_exit**：记 stage.verify{ok: true} 事件，写 ccept + pprove_auto 两条 decisions，该阶段的 HG **自动放行**，任务继续；
- **不等**：阶段直接 ailed，理由里带命令原文、实际退出码、期望值、输出尾部 160 字（这条理由同时进 decisions.route.note，是升级链的证据包雏形）。

模型没有任何「我验收过了」的通道——只有退出码。

真跑证据（VPS，	emplates/verifyprobe.yaml / erifyprobe-bad.yaml，命令 ping-check 检查 
otes/ping.md 存在且非空）：

| 任务 | 模板 | 子任务结果 | stage.verify | 决策 | 人工 |
| --- | --- | --- | --- | --- | --- |
| #671→#672 | verifyprobe | done / .0001 | ok: true，exit 0，0.17s | ccept + pprove_auto | **没有出现 waiting_approval** |
| #673→#674 | verifyprobe-bad | failed / .0002 | ok: false，exit 0 vs 期望 7 | 
oute.note = 「验收没过：<命令> 退出码 0（期望 7）」 | 无需人工 |

两件事一并被证伪/证实：**规划者会给探针模板也建一层父任务**（#671 只是壳，真跑在 #672，父任务 .0014 收口）；**验收失败不会卡在审批点等人**。

## 13. 验收失败的修复回合与信号闭环（2026-11-11）

过去验收不过只有两条路：判失败，或者等升级链重跑同一份产物——重跑时模型拿不到
「为什么没过」，于是经常原样重写一遍（#661 那种）。这一节记的是补上的第三条路：

**先回给执行者一次，再交给系统。**

- `app/worker.py`：验收失败且「还没修过 / 还有轮次 / 本阶段还有钱」时，记
  `stage.verify.retry`，把 `_verify_feedback(detail)` 拼进下一轮 `feedback`：
  命令、退出码、期望值、输出尾部 1200 字。只给一次——第二次还不过就走
  `_verify_failed()`（写 `verify.failed` 信号 + 按 `gate` 失败收尾）。
- 验收逻辑同时覆盖「有门禁」与「`gates: []`」两条路径。后者原来在循环里直接
  `break`，把验收静默跳过（#793 的 `stage.pass → human.waiting` 就是证据）。
- `app/db.py::open_signals` 只取 `task_id IS NOT NULL`：冒烟与探针会留下没有
  任务号的 `verify.failed`，L0 对着空任务号 `requeue` 没有意义（实测一次冒烟留七条）。

**真跑证据（VPS，#1035 父 / #1036 子，`templates/verifyprobe-bad2.yaml`）**

| 事件 | 内容 |
| --- | --- |
| `stage.verify` #6035 | `ok:false`，`ping-check` 退出码 0、期望 7 |
| `stage.verify.retry` #6036 | 带着命令与退出码重跑第 2 次 |
| `llm.call` #6037 | 第二次尝试，$0.0002 |
| `stage.verify` #6038 | 仍然 `ok:false` |
| `stage.gate` #6039 / `error` #6040 | 阶段 `failed`，理由带命令与退出码 |
| `signals` #92 | `verify.failed`（task 1036） |
| `escalate.sweep()` | `升级 L0：verify.failed → retry（applied=True）`，#1036 回到 `running` |

**一条必须记住的约束**：`loop.max_iter: 1` 的模板（`verifyprobe-bad`）没有修复
回合——条件里就有「还有轮次」。所以「验收修复」只对允许重试的阶段生效，探针要
验这条路径必须给 `max_iter ≥ 2`（`verifyprobe-bad2.yaml` 就是为此新增的）。

**冒烟**：`PASS 1606 checks`（本机栈，含 `_verify_feedback` 的内容断言）。

### 13.1 修复回合计入 attempts（2026-11-11，`8efac73`）

第一版有个漏洞：修复回合是「已经花过钱的一次尝试」，但 `escalate` 只看
`signals` 里 `handled_at IS NOT NULL` 的行——修复回合不写信号，于是
`signal_attempts()` 少算一次，同一阶段的失败要多跑一整轮才升到 L3。

补法：`app/db.py::record_attempt(kind, *, task_id, stage, note)` 直接写一行
**已完成**的 `signals`（`layer IS NULL`、`action='attempt'`、`handled_at=now()`）：
它不进未处理队列（扫描不会对它动作），只把计数加一。`app/worker.py` 的两条
修复分支（有门禁 / `gates: []`）在重跑前各调一次。

**真跑对照（#1038，`verifyprobe-bad2`）**

| 步 | `signals` 行 | 结果 |
| --- | --- | --- |
| 第一轮验收失败 + 修复回合 | #96 `action=attempt`（已处理）、#97 `verify.failed`（待处理） | `sweep` → **L0 retry**（attempts=2 里 1 条是修复回合） |
| 放回队列后第二轮失败 + 修复回合 | #102 `action=attempt`、#103 `verify.failed` | `sweep` → **L3 ask_human**（`signal_attempts=4`） |

也就是说：**一次 L0 重试之后就承认「这不是手误」**，比原来的「两次 L0 再升」少烧一整轮
（本例每轮 ~$0.0005，真实任务这个数字是 $0.02–0.30）。

冒烟：`PASS 1607 checks`（新增一条：`record_attempt` 之后 `signal_attempts` 恰好 +1，
测试自己把那一行删掉，不留垃圾）。

**为什么 `layer` 是 NULL 而不是 0**：`layer` 的语义是「这次由哪一层处理」。
修复回合没有走到任何一层（没 emit、没动作），写 0 会被读成「L0 处理过」，和真正
的 L0 重试混在一起；写 NULL 在 `select ... where layer is null` 里自解释，
`where layer = 0` 也再不会误伤它。

## 14. P5.4 验收：主力 provider 坏掉仍跑完（2026-11-12）

判据是「主 provider 坏掉仍跑完」，做法不是读配置，而是**真把 planning 指向一个死地址**：

```yaml
# .stage/litellm-bad.yaml（由 config/litellm.yaml 派生，只改这一处）
- model_name: planning
  litellm_params:
    model: deepseek/deepseek-reasoner
    api_base: http://127.0.0.1:9      # 必然连不上
    api_key: os.environ/DEEPSEEK_API_KEY
```

用同一个网关镜像起一个临时实例（`--config /app/mount/bad.yaml`，端口 4999），然后打 `model=planning`：

| 网关 | 请求 | 返回 |
| --- | --- | --- |
| 正常（4000） | `model=planning` | `model=planning`，正文 PONG |
| 坏掉（4999） | `model=planning` | **`model=deepseek-flash`**，正文 PONG |

差别就是判据：坏掉的 planning 没有把请求打死，而是落到了 `config/litellm.yaml` 里声明的
下一档（`planning → code-strong`）；响应里的模型名暴露了这次是另一档在回答。

**探针脚本不进仓库**（它要临时把 key 打进容器），复现就是上面三步；`config/litellm.yaml`
与 `config/tiers.yaml` 的 fallback 两处必须同时改、同时看。

## 15. P5.5 验收：换做法（rework）真的换了一次（2026-11-12，`b30380e`）

`rework` 之前是**声明了但没接线**的动作：`ACTIONS` 里有，`_apply` 里没有分支。现在它落地为：

- `db.rework_stage(task_id, stage)`：把 `failed` 放回 `queued` 且**保留阶段**；
- `notes.write_rework(task_dir, stage, text)` + `escalate._rework_brief()`：把这次失败的事实
  （命令、退出码、期望值、输出尾巴）写一页 `notes/rework-<stage>.md`；
- `worker.run_stage` 在每轮开始前读它、读后立即删（只对紧接着的这一轮有效）；
- 升级链 L0 的动作从 `retry` 换成 `rework`：第一次失败不是「原样再试」，而是「带着证据再试」。

验收探针 `templates/verifyprobe-rework2.yaml` + 命令 `two-strikes`（第一次必失败、第二次通过，
靠 `notes/.two-strikes` 标记）。真跑 **#1054 父 / #1055 子**：

| 事件 | 内容 |
| --- | --- |
| `#6216 stage.start` | goal 第一次 |
| `#6219 stage.verify` | `ok:false`，`exit_code:1`，tail `first attempt: fail on purpose` |
| `signals #110` | `verify.failed` → `L0` → `action=rework` → `applied=t`，note「阶段 goal 带证据再跑一次」 |
| `#6240 stage.start` | goal 第二次（任务被放回队列，同一阶段） |
| `#6243 stage.verify` | `ok:true`，tail `second attempt: ok` |
| `#6244 stage.pass` | 阶段通过，任务 `done`，花费 $0.0004 |

`notes/` 里只剩 `.two-strikes`、`contract.md`、`handoff-goal.md`、`ping.md`——`rework-goal.md`
被读完删掉，不会背到下一轮正常重跑。

对照 `verifyprobe-rework.yaml`（`max_iter: 2`）：验收失败先走**阶段内修复回合**（`stage.verify.retry`），
不进升级链；这说明两条路是**分工**而不是重复——能在一轮内自己修的，不惊动升级链。
