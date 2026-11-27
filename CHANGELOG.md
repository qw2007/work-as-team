# CHANGELOG

本项目的所有重要变更都记在这里。格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [0.4.1] — 2026-11-27

这一版只做**可观测性与发布链路**：把 bot 的守卫读数并进面板 `/health`，把「能不能部署」
从 GitHub Actions 搬到宿主 cron，顺手修掉拆仓后必然失败的两处轮换脚本。

### 新增

- `/health` 的 `bot` 组件现在会读 bot 容器 `/health` 里 `guard` 组件的 detail 并追加：
  形状是 `原 detail；bot 守卫：<detail>`，`ok` 与运算（bot 守卫红 → 面板这条也红）。
  契约写死：**四个字段 `{at, ok, hits, took_seconds}` 是契约，其余是扩展，消费方必须忽略未知键**；
  `guard` 存在但缺 `ok` 时**不转录**（缺字段既不当干净也不当红）。
- `scripts/host-ci.sh`：宿主 CI，依次 `docker info` → `docker compose config -q` →（可选）构建并重建
  app → 轮询 `/health` → 镜像内冒烟（`BOT_BRAIN_URL` 指向关着的端口）→ `scripts/guard.sh`；
  日志默认 `/var/log/wat-ci.log`，末尾固定三行 `RESULT: PASS|FAIL` / `checks=<n>` / `at=<ISO8601>`，
  退出码 0/1/2。已装 cron（`30 4 * * *`，`--no-build`）。

### 变更

- `docs/handoff-bot-v1-reconcile.md` 按 bot 侧实测校正五处：清单是**裸数组**（字段
  `{method,path,required[],response_keys[]}`，无 `auth`）；取方法按函数名
  （`get`/`get_raw`/`post`）而不是按 `json=` 猜；`/v1/bot/settings` 自 `f5db62b` 起是并集
  （面板六键 + `BOT_*`，带 `source`）；幂等拆成两条语义（`/v1/events` 的 `client_id` 与
  `/v1/tasks` 的 `created_by+title+30 分钟`）；断言用 `Path.is_relative_to` 与
  `glob("docker-compose*.yml")` 而不是写死单文件名。

### 修复

- `scripts/rotate-token.sh`：不再写死 `onebot11_100000001.json`，解析顺序改为
  `NAP_CONFIG_PATH` > `NAPCAT_ACCOUNT` > 容器内唯一一份 `onebot11_*.json`（零份或多份明确报错中止）。
- `scripts/rotate-token.sh`：NapCat 相关命令按**栈**路由（`NAP_COMPOSE_FILE` > main compose 含
  `napcat` > `docker-compose.bot.yml` > 默认），拆仓后 `docker compose cp napcat` 不再必然失败。

### 已知限制

- 面板的 `guard` 只扫面板仓；bot 仓的守卫读数由 bot 自己产出，面板仅转录，不合并判断。
- GitHub Actions 额度仍未恢复（12-01 重置），`image-check` 本版未跑；镜像哨兵以 ACR 上的
  `v0.4.1` 与 `<sha12>` 两个 tag 为准。

### 验证记录

```text
GET /health                → 200, status=ok, degraded=[], 21 组件（bot 行含 bot 守卫读数）
tests/test_smoke.py        → PASS 1021 checks, 11 templates, all references resolve
scripts/host-ci.sh --no-build → RESULT: PASS / checks=5 / at=2026-11-27T22:20:22+08:00
scripts/guard.sh           → 全绿（pii 干净 321 文件；history 逐值 8 条 0 命中）
git status --porcelain     → 0 条（本机与 VPS 同 HEAD）
```

## [0.4.0] — 2026-11-26

这一版的主线是**拆仓收口**：面板仓只留面板，bot 拆成独立仓；同时把 `/v1` 契约、
历史清洗和备份运维补到可以对外交付的状态。

### 新增

- `/v1/templates` 每项带 `budget: {usd}` 对象（保留 `budget_usd` 兼容老客户端）；
  无预算字段的模板回 `budget.usd = null`，由调用方决定如何展示。
- `/v1/bot/settings` 的可写名单加入 `BOT_BALANCE_MIN_CNY`（显式列举，`BOT_` 前缀不放行）。
  注意：写口可写，但 `/v1/bot/settings` 的读口只列 `app/settings.py` 白名单六键，
  读回要走 `db.get_setting()`。
