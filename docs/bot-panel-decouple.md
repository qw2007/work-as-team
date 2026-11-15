# bot 与页面解耦：一份实现文书（2026-11-12）

> 这是 **bot 线**出的那一份。面板线出的那份请按第 8 节「给面板线的对接口」写，
> 两份对照着看才算方案齐。
> 前身：`docs/bot-backlog.md` 第 15 条（只读页 / 可写 / 拆包三步）、
> `docs/persona-boundary.md`（人格与记忆已经按「接口保留、产品合并」拆过一轮，本文件沿用同一套思路）。

## 1. 一页结论

**目标**：bot 的开关、NapCat 登录态与二维码、群设置、白名单，不再散落在主面板与 `.env` 里，
而是集中到一个**跟 bot 一起存在**的页面：能装 bot 就有这个页面，不装 bot 就访问不到（404，不是藏起来）。

**做法**（三步，每步都可独立上线、可独立回滚）：

| 步 | 内容 | 产出 | 回滚 |
|---|---|---|---|
| A | 只读页：开关清单 + NapCat 登录态/二维码 + 最近事件 | 一个页面、零写操作 | 删路由注册一行 |
| B | 可写：只放「改了立刻生效」的开关（白名单、群设置、静音），重签必须二次确认 | 写操作 + 审计 | 关一个 feature 开关 |
| C | 拆包：bot 相关路由/模板/模块收进 `bot/`，主系统只留一行注册 | 目录级隔离 | 换回旧 import |

**不做什么**（写清是为了以后别偷偷加）：
不做前端框架、不新增表（白名单已进 `settings`、群设置已有 `group_settings`）、
页面里不放任何 token、不允许「点一下就重启 NapCat」这种无确认操作。

**为什么不是「把现有页面挪走」**：主面板是任务流水线的主界面，bot 是外挂通道；
真正的解耦点是**路由注册**与**导航片段**，不是目录搬家。先让「装了才有」成立，再谈搬文件。

## 2. 现状盘点（2026-11-12 实测）

### 2.1 bot 侧代码量

`app/` 下 16 个文件 ≈ 4.9k 行：

| 文件 | 行 | 归属 |
|---|---|---|
| `bot_chat.py` | 857 | 纯 bot（聊天/命令/戳/限速/换窗入口） |
| `bot_onebot.py` | 922 | 纯 bot（上报解析、发送、段、上传、白名单判断） |
| `bot_media.py` | 600 | 纯 bot（看图/语音/文件） |
| `bot_segments.py` | 187 | 纯 bot（段与标记） |
| `tasks_entry.py` | 340 | 边界：用 bot 通道建任务（写 `tasks` 表） |
| `proactive.py` | 413 | 边界：到点主动开口（读任务、读承诺） |
| `group_gate.py` / `group_settings.py` / `group_state.py` | 102/197/84 | 纯 bot |
| `brain.py` | 227 | 纯 bot（brain sidecar 的客户端） |
| `debounce.py` / `stickers.py` | 112/198 | 纯 bot |
| `whitelist.py` | 176 | 边界：bot 读口，但白名单决定「谁能进来」 |
| `approval_remind.py` | 95 | 边界：读 `db.waiting_tasks()`，走 bot 通道提醒 |
| `task_push.py` | 259 | **跨线**：worker/monitor 调它，它再走 bot 通道 |
| `alerts.py` | 122 | **跨线**：webhook/qq 告警，不依赖 bot 页面 |

`task_push.py` 与 `alerts.py` 是「主系统会调用、bot 负责送达」的两块，
拆包时**留在主系统**（放在 `bot/` 里会让主系统反向依赖 bot）。

### 2.2 页面侧

- 10 个模板在 `web/`；**导航是手抄的**：`<nav>` 出现在 9 个模板的固定行
  （`index.html:18`、`approvals.html:22`、`monitor.html:23`、`kill.html:25`、
  `deliverables.html:24`、`schedule.html:12`、`config.html:25`、`groups.html:12`、`task.html:12`），
  每份都是同一串 `<a>`，新增一项要改 9 处——这就是「装了 bot 才显示」今天做不了的原因。
- 先例：`app/main.py:2288` 起是 `/groups` 页与 `/api/groups`（`group_settings` 单表），
  它已经是「一个功能的页面 + 自己的 API」，**不是**跟着 bot 开关走的。
