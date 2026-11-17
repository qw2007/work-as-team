# `/v1/tasks` 契约（bot 建任务走这一条）

写这份的原因：`tasks_entry.handle()` 现在把「算额度 → 建任务 → 写 `task.created`」放在
**一个事务**里，拆成 HTTP 后如果两边各算一次额度、各写一次事件，就会出现
「bot 以为建了、库里没有」「双份任务」「限额形同虚设」三种错。
所以先定形状，再写代码。

## 1. 请求与响应

```http
POST /v1/tasks
Authorization: Bearer <SERVICE_TOKEN>
Content-Type: application/json

{"title": "订阅式推送真机验收", "template": "ping", "budget_usd": 0.05,
 "created_by": "qq:100000000", "priority": "normal"}
```

- `title`（必填，1–120 字）
- `template`（必填，必须在 `templates/*.yaml` 里）
- `budget_usd`（可选，缺省由模板决定；超过 `BOT_TASK_BUDGET_CAP` 直接 400）
- `created_by`（必填，形状 `<渠道>:<id>`，例如 `qq:100000000`、`panel:wang.qian`；
  它决定「推给谁」与「算谁的额度」）
- `priority`（可选，`normal` / `high`，缺省 `normal`）

成功：

```json
201 {"task": {"id": 1576, "title": "…", "status": "queued", "stage": null,
              "created_by": "qq:100000000", "budget_usd": "0.0500",
              "created_at": "2026-11-13T20:03:05+08:00"},
     "event_id": 8889}
```

**幂等**：同一 `created_by` + 同一 `title`，30 分钟内重复提交 → 不新建，

```json
200 {"task": {...原任务...}, "deduped": true, "event_id": 8889}
```

## 2. 额度与原子性：都归主系统

一个事务里按顺序做四件事，任何一步失败全部回滚：

1. `used = count_created_by(created_by, hours=24)`；
2. `depth = queue_depth()`；
3. `used >= BOT_TASK_DAILY` → `429 {"code":"daily_limit","limit":5,"used":5}`；
   `depth >= BOT_TASK_QUEUE_MAX` → `429 {"code":"queue_full","max":20}`；
4. `INSERT tasks(...)` + `INSERT events(kind='task.created', task_id=…, actor=created_by)`。

要求实现成 `db.create_task_with_event(...)`：**事务只在这一个函数里**，
`api_v1.py` 只做参数校验与错误码映射，不要在路由里再开事务。

## 3. bot 侧只翻译，不重算

| code | bot 回的话 |
| --- | --- |
| `daily_limit` | 今天已经建了 5 个任务，明天再来 |
| `queue_full` | 队列里还有 20 个，等跑完一批 |
| `budget_cap` | 预算上限 $25，别越线 |
| `unknown_template` | 没有叫 X 的模板 |
| `401` | 服务令牌不对（内部告警，不展示给用户） |
| `404` | 没有这个任务/端点（版本不匹配） |

bot 侧改动（我这边做，同一次提交）：`tasks_entry` 调 `api_client.post("/v1/tasks", …)`，
删掉自己的 `count_created_by` 与 `queue_depth`，把 `code` 映射成上面那几句。
`tasks_entry` 仍负责**确认卡、4 位短码、二级口令**——那是人机交互，不是数据面。

### 3.1 重试口径（2026-11-17 补，幂等上线之后才敢这么写）

| 情况 | bot 怎么办 | 为什么 |
| --- | --- | --- |
| GET 超时 / 5xx | 重发 **1 次**（退避 0.2s） | 读是幂等的，重发没有副作用 |
| POST 超时 / 5xx | **不重发**，除非调用方显式传 `idempotent=True` | `/v1/bot/groups/{gid}/voice-sent` 是自增的：重发就是多记一条配额，错得无声 |
| `POST /v1/tasks` | 传 `idempotent=True` | 服务端按 `created_by` + 归一化标题 30 分钟去重（`abb3445` 起还排除终态），重发安全 |
| 4xx（含 401/403/404/429） | **任何方法都不重发**，按 `code` 翻人话 | 4xx 是结论，不是暂时失败 |
| 401/403 且配了 `SERVICE_TOKEN_PREV` | **换那把令牌再打一次**（不算重试） | 轮换窗口里旧令牌还没失效；5xx 时换令牌只会把一次故障放大成两次请求 |

实现位置：`app/bot/api_client.py` 的 `request()` / `_attempt()` / `post(..., idempotent=)`。
冒烟「重试口径」那节钉住五条：GET 两次、默认 POST 一次、`idempotent=True` 两次、
幂等 POST 遇 429 仍一次、401 换到 `PREV` 令牌。

## 4. 还没定的（写进这里，避免又被忘掉）

- 去重命中时 `event_id` 回什么：契约 §1 写原事件 id，实现回 `null`（`app/db.py`）。
  建议回原任务那条 `task.created` 的 id；若坚持 `null`，契约要写明「这次没有新事件」。
- 去重命中时的 `budget_usd`：实现回的是**本次请求传的值**，不是库里那条的预算——
  同一标题换个预算再来，返回体就写了个不存在的事实。应按命中的行取真实值。
- `POST /v1/tasks` 是否接受「模板参数覆盖」（现在 `tasks_entry` 会让用户改预算）。
- 取消/重跑是否也要 `/v1` 版本（`POST /v1/kill` 已有，重跑没有）。
- `docs` 字段：`task_push` 发交付物要用，等 `/v1/tasks/{id}` 补。
