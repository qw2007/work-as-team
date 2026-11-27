# 交接单 B：拓展清单（含操作规范）

> 用途：把这些拓展项交给另一个会话/另一位执行者做，**不用回头读代码就能开工**。
> 每条都写了：现状（带证据）→ 目标 → 操作规范（改哪里、接口什么形状）→ 验收 → 坑。
>
> 前提约束（任何一条都不能破，破了下游全乱）：
> 1. `/v1` 是**给程序**的口（只认 `SERVICE_TOKEN`/`SERVICE_TOKEN_PREV`）；`/api` 是**给页面**的口（只认 cookie）。
> 2. 新增 `/v1` 路由必须同时改 `docs/v1-endpoints.json`——冒烟会**双向比对**（清单↔真实路由），漏一条就红。
> 3. 一次提交一件事；提交前 `pii-scan --strict` 必须 Passed（pre-commit 已装）。
> 4. 验收必须真打端点（`compileall` 绿 ≠ 生效）。

---

## B1 bot 直发任务（已有基础，补 schema 约束）

**现状**：`POST /v1/tasks` 已存在，body 只需 `title`（必填），可选 `content`/`template`/`priority`/`budget_usd`；幂等键是 `created_by + lower(btrim(title))`，窗口 30 分钟，只匹配非终态，命中返回 `200 {task, event_id: null, deduped: true}`。

**缺什么**：群聊里"帮我把这个 CSV 归一化"这类话 → 结构化任务的**约束**。现在靠 prompt 拼字符串，温度一高就可能给出 `budget_usd: "随便"` 这种值。

**操作规范**
1. 在 bot 侧加一个 schema（JSON Schema 或 pydantic）：`title`(1–120 字)、`content`(≤8000)、`template`(必须在 `GET /v1/templates` 的 `id` 里)、`budget_usd`(0<n≤任务上限)、`priority`(整数 0–100)。
2. 模型输出必须先过 schema，再调 `/v1/tasks`；校验失败 → 回问用户，不要"猜一个"。
3. 幂等：**不要把 title 当幂等键的设计前提**——用户改一个字就是新任务。若需要"同一个请求重试不重复建"，用 `client_id`（目前 `/v1/tasks` 不支持，见 B1-扩展）。

**验收**
- 正常任务：`POST /v1/tasks` → 201，`{task, event_id:<非空>, deduped:false}`。
- 重复调用（同 title、30 分钟内）：200，`event_id: null`、`deduped: true`，`task.id` 与第一次相同。
- 非法输入（`budget_usd=0`、template 不存在）：客户端拒绝，不发请求。

**坑**：`/v1/tasks` 的幂等**只匹配非终态**（`queued/running/waiting_*`），已完成任务同名可以再建——这是刻意的，别改成"永远去重"。

---

## B2 群内审批（读已有，缺可点交互）

**现状**：`GET /v1/approvals`（列表）、`POST /v1/tasks/{id}/approve`、`POST /v1/tasks/{id}/reject`（`actor` 必填）都通。

**缺什么**：QQ 里"点一下"的交互层。现在只能读状态，人得进面板点。

**操作规范**
1. bot 收到 `/approvals` 后渲染成带按钮消息（NapCat 的 inline keyboard / 或编号列表"回 1 批准、2 驳回"）。
2. 用户回复 → 调 `/v1/tasks/{id}/approve`，`actor` 用**真实 QQ 号**（对应面板 `decisions` 账本的 `who`），不要用 "bot"。
3. 驳回必须带 `note`（面板侧会落 `decision` 的 reason，事后追责靠它）。
4. 审批后不要立刻假设状态已变——回读 `GET /v1/tasks/{id}` 再回话。

**验收**：QQ 里按 1 → 面板 `/approvals` 少一条、`decisions` 新增 `approve <qq>`；按 2 → 任务 `cancelled` 且 `note` 落在 `decisions.reason`。

**坑**：`actor` 写错人（用昵称而不是号）会让账本里的"谁批的"失真，这是面板与 bot 唯一的自然人身份依据。

---

## B3 语音下令

**现状**：STT 通道在 bot 侧已通（`stt` 服务 + `gsv` 无关），`POST /v1/bot/groups/{gid}/voice-sent` 是"已发送语音"的回执，不是"收语音转任务"。

