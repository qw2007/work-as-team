# /v1 契约（面板侧）

> 给 bot 与任何外部程序用的稳定接口。**只增不改**：不改字段名、不改类型、不删端点、
> 不改错误码字符串。要改就加新字段/新端点，旧的一年后删。

## 1. 端点表

| 方法 | 路径 | 用途 | 必填 | 响应顶层键 |
| --- | --- | --- | --- | --- |
| GET | `/v1/health` | 存活与版本 | — | `status` `degraded` `version` |
| GET | `/v1/tasks` | 任务列表（`since_hours` 可选） | — | `tasks` |
| GET | `/v1/tasks/{id}` | 任务详情（含 `docs` 与最近 20 条 `events`） | — | `task` `docs` `events` `gates` `decisions` |
| GET | `/v1/tasks/{id}/docs/{name}` | 一份交接文档正文（text/plain，只认八份） | — | — |
| GET | `/v1/tasks/{id}/docs` | 一次回八份交接文档 `{task_id, docs:{name:text}, missing:[…]}`；任务不存在 404 `task_not_found` | — | — |
| POST | `/v1/tasks` | 建任务（额度/队列/预算同一事务） | `title` | `id` `status` `created_by` |
| GET | `/v1/approvals` | 等审批的任务 | — | `approvals` |
| POST | `/v1/tasks/{id}/approve` \| `/reject` | 审批 | — | `ok` |
| GET | `/v1/kills` | 急停清单，**新→旧**；`active=1`（默认，只回生效中）/`0`（只回已撤）/`-1`（全部）；`limit` 默认 100、上限 500；`target` 过滤；`truncated` 为真说明还有下一页 | `active` `limit` `target` | `kills` `truncated` `limit` |
| POST | `/v1/kill` | 插旗 | `scope` `target` | `cancel_id` `stopped` |
| POST | `/v1/kill/{id}/resume` | **只撤旗**，不动任务状态（v0.4.2 起的行为变更）；`actor` 必填；`also_requeue=true` 才顺带回队（**过渡参数**：v0.5.0 是基线冻结、按约定不改行为，所以这一版不删；删于 0.5.0 之后的第一个 MINOR，牵动面见同目录 `baseline.md` §6） | `actor` [ `also_requeue` ] | `resumed` `already_resumed` `requeued` `cancel_id` |
| POST | `/v1/kill/{id}/requeue` | 把这条旗子停下的任务放回队列（含子树与父任务）。旗子仍生效时 403 `kill_still_active`——先撤旗再回队 | `actor` | `requeued` `cancel_id` |
| GET | `/v1/events` | 增量事件流（`since_id` `limit` `kind`） | — | `events` `next_since_id` |
| POST | `/v1/events` | 写事件（只认 `bot.*` `group.*` `whitelist.*`）；带 `client_id` 时幂等 | `kind` `payload` [ `client_id` ] | `id` [ `duplicate` ] |
| GET | `/v1/bot/state` | bot 开关与来源（**转发给 bot**，形状以 bot 为准，见 §3） | — | `switches` `installed` … |
| GET | `/v1/bot/settings` | 开关快照 | — | `settings` |
| GET | `/v1/bot/whitelist` | 白名单 | — | `qq` `groups` `state` |
| POST | `/v1/bot/whitelist` | 白名单写 | `action` `list` `number` `actor` | `qq` `groups` `source` |
| GET | `/v1/bot/groups` | 群设置 | — | `groups` |
| POST | `/v1/bot/groups` | 群设置写 | `gid` `actor` | 单群状态 |
| POST | `/v1/bot/groups/{gid}/voice-sent` | 记一条语音已发出（计数的**唯一写口**，bot 发完就调） | — | `gid` `used_today` `voice_daily` `left` `degraded` |
| POST | `/v1/bot/settings` | 开关写 | `key` `value` | `ok` |

鉴权：`Authorization: Bearer <SERVICE_TOKEN>`；没配令牌时整个 `/v1` 不注册。

## 2. 错误码

统一形状 `{"code": "...", "message": "..."}`（鉴权失败仍是 `{"detail": ...}`）。

| code | HTTP | 含义 | bot 该说什么 |
| --- | --- | --- | --- |
| `daily_limit` | 429 | 24h 建任务额度用完 | 今天建得太多了，明天再来（额度按滚动 24 小时算） |
| `queue_full` | 429 | 队列满 | 排队的人太多，过一会儿再试 |
| `budget_cap` | 400 | 预算超单任务上限 | 预算超过上限了 |
| `unknown_template` | 400 | 模板不存在 | 没有这个模板 |
| `bad_kind` | 400 | 事件前缀不在白名单 | 内部错误（别把这条给用户看） |
| `bad_payload` | 400 | payload 不是对象 / 含 kind | 内部错误 |
| `bad_list` `bad_action` `bad_number` `bad_actor` | 400 | 白名单形状不对 | 号码格式不对（5–12 位数字） |
| `bad_gid` `bad_value` | 400 | 群设置形状不对 | 这个设置值不合法 |
| `bot_not_installed` | 404 | 这次部署没装 bot | 我这台机器没开 bot |
| `task_not_found` | 404 | 任务号不存在 | 没找到这个任务 |
| `doc_not_found` | 404 | 不是八份交接文档之一 / 还没生成 | 这份交付物还没有 |

