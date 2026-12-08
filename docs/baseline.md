# 基线：面板 v0.5.0 ↔ bot v0.2.0

> 冻结日期 **2026-12-07**。这份文件是发布物，不是笔记：以后动 `/v1` 的文件是它，
> 不是聊天记录。规矩一句话——**改 `/v1` 先改清单，再同步 bot 快照，两边对账绿了才发版**。

## 1. 版本对

| 仓 | 版本 | tag | 谁读它 |
| --- | --- | --- | --- |
| 面板 `work-as-team` | **v0.5.0** | `v0.5.0` | `docker-compose.yml` 的 `APP_VERSION` 默认值、`.env` 本机值、页头 `<span class="ver">` |
| bot `work-as-team-bot` | **v0.2.0** | `v0.2.0` | `app/bot/pages.py` 的 `VERSION` 兜底、`docker-compose.bot.yml` 的 `APP_VERSION` 默认值 |
| 契约 | **26 条**（GET 15 / POST 11） | — | 两仓的 `docs/v1-endpoints.json`，逐字节相同 |

页头那一路只有一条链：`.env` 的 `APP_VERSION` → 容器环境 → `app/config.py:71` → 模板 `{{ version }}`。
`docker-compose.yml` 的默认值只在 `.env` 缺这一行时兜底，改一处不改另一处会出现「容器是新的、页头是旧的」。

## 2. 契约：26 条，sha256 是它的身份证

- 唯一事实来源：`docs/v1-endpoints.json`（裸数组，每项 `method` / `path` / `required` / `response_keys`）。
- **sha256 = `4b7f7079189eca846fe7aced57a99faac38ab7c58ed865c96af018240566db18`**
  （本仓与 bot 仓的 `docs/v1-endpoints.json` 在这一版逐字节相同；改任何一边都会让这串变）。
- 线上取：`GET /v1/docs/v1-endpoints.json`，`ETag` 就是这串 sha256，`If-None-Match` 命中回 304。
  注意 `Content-Type` 是 `text/markdown`（`/v1/docs/{name}` 固定这么标），解析用原始字节 `json.loads`，别信头。
- 字段语义与两个已知坑（`:path` 路由、`/docs` 与 `/docs/{name}` 并存）见
  [`docs/v1-manifest-for-bot.md`](v1-manifest-for-bot.md)。

## 3. 兼容矩阵

| bot | 能配的面板 | 为什么 |
| --- | --- | --- |
| 0.1.0 – 0.1.2 | ≤ 0.4.1 | 依赖 `/kill/{id}/resume` **隐式回队**与过渡参数 `also_requeue` |
| **0.2.0** | **≥ 0.4.2**（基线面板 **0.5.0**） | 撤旗与回队拆成两个调用：`/resume` 只撤旗、`/requeue` 显式回队；`/v1/kills` 带 `?limit=200` |
| 面板 **0.5.0** | **≥ 0.2.0** | 0.4.2 起 `/resume` 不再动任务状态；老 bot 会把「已撤旗」显示成「已回队」 |

面板 0.4.2 → 0.5.0 的 `/v1` **没有增删**（26 条不变，0.5.0 只做仓库拆分与基线冻结），
所以 bot 0.2.0 同时兼容面板 0.4.2 与 0.5.0；反向不成立（面板 0.5.0 不承诺配 0.1.x）。

## 4. 改 `/v1` 的固定动作（冻结后照做）

1. 改 `docs/v1-endpoints.json`（增删一条就改一处，别手抄进别处）。
2. 改 `docs/v1-manifest-for-bot.md` 的条数、`sha256` 与语义边界（它给 bot 作者读）。
3. 面板侧对账**已经是自动的**：`tests/test_smoke.py:2986-3013` 双向断言（清单里每条必须真的挂在
   `app.api_v1.router` 上、router 上每条必须写进清单），从 `c66bafa` 起就有；文字判据见
   `v1-manifest-for-bot.md` §3。
4. bot 侧离线对账：把清单文件拷到 `work-as-team-bot/docs/v1-endpoints.json`，
   跑 `python tests/test_smoke_bot.py`（它断言快照在、脚本走线上清单口）与
   `python scripts/check-v1-manifest.py --manifest docs/v1-endpoints.json`。
5. 两边一起升版本，并回填本文件 §1、§3 与两份 `CHANGELOG.md`。

## 5. v0.5.0 由什么构成（发布物清单）

- 本仓 tag `v0.5.0`；bot 仓 tag `v0.2.0`。
- 契约 26 条 + 上表 sha256。
- 镜像：`.github/workflows/ci.yml` 的 `ACR_TAG` 默认值已经是 `v0.5.0`，CI 默认拉这一版。
- 文档：本文件、`docs/v1-endpoints.json`、`docs/v1-manifest-for-bot.md`、两份 `CHANGELOG.md`。

## 6. 已知边界（本基线**不**承诺）

- **面板仓仍声明 bot 组基础设施**：`docker-compose.yml` 里 `napcat`/`brain`/`stt`/`gsv` 还挂在
  `profiles: ["bot"]` 下，但 bot 服务本体与 `app/bot/` 已拆到 bot 仓 → `--profile bot up` 起不全。
  这是拆仓遗留，清理不在本基线范围。
- 面板仓的 `docker-compose.bot.yml`、`Dockerfile.bot`、`.env.bot.example` 是拆仓前的副本，
  bot 仓各有一份；**真正生效的是 bot 仓那份**，本仓这几份只做对照。
- **两侧对账都是自动的**：面板 `tests/test_smoke.py:2986-3013` 双向断言，bot `tests/test_smoke_bot.py`
  的快照断言 + `scripts/check-v1-manifest.py`。（勘误 2026-12-08：本文件初版写「面板侧还没有自动断言」
  是**错的**，根因是带截断的 grep 假阴性——别用 `Select-Object -First N` 的读数去证「不存在」。）
- **过渡参数 `also_requeue` 还活着**：`app/kill.py:154` 的注释原写「v0.5.0 删」，但 0.5.0 是基线冻结、
  不改行为，所以这一版**不删**（注释已改成「0.5.0 之后的第一个 MINOR」）。真删时牵动：
  `app/kill.py:147`（签名）与 `:159`、`app/main.py:1973-1977`、`app/api_v1.py:311`/`:322`、
  `tests/test_smoke.py:2825-2828`，以及 bot 侧把 `also_requeue` 当成后备路径的地方。
  清单不用动（`docs/v1-endpoints.json` 不记查询参数），但那是**行为变更**，得配一次 MINOR。
- `.env` 不入库（`APP_VERSION` 也在里面），本机值见 `.env`；clone 下来的人页头会显示 `dev`，
  这是缺省值，不是 bug。
