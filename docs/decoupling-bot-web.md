# bot 与页面解耦：现状、契约与迁移

> 目标：bot、网页、脚本都只是**核心服务的客户端**，彼此之间不再互相 import、不再直接读库。
> 这份文书分成两半：§7 是给 bot 侧改的清单，§8 是我这边要改的；谁都不许越界改对方的文件。

## 1. 一句话

现在 bot 有**三条腿**：`from . import db`（直接读库）、`api.get("/api/...")`（HTTP 调 web）、`napcat`（发消息）。
第一条和第二条要合并成一条：**只走版本化 HTTP 契约**。

## 2. 现状（实测，带行号）

| 耦合点 | 位置 | 性质 |
| --- | --- | --- |
| 直接查库拿待审批 | `app/bot_onebot.py:465` `db.waiting_tasks()`（注释明说「不走 /api/approvals」） | 破坏性：bot 读的是表结构 |
| 局部 import | `app/bot_onebot.py:457`、`:485` `from .tasks_entry import approval_code` | 破坏性：改函数名就断 |
| HTTP 只读 | `:635` `/api/tasks?limit=5`、`:664` `/api/monitor`、`:686` `/api/task/{id}`、`:703` `/api/backup` | 良性的，但用的是**页面同名**端点 |
| HTTP 写 | `:743` `/api/task/{id}/approve`、`:754` `/api/kill`、`:774` `/api/kill/{cancel_id}/resume` | 同上，且没有服务身份 |
| 推送 | `app/task_push.py:131` 走 `NAPCAT_API_URL` | bot 自己的腿，保留 |
| 客户端封装 | `app/bot_onebot.py:828` `def get(self, path)`、`:831` `def post(...)` | 就是它指向 8010 |

结论：**bot 与页面共用同一批 `/api/*`，且 bot 还额外穿透到库**。页面改字段，bot 跟着坏；表结构改，bot 也坏。

## 3. 目标架构

```
        ┌──────────────┐
        │  core (app)  │  只做业务与数据，唯一有数据库凭据的东西
        └──────┬───────┘
      /v1 (契约)      /api (页面专用，随时可改)
        ┌──┴───┐        ┌──┴───┐
      bot    scripts   web 页面（服务端渲染 + 同源 fetch）
```

- **`/v1/*`：给程序和 bot 用**，字段只增不改，改要升版本（`/v2`）。鉴权用服务令牌。
- **`/api/*`：给页面用**，跟着页面走，允许随时改；只认同源会话 cookie。
- bot 与 web 之间**零依赖**：谁不部署，另一个都能跑。

## 4. 契约 v1（bot 需要的全集，先于代码冻结）

| 方法 | 路径 | 用途 | 返回要点 |
| --- | --- | --- | --- |
| GET | `/v1/tasks?status=&limit=` | 队列摘要 | `{tasks:[{id,title,status,stage,spent_usd}]}` |
| GET | `/v1/tasks/{id}` | 任务详情 | `{task, runs, artifacts, gates, decisions}`（**只读快照**，字段只增） |
| GET | `/v1/approvals` | 待审批 | `{approvals:[{task_id, stage, gate, code, asked_at}]}` |
| POST | `/v1/tasks/{id}/approve` | 批准 | body `{actor, note}`；幂等 |
| POST | `/v1/tasks/{id}/reject` | 驳回 | 同上 |
| POST | `/v1/kill` | 急停 | body `{scope, target, actor, reason}` |
| POST | `/v1/kill/{cancel_id}/resume` | 恢复 | body `{actor, reason}` |
| GET | `/v1/health` | 自检 | `{status, degraded[], version, components}` |
| GET | `/v1/events?since_id=` | 增量事件（可选，替代轮询） | `{events:[{id,kind,task_id,ts,payload}]}` |
| GET | `/v1/schedules` | 日程列表 | `{schedules:[...]}` |

