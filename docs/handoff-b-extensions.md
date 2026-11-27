# 交接单 B：拓展清单（含操作规范）

> 用途：把这些拓展项交给另一位执行者做，**不用回头翻代码就能开工**。
> 每条都写四段：**现状**（带端点与 `文件:行号` 证据）→ **做法**（改哪里、接口什么形状）→ **验收** → **坑**，末尾一行 **归属** 说明落在面板侧还是 bot 侧。
>
> **本单已按 HEAD `fb87299` 逐条复核过一遍**（`grep` 出来的实测行号）。初稿有九处与代码不符，已直接改正：B1 的 body 字段与去重回的 `event_id`、B2 的驳回结局、B3 的事件 kind 前缀、B4 的 `dry_run`、B5 的路由条数、B6 的"按阶段聚合"、B7 的"模板缓存"、B9 的表名。代码在动，**开工前把你引用的行号再 grep 一次**。

> 同一轮还有一份给 bot 侧的交接单 C：`docs/handoff-bot-next.md`。它对 B5/B2/B4/B1 提了四处修正/补充，本单已吸收其中三条（B5「bot 今天建不了」、B2「先编号列表、按钮要真机验」、B4「复用短码 + TTL」），第四条「预演不许写 `submissions`」经核对**不成立**（见 B4 验收里的 `db.py:1938`）。

> 前提约束（破了下游全乱）：
> 1. `/v1` 是**给程序**的口（只认 `Authorization: Bearer <SERVICE_TOKEN>`），`actor` 由调用方在 body 里传、**不会被身份覆盖**（但也多半不校验，缺省值是 `"service"`——见 B2 的坑）；`/api` 是**给人/页面**的口，身份由 `auth.identify` 定（Cloudflare Access 头 / `x-bot-token` / `wt_session` cookie / 本机回环，`app/auth.py:42-46`、`:267-285`），写操作的 `actor` 由 `_actor` 从身份推出来并**覆盖**请求体自称（只有本机回环才信 body，`auth.py:306-313`）。所以「以真实 QQ 号的身份记账」只能走 `/v1`——走 `/api` 带 `x-bot-token`，账本上永远是 `BOT_ACTOR`（缺省 `bot`）。
> 2. 新增 `/v1` 路由必须同时改 `docs/v1-endpoints.json`——冒烟会**双向比对**（清单 ↔ 真实路由），漏一条就红。
> 3. 一次提交一件事；提交前 `pii-scan --strict` 必须 Passed（pre-commit 已装）。
> 4. 验收必须真打端点（`compileall` 绿 ≠ 生效）。

## 谁做哪条

| 项 | 归属 | 一句话 |
| --- | --- | --- |
| B1 bot 直发任务 | bot | schema 在 bot 侧；`/v1/tasks` 已经够用，面板零改动 |
| B2 群内审批 | bot（面板可选加固） | 交互在 bot；面板写口齐全，最多把 `actor` 改成必填 |
| B3 语音下令 | bot | 事件用 `bot.voice.intake`；面板不用动 |
| **B4 聊天触发提交** | **面板** | 唯一有真实副作用的项：`/v1` 提交口 + 两段确认 token |
| B5 定时任务进 `/v1` | 面板 | 六条 cron 路由搬到 `/v1` |
| B6 花费聚合 | 面板 | 按阶段已经有；缺的是跨任务（按模板/按天） |
| B7 模板导入导出 | 面板 | 补单模板原文口 + 导入校验 |
| B8 多租户 | 面板 | 先做查询层过滤，别动鉴权 |
| B9 失败样本回流 | 面板 | `tests/fixtures/failures/` + CI |
| B10 移动端完整操作 | 面板 | **依赖 A 单 P3**（图编辑器）先落地 |

---

## B1 bot 直发任务（端点已有，缺 schema 约束）

**现状**

