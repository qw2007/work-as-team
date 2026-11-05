# 目标：讨论区（建任务前说清楚 / 监控里谈具体任务）

> 状态：**设计，未实现**。落库日期 2026-11-02。
> 与 `docs/target-agentification.md`（阶段 agent 化）、`docs/agentification-lessons.md`（bot 化踩过的坑）配套读。
> bot 侧不在这里实现，但它可以直接复用本文的 API。

## 0. 一句话

把「建任务」从填表改成**先聊清楚**，把「监控」从看数改成**能就某个任务追问**；
两处共用同一个讨论内核，只读、有闸门、每条结论必须带证据。

## 1. 为什么两处是同一个东西

| | L0 建任务前（intake） | L1 监控里谈任务（task-talk） |
| --- | --- | --- |
| 目的 | 把模糊想法变成可执行的任务 | 把一堆事件/门禁/花费讲明白 |
| 输入 | 用户的话 ＋ 模板目录/比赛口径/历史统计 | 用户的话 ＋ 某个任务的 events/runs/gate_runs/artifacts |
| 输出 | 结构化草稿（人点了才建任务） | 带证据的回答（数字必须引用行） |
| 共同点 | 只读工具、轮次与金额闸、每轮落账、不允许自己宣布成功 | 同左 |

所以只做**一个模块** `app/intake.py` ＋ 一张表 ＋ 两套提示词，而不是两套系统。

## 2. 现状与缺口（事实，带位置）

- 建任务：面板 `web/index.html` 的 `#newtask` 卡 → `POST /api/tasks`；模板来自 `GET /api/templates`。
- 任务观测：`/api/task/{id}` 已返回 stages / artifacts / submissions / timeline；
  `events / runs / gate_runs / decisions / spans` 都在库里（`app/db.py` 的 `TABLES`）。
- 缺口：
  1. 建任务没有「讨论」——用户得自己判断用哪个模板、要不要数据、预算多少；
  2. 监控页只有汇总与告警，**不能就某个任务提问**；
  3. 现有 bot 的聊天（`app/bot_chat.py`）是闲聊 + 命令，与任务账本没有事件级问答。

## 3. 数据模型：一张表 `discussions`

```sql
CREATE TABLE IF NOT EXISTS discussions (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('intake', 'task')),
    task_id       BIGINT REFERENCES tasks(id) ON DELETE CASCADE,  -- kind='task' 时必填
    tier          TEXT NOT NULL CHECK (tier IN ('code-cheap', 'planning')),
    created_by    TEXT NOT NULL,
    transcript    JSONB NOT NULL DEFAULT '[]'::jsonb,   -- [{role, text, ts, tier, cost_usd, tools}]
 -- 草稿字段（kind='intake' 才用；task 讨论留空）
    title         TEXT,
    brief         TEXT,
    template      TEXT,
    priority      INTEGER,
    budget_usd    NUMERIC(10, 4),
    acceptance    JSONB NOT NULL DEFAULT '[]'::jsonb,   -- 验收标准，每条一句话
    accepted_at   TIMESTAMPTZ,                          -- intake：人点了「建任务」的时间
    created_task_id BIGINT REFERENCES tasks(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS discussions_kind_idx ON discussions (kind, last_at DESC);
CREATE INDEX IF NOT EXISTS discussions_task_idx ON discussions (task_id, last_at DESC);
```

**迁移**：`db/migrations/00N_discussions.sql`（增量，不碰 001 的已应用版本）。
**唯一来源**：草稿字段只在 `discussions` 里；建出的任务把 `title/brief/template/budget` 复制进
`tasks`，此后**任务以 tasks 为准**，不做双向同步（否则就是模式 3「两条清单一定会漂」）。

