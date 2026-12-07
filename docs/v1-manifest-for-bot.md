# `/v1` 清单怎么取、形状怎么对（给 bot 侧）

> 结论先说：**不要手抄路由**。清单是 `docs/v1-endpoints.json`（机器可读、随仓库走），
> 线上版本可以 `GET /v1/docs/v1-endpoints.json` 直接取。两边对不上就是 bug——
> 面板侧有双向比对（见 §3），你那边照抄同一套判据即可。

实测时间：2026-12-07（面板 v0.5.0 基线），清单 **26 条**（GET 15 / POST 11），
sha256 `4b7f7079189eca846fe7aced57a99faac38ab7c58ed865c96af018240566db18`。
条数、哈希与 bot 兼容矩阵的唯一出处是 [`docs/baseline.md`](baseline.md)；第 26 条是 v0.4.2 新增的
`POST /v1/kill/{cancel_id}/requeue`（撤旗与回队拆成两个调用之后）。

## 1. 拿到清单的三种方式

| 方式 | 命令 | 适用 | 注意 |
| --- | --- | --- | --- |
| 仓库里读 | `git show origin/main:docs/v1-endpoints.json` | CI / 离线对账 | 看的是**分支最新**，不是线上跑的那一版 |
| 按名字取（线上） | `curl -s -H "Authorization: Bearer $SERVICE_TOKEN" $PANEL/v1/docs/v1-endpoints.json` | 部署后自检 | 带 `ETag`（= sha256）；`If-None-Match` 命中回 **304**、无正文 |
| 从文档清单里发现 | `GET /v1/docs` → `files[]` | bot 判断哪些 md 要重取 | **只列 `docs/*.md`（当前 11 份）**，`v1-endpoints.json` 不在里面 |

第 3 条是实测出来的差别，务必记住：

- `files[]` 是 `docs/*.md` 的白名单（`app/api_v1.py:432` 的 `glob("*.md")`），json 不参与发现；
- 但 `GET /v1/docs/{name}` 的校验正则允许 `.json`，所以**按名字能取到**，只是没人会从清单里发现它；
- 还有一个坑：`docs_file()` 的 `media_type` 固定 `text/markdown`，取 `.json` 也标成 markdown。
  内容仍是原始字节——用 `json.loads(响应体字节)` 解析，**别信 `Content-Type`**。

## 2. 清单的形状

实际是**裸数组**（不是 `{"endpoints": [...]}` 这种容器），每项四个字段：

```json
[
  {
    "method": "GET",
    "path": "/v1/approvals",
    "required": [],
    "response_keys": ["approvals"]
  },
  {
    "method": "POST",
    "path": "/v1/bot/groups",
    "required": ["gid", "actor"],
    "response_keys": ["gid", "..."]
  }
]
```

| 字段 | 语义 |
| --- | --- |
| `method` + `path` | 路由身份，对账唯一依据 |
| `required` | **请求体**必填键，只到第一层；可选字段不列（例如 `/v1/tasks` 的 `budget_usd`） |
| `response_keys` | **响应**顶层键，只到第一层 |

没有 `auth` 字段：`/v1` 下全都要求 `Authorization: Bearer $SERVICE_TOKEN`，
不例外，所以写它只是噪音。（唯一不需要令牌的 `/health` 不在 `/v1` 下。）

**为什么不写逐字段 schema**：写了就一定漂。手写的"完整契约"改代码时忘记同步，
后果不是报错而是**假通过**——对账看着绿，字段早就变了。这份清单只承诺两件足够稳的事：
"这条路存在"和"响应顶层有这些键"。类型、可空性、枚举值由两边测试管，不靠文档互信。

## 3. 两边怎么对账（各跑一遍，判据一样）

```python
import json, pathlib

# 面板侧：清单 ↔ 实现，双向都比
manifest = json.loads(pathlib.Path("docs/v1-endpoints.json").read_text(encoding="utf-8"))
declared = {(e["method"].upper(), e["path"]) for e in manifest}

from app import main as app_main   # 装配完才有全部路由

# FastAPI 的 include_router 会在 app.routes 里留下没有 .path 的占位对象，
# 直接 {r.path for r in app.routes} 会 AttributeError 停在一半。
actual = {
    (m, path)
    for r in app_main.app.routes
    for m in (getattr(r, "methods", set()) or set())
    for path in [getattr(r, "path", "")]
    if path.startswith("/v1")
}

assert not (actual - declared), f"清单漏登：{sorted(actual - declared)}"
assert not (declared - actual), f"清单过期：{sorted(declared - actual)}"
```

```python
# bot 侧：把 api_client 里用到的 (method, path) 组成集合，要求它是清单的子集。
# 抓的是拼写错误与「面板还没做这条」——调不存在的端点只会在运行时 404。
```

两个已知坑（都真踩过）：

1. **路径参数写成 `{name:path}`** —— FastAPI 的 `route.path` 会保留 `:path` 字面量，
   拿它跟清单比永远对不上。面板在 `006d5c9` 里把 `docs` 路由改成普通路径参数正是这个原因。
   通用规矩：带转换器的路由不要当契约名用。
2. **`/docs` 与 `/docs/{name}` 必须并存** —— 批量与单篇是两条路由。对账时按
   `(method, path)` **精确相等**比；用前缀匹配去重会把它俩合成一条，脚本自己绿、清单少一条。