规则：
1. **字段只增不删不改名**；删改走 `/v2`，`v1` 至少保留一个发布周期。
2. 所有写操作必须带 `actor`（账本里要写「谁决定的」），并在返回里回显 `acted_at`。
3. 错误统一 `{error:{code, message}}`，`code` 是稳定字符串（`task_not_found` / `not_waiting` / `kill_exists` …），**bot 按 code 分支，不解析 message**。
4. 时间一律 ISO8601 带时区；金额一律十进制字符串（`"0.0317"`），不要 float。

## 5. 鉴权

- 新增服务令牌 `SERVICE_TOKEN`（`.env`，随机 32 字节），bot 请求带 `Authorization: Bearer <token>`。
- `/v1/*` 只认服务令牌，不认会话 cookie；`/api/*` 只认同源 cookie，不认服务令牌。两条路互不降级。
- 令牌轮换：双令牌并存一个窗口（`SERVICE_TOKEN` + `SERVICE_TOKEN_PREV`），旧令牌过期后删。

## 6. 迁移五步（每步都能单独回滚）

1. **加而不删**：`/v1/*` 上线（内部先转发到现有实现），`/api/*` 一行不动。
2. bot 切读：`db.waiting_tasks()` → `GET /v1/approvals`；`from .tasks_entry import approval_code` → 用返回里的 `code`。
3. bot 切写：approve/reject/kill/resume 改 `/v1/*`，带令牌。
4. 收口：删掉 bot 里的 `from . import db`；`/api/*` 不再保证兼容 bot。
5. 观察一个发布周期后，才允许删 `/api/*` 里 bot 用过的旧字段（页面自己用不到的先删）。

回滚：每步只涉及一侧；bot 回滚 = 换回旧版镜像，`/v1` 留着不影响页面。

## 7. bot 侧要改的（清单，给 bot 作者）

- [ ] `app/bot_onebot.py:465` 不再调 `db.waiting_tasks()`，改 `GET /v1/approvals`。
- [ ] `:457`、`:485` 去掉 `from .tasks_entry import approval_code`，直接用 `/v1/approvals` 返回的 `code`。
- [ ] `:635–:781` 的 `api.get/post` 路径统一前缀改 `/v1`，并加 `Authorization` 头。
- [ ] `:828` 的客户端封装加超时（3s）与重试（1 次），失败时按 `error.code` 回话术。
- [ ] 断言：`grep -n "from \. import db\|from \.tasks_entry" app/bot_*.py` 必须为空。
- [ ] 冒烟里新增「bot 只依赖 /v1」的静态检查（字符串级即可）。

## 8. 我这边要改的（§8 由我实现）

- [ ] `app/main.py` 新增 `/v1` 路由（实现复用现有函数，只做序列化与鉴权）。
- [ ] 中间件：`/v1` 只认 `Authorization`；`/api` 只认 cookie。
- [ ] `SERVICE_TOKEN` / `SERVICE_TOKEN_PREV` 进 `.env.example` 与 `docs/deploy-vps.md`。
- [ ] 冒烟：`/v1/approvals` 字段稳定、服务令牌缺失 401、`/api/approvals` 不认服务令牌。
- [ ] 文档：本文 §4 与实现绑死，改契约先改这里。

## 9. 验收判据

1. `grep -rn "from \. import db" app/bot_*.py` 无输出。
2. 停掉 web 页面进程（只留 core 与 bot），bot 的「查队列 / 批准 / 急停 / 恢复」四条命令全部可用。
3. 停掉 bot，页面所有功能不受影响。
4. `/v1/tasks/{id}` 的返回在 web 页面重排后仍不变（用同一份 JSON 快照做 diff）。

## 10. 风险

- **双写窗口**：迁移期间 bot 既读新接口又写旧接口时，批准可能落两次 → 写操作在 `/v1` 里做幂等（同 `task_id+stage+actor` 5 秒内只生效一次）。
- **令牌泄漏**：服务令牌等于全权；只放 `.env`，不进日志、不进对话。
- **事件流**：`/v1/events` 是可选优化，没做之前 bot 继续轮询，不阻塞解耦。

## 11. 与 `docs/bot-panel-decouple.md` 的接头（2026-11-12 回应）

