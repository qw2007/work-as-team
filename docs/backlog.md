# 改进路线（A–I）

> 这份文件是「现在还没做、但值得做」的总账。A/C/D 正在做；其余按记录顺序排。
> bot 相关的部分已单独移交 `docs/bot-backlog.md`，不在这里。

## 状态总览

| 编号 | 方向 | 状态 | 备注 |
| --- | --- | --- | --- |
| A | 运维稳（自检告警、重启兜底、告警不留死信） | **已完成** | `25c0232` |
| C | 备份真恢复演练 | **已完成** | 本轮，`scripts/restore-drill.sh` |
| D | 成本与配额闸门 | **已完成** | 本轮，`DAILY_BUDGET_USD` |
| B | 安全（MFA、密钥轮换、actor 映射、审计） | **已完成** | `74dc0ea`/`35349a4`；MFA 与 8h 会话已由用户在控制台实测通过，剩一次密钥轮换演练 |
| E | 流水线能力（自动提交、Q12 泛化、阶段重跑、任务时间线） | **已完成**（E2 自动提交 / E3 阶段重跑 / E4 时间线 / 同模板并发不串写已实测） | 真上传靠 `SUBMIT_CMD` 与平台凭据，默认 `SUBMIT_ENABLED=0` |
| F | 面板体验（真实浏览器矩阵、重跑入口、移动端密度） | **已完成（真机复核过）** | `e859dca`：用户手机实测 5 张图，修导航换行/pill 竖排/急停按钮被软键盘顶出，审批表窄屏只留任务+决定 |
| G | 数据与模型质量（成绩、评测扩样、tier 回归、本地模型） | **进行中**（口径已配置化） | 主指标/CV 切法/验收线已进 `config/competitions.yaml`（`metric`/`cv`/`acceptance`），worker 对 kaggle 模板自动追加到系统提示，门禁沙箱拿到 `SANDBOX_METRIC/SANDBOX_CV/SANDBOX_ACCEPTANCE`；已做 CV↔LB 归属分析，见「G 的进展」 |
| H | 工程治理（CI 扩到 e2e_sandbox、tag/CHANGELOG、状态表自指、journal 落盘、升级/回滚演练、增量迁移） | **已完成** | 迁移改成 `db/migrations/00N_*.sql` + `schema_version` + 启动自愈，冒烟 881 |
| I | 提交配额策略与演示路径 | **配额策略已完成** | `DAILY_SUBMIT_MAX` 是策略、`competitions.yaml` 的 `daily_submits` 是平台上限（前者没设时用后者），配置页显示「今日真提交 N/上限」；演示路径仍待定 |

## A. 运维稳

- 现状：`alerts` 表有人写、没有外部自检；重启后 `running` 任务可能永久卡住（#5 实测卡过）；告警只进面板。
- 要做：
  1. **重启兜底**：app 启动时把「最后心跳早于 N 分钟且仍 running」的任务标停（写 `decisions`，reason=重启中止），避免占着预算。
  2. **`/health` 外部自检**：VPS 上 `scripts/healthcheck.sh` + cron（5 分钟），`degraded` 非空时写 `logs/healthcheck.log` 并（可选）`ALERT_WEBHOOK_URL` 推送。
  3. **告警不留死信**：`alerts` 里长期未关闭的行，监控页给一眼可见的计数与「最近一次」时间。
- 验收：重启后卡住任务 60 秒内自动结束；人为制造 degraded 后日志有记录；冒烟断言新增用例。
- 成本：半天。

## C. 备份真恢复演练

- 现状：`pg_dump` 与 OSS 同步验证过，但**没从备份恢复过**。
- 要做：在 VPS 上用独立库 `wat_restore` 恢复最近一份 dump → 校验表数与关键行（tasks/runs/decisions）→ 起一个只读 app 指向它确认能读 → 删除临时库。把全过程写成 runbook。
- 验收：`docs/deploy-vps.md` 增加「从备份恢复」一节，含实测输出；OCI 上的 dump 与 config 包都能恢复。
- 成本：半天。