## 4. API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/discussions` | 开一个讨论：`{kind, task_id?, tier, actor}`；返回 `{id, ...}` |
| `POST` | `/api/discussions/{id}/messages` | 发一句：`{text}`；返回 `{reply, draft?, complete?, questions[], events_used[]}` |
| `GET` | `/api/discussions/{id}` | 读全量 transcript 与草稿 |
| `GET` | `/api/task/{id}/discussions` | 某任务的讨论列表（监控页用） |
| `POST` | `/api/discussions/{id}/accept` | 仅 `kind='intake'`：把草稿建成任务，返回 `{task_id}`；必须带 `actor` |
| `GET` | `/api/intake/facts` | 只读事实源（见 §6），供前端展示「AI 依据」 |

**轮次上限**：同一 discussion 连续对话 ≤ **8 轮**（按用户消息计）；超了只允许 `accept` 或另开一个。
**金额闸**：单 discussion 累计 ≤ **$0.02**；到顶后拒绝新消息并在 UI 显示原因（不是静默）。

## 5. 档位：两选一，由用户选

- 允许值：`code-cheap`、`planning`（**只写档位名**，模型名只在 `config/litellm.yaml`）。
- 默认：`code-cheap`；UI 上是两个单选按钮，可在会话中途切换（切换写进 transcript，不重跑历史）。
- `tier` 存在 `discussions.tier`，每次调用按当前值走；不允许出现第三个值（`CHECK` 约束）。
- 成本差异实测预期：`code-cheap` 每轮 $0.0003–0.0006，`planning` $0.001–0.002。

## 6. 只读工具（T0，沿用 `app/tools.py` 的注册表形态）

**L0 用的（系统事实）**

| 工具 | 来源 | 返回 |
| --- | --- | --- |
| `list_templates` | 扫 `templates/*.yaml` | id / 用途 / 阶段数 / 是否需要数据 |
| `show_template(id)` | 同上 | 阶段链、每阶段的 `tier`/`gates`/`loop`、审批点、默认预算 |
| `list_competitions` | `config/competitions.yaml` | 比赛 id、指标、CV 切法、验收线、每日提交上限 |
| `recent_stats(days)` | `tasks/runs/gate_runs` 聚合 | 按模板：任务数 / done 率 / 均费 / 最常失败的门禁 |

**L1 用的（某个任务的事实，全部按 `task_id` 限定）**

| 工具 | 来源 | 返回 |
| --- | --- | --- |
| `task_summary` | `tasks` | 标题、状态、当前阶段、已花、预算、创建/更新时间 |
| `recent_events(n)` | `events` | 最近 n 条（kind/box/stage/时间/摘要） |
| `gate_history` | `gate_runs` | 每轮每题：通过/失败、退出码、输出尾部 200 字 |
| `run_costs` | `runs` | 每次调用的阶段/档位/模型/输入输出 token/耗时/成本 |
| `artifact_list` | `artifacts` | 产物清单（kind/名称/字数） |
| `decisions` | `decisions` | 谁批的/谁停的/为什么 |

**硬约束**

1. 全部只读；`execute()` 收到未知工具直接抛（沿用现有规矩）。
2. 不许有写工具：不能建任务、不能审批、不能改 brief、不能改模板/门禁。
3. 每次工具调用落 `events(kind='discussion.tool')`，带 `name / bytes / ok / 耗时`。

## 7. 提示词

- `prompts/00-intake.md`：角色（帮人把想法说清）+ 规则（每条建议必须引用事实工具的结果；
  信息不足就继续问，不许硬出草稿；不许编模板名/门禁名）。
- `prompts/00-task-talk.md`：角色（解释一个真实发生过的任务）+ 规则（**每个数字都要带来源**：
  `events#123 / runs#45 / gate_runs#88`；没有证据就说「现有账本里没有这条」；不许推测花费）。
- 两份都用「稳定前缀 + 每轮注入」：前缀只放角色与规则，事实与草稿放在 user 消息里——这样能命中
  DeepSeek 上下文缓存（lessons §6 的 C 步）。

