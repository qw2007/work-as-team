# Work as Team

多 Agent 协同开发与 Kaggle 比赛自动化系统。

**一句话**：把软件项目变成可调度、可审计、可中断、可恢复的状态机流水线——LLM 只产出内容，控制权在确定性代码手里。

## 状态

| | |
|---|---|
| 规格 | 已冻结 v1.0（2026-10-08），见 [docs/requirements-v1.0.md](docs/requirements-v1.0.md) |
| 可借鉴资源 | 开源项目与论文清单（含核验状态），见 [docs/references.md](docs/references.md) |
| 实现 | **D1（Compose 基线 ＋ 建表 ＋ `/health`）、D2（控制台卡片墙）、D3（配置页 ＋ Key 输入 ＋ 发任务）、D4（六阶段自动跑通 ＋ 任务详情页 ＋ 沙箱挂载矩阵）、D5（门禁 Q1–Q10 ＋ 判断器 ＋ 修复循环 ＋ `policies.yaml`）、D6（六阶段串起来 ＋ HG1–HG5 审批中心，含第 ③ 页）、D7（监控 8 件套 ＋ 告警 ＋ 分层急停与恢复 ＋ `/metrics`，含第 ④⑦ 页）、D8（Kaggle 模板 ＋ `no-lb-read` 扫描门禁 ＋ 交接文档 DOC1–DOC8 与第 ⑥ 页 ＋ Telegram 通知）、D9（评测：评测集 ＋ 人工基线入口 ＋ 盲 A/B 裁判，`/api/eval`）、D10（网关接数据库：§3.11 四道线 ＋ 每任务一把带预算的虚拟 Key）已完成并验证**；D1–D10 全部走完。交付路线 D1–D9 见规格文档第 12 节，D10 是把 §3.11 与 L265 第二半补上 |
| 本地 origin | `D:\DSh\repos\work-as-team.git`（裸仓库，主） |
| GitHub 镜像 | `https://github.com/example-owner/work-as-team`（`github` remote，非关键路径） |

## 关键约束

- **部署目标**：Ubuntu 22.04/24.04 LTS，**4 vCPU / 8 GiB**，NVMe，无需 GPU
- **内存预算**（这是设计的主要约束）：OS+docker 0.7G ＋ PostgreSQL 0.5G ＋ Redis 40M ＋ LiteLLM 0.4G ＋ 自研 app 0.5G ≈ **2.2G**，留给 agent 容器 `--memory=4g`，**agent 并发 = 1**
- **四个能力档位**：`planning` / `code-strong` / `code-cheap` / `judge`。模型只是档位的实现，由 `config/tiers.yaml` ＋ LiteLLM 网关映射；模型名不出现在代码里
- **唯一事实来源**：`app/registry.py`——控制台的卡片、监控的指标、审计的账本全部从它派生，加一个功能 = 加一条记录

## 仓库约定（决策 A）

`origin` = 本地裸仓库；`github` = GitHub 镜像。per-task git worktree ＋ per-run 分支，门禁通过后 `merge_run()` 快进合并到 `main`。

**GitHub 不在关键路径上**——本地 origin 永远可用，网络不通时开发照常，有空再补推。

## 本地跑起来

```powershell
Copy-Item .env.example .env      # 改掉 .env 里的 POSTGRES_PASSWORD 与 LITELLM_MASTER_KEY
docker build -f Dockerfile.agent -t work-as-team-agent .   # 沙箱镜像（D4b）
docker compose up -d --build
```

沙箱镜像要单独建一次：它**不是一个 compose 服务**（按需启停，不该被 `up` 拉起来），所以 compose 不管它。忘了建也能起栈，只是在第一个任务开始时沙箱报「起不了 agent 容器」——那条报错里写着这行命令。

控制台 <http://127.0.0.1:8010/>。**它自己就是流程图**：每个盒子一张卡片，卡片上的灯每 2 秒从 `/api/activity` 刷新一次；`/api/registry` 只在页面加载时取一次（结构不变，状态才变）。