> **已完成（2026-10-25）**：`scripts/restore-drill.sh` 已在这台 VPS 上真跑过：
> dump 251KB、临时库 `wat_drill_*`、pg_restore 退出码 0；行数对账 `tasks 6/6`、
> `runs 54/54`、`decisions 47/47`、`alerts 4/1`（alerts 在备份之后新生成 3 条，
> 属预期差异）、`gates 118/118`、`schedules 0/0`；随后用 app 镜像的 db 层读了
> 恢复库的最近任务与队列深度，确认「备份能读」；配置包 `config-*.tgz` 能列出
> `.env`、`docker-compose.yml`、`config/`。踩到的两个坑已修在脚本里：glob 写成
> `config-*.tar.gz`（实际是 `.tgz`）、以及本机 PowerShell 把脚本改成 CRLF 后
> bash 报 `set: pipefail: invalid option name`（这类脚本一律 LF）。

## D. 成本与配额闸门

- 现状：有逐任务预算（`tiers.budget_usd`），没有全局日预算；Kaggle 配额与花费无联动。
- 要做：
  1. `DAILY_BUDGET_USD`（env）→ worker 在开新阶段前检查「今天已花」，超限则不领新任务、给任务打 `blocked` 并写 `decisions`。
  2. 面板配置页显示「今日已花 / 上限」，超 80% 时表头变黄。
  3. 冒烟用例：伪造今日花费超限 → 领取被拒。
- 验收：超限后新任务不启动、既有任务不中断；`/api/monitor` 有当日读数。
- 成本：半天。

> **已完成（2026-10-25）**：`app/db.py` 加 `today_spend()`（`runs.cost_usd` 按
> 数据库本地日切求和）；`app/worker.py` 加 `_daily_gate()` 与纯函数
> `daily_allows(spend, limit)`（`limit <= 0` 视为不设闸门），在 `run_once()` 里
> 先于 `_budget_gate()` 执行——到上限就**不领新任务**（任务留在队列，既不失败也
> 不取消，第二天自然继续），并 10 分钟去重一次写 `alerts(kind=budget,
> dedup_key=budget:daily)`。`/api/monitor` 多返回 `daily_budget{spend,limit}`，
> 监控页「四道线」表多一行「日预算闸门（D）」——这一行是唯一能把「闸门拦住」和
> 「worker 卡死」区分开的东西。冒烟加了 5 条断言（`daily_allows` 的三个边界 +
> `today_spend` 是数字），并实测过「闸门为假 + 告警写入 + 回滚」，见提交说明。VPS 现场自检（2026-10-26）：临时 limit=0.006、造 0.05 当日花费 → 任务停在 queued 25 秒不动、
> 告警 `budget:daily` 落库、`/api/monitor` 返回 `{spend:0.05, limit:0.006}`，恢复后回到 `{0.0, 2.0}`。

## B. 安全

- Access 无 MFA、会话 24 小时；`ACCESS_ACTOR` 没映射成短名；`BOT_TOKEN`/`NAPCAT_TOKEN`/`WEB_PASSWORD`/`LITELLM_MASTER_KEY` 无轮换流程。

> **B 进展（2026-10-26）**：代码侧已完成两件——①ACCESS_ACTOR_MAP（邮箱→账本短名，只改显示不改身份，冒烟 722）；②docs/security-rotation.md 写了五项密钥的轮换步骤与验证命令（含回滚）。**剩下的在控制台**：开 MFA、会话 24h→8h，需要在 CF 控制台点两下；页面上的操作步骤已写在 runbook 第 1 节。
- 验收：开启 MFA 并把会话降到 8 小时；一次密钥轮换演练写进 runbook；`decisions.actor` 显示短名。
> **B 完成（2026-10-29）**：三次密钥轮换都演练过——`WEB_PASSWORD`（10-28，新口令 200 / 旧口令 401）、`BOT_TOKEN`（10-29，新签名 200 `handled:true` / 错误签名 401，代价是 NapCat 必须重扫二维码）、`LITELLM_MASTER_KEY`（10-29，新 key `/team/list` 200 / 错误 key 401、`/health` 200）。实测记录见 `docs/security-rotation.md` §3.1/§3.3/§3.4。

## E. 流水线能力

- 自动提交（token 24h、配额闸门）；`Q12` 只覆盖二分类；面板缺任务时间线的命令/产物 diff；并发同模板会抢工作区（未验）。
- 验收：`/api/task/{id}/timeline` 能列出 gate 命令与产物 diff；同一模板两任务并发不串写。