**草稿完整度（硬规则，不靠模型自觉）**：`title` 非空、`brief` ≥ 40 字、`template` 存在、
`budget_usd` ≥ 0.5、`acceptance` ≥ 1 条。缺哪条就返回哪条 `questions[]`，UI 高亮。

## 8. UI：都在原地内联展开

**L0（总览页 `web/index.html`）**

```
[新建任务] ────────────────────────────────────────────
  ① 说说你想做什么  [textarea]  [档位: ●code-cheap ○planning]  [聊一句]
  ② 讨论（内联展开，逐条追加）
     AI: 建议用 kaggle 模板，因为……   （引用：templates/kaggle.yaml、competitions.yaml#titanic）
     你: ……
  ③ 草稿卡（随讨论更新）
     标题 / 简述 / 模板 / 预算 / 验收标准[]     [人工可改]  [建任务]
```

**L1（监控页 `web/monitor.html`）**

```
[最近任务] 每行末尾一个「谈」按钮
  → 在被点那一行的正下方内联展开讨论区（与交付物页的「看正文」同款）
  → 顶部显示：任务 #113 · done · $0.059 · 档位 [●code-cheap ○planning]
  → 你问「为什么 Q8 这轮失败」→ 回答必须引用 gate_runs#NNN
```

两处都遵守：不跳页、不弹窗、**同一时间只展开一个**。

## 9. 保留与清理：7 天

- `intake` 草稿：`accepted_at` 之后 7 天删除；**未接受**的草稿按 `last_at` 7 天删除。
- `task` 讨论：按 `last_at` 7 天删除（任务本身留着）。
- 清理实现：`db.prune_discussions(days=7)`，挂进 `monitor.py` 已有的每分钟扫描（`_scan()`），
  返回删除条数并写 `events(kind='discussion.prune', removed=N)`——**不静默**。

## 10. 闸门与观测

| 项 | 值 |
| --- | --- |
| 每讨论轮次 | 8 |
| 每讨论金额 | $0.02 |
| 单条消息输出上限 | 1200 字（超了截断并标 `truncated`） |
| 灰度开关 | `INTAKE_ENABLED=0`：两处讨论区隐藏，页面回到现在的样子 |
| `/health` | 新增 `discussions` 组件：表存在 / 最近 24h 消息数 / 未接受草稿数 / prune 上次运行时间 |
| 落账 | 每条消息一条 `events(kind='discussion.message', round, tier, cost_usd, tokens_in/out)` |
| 反向漂移断言（冒烟） | ①`templates/*.yaml` 的每个 id 都在 `/api/intake/facts` 里；②草稿 schema 字段都在 `00-intake.md` 里被提到；③`discussions.tier` 只允许两个值 |

## 11. 与阶段 agent 化（P1–P5）的关系

讨论区是 **L0/L1 两个只读 agent**，与 P1（dev 写与跑）共用同一套工具注册表、轮次/预算闸、
事件落账、验证外置。它**不替代**阶段 agent，也不碰模板与门禁。

建议顺序：**L0/L1 讨论区（本文）→ P1 → 三基线实测 → P3 交接 → P2 自检 → P4 记忆**。

## 12. 验收（不靠感觉，写死）

**L0**

1. 「用 Titanic 数据跑一个能提分的方案」→ 建议 `kaggle`，并说明 Q11/Q12 与「需要 `data/`」；
2. 「帮我做个能跑通的 hello」→ 建议 `default`，并说清六个阶段各交付什么；
3. 「每天扫一遍仓库风险」→ 指出这更像**日程**（`/schedule`）而不是一次性任务；
4. 三条都要在 **≤6 轮**内出完整草稿，且 `accept` 建出的任务 `brief` 与最终草稿一致。

**L1**

1. 对任务 #113 问「为什么 Q8 这轮失败」→ 回答引用具体的 `gate_runs` 行与里那句没通过的理由；
2. 问「这个任务花了多少」→ 数字必须等于 `sum(runs.cost_usd)`，误差 0；
3. 问「账本里没有的事」→ 回答「现有账本里没有这条」，而不是编。

