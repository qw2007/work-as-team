# 步 0：`/v1` 补齐四个端点（给面板线）

**目的**：让 bot 拆成独立容器之后**不再碰数据库**。这一步不搬任何代码，只把 bot 还需要的四个口补齐，
之后「拆进程」与「数据解耦」就能按 `docs/bot-panel-decouple.md` 的步 1–4 推进。

**范围**：四个新端点 + 一份契约文件。估时半天（含自测）。

**前置事实**（照现状写，不要按想象改）：

- 契约前缀 `/v1`，鉴权 `Authorization: Bearer <SERVICE_TOKEN>`（已有 `_guard` / `_need`）。
- 错误体两种并存：可分类错误用 `{"code": "...", "message": "..."}`（`POST /v1/tasks` 已经是这种），
  鉴权错误仍是 `HTTPException(detail=...)`。**新端点统一用 `{"code","message"}`**。
- 事件落库只有一个入口：`db.add_event(kind, *, task_id=None, run_id=None, box=None, timeout=3.0, **payload) -> int`，
  落库前会经 `app/event_retention.trim_payload`（payload 超 2KB 截断并打 `payload_truncated`）。
  进程内的 `bus.publish(kind, **payload)` 就是「先 `db.add_event` 再同步派发给订阅方」。
- 现在缺这四个口，是因为当初刻意留给「bot 还读库」那条路；拆完就不需要读库了。

---

## 1. `GET /v1/kills`

bot 的 `/resume` 要它：现在只能从页面口 `GET /api/kill` 拿「活动急停」，那是要登录的页面 API。

**查询参数**：`active`（默认 `1`，只回未撤销的；`0` 回全部）、`limit`（默认 20，最大 200）。

**200**

```json
{
  "kills": [
    {"id": 21, "scope": "task", "target": "70", "reason": "预算超了",
     "actor": "wang.qian", "created_at": "2026-11-13T12:00:00+00:00",
     "active": true, "resumed_at": null}
  ]
}
```

**规则**

- `id` 必须是整数（bot 直接拼 `/v1/kill/{id}/resume`）。
- `scope` 只出现库里实际有的值（`task` / `all` / …），原样给，不做映射。
- 没有活动急停时回 `{"kills": []}`，**不要 404**。
- 不减字段、不改类型；以后要加字段只能加。

## 2. `POST /v1/events`

bot 现在会写 `bot.message`、`bot.reply`、`bot.report`、`bot.mute`、`bot.switch`、`bot.napcat.restart`、
`group.setting`、`whitelist.change` 八种事件。拆出去以后它没有库连接，得经这个口写。

**请求**

```json
{"kind": "bot.reply", "payload": {"chat": "private:100000000", "chars": 26, "pieces": 1},
 "task_id": null, "run_id": null}
```

- `kind` 必填，字符串。
- `payload` 必填（可以是 `{}`），对象。键里**不许**叫 `kind`（会和参数名撞）。
- `task_id` / `run_id` 可选，整数；不给就是 `null`。

**201**

```json
{"id": 10613}
```

**规则**

- 落库走 `bus.publish(kind, **payload)`，**不要**直接 `db.add_event`——否则进程内订阅方
  （任务推送、旁路指标）收不到，两个写入路径的行为就不一样了。
- `kind` 白名单：只认 `bot.*`、`group.*`、`whitelist.*` 三组前缀。别的返回
  `400 {"code": "bad_kind", "message": "只接受 bot./group./whitelist. 前缀"}`。
  理由：不设白名单的话，bot 那条腿理论上能伪造 `stage.pass` 这种审计事件。
- 截断沿用 `add_event` 里那套，不用在端点里再做一次。
- 幂等：**不做去重**。重复写就是两条事件，调用方（bot）自己保证「一条消息只发一次」；
  排重键是 Redis 那边的事。

## 3. `POST /v1/bot/whitelist`

写白名单两行。校验规则留在 bot（「不能删自己」「不能清空私聊名单」），这里只验形状。

**请求**

```json
{"action": "add", "list": "qq", "number": "1000000099", "actor": "wang.qian"}
```

- `action`：`add` | `remove`（只认这两个词，别名在 bot 里翻译完再传）。
- `list`：`qq` | `group`。
- `number`：5–12 位数字字符串（正则 `^\d{5,12}$`）。
- `actor`：必填，写进 `updated_by` 与事件。

**200** —— 形状与现有 `GET /v1/bot/whitelist` 一致