- `POST /v1/tasks` —— `app/api_v1.py:537`。body 只认五个键：`title`（必填，空则 400「缺 title」，`:546-548`）、`template`（缺省 `default`，必须在 `templates.list_templates()` 里，否则 400 `unknown_template`，`:549-551`）、`brief`（`str(body.get("brief") or "")`，`:556`）、`budget_usd`（`float(body.get("budget_usd") or 0.0)`，`:558`）、`created_by` 或 `actor`（`str(body.get("created_by") or body.get("actor") or "service")`，`:552`）。
- **没有 `content`，也没有 `priority`**（初稿写错了）。传上来会被静默丢弃——这个函数只读上面五个键，不报错。
- 额度/队列/预算上限都不在这个函数里，在 `db.create_task_with_event` 的同一事务里判（`:554-563`），三个闸是 `settings` 可改的：`BOT_TASK_DAILY=5`、`BOT_TASK_QUEUE_MAX=20`、`BOT_TASK_BUDGET_CAP=25.0`（`:560-562`）；`TaskCreateError` 翻成 429（`daily_limit`/`queue_full`）或 400（`:564-566`）。
- 幂等：`app/db.py:2539` `dedupe_minutes: float = 30.0`；判定在 `db.py:2564-2576`，条件是 **`created_by` 相同 + `lower(btrim(title))` 相同 + 30 分钟内 + 状态不在 `('cancelled','failed','done')`**。命中时回原任务**最早那条 `task.created` 的 id**（`db.py:2581-2589`：`SELECT id FROM events WHERE task_id=%s AND kind='task.created' ORDER BY id ASC LIMIT 1`），查不到才是 `null`；HTTP `200` + `deduped:true`，否则 `201`（`api_v1.py:567-568`）。

**缺什么**：群聊里「帮我把这个 CSV 归一化」→ 结构化任务的**约束**。现在靠 prompt 拼字符串，`budget_usd: "随便"` 这种值要等 `float()` 抛错才挡得住。

**做法**

1. bot 侧加 schema（pydantic 或 JSON Schema），字段与端点一一对应：`title`(1–120)、`brief`(≤8000)、`template`(必须在 `GET /v1/templates` 的 `id` 里，`api_v1.py:407`)、`budget_usd`(`0 < n ≤ BOT_TASK_BUDGET_CAP`)、`created_by`（真实 QQ 号）。两个细节：模板的 `budget.usd` 可能是 `null`（= 用默认 20，**不是 0**，`api_v1.py:427-430`）；模板存在性**走清单**，别去打单条 `GET /v1/templates/{name}`——今天没有那个口，404 被 except 吞掉会变成「模板永远只有兜底那几个」（C 单 §2.4）。
2. 模型输出先过 schema 再打端点；校验失败回问用户，不要猜一个。
3. 别把 `title` 当「请求 id」：同一个人改一个字就是新任务。请求级幂等（`client_id`）端点**不支持**，别在 bot 侧伪造一个看起来像幂等的循环。

**验收**

- 正常：`201`，`{task, event_id:<非空>, deduped:false}`。
- 30 分钟内同 `created_by` 同 `title` 再打：`200`、`deduped:true`、`task.id` 相同、`event_id` 是**第一次那条 `task.created` 的 id**。
- 终态后可重建：同名任务已 `done`，再打 → `201` 新任务。
- `template` 不存在 → `400 unknown_template`（不是 500）。
- `budget_usd:"随便"` → **500**（`:558` 的 `float()` 没有 try）——客户端必须先挡，这是现有端点的粗糙处。

**坑**：去重时 `event_id` **不是** `null`。照初稿的验收写断言会假红。

**归属**：bot 侧。面板零改动。

---

## B2 群内审批（读已有，缺可点交互）

**现状**