**成本**：一次完整 L0 讨论 < $0.01；一次 L1 问答 < $0.003。

## 13. 分期

| 期 | 范围 | 工作量 | 产出 |
| --- | --- | --- | --- |
| D1 | 表 + 迁移 + `app/intake.py`（会话内核、facts 工具、草稿完整度、轮次/金额闸） | ~450 行 | 用 curl 能完整跑一轮 intake |
| D2 | L0 UI：总览页内联讨论 + 草稿卡 + 「建任务」 | ~250 行 | 面板上走完「聊 → 建任务」 |
| D3 | L1：任务事实工具 + 监控页内联讨论 + 档位切换 | ~300 行 | 面板上就能追问某个任务 |
| D4 | 清理任务、`/health` 组件、冒烟（三条 L0 + 三条 L1 + 漂移断言）、文档（handoff/backlog） | ~200 行 | 冒烟全绿、三 ref 相等 |

## 14. 明确不做

- 不给讨论区写权限（不能建任务以外的写操作；`accept` 是唯一「落地」动作，且必须人点）。
- 不让模型判「任务通过」、不碰模板/门禁/`config/`。
- 不做 websocket 实时流——沿用现有 2 秒轮询，够用且好排错。
- 不把讨论内容塞进任务 prompt（会污染上下文预算）；要进 prompt 的信息只能走草稿字段。
- 不为它引入新依赖。

## 15. 已拍板（2026-11-05 回填）

原「待拍板」四条已在实现中按默认落地并实测，这里把决定与依据写死：

1. **L0 默认档位 `code-cheap`，会话中可切 `planning`**。依据：实测一轮 $0.0002–0.0003；D2 验收里两条会话都用 `code-cheap` 出齐草稿，只有「预算怎么算」这类需要更多推断时才值得切 `planning`。
2. **轮次 8 / 单讨论 $0.02**。依据：实测两轮出齐草稿共 $0.0006，8 轮≈4 倍余量；金额闸在 `intake.say()` 之前判，超了直接 400，不静默截断。
3. **监控页新开「任务问答」块**。依据：监控页没有任务行（只有八个盒子 / 四道线 / 最近告警），「挂在最近任务行下」缺落点；D3 实现为任务下拉（`/api/tasks?limit=30`）+ 内联讨论。
4. **草稿 7 天到期清理，不做「手动收藏」**。依据：`Monitor._prune_discussions()` 按 `updated_at` 每小时清一次，真删了才记 `events(discussion.prune)`；值得留的讨论在 `accept` 那一步已经变成任务，任务本身不会被清。

## 16. 落地进度

### D1（2026-11-03，`d79f75c`）

- 表：`db/migrations/002_discussions.sql`（`kind`/`task_id`/`tier`/`transcript`/草稿六列/`turns`/`cost_usd`/`accepted_at`/`created_task_id`，两个索引）。
- 会话内核：`app/intake.py`——`facts()` 只读事实（模板/比赛/近 7 天任务）、`say()` 一轮问答＋工具循环（`list_templates`/`show_template`/`list_competitions`/`recent_stats`）、`accept()` 才建任务。
- 路由：`POST /api/discussions`、`GET /api/discussions/{id}`、`POST /api/discussions/{id}/messages`、`POST /api/discussions/{id}/accept`、`GET /api/task/{id}/discussions`、`GET /api/intake/facts`。拒绝服务一律 400（`IntakeError`），不写半成品。
- 闸门：轮次 `INTAKE_MAX_TURNS`（8）、金额 `INTAKE_MAX_COST_USD`（$0.02）、开关 `INTAKE_ENABLED`（默认开）。
- 完整度：标题、任务内容 ≥40 字、模板存在、验收标准非空；缺什么逐项返回。
- 实测：本地 `/api/discussions` 建会话 → 两轮（$0.0006）→ 草稿齐 → `accept` 建任务 #300（已急停清理）；重复采纳 400。
- 冒烟：`PASS 1194 checks`（本机与 VPS 均过），新增 9 条断言。
### D2（2026-11-04，`f683d0d` + `2801ac1`）

