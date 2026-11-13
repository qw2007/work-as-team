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
| GET | `/v1/kills` | 急停清单（`active` `limit`） | — | `kills` |
| POST | `/v1/kill` | 插旗 | `scope` `target` | `cancel_id` `stopped` |
| POST | `/v1/kill/{id}/resume` | 撤销 | — | `changed` |
| GET | `/v1/events` | 增量事件流（`since_id` `limit` `kind`） | — | `events` `next_since_id` |
| POST | `/v1/events` | 写事件（只认 `bot.*` `group.*` `whitelist.*`） | `kind` `payload` | `id` |
| GET | `/v1/bot/state` | bot 开关与来源 | — | `switches` `installed` |
| GET | `/v1/bot/settings` | 开关快照 | — | `settings` |
| GET | `/v1/bot/whitelist` | 白名单 | — | `qq` `groups` `state` |
| POST | `/v1/bot/whitelist` | 白名单写 | `action` `list` `number` `actor` | `qq` `groups` `source` |
| GET | `/v1/bot/groups` | 群设置 | — | `groups` |
| POST | `/v1/bot/groups` | 群设置写 | `gid` `actor` | 单群状态 |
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

## 3. 变更记录

| 日期 | 加了什么 |
| --- | --- |
| 2026-11-13 | 首版：`/v1` 只读（health/tasks/approvals/events/bot.*） |
| 2026-11-13 | `POST /v1/tasks`、`/v1/tasks/{id}` 的 `docs`/`events`、`/v1/tasks/{id}/docs/{name}`、`since_hours` |
| 2026-11-13 | `GET /v1/tasks/{id}/docs` 批量口（给 bot 的交接 zip 用） |
| 2026-11-13 | 步 0：`GET /v1/kills`、`POST /v1/events`、`POST /v1/bot/whitelist`、`POST /v1/bot/groups` |

## 4. 机器可读清单

见 `docs/v1-endpoints.json`；`tests/test_smoke.py` 里有一条断言把它和 FastAPI 的实际路由逐条对比，
契约漂移靠这条断言抓。