**操作规范**
1. 收语音 → 转文本 → **回显确认**（"我理解成：…，对吗？"）→ 用户确认后才落 B1。
2. 误识别高发场景（数字、文件名）必须让用户校准：语音里出现数字就复述一遍。
3. 语音 → 任务的整条链路要落 `events(kind='voice.intake')`，便于事后分析识别率。

**验收**：说"跑一个 hello"→ 回显 → 确认 → 任务出现在队列，`events` 有 `voice.intake`。

**坑**：不要把"语音识别结果"直接当 `title`，先过 B1 的 schema。

---

## B4 聊天触发 Kaggle 提交（必须两段确认）

**现状**：`POST /api/task/{task_id}/submit` 在 `/api`（cookie），`/v1` **没有**；真提交会消耗当日额度（`DAILY_SUBMIT_MAX`）并动 `competitions.yaml`。

**操作规范**
1. 先加 `POST /v1/tasks/{id}/submit`（复用 `app/submit.py`），body `{dry_run: bool, actor, note}`。
2. `dry_run=true`（默认）：只做预演——跑 Q11/Q12 门禁、生成提交文件、**不发网络请求**，回 `{ok, rows, header_ok, would_submit: true}`。
3. 真交必须二次确认：第一次返回 `{confirm_token, expires_in: 120}`，第二次带 token 才真提交；token 一次性、绑定 `task_id`。
4. 记录 `submit_log`（谁、何时、Q11/Q12 读数、响应 id），`/v1/tasks/{id}` 的 `submit` 段可读。

**验收**
- `dry_run` 不产生任何 Kaggle 请求（抓包/日志为证），但 `rows`/`header_ok` 有真实读数。
- 无 token 真交 → 400；token 过期 → 400；第二次提交 → 200 且额度 -1。

**坑**：`/api/task/{id}/submit` 是"页面点按钮"，没有确认环节；**直接把它搬到 `/v1` 会让一句聊天消息真的提交**。这是本条唯一不能省的设计。

---

## B5 定时任务（`/api` 有五个路由，`/v1` 没有）

**现状**：`/api/schedules` 的 GET/POST/PUT/DELETE + `/{id}/toggle` + `/{id}/run` 都在 `app/main.py`（cookie），`/v1` 无。

**操作规范**
1. 在 `app/api_v1.py` 加 `GET/POST /v1/schedules`、`POST /v1/schedules/{id}/toggle`，形状照 `/api` 的，但 `actor` 必填。
2. `cron` 校验复用 `app/scheduler.py` 的 `validate()`（不要另写一套解析）。
3. 自然语言 cron（"每天早八点" → `0 8 * * *`）在 bot 侧做，**面板只收五个字段的 cron**。
4. 时区固定 `Asia/Shanghai`（`/api` 已有该字段），`/v1` 不接受自定时区（避免同一实例两套时间）。

**验收**：`POST /v1/schedules` → 201，`/schedule` 页出现该条；`toggle` 后 `next_run` 置空；非法 cron → 400 且文案指出第几段错。

**坑**：`scheduler` 有单实例租约（`scheduler_lease`），多实例时只有租约持有者扫描——测试时别用两个 app 容器互相等。

---

## B6 按块聚合花费

**现状**：`runs.cost_usd` 有每阶段每次执行的花费；`/health` 与任务页有 `cost-stage`。没有"按阶段/按模板/按天"的聚合视图。

**操作规范**
1. 新建视图查询（不要新表）：`select stage, sum(cost_usd), count(*) from runs where task_id=%s group by stage`。
2. 出口：`GET /v1/tasks/{id}` 的 `cost` 段已按阶段给，够用；要全局聚合再加 `GET /v1/stats/cost?since=…`。
3. 页面上加"按阶段"一列（任务页的调用表已经有了，缺占比）。

**验收**：同一任务的 Σ 阶段花费 == `tasks.spent_usd`（差异只允许来自失败未记账的尝试，且要在页面上标注）。

**坑**：`spans` 与 `runs` 存在双账（网关账 vs 自记账），聚合只认 `runs.cost_usd`，网关账只做对账用。

---

## B7 模板库 / 导入导出

**现状**：`templates/*.yaml` 手写；`GET /v1/templates` 列出 `{id,name,stages,budget:{usd},ok}`。

