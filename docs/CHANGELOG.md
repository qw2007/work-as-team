# CHANGELOG（历史，截至 v0.3.0）

> **这份已冻结、不再更新**：它只记到 v0.3.0，保留是为了 `v0.1.0`–`v0.3.0` 的里程碑原文
> （仓根 `CHANGELOG.md` 的「[0.3.0] 及更早」只留一句「查 `git log`」）。
> **当前变更看仓根 [`../CHANGELOG.md`](../CHANGELOG.md)**（已到 v0.5.0）。

按里程碑记，不按文件记。每一版的验收证据都在 `work-as-team-plan-design` 仓的
`docs/handoff.md` 第六节与 `docs/backlog.md` 里，这里只留「什么时候能做什么了」。

## v0.3.0（未发布）

- **自动提交（E2）**：`submissions` 表、`SUBMIT_ENABLED` 开关、`DAILY_SUBMIT_MAX` 日配额，
  前置门禁是 `Q11/Q12/Q8/Q9` 最近一次全 pass；`dry_run` 默认且不占额度。任务页「提交到比赛」
  区列出行数、sha256、状态与 LB 分数。
- **面板（E3 / E4）**：失败任务可从已跑过的阶段重跑（工作区不清空）；任务时间线把阶段起止、
  门禁、事件与决策合成一条流（CDP 实测通过）。

## v0.2.0（2026-10-26）

可以「一台云主机 + 一个域名，自己用」的状态。

- **日程（D11）**：`schedules` 表 + 15 秒调度线程 + `/schedule` 页（PUT、保存前校验、
  多实例租约闸门），真触发 e2e `tests/e2e_schedule.py`。
- **Kaggle 实验执行（D15）**：门禁 `Q10` 在沙箱里跑 `src/run_experiments.py`，读数当证据。
- **Kaggle 提交物（D16）**：门禁 `Q11` 生成 `submission.csv`、`Q12` 校验表头/行数/ID 集合。
  任务 #76 在真 Titanic 数据上跑到 `done`。
- **公网入口（M0 / M1）**：Cloudflare Tunnel + Access，`Cf-Access-Authenticated-User-Email`
  即 actor；源站 8010 不对公网开放；应用内口令是第二因素。
- **QQ bot（M2 / M3）**：NapCat + OneBot 反向上报，`X-Signature`（HMAC-SHA1）验签，
  白名单一人；命令 `/status /tasks /kill /resume /schedules /budget /help`，私聊不带 `/` 进聊天模式。
- **日常运营（M4）**：`scripts/backup.sh`（库 + 配置包 + 30 天本地保留）、
  `scripts/restore-drill.sh`（真恢复对账）、`scripts/setup-offsite.sh`（OSS 异地副本）。
- **运维地基（A / C / D）**：重启兜底、宿主 cron `/health` 自检并告警到人、
  日预算闸门 `DAILY_BUDGET_USD`（到上限不派发，面板可见）。
- **CI**：冒烟（每条 push/PR）＋ 沙箱挂载矩阵（push 到 main），两个 job 都不需要模型、不花钱。
- **赛题配置（D23）**：`config/competitions.yaml` 一行一个比赛，门禁沙箱经 `SANDBOX_*` 取标签/行数；submit 前置检查按当前比赛校验列名与标签（行数不符在预演里只提示）；配置页显示当前比赛。
- **面板**：任务页「用这份简报重开」、≤520px 触屏密度、任务时间线（阶段起止/门禁/事件/决策合成一条流）、失败任务的「重跑本阶段」（E3，工作区不清空）。

## v0.1.0（2026-10-18）

六阶段流水线本体跑通（D1–D10）：compose 基线、六阶段模板、门禁 Q1–Q10、
沙箱挂载矩阵、面板七页、每任务虚拟 Key 与四道预算线、监控八件套、分层急停。

## 怎么用这份记录

- 想知道「某能力在哪一步有的」：搜本文件里的关键词，再按 `work-as-team-plan-design/docs/archive/handoff-2026-12-01.md` 第五节点名到提交。
- 想知道「现在还有什么没做」：`work-as-team-plan-design/docs/backlog.md`，那里有现状/要做/验收/成本四列。