发一个任务，后台 worker 每 2 秒扫一次队列，**一次只认领一个阶段**：跑完就推进一步、把任务放回队列，下一阶段是下一次认领的事。建任务要填两件东西：**标题**（一句话，列表里一列能扫完）和**任务内容**（要求原文，可以是一整段、带小标题和换行）。两个字段分开不是洁癖：合成一个的话，`tasks.title` 那一列会被一整段需求撑爆，而模型收到的那段东西被叫作「标题」——名字和内容不符，后面所有人读日志时都会误判。留空内容时提示词里明写「（未提供，按标题理解）」，不假装标题就是需求。第 ② 页 <http://127.0.0.1:8010/task/1> 把这次任务摊开：每一步是哪个模型答的、用的是哪一版 prompt（版本 ＋ sha256 前 12 位）、花了多少钱、为什么前进，以及六个阶段各自产出的文档正文。

**worker 没有 reaper**：进程正好在阶段中途被杀，任务会停在 `running`。D7 的监控把它变成一个会报警的状态（`running` 且 15 分钟没有更新 → `stalled` 高优先级告警，第 ④ 页可见），但仍然**不自动重发**——重发是人的决定，自动重发会让一次崩溃变成两次花钱。要收尾就在第 ⑦ 页停掉它再重新发任务。

**沙箱（D4b）**：每个阶段开始前，worker 用 agent 镜像起一个**一次性容器**，把这一阶段的工作区按模板的 `workspace:` 挂进去（`:rw` / `:ro`），跑一条自检命令，再把容器删掉。阶段开始时它先跑一遍自检——写错的挂载矩阵**不报任何错**，只是让某个阶段多了一点写权限。门禁（D5）也跑在同一个沙箱里：被检查的代码是模型写的，不该在有数据库连接串和网关主 Key 的容器里执行。矩阵是数据（`templates/*.yaml` 的 `workspace:`，§3.10 那四句话的编码），翻译成 `docker run -v` 的是 `app/sandbox.py`。

工作区在宿主上是 `./workspaces/task-<id>/<目录名>`。**宿主路径不需要你配**：app 从守护进程问自己身上那个挂载的 `Source`，两个名字由构造保证一致（`WORKSPACES_ROOT` 只填容器内路径）。自检结果进账本（`sandbox.run` 事件，判据是**退出码**）；自检没过**不会**让阶段失败——阶段的产品是文档、住在数据库里——但会发一条 `kind='error'` 让卡片墙变红。

随时可以单独验一遍矩阵（不花钱，不起模型）：

```powershell
docker compose exec -T app python tests/e2e_sandbox.py
```

它会逐个阶段起容器，然后**故意造两次不一致**（声明说可写、实际挂只读；声明说只读、实际挂可写），断言两次都必须失败——一个永远返回 0 的自检也能让「正常用例全过」，所以「检测矩阵写错的机制」本身也得被检测。

**门禁（D5）**：`dev` 阶段声明了 `gates: [Q1 … Q9]`，worker 在**这个阶段的内部**循环：跑 → 跑门禁 → 不通就把门禁的原话贴回去再跑一次。门禁是数据（`config/gates.yaml`），Q1–Q7 是一条命令一个容器，Q8 是 `judge` 档位的评审（只许输出 JSON），Q9 是**纯函数**判定：先看命令输出、再看评审意见，不再调一次模型。三种结论 `pass / fail / skip` —— 「不适用」既不算通过也不算失败（压成通过会让「门禁全过」在什么都没检查时也成立）。

修复循环有三个出口，缺一个就是无限重试：`loop.max_iter` 用完、`loop.budget_usd` 用完、**这次修复没有改变任何可观测的东西**。第三个出口量的是**被修的东西**，不是模型说了什么：命令门禁失败时它只看磁盘上的文件与门禁裁决，一个字都不看文档——`dev.md` 每轮都会被重写，那是输出不是修复；评审（Q8/Q9）失败时才把文档算进去，因为那时要改的正是文档。