```json
{"qq": ["100000000"], "groups": ["100000000", "100000001"],
 "source": {"qq": "库（wang.qian 改）", "groups": "env"}}
```

**错误**

| 码 | 场景 |
| --- | --- |
| `400 bad_list` / `bad_action` / `bad_number` | 形状不对（带 `message` 说明期望） |
| `404 bot_not_installed` | 没装 bot（与现有 `/v1/bot/*` 一致） |
| `401` | 令牌不对 |

**规则**

- 已在名单里再 `add` → 200 且不重复写（幂等），`source` 照实回。
- 删不存在的号 → 200，不报错（bot 那边会告诉用户「本来就没有」）。
- 写成功要留 `whitelist.change` 事件（同一次操作里写，别拆成两次请求）。

## 4. `POST /v1/bot/groups`

写群设置。只改传了的字段（现在的 `group_settings.set()` 就是这个语义）。

**请求**

```json
{"gid": "100000000", "images": false, "voice": true, "voice_daily": 3,
 "actor": "wang.qian", "via": "bot"}
```

- `gid` 必填，5–12 位数字。
- `images` / `voice`：布尔；`voice_daily`：整数 0–99。
- 三者都可选，**不传就不动**。
- `via`：`bot` | `panel`，写进 `group.setting` 事件的 `via`。

**200**：该群的当前状态（形状同 `GET /v1/bot/groups` 里那一项）

```json
{"gid": "100000000", "images": false, "voice": true, "voice_daily": 3,
 "updated_by": "wang.qian", "updated_at": "2026-11-13T14:20:00+00:00"}
```

**错误**：`400 bad_gid` / `bad_value` / `404 bot_not_installed`。

---

## 5. 契约文件 `docs/v1-contract.md`

一份文档，四段：

1. **端点表**：方法、路径、一句话用途、请求必填、响应顶层键。
2. **错误码表**：`{"code"}` 的完整取值与含义（`bad_kind`、`bad_number`、`daily_limit`、`queue_full`、
   `budget_cap`、`unknown_template`、`bot_not_installed`、`task_not_found`、`conflict`…），
   以及「bot 看到这个码该说什么话」那一列——这句话现在写在 `app/bot/tasks_entry.py:_REFUSALS`，两边都别各写一套。
3. **变更记录**：日期 + 加了什么。**只增不改**：不改字段名、不改类型、不删端点、不改错误码字符串。
   要改就加新字段/新端点，旧的一年后删。
4. **机器可读清单** `docs/v1-endpoints.json`（`[{"method","path","required":[...],"response_keys":[...]}]`），
   两边各跑一条自检断言它跟实现一致——契约漂移靠这个抓，不靠眼睛。

## 6. 验收（三条命令，贴回执时带上输出）

```bash
# 1. 急停清单
curl -s -H "Authorization: Bearer $SERVICE_TOKEN" http://127.0.0.1:8010/v1/kills | head -c 300

# 2. 写一条事件（用 bot.message，写完去 events 表看 id）
curl -s -X POST http://127.0.0.1:8010/v1/events \
  -H "Authorization: Bearer $SERVICE_TOKEN" -H 'content-type: application/json' \
  -d '{"kind":"bot.message","payload":{"chat":"private:0","chars":1}}'

# 3. 白名单加一个号再读回来（记得删掉）
curl -s -X POST http://127.0.0.1:8010/v1/bot/whitelist \
  -H "Authorization: Bearer $SERVICE_TOKEN" -H 'content-type: application/json' \
  -d '{"action":"add","list":"qq","number":"1000000099","actor":"contract-check"}'
```

期望：1 有 `kills` 数组（可以是空）；2 回 `{"id": N}` 且 `SELECT kind,payload FROM events WHERE id=N`
能看到刚才那条；3 回 200 且 `qq` 里多了 `1000000099`，再删一次回 200。

**反向用例也要验**：错令牌 → 401；`{"kind":"stage.pass"}` → 400 `bad_kind`；
`{"number":"12"}` → 400 `bad_number`。

## 7. 红线（这四条不做）

1. **不新增 schema 依赖**：四个口都建在现有表上（`kill_switches`、`events`、`settings`、`group_settings`）。
   bot 拆完之后不持数据库凭据，所以任何「bot 会读的新表」都必须同时出现在 `/v1` 里。
2. **不改现有响应**（`/v1/tasks`、`/v1/tasks/{id}`、`/v1/approvals`、`/v1/events`、`/v1/bot/*`）——
   bot 现在就在读它们，改字段名等于半夜让它 500。