- `GET /v1/approvals` —— `api_v1.py:197`，回 `{approvals:[{task_id,title,stage,gate,asked_at}]}`。
- `POST /v1/tasks/{id}/approve` —— `:254`；`POST /v1/tasks/{id}/reject` —— `:269`。两条都落到 `app/main.py:1503` 的 `_resolve`。
- **`actor` 不是必填**：`actor = str(body.get("actor") or "service")`（`:259`、`:274`）。不传就记成 `service`，账本上分不出是谁。
- 结局：批准 → 前进到下一阶段，最后一阶段则 `done`（`main.py:1541-1568`）；**驳回 → `tasks.status='failed'`**（`api_v1.py:275-281` 传 `status="failed"`），不是 `cancelled`。
- 账本：`main.py:1578 db.add_decision(kind, body.actor, body.reason or note, task_id=task_id)`、`:1579 db.add_event(f"human.{kind}")`。`ApproveIn` 只有 `actor`/`reason` 两个字段（`main.py:1413-1421`），`/v1` 传的是 `note=`（未知键被 pydantic 忽略），说明文字靠 `_resolve` 的 `note` 形参走 `body.reason or note` 落进 `decisions.reason`。
- 父任务已落终态的子任务批不回来：`main.py:1529-1537` → 409。

**缺什么**：QQ 里「点一下」的交互层。面板侧写口是齐的。

**做法**

1. bot 收 `/v1/approvals` → 渲染成可回复的编号列表（「回 1 批准 / 2 驳回 / 3 驳回并说明」）。按钮/键盘消息（ark/button template）放到第二版，且**先在一台真机上确认渲染与点击回调**再写进验收——本仓已经吃过两次「表里有、客户端不渲染」「`retcode 0` 但人没看到」（C 单 §2.2）。
2. 用户回复 → 打 approve/reject，**`actor` 传真实 QQ 号**（`decisions.who` 的唯一来源），不要用 `bot`。
3. 驳回必须带 `note`。
4. 打完回读 `GET /v1/tasks/{id}` 再回话——`_resolve` 会 409（父任务终态、已被别人处理）。

**验收**：按 1 → `/v1/approvals` 少一条、`decisions` 多一行 `approve <qq>`；按 2 → 任务 `status='failed'`（**不是** `cancelled`）且 `note` 在 `decisions.reason`；故意不带 `actor` 打一次 → 账本 `actor='service'`（这就是要防的形状）。

**坑**：省一个字段就能让账本失真。也别为了省事改打 `/api/task/{id}/approve`——那里 `actor` 由 `auth.identify` 决定（带 `x-bot-token` 时是 `BOT_ACTOR`，`auth.py:275-276`），请求体里的 QQ 号会被覆盖成 `bot`。面板侧可选加固：`/v1` 的 `actor` 缺省从 `"service"` 改成 400——但那会打挂现有 bot 调用，先看清调用方再改。

**归属**：bot 侧做交互；面板侧只在这一条上可选加固。

---

## B3 语音下令

**现状**

- STT 通道在 bot 侧已通（`stt` 服务）。`POST /v1/bot/groups/{gid}/voice-sent`（`api_v1.py:705`）是「已发出语音」的回执 → `bot_store.note_voice_sent(int(gid))`，只记配额，**与「收语音变任务」无关**。
- 写事件的通用口是 `POST /v1/events`（`api_v1.py:628`），但 **kind 只接受 `bot.` / `group.` / `whitelist.` 前缀**（`:637-638`），`voice.intake` 会被 `400 bad_kind` 拒掉。

**做法**

1. bot 侧：收语音 → STT → **回显确认**（「我理解成：…，对吗？」）→ 用户确认 → 走 B1。
2. 误识别高发场景（数字、文件名）必须复述校准。
3. 埋点用 `bot.voice.intake`，带 `client_id` 走幂等写（`:645-668`）；payload 里不许有 `kind`（`:639-640`）；`task_id`/`run_id` 会被摘出来当列（`:652-661`）。

**验收**：说「跑一个 hello」→ 回显 → 确认 → 任务入队；`POST /v1/events {kind:"bot.voice.intake"}` → 201；`GET /v1/events` 看得到。

**坑**：`voice.intake` 这个 kind 名写在初稿里，照它写必吃 400。要么改前缀（推荐），要么面板侧扩 `api_v1.py:637` 的白名单——扩了等于给 bot 开一个「可以伪造任意事件」的口，那个决定不该为了埋点做。