- 面板「配置」页只认 `app/settings.py` 的 `WHITELIST`（系统键 `INTAKE_*`/`SUBMIT_*`/`DAILY_*`）；
  **bot 的开关一个都没进面板**，现在改一个开关的路径是：SSH → 改 `.env` → `--force-recreate app`。

### 2.3 与 bot 相关的路由（今天散在 `app/main.py`）

| 路由 | 行 | 性质 |
|---|---|---|
| `POST /api/bot/onebot` | 上报入口 | 唯一外部入站，必须留 |
| `GET /groups` + `GET/POST /api/groups` | 2288 起 | 群设置页（bot 的，但挂在主面板） |
| `GET /health` 的 bot 组件 | 1016–1028 | `napcat`/`memory`/`digest`/`stt`/`gsv`/`bot` 六个 |
| `GET /api/monitor` | 监控 | 含 bot 额度（`limits`）、最后上报时间 |

## 3. 边界：谁拥有什么

| 东西 | 拥有者 | 说明 |
|---|---|---|
| QQ 通道（NapCat/brain/stt/gsv 容器） | bot（compose `profile: bot`） | 不装 bot 时这些服务根本不起 |
| bot 的页面与 API（本文件 A/B 步） | bot | 由 `bot/` 提供路由与模板 |
| 导航栏 | **面板**（壳），内容由各功能提供 | 面板提供 `nav` 片段机制，bot 贡献一项 |
| `settings` 表 | 主系统 | bot 只在 `BOT_*` 键名空间里写 |
| `group_settings` 表 | bot | 面板只读展示 |
| `events` 表 | 主系统 | bot 写 `kind` 前缀 `bot.*`/`group.*`/`whitelist.*`/`task.*` |
| `task_push.py` / `alerts.py` | 主系统 | 它们**调用** bot 通道，方向是「主系统 → bot」 |
| `tasks` / `submissions` | 主系统 | bot 只通过既有函数写，不直连 SQL |

一句话：**bot 可以依赖主系统（db/settings/registry），主系统不许反向依赖 bot。**
今天这条已经被破过一次：`task_push.py` 在主系统里 `import bot_onebot`——拆包里要把它挪到 `bot/` 的边界内，
由主系统发事件、bot 监听（见 5.3）。

## 4. 契约（三个入口，写死这三个就够）

### 4.1 路由注册（存在性跟路由走）

```python
# bot/__init__.py
def enabled() -> bool:            # BOT_ENABLED 且 napcat 配置存在
def router() -> APIRouter:        # 前缀 /bot，含页面与 /api/bot/*
def nav() -> dict | None:         # {"href": "bot", "label": "Bot"}
def health() -> dict              # 供主 /health 合并的组件
```

主 app：`if bot.enabled(): app.include_router(bot.router())`。
**不装 bot 时 `/bot` 就是 404**——不是前端隐藏，因为隐藏会被 URL 直接绕过去。

### 4.2 导航片段（面板提供机制，bot 提供内容）

面板把 9 处手抄的 `<nav>` 换成一次 include（`{{ nav_html }}` 或 Jinja 的
`{% include "_nav.html" %}`），`_nav.html` 里按 `nav_items()` 渲染。
`nav_items()` 由主系统汇总各功能（含 bot 的 `nav()`），**bot 不自己拼 HTML**。

验收：`grep -c '<nav' web/*.html` 只剩 1 处（`_nav.html` 自己）。

**拆成独立容器之后（2026-11-13 定，取第 1 种）**：`/bot` 由 bot 容器自己渲染，**不再 include 面板的
`_nav.html`**——那是面板的文件，跨容器读不到；也不要让 nginx 用 `sub_filter` 注入导航（脆，
改一次模板就要调一次正则）。bot 自己维护一份极简导航：

- 页面头部只放一个 **`← 面板`** 链接（指向 `/`）加页内锚点（`#channel`、`#groups`、`#events`）；
- 全站的「同一张脸」靠**共享 `app.css` 的类名与配色**，不靠同一份 HTML——浏览器请求 `/app.css`
  仍由面板提供，所以样式不会分叉；
- 面板的 `nav_items()` 里仍然保留 `Bot` 这一项（`order 90`），它指向 `/bot`，被反代到 bot 容器。

