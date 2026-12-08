# 数据面解耦：bot 停止直读库，改走 `/v1`

状态：**前两片已上线**（`app/bot/api_client.py`、页面读事件、上报新鲜度），
其余按本文清单逐步迁。`BOT_DATA_SOURCE=db|v1|auto` 三档在真机上都验过。结构解耦已完成（见 `bot-panel-decouple.md`，该文已移入私有文档仓 `work-as-team-plan-design`），
这份只说**数据**。

## 现状（2026-11-13 实测）

bot 包内 10 个文件、38 处直读 `db.`，`/v1` 调用 0 处（除刚加的客户端）：

| 文件 | 直读次数 | 读的是 |
| --- | --- | --- |
| `app/bot/bot_panel.py` | 7 | `settings`、`events`、白名单 |
| `app/bot/group_settings.py` | 5 | `group_settings` 表 |
| `app/bot/task_push.py` | 5 | 任务、交付物 |
| `app/bot/tasks_entry.py` | 5 | 建任务、查任务、额度 |
| `app/bot/whitelist.py` | 4 | 名单读写 |
| `app/bot/bot_onebot.py` | 3 | 审批、口令 |
| `app/bot/proactive.py` | 3 | 静音、名单 |
| `app/bot/approval_remind.py` | 2 | 待审批任务 |
| `app/bot/health.py` | 2 | `events` 里的 `bot.report` |
| `app/bot/ingress.py` | 2 | 上报时间、事件 |

## 客户端规矩（已写进 `app/bot/api_client.py`）

1. 只用 `/v1`，新代码不许再写 `db.`；`ApiError.code` 用来分支（`404` 没有、`401` 令牌不对）。
2. 3 秒超时、1 次重试；**4xx 是结论**，不重试。
3. 令牌 `SERVICE_TOKEN`，过渡窗口接受 `SERVICE_TOKEN_PREV`；没配令牌时 `/v1` 整体不注册。

## 端点：已全部落地（2026-11-15 核对）

> 下面两张表是当初的缺口清单。**逐条比对 `app/api_v1.py` 与 `docs/v1-endpoints.json` 后确认：22 条路由已全部可用**，
> 形状与当初的建议一致（`source` 字段、`sources` 字段、`actor` 必填都在）。本节保留作为「当时为什么需要它」的记录，
> 不再是待办。

读侧（当初 bot 直读、`/v1` 里没有；现在都已提供）：

| 需要 | 建议形状 | 谁在用 |
| --- | --- | --- |
| 开关与来源 | `GET /v1/bot/settings` → `{"items":[{"key","value","source":"db\|env\|default"}]}` | `/bot` 页、`state()` |
| 白名单 | `GET /v1/bot/whitelist` → `{"qq":[…],"groups":[…],"sources":{…}}` | `/bot` 页、入站闸 |
| 群设置 | `GET /v1/bot/groups` → `{"groups":[{"gid","images","voice","voice_daily","updated_by"}]}` | `/bot` 页、群闸 |

写侧（当初四个写口都直接改库；现在都有 `/v1` 对应路由）：

| 需要 | 建议形状 | 现在谁在写 |
| --- | --- | --- |
| 改开关 | `POST /v1/bot/settings` `{key, value, actor}` | `POST /api/bot/switch` |
| 改白名单 | `POST /v1/bot/whitelist` `{list, action, number, actor}` | `POST /api/bot/whitelist` |
| 改群设置 | `POST /v1/bot/groups` `{gid, images?, voice?, voice_daily?, actor}` | `POST /api/groups` |
| 建任务 | `POST /v1/tasks` `{title, template, budget_usd, created_by}` → `{id, status}` | `tasks_entry.handle()` |
| 取消任务 | `POST /v1/kill` **已有** | `kill.cancel` |

两条扩展也已完成：`GET /v1/events` 支持 `?kind=` 过滤（`health.report()` 只关心 `bot.report`），
`GET /v1/tasks/{id}` 已补 `created_by` 与 `docs`（`task_push` 发交付物要用）。

## 两条口径：已定（2026-11-19）

1. **原子性**：`POST /v1/tasks` 在**一个事务**里「建任务 + 写 `task.created`」，
   bot 不再自己写事件；去重命中时不写第二条、不回放 `event_id`，只返回原任务与那条事件 id。
   实现见 `app/db.py::create_task_with_event`，冒烟里锁了四件事：形状（`{task, event_id, deduped}`）、
   幂等（同标题同 `created_by` 24h 内命中）、终态重建（`cancelled/failed/done` 后同标题可再建）、
   以及去重命中返回**原任务**的 `budget_usd` 与 `event_id`（不是本次请求值）。
2. **额度谁算**：**主系统算，bot 不预检**。三条都在 `create_task_with_event` 里硬拒绝（不截断）：
   - 每人每日按 `created_by` 数滚动 24h **创建**数（`BOT_TASK_DAILY`，取消/失败也算）→ `429 daily_limit`；
   - 全局 `status='queued'` 行数（`BOT_TASK_QUEUE_MAX`）→ `429 queue_full`；
   - 单任务 `budget_usd` 上限（`BOT_TASK_BUDGET_CAP`）→ `400 budget_cap`。

   原子性靠同一连接同一事务 + `pg_advisory_xact_lock(hashtextextended('wat:queue',0))` 与
   `wat:create:<created_by>`，**锁在 count 之前拿**；bot 侧只按 4xx 的 `code` 分支、不重试、不预检。

## 迁移顺序（每步都以「冒烟绿 + 双远端同步」为终点）

1. **读侧**：`bot_panel.recent_events()`（`2b0cfb4`）、`health.report()`（`613085e`）——已完成。
   两处的 `auto` 档都是「先 `/v1`，失败退回直读并记 warning」；真机三档读数一致。
2. **只读页面**：开关/白名单/群设置三个读口。
3. **写侧**：四个写口。写侧迁完才有资格叫「数据面解耦完成」。
4. **任务路径**：`tasks_entry` / `task_push` / `approval_remind`（最后做，事务与额度口径都在这里）。
5. 用 grep 收尾：`grep -rn "\bdb\." app/bot/ | grep -v api_client` 必须为空。

## 为什么先只迁一片

`BOT_DATA_SOURCE=db|v1|auto` 这个开关让每一步都能退回：`auto` 是迁移期的安全网
（先试 `/v1`，失败退回直读并记 warning），`v1` 用来验收「这条真的只走接口了」。
装不下的那天（比如 `/v1` 没注册）页面少一块，但 bot 不会因此瘫掉。