**归属**：bot 侧。面板零改动。

---

## B4 聊天触发 Kaggle 提交（必须两段确认）

**现状**

- 真提交端点只在 `/api`：`POST /api/task/{task_id}/submit`（`main.py:1389`）。**`dry_run` 已经有，且默认 `True`**（`main.py:1386` `dry_run: bool = Field(True, description="True = 只登记不发送")`，`:1394` 透传给 `app/submit.py:126 submit()`）。
- `submit()` 的实测语义（`submit.py:140-209`）：`SUBMIT_ENABLED!=1` **只挡真交**（`:142-143`，预演随时可用）；预演**不查配额**（`:158` `used >= limit and not dry_run`）、**不拦 preflight 的 notes**（`:150-151`）；返回 `{ok, id, status:"dry_run", competition, rows, message}`（`:208-209`）。
- 配额 `DAILY_SUBMIT_MAX`（`:153-163`）：空则用比赛自身日上限 `competitions.daily_submits()`；显式 `0` 是「今天一次都不许交」，不能被兜底改回 5。
- `docs/v1-endpoints.json` 里搜 `submit` **0 命中** → `/v1` 确实没有提交口。
- 没有 `confirm_token`；`/v1/tasks/{id}` 没有 `submit` 段。

**做法**

1. `app/api_v1.py` 加 `POST /v1/tasks/{id}/submit`，复用 `app/submit.py:submit()`，body `{dry_run, actor, note}`。
2. 预演：`dry_run=true` 直接透传，回原样结果 + `would_submit:true`。字段沿用现成的 `ok`/`rows`/`message`，别另造 `header_ok`。
3. 真交两段：第一次回 `{confirm_token, expires_in:120}`（一次性、绑 `task_id` + `preflight` 的 `sha256`，`submit.py:123` 已给），第二次带 token 才落 `dry_run=false`。形状照 bot 仓建任务那套（`secrets.token_hex(2)` 短码 + Redis TTL + 命中即消费，C 单 `docs/handoff-bot-next.md:71-80` 有细节；**本仓没有那个文件**，别在这里搜），但 store 放面板自己的 redis 与 key 前缀，不要跨仓共享 `wat:bot:confirm:*`。
4. `submit_log` 不用新建：`db.record_submission`（`submit.py:193-204`）已经记 `actor`/`reason`/`rows`/`sha256`/`status`/`ref`；`/v1/tasks/{id}` 加 `submit` 段读它。

**验收**

- `dry_run` 零平台请求（日志/抓包为证），`rows` 是真读数。
- 无 token 真交 → 400；token 过期/复用 → 400；带 token → 额度 -1，`submissions` 多一行 `status='ok'`。
- `SUBMIT_ENABLED` 未开时真交 → 503（`submit.py:143`），预演照常 200。
- 预演**会**写一行 `status='dry_run'` 的 `submissions`，但 `submissions_today` 只数 `('ok','failed')`（`db.py:1938`），所以不吃额度——`docs/handoff-bot-next.md:78` 的「预演不许写表」这条**不成立**，别按它去掉预演留痕。

**坑**：初稿说「`/api` 没有确认环节」**不准确**——`dry_run` 默认就是 `True`，页面点按钮默认只登记。真缺的是 `/v1` 入口 + 两段 token。也正因默认安全，**bot 侧误传 `dry_run:false` 就直接真交**——token 那一段不能省，也不该用「默认值兜底」代替它。另外 `/api` 侧真交由 `_actor` 记账（`main.py:1394` → `submitmod.submit(actor=...)`），bot 带 `x-bot-token` 打进来会记成 `bot`（且那是上报密钥，不该当调用凭证），所以 `/v1` 这条必须要求显式 `actor`。

**归属**：面板侧（`/v1` 端点 + token 存储 + `submit` 段）。

---

## B5 定时任务（`/api` 有六条路由，`/v1` 没有）