## F. 面板体验

- Chromium 之外（Firefox/Safari）、真机触屏与软键盘只做过等价模拟；移动端按钮密度未调；任务不能改简报重开。
- 验收：真机截一张图；移动端 390px 下操作区不挤；改简报重开有入口。

> **进行中（2026-10-26）**：①任务页加「重开」区——失败/取消的任务可用改过的简报
> 新开一条（旧任务不复活，账与交付物留在原地）；CDP 真点验过：从 `#46` 重开得到
> `#82`，新任务带上了改过的简报，状态 `running → waiting_approval`。②3520px 以下
> 触屏密度：按钮 `min-height:44px`，CDP 390px 实测重开按钮高 44、无横向溢出。
> **真机复核（2026-10-28）**：用户在手机上开了 5 个页面（总览/任务/审批/急停/软键盘），发现三处并已修：①顶部导航在 390px 下竖排成「总\n览」→ 改为单行横向滑动；②「当前阶段」pill 被挤成竖排圆点 → pill 一律 nowrap；③急停页输入框获得焦点后「停」按钮被软键盘顶出屏幕 → 窄屏下 `position:sticky; bottom:.5rem`。审批表在 560px 以下只留「任务 + 决定」两列（原来六列把按钮挤到屏幕外）。`e859dca`，CDP 390×844 触屏等价复验：`docWidth=390`、`twoLine=[]`、`wrappedPills=[]`、按钮在视口内。

## G. 数据与模型质量

- 真提交只到 0.77511（模板能跑通 ≠ 会做题）；评测集覆盖窄；tier 只调过一次没回归；本地小模型替代未试。
- 验收：Kaggle 一份新提交有 CV 与榜单的对照；`evals/suite.yaml` 扩到覆盖三类任务；一次 tier 回归表。

## H. 工程治理（已完成；新待办见下）

> **已完成（2026-10-28）**：CI 里 `e2e-sandbox` job 真绿（三处修复：套接字 gid、`--user root` 后 10001 不可写、改回默认用户 + `DOCKER_GID`）；`v0.2.0`/`v0.3.0` tag 与 `CHANGELOG.md`；handoff 状态表改成不写自己哈希；升级/回滚演练在 `docs/upgrade-rehearsal.md`（**发现 schema 不自动迁移**，升级前必须先 `psql -f db/init/001_schema.sql`）。

> **已完成（2026-10-28）**：`db/init/001_schema.sql` 只建 `schema_version` 台账，全部 DDL 搬到 `db/migrations/001_schema.sql`；`app/migrate.py` 在每次 app 启动时按文件名顺序执行没跑过的迁移、失败不阻止启动（`/health` 的 `schema` 组件显示 pending）。升级流程从「build → psql → up」缩到「build → up」，回滚不需要反向迁移。冒烟新增 `ok  migrate` 一节（临时库从 0 跑到全绿 + 重跑幂等 + 表齐全）。

## H. 工程治理

- CI 只跑冒烟（`e2e_sandbox` 免费未进 CI）；无 tag/CHANGELOG；handoff 第二节状态表自指（一提交就过期）；`.incident-journal-staging/` 有 10 条未落盘。
- 验收：CI 含 `e2e_sandbox`；打 `v0.2.0` tag 并写 CHANGELOG；状态表改成「最近一轮 · 日期」；staging 清零。

## I. 产品化与演示（可选）

- 多租户要先解「actor 与租户」；如果目标是作品集，**演示路径**（一键 demo、录屏、README 动图）比功能值钱。
- 验收：一条命令起 demo 栈；README 首屏有 30 秒演示。
### E 的进展

- **E4 任务时间线（2026-10-26 完成）**：任务页底部一条流，把 `runs` 起止、门禁、事件、
  决策按时间排在一起（最近 120 条，新的在上）。要解决的是「顺序关系看不见」：
  账本表只有事件与决策、门禁表只有门禁，几张表各自按表排序，单看任何一张都答不出
  「Q8 是在第二次调用之后才失败的吗」。验收：CDP 在真页面上确认 120/270 条、
  时间倒序、四种类型都在（`.stage/e4-check.mjs`）；冒烟新增 2 条断言（区块与渲染调用）。
  没做：按阶段过滤/折叠（270 条时只靠 120 条上限压噪音，够用就先不造过滤器）。

