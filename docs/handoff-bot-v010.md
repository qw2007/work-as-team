# 面板线交接单：bot 仓已到 v0.1.0，剩下这几件在面板仓

写这份的时候，bot 那一半已经独立成仓并打了 tag：

- 仓：`qw2007/parter-bot`（本地远端 `D:\DSh\repos\work-as-team-bot.git`），`HEAD = v0.1.0`（`2541ce5`）
- 部署：VPS 上六个服务（`bot` / `brain` / `napcat` / `stt` / `gsv` / `redis-bot`）全由那仓的
  `docker-compose.bot.yml` 起，容器名 `wat-bot-*`
- 面板这一半只剩六个：`app` / `postgres` / `redis` / `litellm` / `sandboxd` / `dsh-runner`
- 与面板之间只有三张契约：读 `GET /v1/*`、写事件 `POST /v1/events`、面板推任务 `POST /api/bot/task-push`

下面四件事，按「影响面」排序。**A、B 是收尾；C、D 是可以往后放的。**

---

## A. 删掉面板仓里已经不跑的 bot 代码（1 小时，机械）

### A.1 为什么现在才删

`app/bot/` 那 27 个 py 文件**现在没有任何 import 指向它们**——`app/optional.py` 是
`importlib.import_module("app.bot")` 动态加载的，`BOT_ENABLED=0`（现在就是 0，因为 bot 已从
bot 仓的容器提供）时整条不挂。

也就是说：**删它们不会改变任何运行时行为**，只是让「面板仓里还有 bot 代码」这个错觉消失。
留着反而危险——某天谁在面板仓改了一行，线上不会生效（跑的是 bot 仓镜像），排障时会被带偏。

### A.2 删除清单

| 删什么 | 备注 |
| --- | --- |
| `app/bot/**`（27 个 py） | 唯一入口 `app/optional.py` 会 `bot()` 返回 `None`，页面按「没装 bot」走 |
| `web/bot.html`、`web/bot.css`、`web/bot.js` | `/bot` 仍存在，但由反代转给 bot 容器（见 A.3） |
| `tests/test_smoke_bot.py`、`tests/smoke_common.py`、`tests/smoke_owners.py` | bot 冒烟已经在 bot 仓里跑（917 条） |
| `config/bot/**`（整个目录） | **`config/gsv-voice.json` 不动**——`app/gsv.py:78` 在读它（给 `/persona` 报音色档位），它已经在 `config/` 下了 |
| `docker-compose.yml` 里的 `bot` / `napcat` / `brain` / `stt` / `gsv` / `redis-bot` 六个服务 | 这六个已由 bot 仓的 compose 提供；面板这份留着只会让人 `--profile bot up` 起出重名容器 |
| `.env.example` 的 bot 区（`BOT_*`、`NAPCAT_*`、`TELEGRAM_*`） | 移交给 bot 仓的 `.env.bot.example` |
| `.github/workflows/ci.yml` 里跑 bot 冒烟那一步 | 同上 |

**必须留着的**（删了会坏）：

- `app/bot_proxy.py`（`/bot` 反向代理）——她是唯一人可见入口，`PANEL_BOT_UPSTREAM=http://bot:8010`
- `app/bot_push.py`（面板 → bot 的任务推送桥，`X-Bot-Token`）
- `app/bot_store.py`（白名单/群设置/开关的表读写，`/v1` 端点用它）
- `app/gsv.py`（`/persona` 的音色档位）+ `config/gsv-voice.json`
- compose 顶部的 `name: work-as-team` 与 `networks.default.name` —— **bot 仓那份 compose 的默认网络是
  `external: work-as-team_default`**，删了这条两个仓就接不上了
- `app/notify.py` 的 `BOT_SAY_URL` 那条腿（QQ 告警经 bot 的 `POST /api/bot/say` 发）

### A.3 四条守卫断言（防「删了又长回来」）

写进面板仓冒烟（`tests/test_smoke.py`）：

1. `_R / "app" / "bot"` **不存在**——删干净了。
2. `optional.bot()` 是 `None`——动态加载不报错、也能正确表示「没有 bot」。
3. 源码里不许出现 `from .bot` / `import app.bot`（`grep -rn` 为空）。
4. `/bot` 仍返回 200 或 303（反代那条路还在），且 `PANEL_BOT_UPSTREAM` 非空时导航里能看到入口。

### A.4 验收