这样两边改样式/改页面布局互不阻塞，正好是「不涉及库时可以并行修改」的前提。

### 4.3 数据键名空间

- `settings`：bot 只写 `BOT_*`（白名单已经这么做了：`BOT_ALLOWED_QQ`/`BOT_ALLOWED_GROUPS`）；
- `events.kind`：bot 只写 `bot.*`、`group.*`、`whitelist.*`、`task.*`；
- 页面读的状态一律走 `/api/bot/state` 一个聚合接口（开关清单带 `source: env|db`、默认值、
  **改了要不要重启**），而不是页面去点一堆小接口。

## 5. 三步的细活

### 5.1 A 步（只读，约半天）

页面三块：

1. **开关清单**：键名、当前值、来源（`env` / `库`）、默认值、`改了要不要重启`。
   值从 `app/config.py` + `settings` 拼，**只读**。
2. **NapCat 登录态与二维码**：调 `get_login_info` 判断在不在；不在就给码。
   取码两条路：短期用 app 已握的 `docker.sock`（**注意**：`sandboxd` 上线后 app 已经不挂它了，
   所以这条要改成让 `sandboxd` 或宿主脚本代取），长期改成共享卷 `napcat/cache`。
   页面只展示 `<img>`（数据来自 API），不落任何 token。
3. **最近事件**：`events` 里 `kind like 'bot.%' or 'group.%'` 最近 20 条。

验收：不装 bot（`BOT_ENABLED=0`）时 `/bot` 返回 404、导航里没有这一项；
装了之后能看到上面三块，且**页面没有任何写操作按钮**。

### 5.2 B 步（可写，约一天）

只放三类：

- 白名单（复用现成的 `app/whitelist.py`，写 `settings` + `events`，不能删自己、不能清空私聊）；
- 群设置（复用 `group_settings.set()`，`via="panel"`）；
- 静音/免打扰（写 `BOT_MUTE_UNTIL`，页面显示倒计时）。

重签 NapCat = **重启容器**，必须二次确认（输入群号或点两次），并在确认框里写明
「会掉线 → 要重新扫码」。**不做**「一键轮换 token」（那会牵连两个容器与扫码窗口）。

验收：每条写操作在 `events` 里留一条（`actor` 是登录用户）；写不进制时页面显示原因而不是静默失败。

### 5.3 C 步（拆包，约两天）

```
bot/
  __init__.py        # enabled/ router()/ nav()/ health()
  api.py             # /api/bot/*
  pages.py           # /bot 页面
  templates/bot.html
  chat.py media.py onebot.py segments.py debounce.py stickers.py
  group_gate.py group_settings.py group_state.py
  brain.py whitelist.py
  entry.py           # 原 tasks_entry.py（建任务入口）
  proactive.py       # 到点开口
  push.py            # 主系统事件 → bot 通道（把 task_push 里「发」的那半拿过来）
```

- 主系统留 `task_push.py` 的**事件产生**部分，发送部分挪到 `bot/push.py`；
  接口：`bus.emit("task.done", {...})`，bot 订阅。没有订阅者（没装 bot）时事件直接丢弃。
- `alerts.py` 留在主系统，`qq` 渠道的实现挪进 `bot/`（主系统通过 `bus` 或可选 import 调用）。
- `docker-compose.yml`：bot 相关服务已在 `profile: bot`；C 步只额外确认 `app` 不因拆包改变依赖方向。

验收：`grep -rn "from .bot\|import bot" app/` 在主系统模块里为空（`bot/` 自己可以有）；
`python -c "import app.main"` 在 `BOT_ENABLED=0` 下通过。

### 5.4 拆进程的五步（2026-11-13 追加，A/B/C 之后的目标形态）

A/B/C 做完之后「代码归属」已经分开，但还在同一个进程里。要让两边**完全独立可用、且不碰库时能并行改**，
还需要把 bot 变成独立容器。步 0 的端点清单在 [`v1-step0-plan.md`](v1-step0-plan.md)，这里是全貌：