## 4. 语义边界（不写在 schema 里、但必须知道）

### 4.1 写口与读口

- `POST /v1/bot/settings` 接受两类键：面板自己的 `settings.WHITELIST`（六个面板开关）与
  bot 的开关白名单 `_bot_switch_keys()`（`app/api_v1.py:332`，16 个 `BOT_*`，含
  `BOT_BALANCE_MIN_CNY`）。**其它键一律 400**「不在可写名单里」——`BOT_ADMIN_PASSPHRASE`、
  `BOT_ALLOWED_QQ/GROUPS` 故意不在名单里（前缀匹配等于"拿到服务令牌就能改门禁"）。
- `GET /v1/bot/settings` 返回两边键的并集，每项带 `source`：
  `库（谁改）` / `.env` / `默认`。**这一条是 2026-11-26 修的**：此前只回面板六键，
  bot 页面写成功的 `BOT_*` 永远读不回来（退回 env/出厂值），表现是"页面显示已保存、
  实际不生效"。bot 侧 `_settings_via_v1()` 把来源词表映射成 `db` / `env` / `default`。
- 端点内部**不回头调自己的 `/v1` 读口**：`/v1/bot/whitelist` 等直接走 `bot_store` / `db`
  （第一版反过来调，真机表现为返回空表——不报错，只是"什么都没配"）。

### 4.2 `/v1/templates` 的预算

`budget.usd` 是唯一权威字段（`budget_usd` 只是老客户端兼容）。`bench` / `noop` 这类模板回
`"budget": {"usd": null}`，语义是「模板没写预算，用你们的默认」，**不是 0**。

bot 的读法必须是 null → 默认值：

```python
usd = float((doc.get("budget") or {}).get("usd") or 0.0) or DEFAULT_BUDGET   # 20.0
```

漏了最后那个 `or DEFAULT_BUDGET`，任务会以 0 预算入队，第一次调用就被 `budget_stop` 拦住。

### 4.3 `/v1/events` 的 `client_id`

| 传法 | 结果 |
| --- | --- |
| 带 `client_id`（≤64 字符） | 同一 `(kind, client_id)` 只落一行；重发回 `200` + `duplicate: true` + 首次的 `id` |
| 不带 | 每次 `201` + 新 `id`，每次都落一行 |

另外两条硬约束：`kind` 必须以 `bot.` / `group.` / `whitelist.` 开头（否则 400），
payload 里**不许**有 `kind` 键（否则 400，避免与列混淆）；`task_id` / `run_id` 会被摘成**列**
（不是 payload 内容），所以照常塞进 body 即可。

bot 的 `app/bus.py` 只在可安全重发的调用上传 `client_id`（订阅式推送用
`task.progress:<task>:<kind>:<stage>`）；`bot.message` / `bot.reply` 这种"发生即事实"的不传——
它们本来就该一条一条记，传了反而会把"同一句话说两次"合并成一条。

### 4.4 `/v1/tasks` 的 `deduped`

| 码 | body | 含义 | bot 该怎么处理 |
| --- | --- | --- | --- |
| 201 | `{"task": {...}, "event_id": 123, "deduped": false}` | 新建 | 回"任务 #N 已排队" |
| 200 | `{"task": {...}, "event_id": null, "deduped": true}` | 同人 + 同标题，30 分钟内已建过 | 回"这条刚才已经排上了（#N）"，**别再排一次** |

幂等键：`created_by` + `lower(btrim(title))` + 30 分钟，且只匹配**还活着**的任务
（`status NOT IN ('cancelled','failed','done')`）——取消过的可以重来。命中去重时 `event_id`
回 `null`（没写第二条事件）；这是当前口径，要改就两边一起改并同步本文件。

## 6. 交付记录：bot 仓的契约快照

- 2026-12-07：交付 `patches/0001-bot-v1-contract-snapshot.patch`（三处：bot 仓加 `docs/v1-endpoints.json`
  快照 26 条、`check-v1-manifest.py` 的 `--manifest` 默认指向它、CI 在构建镜像前跑离线对账）。
  已并入 bot 仓 `ee722ef`，快照与线上清单逐条比对一致（`method+path` 零差异）。
- **补丁文件不进本仓历史**：内容已在 bot 仓里，是本仓外的传输件；留着就是第二份真相。
- 今后面板加/改端点，bot 侧同步方式：从本仓 `docs/v1-endpoints.json` 拷一份到 bot 仓同名路径，
  同一次提交里跑 `python3 scripts/check-v1-manifest.py --unused unused.json`。
- 不做的一条（2026-12-07 定）：intake 回写（`POST /v1/events` 的 `kind="bot.intake"`）等 B1 任务
  schema 定了结构再做，现在做只是把 `task.created` + `decisions` 换个表再说一遍。

## 5. 这份文档自己的保质期

- 端点增删必须**同一次提交**改 `docs/v1-endpoints.json`；面板 CI 有一步"清单 ↔ 实现"对账。
- 本文档不复制端点清单（会漂），只讲**怎么取、怎么读**。
- 四条语义边界的判据都在代码里；本文只负责让人知道"这里有坑"，不替代注释。
