# 拆仓 B 的检查单

A 步（单仓双组）已经做完并上线：

- bot 侧：`ced101f`（compose 分组 + 三区 `.env.example` + 两份 quickstart）、`2460931`（部署文档 §21 与两个只在真机现形的坑）
- 面板侧：`1f8792b`（`WORKER_THREADS=4`、CI 现状、默认组说明）

这篇是 **B 步（真拆两个仓库 + 两套部署）** 的检查单。它不是方案讨论，是「照着勾」的清单：
每一项都写成「能验证的动作」，并标出现在是什么状态。**没勾完就不要开第二个仓**——
中途半拆的状态比不拆更难维护（两处 compose、两处镜像、一条 `/v1` 契约漂在两个仓库里）。

---

## 0. 先认账：现在到底是什么形态

| 事实 | 现状 | 出处 |
| --- | --- | --- |
| 服务数 | **14 个服务**（`docker compose config --services`） | `docker-compose.yml` |
| 默认组（面板） | `postgres` `redis` `litellm` `workspaces-init` `sandboxd` `app` | 无 profile |
| bot 组 | `--profile bot`：`bot` `napcat` `brain` `stt` `gsv` `redis-bot` | 同上 |
| 隧道 | `--profile tunnel`：`cloudflared` | 同上 |
| 流水线执行器 | `--profile dsh`：`dsh-runner` | 同上 |
| 命名卷 | 9 个，其中 `pgdata` / `brain-home` / `napcat-config` **删了就回不来** | 同上 |
| bot 与面板的数据面 | bot **零 `DATABASE_URL`**，读全走 `/v1` | `ba6d5ae`、`docs/v1-tasks-contract.md` |
| 面板对 bot 的依赖 | 唯一一处：`PANEL_BOT_UPSTREAM` 存在时 `/bot` 反代（空则不注册，`/bot` 404） | `app/nav.py`、`app/main.py` |
| CI | 两个 job：`smoke`（每次 push/PR）、`e2e-sandbox`（PR/手动/`[sandbox]`） | `.github/workflows/ci.yml` |

**判断**：数据面已经切开，剩下的都是「同一台机器上的两份部署」这种形态问题。

---

## 1. 文件归属：拆之前先把这张表定死

每个文件必须**只**属于一个仓库，跨仓的那几行要显式写成契约。

### 1.1 面板仓（panel）

- [ ] `app/`（除 `app/bot/` 之外全部）：`main.py` `db.py` `worker.py` `agent.py` `sandbox.py` `sandboxd.py`
      `api_v1.py` `approvals.py` `kill.py` `schedules.py` `templates.py` `policies.py` `gates.py`
      `submit.py` `kaggle*.py` `event_retention.py` `prune_approvals.py` `bus.py` `nav.py` `settings.py`
- [ ] `web/`（除 `web/bot.html` `web/bot.css` `web/bot.js`）
- [ ] `db/`（`init/` + `migrations/`）、`config/`（除 `config/bot/`）、`templates/`、`prompts/`
- [ ] `docs/`（除 `docs/quickstart-bot.md`、`docs/bot-*.md` 系列）
- [ ] `Dockerfile`、`Dockerfile.agent`、`Dockerfile.litellm`
- [ ] `scripts/` 里与面板有关的：`backup-hourly.sh`、`offsite-backup.sh`、`healthcheck.sh`、`observe.sh`、
      `prune-events.sh`、`prune-approvals.sh`、`approval-remind.sh`、`prune-journal.sh`、`prune-sessions.sh`、
      `rotate-token.sh`（见 §3.4，它同时改两边）、`install-*.sh`

### 1.2 bot 仓（bot）

- [ ] `app/bot/**`（全部）、`brain/**`（除 `brain/memory`、`brain/inbox`、`brain/journal`、`brain/sessions`、
      `brain/vendor` 这些运行时目录，**它们本来就不入库**）
- [ ] `packages/persona/**`（人格插件已并入本仓，`39e6a0d`）
- [ ] `config/bot/**`（表情卡、面孔表、触发词、人格、千夏音色配置）
- [ ] `web/bot.html` `web/bot.css` `web/bot.js`
- [ ] `Dockerfile.bot`
- [ ] `scripts/` 里与 bot 有关的：`qr-url.sh`、`promise-stats.sh`、`sticker-stats.sh`、`group-tool-audit.sh`
      `timing-summary.sh`、`persona-pack.sh`、`persona-api-selfcheck.sh`
- [ ] `tests/` 里 bot 相关的两节 + Telegram 节（见 §1.4 的最大风险）

### 1.3 谁都不独占的（先解决，再拆）