3. **不做「bot 专用」的第二套字段名**（比如 `gate` 与 `waiting_approval` 各来一个）；
   形状不一致时在 bot 侧做映射，接口侧只说一种。
4. **不在这一步动 bot 的代码**。步 0 结束时 bot 仍然直读库、`BOT_DATA_SOURCE=db` 兜底不变——
   万一某个口没做好，把 bot 切回读库就能退，不需要回滚你的提交。

## 8. 回执时回这五句

1. 四个端点的提交哈希；
2. 三条验收命令的实际输出（含反向用例）；
3. `docs/v1-endpoints.json` 的自检是「两边跑同一条断言」还是各写一条；
4. 有没有动到现有端点的响应（应该没有）；
5. 预估的下一步（步 1 需要面板加一条 `/bot*` 反代，你那边要不要一起做）。

## 9. 步 1 预告：反代与导航归属（2026-11-13 定）

步 0 交付之后，步 1 要把 `/bot` 交给 bot 容器自己渲染。面板这边只需要一条反代，**不做模板注入**：

```
/bot            → bot:8010/bot
/api/bot/       → bot:8010/api/bot/     # 页面自己的 XHR（state/switch/whitelist/mute/napcat-qr）
```

- **`/app.css` 仍由面板提供**，浏览器请求走 `/app.css`；bot 页面只引用这个路径，所以外观不会分叉。
- **`/api/bot/onebot` 不进反代**：NapCat 上报在步 2 之后直连 bot 容器；现在也不缺这一个入口。
- **导航按「第 1 种」**：bot 页面不再 `{% include "_nav.html" %}`，自己维护一个 `← 面板` 链接和
  页内锚点（`#channel`、`#groups`、`#events`）；面板 `nav_items()` 里继续保留 `Bot` 一项（`order 90`），
  指向 `/bot`，被反代转发。
- 判据：步 1 结束时 `grep -c '<nav' web/*.html` 仍是 **1**（面板那一个），而 `/bot` 页面的 HTML
  里没有面板的 `<nav>` 结构——两条同时成立才算真的分开，否则就是「看着分开了，其实还是同一次渲染」。

## 10. 面板线两个待定项的答复（2026-11-13 我这边定死）

**① bot 容器的服务名与端口：`bot`，容器内 **8010**。**

- 容器之间各听 8010 不冲突（app 也是 8010，但那是另一个网络命名空间）；宿主**不映射** bot 的 8010，
  入口只有面板反代 → `http://bot:8010`。要调试就 `docker compose exec bot`，不开公网口。
- 复用同一个镜像（`work-as-team-app`），只换 `command`：`uvicorn app.bot.serve:app --host 0.0.0.0 --port 8010`。
- 步 1 期间 bot 容器仍带 `DATABASE_URL`（步 3 才摘），但**不再挂 `docker.sock`**（那个在 sandboxd 手里）。

**② `/bot` 是完整 HTML，不是片段。**

`web/bot.html` 第一行是 `<!doctype html>`，含 `<html lang="zh-CN">`、`<head>`（`<link rel="stylesheet" href="app.css">`）、
`<body>`；`{% include "_nav.html" %}` 在 `<header>` 里。所以**反代直接透传，不需要加模板外壳**。

由此有三条硬约束，写反代时一起做掉：

1. **`/bot` 不带尾斜杠**：页面里的 `href="app.css"` 和 `fetch("api/bot/…")` 都是相对路径，
   `/bot/` 会把它们解析成 `/bot/app.css`、`/bot/api/bot/…`。所以 `/bot/` 要 **301 到 `/bot`**。
2. **`/app.css` 由面板出**（不在反代规则里），这样两边共用一份样式。
3. **验收判据改一处**：现有 `_nav.html` 生成的标签是 `<nav>`，**没有 class**，所以别用 `class="nav"` 计数；
   用「`/bot` 返回的 HTML 里 `<nav` 出现 **0** 次」。拆完 bot 页面自己的返回链接写成
   `<a href="/">← 面板</a>`，不进 `<nav>` 元素。

**③ 步 1 期间谁收消息（这条是我加的，防止「拆了门没开」）**

bot 容器启动带 `BOT_INGRESS=0`：`/api/bot/onebot` **不注册**（回 404），NapCat 仍然上报给 `app`。
步 2 才做两件事——把 NapCat 的 `httpClients.url` 指到 `http://bot:8010/api/bot/onebot`、
`BOT_INGRESS=1`。这样步 1 只动「页面由谁渲染」，不动消息链路；真出问题，清空 `BOT_UPSTREAM` 就退回去。