| 步 | 谁做 | 做什么 | 结束时的判据 |
| --- | --- | --- | --- |
| 0 | 面板线 | 补 `GET /v1/kills`、`POST /v1/events`、`POST /v1/bot/whitelist`、`POST /v1/bot/groups` + 契约文件 | 四个端点真机可用；`docs/v1-endpoints.json` 两边自检一致 |
| 1 | 面板线 + 我 | bot 主入口挪成独立容器（`bot/` 包 + `python -m bot`），面板加反代 | 浏览器 `/bot` 由 bot 容器渲染；面板 `/` 各页与 bot 互不影响 |
| 2 | 我 | NapCat 的 `httpClients.url` 直连 bot 容器 | 不经过面板也能收消息（这一步会掉登录态、要扫码） |
| 3 | 我 | bot 去掉 `db` 依赖（先读侧后写侧），运行态挪 Redis/文件 | `grep -rn "from app import db\|from .. import db" bot/` 为空 |
| 4 | 面板线 | 面板删掉对 `app.bot` 的 import，只经 `/v1` 交互 | `grep -rn "app\.bot" app/` 为空（除 `/v1/bot/state` 的探测） |

**反代映射（步 1 的唯一配置项）**：

```
/bot            → bot:8010/bot
/api/bot/       → bot:8010/api/bot/     # 页面自己的 XHR（state/switch/whitelist/mute/napcat-qr）
```

- `/app.css` **不由 bot 提供**，仍由面板给——共享外观靠这一个文件，不靠模板。
- `/api/bot/onebot`（NapCat 上报）**不进反代**：步 2 之后 NapCat 直接打 bot 容器；现在它靠
  `X-Bot-Token` 鉴权，暴露在公网也不可怕，但没有理由多开一个入口。
- 导航按 §4.2 定下的**第 1 种**：bot 自己维护「← 面板」链接与页内锚点，面板 `nav_items()`
  里保留 `Bot` 一项指向 `/bot`。

**数据归属（步 3 之后的边界）**：

| 数据 | 归谁 | bot 怎么拿 |
| --- | --- | --- |
| tasks / approvals / schedules / events / settings / group_settings | 面板（只有它能改 schema） | 只走 `/v1`，**不持数据库凭据** |
| 群唤醒态、静默、连发窗口、去重键、事件游标 | bot | 自己的 Redis 前缀 |
| 承诺账本、人格、记忆 | bot | 自己的文件 |

「不持数据库凭据」是这套方案的安全绳：schema 一改，bot 拿到的是 404/400 而不是静默算错。

## 6. 验收清单（每步都要全绿）

- 冒烟新增：`/bot` 路由存在性与 `BOT_ENABLED=0` 下 404 的断言；`grep -c '<nav' web/*.html == 1`；
  bot 页面不含 `token`/`Bearer` 字样；`bot/` 不被主系统 import（C 步）。
- 真机：关掉 bot profile 起一次（`docker compose --profile bot stop napcat brain stt gsv`），
  主面板一切正常、`/bot` 404；打开后 `/bot` 能看到登录态。
- 反向漂移：把 `enabled()` 改成永远 `True` → 冒烟必须红（证明它真的按配置走）。

## 7. 风险

| 风险 | 处置 |
|---|---|
| 二维码取图依赖 `docker.sock`，而 app 已经不挂了 | 短期让 `sandboxd` 代取（它本来就有套接字），或宿主 cron 写共享卷 |
| 页面能改开关 = 新攻击面 | 只放「立即生效」的项；重签要二次确认；所有写操作落 `events` |
| 拆包动 4.9k 行，容易出「碰一下就坏」 | 先 A/B（纯新增），C 步拆完立刻跑 `tests/e2e_sandbox.py` + 冒烟 + 一条真机聊天 |
| 多会话共用工作树（本仓库现状） | 按 hunk 挑自己的改动；拆包期间一次只做一件事 |

## 8. 给面板线的对接口（他们要交付什么）

1. **导航片段机制**：9 处 `<nav>` 抽成一个 include，`nav_items()` 由谁汇总、怎么注册（给个函数签名）。
2. **页面壳**：bot 页面沿用现有 `<header>/<main>/<style>` 结构，需要面板提供什么（`version`、`pulse`、`app.css`）。
3. **权限**：`/bot` 走现有登录（`require_user`），还是要单独的角色？我们默认**沿用现有登录**。
4. **只读展示**：bot 的状态在「监控」页要不要也露一条（我们建议不露，避免两处真相）。
5. 他们那份文书里请写明：改导航机制会碰哪些模板、验收命令、以及「面板不依赖 bot」的断言怎么写。

## 8.5 两份文书怎么对齐（2026-11-12 看到面板线那份之后）