**操作规范**
1. 一张模板 = 一个 YAML，字段照 `app/templates.py` 的 `STAGE_KEYS`（20 个键），不新增键。
2. 导出：`GET /v1/templates/{id}` 回原文 YAML（加 `text/plain`），方便人拿去改。
3. 导入：先把 YAML 丢给校验器（P1 的 `validate`），通过才写盘到 `templates/` 并 `reload`。
4. 分享 = 发文件；不做"市场"。

**验收**：导出 → 改一个 prompt → 导入 → `GET /v1/templates` 里 `ok:true` 且新 prompt 出现在下一次调用里。

**坑**：`templates/` 改动后模板缓存要失效（`app/templates.py` 有 `_CACHE`），导入完必须显式 reload，否则"导入成功但没生效"。

---

## B8 多租户

**现状**：单账号（`WEB_PASSWORD` + Cloudflare Access）。`tasks.created_by` 字段已经是人。

**操作规范**
1. 先做**只读隔离**：`/v1/tasks?created_by=`、页面按 `created_by` 过滤；改动只在查询层。
2. 再做配额：`settings` 里加每人 `DAILY_BUDGET_USD`、`DAILY_SUBMIT_MAX`（现在都是全局）。
3. 认证从"一个 `WEB_PASSWORD`"升级到"每人一个 token 映射到 `actor`"——这一步才需要动 `app/auth.py`。

**验收**：两个 `created_by` 互相看不到对方任务；A 用尽日预算不影响 B。

**坑**：不要一开始就动鉴权。查询层过滤能先交付价值，且不需要迁移。

---

## B9 失败样本回流

**现状**：失败的阶段有 `events(kind='error')`、`gate_history`、`notes/rework-*.md`。没有"失败 → 回归用例"的通道。

**操作规范**
1. 只收"可复现"的失败：同一 `title+template` 连续两次同阶段失败才入池。
2. 入池 = 往 `tests/fixtures/failures/` 写一个最小复现（输入 + 期望的失败签名），**不写"应该成功"的断言**——它是回归哨，不是期望。
3. CI 里跑它们，红了说明"曾经的失败不再复现"或"同样的坑又回来了"，两种都要人看。

**验收**：造一个必失败任务（`verify` 恒 `exit 1`），跑两次后 `tests/fixtures/failures/` 多一个文件；快照测试跑它稳定红（表示"该类 bug 还在"）。

**坑**：不要自动生成断言——模型会写出"和当前行为一致"的假绿。

---

## B10 移动端完整操作

**现状**：390px 下布局、审批可点、代码块横滚都已改过；图编辑器（P3）在窄屏是空白。

**操作规范**
1. 节点面板在窄屏改"底部抽屉"，属性面板改"全屏 sheet"，不要做左右三栏。
2. 连线在触屏上先做"点源节点 → 点目标节点"（不做拖拽），拖拽是增强。
3. 每一处改动都必须用 `headless` 截图在 390px 复验，且 `document.documentElement.scrollWidth === innerWidth`。

**验收**：390px 下能完成"选 3 个块 + 连 2 条边 + 保存 + 运行"全流程。

**坑**：`pre{overflow-x:auto}` 与 `white-space:pre` 不能改成 `pre-wrap`（会把 YAML 的缩进折掉）；`body` 不能加 `overflow-x:hidden`（会杀掉 `position:sticky`）。

---

## 优先级建议

| 顺序 | 项 | 理由 |
| --- | --- | --- |
| 1 | B1 | 已有端点，只差 schema；收益立即（聊天里下达的任务不再靠猜） |
| 2 | **B4** | 唯一有"真实世界副作用"的项，先把两段确认做出来再开放 |
| 3 | B2 | 让审批闭环在 QQ 里完成，减少"要开电脑"的摩擦 |
| 4 | B5 | 五个路由现成，搬一层即可 |
| 5 | B6 / B3 | 观测与输入方式，锦上添花 |
| 6 | B7 / B9 | 需要 P1/P2 校验器与 CI 习惯，放在块化之后 |
| 7 | B8 / B10 | 用户量与形态决定，不急 |

## 共享的操作规范（每条都适用）

- 改 `/v1`：同步 `docs/v1-endpoints.json`，冒烟双向比对会替你抓漏。
- 改行为：加一条冒烟断言（`tests/test_smoke.py` 的块内 `assert`），否则下次重构必回退。
- 提交信息中文、一次一件事；`pii-scan --strict` 必须 Passed。
- 部署：`git fetch && git reset --hard origin/main` → `docker compose up -d --build app` → 冒烟（详见 `docs/deploy-vps.md`）。