- **E3 阶段重跑（2026-10-26 完成）**：`db.rerun_stage(task_id, stage)` 把
  `failed / cancelled / blocked` 的任务放回 `queued` 并把 `stage` 指到指定阶段，
  清 `waiting_approval`、**不清 `spent_usd`**（钱已经花掉，重跑不是撤销）、不动急停旗子；
  `POST /api/task/{id}/rerun` 校验「状态合法 / 阶段在模板里 / 没有生效旗子」后写
  `decisions.actor + reason` 与 `task.rerun` 事件；任务页在「已跑过的阶段」卡片上给
  「重跑」按钮（不提供跳到未来阶段——那等于跳过门禁）。工作区**不清空**：模型能看到
  上一版自己写的文件，修起来比从零开始容易。
  验收：接口正反向都跑过（取消的任务 200、`done` 任务 409、阶段名写错 400、
  有旗子 409）；CDP 在 `#5` 上确认只给 `goal/design` 两个已跑阶段按钮；
  冒烟新增 6 条断言（路由、函数、页面入口、三次状态迁移），`PASS 673`。

### G 的进展

- **CV↔LB 归属分析（2026-10-26）**：结论是「差距不在 CV 测准了没有，而在路线选择」。
  数据：任务 #76 的 Q10 输出（`gate_runs` id=790）：三条路线单次 5 折
  `baseline_majority 0.6162 / logreg_min 0.7868 / logreg_full 0.8013`；
  同一份 train.csv（891 行）跑 10 次 5 折：

  | 路线 | 均值 | 标准差 | 被选为最优的次数 |
  | --- | --- | --- | --- |
  | logreg_title（Sex/Pclass/Age/Fare/Family/Embarked + Title） | **0.8257** | 0.0014 | 9/10 |
  | gbm_title | 0.8146 | 0.0061 | 1/10 |
  | gbm_full | 0.8144 | 0.0064 | 0/10 |
  | logreg_full（无 Title） | 0.7998 | 0.0037 | 0/10 |
  | logreg_min | 0.7868 | 0.0000 | 0/10 |

  三件事：①单次 5 折的路线排序确实会抖（logreg_full 单次 0.8013、10 次均值 0.7998，
  差 0.15pp），所以「一次 5 折就定路线」不可靠；②**Title 特征单独带来 +2.6pp**
  （0.7998 → 0.8257），远超 0.03 的样本噪音门槛，且 10 次切分里 9 次最优；
  ③榜单 0.77511 与「无 Title 路线」的 CV 0.7998 差 2.5pp，与 CV→LB 的常见偏移同量级，
  说明**提交的那条路线本身就不是最好的**，而不是 CV 骗人。
- 下一步：把「Title + 缺失指示变量」写进 kaggle 模板的实验提示（`prompts/kaggle/03-experiment.md`），
  要求 `src/run_experiments.py` 至少包含一条带 Title 的路线；然后**只改一处**（特征），
  用一次真任务验证 CV 是否真的抬到 0.82 以上，再决定是否动模型侧。
- 没做（刻意）：没有在本机重跑整条流水线（那要花模型钱）；没有把 CV 数字写进产品代码
  （Q10 读数是运行时产物，写死就是编）。

### G 的进展 · 第二轮：prompt v6 真任务验证（2026-10-27）

- 任务 #58（`kaggle` 模板、真 Titanic 891 行，花费 $0.0386）用 prompt v6 跑了一次。
  实验阶段 Q10 的真实输出（`gate_runs`，每个路线 3 个 seed）：

  | 路线 | 三个 seed 的 mean | 标准差 |
  | --- | --- | --- |
  | `R2-title`（Name → Title） | 0.83 | 0.01 |
  | `R1-no-title` | 0.80 | 0.02 |

  **假设成立**：只加 Title 就把最优 CV 从 0.80 拉到 **0.83**，超过 0.82 的验收线；
  模型是自己写出这条路线并报出读数的（没有人工喂数字），说明 v6 的提示确实改变了行为。