**现状**：`/api/schedules` **六条**路由（初稿写「五个」）——GET `main.py:2029`、POST `:2061`、PUT `:2090`、POST `/{id}/toggle` `:2124`、POST `/{id}/run` `:2146`、DELETE `:2161`；`/v1` 无。入参是 `ScheduleIn`（`main.py:1999-2011`），`timezone` 缺省 `Asia/Shanghai`，下拉选项由 `TIMEZONES`（`:1964`）给。cron 校验 `app/scheduler.py:106 def validate(trigger: str, expr: str, timezone_name: str) -> None`（非法时抛带「第几段」的错误）；`_check_schedule`（`main.py:1979-1993`）先 `validate` 再算一次 `next_run`，算不出来就不收。写操作的身份来自 `_actor`（`main.py:319-329` → `auth.actor_for`）。
**bot 侧今天确实建不了**（`docs/handoff-bot-next.md:49-56`）：`/api` 的 `identify` 虽然也认 `x-bot-token`（`auth.py:275-276`），但那是 NapCat 上报用的共享密钥，不是 bot 的调用凭证——bot 仓只持 `SERVICE_TOKEN`，调用面是 `/v1`。所以这条的顺序是「先面板加 `/v1/schedules` → 同步清单 → bot 再谈自然语言 cron」，别反过来给不存在的端点写适配层。
单实例租约 `scheduler_lease`（`README.md:182`，TTL = 两个扫描周期 + 30 秒）。

**做法**

1. `/v1` 加 `GET/POST /v1/schedules`、`PUT/DELETE /v1/schedules/{id}`、`POST /v1/schedules/{id}/toggle`，形状照 `/api`，但 `actor` 必须显式传（别学 B2 那样缺省成 `"service"`，否则记账又分不出人）。
2. cron 校验复用 `scheduler.validate()`，不要另写一套解析。
3. 自然语言 cron（「每天早八点」→ `0 8 * * *`）在 bot 侧做，面板只收五个字段。
4. 时区固定 `Asia/Shanghai`（`/api` 有该字段），`/v1` 不接受自定时区。
5. `/{id}/run` 同步搬——否则「聊天里立刻跑一次」做不了。

**验收**：`POST /v1/schedules` → 201 且 `/schedule` 页出现；`toggle` 后 `next_run` 置空；非法 cron → 400 且文案指出第几段；`/{id}/run` 能真建出任务（会花钱，用极小预算）。

**坑**：租约被占满时扫描不动，测试别同时起两个 `app` 容器互相等；`/{id}/run` 走同一条建任务路径，会吃 `BOT_TASK_DAILY` 的额度。

**归属**：面板侧。

---

## B6 按块聚合花费

**现状**

- 每次执行的花费在 `runs.cost_usd`（`app/db.py:713`/`:732`）。
- **按阶段聚合已经存在**：`db.py:1127-1139` 的 `by_stage` → `task_detail()` 的 `"cost_by_stage"`（`db.py:1139`），任务页的 `cost-stage` 就读它。初稿说「没有按阶段聚合」不成立。
- 缺的只是**跨任务**：按模板、按天。
- 双账：`db.py:1424-1425` 的今日/累计用 `sum(spans.cost_usd)`（网关账），`runs.cost_usd` 是自记账。

**做法**

1. 加两个查询函数（**不要新表**）：`cost_by_template(since)`、`cost_by_day(since)`，都是 `select ... from runs group by ...`。
2. 出口 `GET /v1/stats/cost?since=`，回 `{total, by_stage, by_template, by_day, runs}`。
3. 任务页的「按阶段」只补一列占比，数据已有，不要重算一遍。

**验收**：单任务 Σ`cost_by_stage` ≈ `tasks.spent_usd`——差额只允许来自三类，且每一类都要能说清：规划会话的花费（`spent_delta` 与阶段花费同路进 `tasks.spent_usd`，`db.py:434-445`）、失败未记账的尝试、子任务（父任务 `spent_usd` 取「自己的 + 子任务之和」`greatest(...)`，`db.py:577-597`）。全局 Σ == `runs` 表 Σ；与 `/health` 的网关账并列显示，差额本身就是「漏记账/重复记账」的读数。