面板线的 [`docs/decoupling-bot-web.md`](decoupling-bot-web.md) 解的是**另一根轴**，两份不冲突但要接头：

| | 这份（bot 线） | 面板线那份 |
|---|---|---|
| 解什么 | **归属与存在性**：bot 的页面/开关归谁、不装 bot 时怎么不存在 | **数据面**：bot 到页面/库的连接改成只走 `/v1` 契约 |
| 关键动作 | 路由注册 + 导航片段 + 目录拆包（本文 §4、§5） | 冻结 `/v1`、服务令牌、bot 不再直读库（他们 §4–§7） |
| 判据 | 不装 bot → `/bot` 404、`grep -c '<nav'` == 1 | `grep "from . import db" app/bot_*.py` 为空 |

**我采纳他们那条**：bot 不直读库这条比本文 §3 的「bot 可以依赖 db」更严格，也更对——
读口一律走 `/v1`，本文相应改两处：

1. §3 的边界表里「`settings` / `group_settings` / `tasks`」对 bot 而言**不是可读的表**，
   而是 `/v1` 后面的资源；bot 侧只剩「通过 `/v1` 读」这一个动作。
2. B 步的写操作也要有 `/v1` 版本：`POST /v1/whitelist`、`POST /v1/groups/settings`、`POST /v1/bot/mute`。
   页面的 B 步仍走同源 cookie，两条门互不降级（与他们 §5 一致）。

**他们那份没覆盖、这份补的三件事**（他们写 §8 时请注意）：

1. **导航片段**：9 处手抄 `<nav>` → 1 处 include，`nav_items()` 让功能自己贡献一项；
   没有这个，「装了 bot 才有这一项」做不到（只能前端藏，被 URL 直接绕过）。
2. **页面存在性**：`/bot` 的注册要跟 `enabled()` 走（404 而不是隐藏）。
3. **二维码取图**：今天的路是 app 握 `docker.sock`，而 `sandboxd` 上线后 **app 已经不挂了**；
   取图要么让 `sandboxd` 代取，要么宿主写共享卷（本文 §7 风险表第一行）。

**需要他们回一句的三点**：`nav_items()` 的签名与注册方式；`/bot` 用现有登录还是单独角色；
他们那份 §4 契约里要不要加 `GET /v1/bot/state`（开关清单，含 `source: env|db` 与「改了要不要重启」）。

## 9. 定下来的四件事（2026-11-12 拍板，附成立条件）

原来这三条是「待拍板」，现在都定了，并且各自带了**成立条件**——没有那个条件，决定会在落地时自己失效。

### 9.1 `BOT_ENABLED` 拆两层（存在的不是开关，开关的不决定存在）

| 层 | 由谁决定 | 后果 | 何时生效 |
|---|---|---|---|
| **存在性** | 部署形态：有没有 NapCat 配置、`app.bot_onebot` 在不在 | `/bot` 是否 **404**、导航有没有这一项 | 启动时算**一次**，缓存进进程 |
| **运行开关** | `settings` 里的 `BOT_ENABLED`（env 兜底） | 页面**永远可达**，只显示「已停用」+ 启用按钮 | 读库不缓存，写后立即失效 |

两条实现约束（缺一条就会踩坑）：

1. **存在性不在请求里反复读 env**——否则改 `.env` 会半生效：同一进程里有的请求算「装了」、有的算「没装」，表现为页面时有时无。
2. **运行开关不沿用 `group_settings` 的 300 秒 TTL**——「点了停用还在回消息」比「改了不起作用」更伤信任；写的时候直接失效缓存。

如果哪天不想拆两层，那**必须**把 `BOT_ENABLED` 同时放进主面板 `app/settings.py` 的 `WHITELIST`，让 `/config` 能改回来——否则从 `/bot` 关掉就等于把自己锁在门外。

### 9.2 `/groups` 并入 `/bot`，旧路径 302

- `/groups` 只留一个 **302** 跳转到 `/bot`（302 不缓存，将来还能改主意；今天只有 GET，不需要 301/308）。
- `/api/groups` 在 A、B 两步**保留原名**（页面还在用）；B 步改名 `/api/bot/groups`，旧名留一个 GET/POST 都转的别名，B 步验收后再删。
- 导航里的「群设置」在 A 步就消失，由 bot 自己贡献 `Bot` 一项；群设置作为 `/bot#groups` 的一段继续存在。
- **判据**：`grep -c '<nav' web/*.html` 合计必须是 **1**，且这条在 **A 步就要绿**——它是「导航真的只有一个入口」的唯一证据，留到 C 步再绿等于没做（中间那些页面仍在手抄）。