- 总览页「任务队列」块内新增可折叠「先谈清楚再建任务」：档位二选一（`code-cheap` / `planning`）、
  「开始讨论 / 重开一条 / 放弃这条」、对话记录（用户与模型气泡分开）、草稿面板（标题/模板/优先级/预算/
  验收标准 + 任务内容全文）、「采纳并建任务」。
- 交互规则：直接点「建任务」仍是近路（原样保留）；讨论只写 `discussions`，**采纳才建任务**，
  采纳失败按后端 400 原样显示（草稿不齐 / 重复采纳 / 开关关闭）。
- 两个只有真跑才暴露的坑：①模型把 `acceptance` 写成一段文字而不是数组——前端两种都接；
  ②`accept` 按钮在 `talkSay` 的 `finally` 之前更新，`busy` 还是 true，导致「草稿齐了但按钮永远灰」。
- 验收（本机 CDP 真跑）：会话 → 一轮（$0.0002–0.0003）→ 草稿齐 → 采纳建任务 #343/#344 →
  任务页可见 → 急停收尾；`decisions` 留 `intake <actor> — 讨论 #N 建任务 #M` 一行。
- VPS（`115.29.13.73`，`582b2216`）：面板在、`/api/intake/facts` 200、`POST /api/discussions` 建会话成功。
- 冒烟：`intake` 段 9 条仍全过；整份冒烟当前被 bot 侧 B4 三条断言拖着（见 handoff 环境坑）。
### D3（2026-11-04，`a713437`）

- 监控页新增「任务问答」块：任务下拉（`/api/tasks?limit=30`）→ 档位两选（`code-cheap`/`planning`）→ 开始问答；同一时间只开一条。
- `kind=task`：开会话先校验任务存在（不留悬空会话）；六个只读工具全部落在 `db.task_detail` 上并按 `task_id` 限定
  （`task_summary`/`recent_events`/`gate_history`/`run_costs`/`artifact_list`/`decisions`）；`accept` 直接拒绝——任务问答不建任务。
- 提示词 `prompts/00-task-talk.md`（v1）：先查再答、答完注明数据来自哪个工具、不做越权建议、纯文本 3–6 句。
- 实测两轮：任务 #360（空任务）$0.0002；任务 #76（真跑过）$0.0011，回答给出总花费 `$0.0774`、八次 `experiment` 分项与
  Q8/Q9/Q4 的失败轮次，并注明「数据来自 run_costs 和 gate_history」。
- 冒烟新增 6 条（任务不存在 400、accept 拒绝、工具作用域、工具遇到不存在任务返回人话），本机与 VPS 均 `PASS 1297 checks`。
### D4（2026-11-05，`e5841e3`）

- **清理**：`Monitor._prune_discussions()` 每小时跑一次 `intake.prune(7)`（按 `updated_at`），删了才记一条
  `events(discussion.prune)`；挂在监控里而不是 cron，理由和「每分钟扫一遍」共享同一个生命周期。
- **可观测**：`/health` 新增 `intake` 一行——开着时报「开 · 进行中 N 条 · 上限 8 轮/$0.02」，关掉时报
  「关闭（INTAKE_ENABLED=0）」，都是 `ok`（关掉不是故障）。
- **降级**：`INTAKE_ENABLED=0` 时，总览与监控两处入口把「开始」按住并写明「讨论区已关闭」；后端照旧 400。
- 冒烟新增 5 条（/health 一行、关闭措辞、过期草稿真被删、删除后行不在了），**PASS 1301 → 1313**（VPS 含 bot 侧新增）。