## 3. `/v1/bot/*` 的归属与透传

`/v1/bot/*` 不是一类接口，按「谁拥有这份数据」分成三种，行为不同，客户端不要假设它们都转发：

| 端点 | 实现 | 谁是真源 | 失败长什么样 |
| --- | --- | --- | --- |
| `GET /v1/bot/state` | **转发** `GET bot:8010/api/bot/state`（带 `X-Bot-Token`），成功体原样透传 | bot 容器 | bot 挂了 502 `bot_unreachable`；没配 `PANEL_BOT_UPSTREAM` 503 `bot_unconfigured` |
| `GET /v1/bot/settings` | 本地面板读 `settings` 表 + env + 缺省，**不经 bot** | 面板（`settings.snapshot()`） | 不会因 bot 挂而失败 |
| `POST /v1/bot/settings` | 本地面板写库，键必须在显式白名单（`BOT_*` 镜像常量） | 面板 | 400 `bad_key`；成功回 `source`（`库（谁改的）`/`env`/`default`） |
| `GET/POST /v1/bot/whitelist`、`GET/POST /v1/bot/groups` | 本地 `app/bot_store.py`（唯一写者，写后发 `whitelist.change` / `group.setting` 事件） | 面板 | 404 `bot_not_installed`；400 `bad_list`/`bad_action`/`bad_number`/`bad_actor`/`bad_gid`/`bad_value` |

**透传语义只对 `/v1/bot/state` 成立**：`200` 的 body 形状以 bot 为准（面板不加字段、不改名）；非 200 时面板把 body 收敛成
`{"code": ..., "detail": ...}` 再回，`code` 优先用 bot 自己给的，没有才落到词表（`400→bad_value`、`401→unauthorized`、
`503→not_ready`、`502→bot_unreachable`）。

**`/v1/events` 的幂等**：`client_id`（≤64 字符）与 `kind` 一起做部分唯一索引。
重复投递回 `200 {"id": <已有> , "duplicate": true}`，第一次是 `201 {"id": …, "duplicate": false}`。
不带 `client_id` 仍是 at-least-once（每次插入新行，`201`）。

**降级要看得到（`degraded`）**：语音计数在 Redis 里，Redis 不可用时 `used_today` 只能是 0。
这种「不知道」不能当成「没发过」，所以：

| 响应 | 什么时候带 `degraded: true` | `why` |
| --- | --- | --- |
| `POST /v1/bot/groups/{gid}/voice-sent` | 计数没记上（Redis 不可用/超时），但语音已经发出 | `redis_client` / 异常类名 |
| `GET /v1/bot/groups` | 任一行 `used_today` 是降级值；行里也带 `degraded` | — |

面板自己消费时：`degraded` 为真就把这条口径传到 `/health` 的组件里，别在页面上显示成「今天还剩 3 条」。

**为什么白名单/群设置不转发**：这两份状态在每条入站消息上都要读（「谁能进来」），转发会多一跳、还要处理缓存失效；
转发又会在 `app → bot → app` 之间打转（bot 的写口最终落回面板的库）。所以定成「表归面板，`bot_store` 是唯一写者」。

## 4. 变更记录

| 日期 | 加了什么 |
| --- | --- |
| 2026-11-13 | 首版：`/v1` 只读（health/tasks/approvals/events/bot.*） |
| 2026-11-13 | `POST /v1/tasks`、`/v1/tasks/{id}` 的 `docs`/`events`、`/v1/tasks/{id}/docs/{name}`、`since_hours` |
| 2026-11-13 | `GET /v1/tasks/{id}/docs` 批量口（给 bot 的交接 zip 用） |
| 2026-11-13 | 步 0：`GET /v1/kills`、`POST /v1/events`、`POST /v1/bot/whitelist`、`POST /v1/bot/groups` |
| 2026-11-14 | 明确 `/v1/bot/*` 的归属与透传语义（§3）：只有 `state` 转发，其余本地 |
| 2026-11-14 | `POST /v1/bot/groups/{gid}/voice-sent`：语音计数的唯一写口（面板侧实现，bot 不再自己拼 Redis key） |

## 5. 机器可读清单

见 `docs/v1-endpoints.json`；`tests/test_smoke.py` 里有一条断言把它和 FastAPI 的实际路由逐条对比，
契约漂移靠这条断言抓。