**坑**：别把 `spans` 混进 `runs` 的聚合，两套账的用途不同。

**归属**：面板侧。

---

## B7 模板库 / 导入导出

**现状**

- `GET /v1/templates` —— `api_v1.py:407`，item 形状 `{id,name,stages,auto_approve,budget:{usd},budget_usd,ok}`（`:431-439`）。`budget` 必须是对象：bot 侧按 `(doc.get("budget") or {}).get("usd")` 读（`:424-426`），裸数字会在那边 `AttributeError`。
- `app/templates.py` **没有任何模板缓存**：`load_template`（`:354-367`）每次 `yaml.safe_load(path.read_text(...))`，`list_templates`（`:370`）每次 `glob`。所以初稿的「导入后必须显式 reload」不成立——写盘即生效。
- 真正带缓存的是运行时快照：`app/runtime.py:26 CACHE_SECONDS=float(os.environ.get("RUNTIME_CACHE_SECONDS") or 30)`，与模板无关。
- 字段白名单：`STAGE_KEYS` 20 个（`templates.py:55-76`）、`TOP_KEYS`（`:44-54`）。
- 只有列表口，没有单模板原文口。

**做法**

1. `GET /v1/templates/{id}` 回 `text/plain` 原文（照 `api_v1.py:591` 的 `task_doc` 写法）。这个口一旦有了，bot 侧 `template_catalog.load_template()` 那个「打不存在的单条 GET、404 被吞、模板只剩兜底三个」的坑（C 单 §2.4）才算真正修掉。
2. `POST /v1/templates` 收 YAML 文本：先进校验（A 单 P1 的 `validate_graph`，现阶段至少 `templates` 的键白名单），再原子写盘（临时文件 + `os.replace`）。
3. 写盘前后各 `list_templates()` 复核一次，挡 id 撞名覆盖。
4. 分享 = 发文件，不做市场。

**验收**：导出 → 改一个 prompt → 导入 → `GET /v1/templates` 里 `ok:true`，下一次调用就用新 prompt（无缓存）。非法 YAML → 400 且不落盘。

**坑**：**`templates/` 没有挂载**，它是 `COPY` 进镜像的（`Dockerfile:25` 整个仓库 `COPY --chown=app:app . .`；`docker-compose.yml:415-436` 的 app 卷里没有 `templates`）。于是「导入成功」是写在容器层：`docker compose build` 后消失，宿主 `templates/` 与容器内不一致，`git status` 也看不见。做导入前先决定：把 `./templates:/srv/templates` 挂进来（改 compose，要部署一次），或者导入后 `docker cp` 出来并进 git。否则这条会以「昨天导入的模板今天没了」的形式还回来。
另外模板名同时是文件名，要挡 `../` 与 `:`。

**归属**：面板侧。

---

## B8 多租户

**现状**：单账号口令 `WEB_PASSWORD` / `WEB_PASSWORD_HASH`（`main.py:370-374`：没配就 503「服务端没配口令」）；`WEB_USER` 缺省 `wang.qian`（`main.py:379`），cookie 里就这一个身份。`tasks.created_by` 建任务时已写入（`db.py:2618` 的 INSERT）。对外入口只有 Cloudflare Tunnel 一条（`docker-compose.yml:412-414` 只绑回环）。

**做法**

1. **只读隔离先做**：`/v1/tasks?created_by=`、页面按 `created_by` 过滤，只动查询层。
2. 再做配额：`settings` 加每人 `DAILY_BUDGET_USD`、`DAILY_SUBMIT_MAX`（现在都是全局）。
3. 最后才把「一个 `WEB_PASSWORD`」换成「每人 token → actor 映射」，这一步才动 `app/auth.py`。

**验收**：两个 `created_by` 互不可见；A 用尽日预算不影响 B。

**坑**：别一上来动鉴权。查询层过滤零迁移就能交付价值。

**归属**：面板侧。

---

## B9 失败样本回流