- `/v1/docs` 增加 `files`：`docs/` 顶层 65 份 Markdown 的 `name/size/mtime/sha256`。
- `GET /v1/docs/{name}`：返回文档正文，`ETag="<sha256>"`，`If-None-Match` 命中回 304；
  拒绝 `..` 与绝对路径（`relative_to` 兜底）。
- 并行池 `WORKER_THREADS`（默认 1，实测 8 线程各占一个 `wat-worker-N`，无串写）。
- 沙箱并发闸 `SANDBOX_CONCURRENCY`（`app/sandboxd.py` 的 `threading.Semaphore`）。
- 出口验收 `verify`：模板可声明 `verify: {name, expect_exit}`，门禁全绿后跑一次，
  失败先给执行者一个修复回合，再失败才升级。
- 升级链 L0–L3（`config/escalation.yaml` + `app/escalate.py`）与 `rework` 回退。
- 日程 `/schedule`（cron + misfire 跳过 + `max_concurrent` 限流）。
- 界面：浅/深主题、背景图与背景视频通道（`/bg`、`/bgv`）、手机端布局、讨论区独立成页。

### 变更

- 拆仓：面板不再内置 bot。`/v1` 是程序口（`SERVICE_TOKEN`），`/api` 是页面口（cookie）；
  QQ 通知改走 bot 的 `BOT_SAY_URL`，面板侧 fallback 已删。
- `/v1` 契约清单 `docs/v1-endpoints.json` 扩到 24 条，冒烟**双向**比对（清单里的必须真挂上，
  挂上的必须写进清单）。
- 备份策略：异地备份 `BUCKET` 补上；每小时备份只推「每天第一份」到 OSS，
  清理远端多余 hourly 时必须用**本机**文件名做 keep 判据。

### 修复

- `Dockerfile` 的 `COPY . .` 改为 `COPY --chown=app:app . .`：此前 `config/providers.env`
  保持宿主 `root:root 600`，容器以 uid 10001 运行会读不到，配置页 500。
- 冒烟里 `notify` 的两条断言曾 monkeypatch 被测对象本身，改成直接断言真实返回值。
- `ossutil config` 在非交互下 `rc=1` 且**静默不写文件**，改为直接写 `/root/.ossutilconfig`。
- 删除第二轮清洗后仍指向旧提交的三个 tag（`persona-baseline-2026-10-30`、`v0.2.0`、`v0.3.0`），
  详见 `docs/packaging-b-history-scrub.md` §7。

### 安全

- `scripts/pii-scan.sh`：形状判据 + 可选 `.pii-hard.local` 硬名单，`--strict` 缺硬名单即 `exit 2`；
  `.pre-commit-config.yaml` 以 `--staged --strict` 强制。
- 历史清洗两轮（`git filter-repo` 字面量规则）+ `reflog expire` + `gc --prune=now`；
  验收脚本 `scripts/history-value-check.sh` 逐值 `git log --all -S`。
- 密钥轮换：DeepSeek、Kaggle、Cloudflare Tunnel token、阿里云 RAM AccessKey 全部换新；
  app 不再挂宿主 `/var/run/docker.sock`（走 `docker-socket-proxy`）；SSH 改 2222 + 安全组白名单。

### 移除

- 面板仓内的 bot 子系统：`app/bot/**`、`web/bot.*`、`config/bot/**`、相关测试与 compose 服务。
  保留 `bot_proxy`（`/bot` 入口）、`bot_push`、`bot_store`、`app/gsv.py`、`config/gsv-voice.json`。

### 已知限制

- `bench`、`noop` 两个模板没有预算字段，`budget.usd` 为 `null`。
- GitHub Actions 的 2000 分钟额度本账单周期已用尽，本版 CI 未跑；版本验收以
  本机与 VPS 的同一套读数为准（见下）。

### 验证记录

```text
docker compose ps          → 6 服务 Up（app/litellm/postgres/redis healthy）
GET /health                → 200, status=ok, degraded=[], 20 组件
tests/test_smoke.py        → PASS 994 checks, 11 templates, all references resolve
scripts/history-value-check.sh → 逐值检查 8 条，命中 0 条 (rc=0)
scripts/pii-scan.sh --strict   → 模式=all 文件=321 形状=on 硬名单=on，干净 (rc=0)
git status --porcelain     → 0 条（本机与 VPS 均同 HEAD）
```

## [0.3.0] 及更早

`v0.2.0`/`v0.3.0` 两个 tag 在历史清洗第二轮后指向未清洗的旧提交，已于 2026-11-26 删除。
早期变更请查 `git log`（`main` 分支已完整清洗）。