那份解的是**归属与存在性**（谁的页面、不装 bot 时怎么不存在），这份解的是**数据面**（bot 到库/页面的连接只走 `/v1`）。两根轴不冲突：本文件 §7 的「bot 不许 `from . import db`」被对方采纳，对方补的三件事（导航片段、`/bot` 404、二维码取图）我这边接收。

### 11.1 `nav_items()` 的签名与注册

```python
# app/nav.py（面板提供机制）
Provider = Callable[[], dict | None]        # 返回 None = 这个功能没装

_PROVIDERS: list[Provider] = []

def register(provider: Provider) -> None: ...
def items() -> list[dict]:
    """把每个 provider 调一次，丢掉 None，按 order 排序后返回。"""
```

每项形状固定：

```python
{"href": "/bot", "label": "Bot", "order": 90}
```

规则：

- **提供商只给数据，不拼 HTML**；`label` 是纯文本，`href` 是站内绝对路径。
- `order` 小的在前（总览 10、审批 20、监控 30、急停 40、交付物 50、日程 60、配置 70、Bot 90）。
- 主 app 在模板上下文里注入 `nav_items=nav.items()`；`web/_nav.html` 只做一件事：`{% for it in nav_items %}`。
- 注册在 `app/main.py` 里一行：`if bot.enabled(): nav.register(bot.nav)`；`bot` 目录不存在时这行写在 try 里，主系统不 import bot 的其余部分。
- 验收：`grep -c '<nav' web/*.html` 只剩 `_nav.html` 一处；`BOT_ENABLED=0` 时 `/bot` 404 且导航无此项。

### 11.2 `/bot` 用现有登录，不单开角色

沿用 `require_user`（与 `/groups` 一致）。理由：这套系统是单用户自用，多一个角色等于多一处「谁能看」的判断，而它今天只有一个人；等真有第二个人再谈角色，届时 `/bot` 会自然归到「管理员」组里。

明确一条：**`/v1/*` 不认 cookie，`/api/*` 与页面不认服务令牌**——两条门互不降级，`/bot` 页面因此永远只对登录会话开放。

### 11.3 加 `GET /v1/bot/state`

加。形状：

```json
{
  "enabled": true,
  "switches": [
    {"key": "BOT_MUTE_UNTIL", "value": "", "source": "env|db|default", "default": "", "restart_required": false}
  ],
  "napcat": {"online": true, "self_id": "100000001", "at": "2026-11-12T21:40:11+08:00"},
  "whitelist": {"qq": 3, "groups": 1},
  "recent": [{"id": 1234, "kind": "bot.message", "ts": "...", "payload": {}}]
}
```

- `source` 三值：`db`（面板改过）/`env`（`.env` 里有）/`default`（代码缺省）。
- `restart_required`：`true` 的键在页面上必须显示「改了要重启」，且 B 步只允许改 `false` 的那批。
- 只读；写走 `POST /v1/bot/*`（对方 B 步的三个动作：`/v1/whitelist`、`/v1/groups/settings`、`/v1/bot/mute`）。

### 11.4 对方 §8 问的其他几点

- **改导航机制碰哪些模板**：`web/` 下 9 个模板的 `<nav>` 段落；改完的验收命令在 11.1。
- **页面壳**：bot 页面沿用现有 `<header>/<main>/<style>`；主 app 上下文已提供 `version`、`pulse`、`app.css`，不需要额外机制。
- **「面板不依赖 bot」的断言**：`grep -rn "from \.bot\|import bot" app/ web/` 无输出；`BOT_ENABLED=0` 下 `python -c "import app.main"` 通过；`/bot` 返回 404。
- **监控页要不要露 bot 状态**：不露（同意对方——两处真相会更难查）；`/health` 里保留 `napcat/bot` 组件，那是给巡检用的，不是给人看的第二块面板。
### 11.5 三条拍板的成立条件（2026-11-12 定稿）

**① `BOT_ENABLED` 拆两层，别做成自锁开关**