这条不是理论：`SEED_CODE=broken` 的端到端跑了两轮后来还在烧钱——`src/sample.py` 一个字没动、`dev.md` 每轮都不同、指纹于是一直在变，8 次 `max_iter` 烧完才停（$0.0305）。把文档从指纹里拿掉之后，同一个用例两轮就停，写明「被检查的文件与门禁裁决都没变」（$0.0139）。

> **D6 补上了这一半**：模型现在可以**自己写文件**。它不需要工具协议、也不需要第二个容器——回复里用 ` ```file: <相对路径> ` 声明想写的文件，`agent._split_files()` 切出来，`worker._materialise()` 按这个阶段的 `rw` 矩阵决定落不落盘。实测一次 `dev`：模型写了 `src/validate.py`、`tests/test_validate.py`、`config/checks.yaml` 和八个 fixture，其中它自己的 `src/validate.py` 被 Q1 判了「1 file would be reformatted」，下一轮它改对了。写到 `ro` 目录或越界的路径不落盘，但会发一条 `kind='error'` 进账本——静默丢弃等于让人以为模型什么都没尝试。

**审批（D6）**：任务停在 `waiting_approval` 时，第 ② 页会多出一块审批区（批准 / 驳回 ＋ 你是谁 ＋ 为什么）。批准 = 清掉等待标记、**从同一个阶段重跑**（不是跳过、也不是直接进下一阶段：这一阶段还没产出通过门禁的东西）；驳回 = 就地终止（要看重来就新建一个任务，这样账本上「旧的那个为什么停」不会被覆盖）。两个接口都带 `AND status = 'waiting_approval'`，所以双击批准、两个人同时批、或者任务其实已经跑了，第二个只会拿到 `409`，不会假装成功。清等待标记用的是 `db.resolve_approval()` 而不是 `advance_task(waiting_approval=…)`——后者用 `COALESCE` 结构上清不掉它，而且「人的决定」不该和「流水线推进阶段」挤在同一个函数里。
**HG1–HG5 是同一个机制的两个方向（D6）**。模板里给阶段加一行 `approve: HG1`，这个阶段通过门禁后就**不会**直接进下一阶段，而是停在 `waiting_approval='human:HG1'`（§3.1 的四个阶段出口：阶段 1/2/3 各一个，交付前 HG5 一个）。这时批准的意思是「这份产出我认了，继续」→ **前进到下一阶段**（最后一个阶段则任务完成）；而 `waiting_approval='gate'`（门禁没过 / 评审判高风险）或 `'budget'` 是**阶段内部**卡住，批准的意思是「照原样再跑一次」→ 阶段不变。两种等待的区别只在 `tasks.waiting_approval` 这一列里，`main._resolve()` 读它决定结局，中间没有第三方可以改主意。

HG4 不在这条路上：它挂在 `Q9` 之后的分支（`J --(需审批)--> HG4`，规格 L431），由门禁循环在评审给出 `high_risk` 时触发——「高风险才转人」，而不是每个任务都要点一次。挂错会**在加载模板时**被拒：只允许挂本阶段的那个 human 盒子（HG1 只能挂阶段 1 的出口，HG4 的 `stage` 是 `None`，所以挂上去会被拒）。

第 ③ 页 `/approvals` 是审批中心：名单只来自 `db.waiting_tasks()`，判据只有 `waiting_approval IS NOT NULL`——页面不自己维护一份「哪些在等」，两处各记一份名单迟早出现「页面上有、队列里没有」这种没法查的分歧。

`config/policies.yaml` 是「只点例外」那一层：许可证 allowlist 之外、依赖 denylist 之内、超过每日提交次数或预算上限的，都要人；命中策略的自动通过，**没命中规则的转人**——反过来写，一个没人见过的 SPDX id 就会自动放行。

门禁结果进 `gate_runs` 表（一条门禁一行，带 `iteration`），第 ② 页有一节按轮次摊开。

> 现实提醒：六个阶段的产物是**文档**，工作区里没有代码，所以 Q1–Q7 在默认流程里会全部 `skip`。想看到命令门禁真的干活，往 `workspaces/task-<id>/src` 里放一份真代码再发任务（`docker compose exec -e SEED_CODE=1 -T app python tests/e2e_task.py`）。

另一个现实提醒：`design` 与 `goal` 是推理档，**思考 token 和产出共用 `max_tokens`**。模板里这两阶段写了 `max_tokens: 32768`，其余阶段用默认的 8192——一个常数罩不住两个天花板：写死 8192 会让 design 撞上截断被判「半截文档」，写死 16384 会被对话档的模型拒掉。

**监控（D7）**：八个盒子（MON1–MON8）不是八个 Agent，是 `events` 表 ＋ 四个 SQL 视图 ＋ 一分钟一轮的扫描 ＋ `alerts`/`notifications` 两张表（规格 L163 说的就是这个）。四个探测器覆盖 §3.4 的四种异常——同一循环 ≥8 轮、连续 3 次没有一次通过、单次调用超时、15 分钟没有任何进展——加上一条当日花费告警。告警**去重**：同一个 `dedup_key` 在静默窗口内只更新 `count` 与 `last_ts`，行数不增；日志因此不会被同一个毛病刷满，而「它又发生了一次」这个数字还在。第 ④ 页 `/monitor` 与 `/metrics` 读的是同一份数字（`db.monitor_numbers()`，22 个标量一次往返），所以面板和抓取器不会各说一套。

**监控面板必须显示它自己的心跳**。线上一分钟扫一轮，面板两秒刷一次——如果扫描线程死了，页面会继续显示上一轮的数字，看起来和正常一模一样。所以页头永远写着「扫过 N 轮 · 最近一次 hh:mm:ss」或者「监控线程没在跑」，`/health` 里也有一个 `monitor` 组件。一个不会说你坏话的仪表盘比没有仪表盘更糟。

**四道线（20/10/5/1%）在 D7 时没有生效**——那时网关没接数据库，`/key/info`、`/spend/logs`、`/global/spend`、`/global/spend/report` 四个端点全返回 500（`Database not connected`），所以 MON2 只能如实转述原文、面板上那行直接写「未生效」。**D10 接上网关自己的库之后它们真的生效了**（读的是团队账本的 `spend` / `max_budget`），见下面「额度与虚拟 Key（D10）」一节。但 D10 只改了执行侧：面板 MON2 仍读 `/key/info` 且不带 `key=`，接库之后只会回 `Key not found in database`——错误行换了、结论没变，面板永远写「未生效」，而调度侧其实已经在按团队账本停任务了。现在 MON2 改成与调度侧同读 `team/info`（`keys.team()` 那条路径），两边是同一份数。规格明确要求这件事由 LiteLLM 自己的 `max_budget`/`rpm`/`fallbacks` 声明，**不自建额度计算**——自己算一份余额，等于维护一份会静默过期的副本。

**急停（D7）**：`cancels` 表只追加，四层作用域（单任务 / 单阶段 / 项目 / 全系统），点一下就把匹配的 `queued` 与 `waiting_approval` 任务就地标停，在跑的那一个由 worker 自己收尾——旗子查在**每次模型调用与每次容器调用之前**（规格 L79 的原话），并且在**模型调用回来之后**再查一次：一次调用 15–90 秒且不可打断，只查在调用之前的话，这个窗口里插的旗子要等到下一次调用才生效，人会看到「我按了停，它却把这一阶段干完了」。第 ⑦ 页 `/kill` 是入口。恢复只把 `cancelled` 放回队列——`failed` 与 `done` 不该因为一次恢复而重跑；已经花掉的钱留在任务上（这就是「检查点保存」）。

这里有两块**分开的**保证，缺哪一块都有一种错法谁也看不见：

| 保证 | 在哪验 | 怎么验 |
| --- | --- | --- |
| 模板的声明 ↔ 容器里实际生效 | `tests/e2e_sandbox.py` | 起容器真读真写 |
| 模板的声明 ↔ 规格 §3.10 的角色分工 | `tests/test_smoke.py` 的 `roles` 一节 | 纯数据，不起容器 |

反面教材值得留一笔：这个反向用例最初写成「把 goal 的读写对调」，结果**它通过了**——对调之后挂载也跟着对调，声明和实际依然一致，`probe.sh` 没有理由报错。它验的从来不是「矩阵对不对」，而是「矩阵有没有照做」。

**一个必须知道的代价**：app 挂了 `/var/run/docker.sock`。能开容器的人本来就能开特权容器，所以这没有额外扩大权限——但它确实等于把宿主 root 交给了 app，而 app 里装着数据库连接串和网关主 Key。规格 L265 要求「一个镜像 ＋ 容器按需启停」，这就是它的兑价，写在这里不藏起来。

**模板层与 `no-lb-read`（D8）**：`templates/kaggle.yaml` 是第二个模板，它**不改图结构**（规格 L449 的冻结修正：模板不能改图、不能加载代码、不能引入新角色）。六个阶段仍然是六个位置，只是 3/4/6 换了名字与 prompt：`experiment`、`evaluate`、`submit`，并用 `replaces: [prototype]` 这样一行声明「我接的是谁」。`replaces` 是**声明**，不是运行时重定向——阶段按 `stages` 顺序走、卡片墙的灯按序号点，所以替换一个阶段 = 换掉那个位置的 prompt 与门禁。这样墙上的灯不会因为换模板而错位，代价是模板作者得自己保证 `replaces` 说的是真话（加载期只校验它指向的阶段 id 存在）。

`no-lb-read`（规格 L377 第 11 条：Agent 不许读 leaderboard）是一条 **`scan` 门禁**，不是命令：它按 `patterns` 扫这一阶段能看到的文本。两个设计点：

- **它只扫代码，不扫文档**（`applies: [src]`）。文档里写「我们不看 leaderboard」是合法的，甚至是必要的；把文档扫进去的门禁会被这句合规声明自己绊倒。
- **它声明了 `box: Q8`**。门禁 id 以前必须是 registry 里的 gate 盒子，领域门禁不是流程图上的盒子，而规格不许模板引入新盒子——所以这类门禁必须显式写清「我的结论算在哪一层」。少了这个字段，一次 `no-lb-read` 失败会无处点灯。

它在 `evaluate` 的门禁序列里排在 `Q8`/`Q9` **之前**：`stop_on_fail` 才有意义——读 leaderboard 的代码不该先花一次评审的钱再被拦住。`submit` 阶段也挂了它，因为「提交」是这条红线唯一真正重要的时刻。

**交接文档 DOC1–DOC8（D8）**：任务跑完时 `docs.store()` 把八份 markdown 渲染进 `artifacts`（`kind='DOC1'…'DOC8'`）——规格 L191 说的「同一张表的 8 个 kind，用 Jinja2 渲染」，所以没有第二套存储。它们是**当前状态的投影**，不是历史：`db.replace_docs()` 先删旧的再写新的，否则账本上会同时躺着五份「项目章程」而没人分得清哪份是现在的。状态后来又变了（人批准、急停恢复、监控又报了），第 ⑥ 页 `/deliverables` 有一个「重新渲染」按钮就地更新——不需要重跑任务，那要花钱而且会改掉状态本身。同一个任务可以导出 JSONL（`/api/task/<id>/jsonl`，一行一条，`_type` 区分类型）。

测试这八份模板用的是 `StrictUndefined` 渲染：Jinja2 默认把未定义的变量渲染成空串，于是**一份缺了整节内容的交接文档看起来仍然像一份文档**。这个坑在真数据上也是这样——第一次跑探针，`docs.store()` 撞上 `NameError: name 'dict_row' is not defined`：`db.py` 里两处 `cursor(row_factory=dict_row)` 但那个名字从来没被 import 过，`stage_documents` 与 `done_tasks` 谁先被调用谁先炸。纯断言库里「有这个名字」的测试抓不到它。

**通知（D8c，MON6）**：第二个渠道是 Telegram。三条纪律写在 `app/notify.py` 里：**没配也留一行**（状态 `skipped`）、**凭据不进账本也不进页面**（只出现 HTTP 状态码与错误类型，chat id 只留后四位）、**通知失败不影响告警成立**。第一条是这里唯一不显然的：一张只写「已发送」的通知表和一个根本没建的表，在出事的时候给人完全相同的证据；「我们本来打算发 Telegram」这件事本身得留痕，而「配了但没发出去」和「压根没配」是两个不同的状态。两个环境变量是 `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`，没配时第 ④ 页的 MON6 卡片会写明「没配 Telegram，告警只落在第 ④ 页」。

**评测（D9）**：`app/eval.py` 读账本出报告（`GET /api/eval`，或 `docker compose exec -T app python tests/e2e_eval.py`）。三个判断值得单独说：

- **评测读账本，不跑任务。** 跑出来的结果不可重复（模型会变、网络会抖），而库里已经攒了二十多次真实执行。真要重跑，那是另一次花钱的评测，不是这条脚本的事。
- **评测集是手工挑的十个，不是「最近十个」。** 第一次按「最近」取，取到的十个里有五个是探针造的任务（`probe failing`、`kill probe`、`e2e kill`），一个阶段都没跑完，中位数被它们拉得好看——一份在测量自己测试夹具的报告。所以清单落在 [`evals/suite.yaml`](evals/suite.yaml)，每个条目都要写「为什么在这」，报告里会把理由一起印出来；清单里的 id 在库里找不到时显示成「已指空」，而不是默默少一行。
- **人工基线只能人填，缺就写「缺」。** `runs.human_minutes` / `human_cost_usd` 是 D1 就建好的（规格 L385 决策 C），现在仍然是 NULL——没有人做过同样的活。报告里这一列写「缺」而不是 0，并明确写一句「没有可比的人工数据」：写成 0 或者省掉这一列，读者会以为「机器花 1 分钱」可以直接和人对标。录入入口是 `POST /api/run/<run_id>/human`。

A/B 裁判比的是**同一任务同一阶段被重做过两次**的产物（修复循环前后），因为这样有一条外部判据：后一次是被门禁逼出来重写的，应该更好。第一次跑 3 对，裁判 3/3 与这条判据一致，理由指向具体章节（「B 的 §6 声称写出了 T1–T10，但该节只有一段残缺的片段，且 §4 仍写『未执行』，自相矛盾」），三对共 $0.0026。标签由**内容哈希**决定而不是顺序决定——否则「A 先出现」会变成一种隐藏的偏好。

踩到的坑记一笔：A/B 一开始复用 `judge._parse` 解析回复，结果每一对都是 `winner='?'`。那个函数校验的是评审那一套形状（`verdict ∈ pass/fail/high_risk`），形状不同就该各解析各的——**复用解析器之前先看它校验的是什么**。

**额度与虚拟 Key（D10）**：D1–D9 里 `config/litellm.yaml` 一直**没接数据库**，于是规格 §3.11 的四道线和 L265 的第二半（每个 Agent 一把带预算的虚拟 Key）都只是纸上的。接上之后有两条账本，都归网关管，不由我们记：

- **团队日额度**（`team_alias: work-as-team`，`budget_duration: 1d`）：今天所有花费的总上限，`DAILY_BUDGET_USD`，默认 2 美元。四道线读它：剩余 ≤20% 预警、≤10% 不再接新任务、≤5% 强制降到 `code-cheap`、≤1% 暂停。**阈值语义在调度侧**（`app/keys.py` 的 `line()`），**数字在网关**（`team/info` 的 `spend` / `max_budget`）——所以我们既没有自建额度监控器，也不需要存「今天」是哪天。
- **任务虚拟 Key**（`POST /key/generate`，`max_budget` ＝ 这个任务还剩多少钱，`rpm_limit` ＝ `TASK_RPM`）：每个阶段开始前签发、结束就 `POST /key/delete` 回收。**超预算由网关在发起调用那一刻拒绝**，不是我们算完再拦。实测那两个数字：拒绝是 **HTTP 422**（不是 400——400 在 LiteLLM 里是请求形状不对），正文是 `Budget has been exceeded! Key=... Current cost: 1.8e-06, Max budget: 1e-06`；而**第一发一定放行**，因为它看的是累计花费，那会儿还是 0。判断「预算生效」不能只看一发的结果。预算未知（任务没设预算）时**不签发**，回落到 master key 并记一条 `error`——预算未知既不等于无限，也不等于零。

两个必须说清楚的边界：①**管理接口读不到就放行**（记一条 `unknown`）。这条线是为了省钱，不是为了安全；一个附加功能不该拥有否决主干的能力。②**没有 reaper**，`running` 卡住仍然只报警不自动重发（理由见上文），但 `stalled` 告警现在会同时把「今天的钱还在花」这件事摆到第 ④ 页。

网关侧的一次性代价写在 `Dockerfile.litellm` 的顶部长注释里：要自己带 Node（prisma 的 `extra-proxy` 没被 `litellm[proxy]` 拉进来），而且 `prisma-client-py` 自举的 nodeenv **只装 node 不装 npm**——所以镜像里预装 CLI 到 `config.binary_cache_dir`，`ensure_cached()` 检查到它就不再自举。`litellm-nodeenv` 那个卷是为了让 LiteLLM 自己的私有 Node 运行时跨重建保留，否则每次重建都要重下几分钟。

还有两件在真机上才撞到的事：①**`binary_cache_dir` 是按 `$HOME` 算的**。先以 root 的 HOME 装完 CLI、再 `useradd`，缓存就落在 `/root/.cache/...`，而运行时 uid 10001 找的是 `/home/litellm/.cache/...`——它以为没装，又去自举一次，撞回那个 `exit status 127`。所以 Dockerfile 里 `useradd` 必须在预装 CLI **之前**。②**网关的库必须与应用库分开**。Prisma 看到应用库里一堆它不认识、又没有 `_prisma_migrations` 历史的表，会拒绝迁移：`Database migration cannot proceed. Cannot automatically baseline this database`。同一个 postgres 实例里另开一个 `litellm` 库（`db/init/002_litellm_db.sql`），两边历史各自清楚；强行 baseline 等于往应用库塞一张外来的迁移账。

第 ⑤ 页在 <http://127.0.0.1:8010/config>：**档位 ＋ Key ＋ 模板 ＋ 预算 ＋ 门禁集**。往里填一把 provider Key（例如 `DEEPSEEK_API_KEY`），保存后跑一次

```powershell
docker compose up -d --force-recreate litellm
```

四个档位就活了——`config/providers.env` 是 `env_file`，**只在容器创建时读一次**，所以重启进程没用，必须重建容器。页面把这条命令直接写给你。

两个刻意的只读：**「档位 → 模型」只能改 `config/litellm.yaml`**（那是网关读的文件，从网页改它等于往一个带注释的 yaml 里塞第二个写入者），**模板只能改 `templates/*.yaml`**（它是 git 里的数据）。配置页真正的价值是把这三份数据对起来给你看：某个档位引用的环境变量到底填了没有。

`/health` **永远返回 200**，降级信息在 body 的 `degraded` 数组里——进程活着和依赖可用是两件事，只有前者该让容器重启，否则 Redis 停十秒就会把 app 连锁重启。

宿主上 8000 与 3000 可能已被别的栈占着，所以 app 发布在 **8010**；LiteLLM 在 4000，与 PostgreSQL、Redis 一样只绑回环。


**日程（D11）**：规格 §3.7 原先写的是 `APScheduler(SQLAlchemyJobStore)` ＋ `schedules` 表。落地只保留后半句：**表是唯一事实来源**，APScheduler 退化成 cron / 时区的计算器——`app/scheduler.py` 的 `next_run()` 是个不碰数据库的纯函数，测它不需要起服务。不上 JobStore 的理由：它会在同一个库里再存一份作业状态，于是「这条日程下次什么时候跑」有两个答案；`cancels` 那两次已经证明两份账本会打架，而 JobStore 那份在第 ⑧ 页还看不见。

调度线程 15 秒扫一次 `next_run_at <= now()`，三条语义都在 `app/scheduler.py` 顶部注释里：**错过就跳过、不补跑**（超了 `misfire_grace_sec` 只记一条 `schedule.skip`）；**`max_concurrent` 到了跳过本次、不排队**（排队会让「每分钟一条」在卡住时堆出一串要花钱的任务）；**`project` / `system` 级急停生效时不触发**（人被叫停之后还自己建任务，是仪表盘撒谎的另一种形态）。

三个必须说清楚的代价：①**多实例**——两个进程会各触发一次，所以 D11 加了 `scheduler_lease`：一行租约表，每轮用 `UPDATE` 抢一个 TTL（两个扫描周期＋30 秒）的租约，抢不到的那一轮什么都不做，`/health` 写「备用」；租约靠时钟，机器时间漂移大时会有最多一个 TTL 的双主窗口，这是可接受的代价而不是漏洞；②**重启后 `interval` 日程的相位从重启那刻重算**（cron 不受影响，它按绝对时刻算）；③**自然语言转 cron、Webhook 触发、策略引擎都没做**，规格里列了，D11 没加。验证是 `tests/e2e_schedule.py`：真等一个 cron 到点、真建出一条任务，会花约 $0.001，不进自动化；触屏与「软键盘顶起」用 CDP 的 `dispatchTouchEvent` 与 420px 视口近似过——**不是真机**，真机与 Firefox/Safari 仍未验。第 ⑧ 页在 <http://127.0.0.1:8010/schedule>：建一条、改一条（编辑用 `PUT`，表达式一变立刻重算下次）、暂停/恢复、立即触发一次、删除，写操作都要填「你是谁」——日程触发而建出来的任务会自动进 `decisions` 账本。

页面与健康检查里有三处是「不这么做就会静默错」的：**保存前**用 `scheduler.validate()` 校验触发方式/表达式/时区（用的是 APScheduler 自己的解析器，而不是另写一遍正则）；**恢复**时算不出下一次就保持暂停并把原因写进 `last_error`——一条「启用着但没有下次」的日程会安静地永不触发；`/health` 的 scheduler 组件不只看线程 `alive`，还要求最近一次扫描没超过两个扫描周期（卡在循环里的线程也「活着」，这正是监控页那次踩过的坑）。
**Kaggle 模板（D12 实地验收）**：拿真任务跑了四轮（#61–#64，约 $0.17）才看清它的三处静默前提。①**代码门禁必须挂在写代码的阶段**：`Q1–Q7` 原先挂在 `evaluate` 上，而那一阶段的 prompt 只要一份 markdown，模型没有理由去改 `src/` 的格式——Q1 每轮都失败、签名不变，循环判定「修了也没变化」直接停。现在它们挂在 `experiment`，`evaluate` 只留 `no-lb-read` 与 `Q8`；冒烟里加了归属断言，挪回去会红。②**沙箱镜像得装 `numpy` / `pandas` / `scikit-learn`**：Q3(mypy) 与 Q4(pytest) 要真的导入模块才判得动，不装的话任何机器学习代码都必然失败，而且看起来像「代码不合格」。③**`experiment` 要显式给 `max_tokens`**：默认 8192，模型一封信就 `finish_reason=length`，截断重试三次仍是半截。还差的一环写在交接文档第五节第 9 条：模板里只有门禁会执行命令，没有「跑实验」这一步，模型写不出 CV 读数就只能如实写「未验证」，Q9 判高风险并停在 HG3——是正确地停下，不是崩溃。要补的话得加一条执行类门禁，并先定数据来源约定。