| 东西 | 现状 | 拆仓前必须怎样 |
| --- | --- | --- |
| `config/bot/` | **app 与 bot 双挂**（`docker-compose.yml:447` 与 `:565`） | 复查 app 还需要它做什么；不再需要就删掉 app 那条挂载（否则拆仓后 bot 仓的配置要出现在面板仓里） |
| `./docs` 挂进 brain（`:682`） | brain 全读面板仓的 `docs/` | 改成 bot 仓内的一份知识拷贝，或把「brain 读 docs」改成经 `/v1` 取（后者要新端点，前者更现实） |
| `gsv` 挂 `./:/srv:ro`（`:751`） | 千夏 TTS 容器整仓只读挂载 | 收窄成只挂 `config/bot/` 与模型目录 |
| `tests/test_smoke.py` | 一份文件同时断言两边（约 2 万行） | **拆成两份**，见 §1.4 |
| `docker-compose.yml` | 一个文件描述 14 个服务 | 拆成两个 compose 文件，共享的只剩「网络名 + 外部卷 + `/v1` 地址」 |
| `.env.example` | 一份，分三区 | 拆成两份，每份只留自己那组；见 §3.2 的 `:?` 坑 |
| `docs/v1-endpoints.json` | 契约清单，双向对账 | 归**面板仓**，bot 仓靠一份只读拷贝 + CI 对账（见 §5.2） |

### 1.4 最大风险：冒烟是一份文件

`tests/test_smoke.py` 现在既有面板断言（模板、门禁、审批、迁移）也有 bot 断言（白名单、戳、语音、
承诺、Telegram）。拆仓时它会变成「两边都要改、两边都不敢删」的文件。

- [x] **第一步已落（2026-11-19）**：`tests/smoke_owners.py` 是归属表——按 `# ---` 分节的
      出现顺序，给 101 节逐节标 `panel` / `bot` / `both`（当前 **bot 53 / panel 47 / both 1**），
      并用分节指纹兜住「有人插了一节但没归类」。CI 里第一步就跑它（不碰容器，纯文本）。
      - 命令：`python tests/smoke_owners.py`（自检）、`--table`（打表人眼过）、`--write`（改表后重算指纹）
      - 已实测：插入一节 → 立刻红（节数不符 + 指纹变了），删回去 → 绿
- [x] **切文件（2026-11-20 做完）**：`tests/test_smoke.py`（面板，48 节 / 1009 checks）与
      `tests/test_smoke_bot.py`（bot，54 节 / 1005 checks），地基搬到 `tests/smoke_common.py`
      （路径、`check()`/`bump()`、失败汇总、额度原值还原；两边 `from smoke_common import *`）。
      生成器是 `.stage/split_smoke.py`（读 `.stage/test_smoke.orig.py` 的备份，可重复生成）。
- [x] **验收判据**：两半加起来 **2014 = 拆之前那份的总数**。第一次切完只有 2000（少 14），
      原因是 5 行顶格的 `checks += N` 没被换成 `bump(N)`——它们加的是各自模块里的副本。
- [x] **收口那一节**（`both`）两边都保留，各自 `finish()` 打 PASS；`# --- 收口` 原来夹在中间也不算问题了。
- [ ] 面板仓删掉 bot 章节：**这一步已经等于做完了**（面板文件里没有 bot 的节，见 `tests/smoke_owners.py` 的守卫）
- [ ] 两边各加一条「对方仓库不该有的东西」断言：bot 侧不许 import `app/db.py`、面板侧不许 import
      `app/bot/`。**等拆仓落地那天加**——同一份工作树里两边都会在，现在加会误报。
- [x] **守卫**：`python tests/smoke_owners.py`（CI 已跑）——比两边节数（panel 47+both / bot 53+both）、
      `both` 那节两边都在、以及两份文件各自的节标题指纹。把一节贴回错的文件会立刻红。

**顺序很重要**：先把冒烟拆开再拆仓。反过来做，会有一次「两边都红、但不知道红在哪」的窗口。

---

## 2. 构建与镜像

- [ ] 两个镜像各自可独立构建：面板仓 `Dockerfile` + `Dockerfile.agent`，bot 仓 `Dockerfile.bot`
- [ ] **bot 镜像里不再有面板代码**：现在 `Dockerfile.bot` 仍从同一个 build context 拷 `app/`
      （先 `COPY app ./app` 再删面板文件的做法不能要）
- [ ] agent 镜像（819 MB）归面板仓（它跑的是流水线阶段），bot 仓不构建它
- [ ] 镜像推送：两个仓各自推 tag（`panel-<sha>` / `bot-<sha>`），别再依赖「本机 build 同一个 tag」
- [ ] 冒烟在 CI 里跑的是**镜像里的** `/srv`，不是工作树——按 §5.3 的验收命令确认

## 3. 配置与密钥

### 3.1 密钥清单（拆开之后每份密钥只有一个主人）

| 变量 | 主人 | 备注 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | 面板 | bot 不连库，拆仓后 bot 仓**不需要**它 |
| `LITELLM_MASTER_KEY` | 面板（网关在面板组里） | bot 经 brain → dsh 调模型，不直连网关 |
| `BOT_TOKEN` / `NAPCAT_REPORT_TOKEN` / `NAPCAT_TOKEN` | bot | 三把钥匙互相独立（`692e76b`） |
| `SERVICE_TOKEN` / `SERVICE_TOKEN_PREV` | **两边都要** | 面板签发、bot 持有；轮换必须先双令牌并存 |
| `SANDBOX_TOKEN` | 两边都要 | bot 取二维码走 sandboxd |
| `ALERT_WEBHOOK_*` / `BOT_ALLOWED_QQ` | 面板 | 告警腿在面板（`app/alerts.py`） |

### 3.2 必须先改掉的两条 `:?`

