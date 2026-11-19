# 并行改动约定（bot 线与面板线同工作树）

结构解耦（C 步，`77b3705`…`f7dc26e`）解决了「bot 的代码归 bot」，但**两路人马仍然共用**
一棵工作树、一个 `app` 容器、一套数据库与 Redis、一台 VPS。这一页是那部分的分工与纪律。

## 1. 谁拥有哪些文件

| 归属 | 目录/文件 | 说明 |
| --- | --- | --- |
| bot 线 | `app/bot/**`、`web/bot.html`、`app/sandboxd.py`、`scripts/qr-url.sh`、`scripts/persona-*`、`brain/**` | 改这些不用打招呼 |
| 面板线 | `web/{index,approvals,monitor,kill,deliverables,schedule,config,task}.html`、`web/_nav.html`、`app/nav.py`、`app/api_v1.py`、`app/settings.py` | 同上 |
| 冷文件（改前先说一句） | `tests/test_smoke.py`、`docker-compose.yml`、`.env.example`、`docs/handoff.md`、`app/db.py`、`app/main.py`、`app/bus.py` | 两侧都要动，最容易被 `git add -A` 扫走 |

`app/main.py` 里 bot 相关的只有三行：`optional` 的 import、`BOT = _optional_bot()`、
`if BOT is not None: BOT.install(app, nav)`。bot 线要动它只动这三行。

## 2. 两件必须串行的事

1. **冒烟**：用 `bash scripts/smoke-locked.sh`（文件锁，默认最多等 15 分钟）。
   直接 `docker compose exec -T app python tests/test_smoke.py`（和 `tests/test_smoke_bot.py`）只允许一个人在做时用——
   它会清 `wat:bot:*` 键、写 `smoke.*` 事件、吃 brain 当日额度，并行跑结论不可信。
2. **VPS 部署**：`build --no-cache` + `up -d` 同一时刻只允许一路。另一路在等，否则
   两边的镜像/容器互相覆盖，「谁在跑什么代码」说不清。

## 3. 提交纪律（踩过 3 次）

- 不许 `git add -A`、不许 `git add .`、不许 `git commit --amend`（会把对方已 stage 的东西卷进来）。
- 只按 hunk 挑自己的：`.stage/stage_mine.py`，或显式列文件名。
- 提交后必须看 `git show --stat HEAD`——`git add` 带一个不存在的路径会**整条失败**，
  前面的文件一个都没进去（`f496075` 就是这么只剩一行删除的）。
- 推之前 `git status --porcelain --untracked-files=no`：**别人的未提交改动应该还在**，
  如果不见了，说明被你的命令吞了。

## 4. `/v1` 契约（面板线维护，bot 线消费）

- 字段只增不改：可以加键，不许删键、不许改名、不许改类型。
- 错误码稳定：`401` 没令牌、`404` 资源不存在（含「没装 bot」→ `404 bot_not_installed`）、
  `409` 状态不允许（如重复 approve）、`400` 参数错。客户端按 `code` 分支，不解析文案。
- 令牌：`Authorization: Bearer <SERVICE_TOKEN>`；轮换期间接受 `SERVICE_TOKEN_PREV`。
- 机检（建议）：冒烟里对每个 `/v1` 端点做「返回键集合 ⊆ 基线文件」的子集断言，
  删键或改名立刻红。

## 5. 现在的边界

- **数据面还没解耦**：bot 仍 `from .. import db` 直读（10 个文件 38 处），`/v1` 里 0 处调用。
  那一轮开工时要先说一声——因为同一批端点会两边同时被动。
- 事件总线只有一条：`app/bus.py`（`publish` 先落表再派发）。别再养第二个。
  订阅方只做**旁路**（计数、面板刷新），需要「发不发、发什么」的决策留在生产者里——
  推送去重、免打扰、`sent` 回执都属决策。