```bash
docker compose config -q                       # 少了六个服务仍要能过
docker compose up -d                           # 只起六个
docker compose ps --format '{{.Name}}' | sort  # 六个，没有 bot/napcat/brain/stt/gsv/redis-bot
bash scripts/smoke-locked.sh                   # 面板冒烟全绿
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8010/bot   # 200/303
```

---

## B. `GET /v1/templates`（半天，唯一真正的接口缺口）

### B.1 现在 bot 怎么凑合

`app/bot/template_catalog.py` 里写死三个兜底：

```python
DEFAULT_TEMPLATES = ("default", "kaggle", "conflict")
DEFAULT_BUDGET = float(os.environ.get("BOT_TASK_DEFAULT_BUDGET") or 20.0)
FALLBACK_STAGES = ["goal", "design", "prototype", "dev", "eng", "deliver"]
```

后果：新建任务的预算一律 20 美元（真实模板可能是别的数），模板清单也不会随 `templates/*.yaml` 变化。

### B.2 要的接口

```
GET /v1/templates            Authorization: Bearer <SERVICE_TOKEN>
200 {"items": [
      {"id": "default", "name": "默认流水线",
       "budget": {"usd": 20.0},
       "stages": ["goal", "design", "prototype", "dev", "eng", "deliver"]},
      ...
    ]}
```

- **字段名固定成 `budget.usd`**（bot 那边已经按这个形状解析，`app/bot/tasks_entry.py:259` 是
  `float((doc.get("budget") or {}).get("usd") or 0.0)`；给裸数字会 `AttributeError`，这个坑 bot 侧踩过一次）
- `stages` 可以只给 id 列表，bot 现在不用它、只往页面展示
- 只读、只要 `SERVICE_TOKEN`、条目顺序按 `templates/*.yaml` 的文件名

### B.3 上线之后 bot 侧怎么退兜底

bot 仓会把 `template_catalog.load_template()` 的 `except` 分支保留（网络抖时仍要能建任务），
但 `DEFAULT_TEMPLATES` 常量与 `BOT_TASK_DEFAULT_BUDGET` 的用途会缩到「只在这条接口全挂时才用」。
那一步在 bot 仓，不需要你们动。

### B.4 验收

```bash
TOKEN=$(docker compose exec -T app printenv SERVICE_TOKEN)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8010/v1/templates | head -c 400
# 期望：{"items":[{"id":"default",...,"budget":{"usd":...}}]}
```

### B.4.1 已交付（2026-11-26，面板侧）

实测读数（VPS，`Authorization: Bearer $SERVICE_TOKEN`）：

```json
{"items":[
  {"id":"bench","budget":{"usd":null},"ok":true},
  {"id":"default","budget":{"usd":20.0},"stages":["goal","design","prototype","dev","eng","deliver"],"ok":true},
  {"id":"ping","budget":{"usd":0.05},"ok":true}
]}
```

两个口径，bot 侧按这个写不用改第二次：

1. **`budget.usd` 可能是 `null`**：`bench` / `noop` 是面板自己的压测与空模板，yaml 里没有 `budget`，
   这里给 `null` 而不编一个数。解析建议 `float((doc.get("budget") or {}).get("usd") or 0.0)`，
   已经是这样写的就不用动；别把 `null` 当异常。
2. **兼容字段 `budget_usd` 同时保留**（老客户端读它）。新代码只读 `budget.usd`。

冒烟现在双钉这个形状：每项 `budget` 必须是对象且含 `usd`、`default.budget.usd` 必须是正 float；
`_bot_switch_keys()` 必须含 `BOT_BALANCE_MIN_CNY` 且**不含** `BOT_ADMIN_PASSPHRASE`/`BOT_ALLOWED_QQ`。

### B.5 开关白名单（已加）

`app/api_v1.py` 的 `_FALLBACK_BOT_SWITCHES` 已加入 `BOT_BALANCE_MIN_CNY`。实测：

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"key":"BOT_BALANCE_MIN_CNY","value":"3","actor":"smoke-b"}' \
  http://127.0.0.1:8010/v1/bot/settings