`docker-compose.yml:34` 与 `:161` 用了 `${POSTGRES_PASSWORD:?…}`、`${LITELLM_MASTER_KEY:?…}`，
而 compose 是**整份文件**解析——bot 仓的 compose 如果还留着这两行，`--env-file .env.bot` 一样会
被 `POSTGRES_PASSWORD` 打回。

- [ ] bot 仓的 compose 里**删掉**这两行（bot 不需要）
- [ ] 面板仓保留，并在 quickstart 里写明「这两个必须非空」
- [ ] 两仓各跑 `docker compose config -q` 证明自己那份能独立解析

### 3.3 PII

`git grep` 在受跟踪文件里命中 **301 处** PII（两个 QQ、域名、历史 IP、`brain/persona/people.seed.json`、
`brain/AGENTS.md:5`）。拆出去就等于把面板仓的历史复制一份到 bot 仓。

- [x] 决定（2026-11-19 用户拍板）：**不带历史** —— bot 仓用 **orphan 分支 + 一次提交**
      （git checkout --orphan bot-main → 只 git add bot 那些文件 → 一条初始提交）
- [x] 因此**不需要** git filter-repo（没有历史可脱敏）
- [ ] 但**当前工作树的文件本身**仍带 PII（git grep 301 处）：orphan 首提交前要过一遍
      rain/AGENTS.md、rain/persona/people.seed.json、config/bot/*，把 QQ 号/IP 换成占位
- [ ] 两仓各加一条 .github/workflows/guard.yml：命中 100000000|100000001 直接失败
      （不带历史也值得加：防止以后又把号写回去）

### 3.4 轮换脚本会同时改两边

`scripts/rotate-token.sh --bot` 只换 `BOT_TOKEN` 不碰 NapCat；但**改 `.env` 之后必须
`--force-recreate`**，而两仓部署时 `.env` 已经分家。

- [ ] 轮换脚本拆成两份（或加 `--repo panel|bot`），并分别带 `--force-recreate`
- [ ] 写进运维文档：轮换顺序是「先面板 `SERVICE_TOKEN_PREV` → 再 bot 新 token → 两天后删 PREV」

## 4. 网络与入口

- [ ] **网络名**：compose 顶部 `name: work-as-team` 会让默认网络叫 `work-as-team_default`。
      拆成两个 compose 文件后要么两张 compose 共用同一个 external network（推荐，`/v1` 直连最简单），
      要么走公网 + TLS（不推荐：多一跳、多一份证书）
- [ ] `cloudflared` **不在任何一个仓里**（2026-11-19 核实）：VPS 上跑的是宿主 systemd 单元
      （`systemctl is-active cloudflared` → `active`，`docker ps` 里**没有** cloudflared 容器），
      ingress 在宿主 `/etc/cloudflared/config.yml`，两条 hostname：
      `ssh.example.com → tcp://127.0.0.1:2222`、`panel.example.com → http://127.0.0.1:8010`，
      末尾 `http_status:404` 兜底。
      - [x] 归属：**宿主资产，不属于两仓任何一边**，拆仓不需要动它
      - [ ] `docker-compose.yml:603-610` 那段 `--profile tunnel` 的 `cloudflared` 是**从未启用的备选**：
            建议删掉（`CF_TUNNEL_TOKEN` 为空时它只会起一个跑不起来的容器，后来人会以为隧道在 compose 里）
      - [ ] bot 若要有独立子域：在**同一个隧道**的 `config.yml` 里加一段 ingress（并把 bot 端口发布到
            某个 127.0.0.1 端口），不需要第二个隧道、也不需要搬 cloudflared
- [ ] `PANEL_BOT_UPSTREAM` 在面板仓的 `.env` 里是**跨仓依赖**（填 bot 容器地址）。拆仓后它落在谁家？
- [ ] `/v1` 的地址、超时、重试口径写进两仓各自的 `docs/`（现在只有面板仓有一份契约）

## 5. 契约与 CI

### 5.1 `/v1` 版本化

现在契约是「只增不改」（`docs/bot-panel-decouple.md` §10）。拆仓后这条要靠**版本号 + 对账**落地：

- [ ] `/v1` 响应加 `schema` 字段或路径版本（`/v1` → `/v2` 只在破坏性变更时）
- [ ] `docs/v1-endpoints.json` 由面板仓生成，bot 仓存一份只读拷贝
- [ ] 两边 CI 各跑一次对账：面板仓「实现 ⊆ 清单」，bot 仓「清单 ⊆ 我调用的端点」——
      **两个方向，少一个方向就有一种错法看不见**

### 5.2 CI 现状（要复制到第二个仓）

- [ ] bot 仓的 CI 只做：`smoke_app`（纯数据断言）、`e2e_shared_mount`（要 agent 镜像 → 可选）
- [ ] 面板仓的 CI 保留 `smoke` + `e2e-sandbox`
- [ ] 两仓都必须有「对方不该存在」的守卫（§1.4）
- [ ] GHA 免费额度：现在每月 2000 分钟，2026-11-17 曾耗尽——拆仓会让提交数翻倍，
      先决定哪些路径 `paths-ignore`

### 5.3 验收命令（拆完必须能跑通这些）

```bash
# 面板单独起（不含 bot）
docker compose up -d && docker compose ps            # 期望 6 个服务在跑
curl -fsS http://127.0.0.1:8010/health | head -c 300 # 面板组件全绿，bot 相关为「没部署」

# bot 单独起（指向已跑起来的面板）
docker compose --env-file .env.bot -f docker-compose.bot.yml up -d
docker compose --env-file .env.bot -f docker-compose.bot.yml ps   # 期望 6 个服务
curl -fsS http://bot:8010/health                     # bot 组件全绿

# 契约对账
diff <(面板仓的清单) <(bot 仓的拷贝)

# 冒烟
docker compose exec -T app python tests/test_smoke.py     # 面板
docker compose exec -T app python tests/test_smoke_bot.py # bot
docker compose exec -T bot python tests/test_smoke_bot.py # bot
```

## 6. 数据与备份

- [ ] `pgdata` 归面板；bot 仓零数据库（`ba6d5ae` 之后已是事实，拆仓只是把它变成「不可能」）
- [ ] `brain-home`、`napcat-config` 归 bot；**这两个卷删了要重新扫码/丢记忆**
- [ ] 备份：`backup-hourly.sh` 只备份 postgres（面板）；bot 的记忆备份走
      `scripts/pull-brain-memory.sh`（现在靠人跑，拆仓后要不要 cron 化？）
- [ ] 恢复演练：按 `docs/deploy-vps.md` 那份三表行数校验（`tasks`/`submissions`/`notifications`）

## 7. 待拍板（我不该单方面定）

1. ~~`cloudflared` 归谁（§4）~~ —— 2026-11-19 核实为**宿主 systemd 资产**，不在任何仓里，这条不用拍了。
2. ~~历史要不要带过去（§3.3）~~ —— 2026-11-19 拍板：**不带**（orphan 首提交）。
3. ~~bot 仓的 `docs/` 知识底座从哪来~~ —— 2026-11-19 拍板：**经 `/v1` 取，不拷贝**。
   2026-11-26 已完成，三条子项逐条结账：
   - [x] 面板补了 `GET /v1/docs`（列表：`name/size/mtime/sha256`）+ `GET /v1/docs/{name}`
         （正文，`If-None-Match`/`If-Match` 走 sha256），只读、只要 `SERVICE_TOKEN`、
         路径锁在 `docs/` 下。`006d5c9` 把路由的 `:path` 去掉——带转换器的 `route.path` 会保留
         后缀，契约清单与实际路径永远对不上（他们自己踩到并写了进去）。
   - [x] bot 侧缓存写在 `docs-cache/`（宿主目录、不进 git，容器内 `/srv/docs-cache`），
         失效靠 sha256 比对：清单一致就只发一个请求，变了才取正文。`a8f5eef`。
   - [x] **`./docs:/docs:ro` 已删**：brain 现在挂 `./docs-cache:/docs:ro`（只读）。
         拆仓的最后一个跨仓挂载到此结束。
4. 两仓的版本对齐方式：bot 记录「兼容的 `/v1` 版本号」，还是记录「面板 sha」。
5. 镜像推送的目标（GHCR / 私仓 / 仍在本机构建）。

## 8. 建议的动手顺序

1. 拆冒烟（§1.4）——纯本地，可独立验证
2. 清跨仓挂载（`config/bot` 双挂、`docs`、`gsv` 的 `./`）——仍然单仓，动完照跑冒烟
3. 拆 `.env.example` + 两份 compose（§3.2、§4 网络名）——单仓里先跑通「两套 env-file」
4. 建 bot 仓（orphan 分支，不带历史）——CI 先只跑 smoke_bot
5. 面板仓删 bot 代码 + 加守卫断言
6. 两仓各跑一次 §5.3 的全套验收，再改生产

**停下来重来的信号**：任何一步需要「两边同时改才能跑」——说明还有没解掉的隐式依赖，
回去补契约，别硬拆。

### 8.1 第 2、3 步的落地记录（2026-11-20）

**第 2 步：清跨仓挂载**（三处，**全部落地，2026-11-26 收口**）

| 挂载 | 原来 | 现在 | 依据 |
| --- | --- | --- | --- |
| `gsv` | `./:/srv:ro`（整仓只读） | `./scripts/gsv_server.py:/srv/scripts/gsv_server.py:ro` + `./config/bot:/srv/config/bot:ro` | 它只用入口脚本与音色参数；整仓只读在拆仓后等于把两个仓都摊给它 |
| app 的 `config/bot` | `./config/bot:/srv/config/bot:ro`（整个目录） | `./config/bot/gsv-voice.json:/srv/config/bot/gsv-voice.json:ro`（**一个文件**） | `app/gsv.py:78` 只 `open(profile_path())` 一处，给 `/persona` 报音色档位；目录里其余东西（表情卡、口令词表、人格）都属于 bot 组 |
| brain 的 `./docs` | `./docs:/docs:ro` | `./docs-cache:/docs:ro`（**已换，2026-11-26**） | 面板交付 `/v1/docs` 后，bot 侧 `app/bot/docs_cache.py` 把 65 份拉到 `docs-cache/`；跨仓依赖变成「一份本地缓存」 |

`config/bot` 的「双挂」因此从「目录级两份」变成「bot 一份目录 + app 一份文件」——拆仓那天只把 app 那一行换掉，不再牵动 bot 的目录。

**第 3 步：两份 compose + 两份 env**

- 新 `docker-compose.bot.yml`：**六个服务**（`bot` / `napcat` / `brain` / `stt` / `gsv` / `redis-bot`），`name: wat-bot`；默认网络声明成 `external: true` 的 `work-as-team_default`（与面板共用一张网，bot 才解析得到 `app:8010` / `sandboxd:8091`）；五个命名卷全部 `external: true` 指面板那份卷名（`work-as-team_brain-home` 等）——**换文件不该等于换卷**，登录态与记忆都在卷里。跨组依赖（`app`、`sandboxd`）不写成 `depends_on`（compose 只能看见同一份文件里的服务），改成注释 + 启动顺序「先面板、后 bot」。
- 新 `.env.bot.example`：只有第二、三区（`SERVICE_TOKEN`/`API_BASE_URL`、QQ 通道、分寸、音色、大脑、Telegram、同机组合项）。**不含** `POSTGRES_PASSWORD` 与 `LITELLM_MASTER_KEY`——那两条是 `${VAR:?}` 形式、整份文件解析，bot 侧永远不该引入。
- 验证（VPS，未切换生产）：`docker compose -f docker-compose.bot.yml config -q` → OK；`docker compose config -q` → OK；`-f docker-compose.bot.yml config --services` → 恰好那六个；`docker compose --profile bot config --services` → 12 个（面板 6 + bot 6），说明两份文件此刻是同一套事实的两种切法。
- **生产仍在跑单文件**（`docker-compose.yml` + `--profile bot`）。切换是可回滚的一步，备查：
  ```bash
  docker compose --profile bot stop bot napcat brain stt gsv redis-bot   # 点名，别整栈
  docker compose -f docker-compose.bot.yml up -d                         # 用新文件起 bot 组
  ```
  切换前先 `docker compose -f docker-compose.bot.yml config --services` 核服务名；切换后 `bash scripts/smoke-locked.sh` 两半应全绿。注意 `--profile bot stop` **不带服务名**会停整栈（`docs/deploy-vps.md` §21.1）。

**当场发现、留给第 4 步的一条**：app 镜像里**仍然烤着一整份 `config/bot/`**——`Dockerfile:22` 是 `COPY . .`，而 `.dockerignore` 没排除它。所以做完挂载收窄之后，`docker compose exec app ls /srv/config/bot` 还能看到表情卡、`bot-persona.md`、`bot-triggers.json`（那是镜像层里的副本，不是挂载）。拆仓时二选一：`.dockerignore` 里排掉 `config/bot`，或面板镜像改成逐目录 `COPY`。**这不只是干净问题**——`brain/persona/people.seed.json`、`config/bot/*` 都在那 301 处 PII 里，镜像推到任何 registry 就等于把 PII 一起推出去。

**第 3 步的真机验证（2026-11-20，未切生产）**
- `docker compose up -d app` 重建后 `docker inspect work-as-team-app-1`：`/root/work-as-team/config/bot/gsv-voice.json -> /srv/config/bot/gsv-voice.json`（只这一个文件）。
- `docker compose --profile bot up -d gsv` 重建后：三条挂载 `scripts/gsv_server.py`、`config/bot`、`/root/gsv`——`./:/srv:ro` 已消失。
- `/health`：`gsv ok 在，模型未加载（第一条要等加载）`、`stt ok 在，模型已进内存`、`bot ok`；唯一红是 `napcat`（整机重启后掉登录态，等扫码）。
- `bash scripts/smoke-locked.sh` 退出码 0（面板 1009 + bot 1005）。

### 8.2 第 4 步：bot 仓已建（2026-11-20，orphan 首提交 `59c3dc3`）

**仓在哪**

| 名称 | 地址 | 说明 |
| --- | --- | --- |
| 本地工作树 | `D:\DSh\work-AS-team-bot` | 独立目录，与面板仓无 git 关系 |
| `origin` | `D:\DSh\repos\work-as-team-bot.git`（裸库） | 本机备份 + 局域网克隆源 |
| `github` | `git@github.com:example-owner/parter-bot.git`（private） | 远端；`HEAD = origin/main = github/main = 59c3dc3` |

**怎么建的**：`.stage/build_bot_repo.py` 从面板仓拷 `app/bot/**`、`brain/**`、`packages/persona/**`、`config/bot/**`、`web/bot.*`、`Dockerfile.bot`、`requirements.txt`、`docker-compose.bot.yml`、`.env.bot.example`、`tests/{test_smoke_bot.py,smoke_common.py}` 与九个 bot 脚本，然后按下面的表切断六处 `from ..`、把 228 处 PII 换成占位；仓内 **170 文件 / 1.77 MB**。

**切断的六处**（每一处都写了理由，理由比代码重要）

| 原依赖 | 改成 | 为什么 |
| --- | --- | --- |
| `from .. import agent`（`bot_chat.py:32`） | 删掉兜底，改一句 fail-closed 失败话术 | 独立仓没有备用模型；静默换模型会让人格、额度、记账三件事都不可追溯 |
| `from .. import templates`（`tasks_entry.py:26`） | `app/bot/template_catalog.py`：先问 `GET /v1/templates`，失败退 `("default","kaggle","conflict")` 与 `BOT_TASK_DEFAULT_BUDGET`（20.0） | 模板是面板的资产；但有兜底才不至于面板一抖就谁都建不了任务 |
| `from .. import nav`（`pages.py:18`） | `web.env.globals["nav_items"] = lambda: []` | 独立仓不嵌在面板导航里 |
| `from .. import bot_push`（`bot_panel.py:38`） | 本仓 `app/bot/token_check.py`（`hmac.compare_digest`） | 那是个 12 行的鉴权函数，不值得跨仓 |
| `from . import db`（`bus.py`） | 重写成 `POST /v1/events` 客户端，只收 `bot./group./whitelist.` 前缀 | bot 早就不带 `DATABASE_URL`，但 `bus` 一 import 就把面板 db 层拉进来了——**这是最隐蔽的一条**，靠 `import` 静态检查看不出来，只有打镜像后才显形 |
| `config`/`file_text`/`tts`/`gsv`/`auth` | 随仓带走（整份复制） | 它们只被 bot 用，或 bot 需要独立读盘/鉴权 |

**脱敏**：`100000001→1000100010`、`100000000→1000100011`、`100000002→1000100012`、`1000001→2000100010`、`1000002→2000100011`、`panel.example.com→wat.example.invalid`、`203.0.113.10` 与五段历史 IP → `203.0.113.10–16`；复查残留 **0**。

**验收（都在 VPS 上做的，本机 Docker Desktop 当时没起）**

1. `git clone -b main /root/parter-bot.bundle /root/parter-bot` → `git log --oneline -1` = `59c3dc3`。
2. 用**既有镜像**挂载新仓跑 import：19 个 bot 模块全部 `ok`，`bad: 0`——六处切断没有漏掉目标（`app.bus` 落在 `app/bus.py`，不是 `app/bot/bus.py`）。
3. `docker compose -f docker-compose.bot.yml config -q` → 0；`config --services` → 恰好六个。
4. 真打镜像：`docker compose -f docker-compose.bot.yml build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple bot` → 成功（默认 `pypi.org` 在这台机器上慢到 8 分钟还在下 19 MB 的 `jieba`，换镜像源 3 分钟内完事）。
5. 新镜像内含**只有 bot 那一半**：`python /check.py` → `bot modules ok`、`panel modules present: []`（`app.worker`/`app.api_v1`/`app.bot_panel`/`app.kill`/`app.nav` 都不在）、`templates: ['default','kaggle','conflict']`。

**v0 已知缺口（写进了 bot 仓 README）**：`GET /v1/templates`、`GET /v1/docs`、进程内 `bus` 只在本进程（跨仓订阅要靠 `/v1/events` 轮询）、bot 仓还没有 CI、`COPY . .` 未瘦身（镜像里还带着 `tests/`、`Dockerfile.bot`）。

**这一步没动的**：面板仓的 bot 代码一行没删——那是第 5 步，删之前先把守卫断言写好（`grep -rn "from \.bot\|import bot" app/` 必须为空、`app/bot/` 目录不存在、`/bot` 页消失）。

### 8.3 第 4 步之后的真机切换：生产 bot 已改由 bot 仓镜像来跑（2026-11-20）

按「① NapCat 登录恢复 → ② bot 仓接真实消息跑一轮 → ③ 再删面板那份」的顺序做。② 的结果：

```bash
cd /root/work-as-team && docker compose stop bot           # 停面板那份
cd /root/parter-bot && docker compose -f docker-compose.bot.yml \
  --env-file /root/work-as-team/.env up -d --no-deps bot    # 起 bot 仓那份，--no-deps 复用现有 redis-bot
```

| 证据 | 读数 |
| --- | --- |
| 新容器 | `wat-bot-bot-1 Up (healthy)`，`docker logs` 里 `POST /api/bot/onebot 200` 与 `brain 答完 total=3413ms boot=1707ms first=3335ms rounds=1 replies=8` |
| NapCat | `18:21:55 妲霏雨 \| 发送 -> 私聊 在了，自检收到。` |
| `events` 表 | `23721 bot.message {"chat":"private:…","msg_kind":"private"}` / `23722 bot.reply {…,"pieces":1}`——**经 `POST /v1/events` 写入**，证明重写后的 `app/bus.py` 在真机可用 |

两个坑：入站闸认 `NAPCAT_REPORT_TOKEN`（拿 `BOT_TOKEN` 去探会 401）；`docker exec` 看环境变量只看长度，别把值打到命令行。

**要点**：现在**同一套 bot 语义跑在两处代码上**——面板仓 `app/bot/**` 还躺着（不再运行），生产跑的是 bot 仓镜像。所以第 5 步之前，谁去面板仓跑 `docker compose --profile bot up -d` 就会多起一个 `work-as-team-bot-1`，两个容器各回一句。要起就点名服务，别整组。

### 8.4 交接给面板线：第 5 步与三条接口（2026-11-20）

> **状态（2026-11-26）：A/B/C/D 全部已交付，本节保留作「为什么这么删」的依据，不再是待办。**
>
> | 项 | 交付 | 证据 |
> | --- | --- | --- |
> | A 删面板仓 bot 代码 | `app/bot/**`、`web/bot.{html,css,js}`、`tests/test_smoke_bot.py`、`config/bot/**` 均已删；`docker-compose.yml` 无 `bot:` 服务；`config/gsv-voice.json` 已挪到 `config/` | 工作树实测；生产只剩六个面板容器，没有多出 `work-as-team-bot-1` |
> | B `GET /v1/templates` | 上线 | bot 实测 `items 11`（每项带 `budget.usd`，可为 `null`） |
> | B `GET /v1/docs` + `/v1/docs/{name}` | 上线（`006d5c9` 修掉 `:path` 让契约清单与实际路径一致） | bot 实测 `items 8 / files 65`，65 份 sha256 与正文一致；`If-None-Match` 304、越界 404、无令牌 401 都验过 |
> | B `POST /v1/events` 按 `client_id` 幂等 | 上线 | bot 的 `bus.publish(..., client_id=…)` 重发不再记两条 |
> | C 不交的三件 | 未动（本来就是宿主/bot 仓的事） | — |
> | D 验收 | `/bot` 走反代仍 303→登录、`/api/bot/state` 401、bot 冒烟 942 绿 | 2026-11-26 复核 |
>
> 三条接口上线之后 bot 侧已经用上：文档缓存把 65 份拉进 `docs-cache/`，`brain` 的
> `./docs:/docs:ro` 已换成 `./docs-cache:/docs:ro`（拆仓最后一个跨仓挂载到此结束，`a8f5eef`）。

bot 仓那一半的准备工作到此为止——**冒烟在重建后的镜像里 `PASS 897 checks`**（`cfff77b`），
`/health` 自己报 `stt`/`gsv`，写事件走 `/v1/events`，读全走 `/v1`。所以第 5 步可以交给面板线做，
但**必须按下面的顺序**，因为它同时动运行中的服务。

#### A. 面板线要做的删除（一次提交一件事）

| 删什么 | 先确认 | 删完的判据 |
| --- | --- | --- |
| `app/bot/**`（27 个 py） | `python -c "from app import optional; print(optional.bot())"` 在删前应返回 `<module 'app.bot'>`（说明加载器还活着），删后返回 `None` | `grep -rn "from \.bot\|from app\.bot" app/ \| grep -v "app/optional.py"` 为空 |
| `web/bot.html`、`web/bot.css`、`web/bot.js` | `/bot` 由 bot 容器出页、面板只反代 | `app/bot_proxy.py` 的 40 行保留、`/bot` 仍 200（经反代） |
| `config/bot/**` | **`config/bot/gsv-voice.json` 不能一起删**：`app/gsv.py:78` 在读它 | 先把该文件挪到 `config/gsv-voice.json`，改 `app/gsv.py` 的 `DEFAULT_PROFILE` 与 compose 的单文件挂载，再删目录 |
| `tests/test_smoke_bot.py`、`tests/smoke_common.py`、`tests/smoke_owners.py` | bot 仓已有自己那份（897 条） | 面板 CI 只剩 `tests/test_smoke.py` 一条命令 |
| `docker-compose.yml` 的 `bot` 服务与 `.env.example` 的 bot 区 | 生产 bot 已由 `docker-compose.bot.yml` 起 | `docker compose config --services` 少一个；`--profile bot` 不再存在 |
| `.github/workflows/ci.yml` 的 bot 那一步 | 上面删完 | CI 里只有面板冒烟 + e2e-sandbox |

**四个调用点**（面板侧已经改好三个，别改回去）：
`app/notify.py` 的 `_post_qq()` 走 `BOT_SAY_URL` + `X-Bot-Token`（收件人由 bot 定）；
`app/monitor.py` 的 tick 用 `BOT_TICK_IN_PANEL=0` 关掉；
`app/worker.py` 走 `bot_push.forward()` → `POST {bot}/api/bot/task-push`（bot 仓 `bot_panel.py:517` 已有这个口）；
`app/notify.py:61` 的 `bot.whitelist_qqs()` 现在走 `optional.bot()`，拆仓后返回 `None` → 收件人显示为空串
（**只影响页面展示**，真正发不发由 `BOT_SAY_URL` 与 bot 自己的白名单决定；想让页面显示号码才需要读 `app/bot_store.py`）。

**守卫断言**（和删除同一次提交，否则删早了没人发现）：
`app/bot/` 不存在、`from .bot` 为空、`/bot` 仍可经反代访问、`BOT_SAY_URL` 在 `.env.example` 的面板区里。

#### B. 面板线的三条接口（bot 侧正在等它们，缺了只是降级不是故障）

1. `GET /v1/templates` —— bot 的 `app/bot/template_catalog.py` 先问它，失败退 `("default","kaggle","conflict")`。
   形状建议：`{"templates": [{"id": "default", "name": "默认", "budget": {"usd": 20}, "stages": [...]}]}`。
2. `GET /v1/docs` + `GET /v1/docs/{name}` —— brain 的 `./docs:/docs:ro` 就等这个才能拆；
   建议 `{"docs": [{"name","size","mtime","sha256"}]}`，正文带 `If-None-Match`，`name` 限 `[A-Za-z0-9._/-]`。
3. `POST /v1/events` 的**按 `client_id` 幂等** —— bot 的 `bus.publish(..., client_id=…)` 会带同一个键重发；
   服务端不去重的话，一次超时重发就记两条 `bot.reply`。

另两条已提过、仍开放：`/v1/tasks` 去重命中时 `event_id` 回原事件 id（现在回 `null`）、
`budget_usd` 按命中行取（现在回本次请求的值）。

#### C. 不交给面板的三件

1. **NapCat 登录态**：只能人工扫码（宿主 `scripts/qr-url.sh --refresh --png`），与两仓都无关。
2. **bot 仓自己的 CI 与镜像瘦身**：`Dockerfile.bot` 还是 `COPY . .`（带着 `tests/`），bot 仓也还没有 workflow——这是 bot 仓的事。
3. **宿主 cron / 备份 / 隧道**：`cloudflared` 是宿主 systemd 资产（`docs/split-repo-checklist.md` §4），两仓都不持有。

#### D. 交接后的验收（面板线删完自己跑一遍）

```bash
docker compose config -q && docker compose --profile bot config -q   # 后者应当只剩极少服务或直接报未知 profile
docker compose up -d app && bash scripts/smoke-locked.sh             # 面板那份应全绿（bot 那一半已随代码删除）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8010/bot   # 200：反代仍然通
docker exec work-as-team-app-1 python -c "from app import optional; print(optional.bot())"   # None
```

bot 仓那份的验收（我自己跑）：

```bash
cd /root/parter-bot && docker exec wat-bot-bot-1 python tests/test_smoke_bot.py   # PASS 897
```

### 8.5 生产已经切过去了：六个服务全归 bot 仓（2026-11-22）

§8.2 之前只验过「`bot` 一个服务来自 bot 仓」，`napcat/brain/stt/gsv/redis-bot` 还在面板 compose 里。
22:28 整机重启把 NapCat 打掉登录态（**扫码无论如何要做**），于是顺手把剩下五个一起切了——
这是零额外代价的窗口：掉线期间没有消息在跑。

**切换动作**（宿主，按这个顺序）：

```bash
# 1) 面板那边点名停（不能整组停，--profile bot stop 会连默认组一起停）
cd /root/work-as-team && docker compose stop redis-bot napcat brain stt gsv

# 2) bot 仓这边起来，复用面板那份 .env（不复制，免得两处漂）
cd /root/parter-bot && docker compose -f docker-compose.bot.yml \
    --env-file /root/work-as-team/.env up -d redis-bot napcat brain stt gsv
```

结果：`wat-bot-{bot,brain,napcat,stt,gsv,redis-bot}-1` 六个都在 `wat-bot` 项目下；
面板只剩 `app/postgres/redis/litellm/sandboxd/dsh-runner`。**§8 那张「bot 组可整组独立起」的表到这一刻才真的成立。**

**记忆跟着过来了（有备份）**：

```bash
tar czf /root/wip-cutover/brain-runtime-20261121-223243.tgz -C /root/work-as-team/brain memory persona   # 88 KB
rsync -a /root/work-as-team/brain/memory/ /root/parter-bot/brain/memory/
chown -R 10001:10001 /root/parter-bot/brain/memory /root/parter-bot/brain/inbox
```

- `brain/persona/*` 逐个比过 md5：`appraisal.md`/`memory.md`/`pack.json`/`voice.md` 相同；
  **`people.seed.json` 故意没同步**（面板那份带真实号码，那是入库文件）→ 回滚成 bot 仓的脱敏版。
  运行时数据在 `people/*.md` 里，不受影响。
- `brain/inbox` 在 VPS 检出里不存在（gitignore）→ 手动 `mkdir -p` 再 chown。

**三条只在真机出现的教训**：

1. **构建必须带镜像源参数**。`build brain` 第一轮 70 分钟没走完——默认 `deb.debian.org` 卡在
   `libicu72`(9.4 MB)。Dockerfile 早有 `ARG APT_MIRROR`，加上就好：
   `--build-arg APT_MIRROR=mirrors.cloud.aliyuncs.com --build-arg NPM_REGISTRY=https://registry.npmmirror.com`；
   bot 镜像同理用 `--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`（8 分钟 → 3 分钟）。
2. **抽仓漏了 `brain/vendor/crop-zoom-src.tar.gz`**（18 KB）→ `failed to compute cache key`。
   `.gitignore` 本来就给它留了例外，是文件没跟着搬。
3. **观测脚本的 brain 路径写死在 `$REPO/brain`**——记忆搬走之后它们读的是一个不再更新的目录，
   症状不是报错而是**读数冻住**（窗口内永远 0）。已改成 `BRAIN_DIR` → 同级 `parter-bot/brain` → 本仓 `brain`，
   并让缺目录直接报错（`9825c5c`）；bot 仓那份按本仓容器名取样（`f079fcd`）。

**回滚**（30 秒，随时可用）：

```bash
cd /root/parter-bot && docker compose -f docker-compose.bot.yml stop napcat brain stt gsv redis-bot
cd /root/work-as-team && docker compose up -d redis-bot napcat brain stt gsv
```

**切完之后还欠的（2026-11-26 更新）**：§8.4 的删除与三条接口都已完成（见该节顶部状态表）——
`app/bot/**` 不在仓里，也就不会有 `work-as-team-bot-1` 抢消息这条路；
`/v1/templates`、`/v1/docs`、`/v1/events` 幂等均已上线，bot 侧已接。
`scripts/observe.sh` 与另外四个统计脚本仍两仓各有一份（面板那份靠 `BRAIN_DIR` 读 bot 的记忆，
读数是对的；bot 仓那份按本仓容器名取样）——这是**刻意保留**的，不是待办：两边跑的读法本就不同。