| 层 | 由谁决定 | 后果 |
| --- | --- | --- |
| 存在性（这个部署有没有 bot） | 部署形态：compose 有没有 `profile: bot` / `NAPCAT_*` 是否配了 | 决定 `/bot` 是否 404 |
| 运行开关（现在开不开） | `settings.BOT_ENABLED`（env 兜底） | 页面永远可达，显示「已停用」+ 启用按钮 |

- 只装不装由部署决定之后，「点了停用再也点不回来」这件事从设计上就不存在。
- 若坚持单开关：`BOT_ENABLED` 必须同时进 `app/settings.py` 的 `WHITELIST`，让 `/config` 能改回来；否则不允许只放在 `/bot`。
- **缓存**：`group_settings` 的 `CACHE_TTL_S=300` 不能照抄。`BOT_ENABLED` 写入即失效（读完走库、写后 `invalidate()`），否则「点了停用还在回消息」比不生效更可疑。

**② `/groups` → `/bot`，302 不是 301**

- 302：今天只有 GET，不缓存、可改主意；301 会被浏览器记死。
- `/api/groups` A 步保留（`/bot` 的群设置段要用）；B 步改 `/api/bot/groups`，旧名留 GET/POST 转发别名，B 步验收后删。
- 导航里「群设置」在 A 步就消失：9 个模板的 `<nav>` 收成 `_nav.html`，群设置作为 `/bot#groups` 出现在 bot 自己贡献的那一项里；`web/groups.html` 的内容进 `/bot`，文件 B 步删。
- 判据一条：`grep -c '<nav' web/*.html` 必须是 1。

**③ bus 两后端、一个接口**

```python
publish(kind: str, payload: dict) -> int | None   # 先落 events 拿到 id，再派发
# 后端 inproc：进程内订阅者同步收（今天用这条）
# 后端 poll  ：订阅者按 since_id 拉 /v1/events（拆容器那天切，调用方不改）
```

- **先落表再派发**：`db.add_event()` 返回 id；派发失败只 log，绝不让主流程挂。
- 订阅方自己记游标（`wat:bot:events:cursor`），按 id 去重（bus 与轮询可能重放）。
- 不成立的条件要写清：inproc 只在「生产者与 bot 同进程」成立——今天成立（`WORKER_THREADS` 同进程 + `task_push.push` 九个调用点全在 `app/worker.py`），C 步拆容器时切 poll。

**④ 事件表保留（我的一处修正）**

同意 30 天 + payload 上限，但**审计类事件不参与 30 天裁剪**：

- 30 天：`bot.*`、`group.*`、`llm.*`、`stage.tool`（量大、可重放）。
- 180 天：`stage.pass`、`stage.fail`、`stage.verify`、`decision`、`policy`、`planner.plan`、`task.depends.abandoned`（这些是「为什么这么判」的证据，页面与复盘都要用）。
- payload 上限 2 KB：**超了截断并写 `payload_truncated: true`**，不要静默丢弃——否则页面会显示半截证据却看不出来。`stage.verify` 的输出尾巴单独保留（它是失败理由的唯一来源）。

## 补记（2026-11-13）：`/api` 的「只认 cookie」有一条例外

`app/auth.py:48` 的 `LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}` 把回环地址当成**没有身份层**：
命令行、`scripts/`、worker 自己调 `/api/*` 都不带 cookie 也能过。

所以「`/api` 只认 cookie」的准确说法是：**外部只认 cookie，本机回环不认任何凭据**。
这带来两个后果：

1. 「bot 走 `/v1`」在当前形态下是**契约选择**，不是安全强制——bot 与 app 同机时，它走 `/api` 也能过。
   等 bot 拆到别的容器/机器（C 步），这条才变成硬约束。
2. 反过来说，`/v1` 的令牌门不是给回环用的，它挡的是「将来跑在别处、或者被转发出去」的调用。
   所以 `/v1` 的验收要在**非回环**路径上做（或至少断言「不带令牌 401」在 127.0.0.1 上也成立——
   实测是成立的：`/v1` 与 `/api` 是两条独立中间件，回环白名单只挂在 `/api` 那条）。