# CHANGELOG

本项目的所有重要变更都记在这里。格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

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