- 但这次任务**没走到 done**，暴露两个比 CV 更值钱的缺口：
  1. **evaluate 阶段 Q9 判不合格**：Q10 明明有 0.83/0.80 的读数，evaluate 文档却整页写
     「未验证」「核心问题一个都没回答」，评审据此拒收。原因是提示没有要求
     「本阶段必须引用 Q10 输出的原文行」，模型把「读不到」当默认作答。
  2. **submit 阶段 Q11 失败**：`ImportError: No module named src.train`——模型没写
     `src/train.py`（实验阶段只要求 `src/run_experiments.py`），而 Q11 的入口是
     `python -m src.train`。提交阶段的提示没有把「必须提供一个能生成 submission.csv
     的入口」写成硬要求。
- 下一步（按顺序）：①`prompts/kaggle/04-evaluate.md` 加硬要求「每条结论必须引用 Q10
  原文行，没有读数才允许写未验证」；②`prompts/kaggle/06-deliver.md`（或 submit 阶段提示）
  要求产出 `src/train.py` 并给出离线可跑的生成命令；③以上改完再跑一次真任务，
  目标是一次跑到 `done` 并产出可提交文件，然后用 E2 真交一次、拉榜与 0.83 对照。
- 成本记录：#58 $0.0386；另有一个重复任务 #60 被我急停（等待审批时停，未产生模型调用）。

### G 的进展 · 第三轮：CV↔LB 对照与「评审太严」这块石头（2026-10-27）

**流水线侧（两个真 bug 已修）**

- 任务 #61（$0.0299）：experiment 全过（Q10 落盘成功），evaluate 连续两轮 Q8/Q9 失败。
  判词里第一条就是「正文自称未拿到 `reports/gates/experiment-*.log` 读数」。
  查模板：kaggle 的 evaluate 阶段 `workspace` 只挂了 `docs/src`，`reports/` **没进容器**——
  模型读不到任何读数。修：`ro: [src, data, reports]`（提交 `1864c5e`）。
  同一条判词还要求产出 `src/train.py`，那是阶段 6 的活：`04-evaluate` 提示 v3 加了范围声明。
- 任务 #62（$0.0410）：experiment 连跑 7 轮，Q1/Q2/Q4 都被修掉了，最后死在 Q8 评审：
  判词是「`TITLE_PATTERN` 的正则点没有转义、`n_features` 11 vs 15 的口径、
  SE≈1.3pp 没给公式、`ruff format` 范围 src vs src tests 不一致」这类**文档级吹毛求疵**。
  这不是代码不对，是评审把「论证不完美」当失败。**当前 kaggle 模板的主要阻塞点已从
  「读数看不见」变成「评审太严」**，下一批要单独给 Q8 定卡尺（或把模板 accept 写细），
  这次没动，避免在同一轮里又改门禁又改提示。

**CV↔LB 对照（手工补的一次提交，不为流水线记账）**

| 路线 | 本地 CV（25 折） | 榜单（真提交） | 回执 |
| --- | --- | --- | --- |
| 不带 Title（`exp-001`） | 0.7973 | 0.76794 | 57668681 |
| 带 Title（`exp-002`） | **0.8256** | **0.76555** | 57703108 |

- CV 上 Title 路线 **+2.8pp**，榜单上 **−0.24pp**：**提升不迁移**。
- 两条路线在榜单上都 ≈0.766，而 CV 0.797/0.826——这个 2–6pp 的 CV→LB 落差本身
  就是这个数据规模（891 行）下的正常量级，不是新手错误。
- 结论（写进 `docs/handoff.md` 之前先记在这里）：**在这类小数据竞赛上，
  “按 CV 选路线”不足以预测榜单**；继续在特征/模型上找 +1pp 收益，需要的是
  重复提交做 A/B，而不是把 CV 再抬 1pp。这条与任务 #58 的「Title +3pp」**不矛盾**：
  那是 CV 内部的真实差异，问题在于它不迁移。

**成本**：#61 $0.0299 + #62 $0.0410 = **$0.0709**（另有手工提交一次，免费）。
**下一步建议**：①先给 kaggle 模板的 Q8 定可执行的卡尺（只判「读数与结论是否自洽、
是否编造」，不判文风与公式出处）；②再跑一次真任务，目标是跑到 done、Q11/Q12 生成并
校验 `submission.csv`；③最后才是继续特征工程。