# {"ok":true,...,"source":"库（smoke-b 改）","changed":{...}}
curl -s -X POST ... -d '{"key":"BOT_ADMIN_PASSPHRASE",...}'   # 400 不在可写名单里
```

注意**写口与读口不同源**：`/v1/bot/settings` 的 `items` 只列 `app/settings.py` 白名单里的六个面板开关，
`BOT_BALANCE_MIN_CNY` 写成功也不会出现在那个列表里；读回它走 `db.get_setting()`（bot 的
`bot_panel._value()` 已经这么读）。

> 顺带说一个设计取向：这个白名单**应该显式列**，不要改成「凡是 `BOT_` 开头就放行」——
> 放行的语义是「页面能改」，而 `BOT_TOKEN`、`NAPCAT_REPORT_TOKEN` 这种也是 `BOT_` 开头。

---

## C. `GET /v1/docs` + `GET /v1/docs/{name}`（已交付 2026-11-26）

bot 的 `brain` 目前仍挂 `./docs:/docs:ro`，读的是**面板仓的 docs**；两仓独立后这条挂载就断了。
接口已按下面形状实现（`app/api_v1.py` 的 `docs_catalog` / `docs_file`）：

```
GET /v1/docs      → {"items":[{"id":"DOC1","name":"handoff.md"}, …],      # 原有八份编号清单，不动
                     "files":[{"name":"handoff.md","size":123,"mtime":"2026-11-26T11:00:00+00:00",
                               "sha256":"…64 位 hex…"}, …]}              # 新增：docs/ 顶层 md 清单
GET /v1/docs/{name} → 正文（text/markdown），响应头 ETag = 正文 sha256（带引号），
                      另带 X-Content-Sha256；If-None-Match 命中回 304（无正文）
```

实测（VPS，`Authorization: Bearer $SERVICE_TOKEN`）：

| 请求 | 结果 |
| --- | --- |
| `GET /v1/docs` | `items 8`、`files 65`；首项 `CHANGELOG.md 3119 <sha256 前 12 位>` |
| `GET /v1/docs/handoff.md` | `HTTP/1.1 200`、`etag: "5fa229…5245"`、正文首行 `# 交接文档` |
| 同上带 `If-None-Match: "5fa229…5245"` | **304** |
| `GET /v1/docs/..%2Fapp%2Fmain.py` | **404**（编码过的 `..` 在路由层就不匹配；直接调函数会 400） |
| 不带令牌 | **401** |

实现要点，bot 侧照这个用：

- **`files` 只列 `docs/` 顶层的 `*.md`**（65 份），不是八份交接文档；八份编号映射仍在 `items`。要按编号取就 `items` → `name` → `GET /v1/docs/{name}`；
- `name` 只许 `[A-Za-z0-9._/-]` 且不许 `..`，解析后还要 `relative_to(docs/)`，逃逸回 400；
- **缓存策略**：先 `GET /v1/docs` 比 `sha256`，变了再取正文；取正文时带上一次的 `ETag`（`If-None-Match`），没变就是 304 + 空 body——别每次轮询都拉全文；
- 冒烟已钉 6 条（`files` 字段固定、sha256 64 位 hex、`handoff.md` 200 且以 `#` 开头、ETag 等于正文摘要、304、三种逃逸都 400），本轮 `PASS 994 / 11 模板`。

---

## D. （你们自己的活）面板仓历史清洗

bot 仓已经洗过：两轮 `filter-repo`（值形态 + 转义形态），25 → 24 个提交，读数四条全绿。
面板仓还没洗，扫描命中是主号 60 个提交、群号 35、bot 号 17、域名 13。

配方（bot 仓里那两个脚本可以直接抄）：`scripts/pii-scan.sh` 形状判据 + `.pii-hard.local` 存真值、
`scripts/history-scan.sh` 逐条查（`git log --all -S`，别按「类」数正则）、
`scripts/pii-scan-selftest.sh` 自检（注入必须红、还原必须绿）。
**洗之前先扫 tip**：tip 不干净，洗完又会脏。

---

## 不交的部分（明确不归你们）

| 事 | 归谁 |
| --- | --- |
| NapCat 扫码恢复登录态（重启必掉） | bot 侧 / 宿主 |
| bot 仓的 CI、镜像瘦身、依赖锁 | bot 侧（已收） |
| 宿主 cron（`wat-observe`、`wat-prune-approvals`、`wat-memory-backup`）、备份、隧道 | 宿主 |

---

## 交付后请回三句

1. A 删完没有（`docker compose ps` 六个、`optional.bot() is None`）。
2. B 的 `GET /v1/templates` 上线没有（一条 curl 的输出）。
3. C、D 排进哪个周期（或明确不做）。