### 9.3 事件总线：进程内 `bus` + `events` 表，两后端一个接口

```
publish(kind, payload) -> event_id
    inproc（默认）：进程内订阅者同步收
    poll（拆容器那天切）：订阅者按 since_id 拉 /v1/events
```

四条约束：

1. **先 commit 再派发**。订阅者很可能在同一进程里立即回读数据库；事务没提交它看不见，会以为「事件没发生」。所以顺序是：`db.add_event()` 拿到 id → 事务提交 → 再 `publish`。
2. **派发失败只 `log`**，绝不让主流程挂——这正是「表负责重启后还能查」的意思。
3. **订阅方自己记游标**（bot 侧 `wat:bot:events:cursor`），重启从游标续；收到的事件按 id 去重（bus 与轮询可能重放同一段）。
4. **接口不绑进程模型**：今天生产者在 `app/worker.py`、bot 在同一进程（compose `WORKER_THREADS` 的注释就是「同进程 worker 线程数」），`inproc` 够用；C 步把 bot 拆成独立容器时只换后端，调用方不改。

### 9.4 事件保留要分层（面板线提出，采纳）

一刀切「30 天 + 2 KB」会把审计证据一起裁掉——而那七类恰恰是「为什么这么判」的唯一来源，页面复盘与 signals 归因都要用。

| 保留 | 事件 |
|---|---|
| **30 天** | `bot.*`、`group.*`、`llm.*`、`stage.tool` 这类高频事件 |
| **180 天** | `stage.pass`、`stage.fail`、`stage.verify`、`decision`、`policy`、`planner.plan`、`task.depends.abandoned` |

再加三条：

- `payload` 超过 2 KB **截断并写 `payload_truncated: true`**，不静默丢——否则页面上是半截证据却看不出来。
- **`stage.verify` 的输出尾巴整段保留**（它是「这轮为什么没过」的唯一来源），不跟着一起截。
- `prune_events()` 每次要**写日志带条数**（删了哪些 kind 多少条），否则「保留策略」会变成第二个「静默成功」。

落地顺序：先 `prune_events()` 与保留表进 `app/db.py`＋cron，再做 B 步的写操作——保留策略不做完就开写操作，等于往一个没有出口的桶里倒水。


## 10. 边界终稿（2026-11-15 两边确认）

这一步之后「谁拥有什么」不再讨论，只按这张表执行。左边是我这边（bot），右边是面板线回的不变量。

| 面 | 归谁 | 另一边的不变量 |
| --- | --- | --- |
| `/api/bot/*`（`/bot` 页、开关、白名单、群设置、静音、重签、`napcat-qr`、`bot.css/js`） | **bot** | 面板不改、不复制；要 bot 的数据打 `/v1/bot/*` |
| `/v1/*` | **面板** | 只增不改；加端点必须同步 `docs/v1-endpoints.json`（`2c9a0a8` 让漏写变红，两个方向都查） |
| `app/bot_store.py` 以外那几张表 | bot 只读经 `/v1` | 面板写库不越界 |
| `/v1/approvals` | **面板** | `asked_at` 保持 ISO8601（`timestamptz` 序列化，带 `+00:00`）、`task_id` 是 `int`；不加新口 |

两条当时待定的，回执也定了：

- **`/v1/events` 不加 `chat=`**：同意，没有消费者就是死代码。等 P3 做「按人看历史」时再提，
  形状预留 `?chat=private:100000000`；届时面板**先加清单再实现**，我这边按清单写客户端。
- **审批计数不需要新口**：我按 `asked_at` 自己筛最近 7 天（`APPROVAL_FRESH_DAYS`），
  面板承诺不动这两列的类型。

落地的判据（现在都成立）：

```
bot 容器 printenv | grep -c '^DATABASE_URL='   → 0
grep -rn "db\." app/bot/*.py                   → 只有注释
docker compose logs app | grep -c api/bot/onebot → 0（上报进 bot）
冒烟                                            → PASS 1947 / 10 templates
```