**现状**：失败事件 `db.add_event("error", ...)` 遍布 `app/worker.py`（266、359、426、928、1008、1031、1051、1076、1112、1300、1461、1474 等）；门禁历史表叫 **`gate_runs`**（`db.py:1113-1114`），`gate_history` 只是 `app/intake.py:217` 的工具名；rework 说明在 `notes/rework-<stage>.md`（`notes.py:55`）。`tests/fixtures/failures/` **目录不存在**。没有「失败 → 回归用例」的通道。

**做法**

1. 只收可复现的：同 `title+template` 连续两次同阶段失败才入池。
2. 入池 = 写一个最小复现（输入 + 期望的失败签名）到 `tests/fixtures/failures/`，**不写「应该成功」的断言**——它是回归哨，不是期望。
3. CI 跑它们；红 = 「该类失败还在」或「又回来了」，两种都要人看。

**验收**：造一个必失败任务（`verify` 恒 `exit 1`），跑两次后池里多一个文件；跑它稳定红。

**坑**：自动生成断言会产出「和当前行为一致」的假绿。另外 `tests/` 是打进镜像的（`COPY tests ./tests`），改完要么 `docker compose build app`，要么 `docker cp` 进去再跑。

**归属**：面板侧。

---

## B10 移动端完整操作

**现状**：`web/` 下只有 13 个页面（`_nav/_side/_talk/approvals/config/deliverables/index/kill/login/monitor/schedule/talk/task.html`），**没有 `graph.html`/`graph.js`——图编辑器（A 单 P3）根本没建**。所以「图编辑器在窄屏是空白」是 P3 的验收项，不是现在的 bug。现有页面在窄屏的适配已经做过：断点 `900/520/520/560`（`web/app.css:175/206/228/241`），没有 390 专用；`pre{max-width:100%;overflow-x:auto}`（`:818`）；全文没有 `overflow-x:hidden`。

**做法**

1. 先做 P3（见 `docs/handoff-a-agent-evolution.md` 附录），再谈窄屏形态——这一条依赖 A 单。
2. 窄屏：节点面板改底部抽屉、属性面板改全屏 sheet，不做左右三栏。
3. 连线在触屏上先做「点源节点 → 点目标节点」，拖拽是增强。
4. 每处改动都用 headless 截图在 390px 复验，并断言 `document.documentElement.scrollWidth === innerWidth`。

**验收**：390px 下能完成「选 3 个块 + 连 2 条边 + 保存 + 运行」全流程。

**坑**：`pre` 不能改 `pre-wrap`（折掉 YAML 缩进）；`body` 不能加 `overflow-x:hidden`（杀 `position:sticky`，`app.css:16`/`:484` 的 header 与工具栏靠它）。

**归属**：面板侧，依赖 A 单 P3。

---

## 优先级建议

| 顺序 | 项 | 归属 | 理由 |
| --- | --- | --- | --- |
| 1 | B1 | bot | 端点已有，只差 schema；收益立即 |
| 2 | **B4** | 面板 | 唯一有真实副作用的项，先把两段确认做出来再开放 |
| 3 | B2 | bot | 让审批闭环在 QQ 里完成 |
| 4 | B5 | 面板 | 六条路由现成，搬一层即可 |
| 5 | B6 / B3 | 面板 / bot | 观测与输入方式，锦上添花 |
| 6 | B7 / B9 | 面板 | 需要 A 单 P1 的校验器与 CI 习惯，放在块化之后 |
| 7 | B8 / B10 | 面板 | 用户量与形态决定，不急；B10 卡在 P3 |

## 共享的操作规范（每条都适用）

- 改 `/v1`：同步 `docs/v1-endpoints.json`，冒烟双向比对会替你抓漏。
- 改行为：加一条冒烟断言（`tests/test_smoke.py` 的块内 `assert`），否则下次重构必回退。
- 提交信息中文、一次一件事；`pii-scan --strict` 必须 Passed。
- 部署：`git fetch && git reset --hard origin/main` → `docker compose up -d --build app` → 冒烟（详见 `docs/deploy-vps.md`）。
