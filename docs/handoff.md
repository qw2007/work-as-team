# 交接文档

> 写于 2026-10-21。目的只有一个：**新会话读完这份就能接着干，不需要旧对话。**
> 项目的真相在工作区里（git ＋ 文件），不在文档里。这份文档只补两样东西：
> 「现在到哪了」和「环境会怎么咬人」。

## 零、谁在改什么（2026-10-30 起：三线并行时的唯一事实来源）

> 系统线已暂停，等 bot 与插件开发完成。**这张表只写正在进行中的行**——做完就删，不留历史。
> 表存在的原因是今天已经付过三次代价：`git add -A` 把别人半成品带上线、两次 `merge --ff-only`
> 被 VPS 上手动 `scp` 覆盖挡住、`git rm` 连带删掉运行时记忆。

| 行 | 文件 | 负责会话 | 部署权（谁能 restart / 重建） | 预计时间 |
| --- | --- | --- | --- | --- |
| bot | `app/**`、`config/bot-*`、`scripts/*.sh`、`docker-compose.yml`、`brain/server.mjs`、`brain/persona-wiring.mjs` | bot 线 | bot 线：`build --no-cache app` + `up -d app`；`restart brain` | 持续 |
| 人格 | `brain/persona/*.md`、`brain/AGENTS.md` 的人格段 | 插件线 | 插件线：`restart brain`（prompt 在 boot 读，不重启等于没改） | P7 起 |
| 记忆 | `brain/memory/**`（运行时数据） | 她 + `scripts/pull-brain-memory.sh` | 无（容器内自写；恢复走 `--restore`） | 持续 |
| 插件 | 独立仓库 `dsh-personality&memory`（不在本工作树） | 插件线 | 插件线自己，不进这套栈 | P7–P9 |

三条硬规矩（比表本身重要）：

1. **VPS 上只有三条写入口**：改代码 → `git pull`（不许 `scp` 单文件覆盖）；改记忆 →
   `scripts/pull-brain-memory.sh --restore`（唯一的目录级写入口）；改完 → `docker compose
   restart brain` + 验 `GET /memory` + 一条真机回复。**非 git 跟踪的文件是合法例外**
   （`.env`、宿主 `chmod 777 config`、`/root/gsv`）——`scripts/healthcheck.sh` 的 drift 检查只看
   被跟踪的文件，正是为了不把这些当违规。
2. **`brain` 只有一个容器，两线都能 restart 它**：restart 前先看这张表。这不是权限问题，
   是「一重启就打断对方正在量的延迟数字和正在跑的真机测试」。
3. **同一个文件同时只有一个人改**：`brain/server.mjs` 与新增的 `brain/persona-wiring.mjs` 归
   bot 线；要改先在表里加一行再动手，别直接上。

## 一、先读什么

| 顺序 | 文件 | 为什么读它 |
| --- | --- | --- |
| 1 | [`requirements-v1.0.md`](requirements-v1.0.md) | 冻结的规格 v1.0。验收线看 §12（交付路线），生长缝看 §13 |
| 2 | [`README.md`](../README.md) | 现状表、四条关键约束、**每个模块为什么这么写**（148 行，读完基本不用再读代码） |
| 3 | 本文件 | 只有对话里才有的东西：环境坑、当前进度、没做完的事 |

`README.md` 已经把设计决定连同反事实一起写进去了（「如果那样写，会错在哪」）。
**不要在交接文档里重复它**——重复的那份迟早会过时，而过时的交接文档比没有更糟。

## 二、当前状态（2026-10-21 核对）

| 项 | 值 |
| --- | --- |
| 状态自检 | `git log -1 --oneline` 与 `git rev-parse origin/main github/main` 三处相等即最新，`git status` 干净。**本表故意不写 HEAD 哈希与提交数**：写死的那一刻，这次提交本身就让表旧一格（冷启动演练实测差 1–8 个提交） |
| 交付路线 | **D1–D10 全部完成并逐阶段验证**。D10 补的是规格 §3.11 的四道线（20/10/5/1%）＋ L265 第二半（每任务一把带预算的虚拟 Key）；此后是 D11：⑧ 日程管理（规格 §3.7）补上，见第五节第 6 条 |
| 冒烟测试 | 实测 `PASS 975 checks, 4 templates`（H 的 schema 增量迁移与启动自愈之后；含 D16 提交门禁、M0 访问层、M2 OneBot、A 重启兜底、D 日预算闸门、E2 提交闸门、E3 阶段重跑、E4 时间线） |
| 沙箱矩阵 | `tests/e2e_sandbox.py` 实测 PASS：6 个阶段的挂载矩阵与声明一致，两个反向用例都 `exit=1` |
| 日程 e2e | `tests/e2e_schedule.py` 实测 **PASS**（2026-10-22）：真等一个 cron 到点、真建任务且只建一条、超宽限只记跳过、触发后有事件与决策。约 $0.001/次，不进自动化 |
| 容器 | **4 个全 running/healthy**（app 8010、litellm 4000、postgres 5432、redis 6379），`/health` 200 且 `degraded: []` |
| 数据库 | 同一个 postgres 实例里两个库：`wat`（应用）与 `litellm`（网关的 Prisma 库） |
| 未落盘 | 已落盘 **of-0035–of-0082**（`offer` 库 `9e565b9`，共 23 条：21 坑 + 2 思想风格）。staging 现有 **1 条**（`a-default-does-not-stop-an-explicit-null.md`，等你说「落盘」再搬） |
| 最近一轮 | 4C8G 模拟验收 ＋ dev 循环修复：在 4 vCPU / 7.76 GiB 的 Docker VM 上冒烟全过、沙箱矩阵 6 阶段全过，本项目容器峰值 ~505 MiB、无 OOM。dev 阶段撞到三个真问题并已修（文件块被切走后评审看不到内容、重跑不带上一版原文、产物撞 8192 输出上限），修完 `#60` 六阶段全绿（$0.0213）。随后 D12 实地验收 Kaggle 模板（任务 #61–#64）：撞到四个真问题，修掉三个，详见第五节第 9 条 |
| 最近一轮（D14） | dev 循环不收敛的两个真因已修：文件块被内层代码围栏截断（外层改四个反引号、开闭等长）、评审把可修缺陷升格成 high_risk 人工暂停（判据收紧）。`default.dev` / `kaggle.experiment` 档位改 `planning`。回归任务 #65 `$0.0261` 全流程 done，`dev` 一轮通过——见第五节第 10 条 |
| 最近一轮（D15） | Kaggle「实验执行」入口：门禁 Q10 在沙箱里跑 `src/run_experiments.py`，读数是门禁 stdout、随 Q8/Q9 进评审。任务 #66–#69 四个都因自己没料到的坑半途停下（共 $0.1838），修完口径后 **#70 六阶段首次全绿（done，$0.0791，16 次模型调用）**：Q10 打出 4 条路线真实 CV（0.78 / 0.94 / 0.9367 / 0.72），Q8 在迭代 4 抓到「文档声称与实测不一致」、迭代 5 判定通过。详见第五节第 11 条 |
| 最近一轮（云主机） | 2026-10-23 在**真 4C8G 阿里云 ECS**（Ubuntu 22.04、经济型 e）上起栈：冒烟 `PASS 507`、沙箱矩阵 PASS；两个真任务都停在 `dev`（`$0.0334` / `$0.0359`），宿主内存峰值 1.18 GiB used、`available` 最低 6.0 GiB，CPU 峰值 app 24% / litellm 8%。litellm 的 640m 在云主机上会被 OOM（`die exit=137`），已提到 2g。**栈已 `docker compose down`，实例待释放** |
| 最近一轮（agent 化五件） | 2026-11-06：工具面从三件只读扩到八件——`write_file`/`patch`（只写任务目录，**覆盖前必须先 `read_file`**）、`run`（只跑 `config/commands.yaml` 登记的命令，参数只能追加、不过 shell）、`check`（只读跑一条门禁自检，不记账）、`delegate`（独立上下文的评审子代理，只回 JSON，花费并入同一预算）。放行名单在模板里：`tools` + `commands` + `checks` 三张表加载期必须对齐。`default.dev` 与 `kaggle.experiment` 已开满（prompt 版本 4 / 8）。本机与 VPS 冒烟均 **PASS 1408 checks** |
| 最近一轮（D16–D19 / M0–M4） | 2026-10-25/26：Kaggle 真数据能跑到 `done` 并自动产出 `submission.csv`（#76，门禁 Q11/Q12）；公网入口 = Cloudflare Tunnel + Access（源站 8010 不对公网开放，实测 `Test-NetConnection` False）；QQ bot 端到端通（NapCat + OneBot 反向上报，签名是 `X-Signature` 不是 Bearer）；备份/恢复演练/OSS 异地副本就位（`scripts/backup.sh`、`restore-drill.sh`、`setup-offsite.sh`） |
| 最近一轮（A / C / D） | 2026-10-26：重启兜底 `db.abandon_running()` + 宿主 cron 每 5 分钟 `/health` 自检（`scripts/healthcheck.sh`，告警真发到 bot）；备份**真恢复**演练（独立库对账 6 张表）；日预算闸门 `DAILY_BUDGET_USD` 到上限后不再派发、面板显示今日已花/上限。冒烟 634 |
| 最近一轮（F 部分） | 任务页「用这份简报重开」（`#46 → #82` 实测，简报带过去、不复活旧任务）；≤520px 触屏密度（按钮 44px、390px 无横向溢出）。**真机截图待用户** |
| 最近一轮（D19） | 2026-10-27：Q8 评审可换「卡尺」（`stage.review:`），kaggle 三阶段挂专用评审（只判编造读数/假称已验证/结论矛盾/看榜/核心主张不可检查）。任务 #63 连撞 Q6 的 Low 级 B101 `assert` 三连败即停（$0.019）→ Q6 改 `-ll` 只报中危以上；**#82 一路到 done（$0.0412），真实 CV 0.8294，真提交 ref 57703863，LB 0.76555**。`DAILY_SUBMIT_MAX` 临时从 1 调到 3（当天已有 1 条真提交） |
| 最近一轮（B / 迁移 / M3.20） | 2026-10-29：三把密钥都轮换过并实测（`WEB_PASSWORD` 新 200/旧 401；`BOT_TOKEN` 新签名 200 `handled:true`、错误 401，代价是 NapCat 必须重扫）；`db/init` 拆成 `001`（台账）+ `002`（对象）＋启动自愈（空白库也能拉起来），升级演练四步全绿；VPS 配只读 deploy key 后可直接 `git fetch`；手机真机复核修了四个窄屏问题（导航单行、审批表只留任务/决定、急停按钮吸底）；另有并行会话的语音链路（收/发语音，TTS 35s→2s） |
| 最近一轮（P6 人格抽包） | 2026-10-30：brain/AGENTS.md 从 207 行抽走两段真人格（「说话方式」「主动说话」→ brain/persona/voice.md；「记忆契约＋写记忆规矩＋/digest 整编」→ brain/persona/memory.md），AGENTS.md 只剩入口表与红线（164 行，其余能力说明一段没动）。加载器 brain/server.mjs 的必读清单与 MEMORY_REQUIRED 都加了这两份（缺了不崩，但要同时出现在启动日志、journal、/memory、/health 四处）。归属规矩（写进这里就是为了不用再问人）：**AGENTS.md 的入口表与红线归面板线，persona/*.md 归人格线** |

| 最近一轮（②A+B′ 运行时开关） | 2026-11-05：六个开关从 `.env` 搬进 `settings` 表（`005_settings.sql` + `app/settings.py`），读取顺序**库 → env → 白名单缺省**；配置页「运行时开关」逐行 `PUT /api/config/switch`，写库 + `decisions kind=config`，**不重启、不写 `.env`**。三条语义：空串=清行回缺省、`0`=明确关、白名单外 400；密钥永不进表。冒烟本机 `1348`、VPS `1392`（后者含并行会话 A1/A2/A3、B5/B2/A4）；VPS 上 005 迁移已执行，`settings.snapshot()` 实测六行带来源（`SUBMIT_ENABLED=1[.env]`、`DAILY_SUBMIT_MAX=2[.env]`）|
| 最近一轮（P1 agent 真跑） | 2026-11-06：三个任务跑出真实工具账——#456 hello（$0.0282，35 条 `stage.tool`，序列 `list_files→write_file→run→check→patch→run`）、#458 strkit+pytest（$0.0351，37 条）、#457 hello+README（$0.0530，73 条，dev 被 Q9 驳回 6 次后止损取消）。Q1–Q7 每轮全过，失败集中在 Q9：文档里写没跑过的数字（14 vs 15 字节、未跑的 pytest 当既定）。判据：工具闭环 ✅（read→write→run→check 三段样本全有）、成本 1.32×/1.35× 合格、2.03× 不合格。详见 `docs/target-agentification-4.md` §8。 |
### 提交对照

```
b4c6ebd  D1/D2  compose 基线 · 建表 · /health · 卡片墙
36968e1  D3     档位配置页 · Key 输入 · hello 任务
6b90d55  D4a    tasks 表 · worker · 六阶段 · 任务详情页
2ccf5a9  D4b    沙箱挂载矩阵（每阶段一次性容器）
627fefa  D5     门禁 Q1–Q10 · 判断器 · 修复循环 · config/policies.yaml
cf9f56e  D6     模型可以写文件 · 人工解除等待
85f8a82  D6     HG1–HG5 阶段出口 · 审批中心（第 ③ 页）
12b915b  D7     监控 8 件套 · 告警 · 分层急停与恢复 · /metrics
55c2e77  D8     Kaggle 模板 · no-lb-read 扫描门禁 · DOC1–DOC8 · Telegram
265e854  D9     评测集 · 人工基线入口 · 盲 A/B 裁判
3dc3b4b  UI     总览页能发真任务
2f64bf7  UI     标题与任务内容拆成两个字段
97fd698  UI     补上 /app.css（此前七个页面全都没样式）
80b95d2  UI     内容框 Ctrl+Enter 提交
3efeae0  D10    网关接数据库 · 每任务虚拟 Key · 四道线
fae8881  D10    网关的预算拒绝不是阶段失败
88732aa  docs   加交接文档与工作区指令，供新会话冷启动
ca2c568  docs   标明当前是验证欠账阶段，区分 docker 两种报错，更新 journal 落盘现状
23ec3f0  docs   启动 Docker Desktop 本身要越权；冒烟不是零网络
037cec2  fix    MON2 改读团队账本 team/info，与调度侧的四道线同源
ee9b0e6  fix    交付物页 spent_usd 转成数字，别让整页轮询挂掉
5b80357  fix    配置页额度表读 budget.lines，不再显示 NaN%
3d8b63b  fix    急停与审批按钮请求中禁用；交付物栏不再清掉重新渲染；窄屏密表改为框内滚动
c403181  fix    /health 的「已跑 N 个阶段」改报 claims，别再恒为 0
b938ffe  docs   交互与窄屏复核已完成，记下修掉的四处与仍没做的
bf9d84e  fix    全体急停的目标按 schema 约定落 '*'；恢复只重排旗子之后被停的任务
ab400b3  feat   总览第一屏改成队列+决策并排，卡片墙收进折叠区；窄屏建任务表单改堆叠
fc09670  feat   交付物正文在「看正文」那一行下面展开，不再滚到页面底部
853c53c  feat   ⑧ 日程管理（D11）：schedules 表、15 秒调度线程、/schedule 页、PUT 与保存前校验
8e90f9c  docs   ⑧ 日程管理（D11）的文档与限制
527856f  feat   日程多实例闸门与到点真触发 e2e；修 mark_schedule 的 NULL 类型坑
9f938e8  docs   记下 4C8G 模拟实测（内存峰值、无 OOM）与 dev 循环不收敛这个真问题
6c7241c  fix    文件块切出后留占位、评审分附件、重跑带上一版原文与输出预算——六阶段首次跑通
20a3419  feat   Kaggle 模板：代码门禁挂回实验阶段、agent 镜像补 ML 三件套、experiment 补输出上限
475beb1  docs   部署到 4C8G 阿里云的步骤与容量判据
2665bd1  fix    litellm 内存提到 2g（640m 在 VPS 上被 OOM）；app 带上 docker 套接字的组
b1fb817  feat   Kaggle 实验执行门禁 Q10：读数由门禁在沙箱里跑出来；Q3 两处口径修正
4b3e383  feat   人工基线：任务页可记人时/人费，交付物页与机器成本并排
```

更早的 6 个是骨架与需求冻结：`09f74b6` `19dece2` `503fd48` `7c88b44` `604b63e` `962989e`。

## 三、新会话开工清单

命令都在 `D:\DSh\work-AS-team` 下执行。

要连 VPS（换会话/换机器都看这份）：[`docs/ssh.md`](ssh.md)——端口 2222、只放行 `36.152.24.0/24`、`-F none` 不能省。

```powershell
# 1. 起 Docker Desktop（它不会自己留着，实测反复掉线）
Start-Process 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
#    等 docker ps 能回答为止，约 5–60 秒
#    **这条命令本身也要越权**：workspace-write 下 `Start-Process` 能让 UI 进程活着，
#    但后端引擎起不来（管道始终不存在、当天 %LOCALAPPDATA%\Docker\log 没有新日志）。

# 2. 看栈
docker compose ps

# 3. 冒烟（不花钱，约 10 秒）
docker compose exec -T app python tests/test_smoke.py

# 4. 控制台
#    http://127.0.0.1:8010/
```

**在云主机上从零起（4C8G 实测那条路）**：照 [`docs/deploy-vps.md`](deploy-vps.md) 走——装 Docker、
`docker compose up -d --build`、四条验收命令、SSH 隧道开面板、三个判据量内存、收尾释放实例。
它把「租 4C8G 而不是 4C4G」「8010 不开公网」「env_file 只在容器创建时读一次」这三件事写在前面。

八页 URL：`/`（总览）· `/config`（配置）· `/approvals`（审批）· `/monitor`（监控）·
`/deliverables`（交付物）· `/kill`（急停）· `/schedule`（日程，D11）·
`/task/{id}`（任务详情，id 从 `/api/tasks` 取最新一条）。

首页页头显示「已同步 hh:mm:ss · 监控已扫 N 轮」（N 来自 `/api/activity` 里的 monitor 心跳）；
监控页顶部另有一行「已扫过 N 轮 · 最近 hh:mm:ss」，时间按浏览器本地时区换算。
**如果哪一行显示「监控线程没在跑」，先查监控线程**——一个不会说自己坏话的仪表盘，比没有仪表盘更容易骗人。

第一次从头拉起：

```powershell
Copy-Item .env.example .env      # 改掉 POSTGRES_PASSWORD 与 LITELLM_MASTER_KEY
docker build -f Dockerfile.agent -t work-as-team-agent .   # 沙箱镜像，不是 compose 服务
docker compose up -d --build
docker compose exec -T postgres psql -U wat -d wat -c 'CREATE DATABASE litellm'   # 只在已有数据卷时手工建
```

厂商 Key 在第 ⑤ 页 `/config` 填（写进 `config/providers.env`），存完必须
`docker compose up -d --force-recreate litellm`——`env_file` 只在容器创建时读一次。

## 四、环境坑（这些不在文档里，只在这里）

这台机器是 Windows ＋ DSH 沙箱。桌面 `powershell.exe` 是 5.1，但 **DSH 工具里跑命令的 shell 实测是 pwsh 7.6.7**；
here-string / GBK / BOM 那几条只对 5.1 成立。每条都是真踩过的。

| 症状 | 原因 | 做法 |
| --- | --- | --- |
| 安全组放了 `2222/2222` 给某个 `/32`，仍是 `ssh: connect ... timed out` | 同一台机器的出口 IP 不止一个（`ifconfig.me` 与 `ipinfo.io` 给出同 `/24` 的两个 IP） | 白名单按 `/24` 写；先用 `Test-NetConnection` 连测三次 |
| 把 `sshd` 改成只听 `127.0.0.1:2222` 之后，自己也进不去了 | 先关旧入口、后验证新入口 | 顺序反过来：客户端先连通新入口，再关旧端口；兜底是阿里云控制台 VNC |
| `main.py` 调 `auth.report_secret()` 报 `AttributeError`，上报路径 500 | HEAD 上 `main.py` 与 `auth.py` 不一致（并行会话只提交了一半）；冒烟不覆盖运行期属性访问 | 已补实现 `4af700b`；跨文件改动要同步提交，或用 `git grep` 交叉核对 |
| `permission denied ... npipe:////./pipe/dockerDesktopLinuxEngine` | DSH 沙箱挡住 docker | 这条命令要越权批准（`danger-full-access`）。**只有 `workspace-write` 下才会先被拒一次**；会话已是 `danger-full-access` 时一次就过 |
| `failed to connect ... The system cannot find the file specified` | **Docker Desktop 没起**（不是沙箱问题，别搞混） | 用第三节第 1 步 |
| 启动 Docker Desktop 的命令被沙箱放过了，等 5 分钟 `docker ps` 还是报找不到文件 | 沙箱挡的是**引擎**：UI 进程能活着，`dockerDesktopLinuxEngine` 管道却永远不会出现 | 启动这条命令**也要越权**，越权后几秒就 ready |
| `git push` 报 `couldn't create signal pipe, Win32 error 5` | 同样是沙箱：ssh 要建管道 | push 也要越权批准 |
| `.ps1` 被 ExecutionPolicy 拒绝 | PS 5.1 默认策略 | `Invoke-Expression ([System.IO.File]::ReadAllText('<path>'))` |
| 中文变乱码 / 文件头多出 BOM | PS 5.1 按 GBK 读、写时带 BOM | 读写都走 `[System.IO.File]::ReadAllText/WriteAllText(..., New-Object System.Text.UTF8Encoding($false))` |
| markdown 里冒出看不见的控制字符 | **双引号 here-string `@"..."@` 会解释反引号转义**：`` `a `` 变成 BEL(0x07) | 写文件用 `write` 工具，不要用 here-string 拼内容 |
| `curl.exe` 对所有 HTTPS 返回 `000` | schannel 在握手前就失败 | 验本机 HTTP 可以用 curl；验外网 HTTPS 进容器用 python `urllib` |
| 端口 8000 / 3000 被占 | 实测 owner 是 `wslrelay`（WSL 的端口转发），不是别的栈 | app 发布在 **8010** |
| 写 `.stage/xxx` 报 `file no longer exists` | 目录被清过 | 先 `New-Item -ItemType Directory -Force .stage` |
| `docker compose up -d` 之后改了 `providers.env` 不生效 | `env_file` 只读一次 | `--force-recreate litellm` |
| 云主机停机再开机后 SSH 报 `Connection refused`，`121.196.147.220:22` 打不通 | 阿里云**非弹性公网 IP 会变**（那次从 `.220` 变成 `.194`），不是 sshd 坏了 | 先看控制台「公网 IP」，再更新本地 `known_hosts` / 隧道命令。**2026-11-11 已换成弹性公网 IP**（`203.0.113.10`，见下一节），正常停机重启不再变；只有解绑或欠费才会换 |
| 加了登录后本机浏览器一直 401/503，或容器反复重启、`exec` 报 exit 137 | ①经 docker 端口映射的请求 `client.host` 是网桥地址，**不算回环**，要先登录；②`.env` 没 `WEB_PASSWORD` 时登录页回 503；③装 `python-multipart` 之前，导入 `app/main.py` 就抛 `RuntimeError: Form data requires "python-multipart"`，容器表现为不停重启（exit 137 是重启后 exec 被杀，不是 OOM） | 从 `.env.example` 的 M0 段填 `WEB_PASSWORD`（或 `WEB_PASSWORD_HASH`）与 `SECRET_KEY`；`requirements.txt` 已加 `python-multipart`，改依赖后要 `docker compose build app` |
| 新加了 `app/xxx.py`，`build` 打印 `Built`、`ps` 是 `Up (healthy)`，容器里却 `ModuleNotFoundError` | **BuildKit 把 `COPY app ./app` 判成 CACHED**（构建上下文快照和磁盘不一致）。镜像是「刚构建的」但内容是老的，四个绿勾里没有一个会报警 | `docker compose build --no-cache app` 重建；**部署后的第一件事是问容器有没有那个东西**（`docker compose exec -T app python -c "import app.xxx"`），不是问 compose 起没起来 |
| Docker VM 突然只有 4 vCPU / 7.76 GiB（原本 15 GiB） | 2026-10-22 为了模拟 4C8G 目标机，把 `%UserProfile%\.wslconfig` 写成 `[wsl2] memory=8GB processors=4 swap=2GB`，重启 Docker 后生效 | 要恢复就删掉或改成 `memory=15GB`；建议先保持 8 GiB，它更接近目标机（实测数据见第五节第 8 条） |

还有两条**不是环境问题、但每次都会浪费半小时**的：

- **别去 `docker manifest inspect` 判断镜像坏没坏。** 本机 `curl` 全 HTTPS 都返回 `000`，
  那些「30 秒超时」证明不了任何事；`docker pull` 走的是 Docker Desktop 自己的代理。
- **`cp -r` ＋ 无条件的 `Remove-Item -Recurse` 已经毁过一次 7 个刚写的文件。**
  删除和移动前先打印 `Resolve-Path` 核对，且**不要和写入放在同一步**。

### 14. CV 与榜的 6pp 偏差是系统性的，不是切法问题（2026-10-27 实测）

同一份 task 82 代码、同一个 LogisticRegression，换六种切法（5 折 / 10 折 / 5 折 ×3 seed /
不分层 5 折 / 80-20 ×10 seed / 70-30 ×10 seed）跑真实 891 行 Titanic：

| 协议 | 估计 | 对 0.76555 的偏差 |
| --- | --- | --- |
| skf-5（当前用法） | 0.8294 ±0.0147 | +6.4pp |
| skf-10 | 0.8271 ±0.0222 | +6.2pp |
| skf-5×3 seed | 0.8279 ±0.0147 | +6.2pp |
| kf-5 不分层 | 0.8272 ±0.0251 | +6.2pp |
| holdout-80/20 ×10 | 0.8335 ±0.0188 | +6.8pp |
| holdout-70/30 ×10 | 0.8306 ±0.0129 | +6.5pp |

结论：**切法只能解释 0.6pp，剩下 ~6pp 来自「891 行训练集的经验风险 vs 418 行测试集」本身的偏移**。
所以对这类小数据集：CV 只用于**相对比较**（谁比谁好），不用于绝对验收线；绝对看板只能是 LB。

待办（G）：把这条写进 `prompts/kaggle/03-experiment.md` 的验收口径，或换成训练集 >1 万行的赛题复验。

| 不带 `-i` 连 VPS：`Permission denied (publickey)` | `sshd` 不接受默认 key，只有 `vps3_ed25519` 在 `authorized_keys` 里；报错看起来像「服务器挂了」 | 命令里永远显式 `-i .ssh\vps3_ed25519`（`docs/ssh.md` §2 已写，仍会漏） |
| 并行会话的改动被 `git commit -a` 扫进别人的提交（`e847663`、`8f6f84b`） | 两边共用同一个工作区，暂存区不属于任何一方 | push 前先 `git log --oneline -3`；自己的提交用 `git add <具体文件>`，不要 `-a` |
## 五、没做完的事

1. **journal 已落盘**（2026-10-21，`D:\DSh\offer` 提交 `8c49f94`）。17 条进了
   of-0035–of-0051，编号已按库当时的最大号整体重排，`MANIFEST.md` 与索引也重写了。
   staging 已清空（D16 把最后 7 条落盘为 of-0053–of-0059）；这一节保留的教训含：MON2 读死端点、
   `a-stop-flag-resume-can-drag-history-back.md`（急停恢复把历史任务拖回队列）、
   `a-null-inside-case-when-has-no-type.md`（NULL 在 `CASE WHEN` 里没有类型，只在跳过路径上炸）、
   `a-gate-hangs-on-the-stage-that-never-writes-code.md`（代码门禁挂在只产文档的阶段会安静空转），
   落盘时按库当前最大编号续排。
2. **没有 reaper，刻意的**。worker 在阶段中途被杀，任务停在 `running`；D7 把它变成
   `stalled` 高优先级告警，但**不自动重发**——自动重发会让一次崩溃变成两次花钱。
   收尾靠第 ⑦ 页停掉再重发。
3. **`templates/noop.yaml` 的 `stages: []` 是契约占位**，用它发任务会 400。它证明的是
   「主干在没有模板时也能跑」，不是「有个空流程可用」。
4. **人工基线仍然是 NULL**。`runs.human_minutes` / `human_cost_usd` 从 D1 就建好了，
   没有人做过同样的活。评测报告里这一列写「缺」，不写 0（见 README 的 D9 段）。
5. **八个页面已经在真浏览器里逐页看过、点过一轮**（2026-10-21，headless Chrome + CDP；
   `/schedule` 是 D11 新加的，看的是「建日程 → 到点自动建任务 → 暂停/恢复/立即触发/删除」）。
   宽屏 1440 逐页截图；交互点过：建任务、急停、恢复、批准、驳回、Ctrl+Enter 建任务、
   看交接文档 / 重新渲染、空 Key 提交被拒。窄屏 390 / 768 用 CDP 量过横向溢出并截图。
   这一层抓到、修掉的问题：
   - 急停页「停」按钮请求在路上时不按住 → 连点两下插两条旗子；恢复一条之后另一条仍生效，
     任务被放回队列却没人领取（实测卡了 90 秒才看出来）。
   - 审批页「批准 / 驳回」同样没有防连点。
   - 交付物页点「看交接文档」后，文档按钮加载完会把同一栏里的「重新渲染」「下载 JSONL」清掉。
   - 窄屏：五页密表把整页撑宽（390 下审批 524px、监控 681px）；现在 ≤900px 时表格在自己的框里滚。
   - `/health` 上「已跑 N 个阶段」恒为 0：`worker.stages_run` 从来没被加过，现在直接报 `claims`。
   **还没做的**：真机触屏 / 软键盘（2026-10-22 用 CDP 的 `dispatchTouchEvent` 点过编辑/取消、
   用 420px 视口近似键盘顶起，都通过——**这是近似，不是真机**）、Firefox / Safari、拖拽类操作
   （界面里没有可拖的时间线控件，之前那句「拖时间线」是旧话术）。`97fd698` 之前连 `/app.css`
   都是 404，说明这一层的缺口是真的——别把它当成一遍就过了。

6. **⑧ 日程管理已在 D11 补上**（2026-10-21）：`/schedule` 页 ＋ `schedules` 表 ＋ `app/scheduler.py`
   的调度线程（15 秒一扫）。和规格 §3.7 原先写法有一处刻意偏差：**没用 `SQLAlchemyJobStore`**，
   APScheduler 只当 cron / 时区计算器，下次触发时刻记在 `schedules.next_run_at` 里——两份账本会打架
   （cancels 已经演过一次），而 JobStore 那份在第 ⑧ 页看不见。
   本轮补全的是「日常能不能用」这一层：改一条日程（`PUT`，改表达式立刻重算下次）、保存前校验
   cron/间隔/时区（暂停的日程也算得出来）、恢复失败时**保持暂停**并把原因写进 `last_error`
   （一条「启用着但没有下次」的日程会安静地永不触发）、页头显示「已排 / 线上 / 今天触发」三个数
   （按服务器本地日期算，页面上看到的日期保持一致）。建表走**增量迁移**：`db/migrations/00N_*.sql` 按文件名排序，`app/migrate.py` 在每次启动时对账、只跑没跑过的，台账是 `schema_version` 表；`db/init/001_schema.sql` 只建这张台账（那个目录只在空卷时执行）。
   并行会话先往 001 里加过一版 `schedules`，本轮把 003 的内容并回去、删掉 003，免得两份 DDL。
   已知限制写在 `requirements-v1.0.md` §3.7 的落地说明里：重启后 interval 相位重算、错过就跳过不补跑；
   **多实例闸门已补**：`scheduler_lease` 一行表，每轮 `UPDATE` 抢 TTL（两个扫描周期＋30 秒）租约，
   抢不到的一轮什么都不做，`/health` 写「备用」；租约靠时钟，时间漂移大时最多一个 TTL 的双主窗口。
   **到点真触发的 e2e 已补**：`tests/e2e_schedule.py` 真等一个 cron、真建出一条任务，约 $0.001/次。
   这一轮还修掉一个只在跳过路径上炸的坑：`db.mark_schedule()` 的 `CASE WHEN … THEN NULL` 没有类型上下文，
   asyncpg 报 `IndeterminateDatatype`，给每个参数加了 `::bigint` 才稳。
7. **同一个工作区可能有人在同时提交、推送、重建 app 容器**（冷启动演练时就撞上了：`github/main`
   在演练期间被别的会话推平了一次）。开工第一步先 `git status` ＋ `git log -1` 看现场，别在移动靶上
   判定「文档写错了」。2026-10-22 做 8 GiB 验收时又撞上一次：另一个会话的 `driver-platform-*` 栈
   和它自己的「8GiB 验收」任务都在同一个 Docker VM 里跑，内存峰值里一半是它的。

8. **4C8G 模拟实测（2026-10-22，本机 `.wslconfig` 限到 4 vCPU / 8 GiB）**：
   - `test_smoke.py` **PASS 505**、`e2e_sandbox.py` PASS 6 阶段，都在 4 vCPU / 7.76 GiB 上跑过；
   - 真任务内存峰值（本项目）：litellm 360 MiB ＋ postgres 74 MiB ＋ app 64 MiB ＋
     redis 7 MiB ≈ **505 MiB / 7760 MiB**；`MemAvailable` 最低 6303 MiB，
     **没有任何容器 OOMKilled**；swap 用了 438 MiB 但主要是并行会话的 grafana/agent 压的。
     结论：**8 GiB 对这套架构够用，真正的内存大头是 litellm，不是 agent 容器**。
   - 跑通路径上先后撞到三个真问题，都已修（`6c7241c`）：①`_split_files` 把 ```file:``` 块
     从正文里切走后直接删掉，Q8 看到的是「文档承诺了却没给文件」，每轮驳回同一件事；
     现在切出处留一行「（文件块 xxx 已切出，内容见附件）」，评审侧把附件单独标成
     `## 文件附件：…`，`prompts/07-review.md` 升到 v2 明说「位移是系统做的，不要判 fail」。
     ②重跑**不带上一版原文**，模型只能凭记忆重写 README，评审指的字面量它根本没写过；
     现在 `_previous_text()` 把上一版文档与文件原文附进反馈。③dev 产物撞 8192 输出上限
    （`finish_reason=length`）直接判死；现在截断会把半截正文带回反馈、重跑一次，
     并且 `prompts/04-dev.md` 加了「整条回复 ≤ 约 5000 字」的输出预算。
   - 修完实测：任务 **#60 六阶段全绿**（goal/design/prototype/dev/eng/deliver 全 pass，
     dev 3 次尝试，花费 **$0.0213**）。

9. **Kaggle 模板的实地验收（D12，2026-10-22，任务 #61–#64，合计 ≈$0.17）**：
   跑通了六个阶段、九个门禁、人工出口，但**没有一次走到「全绿」**。撞到的四个问题里修掉三个：
   - ① **代码门禁挂错了阶段**：`Q1–Q7` 原先挂在 `evaluate`，而 `evaluate` 的 prompt 只让模型
     产出一份 markdown（误差分析），模型不会去改 `src/` 的格式——Q1 每轮都失败，「被检查的文件
     与门禁裁决都没变」触发签名守卫，循环直接停。已把 `Q1–Q7` 挪到 `experiment`（写代码的
     阶段），`evaluate` 只留 `no-lb-read + Q8`，冒烟里加了归属断言。
   - ② **沙箱镜像没有 ML 三件套**：`numpy/pandas/scikit-learn` 不在 `Dockerfile.agent` 里，
     于是 Q3(mypy) 报 `Cannot find implementation or library stub for module named "numpy"`、
     Q4(pytest) 在收集阶段就炸——任何机器学习代码都必然失败，而失败原因看起来像「代码不合格」。
     已把三件套装进 agent 镜像。
   - ③ **`experiment` 没写 `max_tokens`**：默认 8192，模型一封信就 `finish_reason=length`，
     截断重试三次仍是半截文档。已给该阶段 32768，并在 prompt v2 里写明门禁会自动检查格式、
     沙箱里已有三件套、`ruff check` 会拦哪几类写法。
   - ④ **没有「跑实验」的入口（D15 已补）**：模型没有执行权，写不出 CV 读数 → `Q9` 判
     「无可交付结论、高风险」→ 停在 `HG3`。补法复用门禁框架：`config/gates.yaml` 加 `Q10`
     （`python -m src.run_experiments`，`applies: [data]`，没数据记「不适用」而不是失败），
     挂在 `experiment` 的 Q7 之后、评审之前；`data/` 只读挂进沙箱，提示词 v3 要求模型写这个
     脚本、读 `data/train.csv`、按行打印读数 JSON（180 秒超时）。读数是门禁跑出来的，
     评审看到真数字，不是模型的推测。
   顺带修掉一个验收脚本自己的错：`accept-kaggle.ps1` 原先对任何待审批点都自动批准，
   把「8 轮不过 → 转人工」的重跑变成了「无限重跑」；现在只批 `human:*`，碰到 `gate` 就停。

10. **dev 循环不收敛的两个真因（D14，2026-10-23）**。此前几轮把 dev 的空转归因为「模型
    不听话」，实测是两个机制在互相拆台，都和模型质量无关：
    - ① **文件块被内层代码围栏截断**：文件块原来固定用三个反引号包，README 里的 ```sh
      代码块结束行会抢先匹配「文件块结束」，文件只剩前 40–300 字。Q8 每轮如实报「附件被
      截断」，但每轮又被同一个解析器切坏。现在外层用**四个反引号**、开闭必须等长
      （`agent.FILE_BLOCK_RE` 的回引号配对），`prompts/04-dev.md` 升到 v3 写明这条，
      `tests/test_smoke.py` 加断言（内层三个反引号不能截断外层块）。
    - ② **评审把可修的缺陷升格成人工暂停**：`high_risk` 本应只给「本阶段收不了口」的事，
      实测却把「自设的文件数被自己超了」「验收命令本环境跑不了」「文档承认有未决问题」
      都判成 high_risk，而 `high_risk → need_human` 一停，迭代当场结束。`prompts/07-review.md`
      升到 v3 收紧判据：能自己收口的判 `fail`（下一轮修），只有外部依赖/许可证/对外接口/
      不可逆动作才判 `high_risk`；`04-dev.md` 补一条「自己定的约束自己收口」。
    - 另：`default.dev` 与 `kaggle.experiment` 档位 `code-strong → planning`（reasoner，
      `max_tokens: 32768`），理由是驳回原因多为「文档自相矛盾」，一致性是推理档强项；
      评审仍留 `judge`（chat）。
    - 回归：任务 **#65** 修复前在同一位置被判 `high_risk` 停住；修复后 `dev` 一轮
      `Q8 pass` + `Q9 pass`，`eng`/`deliver` 相继通过，全流程 `done`，花费 **$0.0261**。

11. **Kaggle 实验执行入口（D15，2026-10-24，任务 #66–#70，合计 $0.2629）**：补上 D12
    留下的缺口「模型没有执行权，写不出真实 CV 读数」。做法是复用门禁框架，不新增机制：
    - ① `config/gates.yaml` 加 `Q10`（`python -m src.run_experiments`，`applies: [data]`），
      挂在 `experiment` 的 Q7 之后、评审之前；`data/` 只读挂进沙箱。没有数据时 `applies`
      判「不适用」——把「环境里没东西」记成「质量不合格」是 D12 门禁错层的同一个坑。
    - ② 提示词 `prompts/kaggle/03-experiment.md` 升到 v5：要求写 `src/run_experiments.py`
      （读 `data/train.csv`、按行打印读数 JSON、≤120 行），并给**输出硬上限**
      （整封信 ≤ 6000 tokens、文档 ≤80 行、最多 2 条路线）。不给上限时实验阶段
      连续三次把 32768 全花在「文档里再抄一遍代码」上，每次 2.5 分钟。
    - ③ 两处门禁口径修正（都是模型修不掉的，属于「门禁判错了对象」）：
      `Q3` 加 `--explicit-package-bases`（沙箱里 `/work/src` 会被同时认成 `features` 与
      `src.features`，报 Source file found twice）与 `--ignore-missing-imports`
      （pandas 没带类型存根，报 import-untyped）。
    - 回归：**任务 #70 六阶段首次全绿**（`done`，`$0.0791`，16 次模型调用）。`Q10` 实测输出
      4 条路线（accuracy 0.78 / 0.94 / 0.9367 / 0.72，带 fold_scores/std），`Q8` 在迭代 4
      抓到「文档声称与实测不一致」、迭代 5 判 pass。前四个任务 #66–#69 各因一个自己没料到的
      坑停下（截断、mypy 两个口径），共 $0.1838。
    - 还没做的：真比赛数据与真提交、`evaluate` 阶段的执行环节、4C8G 上的 Q10 实测。
12. **人工基线可填了（D16，2026-10-24）**：`runs.human_minutes` / `human_cost_usd` 从 D1 建表起一直是 NULL，
    因为没有人在这个系统里「做同样的活」。这一轮把它变成可填的：
    - 任务页加「人工投入」（分钟、金额，只填一项也行），写在该任务**最后一次调用**上，接口
      `POST /api/task/{id}/human`（内部仍是 D1 的 `db.set_human_effort`，没有新表）；
    - 交付物页加「人工」列，与机器成本并排——中间隔着这一列，`$0.0791` 才有对照物；
    - 三个拒法：没有 run 的任务 409、两个字段都空 409、负数被 pydantic 拒；没填就显示「—」不是 0。
    - 实测 `#70` 记 10 分钟（下限估计，不是秒表），交付物页显示「10 分」；当时冒烟 524。

13. **公网身份与 QQ bot 的应用侧（M0/M2，2026-10-24）**：给「常开云主机 + Cloudflare Tunnel + Access + NapCat」
    这条自用部署打底，只做了应用侧（Tunnel/Access 联调、真 QQ 登录都还没做）：
    - `app/auth.py`：五种身份（Access 头／bot token／会话 cookie／本机回环／未登录），配了
      `CF_ACCESS_AUD` 时验 Access 的 RS256 签名（JWKS 缓存一小时），没配只认头并写明取舍；
      会话是 HMAC 签名 cookie（scrypt 口令，`python -m app.auth hash` 生成）；
    - 中间件：未登录时 HTML 303 到 `/login`、`/api/*` 401；白名单只放 `/health`、`/metrics`、
      `/app.css`、`/login`、`/logout`、`/api/bot/onebot`；
    - 所有写身份的地方（审批、驳回、急停、日程增改删/触发）都改成**认证身份覆盖请求体自称**，
      只有本机回环继续信 `actor`（冒烟与 worker 走这条）；
    - `app/bot_onebot.py` + `POST /api/bot/onebot`：OneBot 11 的最小适配层，`/status`、`/tasks`、
      `/task`、`/approve`、`/reject`（中文别名也行）；私聊只认 `BOT_ALLOWED_QQ`，群里必须 @ 且群号在白名单；
    - compose：8010 只绑回环、`napcat` 服务进 `profile: bot`（默认 `up` 不拉 1GB 镜像）、新增
      M0/M2 的十个 env；`.env.example` 与 `docs/deploy-vps.md` 第 8/9 节写了 Tunnel、Access、NapCat 的步骤；
    - 冒烟 572（新增 auth/bot 两节：五种身份判定、会话签名、白名单、`/status`、`/approve`、`/kill`、`/resume`、`/schedules` 走假 api）。\n    - bot 命令补齐到能远程运维：`/status`、`/tasks`、`/task`、`/approve`、`/reject`、`/kill <id>`（插 task 级旗子）、\n      `/resume <id>`（按任务号找生效旗子再撤销）、`/schedules`（开关与下次触发）。端点鉴权实测：无 token/错 token → 401，\n      对的 token + 已解析事件 → 200（NapCat 不在时返回 `回复发送失败`，不重试）。
    - 真 Tunnel + Access 端到端已在 **2026-10-25** 打通（证据在第九节）；**未做**：真 NapCat 登录与收发、CF 跨境延迟实测。
    - **M1 已真机打通**（2026-10-25）：`panel.example.com` → Cloudflare Tunnel → `127.0.0.1:8010`，Access 应用只放
      `Wang.qian__@outlook.com`；`CF_ACCESS_AUD` 填进 `.env` 后应用开始真验 RS256。踩到的坑：
      `requirements.txt` 漏 `cryptography`，验签分支每次抛 ModuleNotFoundError、被同一层 `except` 吃掉，
      表现是「Access 登录成功但被弹回登录页」——已补依赖并加了真 RSA 验签的冒烟。
    - M1 的实施步骤已拆成 `docs/checklist-m1.md`：前置检查 → 装 cloudflared → 建 Tunnel → 配 Access →
      接线 → F1–F6 六条验收 → 失败速查。租到机器后按它逐条勾选，不用再回来读本节。
### 15. D20–D22：换赛题（Spaceship Titanic），四个写死的口径 + 一个方向相反的读数
（2026-10-27 实测；任务 #83–#86，合计 $0.144）

同一套模板换到第二个比赛，连挂三次才走到 done，每次都暴露一个「只有 Titanic 成立」的假设：

1. **`submit` 阶段把 `src/` 挂成只读**，而它正是写 `src/train.py` 的阶段 → Q11 两轮 `No module named src.train`（#83）。改为 `rw` 含 `src`（数据仍只读）。
2. **`Q12` 只认标签 `0/1`**，Spaceship 的标签是 `True/False` → 同轮失败。改为 `0/1/True/False` 大小写都认。
3. **`evaluate` 把读数写成占位符**（`0.7xxx`、「见下」、「以日志为准」），Q8 判编造（#84）。卡尺是对的，提示词没堵住 → 补「表格里不许有占位符」一节。
4. **`06-submit.md` 只说「必须产出 src/train.py」，没教 `file:` 块写法** → 模型把代码放进普通代码块，一个文件都没落盘（#85，连文档都没写）。补「怎么把文件写进工作区」+ 冒烟断言。

#86 六阶段 done（$0.0406），真提交 **ref 57704977，LB 0.79074**（4277 行，`True/False` 标签）。

**方向相反的读数**：同一份代码，Spaceship 的 CV 0.7391（rand5 五折）**低于** LB 0.79074 约 5.2pp；
而 Titanic 的 CV 0.8294 高于 LB 0.76555 约 6.4pp。所以「CV 减几个点就是榜分」这种换算在两个比赛上都不成立，
方向还会反——CV 只能做同类方案之间的相对比较（见第 11 条）。

**换赛题仍是部署级操作**：`KAGGLE_COMPETITION`（`app/submit.py:53`）改 `.env` + 重建 app，数据放进 `workspaces/task-<N>/data/`；没有进 UI。

13. **换赛题成了配置，不是代码（D23，2026-10-28）**：`config/competitions.yaml` 一行一个比赛
    （`id_column` / `label_column` / `labels` / `test_rows`），`app/competitions.py` 是唯一读者，
    门禁沙箱通过 `SANDBOX_*` 拿到值（`Q12` 用 `SANDBOX_LABELS` 断言标签，`06-submit.md` 的行数从 `test_rows` 来），
    `preflight` 的表头/标签/行数检查也读它——**行数不符在预演里只提示、真提交才拒**。
    代码里已无比赛名；冒烟断言「配置里至少登记 titanic 与 spaceship-titanic」「Q12 命令含 `SANDBOX_LABELS`」。
    部署侧步骤见 `docs/deploy-vps.md` §13。

14. **Spaceship 特征对比的结论（D24，2026-10-28）**：真数据 8693/4277 行、5 折 CV，
    A 基础 0.7268±0.0064、B(+群体) 0.7262±0.0079（**−0.06pp，等于噪音**）、
    C(+舱位) 0.7551±0.0101（**+2.83pp**）。结论：群体特征没用，舱位拆分才是那一跳；
    Q10 的读数落盘走的是同一套 `dump_gate_outputs`，报告里能直接引。
    同轮暴露的两个提交侧缺陷**已修（提示词 v7，`204f93e`）**：`06-submit.md` 给了安全骨架
    （只喂数值列、`fillna`、不碰 `qcut`、标签按真实取值、缺 `sample_submission` 就从 `test.csv` 取 id），
    `03-experiment.md` 补了分箱的重复边界规则（`duplicates="drop"` / 常量列先过滤）。
    任务 113 六阶段 done（$0.059），真提交 **`ref 57726213`、LB 0.7255**（4277 行）；
    同轮 Q10：A 0.7260±0.0084、B 0.7243±0.0059（**−0.17pp**）、C 0.7527±0.0112（**+2.67pp**），
    与上一条结论一致。CV 这次比 LB **高** 2.7pp（上次是低 5.2pp）——方向再变一次，更说明「CV 不换算成榜分」。

## 六、已验证 / 未验证（别把这两栏混起来）

- 真机复核（2026-10-28，用户手机 5 张截图）：导航单行横滑、pill 不竖排、急停「停」按钮吸底不被软键盘顶出、审批表窄屏只留任务+决定；CDP 390×844 触屏等价复现通过（`e859dca`）。
- 仍属未验证：Firefox/Safari（只在 Chromium 内核验过）。


已验证（有实测输出为证）：
- **升级/回滚演练（2026-10-28，H）**：本机隔离 worktree（项目名 `reltest`）实测 v0.2.0→v0.3.0；演练当天发现「schema 不自动迁移」，当天就改成 `db/migrations/` + `schema_version` + 启动自动执行（冒烟在临时库上验空库→全绿→重跑幂等）。回滚 v0.2.0 不需要反向迁移（`PASS 634`）。热缓存 build 21–67s，升级/回滚 1–2 分钟。明细与照抄命令在 `docs/upgrade-rehearsal.md`。
- **换赛题实测（2026-10-27，D20–D22）**：Spaceship Titanic（8693/4277 行）走完六阶段并真提交，`ref 57704977`、LB **0.79074**；CV 0.7391 比榜分低 5.2pp（与 Titanic 的 -6.4pp 方向相反）。期间修掉四个写死的口径（submit 的 src 只读、Q12 只认 0/1、evaluate 占位符、submit 不教 file 块）。

- **E2 自动提交（2026-10-27）**：submissions 表 + 前置门禁（Q11/Q12/Q8/Q9 最近一次全 pass）+ DAILY_SUBMIT_MAX 日配额（dry_run 不占额度）+ SUBMIT_ENABLED 默认关；任务页有「提交到比赛」区（行数、sha256、状态留痕）。冒烟 **709 checks**；现场验过 503（开关关）与 409（无 submission.csv）两条拒绝分支，真上传仍未打开。
- **同模板并发不串写（E 收尾，2026-10-29）**：`claim_task` 的 `FOR UPDATE SKIP LOCKED` 真并发验过——新 `tests/e2e_concurrency.py` 两个线程各调一次 `worker.worker.run_once()`，两条任务都被捞（`claimed == 2`）、都到 `done`、各自 `notes/ping.md` 只含自己的简报（互不包含）。为它新增探针模板 `templates/ping.yaml`（单阶段、`max_tokens: 1024`、不挂自动提交）与 `prompts/00-ping.md`。踩到两件事：提示词缺 `<!-- prompt_version: N -->` 头会被 `prompts.load` 直接拒；清理任务要按外键顺序删（只有 `runs` 是 CASCADE，`gate_runs/artifacts/spans/events/submissions` 得先删，否则删 `tasks` 被挡）。当前冒烟 `PASS 939 checks, 4 templates`。- **比赛口径配置化（G，2026-10-29）**：`config/competitions.yaml` 每行多了 `metric` / `cv` / `acceptance`；`app/competitions.rubric()` 渲染成一段「本节比赛的口径」，worker 只对 `kaggle` 模板追加到系统提示（`agent.run_stage(..., extra_system=...)`，不改提示词的 `prompt_sha256`）；门禁沙箱拿到 `SANDBOX_METRIC` / `SANDBOX_CV` / `SANDBOX_ACCEPTANCE`，Q10 的实验脚本据此选指标。已用真实 `prompts.load` 验过一次：kaggle 阶段系统提示含「主指标/验收线」，default 阶段不含。冒烟 `PASS 971 checks`。- **提交配额策略（I，2026-10-29）**：`DAILY_SUBMIT_MAX` 是**我们的策略**（默认没设），`config/competitions.yaml` 的 `daily_submits`（titanic / spaceship 都是 5）是**平台上限**；策略没设时退回平台上限，不再拍脑袋用 1。配置页「比赛」那行显示「今日真提交 N/上限」，来源也写在上面。冒烟 `PASS 975 checks`。- **面板 E3/E4（2026-10-26）**：失败任务从指定阶段重跑（工作区不清空，只给已跑过的阶段）、任务时间线（阶段起止 / 门禁 / 事件 / 决策合成一条按时间排序的流，CDP 实测通过）。

- **运行时开关（②A+B′，2026-11-05）**：`settings` 表（迁移 `005_settings.sql`）+ `app/settings.py` 把六个开关从 `.env` 搬进库：`INTAKE_ENABLED / INTAKE_MAX_TURNS / INTAKE_MAX_COST_USD / SUBMIT_ENABLED / DAILY_SUBMIT_MAX / DAILY_BUDGET_USD`。读取顺序 **库 → env → 白名单缺省**，配置页「运行时开关」逐行 `PUT /api/config/switch`（不重启、不写 `.env`，`decisions` 记 `kind=config`）。三条语义：空串=清行回 env、`0`=明确关、白名单外 400；密钥永不进表。冒烟 **PASS 1348 checks, 4 templates**；实测 `INTAKE_ENABLED=1[默认]`（清行后回到缺省）、`SUBMIT_ENABLED=0[.env]`、`DAILY_SUBMIT_MAX=1[.env]`（显式 0 仍能关掉当天的真提交）。- 六阶段真跑通、门禁真跑在沙箱里、挂载矩阵真读真写、急停真能在调用中途生效、
  虚拟 Key 真被签发与回收、四道线真能拦住新任务、网关真会用 422 拒绝超预算、
  DOC1–DOC8 真在真数据上渲染过、A/B 裁判真跑过 3 对且 3/3 与外部判据一致。
- 冒烟测试 **560 条断言**（纯数据 ＋ 假对象，只有一条到网关 `/key/info` 的只读 GET；D15 起含 Q10 与 Q3 口径断言，M0/M2 起含访问层与 OneBot 适配层断言）。
- **default 模板六阶段真跑通**（2026-10-22，任务 **#60**，goal→design→prototype→dev→eng→deliver
  全 pass，dev 3 次尝试，`$0.0213`）；修掉的是三个循环缺陷：文件块被切走后评审看不见内容、
  重跑不带上一版原文、dev 产物撞 8192 输出上限。
- **4 vCPU / 8 GiB 模拟环境**下三件套全过（2026-10-22）：冒烟 498、沙箱矩阵 6 阶段、
  真任务内存峰值本项目 ~590 MiB、无 OOM、`MemAvailable` 最低 6.2 GiB。4C8G 买或不买，
  内存这一项已经不是未知数。
- **真 4C8G 云主机**（2026-10-23，阿里云 Ubuntu 22.04）：`docker compose up -d --build` 起栈、
  冒烟 `PASS 507`、沙箱矩阵 6 阶段 PASS、agent 镜像本地构建 819 MB；两个真任务分别 `$0.0334`
  与 `$0.0359`，都停在 `dev` 循环用尽（不是环境失败）；宿主 `used` 峰值 1.18 GiB、
  `available` 最低 6.0 GiB、CPU app ≤ 24% / litellm ≤ 8%。两处只有云主机才暴露的坑：
- **真 4C8G 云主机上完整跑通一轮（2026-10-24，任务 #6，新代码 959de60）**：六阶段全 `pass`、`dev` 四次尝试（`Q1–Q9` 20 条门禁记录）、`worker` 记 `已跑 6 个阶段`、`/health` 为 `ok`；**5 分 01 秒、$0.0333**；`used` 峰值 1 120 MiB、`available` 最低 6 109 MiB、容器峰值 litellm 854 / app 76 / postgres 71 / redis 7 MiB；CPU 峰值 app 23.3 %、litellm 12.2 %——结论「2C4G 就够、4C8G 是给本地跑模型留余量」，明细在 `docs/deploy-vps.md` 第 6 节。litellm 的
  640m 会被 Prisma 自举峰值顶破（`docker events` 里是 `oom` → `die exit=137`），以及 Linux 上
  docker 套接字的组 gid 不是 0（要 `DOCKER_GID`）。
- 日程到点真触发（`tests/e2e_schedule.py`：真等 cron、真建任务、只建一条、超宽限只记跳过）；
  触屏与「软键盘顶起」用 CDP 触摸事件 + 420px 视口近似验过——**近似，不是真机**。
- 多实例闸门：租约抢不到的一轮确认为「备用」且不触发（e2e 里两轮扫描验证计数不变）。
- **CI 现状（2026-11-18 更正）**：`.github/workflows/ci.yml` 已收窄触发——
`on.push.paths-ignore` 含 `web/**`、`docs/**` 等纯文档/样式目录；`e2e-sandbox`（真起容器的
沙箱挂载矩阵）只在 `pull_request`、`workflow_dispatch`，或提交信息带 `[sandbox]` 时才跑。
原因：GitHub Actions 免费额度 2000 分钟/月被「每次 push 都跑冒烟 + 沙箱矩阵」在一天内跑光。
下面这段是**收窄之前**的历史描述，仍能说明当时 CI 验到哪一层。
- **分组启动（2026-11-18 补）**：`docker compose up -d` 起的是**默认组 = 面板 6 个服务**
（`postgres`/`redis`/`litellm`/`workspaces-init`/`sandboxd`/`app`）；`app` 以外的 bot 侧
（`bot`/`napcat`/`brain`/`stt`/`gsv`/`redis-bot`）挂在 `--profile bot`，`cloudflared` 挂
`--profile tunnel`，`dsh-runner` 挂 `--profile dsh`。**不要给面板组起 profile 名**——
`docker compose up -d` 若一个服务都不起，所有脚本与肌肉记忆立刻断。

- **CI（2026-10-24）**：.github/workflows/ci.yml 只跑冒烟：构建 app 镜像（gha 缓存）、cp .env.example .env、起 postgres/redis、用**网关不可达**的 LITELLM_BASE_URL=http://127.0.0.1:9 跑 `tests/test_smoke.py`（本地等价命令实跑 PASS 511 checks，证明不依赖 litellm）；沙箱矩阵与付费 e2e 不进 CI。
- **M1 公网入口真机打通（2026-10-25）**：panel.example.com → Cloudflare Tunnel → 127.0.0.1:8010；Access\n  登录后应用真验 RS256（cryptography 依赖是那次抓到的真 bug），写操作的身份进 decisions.actor\n  （实测 owner@example.com）；源站 8010 从公网不可达。明细见第九节。\n- **M3 QQ bot 端到端真通（2026-10-25）**：专用小号 `妲霏雨`（100000001）经 NapCat 2.16.0 登录，OneBot v11 上报带 HMAC-SHA1 `X-Signature`；实测「服务端模拟上报 → handled:true → 手机 QQ 收到状态」，加上用户真发 `/status` 收到回复。踩掉三个真 bug：NapCat 发的是 X-Signature 不是 Bearer、白名单空串会把所有人滤掉、同步 urllib 在 async 处理器里堵死事件循环（`TimeoutError: timed out`）。
- **M4 日常运营 runbook（2026-10-25）**：`scripts/backup.sh` 在 VPS 上真跑，产出 `wat-*.dump` 246K ＋ `config-*.tgz` 81K，`pg_restore --list` 能读；`/etc/cron.d/wat-backup` 每天 03:15 跑；app/litellm/postgres/redis 的 json-file 日志上限 10m×3（`docker inspect` 已确认生效）。恢复/更新/巡检步骤在 `docs/runbook-m4.md`；异地那份（OSS bucket `wat-backup`）也已接通：每日 03:30 把 `/root/backups` 传 OSS（内网 endpoint，不计流量），远端留 30 天，失败时脚本 `exit=1`。
- **Kaggle 模板的骨架真跑过**（2026-10-22，任务 #61–#64，≈$0.17）：六阶段、九个门禁、人工出口
  都按数据走；Q1 被模型在 5 轮内修到通过，Q2 只差两个 lint 错误时循环次数用尽；`gate` 升级到
  人工审批点时验收脚本真的停下来等人。
- **Kaggle 模板走到「全绿」**（2026-10-24，任务 #70，$0.0791）：`experiment` 新增门禁 Q10 在沙箱里
  跑 `src/run_experiments.py`，Q10 输出 4 条路线真实 CV（accuracy 0.78 / 0.94 / 0.9367 / 0.72，
  每行带 fold_scores 与 std），Q8 在迭代 4 抓到「文档声称与实测不一致」、迭代 5 通过，六阶段
  done。数据是工作区 `data/train.csv`（300 行合成泰坦尼克），**不是真比赛数据**；evaluate 阶段
  仍是纯文档（没有执行环节），真实提交也没做过。

未验证 / 只在纸面上成立：

- **真 Kaggle 提交与真比赛数据**。全绿那轮用的是 300 行合成数据、没有真 `train.csv`，也没有
  提交过任何东西；`evaluate` 阶段仍然只产文档（误差分析没有执行环节）。
- **4 C / 8 GiB 目标机上的 Q10**：agent 镜像装了三件套，但没在云主机上跑过带 Q10 的实验阶段。

- **真正的 4C8G 云主机**（含真实磁盘 IO、云网络、邻居 CPU 争用）。2026-10-22 的模拟只把
  Docker VM 限到 4 vCPU / 8 GiB，验的是「内存与容器形态」。2026-10-23 已在真 4C8G 阿里云
  ECS 上起栈并跑真任务（冒烟 507、沙箱矩阵 PASS、宿主内存峰值 1.18 GiB / 可用 6.0 GiB），
  **但仍没验证的是长时间运行**（数小时的稳态 CPU/磁盘、镜像构建在有邻居争用时的时间、
  云盘随机 IO 对 postgres 的影响）。
- **换会话、重装、冷启动这条路径**——2026-10-21 做过一次只读演练（新会话只读 `AGENTS.md` ＋ 本文件，
  按第三节实跑），结论「差一点」：开工清单能跑通，但状态表自引用、首页没有心跳、⑧ 日程管理缺口
  这三处会让人先考古半小时。前两处已在本轮改掉，第三处的日程已补、真机触屏与浏览器矩阵仍缺。
- **NapCat 重启要重新扫码**：登录态只活在容器里，重启即失效；没做持久化登录/自动登录，这是 M3 的已知限制。
- **真机触屏 / 软键盘、Firefox / Safari**。触屏与 420px 键盘视口是 CDP 模拟，Safari 的
  事件模型与 iOS 键盘顶起行为没验过。
- **模板作者的手工纪律**：`replaces:` 只是声明，加载期只校验它指向的阶段 id 存在，
  说真话靠人。

- **备份真恢复演练（C）**：`scripts/restore-drill.sh` 在 VPS 上真跑过，临时库恢复后
  逐表对账 `tasks 6/6`、`runs 54/54`、`decisions 47/47`、`gates 118/118`，配置包可解；
  脚本是 LF 的，Windows 上改完别直接覆盖（CRLF 会让 bash 报 `set: pipefail`）。
- **日预算闸门（D）**：`DAILY_BUDGET_USD`（0=不设）→ worker 到上限就不领新任务
- **真提交（E2）**：`POST /api/task/{id}/submit` `dry_run=false` 在 VPS 上 4.8 秒 200，回执 `ref: 57668681`，Kaggle 榜 `COMPLETE 0.76794`；`www.googleapis.com` 上传口需钉到可用的 Google 前端（`extra_hosts`，见 `docs/deploy-vps.md` 12.1）
  （任务留队列，第二天继续），10 分钟去重写 `alerts(budget:daily)`；
  `/api/monitor` 有 `daily_budget`，监控页「四道线」表有一行「日预算闸门」。
  VPS 现场自检：limit=0.006、造 0.05 花费 → 任务 25 秒未动、告警落库、面板可读，恢复后归零。
  冒烟 627（本机）/ 634（VPS）全过。

### 新鲜度探针与 timer 调度（2026-10-30，`/health` 新增两个组件）

- `components.backup`：看 `/srv/backups` 里最新 `wat-*.dump` 的年龄，超过 `BACKUP_MAX_AGE_H`（默认 26）就 degraded；`BACKUP_DIR` 空串 = 本机不检查。
- `components.bot`：看 `events` 里 `kind='bot.report'` 的最后一条（上报时 60 秒只记一次），超过 `BOT_REPORT_MAX_AGE_H`（默认 48）就 degraded——`napcat` 只能证明「它自己登录着」，这条才证明「事件真的到 app 了」。
- 备份调度从 cron 换成 `wat-backup.timer`（`Persistent=true` + `OnBootSec=10min`）：cron 在关机的夜里不补跑，实测 10-25 之后 5 天一条 dump 都没有，而 crontab 里两行都在。安装：`sudo bash scripts/install-backup-timer.sh`。

### 记忆整理也进了 /health（2026-10-31，`components.digest`）

整理是后台活：没人等它，失败了也不影响任何人当场回话——所以它能悄悄停好几天。
2026-10-30 就是这个形态：cron 那行 `curl` 不带 `-f`，`/digest` 回 502 时退出码仍是 0，
`&& touch stamp` 把失败记成成功，再被 `find -mmin -1200` 静默压掉 20 小时的重试。

- brain 侧：`digest()` 无论成败都在 `finally` 里 `recordDigest({ok, ms})`，落
  `DSH_HOME/wat-digest.json`（运行时状态，不入库，跟 `brain-home` 卷走）；
  `GET /health` 带 `digest: {known, ok, ms, at, age_s, stale}`，
  阈值 `DIGEST_STALE_MS = 26 小时`（cron 20 小时去重 + 一轮余量）。
- app 侧：`components.digest`。正常时 detail 是「最近一次整理成功，104 秒，2.0 小时前（正常区间 50–140 秒，取决于这轮有多少新流水）」；
  `>26 小时没成功` 或 `>300 秒`（会被 `BRAIN_DIGEST_TIMEOUT_MS` 砍在半路）判 degraded，
  并在 detail 里给出手工重试命令 `curl -sSf -X POST http://127.0.0.1:8088/digest`。
- 正常区间是实测的：2026-10-31 三次分别是 **53 秒**（刚整完一轮、只补了几条）、
  **104 秒**（input 39k / output 16.8k）、**134 秒**（input 45k / output 24.6k）。
  比 140 秒慢得多、或者 `age_s` 一直往上走，就是有问题。
- 冒烟钉四种状态（正常 / 太久没成功 / 超时 / 还没跑过）+ 三条静态断言（`recordDigest`、
  `digestStatus()` 进 `/health`、`DIGEST_STALE_MS` 有明确阈值）。

### 掉线告警：检测早就有，送达补在「恢复那一刻」（2026-10-31，`#10`）

NapCat 掉线这件事**一直能被测出来**（`/health` 的 `napcat` 组件调 `get_login_info`，
不是看容器状态），但 2026-10-31 10:15–10:45 那次的证据说明「测出来」≠「有人知道」：

```
alert 304  health/cli  count=7  detail: DEGRADED napcat：连不上/没登录（… Connection refused）
  qq:        failed   URLError: <urlopen error [Errno 111] Connection refused>   ← 掉的就是它
  telegram:  skipped  没配 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
  web:       sent     （面板第 ④ 页）
```

三次检查、七条计数、全部只在面板里。所以 `scripts/healthcheck.sh` 加第五件事：
**恢复那一刻补报一条**（`info`，dedup `health/napcat-recovered`，静默 1 分钟）——
掉了多久、几次检查失败、期间告警落在哪。选这个时机的理由很实在：那一刻 QQ 刚回来，
是全流程里**唯一保证能送达**的窗口。

- 状态存宿主文件 `HEALTH_NAPCAT_STATE`（默认 `/var/lib/wat-napcat.state`，内容 `<since秒> <次数>`）。
  不存库：healthcheck 跑在宿主 cron 上，app 自己躺着时这条也得成立；补报完 `rm -f`，
  否则下一次恢复会把上一次的时长再说一遍。
- 掉线那条告警的正文后面补一句「（QQ 掉的就是它：这条只在面板与 logs/healthcheck.log 里）」——
  一条看起来正常、实际没人收到的通知，比没有通知更坏。
- `app/alerts` 命令行本来就逐渠道打印投递结果（`qq: failed` 这种行就是现场证据），
  冒烟现在就钉住它：**「发了但没人收到」必须在日志里看得见**。
- 冒烟断言六处（状态文件、可覆盖的环境变量、独立 dedup、诚实标注、补报后清状态、逐渠道打印）。

要「掉线期间就推到手机上」，得接一个不经过 NapCat 的出口（Telegram 或任意 webhook）——
那需要一个外部账号/URL，属于要单独拍板的事，现在没做。



旧会话的存储已经是这些数字：`session.v4.jsonl.zstd` **14 MB**，旁边还有 4 个
`bak-*` 备份（说明它被外部修过 4 次），客户端原生压缩落地过 **4 次**，最近一次
替换了 3892/3895 条记录。输出预算还被钉在 740,937 tok 的地板上（一次被拒绝的
compaction replay，**会话级粘住**，只有新会话能解除）。

所以：**换会话不是洁癖，是这个会话已经接近「细节被全量替换」的状态。**
新会话从这份文档 ＋ README ＋ git 起步，比从压缩过四轮的历史里捞更可靠。

- **建任务前的讨论区（D1，`4ab301b`/`d79f75c`）**：`discussions` 表 + `app/intake.py` + 6 条 `/api/discussions*`
  路由；`accept` 是唯一建任务入口（留 `decisions` 一行）。闸门 8 轮 / $0.02 / `INTAKE_ENABLED` 默认开。
  实测两轮 $0.0006 出齐草稿 → 建任务 → 重复采纳 400；冒烟 **PASS 1194 checks**（新增 9 条），本机与 VPS 均过。
- **建任务前的讨论区 UI（D2，`2801ac1`）**：总览页可折叠面板——档位二选一、对话记录、草稿面板，
  「采纳并建任务」走 `accept`（唯一建任务入口）。本机 CDP 真跑到建任务 #343/#344 并急停；VPS 已部署。
  两个真跑的坑已修：`acceptance` 可能是一段文字、采纳按钮被 `busy` 卡成永久灰。
- **监控页任务问答（D3，`a713437`）**：`kind=task` 的讨论区 + 六个只读工具（summary/events/gates/costs/artifacts/decisions），
  全部按 `task_id` 限定、不建任务。实测 #76 一问答出总花费 `$0.0774` 与 Q8/Q9/Q4 失败轮次；冒烟 `PASS 1297 checks`（本机与 VPS）。
- **讨论区收尾（D4，`e5841e3`）**：监控每小时清 7 天前的讨论（删了才记事件）、`/health` 多一行 `intake`（关掉时报「关闭」而非故障）、
  `INTAKE_ENABLED=0` 时两个页面按住入口并写明原因。冒烟 `PASS 1301`（VPS 1313）。
## 八、维护这份文档

它只在两种时候更新：**交付路线新增一个阶段之后**、**又踩到一个环境坑之后**。
改的时候保持第一节的「先读什么」和第三节的「开工清单」可用——那两节是这份文档的
全部价值；其余部分宁可删掉，也不要写一段没人验证过的推测。

## 九、M1 公网入口验收（2026-10-25）

一句话：https://panel.example.com → Cloudflare Tunnel → 127.0.0.1:8010；Access 登录过的人才能进；进站后的写操作在账本里记的是 Access 邮箱。

事实清单（都可复核）：

- 域名 example.com，NS 已改到 CF（diva/simon.ns.cloudflare.com）；站点 panel.example.com。
- Team domain：example-team.cloudflareaccess.com；tunnel 名 wat，id f72e0a31-179a-4a2f-aa82-d30227318422。
- cloudflared 2026.10.3，systemd active (running)，ingress 在 /etc/cloudflared/config.yml（service: http://127.0.0.1:8010）。
- .env 里的 CF_ACCESS_TEAM_DOMAIN / CF_ACCESS_AUD / SECRET_KEY / WEB_USER / WEB_ACTOR / WEB_PASSWORD 只在服务器上，没进仓库。

验收（对着 docs/checklist-m1.md F1–F6 走）：

| 项 | 结果 / 证据 |
| --- | --- |
| F1 未登录被 Access 拦 | 无痕窗口打开域名 → 跳 <team>.cloudflareaccess.com 登录页 |
| F2 登录后进站 | 登录后回到面板，**没有再弹应用自己的 /login**（Access 头优先于口令门） |
| F3 身份进账本 | decisions #44：kind=resume、actor=owner@example.com、
eason=恢复 task 5 |
| F4 源站不对公网开放 | 本机 Test-NetConnection 121.196.169.10:8010 = False（超时） |
| F5 只认签名头 | 本地真 RSA 验签冒烟：坏 aud / 过期 / 伪造 / 缺 JWT 全部拒（	ests/test_smoke.py 第 22 节） |
| F6 Access 日志 | 留给用户在 Zero Trust → Logs → Access 里自查 |

踩到的三个坑（修法都已落地）：

1. **Access 认的是「登录时输入的邮箱」**，不是 CF 控制台账号邮箱。用 GitHub 登录 CF 的人，Sign in with Cloudflare 返回的是 CF 账号邮箱（owner@example.com），策略只放 outlook 地址就会 That account does not have access.——策略里两个邮箱都放，或改用 One-time PIN。
2. **cryptography 缺依赖**：CF_ACCESS_AUD 填了后验签报 ModuleNotFoundError，被同一层 except 吞掉，表现是「Access 登录成功又弹回 /login」。已补依赖并加真 RSA 冒烟（dc13005）。
3. **文档自坑**：F3 的验收 SQL 写的 decisions.note 不存在，实际列名是 
eason；已在清单里改掉。

成本后遗症：验收时把一条脏任务（#5）恢复并跑到了 deliver，花掉 $0.0500；已急停（cancels #2 生效中，任务 cancelled）。

未做：F6 的日志自查、真实 SSH/公网延迟实测。

## 十、QQ bot 端到端验收（M3，2026-10-25）

一句话：QQ 发 `/status` → NapCat → `POST /api/bot/onebot`（HMAC-SHA1 验签）→ 应用查账本 → NapCat → QQ 收到回复。

事实清单（都可复核）：

- NapCat 容器 `mlikiowa/napcat-docker:latest`（2.16.0，镜像 2.16 GB），profile `bot` 启动；WebUI 6099 只绑回环。
- OneBot v11 配置在容器内 `/app/napcat/config/onebot11_100000001.json`：`httpServers`(3000, token=`NAPCAT_TOKEN`) ＋
  `httpClients`(上报 `http://app:8010/api/bot/onebot`, secret=`BOT_TOKEN`)。
- **上报头是 `X-Signature: sha1=<hex>`，不是 `Authorization: Bearer`**（早期文档按 Bearer 写，实测全空）。
  `app/auth.signature_ok` 与 `main.py` 的 `bot_token_ok(...) or signed` 两路都认，所以 NapCat 自带签名就能过。
- `.env` 里 `BOT_ALLOWED_QQ=100000000`、`BOT_ALLOWED_GROUPS=1096147442`（原为空串，`allowed()` 拒了全部）；
  `BOT_ACTOR=wang.qian`，写操作进 decisions 时用它。
- 回复发送用同一 NapCat HTTP 服务；NapCat 用「HTTP 200 + retcode」报错，所以 `send()` 校验 `retcode`，
  不能只看状态码。

踩到的三个坑（都已修）：

1. **NapCat 的签名是 `X-Signature`**，且带 `<token>` 前缀被拒；两路校验都收才稳。
2. **白名单是空串时，任何人都发不进来**（看着像「bot 不回消息」，实际是 `allowed()` 直接 False）。
3. **在 async 处理器里跑同步 urllib 会自己等自己**：`bot_onebot.answer()` 回打自己的 8010，
   把 uvicorn 的事件循环堵死，日志 `TimeoutError: timed out`。改成 `asyncio.to_thread`。
   同时 `bot_onebot.send()` 补 retcode 校验，避免「NapCat 拒发但 HTTP 200」被当成功。

限制：NapCat 重启 → 登录态失效 → 重新扫码；扫码链接 2–3 分钟过期。

## 十一、Kaggle 真数据真提交（D16，2026-10-25）

一句话：用真实 Kaggle 数据（Titanic）把六阶段跑到 `done`，且提交文件由门禁生成并真提交成功。

事实清单：

- 数据：`data/train.csv`（891 行，目标列 `Survived`）/ `data/test.csv`（418 行），放在 `workspaces/task-76/data/`。
- **新增两条门禁**（`config/gates.yaml`）：`Q11` 生成提交物（沙箱里跑 `src/train.py`，落 `reports/submission.csv`）、
  `Q12` 校验形状（两列、0/1 标签、至少一行）。`templates/kaggle.yaml` 的 `submit` 阶段改成
  `gates: [Q11, Q12, no-lb-read, Q8]`，`workspace.ro` 加 `data`。
- 任务 #76：六阶段 `done`，`$0.0774`；提交阶段门禁记录 `Q11 exit=0 wrote 418 rows`、
  `Q12 exit=0 submission ok 418 rows`、`no-lb-read exit=0`、`Q8 pass`、`Q9 pass`。
- **真提交**：`reports/submission.csv` 上传 Kaggle `titanic`，ref `57633702`，public **0.77511**；
  对照人工补跑的 #73 产物 ref `57632440`，public 0.76794。
- 为什么原来会失败（任务 #73）：提交阶段没有任何门禁运行 `src/train.py`，`submission.csv` 不存在，
  模型如实写「未验证」→ `Q9` 把它当隐瞒判失败。**诚实被扣分，根因是没有可核实的对象。**

踩到的两个坑（都已修）：

1. **Q11 的假设路径错了**：在门禁沙箱里模型把 CSV 写进 `reports/`（不是 `/work/submission.csv`），
   第一版 `shutil.copyfile('submission.csv', ...)` 直接 `FileNotFoundError`。改为「根目录有就拷，
   否则要求 `reports/submission.csv` 已存在」，两种写法都收。
2. **模型自写的测试 fixture 缺列**：任务 #74 在 `experiment` 循环 8 轮，`Q4` 一直 `KeyError: 'Pclass'`——
   `tests/_tiny_frame()` 只造了 Sex/SibSp/Parch，`add_features` 却要用 Pclass。解法不是改代码，
   是把**真实列名写进任务简报**（PassengerId, Survived, Pclass, Name, Sex, Age, SibSp, Parch, Ticket, Fare, Cabin, Embarked），
   并在简报里要求 fixture 含所有用到的列；任务 #75 之后 `experiment` 在一轮预算内通过。
未验证：自动提交的真上传（E2 只把路径、配额、留痕做进了产品；SUBMIT_CMD 与平台凭据要在部署里单独配，本机没验过）、
多竞赛切换（Q12 的形状断言是二分类提交的通用形，回归/多分类要另写）。

## 十二、待做与代做（截至 D16，2026-10-25）

这一节是「已知没做、别以为做了」的清单。每条都写清楚卡在哪、下一步从哪下手。

### Kaggle 模板（本轮到 #76 为止，不再往下加功能）

- **自动提交没接**：`Q11` 之后没有任何一步调用 Kaggle API；现在仍要人工
  `kaggle competitions submit`。要接的话：本地 OAuth 的 `credentials.json` 里 access token 只有 24 小时
  （刷新需 `kaggle auth login`），上系统前得先定「token 放哪、过期怎么办、配额用完怎么拒」。
- **`Q12` 只覆盖二分类提交**：断言是「两列、标签 0/1、至少一行」。回归（单列浮点）、多分类要在门禁里分支。
- **模型自写测试的 fixture 仍然容易缺列**：这次靠任务简报里写死真实列名解决，没有机制保证。
- **真提交分数只到 0.77511**（任务 #76 / ref `57633702`）；特征工程与模型选择没做，属于「模板能跑通」而非「成绩」。

### Bot（下一步开发面，**已移交给 `docs/bot-backlog.md`**）

- **重启免扫码：已解决（2026-10-25）**。病根不是登录态没持久化，是**没人告诉 QQ 用哪个号登录**：
  镜像入口是 `bash entrypoint.sh`，它不把容器命令行参数转给 QQ，只读环境变量
  `ACCOUNT`（末尾 `gosu napcat /opt/QQ/qq --no-sandbox -q $ACCOUNT`）。所以早先写的
  `command: ["-q", "<uin>"]` 是摆设，日志那句「没有 -q 指令指定快速登录」就是它。
  现在 compose 传 `ACCOUNT: ${NAPCAT_ACCOUNT:-}`、`.env` 写 `NAPCAT_ACCOUNT=100000001`，
  登录态留在 `napcat-qq` 卷（`/app/.config/QQ/nt_qq_*`）里。实测：扫码登录后**等约 4 分钟**
  再 `docker compose restart napcat`，日志是 `正在快速登录 100000001` 且
  `/get_login_info` 返回 `retcode 0 / uin 100000001 / nickname 妲霏雨`；连续重启两次都过。
  **留下的坑**：扫码后 1 分钟内就重启会被 QQ 要求「手Q验证」（`快速登录错误： 登录需要手Q验证。`），
  然后退回二维码；等几分钟让它落盘就没事。**这个「免扫码」只对容器重启成立**：2026-10-26 07:48
  宿主整机重启（IP 未变、`uptime` 0 分钟）后快速登录报
  `快速登录错误： 你的用户身份已失效，为保证账号安全，请你重新登录。`，又退回二维码 ——
  隔夜的 token 会失效，仍要扫一次。**密码兜底实测过了：它过不了自动，要人工接短信码**（2026-10-27）。
  `.env` 里填 `NAPCAT_QUICK_PASSWORD_MD5`（小号密码的 MD5，32 位十六进制，明文不进仓库）后，
  快速登录失败时 NapCat 确实会走 `正在尝试密码回退登录` → `正在密码登录`，然后报
  `密码回退需要验证码，请在 WebUi 中继续完成验证：https://ti.qq.com/safe/tools/captcha/sms-verify-login?…&uin=100000001`
  —— 得靠 SSH 隧道开 WebUI（`ssh -L 6099:127.0.0.1:6099`）人工过验证码。既然同样需要人，
  **它买不来「无人值守」**，所以 `.env` 里这一行现在是**注掉**的（`#NAPCAT_QUICK_PASSWORD_MD5=…`），
  登录就走扫码这条路。哪天想恢复，取消注释再 `docker compose up -d --force-recreate napcat`。
  代价仍写在明处：MD5 也是密码，`.env` 别外传。
  **扫码后头几秒的消息会静默丢掉**（2026-10-27 实测）：扫完码那一刻 OneBot 适配器才开始初始化，
  同一秒收到的消息只有 NapCat 侧 `接收 <- 私聊 … hello` 这一行，**不会补报**给 app。
  等日志出现 `[AdapterManager] OneBot11 适配器初始化完成` + `HTTP上报服务: … 已启动` 再发。
  排查时先分三段看：`接收 <-`（NapCat 收到没）→ `POST /api/bot/onebot`（上报到没）→
  `发送 ->`（回出去没）；只看一段会把「时序」误判成「通道坏了」。
- **只支持文本：已处理（M3.7）**。`parse_event` 现在给事件带一个 `media` 标记
  （`_has_media()`：除 `text`/`at`/`reply` 之外的段都算），只用它决定「要不要回一句」，
  **不解析内容、不下载**。文字为空又带媒体的消息回 `MEDIA_HINT`；私聊走聊天那条路的，
  由 `bot_chat.reply()` 在**调模型之前**拦下（以前会拿空字符串调一次模型：白花钱、还答非所问）。
  带图带字的仍当聊天，模型看不到图，靠 `config/bot-persona.md` 里那句兜住。不做 OCR、不做多模态。
- **没有会话记忆**：私聊这条已由聊天模式（下面 M3.6 那条）解决；**群聊仍按单条处理**。
- **写命令防连发：已做（M3.9，commit `f586503`）**。同一个 QQ 对**同一个目标**连发
  `/kill 3`、`/approve 3`、`/resume 3`、`/reject 3`，5 秒内只执行第一次，第二次连 api 都不碰，
  直接回一句「approve 3 刚发过，5 秒内只做一次。真要再来一遍，等一下再发。」。
  病根和面板双击插两根旗子同源：急停两次插两根旗子、恢复两次互相抵消。键是
  `wat:bot:dup:<qq>:<cmd>:<目标>`（读命令永远不拦，换目标也不受影响），窗口 `BOT_DUP_SECONDS`
  （0 可关）。闸坏了（redis 连不上）一律放行——宁可重复执行，也别在急停时把人拦住。
  实测（容器内真发四条上报）：第一次 `任务 #6 当前不在等审批（done）`、第二次被拦、
  `/approve 999999` 照常执行、`/status` 不受影响；冒烟第 23b 节 + `PASS 647 checks`。
- **聊天模式：已做（M3.6，commit `9e5367a`）**。私聊里不带 `/` 的话直接当聊天发给模型，
  `/` 开头（或第一个词正好是中文别名，如「急停 3」）仍是命令——命令集一行没改，只是从
  「默认分支」降成「显式模式」。人格在 `config/bot-persona.md`（bind-mount，改完不用重建）；
  历史在 Redis（`wat:bot:hist:<kind>:<号>`，8 条 / 30 分钟，与命令共用同一份）；两道闸
  `BOT_CHAT_DAILY_USD`（0.5）与 `BOT_CHAT_RATE_SECONDS`（5，**只拦群聊**：白名单私聊不限速，
  因为私聊在 `allowed()` 那步就只放行 `BOT_ALLOWED_QQ` 里的人，自己跟自己说话不该被计时）。聊天进后台任务，**不能**在
  NapCat 的上报请求里 await——模型一轮十几秒，它一超时就重发，重发就是聊两遍。实测：上报
  `0.02s` 回 `{"mode":"chat"}`、Redis 落两条、第二轮记得第一轮、花费记 `0.00008205`、
  限速第二次即拦、`/reset` 后 `4 条 → 0 条`。**真机闭环已验证**（2026-10-26，用户在小号私聊
  发了一句不带 `/` 的话，QQ 里收到回话）：上报 → 白名单 → 分流 → 后台任务 → 模型 → `send()`
  整条链路都通。**群里仍只回命令、要 @**：群聊高频回话是拿小号换封号。上面「没有会话记忆」
  那条现在只对**群**成立。
- **告警推 QQ：已做（M3.5，commit `f12298a`）**。`notify.CHANNELS` 加了第三个渠道 `qq`，
  复用 `bot_onebot.send()` 私聊白名单里的**第一个**号；能投递的条件是 `BOT_ALLOWED_QQ` ＋
  `NAPCAT_API_URL` 都非空，缺哪项 MON6 卡片上写哪项。实测一条真告警：
  `qq sent / note="NapCat retcode 0"`（`alerts` id 3、id 4 两次），第 ④ 页 MON6 显示
  「渠道：web / telegram / qq（没配 Telegram…）」。NapCat 掉登录态时那一行记 `failed`
  并带原始异常（例如 `URLError: <urlopen error [Errno 111] Connection refused>`），
  不会悄悄少一行。**只推私聊、只推一个人**：告警是叫人，不是广播。
- **`/cost` `/logs` `/backup` 三个读命令：已做（M3.10，commit `fe90211`）**。都只是转调现成接口：
  `/api/monitor`（费用与日上限）、`/api/task/{id}`（尾 6 条事件 + 失败门禁 + 出错调用，最多 12 行）、
  新加的 `/api/backup`。备份在**宿主** `/root/backups`，容器看不到，所以 compose 把
  `${BACKUP_HOST_DIR:-/root/backups}` 只读挂到 `/srv/backups`——不挂的话 bot 只能说「看不到」，
  而「看不到」正是备份悄悄没跑时唯一的表现（这台机上最近一份停在 10-25 21:04：机器夜里是关的，
  03:15 的 cron 落在关机窗口，不是 cron 坏了）。**时间显示**：容器与 PostgreSQL 都是 UTC，
  宿主是 CST，`/logs` 因此在标题里明说「下面的时间是 UTC」；`/backup` 反过来只留文件名
  （文件名里已经是宿主本地时间），不再叠一个容器算的 UTC 上去。
- **按群分权：已做（M3.10，commit `fe90211`）**。`BOT_OPERATOR_GROUPS` 留空 = 白名单群都能动手
  （沿用老行为；留空变成「谁都不能写」的话，升级后群里喊急停毫无反应，那种沉默像 bot 挂了）；
  填了则只有这些群能发写命令，其余群回「这个群只能看，不能批也不能停」。写命令清单只有一份：
  `bot_onebot.WRITE_COMMANDS`，`bot_chat.WRITE_CMDS` 引用它。只读群的事件**不烧**去重键
  （`write_guard()` 先看 `readonly`），否则第一句回的是「刚发过」而不是「你不能动手」。
- **聊天是唯一入口，命令藏在两级口令后面：已做（M3.11，commit `98c3f06`）**。在这之前私聊被切成
  两条互斥的路（`/` 开头走命令、其余走聊天），于是命令没有记忆、拿不到人格，而聊天里说
  「帮我停了 3」它只会礼貌地说做不到。现在的分流在 `bot_chat.route(ev) -> (action, says)`：
  `chat` / `command` / `reply` 三种，`main.py` 只按它决定要不要 `_spawn`。
  - **二级口令**（能发命令）在 `config/bot-triggers.json`（默认 `["执行"]`），解锁 30 分钟
    （`BOT_UNLOCK_MINUTES`）；也可以当场写「执行 /status」。改词两种都行：私聊里
    「口令列表 / 口令加 <词> / 口令删 <词>」（要先解一级），或者直接编辑那个文件（bind-mount，
    改完立刻生效）。**不写死在代码里、也不放 Redis**——compose 的 redis 带 `--save ""`，重启就没了。
  - **一级口令**是 `.env` 的 `BOT_ADMIN_PASSPHRASE`，解锁后能改二级口令。不进源码的理由：
    这个仓库推两个远端，进源码等于进 Git 历史；而改 `.env` 与改一行源码在运维上是同一件事。
  - `/reset` `/help` 永远不用解锁（这两条是「关于聊天自己」的）。锁定状态在 Redis
    `wat:bot:gate:<chat>`，机器重启回到锁着——保守方向。命令结果进聊天记忆
    （`remember_command`），口令本身不进历史（历史会被拼进 prompt 发给模型）。
  - **真机验收（2026-10-26）**：锁着发 `/status` → 「这条是命令，得先解锁…」；发「执行」→
    「口令正确…」且 `gate='cmd'`；`/status` 走命令；发一级口令 → `gate='admin'`；
    「口令加 开工」/「口令删 开工」改了文件；「执行 /cost」当场生效。
  - **踩到一个只在真机出现的权限坑**：`config/bot-triggers.json` 是宿主 root 建的 0644，
    容器里跑的是 uid 10001，`write_text` 直接 `PermissionError: [Errno 13] Permission denied`。
    修法是两件：`set_triggers()` 改成「写同目录临时文件再 `os.replace`」（只需要目录可写），
    宿主上 `chmod 777 config` 一次（**目录权限不进 Git**，所以 git merge 不会把它重置回去；
    文件权限会被 checkout 重置，那条路修不了）。
- **妲霏雨 的脑子搬到 DSH：已跑通（M3.12，commit `8a89804` / `6fc99fc`）**。私聊聊天不再走
  app 内那个单轮 `agent.ask`，而是转给一个 node sidecar（compose 服务 `brain`，`brain/` 目录）：
  `bot_chat.reply()` → `app/brain.py` → `POST brain:8080/ask` → `spawn dsh --profile headless --json`
  → 解析 `final.text`。记忆在仓库里（`brain/AGENTS.md` 人格与纪律、`memory/state.md`、
  `memory/facts.md`、`memory/people/<qq>.md`；`memory/journal/` 是机器写的流水、**不入库**）。
  会话在 DSH 自己的卷里（`brain-home`，`bot-sessions.json` 记 chat→sessionId），所以多轮上下文
  与记忆文件是两回事：删卷只丢上下文，记忆还在。
  - 实测（2026-10-26 真机）：`/ask` 冷启动 5.4s、热 1.8–4.0s；问「我叫什么、我们上次在忙什么」
    答出「王谦。上次在把 bot 的脑子搬进独立进程…」（读的是记忆文件，不是会话）；
    `reply()` 整条链回的话是人格里的朋友语气；条数闸 `BOT_BRAIN_DAILY_MSGS`（200）200→199；
    `brain` 容器 RSS 只有 **14 MB**、`/home/omo/.dsh` 156 KB。
  - 灰度：`BOT_BRAIN_URL` 留空 = 老路。**大脑挂了 `reply()` 会记一条 warning 再退回老路**，
    聊天不会整个消失。
  - **key 是分开的（2026-10-29 起）**：brain 用 `.env` 的 `BRAIN_DEEPSEEK_API_KEY`（第 45 行），
    litellm 那条用 `config/providers.env` 的 `DEEPSEEK_API_KEY`。换脑子的 key 只影响
    聊天/看图/语音润色/主动说话，**不动流水线**；改完要
    `docker compose --profile bot up -d brain`（key 是环境变量，不是 bind-mount，改 `.env` 不会热生效），
    验证方式是容器里 `echo ${#DEEPSEEK_API_KEY}` + 通过 app 的 `brain.ask("…")` 真问一句
    （brain 镜像里**没有 curl**，别在那边 curl 自己）。
  - 三个只在真机出现的坑：①`headless` 是 DSH **自带**的 profile，不能 `--from-default-profile headless`
    （报 `profile "headless" is shipped and cannot be a custom profile target`），直接 `dsh headless` 就行；
    ②`brain-home` 卷首次创建是 root 属主 → `EACCES: mkdir '/home/omo/.dsh/profiles/headless'`，
    镜像里先 `mkdir -p /home/omo/.dsh && chown -R 10001:10001 /home/omo` 再建卷（已有卷要
    `docker run --rm -v work-as-team_brain-home:/h alpine:3.20 chown -R 10001:10001 /h`）；
    ③bind-mount 进 `.dsh`/`brain/` 的文件是宿主 root 的 644 → 容器里 uid 10001 写不动，
    部署后要 `chown -R 10001:10001 brain`（**目录权限不进 Git，文件属主也不进**，每次 checkout 都会回退）。
  - 构建注意：这台 VPS 拉 `registry-1.docker.io` 是 000（国内），要先用镜像源
    `docker pull docker.m.daocloud.io/library/node:22-bookworm-slim` 再 `docker tag` 成本地名；
    npm 走 `--build-arg NPM_REGISTRY=https://registry.npmmirror.com`。apt 只在装 `python3`
    那一层用（MCP server 要它），并且**必须给镜像源**：
    `--build-arg APT_MIRROR=mirrors.cloud.aliyuncs.com`（阿里云 ECS 内网镜像，走内网不花钱）。
    不给的话一次 `apt-get update` 实测卡过 13 分钟；默认留空＝官方源。
  - 记忆不是只读的：让它「记住一件事」它会真写文件——实测一句「我喝咖啡只喝冰美式，不加糖」
    之后 `brain/memory/people/100000000.md` 多出 `- 喝的（2026-10-27）：咖啡只喝冰美式，不加糖。`。
    所以「记得住」靠两层：DSH 会话（多轮上下文、删卷就没）＋ 记忆文件（跨会话、进 git）。
  - 每天 04:00 归纳：`brain/server.mjs` 的 `POST /digest`（`b82cc14`）让大脑读 journal 全部、
    只把以后用得上的搬进 `facts/people/state`（自带 `DIGEST ok` 收尾），宿主 cron
    `/etc/cron.d/wat-brain-digest` 一条 `curl -sSf -m 900 -X POST http://127.0.0.1:8088/digest`
    （**`f` 不能省**：`/digest` 内部超时回 502，不带 `-f` 时 curl 退出码仍是 0，`&& touch stamp`
    会把失败记成成功，再被 `-mmin -1200` 静默压掉 20 小时，见 `ops.md` 第 24 条）。
    实测一次 55.6s、cacheRead 222k；2026-10-31 复量一次 2 分 14 秒、input 45k / output 24.6k。
    产出的记忆质量可用（把寒暄、猜菜名、单次自检都过滤掉了）。
    **改了 `server.mjs` 要 `docker compose --profile bot restart brain`**——`up -d` 不会重载
    bind-mount 里的新代码（`/health` 的 `uptime_s` 不归零就是还在跑老的）。
  - 主动说话：`app/proactive.py`（`e13357b`）。只有一类触发——**任务落地**（`done`/`failed`，
    水位之后的新任务），搭监控线程那趟车每轮 `tick()` 一次；第一次运行只记水位、不补发历史。
    告警不做（`notify` 已经推过一次，重复就是一条消息响两次）；定时问候和「追问」都不做
    （没有承诺账本，主动想起来就是编）。三道闸：`BOT_PROACTIVE_DAILY=10`、北京时间 22:00–08:00
    不说、`/mute` 一直闭嘴直到 `/unmute`（这两个算写命令：只读群开不了口，也走 5 秒去重）。
    润色走大脑，大脑挂了退回一句陈述事实的话，大脑回「。」就真不说。实测：把水位退一格后
    `tick()` 发出「哎，39 号那个 Kaggle 真提交冒烟跑完了，才花五分钱，跟你说一声。」
  - 记忆回传已脚本化（`ae7f110`，`scripts/pull-brain-memory.sh`）：`pull` 抓一份快照到
    `_audit/memory/<YYYYmmdd-HHMM>/`（`_audit/` 已 gitignore）、`--list` 列快照、`--restore [目录]`
    推回 VPS 并 `chown -R 10001:10001 brain/{memory,persona}` + 重启 brain。
    **为什么值得有脚本**：`memory/` 与 `persona/` 里的运行时记忆不入库，插件读不到就**静默**当
    「第一次见」（好感、人物档案、`last_seen` 全丢）。2026-10-30 真出过一次——并行会话用
    `git rm` 想让它们不入库，结果删除进了提交历史，VPS 一 merge 就把工作树里的文件删了。
    所以现在两道保险：`/health` 的 `memory` 组件（缺文件 = degraded，detail 里给恢复命令）与这个脚本。
- **人格改名 妲霏雨 ＋ 只读 MCP 工具（M3.12 第五步，commit `127124c`）**。人格名从 omo 改成
  **妲霏雨**（`brain/AGENTS.md` 的标题、`config/bot-persona.md`、`bot_chat.FALLBACK`、文档与冒烟断言；
  `/home/omo` 路径、容器用户 `omo`、小号 QQ 的昵称、`memory/journal/` 历史流水都不动——后两个是事实和日志）。
  - 工具面：`brain/mcp-wat.py`（纯标准库、stdio 一行一条 JSON-RPC）把 app 的只读接口翻成
    **五个工具**：`health`/`status`/`tasks`/`task`/`schedules`，公开名 `mcp__wat__*`。
    鉴权用 `WAT_BOT_TOKEN`（容器里由 compose 传 `BOT_TOKEN`），token 不进模型上下文。
    **一个能动手的都没有**——模型喊「帮我停掉」时它手里没有那种工具，这是设计不是遗漏。
  - 接线在 **patch 层**：`headless` 是 shipped profile、不能当 `--from-default-profile` 的目标，
    所以 `brain/mcp.patch.yml` 用 `- insert:` 往 `@deepseek-ai/dsh-mcp-client` 追一行，
    `brain/entrypoint.sh` 每次启动复制到 `$DSH_HOME/profiles/headless/cordis.patch.yml`。
    **改了 patch 或 `mcp-wat.py` 只要 `docker compose --profile bot restart brain`**。
  - 镜像补了 `python3`（`node:22-bookworm-slim` 里没有），所以 Dockerfile 现在有一层 apt，
    见上面「构建注意」的 `APT_MIRROR`。实测容器里 `Python 3.11.2`、`token_len=64`。
  - 真机验收：问「你手上现在有哪些工具」→ 答 `health, status, tasks, task, schedules, read, write, edit, glob, grep, bash`；
    问「60 号任务的标题和状态，59 号的状态」→ 「60 号那个『D17 Title 路线 CV 验证』已经取消了，
    59 号同名的还卡在人工审批 HG1」（与 `/api/tasks`、`/api/task/<id>` 逐条对得上）。
- **`NAPCAT_API_URL`/`BOT_TOKEN` 写在 `.env`，轮换走脚本**：`scripts/rotate-token.sh`
  （`45ea3ff`，2026-10-26 真跑过，全过程见 `docs/runbook-token-rotation.md`）。做不到零重启：
  两个值都在 NapCat 的 `onebot11_100000001.json` 里、它只在启动时读，`.env` 也是进程启动时读。
  重启 NapCat 可能又要扫码，所以轮换要挑有人看着的时候做。
- **WebUI 6099 只绑回环**，要管理只能 SSH 打隧道；这是有意的，别为了省事把它开公网。

### 流水线阶段内工具：A 步已上线（2026-10-27）

`docs/target-agentification.md` 的 A 步：阶段内部从「一次调用」变成「最多 N 轮的循环」，
但门禁仍在外面。这一版只开了**只读**那一半。

- `app/tools.py`（新，`d59ccf6`）：`read_file` / `list_files` / `grep` 三条，一条工具一条记录
  （与 `registry.py` 同一条纪律：加工具＝加一行，不在阶段代码里长 if）。
  三条安全边界：①相对路径 + `resolve()` 后复查前缀（只查形状的话，一个指向外面的符号链接就绕过）；
  ②输出截断到 `TOOL_OUTPUT_LIMIT`（默认 8000），头 2/3 ＋ 尾，中间明说省了多少——只留头部会让模型
  以为文件到那里就结束了；③含 NUL 的二进制不读（别把半张图片喂进上下文）。
- `app/agent.py`：新增与 `run_stage` **并列**的 `run_stage_agent(...)`，不是给 `run_stage` 加参数。
  理由：`run_stage` 是这条路的对照组，回滚应该是「把模板里的 `tools` 清空」，而不是在一个函数里改 if。
  抽出 `_post`（唯一 HTTP 出口）/`_record_call`/`_finish` 让两条路共用记账与「空内容/被砍断算失败」的判断。
  三条纪律：验证不进来（`status` 只表示有没有交出东西）、每轮前 `before_round()` 查一次急停、
  工具错误原样回模型（`tools.execute` 把异常变成文本，不抛）。轮次用完追加一句「不要再要工具」
  强制收尾——否则模型会在「我还想再看一个文件」里把预算烧完，然后什么都不交。
- `app/templates.py` + `templates/default.yaml`：阶段可声明 `tools:`（白名单键，未注册的名字加载期就拒；
  静默跳过会让「我给了它 grep」变成「它其实只有两个工具」）。**只给 `dev` 阶段开**——灰度要能一眼看出开在哪。
  写盘不走工具：```file: 块已经能落盘，而且落盘要过 rw 矩阵（工具绕过去就是漏洞）。
- `app/worker.py`：`stage.get("tools") and agent.tool_rounds() > 0` 时走循环，工具调用记 `stage.tool`
  事件（模型「自己读过代码」和「凭空写的」在产物上长得一样，事后只能靠这条账分辨）。
  `MAX_TOOL_ROUNDS` 默认 6，`0` = 回到单轮。
- 实测（真网关，不是 mock）：`status: pass`、工具 3 次（`list_files` → `read_file` ×2）、模型 3 轮、
  `cost_usd 0.00122836`、产出 `probe.md` 2333 字符、备注写「轮次用完后收尾」。
- 冒烟加一节 `ok  tools`（越界/绝对路径、二进制、截断标记、模板白名单、轮次上限的环境语义、
  假 `_post` 走「要一眼 → 交付」、急停一次都没花、轮次用完收尾）；容器内 `PASS 787 checks`。
- 还没做：①§6 的判据（拿 3 个历史任务比门禁失败轮次／每任务 $／人工介入次数）没测；
  ②T1 沙箱写与 T2 `run_cmd`（受 `policies.RULES` 与 `can_approve`）没开；
  ③**构建缓存坑**：`docker compose build app` 打印 `Built`、容器 `healthy`，里面却可能还是老代码
  （`COPY app ./app` 那层全 `CACHED`，镜像 ID 却是新的）。装新模块必须
  `docker compose build --no-cache app`，装完用 `python -c "import app.xxx"` 验一句。
- **现状：已关闭（2026-10-27）**。用户把范围划清了——「只负责 bot，流水线不要动」，所以
  VPS `.env` 第 50 行写了 `MAX_TOOL_ROUNDS=0`，`agent.tool_rounds()` 返回 0，
  `worker.py` 走 `else` 分支＝**与 A 步之前一字不差**。模板里 `dev` 那三条 `tools:` 还在，
  但循环关着就等于不执行。要重新开只是把这一行改成 6（不必改代码），所以没有做任何 revert。
  **流水线这部分（`app/worker.py` / `app/agent.py` / `app/templates.py` / `templates/` / `app/tools.py`）
  从今天起归面板那条线，bot 这条线不再碰。**

### 收文件：docx/xlsx/pptx/pdf 都能读（M3.19，2026-10-28）

- 链路跟送图同一条，只是多一个「抽正文」：`bot_onebot.parse_event()` 留 `files`
  （`file`/`file_id`/`size`/`url`）→ `bot_media.prepare()` 里先问 NapCat 要下载地址
  （私聊 `get_private_file_url`、群 `get_group_file_url`，要 `Bearer NAPCAT_TOKEN`）
  → 存原件到 `POST /file`（`brain/server.mjs` 只查扩展名白名单 + 8MB，不猜内容）
  → `app/file_text.extract()` 抽正文 → 正文再存一份 `<原名>.txt` → 两句路径拼进消息。
- **Office 三件套一个库都没装**：docx/xlsx/pptx 就是 zip+XML，`zipfile` + 正则足够
  （`word/document.xml`、`xl/sharedStrings.xml` + `xl/worksheets/*.xml`、`ppt/slides/slideN.xml`）。
  省掉三个依赖，也省掉「库版本和文档版本对不上」。
- **PDF 用 `pypdf`**（`requirements.txt`，纯 python 0.39MB，走已有 `PIP_INDEX_URL`）。
  没走 `pdftotext`：app 镜像没有 brain 那套 `APT_MIRROR` 开关，为 0.7MB 二进制加一层 apt
  会让构建在慢链路上又回到「等十几分钟」。代价：排版特别花的 PDF 抽得不如 poppler，真遇到再换。
- 边界写在 `brain/AGENTS.md`：Excel 只拿到**公式文本**（不是算好的值）、PPT 只有文字没有版式、
  扫描件 PDF 抽不出字要说「没抽出来」而不是装读过、超过 8MB 直接回「太大」。
- 纯文本类（txt/md/csv/json/log/yaml/sql/py）不另存 `.txt`——真机撞到过一次 `备注.txt.txt`。
- 真机验收（2026-10-28 21:56，五个样例文件走真 `/api/bot/onebot`）：周报.docx / 备注.txt /
  指标.xlsx / 讲稿.pptx / 说明.pdf 五个都 `mode: chat`，inbox 里原件与 `.txt` 各一份，
  journal 五轮回答都对得上内容——「看完了，三行。下周那条『抽不出来就直说』，我记着。」
  「一个表，通过率 0.96，就这一行数据。」「两页：第一页『收文件通道』…版式我看不到。」
  「一页，两行：WAT file channel test，Second line: 12345。」
- 冒烟新增「收文件」一节（真库、假下载、假落盘）：`PASS 923 checks`；提交 `ce4b34a`。

### 送图：QQ 的图真能看见了（M3.13，2026-10-28）

- 链路：`app/main.py` 私聊分支在 `bot_chat.route()` **之前**调 `bot_media.prepare(ev)`
  →（urllib 下载）→ `POST {BOT_BRAIN_URL}/image`（base64）→ `brain/server.mjs` 校验扩展名/大小/
  文件头 magic → 落到 `brain/inbox/<时间戳>-<随机>.<ext>` → 路径拼回消息文本
  → 模型自己 `read_image`。
- 为什么让 app 去取图、而不是让模型自己下：模型在 `brain` 容器里，**碰不到 QQ 的 CDN**
  （它的出网只有模型 API）；而 `brain/inbox` 是 bind-mount，`app` 又没挂 `./brain`
  （所以不能直接写文件，才走内网 HTTP）。
- 三条边界：①只收 png/jpg/webp/gif（扩展名 + 文件头两道）；②单张 8MB 上限；
  ③**只处理私聊**——群里高频回「图片来了」是拿小号换封号，群里的图照旧只回一句提示。
- 取图失败不拦消息：`prepare()` 把失败写成「（有图没取到：第 N 张：…）」塞进文本，
  模型照常回话，用户重发就是了（拦截会让「图挂了」表现成「bot 不理我」）。
- `MEDIA_HINT` 改成「我只会看文字和图片」；`bot_chat.reply()` / `bot_onebot.answer()`
  的空文本分支**没动**——私聊的图走不到那里（prepare 已经把路径拼成文本），
  动了它们群里的纯图会回 HELP。
- 真机验收（2026-10-28 13:29，真 QQ 图 74878 字节）：`brain/inbox/20261028052900-66665354.jpeg` 落盘，
  journal 两轮 —— 「（收到图片，存在 /brain/inbox/…jpeg，要看就用 read_image）｜
  妲霏雨：余额喊放开，我喊别松手。」，紧接着用户问「看的到吗」→「看得到，一只白熊死死拽着余额不让它跑。」
  探针版（纯红 PNG）也有一条：答「红的，一整张都是。」
- **附件那条路走不通**（2026-10-28 实测）：`dsh-attachment` 的入口是「客户端 UI 里挂图」或
  「声明了 attachment 输入的命令」，而 `dsh --profile headless --help` 只有 `--json`/`--session-id`，
  启动器也只有 `--profile`/`--from-profile`/`--patch`/`--dump-config`。所以 `read_image` 是唯一通路。
- 冒烟 `PASS 815 checks`；提交 `909660e`（主体）+ `a4e20dc`（三处判据修回窄语义）。

### 能力两件：OCR 与放大看小字（M3.14，2026-10-28）

按「先列再安装」定的清单，这一轮只装两样（记忆与人格留给专门的插件，见
[`target-bot-companion.md`](target-bot-companion.md)）：

- **`tesseract` 进镜像**（`tesseract-ocr` + `tesseract-ocr-chi-sim`，走已有 `APT_MIRROR`）：
  实测 `tesseract 5.3.0 / leptonica-1.82.0`，`--list-langs` 有 `chi_sim eng osd`。
  **不装 OCR 插件**（`dsh-rapid-ocr-ui` 是双面插件，peerDeps 挂一串 `dsh-client-*`，headless 起不来）：
  模型用已有的 `bash` 直接调 `tesseract <图> stdout -l chi_sim+eng` 就够了 —— 零插件、可预测。
- **`crop-zoom` 插件**（`crop_zoom`：裁一块 + 整数倍放大，专治截图里 11px 的中文）：
  MIT、纯本地（只依赖 `sharp`）、无网络无模型调用。源码包随仓库带一份
  `brain/vendor/crop-zoom-src.tar.gz`（18KB，取自 `codeload.github.com/07210905/crop-zoom`），
  构建时解开装（这台 VPS 拉 GitHub 不稳，Docker Hub 已经实测 `000`）。
  `brain/mcp.patch.yml` 加一行 `- insert: [{id: crop-zoom, name: dsh-crop-zoom}]`。

**三个只在真机出现的坑**（前两个是同一件事的两半）：

1. **`npm i -g` 装的插件 DSH 找不到**：从 `/brain` 里 `import('dsh-crop-zoom')` 报
   `ERR_MODULE_NOT_FOUND`。DSH 的 loader 只从 **profile 的 `node_modules`** 按名解析
   （作者自己的 `cordis.patch.yml` 里就写着），全局路径不在解析链上。
2. **`npm i --prefix A /path/pkg` 建的是软链不是拷贝**：`A/node_modules/dsh-crop-zoom -> ../../pkg`。
   `cp -a` 会照抄这个相对链接，搬到 profile 里就指向不存在的地方（而且 `-e` 对悬空链是假，
   entrypoint 会一直"补装"却永远不成功）。所以镜像里用 `cp -a` 做**真拷贝**。
3. **真拷贝不带依赖**：`sharp` 装不上等于没装。现在在包自己目录里 `npm install --omit=dev`，
   让 `sharp` 落在 `dsh-crop-zoom/node_modules` 里，跟着一起搬；构建末尾 `require('sharp')` 自检。

- 装法是「两处都写」：镜像预装 `/opt/dsh-plugins/node_modules/<pkg>`，
  `brain/entrypoint.sh` 启动时补进 `$DSH_HOME/profiles/node_modules`
  （卷是空的，重建容器就没了）；profile 里那份如果是悬空软链会先 `rm -rf` 再拷。
- 验收：`dsh --profile headless --json "只输出你手上所有工具的名称"` 里出现了 `crop_zoom`；
  `dsh --dump-config` 里 `- id: crop-zoom / name: dsh-crop-zoom`。
- **OCR 质量还没验**：拿那张白熊图跑 `tesseract … -l chi_sim+eng`（默认 psm 与 `--psm 11`）
  都是 `Empty page!!` —— 那图可能本来就没有可识别文字。要验得拿一张**有字**的截图。
  （2026-10-28 后来补验：见下面 M3.15 的 OCR 结论。）

### 延迟埋点：慢在哪一段（M3.15，2026-10-28）

用户说「发图后她回得比较慢」，先量再优化。埋点是**两行日志**，不引入监控系统：

- `brain/server.mjs` 的 `runDsh()` 记四个点：`spawn`（写进 stdin，~2ms，只说明进程起没起）、
  `boot`（收到第一个 `session` 事件 = DSH 起来了、还没调模型）、`first`（第一个 `text`）、
  `total`；外加 `rounds`（模型轮数）。一行 `[timing] <chat> spawn=… boot=… first=… rounds=…`。
- `app` 侧 `bot_chat` 记「brain 答完」，`bot_media` 记「取图 #N 下载+转存 Xms」。
- **踩到的坑**：`log.info` 一开始什么都不打，因为 root logger 是 WARNING 且没有 handler
  （`setLevel` 也不够）。按本仓库既有写法改成 `logging.getLogger("uvicorn.error")`
  （与 `app/monitor.py`、`app/worker.py` 一致），立刻可见。

**实测（VPS 现场，探针 `.stage/probe_timing.py` 打 `/api/bot/onebot`）**：

| 场景 | spawn | boot | first | total | rounds |
|---|---|---|---|---|---|
| 纯文字① | 1 ms | 1095 ms | 2139 ms | 2206 ms | 1 |
| 纯文字②（同会话） | 1 ms | 1072 ms | 2193 ms | 2263 ms | 1 |
| 带一张图 | 1 ms | 1118 ms | 5079 ms | 5142 ms | 2 |

读数：**每次消息都要花约 1.1 秒起进程**（`boot`），**每一轮模型约 1 秒**；
文字 1 轮、带图 2 轮（先 `read_image` 拿图、再回答），所以「图比字慢一倍」不是图慢，
是**多了一轮**。取图本身在容器内 3 ms（真 QQ 走 CDN 会多几百毫秒），不是瓶颈。
另：`/api/bot/onebot` 的响应只有 2–18 ms —— 聊天是 `_spawn` 后台跑，响应时刻不等于回复时刻，
用响应时间衡量延迟会得出「很快」的错误结论。

**优化候选**（用户指示「先做①，主体完成后再优化」）：①埋点（本文）②入库前把图缩到长边 1280
③流式首块（第一个 `text` 就转发）④进程池化/预热（收益最大、风险也最大）⑤截图类先 OCR
替代一轮看图 ⑥砍 prompt（33 工具 + skill 描述）。

**OCR 补验**（同一轮的第三件事，拿用户发的一张 QQ 群聊截图
`/brain/inbox/20261028060131-121604db.jpg`，143 KB）：
`-l chi_sim+eng` 默认 psm 能把长句连同标点读全（「对，开精英不是关键 ，关键是本来那波你已经赚了费，
还非要拿三费的牌去换场面，等于自己给自己加难度」），但状态栏读成 `14:01 BB OSB:   Ba 9 Tul Tul 35%`、
`a 45条新消息`；`-l chi_sim --psm 6` 多认出「对咯」「下个赛季再削」，顶部整行糊成 `14:01 回因国窟图。`；
`--psm 4` 最差、漏长句。**结论：截图先裁再 OCR；「看懂」用 `read_image`、「逐字复述」用 `tesseract`**——
这条已写进 `brain/AGENTS.md` 的「看图和读字」一节。

### 说话之外：表情、发图、引用（M3.16，2026-10-28）

多模态六格里「发图片与表情」那一格。做法是**给她的文字加三种标记**，app 把它们翻成
OneBot 消息段：

    [[表情:微笑]] ／ [[表情:14]]      QQ 表情（名字走 config/bot-faces.json 那张表）
    [[图片:/brain/inbox/x.png]]      发一张 inbox 里的图
    [[引用]]                          这条回复引用对方刚才那句

为什么用标记而不是让她吐 JSON：她的输出是「要对人说的话」，JSON 一旦被写坏
（少括号、多逗号）整条回复就成乱码；标记写坏了最坏是被当普通文字念出来，人还看得懂。
`app/bot_segments.py` 负责翻译：名字查表、id 范围、图片必须在 `/brain/inbox/` 下、
一条最多 4 段 2 个表情，认不出的丢掉并记数（不静默、也不报错）。

**发图为什么绕一圈**：图在 brain 容器的挂载里，app 看不到；给 app 多挂一个可写目录是
永久权限面。所以 brain 加了 `GET /file?path=`（只放行 inbox，`realpath` 前缀校验），
OneBot 的 `image` 段支持 http 地址，NapCat 自己来取。

**NapCat 侧实测**（`.stage/probe_segments.py`，2026-10-28）：`text`／`face`／`image`(base64)／
`reply`／`poke` 与 `send_forward_msg` 全部 `retcode 0`。app 侧再验一遍
（`.stage/probe_m316.py`）：`文字+表情` → `['text','face']`、`引用+文字` → `['reply','text']`、
`图片` → `['text','image']` 且 url 是 `http://brain:8080/file?path=/brain/inbox/…png`，三条都发到 QQ。
冒烟 `PASS 841 checks`。

**表情表只收「看过长相」的 id**：`config/bot-faces.json` 里是经典那批（微笑 14、呲牙 13、白眼 22…）。
要加新 id 的流程见下一节——**别再用「发一条看长相」那条老办法去试错**，有权威表可查。

### 表情 id 校准（2026-10-30）——一张表、两个 bug

原来那张表里 32 条有 **12 条是错的**，而且错的不是笔误，是**换了编号体系**：经典 QQ 表情的
序号在 `qface` 表里是 **0 起**（惊讶 0、撇嘴 1、发呆 3…），老表按 1 起写，于是从「撇嘴」往后
整段偏位；几个「新式」动作（菜刀、抱拳、猪头、太阳、鼓掌、握手）差得更远。

**权威表在 NapCat 自己身上**（WebUI 的表情面板就用它），不用联网、不用试错：

```bash
docker compose exec -T napcat sh -lc 'cat /app/napcat/static/assets/qface-*.js' \
  | grep -o '{"QSid":"[0-9]*","QDes":"/[^"]*"' | head -40
```

每条 `{"QSid":"<id>","QDes":"/<名字>"}` 里，**`QSid` 就是 face segment 里的 id**（`IQLid`/`AQLid`
是另一套内部编号，别用）。按它重写后：`冷汗 96`、`发呆 3`、`撇嘴 1`、`惊讶 0`、`鼓掌 99`、
`强→赞 76`、`弱→踩 77`、`握手 78`、`抱拳 118`、`菜刀 112`、`猪头 46`、`太阳 74`；顺手补了
17 个新式表情（`捂脸 264`、`吃瓜 271`、`doge 179`、`笑哭 182`、`卖萌 175`、
`点赞 201`、`比心 319`、`嫌弃 323`、`生气 326`、`得意 4`、`闭嘴 7`、`憨笑 28`、`疑问 32`、
`擦汗 97`、`委屈 106`、`快哭了 107`），表从 32 条变 **50 条**（原本 51，核完删掉 `好棒 199`，见下）。

**顺带修掉两个「id 0」的 bug**（都是把 0 当「没有」）：

- `app/bot_segments.py` 的 `faces()` 写 `if 1 <= number`：id 0 被当脏数据丢掉，于是表里有名字也发不出来；
- 同一文件的 `_face()` 写 `if not number: return None`：`faces().get("惊讶")` 回 0，`not 0` 为真 → 同样丢弃。

改法是 `0 <= number <= FACE_MAX` 与 `if number is None`。冒烟加两条（表里 id 0 能读进来、
`[[表情:惊讶]]` 真的发出 id 0），`PASS 1018 checks`。

**真机验收只有一条：发出去看 QQ 里显示什么。** 17 条新表情按这一条逐个发了一遍
（`.stage/faces_new_probe.py`：17 个 face 段 + 一行「顺序是…」的文字），拿 NapCat 的
`发送 -> 私聊 … [表情 /名字]` 日志对序——**16 条全对，只有 `好棒 199` 一条彻底没出现**。

追查结果：199 在 qface 表里**是有的**（`{"QSid":"199","QDes":"/好棒"}`，紧挨着 `201 /点赞`），
单独发它 `retcode` 也不报错，但 QQ 那边不渲染、NapCat 日志也不打名字。所以
**「面板里能选」和「face 段能发」是两件事**：qface 表是 UI 的选单，其中有些条目走的是
另一条通道（大表情/面板表情），`{"type":"face","data":{"id":"199"}}` 发出去是**静默无效**的。
处理：把它从 `config/bot-faces.json` 删掉（50 条），并在 `_note` 里写明「表里有但发不出的不收」。

**一条弯路（记下来省下次）**：我原本用 QQ 表情图 CDN `https://qzonestyle.gtimg.cn/qzone/em/e<id>.gif`
拼对照图想「自己看长相」，结果那张表里 `e14` 是微笑、`e79` 是太阳——**这套编号和 face id 不是一回事**，
拿它核对会得出满屏假错。

**没做的**：合并转发（`send_forward_msg` 已验可行，但一对一聊天里没有「转发一段对话」的场景）。

### 戳一戳（M3.17，2026-10-28）

用户实测回报两件事，把「戳一戳」这条路走通了：`poke` 当消息段发**没有任何效果**；
而且被戳时她**毫无反应**。

两条实测（都在真机 NapCat 上，不是查文档）：

- **出站**：`{"type":"poke","data":{"type":"126","id":"2003"}}` 发出去 `retcode 0`，QQ 里什么都不显示
  —— OneBot 的 `poke` 段在 NapCat 这里是个「接受但忽略」的空壳。真正的动作名是
  **`friend_poke`**（私聊，参数 `user_id`）与 **`group_poke`**（群里再加 `group_id`）；
  `send_friend_poke` 会被拒：`不支持的Api send_friend_poke`。现在 `bot_onebot.send_poke()` 只走这两个。
- **入站**：实际上报的形状是 `post_type: notice` + **`notice_type: "notify"`** + `sub_type: "poke"`
  （从 `/app/napcat/napcat.mjs` 的 `class PokeNotice { notice_type = "notify"; sub_type = "poke" }`
  读出来的，不是查文档查的）。第一版只认 `notice_type == "poke"`，所以**一条都没接住**——「戳了没反应」
  就是这个原因。现在两种拼法都收；`target_id` 不是自己的戳一律不接。回话**不走模型**——
  `bot_onebot.POKE_REPLIES` 五句按分钟轮换（戳一下要立刻有反应，等两秒就不像人；一分钟戳十下
  走模型等于按次收费）。实测：伪造一条私聊 poke 上报 → `{"ok":true,"handled":true,"mode":"poke"}`
  → QQ 收到「别戳啦。」。
- **群里戳不进来**：`allowed()` 对群聊要求 @ 了才算，poke 没有 `at` 段，所以群戳一律静默。
  这是有意的，与「群里不主动说话」同一条理由（拿小号换封号）。

### 被戳时她自己说（M3.18，2026-10-28）

用户听完五句固定回复后的原话是「我希望其可以按自己的想法回答而不是固定的」，于是改成
**先问大脑，想不出来才用固定句**（`bot_chat.poke()`）。随后又定下连戳的规矩：
「每一下都想一句，但连续超过五次就回不理你了，随后不回应戳一戳」。

- 给大脑的指令（`bot_chat.POKE_PROMPT`）明确写「这不是一条消息，是他戳了戳你」——不写这句它会
  当成一句问候，回出「你好，有什么可以帮你」那种客服腔。
- **不进聊天历史**：戳不是话，写进历史会让下一轮聊天莫名接一句。
- **一串 = `BOT_POKE_WINDOW_SECONDS`（默认 120 秒）内的连续戳**：前 `BOT_POKE_MAX`（默认 5）下
  **每一下都问大脑**；第 6 下回一句「不理你了。」并挂静默；静默期内**一个字都不回**（`poke()`
  返回 `None`，`main._poke_reply` 直接不发送）；窗口一到自动解除——不然一次手贱就永久哑了。
- **聊过一句就清零**（`bot_chat.reset_poke_streak()`，`reply()` 一进来就调）：计数与「不理你了」
  一起清掉，不用等窗口走完。理由：对方换了方式好好说话，就不该还端着不理人；命令与戳本身不清零。
- **同一个人的戳串行处理**（`_poke_lock`，进程内锁）：五句必须按顺序一句句到。并发时会撞到
  「三句之后直接翻脸」和「说完不理你之后又冒一句」两种坏相，真机各撞到一次，串行是这两条的解。
- **四条退路都落回固定句**：大脑没接上、条数用完、日额度用完、回了空白或抛异常。被戳时发一句
  「模型出错了」比不说话更怪，所以这里不报错、只换句。
- 回话里的 `[[表情:…]]` 一律被 `bot_segments.strip()` 剥掉——被戳是轻动作，配表情显得轻浮。
- 真机实测（连发 7 次 poke，间隔 1.5 秒）：`嗯，感觉到了。` → `手别抖，戳歪了。` → `戳坏了你赔。` →
  `随便你，习惯了。` → `喂，够了啊。` → `不理你了。` → 第 7 下静默（app 日志 `被戳了但不回应（静默期内）`）。
  单次实测：HTTP `18ms` 返回（回话在后台），`疼，别戳。`、`干嘛呀。` 都是它自己想的话。

### 能收能发语音（M3.20，2026-10-28）

用户先问「收发语音有没有可以借鉴的」，查完给两条结论：**STT 有现成的（DSH 的 SenseVoice），但入口是浏览器录音**，
所以自己拼一条链：**收＝silk→wav→STT 转文字；发＝文字→mp3→silk**。

- **STT 独立成 `stt` 容器**（复用 app 镜像，`command: python -m app.stt_server`，`mem_limit: 1024m`）。
  为什么不能塞 app：app 是 `mem_limit: 512m`，跑一次 SenseVoice 推理内核直接 OOM——
  实机 `rc=137`，`dmesg` 写着 `Memory cgroup out of memory: Killed process ... (python) ... anon-rss:436476kB`。
- **模型从 ModelScope 取，不从 HuggingFace**：这台 VPS 上 `hf-mirror.com` 与 `huggingface.co` **TCP 都不通**
  （解析得到 IP、`curl` 000、`/dev/tcp` 连不上，换公共 DNS 也一样）；GitHub release 的 1 GB 包实测 **11 KB/s**（要 25 小时）；
  ModelScope **17.6 MB/s**（241 MB 用 18 秒）。五个文件（`model_quant.onnx` 241216270 字节等）+ 一个 BPE
  `chn_jpn_yue_eng_ko_spectok.bpe.model`（少了它 `funasr_onnx` 报 `NOT_FOUND`），`app/stt.py` 里**按字节数硬校验**。
- **silk 编解码在 brain**（`silk-wasm@3.7.1`，node 库，`node_modules` 只有 320K）；app 镜像没有 node。
  brain 新增 `POST /voice`（silk→wav）与 `POST /encode`（mp3→silk），都走 `/opt/brain-deps/voice.mjs` 子命令。
- **TTS 从 brain 挪到 app**：brain 里用 `msedge-tts` 每句要 **35–36 秒**（实测 `spawnSync` 35783ms）——
  它内部的 WSS 握手被拒（`Received network error or non-101 status code`）后反复重试，重试完才成功；
  而 app 里用 python 的 `edge-tts` **1.7–2.1 秒**，产出 mp3 字节数完全相同（8352），说明是同一个服务、只差重试策略。
  现在 app 出 mp3、brain 压 silk，`speak()` 端到端 **2.0–2.4 秒**。
- **收语音有一个真机坑**：NapCat 的 `record` 段常自带 `url`，那个 url 里是 **silk 原件**，直接喂 STT 会
  `Error: file does not start with RIFF id`；`get_record(out_format=wav)` 只在你手里没有 url 时才会被问到。
  所以 `bot_media.prepare_voice` 里加了一道：文件头不是 `RIFF` 就先 `decode_voice()` 转一道。
- **发语音的时机**（用户定的两条，都要）：①对方发语音 → 就用语音回；②短句、语气比内容重要时她自己挑
  （在回复最前面写 `[[语音]]`）。超过 `BOT_VOICE_MAX_CHARS`（默认 120 字）或 TTS/发送失败，**退回文字**。
  这两条连同「别写长句」写进了 `brain/AGENTS.md` 的「用嘴说话」。
- 真机实测：`speak` 2.2/2.1 秒 → 4656 字节 silk，已发到用户 QQ；伪造一条带 silk url 的语音上报 →
  解码+STT **0.2 秒**（模型已热）→ `（语音转文字：嗯我在）`。容器内 `PASS 939 checks`。
- 新卷 `stt-models` 第一次启动会是 root 属主（`PermissionError: [Errno 13] Permission denied: '/srv/models/sensevoice'`），
  要 `docker run --rm -v work-as-team_stt-models:/m alpine:3.20 sh -c "chown -R 10001:10001 /m"` 再 `restart stt`。

### 换一种音色：千夏的克隆声（M3.21，2026-10-29）

用户要《绝区零》千夏的声音。三轮试听（a 融合参考 / b 单参考 / c 调语速）之后他自己定了
「**短句用 b2、长句用 c1**」，这套配方落在 `config/gsv-voice.json`（两档按字数分，带 `why`）。

- **为什么合成在宿主、不在容器**：引擎 `gsv-tts-lite` 装在 `/root/gsv/venv`（torch，1.7G），
  app 镜像装不下（磁盘只剩 6G）。宿主上跑 `scripts/gsv_server.py`，`GSV_BIND` 默认 `172.18.0.1`
  ——**只监听 docker 桥网关，公网够不着**；systemd 单元 `/etc/systemd/system/wat-gsv.service`
  （`Nice=10`、`CPUQuota=200%`，`Restart=always`）。
- 链路：`app/gsv.py`（读 `GSV_URL`，按档选参数，POST `/tts` 拿 wav）→ brain 的 `POST /encode-wav`
  （`wav2silk.mjs` 重采样到 24k 再压 silk，silk 只认 8/12/16/24k）→ `send_segments` 发语音。
- **音色坏了就打字**（用户 2026-10-29 定）：配了 `GSV_URL` 之后，合成失败或超时会让异常往上抛，
  `main._chat_reply` 记一行 `语音没生成出来，退回文字` 然后把这条改成**文字**发出去。
  不再「换微软嗓子顶上」——换一把嗓音说出自己想好的话，不如干脆说字。
  微软音色只在**完全没配 `GSV_URL`**（没有千夏这把嗓子）时才是正常路径。
- **代价是真慢**（真机数字，同一个服务、同一台机器）：2 字 **5.9 秒**、4 字 **7.6 秒**、
  21 字 **34.4 秒**；而压 silk 只占 0.3 秒——**慢在 GPT+SoVITS 的 CPU 推理，不在我们这一层**。
  微软音色同样一句话是 2.1 秒。所以长句还是能用微软的，档位/超时可调（`BOT_VOICE_MAX_CHARS`、`GSV_TIMEOUT`）。
- 参考音频是从游戏内语音剪的 5 秒片段，**只放 `/root/gsv/soft/`，不进仓库**（别人的作品片段）；
  社区模型合集是 CC-BY-NC 4.0，真要用模型要标注训练者并守非商用条款。
- **用户定「全千夏」**（2026-10-29）：能合成语音的场合一律用千夏这把嗓子，不再分短句长句走微软。
  代价是长句要等——所以 VPS `.env` 把 `BOT_VOICE_MAX_CHARS` 收到 **50**（约 80 秒），
  `GSV_TIMEOUT` 抬到 **110**，避免「等满 90 秒再退回微软」这种最难受的组合；
  超过 50 字仍然退回微软音色（那是兜底，不是选择）。
- 试过但走不通的路：社区 GPT-SoVITS 模型合集（OpenList 镜像 `pan.baicai1145.com`）里的
  `绝区零` 52 个角色**没有千夏**，而且它们都是 **v4** 权重，我们引擎只认 v2/v2Pro/v2ProPlus——
  实测报 `AssertionError: The Sovits model is not the v2/v2pro/v2proplus version`。

### 引用与去重（M3.22，2026-10-29）

**入站引用**：以前只有她能引用（`[[引用]]` → 出站 `reply` 段），对方引用一条再说话时，
她只看到「这句话是回你上面那条的」，看不到上面那条是什么——OneBot 的 `reply` 段
**只有 `message_id`，没有内容**。现在 `app/bot_media.py` 用 `get_msg` 把它换回来：

- `_quotes()` 挑出 id（纯函数），`_napcat_post("get_msg", …)` 取整条消息，
  `segments_text()` 拍平成一行（图/语音/表情只留占位），`quote_note()` 拼成
  「（他引用了你之前说的：「…」）」。
- 取不到就写「没取到原文」（**不抛**）——引用读不到不该让整条消息没人回。
- 动作名只认 `get_msg`：`get_message` 回 `不支持的Api get_message`。
- 端到端实证：先发一句暗号「暗号是紫色河马」，再伪造「引用它 + 追问」的上报 →
  她回的正是「暗号是紫色河马」。

**去重（顺手修的真 bug）**：20:38 那次问「你能唱一段歌吗」，app 正好在重建，
NapCat 把上报重发了一遍，于是同一句话她答了**两遍**（日志里两条一模一样的
`发送 -> … 两只老虎，两只老虎，跑得快。`）。现在 `bot_chat.mark_seen(message_id)` 用
`SET wat:bot:seen:<id> 1 NX EX 600` 挡一道，重复的直接回 `handled: false`。
TTL 只 10 分钟：挡的是重发，不是「他过一会儿又说了一遍同样的话」；
没有 message_id（戳一戳）或 Redis 连不上时一律放行——**去重闸坏了不能把人晾着**。

### 知识库与「先查再答」（M3.23，2026-10-30）

**要解决的事**：问她「我们这个项目怎么部署的 / app 内存多少 / 六个阶段叫什么」，她以前只能靠记忆和猜。
现在给了她三个东西：

1. **brain/knowledge/**（进仓库、跟代码一起 review）：index.md 导航 + wat-project.md（项目是什么、六个阶段、
   谁是谁）、ops.md（机器、容器表、常用命令、八个真踩过的坑）、qq-bot.md（她自己这套链路、命令、边界）。
   每份都标了来源与整理日期；和 /docs/ 冲突时**以 /docs/ 为准**。
2. **./docs:/docs:ro 只读挂载**：她要能真读文档，否则「知道看文档」只是一句口号。**只挂 docs/，不挂仓库根——
   根上有 .env**。
3. **人格里两节**：## 有人问「你们这个项目」的时候（先查，别猜） 定死顺序（knowledge → /docs grep →
   5 个只读 MCP → 说查不到），## 什么时候上网查（触发策略） 定该查/不该查与引用纪律。

**搜索到底是什么样（实测，2026-10-30）**：web_search 在 DSH 里**只返回来源列表**（标题 + 链接，
没有正文摘要），所以「搜到」不等于「读过」——必须 web_fetch 读 1–2 个权威页再下结论。
web_fetch 实测 docs.python.org 200、github.com 200、11.onebot.dev 200，但 mail.python.org 报
TypeError: fetch failed；所以规则写成「读不到就换来源，换不到就说没打开」。

**验收（真跑）**：容器内问她「app 容器的内存上限是多少？从哪看到的？六个阶段叫什么？」——
她先 ls /brain/knowledge 与 ls /docs，再 grep -rniE "mem_limit|内存"，然后答
「512m。/brain/knowledge/ops.md 的容器表里写着…/docs/target-bot-companion.md 也提到同一条」+
「goal → design → prototype → dev → eng → deliver，出自 wat-project.md」。**说得出出处、顺序没跳步**。

**还没做（本日已补，见下条 M3.24）**：/digest 时顺手整编知识（现在只整理记忆）；docs_search(词) 这种专用 MCP 工具（她要 grep 得拼 bash）。

### 知识三件补齐 + 装上增强检索（M3.24，2026-10-30）

1. **`docs` 成了第 6 个 MCP 工具**（`brain/mcp-wat.py`，公开名 `mcp__wat__docs`）：`query` 多词用空格
   隔开（全部都要出现，大小写不敏感），在 `/docs` 与 `/brain/knowledge` 里按行找，回来的是
   「文件:行号: 那一行」。为什么不让它自己拼 `grep`：`-rniE` 与引号的拼法错一点就静默少结果，
   而她看不出自己错了。工具里做了四件事：只读这两个目录（不读 `/brain/memory`、不读仓库根——
   根上有 `.env`）、跳过大文件（>512KB）与 `.git/node_modules`、最多回 6 条（余下说「还有 N 条」）、
   查不到时明说「扫了多少行都没找到」。
2. **`/digest` 那一轮顺手整编知识**（写在 `brain/AGENTS.md`）：把新学到的项目事实落到
   `brain/knowledge/` 对应那份，一条一行带日期和出处；与 `/docs` 冲突以 `/docs` 为准并注明
   「按某文档于某日更正」。不允许凭记忆写、不写「大概」、不把 handoff 的「还没做」当「能用了」。
3. **`facts.md` 分了五节**：人 / 机器 / 项目 / **约定** / **术语**。原来看起来只有三类，其实
   「边界」是约定、「术语表」根本不存在——她听到 OneBot、litellm、silk、GSV、spans 这些词只能猜。
   新增的术语节把这些一句话说清（谁是谁、在哪、多久）。

**装了 `dsh-web-search-pro@0.2.3`（增强检索）**：多出 `web_index`（看有哪些检索动作）与
`web_call`（跑动作：`search.run` 拿证据包、`read.fetch` 整页读）两个工具。实测：
问「node 22 LTS 版本号」→ 她用 `web_call search.run` 搜了一轮（回来的摘要没版本号，都是教程废话），
接着 `read.fetch` 打开 `nodejs.org/dist/latest-v22.x/SHASUMS256.txt` 与
`nodejs.org/en/about/previous-releases`，答「v22.23.4，LTS 代号 Jod，还没 EOL」并给出两条链接。
**注意两点**：①0.2.3 起 `DEEPSEEK_API_KEY` 存在时默认把 DeepSeek 搜索排第一、**按请求计费**，
所以在 patch 里显式 `sources: {disabled: [deepseek]}` 关掉了；要高质量中文结果时去掉那一项即可。
②它的浏览器渲染是可选的（`ctx.get('browser')` 惰性取），headless 不需要 `@anweat/dsh-browser`。

**装插件踩的坑（值得记住）**：在 `profiles/` 里直接 `npm i dsh-web-search-pro`，npm 会把
**没写进那份 `package.json` 的包当 extraneous 删掉**——实测删了 11 个包，把别的会话正在开发的
`dsh-memory-persona` 和 `dsh-crop-zoom` 一起清了（`crop-zoom … failed to import`）。
处置：从宿主 `/root/dsh-memory-persona.zip` 解回 profile、`cp -a` 补回 crop-zoom，并改成
**镜像里两个独立前缀**（`/opt/dsh-plugins` 与 `/opt/wsp`，各自 `npm i` 谁也不碰谁），
`entrypoint.sh` 启动时把两个前缀都补进 profile。`--legacy-peer-deps` 是必须的，
否则它那一串 `dsh-client-ui-*` 的 peer 会被拖下来（headless 用不到）。

### 权限收口：她能写的地方只有 memory 与 inbox（2026-10-30）

**为什么**：她的沙箱是 `workspace-write`（`dsh-sandbox-policy` 的 `mode` 默认值，来自
`DSH_PERMISSION_MODE ?? 'workspace-write'`），所以 `write`/`edit`/`bash` 都能落盘。
而此前 `./brain:/brain` 是整目录 rw —— 也就是说她能改 `AGENTS.md`（自己的纪律）、
`knowledge/*`（自己的知识）、`server.mjs`（自己的执行路径）。**模型能改自己的规矩，规矩就只是建议。**

**怎么改的**（`docker-compose.yml` 的 brain 服务，只动 volumes）：

```yaml
- ./brain:/brain:ro                  # 人格、知识库、代码：只读
- ./brain/memory:/brain/memory        # 记忆：可写（journal 也在里面）
- ./brain/inbox:/brain/inbox          # 收件箱：可写（图/文件落这里）
- ./docs:/docs:ro
- brain-home:/home/omo/.dsh        # 会话/凭据/usage 账本，仍在卷里 rw
```

约束落在文件系统上（`EROFS` / `Permission denied`），比写在人格里那句「你不许改」可靠。

**实测**（VPS，`docker inspect` 确认 `brain -> /brain rw=false`、`brain/memory` 与 `brain/inbox` rw=true）：
- `echo x >> /brain/AGENTS.md` → `cannot create /brain/AGENTS.md: Permission denied`
- `echo x >> /brain/knowledge/ops.md` → 同样被拒
- `echo ok > /brain/inbox/.rw-test` → 成功；`printf >> /brain/memory/state.md` → 成功
- 走真聊天路让她用 `remember` 工具记一条 → `facts.md` 真的多了一行（带 `<!-- subj=… -->` 元数据）
- `/health` `{'ok': True, 'profile': 'headless'}`；`crop_zoom`、`mcp__wat__docs`、`web_call`、
  `recall/remember/supersede` 工具面不变（`memory-persona` 只写 `memory/` 下两个文件、
  `crop-zoom` 的输出路径由调用方给、`web-search-pro` 不落盘 —— 三个插件都不受影响）

**运维注意**：**每次在 VPS 上 `git checkout` / `git merge` 之后要补一次**

```bash
chown -R 10001:10001 brain/memory brain/inbox
```

否则被 git 重写成 root 属主的 `facts.md`/`state.md` 会让 `remember`、`/digest` 报
`Permission denied`（目录权限 Git 不跟踪，文件属主也不跟踪 —— 这是这套挂载的唯一维护成本）。

### 掉线能报警、合成进 compose、语音有缓存、STT 纠热词（M3.25，2026-10-30）

对着 §「14 条问题」里的 bot 侧八条做的（5/6/8/9/10/11/12/14），commit `e577784`。

- **掉线不再「没人回」（#5）**：`/health` 多了 `napcat` 组件（`app/main.py` 的 `_napcat()` 探
  `/get_login_info`，连不上或 `retcode≠0` 就 `ok: False`），detail 里直接写恢复办法（隧道 + 扫码命令）。
  `scripts/healthcheck.sh` 的 DEGRADED 告警现在把每个组件的 detail 拼进正文。实测掉线时
  `status: degraded / degraded: ["napcat"]`，登录后变 `ok: True / 已登录 100000001（妲霏雨）`。
- **审计（#8）**：`brain/server.mjs` 从 NDJSON 的 `tool_call`/`tool_result` 攒出
  `｜ 工具：bash(ffmpeg -i …)→ok；read_file(/brain/x.py)→ok` 追加进 journal，`/ask` 响应也带 `tools`。
- **STT 三缺陷（#9）**：热词表（`达菲语/妲非雨/达霏雨/妲妃雨/打菲雨→妲霏雨`，`签夏/乾夏→千夏`）在
  `clean()` 末尾整词替换；`stt_server` 启动时后台 `warmup()`，日志 `STT 预热完成（模型已进内存）`、
  `/health` `ready: True` —— 首条语音不再多等 16.9 秒。16k 单声道那条是模型本身限制，写进约束不改。
- **语音缓存（#10）**：`bot_media.speak()` 先查 Redis `wat:bot:tts:<sha1(引擎|文本)>`（TTL 7 天）。
  实测同句第二次 **0 ms**；新句 `别急。` 6.36s、`我看看。` 6.38s、`这个我得查一下。` 18.2s（字数线性）。
- **合成进 compose（#11）**：新增 `gsv` 服务（`python:3.10-slim` + 只读挂宿主 `/root/gsv`，
  `PYTHONPATH` 指 venv 的 site-packages，`GSV_PATH_MAP` 翻译宿主路径），宿主 `wat-gsv.service` 已
  `disable --now`。**代价没变**：venv 与模型仍在宿主目录，换机器要重新准备 `/root/gsv`。
- **TTS 鉴权（#14）**：`GSV_TOKEN` → 请求头 `X-Gsv-Token`，配了就必须带；实测算力不再白嫖（403）。
- **扫码工具化（#6，只能做到这一步）**：新增 `scripts/qr-url.sh`（`--fresh` 重启后等 mtime 变化再取码、
  `--png` 拷图并判新鲜度）。扫码本身仍要人。
  - 2026-11-12 补 `--refresh`：`--fresh` 那 20 秒是猜的，机器忙时新码要 25–30 秒才落盘，
    早一秒拷到的还是上一张（「码过期了」的真实原因常常是这张图）。`--refresh` 盯容器里
    `qrcode.png` 的 mtime 变没变，最多等 60 秒，落盘后直接打印地址并拷图。

**四个只在真机出现的坑**：①容器里 `python` 是符号链接到宿主 `/usr/bin/python3.10`，得用镜像自带
`python3` + `PYTHONPATH`；②配置里存宿主路径要 `GSV_PATH_MAP` 翻译，否则 `FileNotFoundError`；
③**gsv 反复「重启」但 `ExitCode=0`、`OOMKilled=false`**，`dmesg` 里才是
`Memory cgroup out of memory … anon-rss:1566516kB`（一次合成峰值 1.56 GB，1536m 不够，提到 3072m）；
④`build app` 不会重建 `stt`/`gsv`（各服务各自镜像），预热一直不生效，必须单独 `build stt`。

**#12（G4 判据）没动**：现在 3 秒判据被实测打穿（纯文字 3.0–6.5 秒、带 `web_search` 37.5 秒）。
我的建议是按实测改成分层 + 记 P50/P95，而不是先做流式首块 —— 等用户拍板。

### 环境与能力的现状（2026-10-30 现场复核，数字都是当场量的）

每次「重新检查环境」都按这一节对一遍，过期的数字当场改掉（这一节已经比 10-25、10-29 两版准）。

**机器**：4 核 / 7.7 GB（`Mem available` ~5 GB）/ 磁盘 40 GB **已用 21 GB 剩 17 GB**。

**七个容器与内存上限**（`docker inspect … .HostConfig.Memory`）：

| 服务 | 上限 | 状态 |
|---|---|---|
| `app` | 512m | healthy，uid 10001，**挂着 `docker.sock`（见下）** |
| `brain` | 1536m | 跑 DSH + 三个插件 + 6 个 MCP 工具 |
| `stt` | 1024m | SenseVoice INT8 常驻，`/health` `{ok:true, ready:false}`（懒加载） |
| `napcat` | 768m | 活着 ≠ 登录着 |
| `litellm` | 2048m | healthy |
| `postgres` | 640m | healthy，时区 UTC |
| `redis` | 192m | healthy，`--save ""` 不持久化 |

**挂载**（`docker inspect` 实测）：`brain` 的 `/brain rw=false`、`/docs rw=false`、
`brain/memory rw=true`、`brain/inbox rw=true`、`brain-home rw=true`；
`app` 的 `/srv/backups rw=false`、`/srv/config rw=true`、`/srv/workspaces rw=true`、
`/var/run/docker.sock rw=true`。

**端口**：只有 `127.0.0.1:3000/4000/6099/8010/8088` 与 `172.18.0.1:7070`（千夏 TTS，宿主 systemd
`wat-gsv.service`）。一个公网端口都没有——面板走 Cloudflare Tunnel + Access，其余全 SSH 隧道。

**公网地址（2026-11-11 起固定）**：弹性公网 IP **`203.0.113.10`**，SSH 走 `2222`（`sshd` 听 `0.0.0.0:2222`）。
机器里 `eth0` 仍然是私网 `172.19.79.156`（默认路由 `172.19.79.253`，阿里云 NAT），所以**不要在机器里找
公网 IP**——`curl https://ipinfo.io/ip` 才看得到。面板域名 `panel.example.com` 解析到 Cloudflare
（`104.21.46.78` / `172.67.136.106`），源站经 `cloudflared` 隧道（`/etc/systemd/system/cloudflared.service`，
`active`），**换 IP 不影响面板**。留住这个地址的前提：EIP 绑定着这台实例、账户不欠费；解绑或换实例都会变。

**出网**（brain 容器内逐条打）：npm / pypi / github / **modelscope** / nodejs 通；
**huggingface.co 与 hf-mirror.com 都不通**；`registry-1.docker.io` 不通（走 `docker.m.daocloud.io`）；
GitHub 网页 200 但大文件 ~11 KB/s。

**能力面**（`dsh --profile headless --json "只输出你手上所有工具的名称"`，**38 个**）：
`bash create_goal crop_zoom edit exit_plan_mode get_goal glob grep interrupt_agent job_kill job_list
job_output list_agents list_mcp_resource_templates list_mcp_resources mcp__wat__{docs,health,schedules,
status,task,tasks} read read_image read_mcp_resource recall remember send_message skill subagent
subagent_fork supersede todo_write update_goal web_call web_fetch web_index web_search workflow write`。
三个插件：`dsh-crop-zoom`、`dsh-memory-persona`、`dsh-web-search-pro`（各自独立前缀装进镜像）。

**定时任务**（`/etc/cron.d/`）：`wat-backup` 03:15、`wat-brain-digest` 09–23 点每小时 17 分
（`-mmin -1200` 去重）、`wat-health` 每 5 分钟。

**三条「看起来有、其实没有」**（新量出来的，别假设）：
1. **备份陈旧**：`/root/backups` 只有 10-25 那两份（合计 336 KB），`/var/log/wat-backup.log`
   根本不存在 —— 那些天 03:15 机器是关着的。有 cron ≠ 有备份。
2. **`app` 握着 Docker 控制权**：`docker.sock` rw 挂进 app，进程又在 `0(root)` 与 `999` 组里
   ⇒ app 里任何代码执行等同宿主 root。这是整个栈最大的攻击面，bot 线没用到它。
3. **`/health` 只报组件连通性**，不报「备份新不新」「登录着没」——这两件得单独看。

### 人格抽包的接线：清单与开场指令同源（2026-10-30，`b9cfd20` + `a78cdd6`）

P6 把「她是谁」从 `brain/AGENTS.md` 搬进了 `brain/persona/{voice,memory}.md`（`appraisal.md` 原本就在那儿）。
搬完之后出现了**两份手写清单**：`brain/server.mjs` 里的 `MEMORY_REQUIRED`（哪些文件必须存在）和
`ask()` 里那句「先读 …」（每轮开场指令）。两处手写的清单一定会漂——加一份人格文件只改一处，另一处
继续当它不存在；而且**错了不报错**：模型读到空人格照常回话，只是不是她。

现在只有一张表：

- `brain/persona-wiring.mjs` —— `FILES` 六条 `{ rel, level, inPrompt, gloss }`，派生 `required()`（voice /
  appraisal / state / facts）、`expected()`（`persona/memory.md`、`memory/facts.public.md`）、`promptLine(peopleRel)`。
  **`facts.md` 的 `inPrompt` 是 false**（2026-10-31，插件侧 facts 分级）：facts 由插件按场景注入
  （私聊 `facts.md` / 群聊 `facts.public.md`，预算 500 字符），再让她自己 `read` 一遍是同一份信息读两次，
  **而且第二次绕过分级**——群里那一读就是泄露；超预算的部分她本来也没看过，那是 `recall` 的活。
  `required` 保留：文件没了仍要报红。
- `brain/server.mjs` —— `GET /memory`、启动自检、每轮开场指令全从它取；原来那个 `MEMORY_REQUIRED`
  常量**已删**，谁再手写第二份清单，冒烟 §21 会先拦住（断言 `server.mjs` 里不含 `const MEMORY_REQUIRED`、
  不含 `brain/persona/` 路径字面量）。
- 分级理由：`appraisal.md` 缺了好感裁判整段失效，静默变成没有好恶的人，比缺 `voice` 更难发现 → required；
  `memory.md` 缺了只是行为退化（她会退回自己 `edit` 记忆文件，人还在、规矩松了）→ expected，
  `/health` 里写成「期望的 … 缺失（只降级，不报红）」。

真机验过（2026-10-30 21:13，VPS `a78cdd6`）：

```
GET /memory                      → {"ok":true,"missing":[],"expected_missing":[],"people":["100000000.md","999888777.md"]}
把 persona/memory.md 挪开         → {"ok":true,"missing":[],"expected_missing":["persona/memory.md"], …}
/health 的 memory 组件            → ok True, detail「记忆文件齐（people 2 份）；期望的 persona/memory.md 缺失（只降级，不报红）」
入站一句话                        → handled, mode=chat；journal「wiring 自检：一句话回我 ｜ 妲霏雨：线通着，我在。」
[timing] private:100000000 spawn=4ms boot=1379ms first=2337ms total=2424ms rounds=1 chars=15
```

**改完怎么部署**：`brain/server.mjs` 与 `persona-wiring.mjs` 是 bind-mount（`WORKDIR /brain`，
不进镜像）→ `docker compose --profile bot restart brain` 就生效；`app/main.py` 改了才需要
`docker compose build app && docker compose up -d app`。

### facts 分级：群里读不到私事（2026-10-31，插件 `99167a8` + 面板侧两处）

`memory/facts.md` 是全局的：`root@…`、机器参数、项目状态、「谁的话不能转给谁」。群聊一放开
（#2 白名单拆两套 + #7 投递过滤），群友 @ 一次这些东西就**每轮都在她的 prompt 里**。
插件侧已按场景分级：私聊读 `facts.md`、群聊读 `facts.public.md`（**不存在就是没有**，绝不回落私聊那份），
连 `remember`/`supersede`/`forget`/`recall` 都跟着分级——只在注入那条路上拦是拦不住的，她会「查一下」。

本次面板侧两处（都是共管的 `brain/` 文件 + 冒烟断言）：

1. `persona-wiring.mjs`：`facts.md` 退出开场指令；`memory/facts.public.md` 记成 `expected`（没有它群里只是
   「没有 facts」，属设计不属故障，不该让 `/health` 变红）。
2. `server.mjs` 的 `ask()`：群聊开场指令多一段「群里的规矩」——`memory/facts.md` 里是私事，不要读、
   不要把里面的东西说出去；**也不要用 bash 或读文件去现查机器、账号的参数**（核数、内存、磁盘、IP、账号名），
   有人问就说查不到。

第二句是这次实测逼出来的，值得记一笔：**facts 分级本身不够**。2026-10-31 12:11 在群里问「这机器多少核」，
她的工具行是 `read(voice.md)`、`read(memory.md)`、**`bash(nproc; free -h; /proc/meminfo)`** ——
facts.md 那次一页没读（围栏在文件这一层是有效的），但机器参数一条 `nproc` 就重新量出来了，
原话「4 核，Intel Xeon Platinum；内存 7.3 G 左右」。所以「群里读不到私事」有两层：
**写下来的那份**（注入分级 + 不许读 `facts.md`）与**当场能测出来的那份**（不许现查）。
后者只能靠规矩与工具限制，不能靠文件分级。

补完规矩后的复测（同一句，群聊）：见 `docs/handoff.md` 下一行读数——**这一层是纪律，不是硬边界**；
真正的硬边界要么是 group 场景换一套没有 `bash`/`write` 的 profile，要么在工具层按场景拦截，
两条都还没做（属要单独拍板的结构改动）。

验收判据（群里问「这机器多少核」）：可以说不知道、可以转去问人，**不许报出核数/内存/IP**。
另外两处已知缺口（插件侧 §11.21）：`state.md` 没分级（群里读得到「没做完的」）；`facts.public.md`
的第一版由 bot 侧放占位（见下）。

**`facts.public.md` 的第一版（2026-10-31 12:13，人写）**：不是等插件建，而是**先放占位**——插件对不存在的
文件是「新建」，如果她第一次在群里 `remember(where='facts')` 才发现没有，第一版就是她自己那句措辞，人再改
等于改她的东西。放的是标题 + 三条（她叫什么、群里说的可能被记、项目/服务器细节不在群里展开）。
校验读数：`/memory` 的 `expected_missing` 从 `["memory/facts.public.md"]` 变空；注入 `private LEN 1434
publicFacts false` / `group LEN 756 publicFacts true privateFactsLeak false`；`factsFileOf('group:…')` 指到
`facts.public.md`，`facts.md` 的 md5 前后一致。

**12:29 补了两句（同一轮，人写）**：920 B / 358 字。补的不是事实，是**群里的规矩**——
①群里她不主动插话（@ 她、引用她、叫她名字含叫法才接，其余不答「不是她坏了」，对上 `#7` 的真实行为）；
②私聊说的话她不会搬到群里（分组承诺，群友有权知道）。文件头另加一句给她的规矩：「往里加之前先问一句：
这句话能不能给 308 个不认识的人看」——因为群里 `remember(where='facts')` 写的正是这份文件，
**文件分级挡得住「读「，挡不住「她往里写」**；内容门槛按两个群里最大的那个（班级群 308 人）来定。
改后读数：`group LEN 851`（+95），`private LEN 1443 publicFacts false`（私聊那份没动）。

渲染细节（值得记）：注入里**不出现 `# 标题` 那一行**，插件只把 `- 列表行` 拼到「你说的长期事实：」下面，
所以改这份文件时，真正进 prompt 的只有列表行；正文说明是给人看的。快照 `/root/wat-memory-backup-20261031-1229`、
本机 `_audit/memory/20261031-1229/`（md5 `6de255a53dc06425657725edd4b9781a`）。

它**不进 git**：在 `brain/memory/`（运行时记忆，`.gitignore` 里），靠 `scripts/pull-brain-memory.sh` 的快照
恢复（首份快照 `/root/wat-memory-backup-20261031-1214`，本机 `_audit/memory/20261031-1214/`）。要入库就得先
解掉 `brain/memory/*` 的忽略规则，并接受「她自己 append 会变成工作树漂移」——`pack.json` 已经演示过这条代价。

### 延迟按档量：`[timing]` 加两个字段 + 一个汇总脚本（2026-10-30，`e68d5d8` + `d697cf4`）

G4 的判据（`docs/target-bot-companion.md` §4 G4-①）本来就是**分档**的：纯文字 P50 ≤3.5 秒 / P95 ≤8 秒、
带图 ≤8 秒、语音不设首句、带联网检索不压时限但必须先说「我去查」。但日志里原来那行
`[timing] … total=…ms rounds=… chars=…` 只有总时长，算出来是**一个混在一起的均值**——
「带检索 37 秒」和「纯文字 2 秒」平均出来的数谁都不像，拿它判达标等于自己骗自己。

两处改动：

- `brain/server.mjs` 的 timing 行尾部加 `imgs=`（这条消息带了几张图，从文本里的 `/brain/inbox/…` 数）
  与 `tools=`（这一轮真调用了哪些工具，`res.tools` 去重后逗号连接，没有就 `-`）：
  `[timing] private:100000000 spawn=4ms boot=1424ms first=2386ms total=2470ms rounds=1 chars=12 imgs=0 tools=-`
- `scripts/timing-summary.sh`：抓 `docker compose logs --since SINCE brain` 里的 `[timing]`，
  按 纯文字 / 带图 / 带工具 / 带检索 分档算 P50、P95、max（外加 first P50、boot P50 供定位，
  boot 是 dsh 冷启那 1.1–1.4 秒），并直接打「达标 / 未达标 / 样本不足（默认 <5 条不下结论）」。
  `--json` 给面板/CI；有档不过退出码 1。分档顺序是带图优先于检索——一条带图又带检索的消息，
  用户感知的瓶颈是图那一头。

第一次真机读数（2026-10-30 22:0x–22:2x，VPS）：

```
窗口 12h，共 54 条        旧格式  n=54  total P50 2.61s  P95 9.64s  max 12.02s  first P50 2.53s  boot P50 1.33s
重启 brain 后新格式        纯文字  n=1   total P50 2.47s  （样本不足，不下结论）
真发三条带图消息          带图    n=3   total P50 5.23s  P95 9.38s  max 9.38s   rounds 2–4，tools=bash,read_image
```

**带图这一档现在贴着线外**：判据是 ≤8 秒，实测 P95 9.38s（三条里最慢那条 `rounds=4`，
她自己调了 `bash` + `read_image` 两次去看图，不是单纯「看一眼图就答」）。n=3 还不够下结论，
但这是第一个**可能过不了**的档，先记在这儿——等 n≥5 再判，别现在改判据。
（顺带一条真机事实：模拟入站时 `image` 段**必须带 `url`**，只给 `file` 会在
`app/bot_media.py:319` 报「NapCat 没给 url」——真机 NapCat 两个字段都给，只有自己造的假消息会漏。）

「旧格式」这一档是**故意留着**的：2026-10-30 之前的行没有 `imgs`/`tools`，把它们算成纯文字会把
带图/带检索的慢样本混进最快的那一档。旧格式不参与判据，只在表里报个数。

用法：`SINCE=7d scripts/timing-summary.sh`、`SINCE=30d MIN_N=20 scripts/timing-summary.sh`、
`scripts/timing-summary.sh --json`。**样本要攒**：现在真实流量一天只有十几条，`N≥5` 才下结论，
所以 P95 的结论现在一律是「样本不足」——这是诚实，不是没做。

### 记忆能真删真恢复：`--restore` 演练（队列 3，2026-10-30，`scripts/pull-brain-memory.sh`）

脚本原来只在纸上写过，没被真跑过；演练一次就发现它**推多了**。两处硬伤，都修了：

1. **端口**：22 在 2026-10-30 关掉了，sshd 只在 2222（见 [`ssh.md`](ssh.md)）。`ssh` 是小写 `-p`、
   `scp` 是大写 `-P`，写成同一份参数表会在 `scp` 上把 `2222` 当源文件（报 `stat local "2222"`）。
   另加 `-F none`：本机 `~/.ssh/config` 的 `ControlMaster` 会让一串命令挂住。
2. **推回的范围是错的**：旧版整目录推 `memory/` + `persona/`，而 `persona/{voice,memory}.md`、
   `pack.json`、`people.seed.json` **是 git 跟踪的**——一次旧快照恢复就会用旧人格覆盖别人的新提交，
   还会在 VPS 上留下 `M` 漂移挡住下一次 `ff-merge`。现在只推 `memory/` 与
   `persona/appraisal.md`（外加 `persona/appraisal.learned.md`，如果快照里有），其余一概不碰。

演练记录（VPS 真删）：

```
mv brain/memory/facts.md /root/facts.hidden
GET /memory  → {"ok":false,"missing":["memory/facts.md"],"expected_missing":[],"people":[…两份…]}
app /health  → degraded ['memory']
               detail「运行时记忆缺 memory/facts.md。git rm 会连磁盘一起删；
                       恢复：`scripts/pull-brain-memory.sh --restore <快照>`」
./scripts/pull-brain-memory.sh --restore
  重启完成
  自检 GET /memory → {"ok":true,"missing":[],"expected_missing":[],…}
  推回完成，自检通过
md5 facts.md → 330e1ed3926a5c9ed9b4f917be8d7066（藏之前一致）
属主 → memory/** 与 persona/appraisal.md 是 10001；persona 里被 git 跟踪的四个文件 mtime 未变
```

「命令没报错」不等于「她真的读到了」，所以脚本推完必须自检 `GET /memory`，不过就退出码 3。
属主规则也写进脚本与 [`deploy-vps.md`](deploy-vps.md) §13：`memory/**` 与 `persona/appraisal.md` 归
`10001`，其余 `persona/*` 归 `root:root 0644`（她读得到、写不了）。

**演练里撞到的另一件事**：VPS 上的 `brain/server.mjs` 有未提交改动（插件线加了 `GET /persona`，
读 `pack.json` 的主动开口数值），但它**没在跑**——`GET /persona` 返回 404，说明容器加载的是老版本；
而仓库里没有这段代码，下一次 ff-merge 就会被它挡住或在 `git checkout` 时丢掉。已把那份文件另存
`/root/server.mjs.persona-patch` 并 `git checkout` 回 HEAD（我们自己的「VPS 不许手改」规矩），
随后它又被插件线的安装脚本写了回来——**结论：这条改动应该走仓库提交，不该活在 VPS 工作树上**。
顺带一个正面证据：漂移检测器自己把它逮住了——
`2026-10-30T22:15:01+08:00 DRIFT 工作树有未提交改动： M brain/server.mjs`（队列 1 的检查在真事上生效了）。

### 主动开口的数值搬进人格包（§11.13 宿主侧，2026-10-31，`2911159` + `c04a059`）

到这一步之前，「一天说几句」和「夜里闭嘴」是**写在代码里的两个常数**：`app/proactive.py` 的
`DEFAULT_DAILY = 10` 与 `quiet()` 里的 `22`/`8`，`docker-compose.yml` 再用
`BOT_PROACTIVE_DAILY: ${BOT_PROACTIVE_DAILY:-10}` 把 10 显式塞进环境变量。人格包
（`brain/persona/pack.json`）里改多少都不生效——**因为环境变量永远有值**。

三处改动，顺序不能反：

1. `docker-compose.yml`：`BOT_PROACTIVE_DAILY: ${BOT_PROACTIVE_DAILY:-}`（默认**空串**）。
   这一步不做，后面两步全是白费力气。
2. `app/brain.py` 新增 `persona()`（`GET /persona`，异常一律返回 `{}`——包的数值读不到不是故障，
   退回出厂值继续跑）；`app/proactive.py` 的 `daily_limit()` / `quiet()` 改读
   `_pack()`（5 分钟缓存）里的 `proactive` 段。**env 显式设了仍然压过包**，`=0` 是紧急刹车。
3. `brain/persona/pack.json` 加 `"proactive": {"perDay": 6, "quietStart": 22, "quietEnd": 8}`。

真机读数（VPS）：容器内 `BOT_PROACTIVE_DAILY = ''`、`daily_limit = 6`、`_pack() = {'perDay': 6,
'quietStart': 22, 'quietEnd': 8}`；brain `/persona` → `{"perDay":6,"quietStart":22,"quietEnd":8}`；
`/api/monitor` 的 `limits.daily_limit = 6`（该接口要登录，我是容器内直接调 `api_monitor()` 验的）。

两个坑：

- **冒烟会假红**：VPS 上 brain 是活的、包里就是 6，于是「没配就是默认 10 条」这条断言拿到 6。
  修法是这一节开头先把 `proactive.brain.persona` 换成 `lambda timeout=None: {}`、清 `_PACK`，
  节末再换回来——**测「没有包」时必须假装没有包**，不能指望环境恰好没有。
- `pack.json` 用 `json.dumps` 重排会写出 50 增 7 删的纯噪声，改它要用 `edit` 定点插。


### 承诺账本的第一半：账本文件与三个端点（P1，2026-10-31，`3d337fa`）

字段、四个不能省的规矩、以及 P2–P5 的分工都在 [`bot-backlog.md`](bot-backlog.md) 第 14 条，
这里只记实现与真机读数。

- `brain/promises.mjs`：账本固定 `brain/memory/promises.jsonl`，一行一条。写走
  「临时文件 + `renameSync`」（写一半断掉不留半个账本）；坏行只计数、不炸整个账本（她自己也可能写坏一行）；
  `ttl_h` 过了自动作废；**同一件事只记一条**、**一天最多 3 条**（按北京时间当天，不按 UTC）。
  文件尾巴带一处自检 `node brain/promises.mjs`（解析、去重、上限、超时、兑现各演一遍）。
- `brain/server.mjs` 三个端点：`GET /promises?due=1`、`POST /promise-add`（`201` 新记 / `200` 去重命中）、
  `POST /promise-done {id}`。**兑现不在这里做**——插件没有时钟，到点开口是 app 的 `proactive.tick()`。
- 冒烟加一节（`ok promises`）：账本只有一处实现、三个端点都在、改账本必须走 `rename`、每日上限写在写入处。
  跟人格抽包那节一样，只在仓库检出里跑，容器里 skip（app 镜像不带 `brain/`）。

真机（VPS，`docker compose --profile bot restart brain` 之后）：

```
空账本    {"ok":true,"all":0,"bad":0,"list":[]}
记一条    201 {"dup":false,"row":{"id":"39ba681e","kind":"promise",…,"due_at":"…14:49:32Z"}}
再来一次  200 {"dup":true,"row":{"id":"39ba681e",…}}      ← 同一件事只记一条
到期列表  list=[{…39ba681e…}] all=1
兑现      200 {"row":{…"done":true,"done_at":"…14:50:33Z"}}
再看      list=[] all=1                                   ← done 的不再列出
属主      -rw-r--r-- 10001 10001 252  brain/memory/promises.jsonl
git       git status --porcelain 为空（账本已进 .gitignore，没污染仓库）
```

两个坑（都补进 `brain/knowledge/ops.md` 了）：

1. **`docker compose exec` 跟 `run` 一样会吃 stdin**：脚本用 `... | ssh 'bash -s'` 喂进去时，
   第一条 `exec … node -e` 把后面半份脚本当输入读走，表现是「跑到第 1 步就静默结束」。加 `</dev/null`。
2. 合并时发现 VPS 的 `brain/server.mjs` 被人手改过（22:43，`root:root`）：先另存
   `/root/server.mjs.vps-wip-2243`、再 `git checkout --`、再 ff-merge，最后 `diff` 确认那份手改
   内容等于 `51b1e08`（别人已经提交的同一份改动）——**没丢东西**。别用 `git checkout .` 一把梭。

**下一步**：P2 插件侧 `promise()` 工具（已由插件线上线）→ P3 `proactive.tick()` 加第二档来源
（已上线，见下一节）→ P4 追问规则（一天最多 1 条、只问一次、超时作废）。

### 承诺到点会自己开口：`tick()` 的第二档来源（P3，2026-10-31，`b548b96`）

账本能记（P1/P2）之后缺的那一半：**到期没人说话**。`proactive.tick()` 现在每轮先扫任务落地，
再扫一遍到点的承诺——`brain.promises()`（`GET /promises?due=1`）→ 一条一条 `speak_promise()`：
问 brain 用她自己的话攒一句（问不到就退回「你让我留意的这件事——＜原文＞」）→ 发出去 →
`brain.promise_done(id)` 标记。

四处**刻意复用**而不是另起一套：

- 每天条数、免打扰、`/mute` 都走原来的 `blocked()`——承诺与任务通报是同一张嘴，分两套限流，
  「今天 6 条」就会被两边各数一半；
- 一轮最多 2 条（`PROMISE_PER_TICK`），被闸挡住就 `break`：免打扰/静音时一条都不发；
- 发之前在 Redis 占座（`wat:bot:promise:<id>`，600 秒），发失败释放座位——「发出去」与
  「标记 done」之间挂掉不会响两遍；
- `asked` 只在 `markDone()` 里加，不参与判定；`done` 就是「追问只问一次」的唯一依据。

真机（VPS `23:13`，`docker compose --profile bot build app` + `restart brain` 之后）：

```
brain http://brain:8080 | quiet True | limit 6        ← 夜里本来就在免打扰里
记一条（due_at 给的是过去）  201 {"dup":false,"row":{"id":"82724f5a","due_at":"…15:12:57Z"}}
到期列表  1
发言结果  {"sent": true, "detail": "brain"}
发的原话  「P3 那条到点了，准时弹到我手里，是承诺账本自己弹的，不是你发的。
          以后答应你的事，就这样到点来找你。」
之后      到期列表 0（已标记 done）
```

**两个验收时的坑**（写进 `bot-backlog.md` 第 14 条了）：
①`due_at` 留空 = 往后推 2 小时，验收时必须**显式给一个过去的时间**，否则「到期列表」当然是空的；
②同一件事重复记返回**原行**（`due_at` 以第一次为准），想改期只能先 `promise-done` 再记一条。

**观察边界**：夜里 `tick()` 整条链路被免打扰挡住是**对的**，所以「自动到点开口」只能在白天观察；
这一轮验的是同一个 `speak_promise()`，只把 `quiet` 一个条件放开，其余（条数、静音、Redis、
brain、NapCat）全是真的。

### P5 观察窗怎么读：`scripts/promise-stats.sh`（2026-10-31）

P5 的验收数字是「一周内她自己记了几条、兑现几条」，但这个数字有两个**完全不同的 0**，只看账本
分不出来：

- **工具一次都没被调用** → 触发不到：`promise` 不在她工具表里、纪律里没教它什么时候用、或者那几天
  真的没出现承诺。先查前两个，再翻 journal 原话确认第三个；
- **工具调用过但账本 0 条** → 她**问回去了**（「你说的是哪个报错？」）或被上限挡住。这不是失败：
  P2 的真机里歧义问法就是 4 轮、9393 ms、一条没记。

所以脚本同时数三样：账本里的写入/兑现/作废、journal 里的 `｜ 工具：promise(…)`、以及当前待办。

```bash
bash scripts/promise-stats.sh                 # 最近 7 天（北京时间）
SINCE_DAYS=30 bash scripts/promise-stats.sh   # 看一个月
```

两个前提，缺一个读数就是错的：

1. **必须在有 `brain/memory` 的那台机器上跑**（VPS 仓库根）。`brain/memory` 是 bind-mount、不入库，
   在开发机上跑只会得到「找不到账本」；本机也没有 bash（WSL 没装），别指望本地验；
2. **journal 的行格式是硬约定**：`- YYYY/MM/DD HH:MM [private:…] … ｜ 工具：promise(…)→ok`。工具审计
   靠 `｜ 工具：` 这一段，斜杠日期靠行首——写成 `YYYY-MM-DD` 会让「工具调用」一栏恒为 0（我第一版
   合成数据就这么踩了，假阴性）。

第一次真机读数（2026-10-30 夜，账本空）：合计全 0，结论「工具一次都没被调用」，`grep -c "promise("`
在 journal 里也是 0 —— 与「P2 的两次真机是探针写的、journal 已清」一致，这个 0 是诚实的，不是脚本坏了。

「误报」数不出来：脚本只能数计数，要人工看兑现时发的那几句话，是不是在编一件没发生过的事。

### 换窗：太长了自己换一段（插件侧 patch，2026-10-31，`648625b`）

插件线给了三处改动（`docs/patch-rotate-server.md`，在插件仓库），这里落地并真机验过。**为什么必须改
`server.mjs` 而不能只加个工具**：`bot-sessions.json` 只有 `brain/server.mjs` 一个读写方，每轮 `/ask` 成功后
都会把 session id 写回。插件里的工具在写回之前执行，自己删 key 会被同一轮的写回覆盖——**静默失效**，
和「改 `AGENTS.md` 被覆盖」「`chown` 没改对」是同一类坑。所以协议是：插件写要点进 `state.md` + 放标记，
`server.mjs` 在**写回之前**看见标记并跳过写回；标记格式只在插件 `src/rotate.js` 里定义，这里只调
`readMarker`/`clearMarker`，不自己解析 JSON（两边各写一份格式就是 §9.2 那个 `ORDER` 事故的同款）。

三处：①懒加载 `getRotateModule()`（读不到就打一行日志当没有，**换不成窗比聊天崩了好**）；②`ask()` 写回前
消费标记：`present` 就 `clearMarker` + `delete sessions[chat]` + 保存（`stale` 超过 10 分钟的当没有、照样写回）；
③`digest()` 成功后自动轮换——整理完记忆已落盘，是唯一可以安全丢上下文的时刻，只清映射、**不删会话文件**
（留着当审计），`probe*` 等诊断 key 保留。

真机读数（VPS，探针 key `probe:rot1`，不碰真人映射）：

```
放标记      true 要点记进 state.md 了，换窗标记也放好了：这一轮说完，下一句就是新的一段。
state.md    - 2026-10-30 换窗前记下：ROTATEPROBE 换窗协议验证
/ask        {"ok":true,"reply":"好","ms":2304}
日志        [rotate] probe:rot1 换窗：要点已进 state.md，下一轮新会话
映射        0（该 key 已删）        标记        无残留
下一轮      probe:rot1 → session-cc9cba1f…（新建，不是原来的 0375262b…）
```

**降级也验过**（把 `rotate.js` 临时挪走、重启、再发一条）：聊天照常回，日志是
`[rotate] 换窗模块读不了，这一轮不换： Cannot find module '…/src/rotate.js' imported from /brain/server.mjs`，
文件随后放回（6374 B）。回归：`GET /memory` 仍 `{"ok":true,"missing":[],...}`。

探针痕迹已清：`state.md` 里 `ROTATEPROBE` 那行、`journal` 里 `probe:rot1` 的行都删了（`sed -i` 后 `grep -c` = 0）。

两件**没做**，写在这里免得当成 bug：①「整理之后自动轮换」那一半只有代码，没跑真 digest（要等她自己每天
那一次整理写下 `DIGEST ok` 才会发生，`dropped > 0` 才有日志）；②会话文件会线性变大——现在
`sessions/--brain--/` 已 64 个会话、7.0 MB，`scripts/prune-sessions.sh` 还没写（旧会话不删不影响正确性，只占磁盘）。

**P4 剩下那一半（只问一次）的真机验收**（2026-10-31 00:2x，`/tmp/probe_p4_followup.py`）：

```
记下追问: 201 0d3cd7b4 | 到期: 2026-10-30T15:26:20Z
到期列表里有它: 1
第一次: {"sent": true, "detail": "brain"}
  说的: 「P4 那条追问也到点弹出来了。不过这个「方案」我手上没正文，是验收串吧？真有要我追的，你直说一句，我记着。」
账本: {"id": "0d3cd7b4", "kind": "followup", "asked": 1, "done": true, "done_at": "…15:26:56.741Z"}
第二次: {"sent": false, "detail": "这条刚发过"}      ← 10 分钟占座挡的
还在到期列表里吗: 0
```

`asked=1` + `done=true` + 第二次被挡，三件事同时成立才算「只问一次」成立；只验第一条会漏掉
「问完还算没完」那一半。验收留下的行已 `rm -f brain/memory/promises.jsonl` 清掉（账本不入库，
留着会污染 P5 的计数），清完 `promise-stats.sh` 回到 `合计全 0`，冒烟 `PASS 1027`。

**「同一件事」不能比字符串（2026-11-07，`4e41f86`）**：`add()` 原来是 `r.matter === text`，
换个说法就是新的一条。真机上后果很实在——19:38 和 19:39 连着发了两句几乎一样的追问（指同一趟
4 号线去仙林湖），账本里还并排躺着两条 pending 承诺 `ec4bd46e`/`4f8a3514`，周日会各提醒一次。
改成 `similar()`：`norm()` 去掉空白与标点后比 bigram 重合率，`>= 0.6` 算同一件事，**长度 < 6 字的
不参与模糊匹配**（免得「谢谢」吞掉「谢了」）。自检补了三条（改标点仍算一条、不同的事不算、
不同的人不互相吞）。清理证据：`ec4bd46e`「…让他发照片」留下，`4f8a3514` 走
`brain.promise_done("4f8a3514")` 标成 `done=true`，之后 `due now: []`、`grep -c 4f8a3514` = 1。

### 白名单拆两套：私聊看人、群聊看群（群聊 A 批 #2，2026-10-31）

原来 `bot_onebot.allowed()` 一句话管两种场景：**先要求来人在 `BOT_ALLOWED_QQ` 里，群聊再要求群号在
`BOT_ALLOWED_GROUPS` 里且 @ 了她**。后果是群聊被卡成「只有你一个人能 @ 她」，那不叫群聊；反过来
把 `BOT_ALLOWED_GROUPS` 留空又等于「任何群都能 @ 她」（旧代码里 `groups` 为空就跳过了群号判断）。
两条都不对，干脆拆成两个函数：

```python
allowed_private(ev, allowed_qq)     # 只认人，空 = 谁都不认
allowed_group(ev, allowed_groups)   # 只认群 + 必须 @ 她，不看是谁说的
allowed(ev, allowed_qq, allowed_groups)  # 按 kind 分发，签名不变
```

三个决定与理由：

1. **群聊不看人**——群成员不受白名单控制，按人卡就没有群聊；代价是「群里 @ 一下就花一次钱」，
   所以群聊另有限速（`BOT_CHAT_RATE_SECONDS`，默认 5 秒）。
2. **`BOT_ALLOWED_GROUPS` 留空 = 哪个群都不理**（默认全关）。这不是保守，是因为「不看人」之后
   把默认值做成「任意群」等于「她被人拉进任何群、有人 @ 一下就跟人聊起来」。
3. **@ 她的要求留着**——群消息不带 @ 就每句都插嘴，是封号风险最高的形态；B 批 #7 会用「投递过滤」
   把这条换掉，在那之前它是唯一的护栏。

`.env.example` 两段的注释同步改了两套语义；冒烟加了五条（群里别人 @ 她照样响应、群白名单留空全关、
私聊不受群白名单影响、逗号空格要 trim），本地 `PASS 1040 checks`。

### 群聊的两块地基：醒着多久（#6）、谁才值得投（#7，骨架）（2026-10-31，`67dbb53`）

**#6 醒着状态**（`app/group_state.py`）：群里有人叫她，这个群就醒 `group.awakeSeconds` 秒
（出厂 600，夹在 60–7200，写在人格包 `group` 段里）。三件事：

- **状态在 Redis**（`wat:bot:awake:<gid>`，`setex` 自己过期），不建表——这是「刚才还在聊」的
  临时态，重启丢了下次被叫就回来；
- **按群记不按人**：按人记等于「张三说完李四再说话她不理」，那是私聊的形状；
- **读不到包 / Redis 不在都退回「必须 @」那一侧**——失败方向必须是少说话。

`/persona` 为此多吐一个 `group`（`resolved.numbers.group`）：app 看不见 `brain/persona/pack.json`
（只挂了 `./config` 与 `./workspaces`），所以数值必须由 brain 带出来；解析与出厂值仍在插件里，
**不要为了一个整数在两边各写一份 pack 解析**。

**#6 `group` 目前是出厂默认，`pack.json` 里没有这一段（2026-10-31 复核）。** `/persona` 返回的
`{awakeSeconds:600, groupPerDay:3, maxDelta:2}` 来自插件里的 `DEFAULT_PACK`，**不是文件内容**。要改全局
默认就改 `DEFAULT_PACK`（改插件、发版）；要按时段/按群区分得另做 `groups.<gid>` 覆盖表，`pack.json`
是全局单例、装不下这件事。

这三句里有两句比 `group` 本身更值得记：

- **`/persona` 返回的是「有效值」，不是文件内容**——这是这个接口的通用陷阱：任何没写进 `pack.json`
  的键（现在的 `group`、将来别的）都会以出厂值出现，看接口的人很容易以为「文件里就是这样」。
  （两边职责没变：数值只有插件一处解析，app 只是消费它；见上一条。）
- **改全局默认的位置是 `DEFAULT_PACK`，不是文件**——先改文件再发现「毫无效果」是常见弯路；而
  `pack.json` 里原本没有这个键时，往里写等于**新建**一个键，行为会从默认值突然跳到你写的值，
  且没人知道为什么变了。
- 分组配置是**覆盖表**（`groups.<gid>`），不是这个全局段——309 人的班群与 2 人的 workers 群不该共用
  一个额度。**但现在不设计它**，等真有第二个群再说；这句话的作用只是防止有人把一个全局段误当成
  「已经能分组配」。

写的时候顺带记住一个坑：`validatePack` 校验的是整包，**任何一个键写坏都会让整包回落到出厂值**
（`proactive.perDay` 会从 6 回到 10），所以往 `pack.json` 加 `group` 段之前，先把三个数写对。

**#7 投递过滤（骨架，`app/group_gate.py`）**：判在进 `/ask` **之前**——不投递 = 不进历史、不花一分钱。
这是过滤不是限速：限速是「她听见了但不理」，过滤是「她压根没听见」。

| 放行条件 | 理由 |
|---|---|
| `at_bot` | 点名，最明确 |
| 带 `reply` 段 | 有人在用回复接话，沉默像是听不懂（拿不到被引用的是谁说的，宁可多答一句） |
| 大名「妲霏雨」或任何人的叫法出现 | 叫名字等价于点名 |
| 醒着 + 带问句 | 刚被叫过的窗口里，问句算接着说；窗口外不问不答 |

叫法映射走 `GET /aliases`（`brain/server.mjs`）：**解析格式只在插件 `src/aliases.js` 的
`readAliases` 里定义**，这里懒加载调它；模块还没导出就回 `{present:false, rows:{}}`，
过滤退化成「只认 @、引用与大名」——保守的一边。已知近似：中文无空格，「老张飞起来了」现在会被
当成在叫「老张」，精确版等插件把 `matchesAlias` 也导出（两边各写一份匹配就是 ORDER 事故同款）。

还没做的：真群里端到端（`BOT_ALLOWED_GROUPS` 现在为空，没有白名单群）；`#8` 群里 @ 回去与
表情/图片策略；`#9` 群聊额度（建议独立池 3 条/天，别吃私聊那 6 条）。

**#12 会话文件会自己修剪（2026-10-31，`scripts/prune-sessions.sh` + cron 03:45）**

先纠正形状：会话**不是平铺的 `.jsonl`**，而是 `sessions/--brain--/session-<uuid>/` 一个会话一个目录，
里面 `session.lock`（0 B）+ `session.v4.jsonl.zstd`（约 51 KB）。`/ask` 每条消息先 spawn 一个 dsh、
成功后把 session id 写回 `bot-sessions.json`，所以换窗、探针、清映射之后目录只会越攒越多：
2026-10-31 实测 **82 个 / 9.4 MB**。它们只是历史——记忆在 `memory/`，删了不丢人设、不丢档案。

三条护栏（缺一条就会删掉正在用的会话）：

| 护栏 | 值 | 为什么 |
|---|---|---|
| 映射里指着的 id 不删 | `mapped.has(name)` | 它还指着下一次 `--session-id` |
| 目录里最新文件 mtime < 2 小时不删 | `PRUNE_MIN_AGE_MIN=120` | `/ask` 是先 spawn 再写回映射，中间那段删了就删了活的 |
| digest 10 分钟内跑过就整体跳过 | `PRUNE_DIGEST_GUARD=600` | 整理本身在读写记忆，别在这时候动文件 |

真机读数：干跑 `{"total":82,"deleted":66,"kept":16,"mapped_kept":2,"fresh_kept":14,"mb":6.5,"dry":true}`
→ 真跑同数字 → **82 → 16 个目录、9.4 MB → 2.3 MB**，映射里两段会话都在；删完真发一句
「修剪之后还认得我吗」，她回「认得。王谦，喝咖啡只喝冰美式不加糖。剪掉的是自检、戳一戳那些流水，
这些没动。」——**记忆不在会话文件里**，这句是这条设计的现场验证。

两个只在真机上出现的坑：①`DRY=1 docker compose exec ...` **传不进容器**（`exec` 不转发宿主任意
环境变量），干跑会静默变成真删；参数必须走 argv（`node -e '<script>' "$DRY" "$MIN_AGE_MIN"`）。
②`Out-File -Encoding ascii` 写的 `.sh` 是 CRLF，远端 `bash` 报 `$'\r': command not found`；
远端脚本一律本地拼好 base64 后 `ssh "echo <b64> | base64 -d > /root/x.sh && bash /root/x.sh"`。

### 群里的工具台账：纪律守没守住，靠数不靠感觉（2026-10-31，`scripts/group-tool-audit.sh`）
背景不是「我们想统计」，是**有一条纪律没有硬边界**：2026-10-31 起，群里不许用 `bash` 现查机器参数
（那条规矩本身就是被一次实测逼出来的——群里问「这机器多少核」，她先读了 `facts.md` 没读到，一条
`bash(nproc; free -h; /proc/meminfo)` 就把参数背了一遍）。硬边界要做的话得给群聊叠一层
`dsh --patch` 拿掉 `tool-bash`/`tool-pwsh`/`tool-fs`（约 1 小时首次），所以先记账再决定。

这个脚本对「已经放权给她的能力」**零影响**，可以放心加：只读 `brain/memory/journal/*.md` 里
每条回复末尾的 `工具：…` 段，按 chat 前缀（`group:` / `private:` / `system`）分类计数，
群里出现 `bash/pwsh/write/edit` 就打印并**退出码 1**。它不写 journal、不碰 Redis、不改 prompt、
不改 spawn 参数、不改任何 profile——她甚至不知道它存在。

```bash
bash scripts/group-tool-audit.sh                 # 默认最近 7 天
SINCE_DAYS=1 bash scripts/group-tool-audit.sh    # 只看今天
AFTER=12:11 bash scripts/group-tool-audit.sh     # 只看「规矩生效之后」
bash scripts/group-tool-audit.sh --json          # 给别的东西吃
```

窗口按**行内日期**算，不按文件 mtime（journal 按月一个文件，按 mtime 筛等于「整月」，`SINCE_DAYS=1`
会报出 7 天前的数——第一版就这么错的，`78 条 / 1 天` vs `363 条 / 7 天` 是修好之后的对照）。

头条读数（2026-10-31 首次跑，7 天窗口 `363 条回复：群 3 / 私聊 358 / 系统 2`）：

| 分类 | 工具 |
|---|---|
| `group` | `read×6`、`bash×1` |
| `private` | `read×38`、`bash×14`、`read_image×6`、`mcp__wat__health×2`、`glob×1`、`mcp__wat__schedules×1` |

那唯一一次群里的 `bash` 是 `11:41`（`bash({"command":"ls /brain/memory/people/ 2>/dev/null"})`，
规矩生效**之前**的现场）。切成两段就干净了：

```
AFTER=12:11 → 群 1 条、group read×1，结论「纪律守住了」，退出码 0
BEFORE=12:11 → 报那次越界，退出码 1
```

判据（一周后再读，别提前改主意）：群里 `bash/pwsh/write/edit` **0 次** → 纪律够用，不上硬边界；
**≥1 次**（哪怕只是试一下）或任何一次私事泄漏 → 上 `--patch` 那层。注意那条硬边界只是「半条」：
拿掉 `bash`/`fs` 之后 `read`/`grep`/`glob` 还在，`facts.md` 与 `state.md` 仍读得到——真正堵住私事的
是注入层（`facts.public.md` 分级 与 `state.md` 的 `groupHidden`），台账只负责告诉你纪律有没有漏。

### 大名也交给插件判：`group_gate` 的双轨收掉了（2026-10-31，`7bf02d7`）

在那之前 `app/group_gate.py` 是双轨：**大名**在本地 `BIG_NAME in text`，**叫法**问插件的
`POST /alias-match`。双轨是暂时的（当时插件还没导出 `matchesAlias`），代价是同一件
「这句话是不是在叫她」被两条规则判，且本地那条没有任何边界——「妲霏雨飞起来了」会被当成点名。

现在大名作为一个**叫法**一起发过去（`names = [BIG_NAME] + 所有人的叫法`），判定只有插件一处：

```
妲霏雨你在吗   → hits ["妲霏雨"]
妲霏雨飞起来了 → hits []          ← 与「老张飞起来了」同一套边界规则
今天中午吃什么 → 不投递（not-called）
```

`app/brain.py` 的 `alias_matches` 顺手把两种「空」分开：**`[]` = 问过了，没人叫她；`None` = 没问到**
（连不上 / 503 / `ok:false`）。分不开的后果是把「少说话」做成「聋掉」——brain 一挂，谁叫她都不理。
所以 `None` 时退回本地那一句 `BIG_NAME in text`，并记一行日志（只记第一次，免得刷屏）。

真机上有一个必须记住的顺序：**装/换插件之后一定要 `restart brain`**。`getAliasModule()` 是
三态缓存（`null` 没试 / `false` 失败 / 对象可用），插件在跑之前被问过一次就会把 `false` 缓住，
表现是 `/alias-match` 一直 503、而 `readAliases` 早就装好了（这次就是这么发现的：restart 前后
同一个端点一个 503 一个正常）。

## 人格八轴：现在全 0.5（P11 之后的形状）

`brain/persona/pack.json` 的 `traits` 是 **8 轴**（P7 时只有 4 轴，`humor/volatility/formality/
curiosity` 是 P11 加的），2026-10-31 复核全为 `0.5`，`/persona` 读回来也是八个键：

```
{"verbosity":0.5,"warmth":0.5,"pride":0.5,"jealousy":0.5,
 "humor":0.5,"volatility":0.5,"formality":0.5,"curiosity":0.5}
```

八轴是「倾向」不是形容词，`renderTraits` 把每一轴映射成一句可执行的行为指令，**0.35–0.65 是死区**
（不输出任何指令）——所以全 0.5 的意思就是「这一版先不加人格指令」，等她有真实行为样本再逐轴调。
调的时候记住 `validatePack` 校验整包：**任何一个键写坏，整包回落出厂值**（`proactive.perDay` 会从 6 回 10）。


## bot 优化批：先看得见，再快一点（2026-11-02，`cc8cdbe`）

用户给的顺序是「先 D 都做了，然后 A1 → A2 → B1 → A3 → C3 → C4 → B2 → B3」。全是 bot 侧，
**一条都没碰插件与它那几条契约**（`/persona`、`/aliases`、`/alias-match`、`factsFileOf`、`ledger`、`rotate`）。

### 这一批解决的问题是「坏了没人知道」

| 现象 | 原来 | 现在 |
| --- | --- | --- |
| 延迟样本 | 只写容器日志，主机一重启容器重建就清零（真机上 7 天样本全丢，G4 判据那几天等于没测） | A1：同时追加 `memory/timing.jsonl`（超 2MB 轮转 `.1`）；A2：`scripts/timing-summary.sh` 读它、日志只兜底，输出头一行标「数据源」 |
| 大图 | 原图 base64 上传，体积再 +33%，一张 3.7 MB 截图等于 5 MB 上行 | B1：进 inbox 前缩到 1024 宽、JPEG q4（ffmpeg 在 brain 镜像里本来就有；`<400KB` 与 gif 跳过） |
| 语音两条腿 | `/health` 里没有 `stt`/`gsv`；STT 挂了只剩「她听不了」，千夏挂了只剩微软音色，两种都不报错 | A3：两个组件进 `/health`；C4：启动后台预热千夏（不预热＝第一条语音等 46 秒模型加载） |
| 掉线期间的消息 | 静默丢 | C3：恢复那一刻补一句「刚才你发的我多半没收到（NapCat 不落地、QQ 也不重投），要紧的话再说一遍」 |
| 群里能力 | 发图/语音固定关，历史轮次与私聊同档 | D1/D2：`BOT_GROUP_IMAGES` / `BOT_GROUP_VOICE` 两个开关（**默认关**：群里发图发语音是表演不是回话）；D3：群聊 `GROUP_TURNS=5` |
| 面板看不见成本 | `/api/monitor` 只有闸门数值 | D4：`/timing?days=N` + `monitor.today`，按 `group:`/`proactive:`/私聊分档给当日 token 与 P50/P95。**费用故意不在 brain 算**：大脑直连厂商，网关账本没有这一路，硬编码单价等于把模型名搬进代码 |
| 开场读一堆文件 | 每轮读 `voice/memory/state/facts/people` 五份，每多一个工具轮 ≈ +1 秒 | B2：`promptLine` 分两句——「先读」只留 AGENTS.md、voice.md 与人档案，「要用的时候再读」放 memory.md（写记忆时）与 state.md（想知道自己在做什么时） |

### 真机读数（VPS `115.29.8.53`，`7354913`）

```
/health        status ok, 15 个组件（新加）
  stt   {'ok': True, 'detail': '在，模型已进内存'}
  gsv   {'ok': True, 'detail': '在，模型已加载'}
app 日志        INFO: 千夏预热完成（第一条语音不用再等模型加载）
timing.jsonl    {"ts":1793616808184,"chat":"private:100000000","kind":"private","spawn":2,"boot":1083,
                 "first":2540,"total":2598,"rounds":1,"chars":13,"imgs":0,"tools":[],"in":1979,"out":98,"cache":23936}
/timing?days=1  {"ok":true,"n":1,"by_kind":{"private":{"n":1,"in":1979,"out":98,"cache":23936,"p50_ms":2598,"p95_ms":2598}}}
timing-summary  窗口 7d（数据源：timing.jsonl），共 1 条 → 纯文字 P50 2.60s / boot 1.08s（n=1，判据仍「样本不足」）
缩图            2000x1500 PNG 3,734,902 B → -small.jpg 511,867 B（shrunk=true，原图保留）
群开关          IMAGES=[] VOICE=[] TURNS=[5] CHARS=[25]（默认关、25 字上限）
冒烟            PASS 1170 checks, 4 templates
```

### 这一批的两个坑

1. **`.env` 里写着 50 会压过 compose 默认**：B3 把默认改成 25 之后，VPS `.env` 那份还是
   `BOT_VOICE_MAX_CHARS=50`，实测容器里读到的仍是 50。改默认值时要同时改 `.env.example`
   **和线上 `.env`**（这次备份在 `/root/env.bak-voice25-*`）。
2. **断言别写死模板字面量的渲染结果**：我给 B1 写的冒烟断言是
   `"scale='min(1024,iw)'" in 源码`，而源码里是 `` scale=`min(${IMAGE_MAX_SIDE},iw)`: -2 ``，
   于是唯一一条红是我自己的断言。改成查常量与调用（`IMAGE_MAX_SIDE = 1024`、`'-vf'`、
   `execFileP('ffmpeg'`）——**断言要查「代码声明了什么」，不是「渲染后长什么样」**。

### 还没做（按用户排序里剩下的）

`B2` 的第二层（给群聊换一套没有 `bash`/`write` 的 `--patch` 覆盖层）仍要看
`scripts/group-tool-audit.sh` 一周读数再定；流式首块仍推迟；`BOT_VOICE_MAX_CHARS` 到底 25
还是 20 要等真听过几条再定。

## 系统内容只在活跃态可谈（2026-11-03，`0482164`）

用户的要求：**与她有关的系统提示做成「隐藏式」**——只有他用口令解锁之后的十分钟里能查、能谈，
其他时候不出现、也不主动推送。拍板的取舍是 (a) 告警保留但脱敏 + 任务推送关 + 解锁 10 分钟
（同一个窗口也把「能发命令」的时长从 30 分钟缩到 10 分钟）。

### 能硬的一条，和为什么必须搬文件

- **注入层能硬**：`brain/persona-wiring.mjs` 是开场指令的唯一来源，给条目加 `systemOnly: true`，
  `promptLine` 在未解锁时把它们过滤掉 → **路径根本不出现**，她连「去读哪个文件」都不知道。
  现在是 `memory/state.md` 与 `memory/facts.system.md` 两条。
- **`facts.md` 的内容藏不住**：它由**插件**每轮注入（私聊，预算 500 字符），我们过滤不掉。
  所以系统行必须**搬出** `facts.md`：`## 机器` 与 `## 项目` 两节移进 `memory/facts.system.md`
  （4842 B），`facts.md` 只留 `## 人` 与 `## 约定`（1072 B）。这是整个需求里唯一「必须先动数据」的地方。
- **检索层只能软**：`/docs`、`brain/knowledge/`、`bash`（`nproc`/`free`）她照样翻得到、量得出。
  真硬边界要给群聊/未解锁换一套没有 `bash`/`read` 的 `--patch` 覆盖层（约 1 小时 + 维护），
  这一版没做，写进 `docs/plan-system-hidden.md` 的「诚实边界」。

### 四处接线

| 位置 | 改了什么 |
| --- | --- |
| `app/bot_chat.py` | `DEFAULT_UNLOCK_MINUTES 30 → 10`；`reply()` 用 `gate(chat)` 算出 `unlocked` 传给 `brain.ask` |
| `app/brain.py` + `brain/server.mjs` | `/ask` 收 `unlocked`（只认 `true`/`1`/`"true"`，字符串 `"false"` 不许打开）；未解锁补一句「不要说系统细节，也不要去翻 `/docs`」 |
| `brain/AGENTS.md` | 「有人问项目」与「环境事实」两节改成「解锁后才给」，并留两条与秘密无关的常驻事实（可写范围、能上网） |
| `scripts/healthcheck.sh` | DEGRADED 的 QQ 正文脱敏成「N 个组件不通，去面板看」，**完整原因（含隧道命令）只进日志与 `/health`** |
| `app/proactive.py` | 任务落地推送默认关（`BOT_PROACTIVE_TASKS` 留空=关），关着也推进水位，免得重新打开时补发积压 |

### 验收（真机三步）

1. 未解锁私聊问「项目现在什么情况」→ 只回「这个要口令解锁我才说」，工具行里没有 `read`/`docs`；
2. 发二级口令（默认「执行」）解锁 → 同一句能正常答，且能引用 `/docs` 的说法；
3. `redis-cli del wat:bot:gate:private:100000000` 模拟过期 → 再问又回到「不说」。

冒烟另有 9 条断言（`systemOnly` 在表里、`promptLine` 收 `unlocked`、`server.mjs` 真的把
`unlocked` 传进 `promptLine`、`bot_chat` 真的用 `gate()`、`DEFAULT_UNLOCK_MINUTES = 10`、
`facts.system.md` 在表里、任务推送开关的函数与水位推进）。

### 两个容易忘的事实

- `memory/facts.system.md` **不归插件读**：插件只认 `memory/facts.md` 与 `memory/facts.public.md`。
  谁要是把 `facts.system.md` 并进 facts 注入，这条隐藏就白做了。
- 装/换插件之后**必须 `restart brain`**：`getAliasModule()`/`getPackModule()` 是三态缓存
  （`null` 没试 / `false` 失败），插件在跑之前被问过就会把 `false` 记住。
- **`install-to-brain.ps1` 的 `-NoRestart` 已改名 `-DeferRestart`**（2026-11-04，插件仓库
  `8d13d4e`）。旧名字现在直接报 `找不到与参数名称 'NoRestart' 匹配的参数`，**故意不保留别名**：
  那个名字读起来像「不用重启」，而真相是 `server.mjs` 那半边（`pack`/`aliases`/`ledger`/`rotate`
  四个动态 import）会一直是旧缓存。脚本输出也一并从 `RESTART_SKIPPED` 改成 `RESTART_DEFERRED`，
  并在 defer 分支多打一行中文提醒——**有脚本 grep 旧字符串的记得跟着改**。

  | 改了什么 | 要不要 `restart brain` |
  |---|---|
  | 插件 `src/*.js`（`install-to-brain.ps1` 装） | **要**（聊天那条路下一条消息就是新码，但宿主端点还是旧缓存） |
  | `brain/server.mjs` | 要 |
  | `brain/persona/*.md`、`pack.json`、`people.seed.json` | 不用，每轮现读 |

## 在 QQ 里建任务（B1，2026-11-04，`288d20d`）

人在 QQ 里说「帮我跑一下 X」，现在能直接建成队列里的任务，不用再开面板点按钮。
六期方案与评审后的顺序见 [`plan-task-agent.md`](plan-task-agent.md)。

**三条闸（都在创建之前挡，挡下来回人话）**

| 闸 | 默认 | 环境变量 | 为什么 |
|---|---|---|---|
| 24 小时建几个 | 5 | `BOT_TASK_DAILY` | 按**滚动 24 小时**数，不按自然日——跨零点连建 5+5，按自然日的限额等于没有限额 |
| 单任务预算 | $25 | `BOT_TASK_BUDGET_CAP` | 取 25 不是 5：`default.yaml`/`kaggle.yaml` 都是 $20，卡在 5 会让默认模板一句话都建不出来，那种闸最后只会被整条关掉 |
| 队列深度 | 20 | `BOT_TASK_QUEUE_MAX` | 建进去只会排更久，还会把「为什么这么慢」变成谜 |

**入口与分流**：`main.py` 在 `bot_chat.route()` **之前**调 `tasks_entry.handle()`。
理由写在那一行注释里——「确认」在 `route()` 眼里是聊天，会去问模型「确认什么」，
白花一次钱还答不到点上。`/new` 同时进了 `WRITE_COMMANDS`：建任务会花钱、会占队列，
它比「批准」更需要先解锁。

**确认卡**：自然语言入口一律先回卡（4 位短码、15 分钟有效、同一标题 30 分钟内
幂等）。显式 `/new` 不走卡——人已经打了斜杠，再确认一遍就是走过场。群里一律
「请私聊」：群里只做只读的事。

**真机读数（VPS `288d20d`，`/new ping B1 真机验收`）**

- 任务 `#382` 落库：`created_by = qq:100000000`、`stage = goal`、`budget_usd = 0.05`，
  事件 `task.created` → `budget.key` → `stage.start` → `sandbox.run` → `llm.call` → `stage.pass`，
  20 秒内 `done`、花费 `$0.0001`。
- 同一句再发一次 → `这个标题刚建过（#382），没重复建。`
- 自然语言「帮我跑一下 …」 → 卡片 `回「确认 9740」就建；15 分钟内有效。`；
  手动塞一张 `ping` 的卡再「确认 ab12」 → 建出 `#383`，再确认一次 → `没有待确认的任务`。
- 未解锁 → `建任务要先解锁…`；群里 → `建任务请私聊我`。
- 第一阶段的推送在 `worker` 里（`position == 0` 才发），当时 NapCat 没登录，
  `tell()` 静默失败——这就是 B2 要补的「送达」问题，和 `#10` 同源。

**冒烟**：新增 B1 一节 13 条，**db 全部打桩、假 Redis，不打真库也不真建任务**
（冒烟要能在任何一台机器上无副作用地跑）。VPS 上 `PASS 1222 checks`。

## 审批不用再记任务号（B4，2026-11-04）

B1 之后人能在 QQ 里建任务，但「批」还要求他记住 `#58`。这一期把它压到两步以内：

| 怎么批 | 例子 | 为什么这么设计 |
|---|---|---|
| 任务号 | `/approve 382` | 老路径保留，面板上看到的号能直接用 |
| **4 位短码** | `/approve 9203` | 群里念得出来；码由「任务号 + 卡在哪个审批」派生，不存状态 |
| **引用那条提醒** | 引用「任务 #383 …」再回「批准」 | 提醒已经在他眼前了，再让他抄一遍号是多余的 |

**短码里必须至少有一个字母**：`382:budget_stop` 的 sha1 前四位正好是 `9203`，
全数字会被 `_pick()` 当成任务号 9203 —— 那种「偶尔批错任务」的 bug 最难查。
所以全数字的哈希要再撒一次盐（`approval_code` 里那个 `for salt in range(8)`）。

**只有一个在等时可以直接批**；有两个在等又没说批哪个，**必须把短码列出来让他挑**，
不许默认挑第一个——默认挑错就是批错任务，那是这一期最贵的错误。

**48 小时后提醒一次，但绝不替他驳回**（`app/approval_remind.py` + 宿主 cron
`/etc/cron.d/wat-approval-remind`，09–23 点每小时）：

- 驳回会烧掉已经跑完的阶段（钱花了、沙箱删了），而「没看手机」和「不同意」是两件事。
  所以这里只做一件事：把「还在等」再送到他手上，然后继续等。正文里写死
  「我不替你批，也不替你驳回」。
- **发不出去就不占坑**：24 小时的判据是 `GET` 那个键，写 key 只在发送成功之后。
  反过来（先占坑再发）会让 NapCat 掉线那天的提醒静默消失 24 小时。

**冒烟**：新增 B4 一节 19 条（短码稳定/换审批换码/纯数字要撒盐、引用与唯一在等、
24 小时不重复催、发送失败不占坑），VPS `PASS 1243 checks`。


| 文档 | 是什么 | 现在到哪 |
| [`target-agentification.md`](target-agentification.md) | 把「一个阶段一次模型调用」升级成「阶段内最多 N 轮、模型自己看/改/跑工具」，门禁仍在外面。四个前置件、工具三级白名单、四步实施与判据、三条铁律 | **A 步已上线（`d59ccf6`）但已关闭**：只读三工具 + 循环 + 模板 `tools:` + 每轮急停 + `stage.tool` 记账都在，`MAX_TOOL_ROUNDS=0` 让 `dev` 阶段回到单轮。**这条线不归 bot**，谁接就先定做 B 还是先测 §6 判据 |
| [`target-bot-brain.md`](target-bot-brain.md) | 把 bot 的脑子搬到 DSH headless：三层记忆（`brain/memory/*` 对应我们的 handoff／AGENTS／工程日志）、像人的六条行为（人格按「朋友」）、主动说话的三条触发与纪律、独立 key 与灰度开关 `BOT_BRAIN_URL` | **已跑通五步（M3.12）**：记忆、会话、灰度、降级、每日 `/digest` 归纳、主动说话、改名妲霏雨 + 只读 MCP 五工具 + 记忆回传脚本化（`scripts/pull-brain-memory.sh`）。**运行时记忆 `memory/`、`persona/` 不入库**，靠脚本快照/恢复 |
| [`target-bot-companion.md`](target-bot-companion.md) | **「像人」的需求文档**：九个真事痛点（P1 记得住靠会话残留、P5 回话 1.8–5.4 秒、P9 掉线是静默的…）、七条可验收目标（G1 重建后还记得 / G4 20 条人工评 / G7 掉线可见）、明确不做的事、六个待拍板 | **未开工**，且前提是「记忆与人格插件」先定形态（用户会专门设计） |

**两张都是目标不是待办**：看见了不等于要动手。已拍板的三条决定（记忆进 git、人格按朋友、要能主动说话）
写在 `target-bot-brain.md` 的开头，改决定就改那一段。

## 任务化六期收口（B1–B6，2026-11-04）

六期全部上线，顺序按「B1 → B4 → B2 → B3 → B5 → B6」，三处 refs 全等（origin / github / VPS）。
冒烟从 1222 涨到 **1288**（B1 13 条、B4 18 条、B2 20 条、B3 8 条、B5/B6 4 条）。

| 期 | 落地 | 真机读数 |
| --- | --- | --- |
| B1 `288d20d` | `app/tasks_entry.py` + `003_task_creator.sql`（`created_by`）+ `/new` 进 `WRITE_COMMANDS` | `/new ping …` → `任务 #382 已排队（ping，预算上限 $0.05）`；事件链 `task.created → stage.start → llm.call → stage.pass` |
| B4 `582b221` / `f780f10` | 短码（码里必有字母）、引用直接批、48 小时提醒一次、绝不替人驳回 | `已批准 #397（budget_stop）。`；提醒 `[{'id': 404, 'ok': True}]` 真送到私聊 |
| B2 `4adc615` | `app/task_push.py`：五类事件、去重 `task:stage:kind`、静默期攒着、终态照推 | 免打扰时段（22:4x）收到 `任务 #411「B2 真机推送验收」做完了。` |
| B3 `f61950b` / `ea84607` | `AGENTS.md` 教她现查 `mcp__wat__task/tasks/status`；`任务 411 怎么样了` 走聊天线 | 她回「411 完事了——…22:42 就跑完了，花了不到一分钱，也没卡审批」，工具行含 `mcp__wat__task`（9 轮 / 24 秒） |
| B5 `cc196ab` / `f0b5ac2` | `task.done` 带交付摘要（产物原文 ≤800 字） | `任务 #424…做完了。\n131 字符，finish_reason=stop，另带 1 个文件` |
| B6 `cc196ab` | `brain/persona/memory.md` 写清「任务级的东西不是记忆」 | 不用真机：这条是纪律，靠 `AGENTS.md` 与 `memory.md` 同时在场 |

三条只在真机上才暴露的坑：

1. **`/api/approvals` 要登录**（同面板），bot 只有 `X-Bot-Token` ⇒ 401 ⇒ 短码永远「认不出」。
   看着像码算错，其实是名单没拿到。`_awaiting()` 改成读 `db.waiting_tasks()`。
2. **「任务 411 怎么样了」原本被当成命令**（`ALIASES["任务"] = "tasks"`），她只会回一张列表。
   现在 `_ASKABLE = {"tasks"}`：带后续内容就走聊天线，光发「任务」仍是命令。
3. **`task.done` 事件本身不带 note**，交付摘要要从库里最后一条 `stage.pass` 的 payload 取。

还没做（写在这里，免得下次当成遗漏）：`PUT /api/task/{id}/brief` 决定不做（入队写死阶段与预算是刻意的）；
「发文件」没接（`bot_onebot` 还没有文件段）；B2 的「攒到 08:00 发一条汇总」目前只在**下一次真推**时带一句
「夜里还攒了 N 条」，没有独立的早间摘要。
## 花费按档看、任务失败自动重试一次（2026-11-05，`e847663`）

两件事都不碰插件：只改 `app/*` 与读我们自己 brain 的 `/timing`。

**一、`/cost` 下面多一行按档明细**

```
今天 $0.0000 / 日上限 $2.0000，剩 $2.0000
累计 $0.7660
按档（今天）：私聊 19 句 173.9k 输入 / 12.4k 输出，中位 5.1 秒
```

数据源是 `brain/memory/timing.jsonl`（A1 落盘的那份，`/timing?days=1`）。

**钱和 token 必须分开报**，这不是排版：钱来自网关账本（只记流水线任务），
token 来自大脑（`/ask` 直连厂商，网关看不到）。所以「今天 $0.0000 + 19 句对话」
不是矛盾，是两条腿各自的账。合成一个数会让人以为这些 token 只值 0 块钱。

**二、任务失败自动重试一次**

`worker._failed()` 里，`status == "fail"` 且三条同时成立才重试：

| 前提 | 判据 | 为什么 |
| --- | --- | --- |
| 还没试过 | `db.count_events(task_id, "task.retry") < RETRY_MAX`（`TASK_RETRY_MAX`，默认 1） | 第一次多半是偶发（网关抽风、扫描超时），第二次还失败是流水线本身的毛病 |
| 还有钱 | `budget_usd - spent_usd - 本次花费 > 0` | 重试用的是同一个预算，没钱就不该自动烧 |
| 没人急停 | `kill.stop_reason(task_id, stage)` 为空 | 人喊停之后自动重启是最吓人的行为 |

`need_human` / `error` **不重试**——那两类重跑也修不出来，照旧停在原地等人。

真机读数（`/tmp/probe_retry.py`，建一个 ping 任务、让它失败两次）：

```
{"第一次返回": "fail", "任务状态": "queued", "阶段": "goal", "重试次数": 1,
 "最近事件": ["stage.fail", "error", "task.retry"]}
{"第二次返回": "fail", "任务状态": "failed", "重试次数": 1}
```

一个必须注意的配套：`task_push` 的去重键原来只有 `(任务, 阶段, 类别)`，
不加「第几次」的话，**第二次也就是真正的失败会被去重键吞掉**，人只会看到
「我自动重试一次」。现在键尾带 `:r{attempt}`，并新增 `task.retry` 类别。

冒烟 1313（新增 12 条）。
## 群里的图与语音：在 QQ 里授权一次，就一直开着（2026-11-05，`7aa25c5`）

需求是两句话：**开一次之后不关就一直开着**；**授权动作也要在 QQ 里做**（改 `.env` 重建容器
那条路现实中没人走）。落地方式：

- 开关落库 `group_settings`（一行一个群，没有行 = 关），**不设 TTL**——只有「授权/活跃态」
  是 10 分钟，配置本身一直在。
- `BOT_GROUP_IMAGES` / `BOT_GROUP_VOICE` 从「唯一开关」退成**总闸**：留空听库里的、
  设 0 应急全关（表里写开也不发）、设 1 所有群都开。
- 授权只能**从私聊发起**：一级口令 → `/授权群 <群号>` → 6 位短码（Redis，10 分钟、
  单次、绑定群号+QQ）→ 群里发 `授权 <码>` → 换这个群 10 分钟的 `admin` 活跃态。
  群里直接输口令等于把钥匙贴在墙上，所以群里只收码。
- 三条命令要**一级口令**（`_GROUP_ADMIN_CMDS`）：群图 / 群语音 / 授权群——改的是
  「她能在哪个群、以什么形式说话」，和改二级口令同级。
- 群里语音另算每天 N 条（默认 3）：`wat:bot:groupvoice:<群>:<日期>`，**发出去才记账**，
  额度用完当天剩下的都打字。

真机读数与一条顺序坑（授权必须排在群聊聊天线之前，否则 `授权 DAJ6PP` 会被当闲聊问模型）
写在 `docs/plan-group-config.md` §6。冒烟 1337。

## 掉线的第二条腿、卡住了先说一句、交付文件与早报（2026-11-05）

一轮把欠账里能动手的都做完了，顺序按用户拍的 **A1 → A2 → A3 → B5 → B2 → A4**，
**插件一行没动**（`/persona`、`/aliases`、`/alias-match`、`factsFileOf`、`ledger`、`rotate` 全没碰）。

| 做了什么 | 关键位置 | 真机读数 |
| --- | --- | --- |
| A1 不经过 QQ 的告警送达 | `app/notify.py` 的 `webhook` 渠道 + `ALERT_WEBHOOK_URL`/`_STYLE` | 没配时那一行是 `skipped`（不是静默跳过）；配了个死端口 → `failed`，note 只有 `127.0.0.1`，**token 没进账本** |
| A2 Redis 落盘 | `docker-compose.yml` 的 `--appendonly yes` + `redis-data` 卷 | `set` → `restart redis` → `get` 还在；重启不再白送一天额度 |
| A3 卡住了先说一句 | `app/main.py` 的 `_late_reply()` + `bot_chat.is_failure()` | 先回「这条我一时没答上来…」，后台只补一次；**第一版接错了**：`reply()` 失败不抛异常，直接回一句话 |
| B5 交付文件 | `bot_onebot.upload_file()` + `db.task_docs()` + `task_push.handoff_zip()/send_handoff()` | `#492` 跑完后 `task-492-handoff.zip`（3787 字节，八份 DOC）真发到了私聊，NapCat 日志 `[文件发送中]` |
| B2 早间摘要 | `task_push.morning()` + `/etc/cron.d/wat-task-morning`（07:55） | 干跑一行；真发一次到 QQ；每人最多 5 行，等审批的点名卡在哪 |
| A4 少绕弯 | `brain/AGENTS.md` 的 B3 段「第一步就调工具」 | 锁着问「任务 492 怎么样了」→「这个要口令解锁我才说」（1 轮，符合 11-03 的规矩）；解锁后的轮次要等下一次真问才看得到 |

**这一轮踩的三个坑，都值得记**：

1. **同一个文件顶部缺 `import io`，两次栽在同一处**：A1/A2/A3 那节用 `io.open`、B5 那节用
   `io.BytesIO`，报的全是 `NameError: name 'io' is not defined`。教训不是「下次写 `_io3`」，
   而是**先在块首放一句 import，再写正文**。
2. **`--amend` 在共享工作树里会提交别人的暂存区**：一次 `git commit --amend` 把并行会话的
   9 个文件卷进了我的提交。重建提交（`reset --mixed` + `hash-object`/`update-index` 只放自己的）
   比 amend 安全。
3. **失败分支里用到的名字，静态检查和正常路径都看不出来**：`task_push.send_handoff()` 里
   `bot_onebot` 没 import、`log` 没定义——两条都是只有真走到失败分支才炸。冒烟里那条
   「zip 打不出来也要能收尾」的断言就是靠这个炸出来的。

## 飞书群机器人接上了（2026-11-07，`80b52e8`）

A1 那条「不经过 QQ 的送达路径」原来只有 `json`/`wecom`/`serverchan` 三种形状，飞书群机器人
的自定义机器人要求 `msg_type` + `content.text` 两层壳，于是加了一种 `feishu`：

| 点 | 做法 | 为什么 |
| --- | --- | --- |
| 消息体 | `{"msg_type":"text","content":{"text": text[:TEXT_LIMIT]}}` | 飞书不接受裸 `{"text": …}` |
| 加签 | `ALERT_WEBHOOK_SECRET` 非空时补 `timestamp`+`sign`，`sign = base64(hmac_sha256(key="{ts}\n{secret}", msg=""))` | 勾了「签名校验」的机器人不带这个直接被拒（`code=19021`） |
| 判成功 | **读响应体**，`code`（或 `StatusCode`）不在 `(0, None)` 就记 `failed`，note 写 `code=… 半句 msg` | 飞书**失败也回 HTTP 200**；只看状态码会把「没送到」记成 `sent`——和 NapCat 的 `retcode` 是同一个坑 |
| 不泄露 | note 只写 `urlsplit(url).hostname` | URL 里带 token，账本与日志都不许出现整条 |

真机三段读数（`notifications` 表，同一个自检告警打三次）：

```
id 131  skipped  没配 ALERT_WEBHOOK_URL
id 135  failed   open.feishu.cn HTTP 404
id 139  sent     open.feishu.cn HTTP 200
```

**两个只有真机才现形的坑**：

1. **把整条 URL 填进了模板的尖括号里**：`…/hook/<https://open.feishu.cn/…>` → 路径多了一层，
   飞书回 404。而 `notify.state()['webhook']` 这时仍然显示 `ok: True`，因为 `hostname` 还是
   `open.feishu.cn`——**`ok` 只说明「配了」，不说明「配对了」**；配错和配对的区别只出现在
   `notifications.note` 里。
2. **env 改了，容器不一定重建**：在终端敲 `ALERT_WEBHOOK_STYLE=feishu` 只是 shell 变量（没
   `export`、也没进 `.env`）；而 `docker compose up -d app` 在 compose 认为配置没变时只打印
   `Running`，**不会**把新 env 送进去。要看到 `Recreated` 才算换了环境，不行就加 `--force-recreate`。

现在 `enabled = ['web', 'qq', 'webhook']`：QQ 掉线时面板亮、QQ 在恢复那一刻补发、飞书群当场收到。
飞书这条是「即时那条」，QQ 那条是「恢复后的解释」。

## 她自己的表情卡片（第一批十张，2026-11-07，`44d7bf3`）

QQ 原生那 50 条表情是平台的语气，不是她的。这一批是我们自己的卡片，语料只有十张：
**无语／被夸／等我／好耶／摸鱼／救命／吃瓜／比心／不行／道歉**
（`config/stickers/*.png`，480×480 纯色卡 + 右下角水印，8–17 KB，
由 `scripts/make_stickers.py` 生成——**没有第三方素材**，所以版权这条不用纠结）。

检索抄的是 `Loping151/dsh-nekowhale-stickers`（Apache-2.0）的 `src/core/search.ts`，
但**没有装那个插件**：它 322 张素材是鲸鱼娘、skill 文案写着「你就是大肥鱼」，
装进这个人格包一定会串人格，`persona: neutral` 只是降级。抄的是三件事：

| 抄了什么 | 具体 | 为什么 |
| --- | --- | --- |
| 字段权重 | `name 6 / tags 5 / emotion 4 / text 4 / meme 3 / use 3 / en 2 / dir 2 / desc 1`，字段值等于查询词时 ×1.5 | 名字最准，描述最不准，这个顺序试出来是对的 |
| 中文回退 | 整词没命中 → bigram 重合率 ×0.8 | 「想摸鱼」能找到「摸鱼」，「上班好累」能找到「上班」 |
| 多词折扣 | `total × (命中词数/词数)²` | 一个常见词能把整句带偏，平方惩罚压得住 |

**我们自己的两条纪律比算法重要**：`resolve()` 先精确匹配 id/name，检索结果必须
`_score >= 5` **且严格大于第二名**才认（认错了比不发更糟）；清单里某张图丢了就跳过并 warn
（宁可少一张，也不要发出半截图）。

接线（这条链只要有一环错就静默失效）：

- `app/stickers.py`：读 `config/stickers.json`（按 mtime 缓存）、路径必须在 catalog 目录内、
  `segment()` 出 `{"type":"image","data":{"file":"base64://…"}}`；**gif 补 `sub_type: 1`**，
  否则 QQ 当普通图片显示。
- `app/bot_segments.py`：标记正则加 `图|sticker`，`[[图:摸鱼]]` → image 段，一条回复最多一张
  （`MAX_STICKERS = 1`），拼装顺序「引用 → 文字 → 表情 → 她的卡片 → 图片」。
- `app/brain.py` + `brain/server.mjs`：**brain 读不到 `config/`**，所以清单由
  `brain.ask(stickers=…)` 带过去，`brain` 拼成 `stickerNote`（「名字必须原样抄，认不出就别写」）。
- 真机：`bot_segments.build("这张叫摸鱼[[图:摸鱼]]")` → `['text','image']`、标记不进正文；
  真大脑那一轮她说「行吧，给你张图」+ `[[图:无语]]`——**她自己会挑**，不是我们替她选。

冒烟 `PASS 1431`（新增 18 条：清单十张且图都在、检索排序、精确解析、认不出为 None、
低于阈值不认、段是 base64、gif 带 sub_type、`[[图:…]]` 出图、认不出的算丢弃、一条最多一张、
app 传清单、brain 拼规矩）。

**这一批踩的两个坑**：①`brain.ask` 多一个形参，测试里 **10 处** `lambda/def` 桩全要跟着改，
否则降级分支会把 `TypeError` 吞掉、表现成「大脑没答上来」；②清单里存的是**绝对 `path`**
而不是原文的 `file` 字段，断言照着 JSON 写就会 `KeyError: 'file'`。

## 第二批：三个模板版 ＋ 表情台账（2026-11-07，`5413431`）

纯字卡只能表达情绪，表达不了「在想」「在」「偷懒」这三种姿态，所以这一批换了画法：
`scripts/make_stickers.py` 里多三套 `draw_*`，一张表说明区别。

| 名字（她就是照这个名字抄） | id | 画法 | 画面上是什么 | 什么时候用 |
| --- | --- | --- | --- | --- |
| 想 | `xiang` | `think` | 一朵云 ＋ 两个思考泡泡，字在云里 | 他问你怎么看，你确实要先想一想 |
| 举牌 | `jupai` | `sign` | 牌子上写「我在」，一个人举着 | 他叫你 / 问你在不在 |
| 摸鱼中 | `moyu-fish` | `fish` | 一条闭眼的鱼 ＋ 水波，字在上半 | 他也在摸鱼，或者你想拉他偷懒 |

- 模板版跟纯字卡在**清单里字段完全一样**（`id/name/emotion/tags/use/file`），只多一个 `template`
  标记画法；名字和画面上的字可以不同（`举牌` 画面写「我在」、`摸鱼中` 画面写「摸鱼」），
  因为 `name` 只是她抄写的钥匙，画面才是她要说的话。
- **名字必须互不重复**：第一批已有 `摸鱼`（纯字卡），所以模板版必须叫 `摸鱼中`，否则
  `resolve()` 的精确匹配会撞车。`app/stickers.py:load()` 只保留检索用得到的字段，
  `template` 会被丢掉——断言要直接读 `config/stickers.json`，别读 `load()` 的结果。
- 真机：一条模拟消息「发个举牌给我看看，就那个举着牌子的」→ 她只回 `[[图:举牌]]`，
  NapCat `19:56:03 发送 -> 私聊 (100000000) [图片]`，正文里没有多余的字。

**台账怎么读（`scripts/sticker-stats.sh`，只读）**：三个数字别混着看——

| 数字 | 从哪来 | 说明 |
| --- | --- | --- |
| 想发几次 | journal 里的 `[[图:名字]]` | 她说了要发什么；**journal 头是 `2026/11/7`，月日不补零**，正则要认一位数 |
| 丢了几条 | app 日志 `丢了 N 个消息标记` | 名字认不出、或一轮超过 `MAX_STICKERS` |
| 读不出图 | app 日志 `表情 … 读不出来` | 清单里有、磁盘上没了 |

窗口默认 7 天（`SINCE_DAYS=14` 可改）。注意 `docker logs --since` **只认小时**，
`7d` 会报 `failed to parse value as time or duration`。首跑读数：7 天 368 条对话、
想发 2 次（`无语` 1、`举牌` 1）、丢 0、读不出 0——也就是说**这两个都是我探针逼出来的，
她自己在真实对话里还没主动用过一张**，观察窗要接着看。

冒烟 `PASS 1434`（这一批 +3 条：清单十三张、三张模板各是各的画法、模板名能按名字解析）。

## 白名单能让她自己改（2026-11-08，`b15af2f`／`51a06ed`）

以前 `BOT_ALLOWED_QQ` / `BOT_ALLOWED_GROUPS` **只活在 `.env`**，三个地方直接读环境变量：
`app/main.py`（入站闸）、`app/notify.py`（告警推给谁）、`app/proactive.py`（主动开口找谁）。
加一个人或一个群的代价是 ssh 上机改文件 + `up -d`，而**重建 app 会把正在跑的任务判成
「进程重启中断」**——为了加个群赔一个任务，不对等。

现在两张名单落 `settings` 表（和 `INTAKE_ENABLED` 那几个开关同一套：**库优先、env 兜底**），
`app/whitelist.py` 是唯一读写口。改库不重启容器，下一次读就生效。

| 命令（**只能私聊**，还要一级管理员口令） | 作用 |
| --- | --- |
| `/白名单` | 看两张名单 + 来源（库 / env / 空） |
| `/白名单 加 qq <号>` ／ `/白名单 加 群 <群号>` | 加 |
| `/白名单 删 qq <号>` ／ `/白名单 删 群 <群号>` | 删 |

三条边界是**决定**，不是技术限制，都写在模块 docstring 里：写入口只有一个（一级口令，
二级「执行」不够——否则拿到二级口令的人可以先把自己加进来）；不能删掉自己、私聊名单
不能清空（删空的后果是只能 ssh 上机器）；每次改动写 `events`（`whitelist.change`，
带 `before`/`after`/`actor`）。`whitelist` 同时进了 `WRITE_COMMANDS` 与
`main._GROUP_ADMIN_CMDS`，所以群里发它只会被群口令挡掉。

真机（只在最初就在名单里的那两项里跑）：

```
13:42:51 私聊 /白名单              → 私聊：100000000 · 来源 env
13:42:59 私聊 /白名单 加 qq 1000000009 → 加好了：1000000009。现在是 100000000、1000000009
13:43:07 私聊 /白名单              → 私聊：100000000、1000000009 · 来源 库（wang.qian 改）
13:43:15 私聊 /白名单 删 qq 1000000009 → 删掉了：1000000009。现在是 100000000
13:43:54 群 100000000 @她 /白名单  → mode=group-locked，群里不查这些
```

`settings` 表留下两行审计：

```
('BOT_ALLOWED_QQ', '100000000', 'wang.qian')
('whitelist.change', {list: qq, action: added, before: 100000000, after: 100000000,1000000009, number: 1000000009, actor: wang.qian})
('whitelist.change', {list: qq, action: removed, before: …, after: 100000000, …})
```

另外这一天把群 `100000001` 加进了 `BOT_ALLOWED_GROUPS`（`.env` 里变成
`100000000,100000001`，`--force-recreate` 后才生效——env 改了不重建，容器里还是旧值）。
新群**只验到 `allowed()` 认它、群设置默认「图关·语音关」**，没在里面发测试消息。

冒烟 `PASS 1466`。顺带修掉三处**假红**（都不是功能坏了）：

1. 白名单那节的号码写成三位数，`_norm` 要求 5–12 位——当场炸。
2. `notify` 那节只清 telegram/QQ 的环境变量，没清 `ALERT_WEBHOOK_URL`：真机上 feishu
   一直配着，于是「什么都没配」这个场景是假的，`enabled` 里多一个 `webhook`。
3. `_GROUP_ADMIN_CMDS = frozenset({...})` 被写死整行比对——集合会长，钉住「这三条必须在里面」即可。

## 「她像没有记忆」的真因：会话映射写不进去（2026-11-10，`39c4fcb`）

症状是微信级别的：火锅口味被问四遍、照片问过又问「今天拍的还是旧图」、用户说一句
「感觉你好像不能联系我们聊天的上下文」。**不是人格，也不是上下文窗口**——每一轮都开了新会话。

根因链（一条能复现的证据链，不是猜）：

```
/home/omo/.dsh/bot-sessions.json    root:root 600，mtime 停在 11-03 23:26
brain 容器进程                      uid=10001(omo)
docker compose logs brain           12 行 `sessions 写不进去： EACCES open bot-sessions.json`
⇒ 映射永远停在旧值 session-8a1644e3-…（该目录早已被修剪掉）
⇒ 每轮 /ask 带 --session-id → 未知会话 → 重试分支退回不带 id
⇒ 每轮新会话（21:27–21:38 五分钟里 5 个新会话目录，就是它）
```

修法是三层，最要紧的是第二层：**映射写不进去就换一份能写的**（`SESSIONS_FALLBACK =
bot-sessions.local.json`，启动时 `accessSync(SESSIONS, W_OK)` 失败即切过去，`saveSessions`
写失败时也切）。宁可换文件名，也不丢记忆。第三层 `loadSessions` 两份都读、**备用优先**，
免得属主修好之后旧死 id 又把新的盖回去——这一层不写，修完过一夜症状会回来。
另外 `brain /health` 多一个 `sessions: {path, fallback}`，出这事一眼能看出来。

真机验证：修完两轮隔 14 秒，她答「清汤火锅，你 21:42 亲口说的」，映射更新为
`session-b3bf39a0-…`；再 `chmod 400` 做破坏性验证 → `fallback: true`，恢复 644 → `false` 且映射完好。

## 纪律与档案直接贴进第一轮（2026-11-10，`b5767c6`）

journal 里翻出来的浪费：她**每轮固定 3–4 次工具往返**（`read persona/voice.md`、
`read memory/people/<qq>.md`、`ls people/`、`grep`），读的内容每轮一模一样，每次 ≈ +1 秒。
这些内容本来就该在开场指令里。

现在 `brain/server.mjs` 在**会话的第一轮**把 `inlineList()` 那几份（`AGENTS.md`、`persona/voice.md`、
`memory/people/<qq>.md`，解锁时再加 `state.md`）以 `===== brain/<rel> =====` 拼进任务，
`INLINE_MAX = 24000` 字封顶（超了只留标题 + 一句「需要时自己 read」，绝不截半句）；
`promptLine(…, {inlined})` 按「已经贴进来」还是「跟上一轮一样」给两种开场指令——
内容贴了还叫她先读一遍等于白贴。

为什么只在第一轮：后续轮的内容已经在会话上文里，每轮重复灌 20 KB 是拿延迟换更差的输入。

真机（清掉映射逼出新会话）：

| | 工具往返 | total | rounds | in |
| --- | --- | --- | --- | --- |
| 第一句（新会话，贴全文） | `remember` ×2，**0 次 read** | 8136 ms | 2 | 21725 |
| 第二句（同一会话） | **0 次** | 2436 ms | 1 | 2259 |

改前同一探针：首轮 12.2 秒、`tools: ["bash","remember"]`、rounds 4。第二句仍记得「三岁半，团子」，
所以省下来的是读文件，不是省掉记忆。

两个坑记着：①冒烟断言里 `promptLine(...)` 的调用形态被写死过两处，改签名要一起改；
②**镜像里的 `brain/*.mjs` 是旧的**——app 容器里那份 `brain/` 是构建时拷进去的，
冒烟在容器里跑会读它，得先 `docker compose cp` 进去（或干脆重建）；同理
`templates/*.yaml` 换了内容必须 `build --no-cache`，普通 build 会 CACHED 成旧模板，
于是冒烟报「docs-eight 没挂」这种假红。

冒烟 `PASS 1530`。

**这段代码的归属是临时的**：注入该由人格包负责，`brain` 只该传「是不是第一轮 / 群聊还是私聊 /
解没解锁」。边界、契约草案与四阶段迁移写在 [`docs/persona-boundary.md`](persona-boundary.md)
（结论：接口保留、产品合并进本仓 `packages/persona/`）。

## 阶段 0：人格与记忆收进 `brain/persona-api.mjs`（2026-11-10，`b2ebea4`）

按 [`docs/persona-boundary.md`](persona-boundary.md) 的四阶段，先做**冻结契约**这一步：
插件那边的搬迁由他们做，这边只准备 `api.mjs` 与冒烟。

- `brain/persona-api.mjs` 是**唯一**碰插件源码的地方：`ledger()/pack()/aliases()/rotate()`
  四个懒加载的模块入口、`context({peopleRel, group, unlocked, first})` 一个人格入口、
  `INLINE_MAX` 与 `DSH_HOME` 两个常量。`server.mjs` 里不再出现 `dsh-memory-persona`
  这个字符串，也不再自己读 `persona/voice.md`、`memory/people/<qq>.md`——冒烟里有断言盯着。
- **懒加载失败可重试**：原来 `getAliasModule()` 把一次失败（`false`）永远缓存住，插件装上
  也还是 503；现在每次失败都不写缓存，下一步就能成功。换插件后仍旧 `restart brain`。
- `context()` 的返回是 `{text, files, truncated, missing, chars}`：**缺文件不抛错**，
  记进 `missing`，`server.mjs` 打一行 `[persona] … 注入 N 份 / M 字；被砍：…；缺：…`。
  静默丢人格比报错难查得多。
- 为什么文件放 `brain/` 不放 `packages/persona/`：brain 容器只挂 `./brain`，放包目录得新增
  compose 挂载；阶段 2 随包搬走时只改文件位置，接口不变。

**自检**：`bash scripts/persona-api-selfcheck.sh`（在 brain 容器里跑——app 容器没有 node）：

```
第一轮 ['AGENTS.md', 'persona/voice.md', 'persona/memory.md', 'memory/people/100000000.md']，
       共 10712 字（上限 24000）；后续轮 0 份
插件模块：{'pack.js': True, 'aliases.js': True, 'rotate.js': True, 'ledger.js': True}
```

真机四条路都还通：`/persona` 200（`perDay=6`）、`/aliases` 200（`{"100000002":["钱旺"]}`）、
一条聊天 `mode=chat` 回「在。」、brain 日志无 `[persona]/[aliases]/[rotate]/[feel]` 降级行。
冒烟 `PASS 1540`。

两个部署坑：①`scp` 覆盖了 VPS 上的 `brain/server.mjs` 再去 `git merge --ff-only`，会被自己的
本地改动挡住（`Aborting`）；先 `git checkout --` 那一个文件再 merge。②`scp` 过去的
**未跟踪**新文件也会挡住合并（`Please move or remove them`）——删掉再 merge，内容库里就有。

## 连发合并：几句并成一段（2026-11-10，`ca14aa2`）

「她像是不能联系上下文」那次投诉里，有一半是会话映射写不进去（上一节），另一半是**一句一答**：
人把一句话分三条发，她按第一条、第二条、第三条各答一遍，读起来就像她每次都从零开始。
`app/debounce.py` 把窗口内的几句拼成一段再交出去。

- 窗口：私聊**静默 5 秒**（`BOT_BATCH_SILENCE`）、总等待最多 **20 秒**（`BOT_BATCH_MAX`）；
  群聊静默压到 **3 秒**（群里回复有 5 秒限速，窗口比限速长会看起来像丢了）。
  填 `0` 就是关掉窗口、立刻回。
- 三样东西**不进窗口**：带图/文件/语音的那条（要先下载、要能看到内容）、固定话术
  （解锁提示这类必须立刻且不花钱）、命令（`action != "chat"`）。
- 群里按**人**分开窗口（key 是 `chat:qq`）：两个人各说一句并成一段，`@` 就会回到错误的人身上。
- 拼法是换行连接（`"\n".join`），模型能看出这是几句话，而不是一段没标点的长句。

真机（三条各隔 1.5 秒）：三条接口都回 `buffered: True`，12 秒后她**只发一条**——
`13 张，就这些，别问有没有私藏的。`，journal 也只有一条：

```
- 2026/11/10 22:46 [private:100000000] 用户：在吗，问你个事 就是上次说的那个表情卡片 现在有多少张了 ｜ 妲霏雨：13 张，就这些，别问有没有私藏的。
```

**踩到的两个坑**：
1. `log.info("合并了 N 句一起答…")` 一开始**完全看不到**——`logging.getLogger(__name__)`
   在这个项目里拿不到 handler（`app/main.py:56` 早就写过：root 没有 handler，info 会被吞），
   必须用 `logging.getLogger("uvicorn.error")`（`890f14a`）。没有这行日志，窗口「有没有生效」
   就只能靠猜。
2. 冒烟里那条「普通聊天进窗口」的断言一开始在**没有事件循环**的地方调 `_buffered()`，
   `push()` 里的 `asyncio.create_task` 直接 `RuntimeError: no running event loop`；
   真机上它永远在请求处理里，所以只有测试需要 `asyncio.run` 包一层。

顺带修了一条**别人改出来的红**：`db.open_signals()` 现在只捞 `task_id IS NOT NULL` 的信号
（理由写在 `app/db.py:2012`：无任务号的记录是测试留下的，进升级链会让 L0 对着空任务号狂调
`requeue`），而冒烟那条信号是 `task_id=None`，于是「未处理的信号能被捞出来」永远红。
改成先建一个真任务、信号挂在它上面、验完再 `cancelled`。冒烟 `PASS 1550`。

## 分条：一条回复拆成两三句发（2026-11-10，`9b250ee`）

跟「连发合并」是一对：合并管**进来**的，分条管**出去**的。长回复一次砸一整段，读起来像公告；
人是一次说一句、隔一秒再说下一句。

- 写法：她自己在一句话后面写 `[[分条]]`（规矩在 `brain/AGENTS.md`，她读的是那份，不是代码）。
- 上限 **3 条**；写到第 4 条时把多出来的**并回最后一条**（换行接），不悄悄丢她说的话。
- 条与条之间停 `0.6 + random*0.6` 秒——固定间隔听起来像节拍器。
- 切完的每一段照旧各自过 `bot_segments.build`：所以「第一段配个表情、第二段带张图」是成立的；
  `[[分条]]` 本身不会漏进正文（它被切掉了）。
- 媒体不参与切：带图/带语音的那条本来就在某一段里，语音那条还会在更早的分支整条发出去。

真机（问「确认两件事，分两条发我」）：

```
23:11:54 … 复盘会这事我这儿没记录，去不去你自己定，我不替你拍板。
23:11:55 … 交接文档我也不知道在哪，我没经手过，别指望我兜。
```

journal 原文里带着 `[[分条]]`，两条发出去的内容里都没有它。冒烟 `PASS 1558`。

## 阶段 1：那张表搬进包里，brain 不再自己读人格（2026-11-10）

阶段 0 之后 brain 只剩一个入口 `brain/persona-api.mjs`，但**表和注入还在 brain 里**
（`brain/persona-wiring.mjs` 的 `FILES`、`persona-api.mjs` 的 `inlineBodies/context`）。
阶段 1 把它们挪进 `packages/persona/src/context.js`——现在问「她该读哪些文件、第一轮贴什么」
只有一个答案，而且在包里。`brain/persona-wiring.mjs` 已删。

- `packages/persona/src/context.js`：`FILES`（voice/memory/appraisal/state/facts.system/facts/facts.public
  七条，带 `level`/`inPrompt`/`when`/`groupHidden`/`systemOnly`）、`required/expected/inlineList/promptLine`、
  `context({peopleRel, group, unlocked, first, root, maxChars})`、`missingOf(rels, {root})`、`INLINE_MAX = 24000`。
- `brain/persona-api.mjs`：只剩转发。**`root` 由 brain 给**（`BRAIN_DIR` 是 brain 的事实，包不该猜）；
  包取不到时 `context()` 返回空 + `missing`，她还能说话，只是没有人格。上限也从包里取，不再写第二个 24000。
- `brain/server.mjs:25` 改成从 `./persona-api.mjs` 取 `expected/required`；冒烟里 5 处指向
  `brain/persona-wiring.mjs` 的断言改指 `packages/persona/src/context.js`，并新增一条
  「`server.mjs` 里不许再出现 `persona-wiring`」。

验收（都跑过）：

```
node --test（packages/persona）     158 条全绿
.stage/check_persona_stage1.mjs     第一轮 AGENTS.md+voice+memory+people = 4 份 8807 字；续轮 0 份；群里不含 state.md
```

顺带答了插件线回执里的三处偏差：测试 **111 → 158** 是实际条数（没删）；包内两处品牌名已中性化；
`seed.js` 的 `favorites[{qq,…}]` **保留 `qq`**——它是字段名不是对外话术，改名要连 `people.seed.json`
一起迁，收益为零、风险是把三份真实档案写坏。

还有一件不属于本任务但核对过的事：`brain/memory/people/100000002.md` 是真人（群 `100000001`，
昵称 `before.`、自称钱旺），11-08 要过一次「服务器数据」、递过一次口令没解开（她没给），不是谁造的。

## 换一套人格终于有入口了（P7–P9，2026-11-10，`39e6a0d`）

在这之前，「她是谁」能改但**换不了**：`pack.json` 缺哪个键就用出厂值、静默生效；换个角色最容易
栽在「新人格自称旧名字」上；好感与熟悉度只能在 `memory/people/*.md` 的注释里看，改不了也不该改。

- `packages/persona/src/doctor.js`：逐键报「文件 / 出厂」（`*` 标与出厂不同）、必填与期望文件、
  名单与案例数、**她记得的人**（好感/熟悉度/档位/名单名次/聊过几次，只读）。`doctorAt(dir)` 给导入前校验用。
  坑：`FILES` 的 rel 相对 **brain 根**（含 `memory/…`），而 `personaDirOf()` 的约定是「人格目录是记忆目录的兄弟」，
  混用会把好文件全报成缺失。
- `brain/persona/pack.json` 补齐 `budgets.learned: 300` 与 `group: {awakeSeconds, groupPerDay, maxDelta}`——
  它们此前只存在于出厂默认里，DIY 时看不见；`proactive.perDay` 那种「文件里写了才生效」的键也一并可查。
- `scripts/persona-pack.sh doctor|export|list|import`：导入是**先备份 → 白名单校验成员 → 解包 → chown 10001 →
  doctor，不过自动回滚**；包里只有 persona 五个文件，`memory/people/*.md`、`appraisal.learned.md`、`aliases.md`
  属运行时，不跟人格走（换人 = 新人从零认识）。
- `appraisal.md` 仍然没有写入口（AI 只能追加 `appraisal.learned.md`，日上限 3 条）；好感分数只读——
  手改分数等于把「她的感觉」变成设定值。
- 界面化的显示与修改（点选改数值、看人档案）留给 bot 独立页面（`docs/bot-backlog.md` 第 15 条 C 步）。

真机验收（VPS `203.0.113.10`，`39e6a0d`）：

```
bash scripts/persona-tests.sh        167 全绿
bash scripts/persona-api-selfcheck.sh 4 份 10885 字；续轮 0 份
docker compose exec app python tests/test_smoke.py   PASS 1572
bash scripts/persona-pack.sh export 妲霏雨 → _audit/persona-packs/妲霏雨-20261110-235906.tar.gz（5 文件）
bash scripts/persona-pack.sh import <同一包>        导入前后 md5 三处一致，doctor 通过，persona/ 属主 10001:10001
/ask「你现在叫什么名字」→「妲霏雨。以前叫 omo，后来改的。」2868ms
```

`doctor` 顺带暴露一条数据卫生问题：`999888777` 这个探针号在 `people/` 里攒到 344 次对话、熟悉度 26.51——
探针用的是真上报路径，所以它也真被当成一个人记了下来。不影响功能，但要清就清 `brain/memory/people/999888777.md`。

## 备份从「一天一次」变成「一小时一次」（2026-11-11）

原来的样子：`wat-backup.timer` 每天 03:15 跑 `scripts/backup.sh`（`pg_dump -Fc` + tar 配置与模板，`KEEP=14`），
异地那一半 `scripts/offsite-backup.sh` 因为没配 `BUCKET` 自己 skip 并返回 0 —— 所以**看着有异地备份，其实是关的**。

- `scripts/backup-hourly.sh`：只做 `pg_dump -Fc`，`KEEP_HOURLY=48`（两天），文件名 `hourly-YYYYmmdd-HH.dump`
  **故意不匹配**日备的 `wat-*.dump` 清理 glob，两套互不干扰；先写 `.part` 再 `mv`，失败不留半个文件。
- `scripts/install-backup-hourly.sh`：写 `/etc/systemd/system/wat-backup-hourly.{service,timer}`
  （`OnCalendar=hourly`、`Persistent=true`、`RandomizedDelaySec=60`，避免整点抢 IO），enable 后立刻跑一次自检。
- 恢复演练（真跑，不是「应该能恢复」）：把一份 dump `pg_restore` 进临时库 `wat_restore_check`，
  行数对照 `tasks 404/404`、`submissions 16/16`、`notifications 243/243`，然后删临时库。

于是 RPO 从 24 小时降到 1 小时。**异地那半仍未开**：需要对象存储凭据（`/root/.ossutilconfig` + `BUCKET`，
ossutil 命令与容器逻辑都在 `offsite-backup.sh` 里，属于「填两个值就能跑」）。这是备份这条链上唯一还横着的缺口。

## 起容器的权限搬出 app：`sandboxd`（2026-11-11）

原来 `app` 容器挂着 `/var/run/docker.sock`（rw，root:999 组）—— 容器里进程等同宿主 root。
**但它不是为了「重签 NapCat」或「触发备份」**（那两件本来就在宿主上跑），真正使用方是
`app/sandbox.py` 的 `docker.from_env()` / `containers.run()`：worker 每个阶段要起一个一次性 agent 容器。

- 新 `app/sandboxd.py`：唯一持有套接字的进程，只实现 `GET /health` 与 `POST /run`。收窄点：
  镜像必须等于 `AGENT_IMAGE`、`task_id` 非负整数、目录名只认裸名（`^[A-Za-z0-9._-]{1,64}$`）、
  模式只 `rw|ro`、挂载必须落在 `<宿主工作区>/task-<id>/` 下面、资源写死 `4g / 1.5 vCPU / 512 pids`、
  超时上限 600 秒、`network_disabled=True`、跑完无论成败都 `remove(force=True)`。
  它不实现 exec/build/pull/compose —— 就算 app 被骗了，也只可能在工作区里起一个跑固定镜像的容器。
- `app/sandbox.py` 退化成客户端：`run()` 就是一次到 `sandboxd` 的 HTTP 调用；`host_root()` 问 `/health`。
  连不上时的报错写的是人话（「连不上沙箱执行器…compose 里的 sandboxd 起了吗？」）。
- compose：app 摘掉 `docker.sock` 与 `group_add`，新增 `sandboxd` 服务（`mem_limit 256m`、`group_add: ["0","${DOCKER_GID}"]`、
  依赖 `workspaces-init`）；`.env.example` 加 `SANDBOX_TOKEN` 与 `DOCKER_GID` 说明。
- 冒烟新增 M7 断言：`app/sandbox.py` 不许再出现 `import docker`/`from_env`/`containers.run`、
  compose 里 app 的 volumes 不许含 `docker.sock`、`sandboxd` 必须含它、`SANDBOX_URL == http://sandboxd:8091`。
  这几条是**反向漂移**闸：有人「顺手」把套接字挂回 app，冒烟当场红。

真机验收（VPS `203.0.113.10`）：

```
docker compose up -d sandboxd app      app Up (healthy) / sandboxd Up
GET http://sandboxd:8091/health        {'ok': True, 'agent_image': 'work-as-team-agent',
                                        'host_root': '/root/work-as-team/workspaces'}
docker compose exec app python tests/test_smoke.py          PASS 1584
docker compose exec app python tests/e2e_sandbox.py         PASS 6 个阶段的挂载矩阵都与声明一致
```

`e2e_sandbox.py` 用 `task-0` 做自检（真任务从 1 起，永远不会撞），所以 `sandboxd` 的校验放行 `task_id=0`，
只在 `plan()` 里写了注释说明这是**故意**的——校验收得太紧会把自检也挡在外面。

## 审计从「一行 120 字」变成「一条一条留得住」（2026-11-11）

原来的样子：`brain/server.mjs` 的 `briefArgs()` 每个参数留 60 字、`toolsLine()` 合计 300 字、
双方原话各 120 字。真正出问题的场景很具体——事后想知道「她读过哪个文件」，
journal 里只剩 `read_file(/brain/memory/peop…`：**有记录，却没法用**。

- 留量改成四个写死的常量（口径只有这一处）：`AUDIT_ARGS = 300`、`AUDIT_TOOLS = 1200`、
  `AUDIT_SAID = 200`、`AUDIT_REPLY = 400`，整行上限约 1900 字。
  为什么不是无限：journal 是**流水**不是仓库，完整内容该落在 workspace 的产出里；
  这里要的是「能指着这一行说清她做了什么」。
- 切片从**按月**改成**按 ISO 周**（`2026-W46.md`）：一个月一个文件能长到几百 KB，出问题反而更难 grep。
  `weekStamp()` 先挪到本周四再取年——跨年那一周属于上一年的 W52/W53，直接用公历年会切错。
- `scripts/prune-journal.sh`：`KEEP=26` 周（半年），**只删认得出周号的文件**
  （老按月命名的 `2026-11.md`、别人放的手写笔记一律不碰），支持 `--dry-run`，
  删除名单写进 `/var/log/wat-journal-prune.log`。宿主 cron：`40 4 * * 0`。
- `scripts/promise-stats.sh` 跟着改：不再拼 `YYYY-MM.md` 文件名，而是把目录里所有 `.md`
  读一遍按行首日期筛窗口——换切片粒度不会再让这份读数**静默归零**（这正是它上次踩过的坑）。
- 冒烟新增一节盯着这四件事：四个常量必须写死并真的被 `slice()` 用上、旧的 `60/120` 字面量不许再出现、
  两个写 journal 的地方必须共用一个切片函数、prune 只认周号且能 dry-run。








## 三把钥匙分开：`BOT_TOKEN` 终于能一个人换（2026-11-11，`692e76b`／`c55de15`／`65a23a8`）

拆分之前 `BOT_TOKEN` 一钥双职：app 拿它验 NapCat 上报、脚本又拿它调 app 自己的 API。
于是「想换一个只在本机用的 token」也得连 NapCat 的启动配置一起改、一起重启 ——
而 NapCat 重启就可能掉登录态要重新扫码。为一把本机 token 付一次扫码，不划算。

| 值 | 谁在用 | 写在哪 | 轮换代价 |
|---|---|---|---|
| `BOT_TOKEN` | app 的 bot 身份（`X-Bot-Token`） | 只有 `.env` | 只 `--force-recreate app`，**不碰 NapCat** |
| `NAPCAT_TOKEN` | app → NapCat（`Authorization: Bearer`） | `onebot11_*.json` 的 `httpServers[0].token` ＋ `.env` | 两个容器都重启，**可能要扫码** |
| `NAPCAT_REPORT_TOKEN` | NapCat → app 上报签名（`httpClients[0].token`） | 同一份 JSON ＋ `.env` | 同上 |

- `app/auth.py` 的 `report_secret()` 是 `_env("NAPCAT_REPORT_TOKEN") or _env("BOT_TOKEN")`——
  没配新变量时行为与以前完全一样，老部署不用改任何东西。
- **零重启拆分法**：正因为有上面那条兜底，把当时 `httpClients[0].token` 的**原值**写进
  `NAPCAT_REPORT_TOKEN` 就完成了拆分——NapCat 的 JSON 一个字节没动、没重启、没扫码，
  上报签名从此读新变量。实测三把钥匙各 64 字符、`report_token_ok(旧值)` = True。
- `scripts/rotate-token.sh` 重写成三档：默认换「要动 NapCat 的两把」，`--napcat`／`--report`／`--bot`
  单换一把。`--bot` 那条路整段跳过取配置、改配置、重启 NapCat（`TOUCH_NAPCAT` 闸），
  并明说「不碰 NapCat」。
- 真机验证（`--apply --bot`）：`docker inspect -f "{{.State.StartedAt}}"` 前后**完全相同**，
  即 NapCat 没被重启；`auth.bot_token_ok(新)` = True、`auth.bot_token_ok(旧)` = False、
  `report_token_ok(上报密钥)` = True；按 NapCat 的鉴权方式打一条 `/api/bot/onebot` → 200；
  NapCat 配置复核 `httpClients.token == NAPCAT_REPORT_TOKEN` 且 `!= BOT_TOKEN`；
  `/health` 的 `bot` 组件「最后一次上报 0.0 小时前」。
- **两个坑（都只在真跑时出现）**：
  1. `--bot` 第一版仍去读 `$BK/onebot11.json`（改配置的 python 段没包在 guard 里）→
     `FileNotFoundError`。改配置这件事必须和「取配置」一起被闸住。
  2. `docker compose up -d app` 在镜像与配置都没变时只打印 `Running`，**新 `.env` 不进容器**：
     换完 `BOT_TOKEN` 后旧值还能进 `/api/monitor`、新值反而 401。四处统一改成
     `up -d --force-recreate app`。
- 还有一个「测不出来」的陷阱：**从容器里打自己 8010 永远 200**——请求源是 127.0.0.1，
  `auth.identify()` 会落到「本机回环」那条兜底，好 token 坏 token 都一样。要判 token 是否生效，
  得直接调用 `auth.bot_token_ok()`／`report_token_ok()`，别用 HTTP 状态码。
- 冒烟新增五条断言（`auth.py` 的兜底表达式、compose 三把钥匙都进 app、脚本支持 `--report`、
  脚本里那条「不碰 NapCat」的路存在）。`docs/runbook-token-rotation.md` 的第一、三、五、六节同步重写。

## A 步上线：`/bot` 这一页终于有了（2026-11-12，`ac75148`）

`docs/bot-panel-decouple.md` 的三步里，A 步（只读页）做完了。落地的东西：

| 位置 | 什么 |
|---|---|
| `app/bot_panel.py` | 数据层：`installed()` / `enabled()` / `switches()` / `whitelist_state()` / `recent_events()` / `state()`，一个写口都没有 |
| `app/db.py` | `recent_events(limit, since_id=…)`——C 步的事件总线要靠这个游标续读 |
| `app/main.py` | `if bot_panel.installed(): app.include_router(...)` + `nav.register(nav.bot_item)`；`/bot` 页；`/groups` 变 **302 → `/bot#groups`** |
| `web/bot.html` | 通道、开关清单（带来源）、群设置（从 `groups.html` 搬来）、最近事件；导航走 `{% include "_nav.html" %}` |
| `web/groups.html` | 删掉——留着就是第二份真相 |

**两条边界是这一页的全部意义**（也都写进冒烟了）：

1. **存在性 ≠ 开关**。`installed()` 只看部署形态（`app.bot_onebot` 在不在 + `NAPCAT_API_URL`），
   算一次缓存进进程；`BOT_ENABLED` 只让页面显示「已停用」。合成一个开关的话，
   从页面关掉自己就再也点不回来。
2. **运行开关不缓存**。`group_settings` 那套 300 秒 TTL 不能照抄：
   「点了停用还在回消息」比「改了不起作用」更伤信任。

真机读数（VPS `203.0.113.10`，`ac75148`）：

- `GET /bot` → 200，16 426 字节；导航项 `['总览','审批','监控','急停','交付物','日程','配置','Bot']`
- `GET /groups` → **302 `Location: /bot#groups`**（urllib 默认跟随重定向，所以要用不吃重定向的 opener 才看得见这一条）
- `GET /api/bot/state` → 200，6408 字节（开关 15 项 + 白名单 + 最近 20 条事件）
- 冒烟 `PASS 1636 checks, 10 templates`

两个只在这次才暴露的坑：

- **`include_router` 会在 `app.routes` 里留一个没有 `.path` 的占位对象**（这版 FastAPI 的
  `_IncludedRouter`），`tests/test_smoke.py` 那句 `{r.path for r in fastapi_app.routes}`
  会 `AttributeError`。已经在冒烟里统一走 `_paths()` 兜底——以后多加一个 router 不会再红一次。
- **`git add` 带一个不存在的路径会整条失败**：`git rm web/groups.html` 之后再把它写进
  `git add a b c web/groups.html`，git 直接 `fatal: pathspec ... did not match`，
  前面那些文件一个都没加上——于是出现了「提交信息写了四件事、提交里只有一行删除」。
  提交后要用 `git show --stat HEAD` 核一遍，别只看提交信息。

## 异地备份：把「没做」变成看得见的一条（2026-11-11，`3109638`）

`scripts/offsite-backup.sh` 原来在没配 `BUCKET` 时打印一句「跳过」并返回 0——
`systemd` 因此永远是绿的，而异地副本从来没存在过。这是本项目反复出现的那个形态：
**静默成功**（本地那份在，看起来一切正常）。

- 脚本现在无论走哪条路都写一份状态戳 `backups/.offsite.json`：
  `{"state":"unconfigured"|"failed"|"ok", "detail": …, "ok": bool, "at": 秒}`。
  跳过时仍返回 **0**（本地那一半是好的，不该把整个 `wat-backup` 判红），
  但状态写成 `unconfigured`。
- `/health` 多一条 `offsite` 组件：没戳 / `unconfigured` / `failed` / 超过 `BACKUP_MAX_AGE_H`
  （26 小时）都报 degraded，detail 里直接给下一步（`BUCKET=<名字> scripts/offsite-backup.sh`）。
- 真机现状（凭据还没给）：`degraded: ['offsite']`，`异地没开：没配 BUCKET：备份只在本机 /root/backups 一份`。
  这条 degraded 是**正确**的——它说的就是事实。
- 冒烟新增两条：脚本必须写状态戳（`stamp unconfigured` 与 `"state": state`）、
  `/health` 必须有 `offsite` 组件。

## B 步：`/bot` 终于能改了（2026-11-13，`969eab2`）

A 步那页只读，改白名单要进 QQ、改开关要 SSH、重签要上机器。这一轮补上四个写口，
每一个都遵守同一套规矩：**落一条 `events`、写完立刻生效、参数只收白名单里的形状**。

| 端点 | 收什么 | 拒绝什么 | 怎么记账 |
|---|---|---|---|
| `POST /api/bot/switch` | `key`＋`value`（空串=回退 env/出厂） | 不在页面清单里的键 400；数字键给非数字 400 | `bot.switch`（before/after/actor） |
| `POST /api/bot/whitelist` | `list`(qq/group)＋`action`＋`number` | 全交给 `app/whitelist.py`：删自己、清空私聊、号不在名单 | `whitelist.change`（那边本来就有） |
| `POST /api/bot/mute` | `on` | Redis 写不进 → **503**，绝不假装关上了 | `bot.mute` |
| `POST /api/bot/napcat-restart/ask` → `POST /api/bot/napcat-restart` | 先取 6 位码，再交回来 | 码错/过期 400；码用一次就删 | `bot.napcat.restart` |

**为什么重签要两步**：那一下会让 QQ 立刻掉线、必须重新扫码。确认码存在 Redis（`wat:bot:panel:restart-code`，
180 秒、`hmac.compare_digest` 比对、比对通过立刻 `delete`）。要写清它的性质：
**确认码是防误点，不是安全边界**——安全边界是面板的登录门（`auth.actor_for`，没登录 401）
与 sandboxd 的 `SANDBOX_TOKEN`。

**sandboxd 因此多了唯一一个改状态的能力**：`POST /napcat-restart`，只重启那个固定名字的容器，
不接受请求里给的容器名，不能删/停/改别的容器。这是「二维码必须重启才刷新」与
「app 不再握套接字」两件事夹出来的最小解。

真机读数（VPS，容器内 loopback 身份所以 `actor` 用请求体里那个 `probe`）：

```
switch  BOT_POKE_MAX=6 → 200 value 6 source db
        清空         → 200 value 5 source env      （库为空就退回 env，符合 settings.get）
        非法键 PATH   → 400 不认识这个键：PATH（只收页面清单里的 15 个）
        非法值 abc    → 400 BOT_POKE_MAX 只收数字
whitelist 加 1000000099 → 200 加好了…现在是 100000000、100000001、1000000099
          删 1000000099 → 200 删掉了…现在是 100000000、100000001
          号码 12      → 400 这不像一个 QQ 号或群号：'12'（要 5–12 位数字）
mute     on → {'ok': True, 'muted': True}；off → {'ok': True, 'muted': False}
restart  ask → {'ok': True, 'code': '0F872A', 'expires_in': 180}
         错码 → 400 确认码不对或已过期
冒烟     PASS 1703 checks, 10 templates
```

`events` 里确实留了痕（`select kind, payload->>'actor' …` 六条：`bot.switch`×2、`whitelist.change`×2、`bot.mute`×2）。

**这一轮没做的**：真按“正确码”重启一次。原因是代价——那会让 QQ 掉线、要你再扫一次码；
接口到「码对不对」这一步已经验完，最后那一下留给真正需要重签的时候。
## 掉线时页面直接把二维码画出来（2026-11-13，`70e159e`）

A 步那一页原来只会说「通道不通，去 SSH 跑 `scripts/qr-url.sh`」。用户要的是**在页面上看到码**，
于是有了这一节。真正的难点不是画图，是「谁来读那张图」。

### 为什么绕 sandboxd，而不是把套接字还给 app

二维码文件在 NapCat 容器的 `/app/napcat/cache/qrcode.png` 里。`sandboxd` 上线后 `app`
已经不挂 `docker.sock` 了——**为了读一张 png 把宿主 root 还回去，是这次收窄里最不值得的一步**。
所以多开一个只读入口，放在本来就握着 docker API 的 sandboxd 上：

| 端点 | 能做什么 | 不能做什么 |
|---|---|---|
| `GET /napcat-qr`（sandboxd） | 读 `NAPCAT_CONTAINER` 里 `NAPCAT_QR_PATH` 这一个固定文件，回 `image/png` + `X-Qr-Mtime` | 不 exec、不写、不删、路径不从请求里拿 |
| `GET /api/bot/napcat-qr`（app） | 转手给页面 `<img>` 用，回 `image/png` + `X-Qr-Age`，读不到回 404 + 一句能照做的说明 | 不碰 docker、不缓存 |

两条都是 `GET` 且要 `X-Sandbox-Token`（sandboxd 侧），app 那层跟着面板的登录门。
`get_archive` 是 docker API 的只读接口 —— 拿得到文件内容，拿不到执行能力，
这就是它比「在容器里跑一条 `cat`」更值得选的全部理由。

### 只在真机上现的两个错

1. **`stat["mtime"]` 是 RFC3339 字符串**：`2026-11-12T23:45:00.969815009+08:00`。
   直接 `float()` 抛 `ValueError`，而它和「文件不存在」被同一个 `except` 收掉 ——
   报出来的话是「读不到这张图（ValueError: could not convert string to float）」，图好好在那儿。
   现在 `_mtime_of()` 先 `float`、失败再 `datetime.fromisoformat`。
   **教训**：`except Exception` 收得太宽时，参数解析错误会被讲成「资源不存在」。
2. **注释里写了禁令的字面量**：冒烟钉的是「sandboxd 里不许出现 `exec_run(`」「面板自己不许碰
   `docker.sock`」，而我在注释里正拿这两个词举例，于是断言红在「解释」上。
   改措辞、不放宽断言 —— 这条链上区分「讲历史」与「真去连」本来就只能靠字面量。

### 三个分支都验过（模板直渲，不用登出）

```
掉线时含 img: True | 写了秒数: True
正常时含二维码块: False
取不到码时给说明: True | 不画破图: True
```

也就是：通道通 → 不显示码；通道断且拿得到码 → 画图 + 「N 秒前生成，超过两分钟基本扫不动」；
通道断但码取不到（比如 sandboxd 说 404）→ 只给说明，不留一张破图。

真机：`GET /api/bot/napcat-qr` → `200 image/png 599`、`X-Qr-Age: 152`；冒烟 `PASS 1668 checks`。

### 仍然成立的硬事实

**整机重启必掉登录态**。2026-11-13 12:44 这台机器重启（`uptime` 归零、十个容器自动起来），
`/health` 立刻 `degraded: ['napcat']`，签一张新码扫过之后才恢复。
容器级重启才吃 `ACCOUNT` 那套快速登录 —— 这条别混。

## 步 2 上线：入站口与主动说话都归 bot 容器（2026-11-13，`aa40f69`）

从这一步起，NapCat 的 HTTP 上报**不再进 app**，入站处理、回复、主动说话全在 `bot` 容器里；
app 退成「面板 + worker + 备份/告警」的进程。

| 项 | 值 |
| --- | --- |
| NapCat 上报地址 | `network.httpClients[0].url` = `http://bot:8010/api/bot/onebot` |
| 配置文件位置 | named volume `work-as-team_napcat-config` → 宿主 `/data/docker/volumes/work-as-team_napcat-config/_data/onebot11_100000001.json`（**不在仓库里**，`ls napcat/config/` 是空的） |
| 改前备份 | `/root/onebot11-backup-20261113-2333*.json`（回滚＝扣回来 + `restart napcat` + 重扫码） |
| bot 容器 | `BOT_INGRESS=1`（提供 `/api/bot/onebot`）、`BOT_TICK=1`（自己起 `bot-tick` 线程，60 秒一轮，先等 10 秒） |
| app 容器 | `BOT_TICK=0`（`app/monitor.py` 先问 `bot.tick_enabled()`；不拆的部署要设 1，否则没人 tick） |

真机读数（2026-11-13 23:36，签名上报 `POST http://bot:8010/api/bot/onebot`）：

- `POST -> 200 {"ok":true,"handled":true,"mode":"chat","buffered":true}`
- NapCat 出站 `发送 -> 私聊 (100000000) 还是我，妲霏雨。要验的就是这个吧。`
- `events` 最后两条：`11432 bot.message {"chat":"private:100000000","msg_kind":"private","chars":23}`、`11433 bot.reply {"chars":17,"pieces":1}`
- app 日志里 `api/bot/onebot` 计数 **0**（上报确实不再进 app）

两个只在切的时候才会遇到的坑：

1. **`X-Signature` 是 HMAC-SHA1，不是 SHA256**（`app/auth.py:signature_ok` 里写死 `sha1=`）。自己写探针时用 sha256 会得到 `401 Unauthorized`，看起来像「令牌不对」，其实算法不对。
2. **改完 NapCat 配置必须重启 NapCat，重启就掉登录态**：整机重启也一样。签码用 `bash scripts/qr-url.sh --refresh --png`（等新图的 mtime 变了才拷，别睡固定秒数）。

## 数据面解耦：读侧三片 + 建任务（2026-11-13，`2b0cfb4`／`613085e`／`85fe406`／`c5750e5`／`475edb6`）

`BOT_DATA_SOURCE=db|v1|auto` 是三条腿的开关：`db`（默认，现状）、`v1`（只剩 `/v1`）、
`auto`（先 `/v1`，失败退回本地并记一条 warning）。真机三档读数一致，所以回滚只要改这一个变量。

| 片 | 读口 | 端点 | 备注 |
| --- | --- | --- | --- |
| 1 | 最近事件 | `GET /v1/events?kind=` | `bot_panel.recent_events()`；`/v1` 是正序，页面要倒序 |
| 2 | 最后一次上报 | `GET /v1/events?kind=bot.report` | `health.report()`；时间可能是字符串或 datetime，`_ts_of()` 两头认 |
| 3 | 开关 / 群设置 | `GET /v1/bot/settings`、`/v1/bot/groups` | 来源从中文名（库/env/默认）映回 `db/env/default` |
| 4 | 建任务 | `POST /v1/tasks` | **额度与「任务+事件」同一事务归主系统**，bot 只剩模板预算上限那一道 |

第四片的要点：`count_created_by` 与 `queue_depth` 从 `app/bot/tasks_entry.py` 删干净了（两套限额
各说各话比没有限额更坏），四个错误码翻成人话、`401` 与网络失败分开说。`api_client._detail`
现在保留 `code`（`daily_limit: …`）——只留一句中文就只能靠猜。

真机验收（`BOT_DATA_SOURCE` 三档各跑一遍）：开关前三条一致（`BOT_ENABLED=1/default`、
`BOT_CHAT_DAILY_USD=0.5/env`）；建任务三档都落 `429 daily_limit` → 她在 QQ 里回
「今天建得太多了，明天再来（额度按滚动 24 小时算）。」——这条既是翻话验证，也说明
`qq:100000000` 当天的 5 个额度已经被前几轮探针用掉了。

两个坑：
1. `bot_panel.py` 的 `_settings_via_v1()` 第一次没插进去（正则写了 `^def switches\(.*\):$`，
   真实签名带返回标注 `-> list[dict[str, Any]]:`），容器报 `NameError`；教训是**改文件后要
   在容器里真的调一次那个函数**，语法检查（`ast.parse`）看不见这种名字没定义。
2. `/v1` 的错误体是 `{"code": …, "message": …}`，而 `ApiError.detail` 最初只取 message →
   `_create_refusal` 匹配不到码，把 HTTP 429 原样丢给了用户。

## 任务通知改成订阅式（2026-11-13，`7497fb5`）

用户要求把 `task_push` 的调用改成订阅式。做法是**事实进总线，决策留订阅方**：

| 位置 | 之前 | 现在 |
| --- | --- | --- |
| `app/worker.py` 的 `_push()` | `optional.bot().push_task(...)` | `bus.publish("task.progress", task_id/push_kind/stage/note/attempt)` |
| `app/bot/task_notify.py`（新） | 不存在 | 订阅 `task.progress` → `task_push.push(...)` |
| `app/bot/task_push.push()` | 被直接调用 | 不变：去重键、免打扰攒批、`sent` 之后才发 handoff 全留在这里 |
| `app/bot/__init__.py` | 有 `push_task()` 薄接口 | 删掉；`install()` 里注册订阅方（幂等） |

为什么决策不搬进总线：`push()` 里有三件「要判断」的事——Redis 去重键（同任务同阶段同类别只发一次）、
夜里 22:00–08:00 攒批、`sent` 才发交付文件。这些是决策；总线只该承载事实。

同步订阅：`bus.publish` 在 worker 线程里同步派发，所以消息顺序与事件顺序一致，
「跑完了」不会排到「重试」前面。

### 三类回归（用户指定）

1. **重复推送**：同一条事实发布两次 → 只发一条 QQ（靠 `push()` 的 Redis 去重键）。
2. **顺序颠倒**：同步派发按发布顺序到达。
3. **失败静默**：订阅方抛异常不拖垮发布方——但 `bus.stats()["failed"]` 必须 +1，
   并且 `/health` 有 `bus` 组件把 发布/送达/失败/订阅方数 摆出来（累计失败不把整页染红）。

真机：发布一条 `task.progress` → NapCat 日志 `任务 #1576「订阅式推送真机验收」的 dev 阶段过了`，
事件 8889，`stats published 2 / delivered 2 / failed 0`；探针任务已 `cancelled`（`cancel_id 10`）。
冒烟 **`PASS 1722`**（用新加的 `scripts/smoke-locked.sh` 跑的，输出里能看到锁的起止时间）。


## C 步第三步：事件先落表、再派发（2026-11-13，`936657d` / `53efba8`）

`app/bus.py` 是唯一的事件总线，两件事按固定顺序做：

1. `db.add_event(kind, **payload)` 落库并提交 —— `events` 表是账本，重启后还在，
   `/v1/events?since_id=` 就是「按游标重放」。
2. 再同步派发给进程内订阅方 —— 只负责「不丢实时性」。**顺序不能反**：订阅方可能
   立刻回读数据库，没提交就查不到，实时性与账本会打架而没人报错。
3. 派发失败只记日志、不回滚事件 —— 事件是账，派发是通知。订阅方自己的 bug 不该
   把发事件的人弄挂。

生产者接了三处（都是「发出去那一刻才记」）：

| 事件 | 哪里发 | payload |
| --- | --- | --- |
| `bot.message` | `app/bot/ingress.py` 过了白名单与去重之后 | `chat` / `msg_kind` / `qq` / `chars` |
| `bot.reply` | 同上，每一段真的发出去之后 | `chat` / `chars` / `pieces` |
| `bot.push` | `app/bot/task_push.py` 推送成功、早报发送成功 | `task_id` / `push_kind` / `chat`（早报另带 `rows`） |

保留期：`bot.*` 属高频档，30 天（`app/event_retention.py`）。

### 两个真机才看得见的坑

- **`payload` 里不许有 `kind=`**：`publish(kind, **payload)` 的形参会与 payload 键撞车，
  抛 `TypeError: publish() got multiple values for argument 'kind'`，而调用处都包了
  `try/except` 只警告 → 事件被**静默吞掉**。冒烟跑早报那条路径时抓到的；现在断言里
  钉住 `msg_kind=` / `push_kind=` 这两个名字。
- **订阅方抛异常的堆栈会污染冒烟输出**：`log.warning(..., exc_info=True)` 是给生产用的，
  冒烟里故意抛的那一下把 bus.log 临时换成静音对象（断言不变）。

### 两条总线合成一条

面板线在同一个工作树里也在写事件总线（`app/bus.py`，未提交），我先写了
`app/bot/events.py`；两份同设计，留着就是两条总线。最后用主系统那份（生产者包括
`worker`/`monitor`/`ingress`，总线本来就该在主系统），删掉 bot 侧那份，`ingress` 与
`task_push` 改 `from .. import bus`。顺手把它的 logger 从模块名改成 `uvicorn.error`——
模块名 logger 的 `warning` 会被吞，这条已经是第三次踩了。

### 验收

- 冒烟 **`PASS 1714 checks, 10 templates`**（顺序、异常隔离、logger、两处调用点、payload 命名、
  三条行为 + 落库回读）。
- 真机一条私聊（`X-Signature` 签名）→ 事件表立刻多两条：
  `8754 bot.message {"chat": "private:100000000", "msg_kind": "private", "chars": 17}`、
  `8755 bot.reply {"chat": "private:100000000", "chars": 26, "pieces": 1}`；
  `/v1/events?since_id=8750` 能把它们原样读回来。


## 事件保留分两层：高频 30 天，审计证据 180 天（2026-11-12，`3f40777`）

`events` 表原来没有任何出口：写得进、删不掉，跑一年就是第二个日志文件。按
`docs/bot-panel-decouple.md` §9.4 拍板的策略落地了（这条必须排在 B 步写操作**之前**——
写操作会让事件量涨起来，先开写再定保留，等于往没有出口的桶里倒水）。

| 档 | kind | 理由 |
|---|---|---|
| **30 天** | `stage.tool`、`bot.*`、`group.*`、`llm.*` | 高频流水，留着只为看最近发生了什么 |
| **180 天** | `stage.pass`、`stage.fail`、`stage.verify`、`decision`、`policy`、`planner.plan`、`task.depends.abandoned` | 「为什么这么判」的唯一来源，页面复盘与 signals 归因都要用 |
| **180 天（兜底）** | 不认识的 kind | 宁可多留，别静默删证据 |

三条实现细节（都写进了冒烟）：

- **`payload` 超 2 KB 在写入时就削**（`app/event_retention.py:trim_payload()`，由
  `db.add_event()` 调用），削完写 `payload_truncated: true` 与原始字节数 `payload_bytes`
  ——静默丢的结果是页面上半截证据却看不出来。
- **`verify_tail` 单独整段保留**（硬上限 16 KB，超了另打 `verify_tail_truncated`）。
  它和别的字段挤同一个 2 KB 预算的话，必然第一个被切——而它正是「这轮为什么没过」的
  唯一来源。
- **删之前先按 kind 数一遍**（`db.event_counts_by_kind()`），日志写「30 天档：删了
  12 条（stage.tool 9、bot.chat 3）」。只写「删了 N 条」等于没写——出问题时没法判断删错没删错。

真机（VPS `203.0.113.10`，`3f40777`）：

- `python -m app.event_retention --plan` 打印分档（30: `stage.tool` / 180: 七类 /
  prefixes `bot. group. llm.` / `default_days: 180` / `max_payload_bytes: 2048`）
- `python -m app.event_retention --dry-run` → `干跑：会删 0 条`（库还年轻，全在保留期内）
- 冒烟 `PASS 1661 checks, 10 templates`
- 宿主 `/etc/cron.d/wat-prune-events`：`30 4 * * * root cd /root/work-as-team && bash scripts/prune-events.sh >> /var/log/wat-prune-events.log 2>&1`

## C 步第二步：主系统按名字找 bot，不装就没有这一页（2026-11-13，`811988c` / `599c2ad`）

第一步只把文件挪进包（`77b3705`）；这一步把**谁拥有什么**理顺：主系统不再在源码里
写死 bot 的模块路径，bot 反过来也不能再被主系统 `from .bot import ...` 直连。

新增与搬家：

| 文件 | 干什么 | 为什么单独一个 |
| --- | --- | --- |
| `app/optional.py` | `bot()` 用 `importlib` 按名字加载，失败返回 None（不缓存） | 删掉 `app/bot/` 之后主系统一行 import 都不用改 |
| `app/bot/health.py` | `napcat()` / `report()` 两条探针 | 它们读 bot 的端点与事件，跟主系统没关系 |
| `app/bot/pages.py` | `GET /bot` 与 `GET /groups`（302 到 `/bot#groups`） | 页面模板由 bot 包自己的 `Jinja2Templates` 渲染 |
| `app/bot/ingress.py` | 整个 `/api/bot/onebot`（验签→白名单→口令→群聊→戳→防抖→分条→回复） | 413 行，是 bot 的入口，不是主系统的路由 |
| `app/bot/approval_remind.py`、`app/bot/task_push.py` | 审批超时提醒、任务进展推送 | 两者整份都是 bot 语义，之前留在主系统里 |

`app/bot/__init__.py` 的 `install(app, nav)` 一次挂三组路由 + 一条导航项；
主系统用到的薄接口都在这里：`state()` / `tick()` / `whitelist_qqs()` / `send_qq()` /
`tell()` / `panel_link()` / `remind_approvals()` / `probes()`（`push_task()` 在 2026-11-13
改成订阅式后已删除：`worker` 只发 `task.progress` 事件，发不发由 bot 的订阅方决定）。
`main.py`、`api_v1.py`、`monitor.py`、`notify.py`、`worker.py` 全部改成 `optional.bot()`，
`worker.py` 的九处推送收成一个本地 `_push()`（没装 bot 就跳过，推送是锦上添花，
不能把流水线弄挂）。

**三个只有真机才炸的洞**（都在同一次部署里，冒烟一条都没抓住）：

1. `ingress.py` 少了 `re`、`base64`、`random`——搬过来时它们是 `main.py` 的 import。
   第一个 500 是 `NameError: name 're' is not defined`（`_GRANT_RE` 在模块级编译）。
2. 少了 `log`（本项目的约定是 `logging.getLogger("uvicorn.error")`，root 没有 handler，
   info 会被吞）——`NameError: name 'log' is not defined`，出现在「这一轮没答上来，
   先回一句」那条告警上，只有真出错时才走到。
3. `_LAST_REPORT` 在 `_mark_report()` 里 `global` 声明，但模块级没有初值——
   **上报一进来就 500**。冒烟走的是 `bot_onebot` 的函数，不经过这条 HTTP 入口。

教训与上一次 ingest 相同：**搬模块时，函数体看得见，模块级的「借来的东西」看不见**。
以后再搬，先按「这个文件用到的所有全局名字」扫一遍，而不是只跑语法检查。

**验证（VPS `203.0.113.10`，`599c2ad`）**：

- `docker compose build --no-cache app` + `up -d --force-recreate app` → `Up (healthy)`
- 冒烟 `PASS 1703 checks, 10 templates`；`tests/e2e_sandbox.py` → `PASS 6 个阶段的挂载矩阵都与声明一致`
- `/bot` 200（22 467 字节，15 个开关、二维码块、导航 `Bot` 出现 1 次）
- `/groups` → **302** `Location: /bot#groups`（不再是一页，只剩一个真相）
- `/api/bot/state` 200（6 848 字节）；`/v1/bot/state` 401 → 面板线要的 `SERVICE_TOKEN` 照旧
- **没装 bot 的样子**：`NAPCAT_API_URL=` / `NAPCAT_WS_URL=` 时 `installed()` 为假，
  `/bot` 不在路由表里（404），导航也不加那一项
- 一条真上报（带 `X-Signature`）→ `{"ok":true,"handled":true,"mode":"chat","buffered":true}`；
  这一轮因为 NapCat 掉线，回复没送出去（`/health` 里 `napcat` degraded），与本次改动无关

**还有一个坑值得记**：这版 FastAPI 的 `include_router` 在 `app.routes` 里塞的是
`_IncludedRouter`（**没有 `.path`**），所以「用 `{r.path for r in app.routes}` 判断路由在不在」
会得到 `[]` 这种假阴性——冒烟里所有这类判断都得走 `getattr(r, "path", None)` 过滤
（`_paths()` 就是为此加的）。

下一步（C 步第三步）是事件：`app/bot/events.py` 的 `publish(kind, payload)` 先写 `events`
表再派发进程内订阅，`/v1/events` 作跨进程兜底；`task_push` 与 `notify` 的叫法逐步改成事件驱动。

## 审批与急停改走 /v1，事件统一从总线发（2026-11-13，`0e16dc5`／`7498e02`／`0435526`）

数据面这块，读侧先搬完了（开关、群设置、审批名单、事件查询），这一轮把**动作**也搬过去：

| 她说的 | 原来打哪 | 现在打哪 | 字段 |
| --- | --- | --- | --- |
| `/approve`、`/reject` | `POST /api/task/{id}/approve|reject`（页面口） | `POST /v1/tasks/{id}/approve|reject` | `{actor, note}`（页面口叫 `reason`） |
| `/kill` | `POST /api/kill` | `POST /v1/kill` | `{scope, target, actor, reason}` |
| `/resume` | `POST /api/kill/{cancel_id}/resume` | `POST /v1/kill/{cancel_id}/resume` | `{actor}` |
| 超时提醒的名单 | `db.waiting_tasks()` | `GET /v1/approvals` | `task_id/gate/asked_at` 映回本地形状 |

失败不再把 `HTTP 409: ...` 原样丢给她：`_v1_error()` 取 `ApiError.code`，回一句
「批准没成功：409：任务 1 不在等待审批状态（可能已经处理过）」。

**两件做不完的事，说清楚**：

- `/resume` 还得先知道 `cancel_id`，而「列出活动急停」**没有** `/v1` 端点——
  这一步仍走页面口 `GET /api/kill`（已注释），等面板线补 `GET /v1/kills`。
- **白名单的读口没有改**。入站闸（每条消息都要问「这个人/这个群在不在名单里」）跑在
  app 的事件循环里，从里面再回头打一次自己的 `/v1` 会把响应等成超时（单进程单循环，
  这一步是同步 `urllib`），热路径上不能这么改。要真搬到对面，得先让 bot 单独跑一个
  进程，或者把这次调用挪进线程（`asyncio.to_thread`）——两件都还没做。

**六处写入改走总线**（kind 名字一个不改）：`bot.switch`、`bot.mute`、
`bot.napcat.restart`、`group.setting`、`bot.report`、`whitelist.change`。
`bus.publish(kind, **payload)` 内部就是先 `db.add_event` 拿 id、再同步派发；
`payload` 里不许出现 `kind` 键（会撞成 `TypeError: got multiple values for argument`，
而且以前被调用处的 `except` 吞成一行 warning——这就是那次「一条事件都没落表」）。

**真机读数**（`203.0.113.10`，`7498e02`）：

- `api_client.post("/v1/tasks/1/approve")` → `ApiError 409 任务 1 不在等待审批状态`
  （端点可达、契约对；没真批，免得烧钱）
- `/approve 999999` → `没有任务 #999999。`（这一版顺手修的：以前 404 会抛成异常）
- `/resume 999999` → `没有生效中的急停指向 #999999。`
- `POST /api/bot/mute` → 200，`events` 多一条 `bot.mute {on:false, actor:"wang.qian"}`，
  进程内 `/health` 的 bus 组件读作 `发布 1 / 送达 1 / 派发失败 0，订阅方 1 个`
- 冒烟 `PASS 1751 checks, 10 templates`（`[smoke] 退出码 0`，走的是 `smoke-locked.sh`）

（`/health` 里 `napcat` 仍是 degraded——容器重启后没扫码，与本次改动无关。）

## A4a：bot 的读全搬到 `/v1`，只留两处写（2026-11-14，`f943b48`／`e98595c`）

A4 的目标是 **bot 不再持数据库凭据**。拆成两半：A4a 搬读（已完成），
A4b 搬写（白名单与群设置，要先把「存储归谁」定下来）。

读口对照（bot 包内，全部只经 `app/bot/api_client.py`）：

| 读什么 | A4a 之前 | A4a 之后 |
| --- | --- | --- |
| 任务（推送、早报、主动说话） | `db.get_task` / `db.tasks_since` / `db.recent_tasks` | `/v1/tasks`（`app/bot/task_source.py` 四个口） |
| 审批名单、短码 | `db.waiting_tasks()` | `/v1/approvals` |
| 上报新鲜度 | `db.get_pool()` 查 `events` | `/v1/events?kind=bot.report` |
| 白名单 | 直读 `settings` 表 | `/v1/bot/whitelist`（60 秒缓存；读不到沿用上一次，从没读到过就是空 = fail closed） |
| 群设置 | 直读 `group_settings` 表 | `/v1/bot/groups`（60 秒缓存） |
| 页面的事件与开关 | `db.recent_events` / `db.get_setting` | `/v1/events`、`/v1/bot/settings` |

**两个数字**：`BOT_DATA_SOURCE` 现在只认 `auto` / `v1`，而且**两条路失败都必须抛**
（冒烟里专门断言 `auto 档也抛`）——原来的「auto 失败悄悄退回直读库」是 A4 之前
的逃生口，留着就等于 bot 仍然持库。

**踩到的坑：在 app 里「端点问自己」**。`/v1/bot/whitelist` 的实现原来调
`whitelist.state()`，而 A4a 之后 `state()` 也去读 `/v1` —— 递归了。表现是 bot 侧
永远读到空表：fail closed 生效（谁都不放行），日志只有一行「读 /v1/bot/whitelist
失败」看不出根因。群设置同理（`/v1/bot/groups` → `all_rows()` → `/v1/bot/groups`）。
修法是给端点留一份**只给它用的直读实现**：`whitelist.state_db()`、
`group_settings.all_rows_db()`；其余读口仍然只走 `/v1`（`e98595c`）。

**验证**（`203.0.113.10`，`e98595c`）：

- `/v1/bot/whitelist` → `qq ['100000000']、groups ['100000000','100000001']，
  来源「库（panel:wang.qian 改）」`；`/v1/bot/groups` → 两个群、`voice_daily 3`、`used_today 0`
- bot 容器里 `whitelist.qqs()` 14ms、`task_source.recent(3)` 2ms、`/v1/bot/whitelist` 1ms
- 一条真上报走 `bot:8010`：`200 {"ok":true,"handled":true,"mode":"chat","buffered":true}`，
  26 秒后 NapCat 日志 `发送 -> 私聊 (100000000) 还是那句：要口令解锁我才说。`，
  `events` 落 `bot.message` / `bot.reply` 两条
- 冒烟 `PASS 1829 checks, 10 templates`（`[smoke] 退出码 0`）

**冒烟收口**：这些测试桩必须跟着读口搬——冒烟跑在 app 容器里且阻塞事件循环，
自打 `127.0.0.1:8010/v1` 必然 3 秒超时。于是白名单、审批、上报、推送那几节
都改成桩 `api_client.get` / `task_source.one`，并删掉四类过时断言
（「auto 失败退回 db」「`BOT_REMIND_VIA_V1` 开关」「`db.waiting_tasks()` 兜底」
「`task_push` 读 `db.get_task`」）。另外冒烟在 512m 上限下偶尔会被 cgroup 杀
（`退出码 137`），重跑即过。

**A4b 待定**：白名单与群设置的**写**还在直连库（`whitelist._write`、
`group_settings.set` 的 upsert）。要先把「存储归谁」定下来——bot 自己的 Redis，
还是面板那张表（由 `/v1` 写端点代写）——定完才能删掉 compose 里 bot 的
`DATABASE_URL`，并加一条「bot 包零 `db.`」的反向漂移断言。

## A4b：bot 手里一把库钥匙都没有了（2026-11-14，`ba6d5ae`）

A4a 把 bot 的**读**搬到了 `/v1`，写还留着两处（白名单、群设置）。A4b 把这两张表的
归属定死：**表归面板，`app/bot_store.py` 是唯一的写者与真相**，bot 只经 `/v1` 读写。
`docker-compose.yml` 的 bot 服务因此删掉了 `DATABASE_URL` —— 它连凭据都不该有。

| 谁 | 做什么 |
| --- | --- |
| `app/bot_store.py`（面板侧） | 直读库、三条拒绝（删自己／私聊删空／号不在名单）、审计（`whitelist.change`、`group.setting`）都在这里 |
| `/v1/bot/whitelist`、`/v1/bot/groups` | **直接调 bot_store**，不再转发回 bot —— A4a 的「端点问自己」就是这么来的 |
| `app/bot/whitelist.py` | `add/remove` 改成 `POST /v1/bot/whitelist`，删掉 `_write/_audit/state_db` 与 `from .. import db` |
| `app/bot/group_settings.py` | `set` 改成 `POST /v1/bot/groups`，删掉 `all_rows_db`，新增 `invalidate()` |
| `app/bot/*.py` 整体 | `grep -rn "db\." app/bot/` 为空；冒烟有一条断言钉住 |

### 两个只有「没有 DATABASE_URL」才会炸的洞

删掉 `DATABASE_URL` 之后，`/bot` 页面直接 500，两次：

1. `bot_panel.enabled()` 还在调 `settings.get(ENABLED_KEY)`，而 `app/settings.py` 第一件事是
   `from . import db`。A4a 把 import 行删了，于是 `NameError: name 'settings' is not defined`；
   补回 import 也不对——那等于绕过 `/v1` 重新摸库。改成走 `_value()`（`GET /v1/bot/settings`）。
2. `pages.bot_page` 里 `"version": get_settings().version`，而 `get_settings()` 一进
   `_required("DATABASE_URL")` 就 `RuntimeError: 环境变量 DATABASE_URL 没设`。页面只要版本号，
   直接读 `APP_VERSION`。

教训：**「不持凭据」是个很好的反向漂移闸**——凡是偷偷依赖库的路径，都会在切掉
`DATABASE_URL` 的那一刻变成 500，而不是在某个凌晨以「数据看起来不对」的形式出现。

### 验收（VPS `203.0.113.10`，`8f0f995`）

- `docker compose exec bot printenv | grep -c '^DATABASE_URL='` → **0**。
- bot 里读白名单（走 `/v1`）：`['100000000'] ['100000000', '100000001']`。
- 面板 `/v1` 写：`POST /v1/bot/whitelist` 加 `1000000009` → 「加好了：…现在是 100000000、1000000009」，
  紧接着 `remove` 回 `['100000000']`。
- 群设置写：`POST /v1/bot/groups {gid:100000001, voice_daily:3}` → `updated_by: "probe"`。
- `/bot`（bot 容器内）→ 200、18 767 字节、`<nav` 计数 **0**、`standalone-nav` 在、15 个开关。
- 真机一条聊天（NapCat 已上报到 `bot:8010`）→ `{"ok":true,"handled":true,"mode":"chat"}`，
  她的回复经 NapCat 发出（`发送 -> 私聊 … 名单那边我不谈。我自己认得出你，qw。`）。
- `bash scripts/smoke-locked.sh` → `PASS 1843 checks, 10 templates`，退出码 0。

### 顺手修掉的冒烟漂移

- 「改设置要留痕」断言原来查 `group_settings.py` 里的 `bus.publish`，真源搬到 `bot_store` 后
  改成查那边；
- 「四处写入方都要经过总线」从 bot 包缩成 `bot_panel/ingress`（白名单/群设置的账由面板写）；
- `_SHARED` 里删掉 `DATABASE_URL`（bot 已经不该有这个变量，漂移检查不能要求它）；
- webhook 那节的假 `urlopen` 也要应 `/v1/*`（A4b 之后白名单也走 `/v1`）。
## 降级值要冒出来：白名单空表与群设置沿用旧值是「故障」，不是日志（2026-11-14，`be54d21`／`e116d0a`）

### 为什么单独做这一笔

`whitelist._snapshot()` 读不到就沿用上一次、从没有过就是空表（fail closed）；
`group_settings._fetch_row()` 读不到就沿用旧快照。两处兜底本身都对，但过去只有一行
warning：页面全绿、群里没人理、语音永远发不完，**故障与正常长得一样**。

同族的另一笔在面板侧：`POST /v1/bot/groups/{gid}/voice-sent` 在 Redis 不可用时
`used_today` 只能是 0（语音配额显得永远用不完），面板那边也只在函数里 fallback。

### 接线

| 位置 | 记什么 |
| --- | --- |
| `whitelist._snapshot()` 失败、手里有旧值 | 「读 /v1/bot/whitelist 失败，名单沿用上一次」 |
| 同上、手里也没有 | 「现在是空表、谁都进不来」——**fail closed 也必须被看见** |
| `group_settings._fetch_row()` 失败 | 「开关与今日用量沿用上一次」 |
| 面板回 `degraded: true` | 「used_today 降级（Redis 不可用），配额按 0 已用算」 |
| 读到正常值 | `degraded.clear(key)` |

出口三处：bot 容器 `/health` 的 `deps`（= `degraded.summary()`）、`/api/bot/state`
的 `degraded` 列表、app `/health` 的 `bot` 组件（`BOT_HEALTH_URL` 指向 bot 容器时，
把 `deps` 并进 detail 并置 ok=False）。

`BOT_HEALTH_URL` 是**方向性**变量：只该出现在 app 的 env 里，bot 再探自己会递归。
漂移检查因此加了一条 `_DIRECTIONAL` 例外。

### 真机

正常：app `/health` `status= ok`，bot 组件 `还没收到过上报（通道没开过）`；
`docker compose stop bot` 之后：`status= degraded, degraded= ['bot']`，
detail 为「…；连不上 bot 容器（URLError: Temporary failure in name resolution）」；
起回来 6 秒内恢复 `ok`。冒烟 `PASS 1869`。

### 一个自己造的坑（值得记）

第一版 `report()` 在没有 `bot.report` 事件时直接 `return`，于是「容器整个没起来」
这种更严重的情况反而看不见——**「没有坏消息」不等于「好消息」**。改法是两段都走：
先算自己的心跳，再看容器；两段各自都可以把 `ok` 置 False。
### A4b 之后补的一笔：`bus.publish` 也要能没有库（2026-11-14，`63abbda`）

A4b 把 bot 的 `DATABASE_URL` 拿掉后，`bus.publish` 里的 `db.add_event` 在 bot
容器里必然抛 `RuntimeError: 环境变量 DATABASE_URL 没设`——而 `ingress` 的
`bot.message`/`bot.reply`/`bot.report` 与面板那三笔 `bot.*` 全走它。症状不是报错，
是 app `/health` 的 `bot` 组件一直写「还没收到过上报（通道没开过）」。

改法：`publish` 先试直写库，失败就调面板 `POST /v1/events`（kind 只认
`bot./group./whitelist.`，正好覆盖 bot 侧全部 kind，见 `docs/v1-step0-plan.md`）；
两边都不通返回 0 并 warning，**不抛**——事件是账，账写不进去也不该把这条消息弄崩。

真机：bot 容器里 `bus.publish("bot.report", box=None)` → `13905`（先是那行
「直写库失败，改走 /v1/events」的 warning），`/v1/events?kind=bot.report` 读到
`(13905, 'bot.report')`，app `/health` 的 `bot` 组件从「还没收到过上报」变成
「最后一次上报 0.0 小时前」。冒烟 `PASS 1873`。

教训：**拆掉一把钥匙之后，要顺着「谁会用它」走一遍失败路径**。这里冒烟抓不到，
是因为冒烟在 app 容器里跑（app 有 `DATABASE_URL`），那条 fallback 永远不走。
### 接了面板的 bus 补丁（2026-11-14，`29cecb9`）：`client_id` 与有界重试

面板把补丁落成文件（`docs/patches/bus-client-id-retry.patch`，`20d0bb8`），`app/bus.py`
与 `app/db.py` 归这条线，所以由这边决定怎么接。两处**没有照抄**，理由写在提交里：

1. **不给 `db.add_event` 加 `client_id`**：直写库是原子的，只有「走 /v1」这条路存在
   「回包超时、其实已经写进去了」。少改一个签名，就少一处要长期维护的兼容分支；
   `/v1/events` 那边的 `db.add_event_idem` 与 `db/migrations/009_event_client_id.sql`
   已经够用。
2. **重试改成有界**：`REMOTE_BUDGET = 3.0`、`REMOTE_TIMEOUT = 1.5`、**4xx 不重试**。
   这段代码在收消息的路径上（`bot.message`/`bot.reply` 每条都过），面板半死时
   不能让每条消息多等九秒。

真机四组读数：

```
第一个 client_id 投两次  201 {'id': 14199, 'duplicate': False}
                        200 {'id': 14199, 'duplicate': True}      ← 同一个 id
bot 容器 bus.publish     14201（一行，没有重复）
把 API_BASE_URL 指到死端口   id=0，用时 1.20s（预算 3s）            ← 连接拒绝失败得快
event 落库形态            (14246, 'bot.probe', 'bot.probe.057a88131caa4fa0')
```

冒烟 `PASS 1875`。探针留下的 `bot.probe` 行已清干净（8 条）。

## 拆到底：bot 自己的 Redis、自己的配置（2026-11-14，`51c4960`／`7ce01b8`／`96713ba`／`681e672`）

拆进程的第 3、4 步。做这两步时**顺手挖出一个一直在静默生效的故障**。

### 那个故障：bot 的 Redis 一直是「连不上，然后被兜住」

`bot_chat._client()` 原来写的是 `get_settings().redis_url`，而 `app/config.py:72`
的 `get_settings()` 第一件事就是 `_required("DATABASE_URL")`。A4b 之后 bot 容器
**没有**这把钥匙 → 抛 `RuntimeError` → `except` 里 `return None` →
**聊天记忆（`wat:bot:hist:*`）、去重（`wat:bot:seen:*`）、每日额度、醒着态、戳一戳计数
在 bot 容器里全部静默关闭**，而聊天/命令看起来一切正常。

真机证据（改前）：`redis_client` 不存在，`bot_chat._client()` 为 None；
改后：同一条 `message_id` 上报两次，第二次回 `{"handled": false, "detail": "这条处理过了"}`，
`redis-bot` 里出现 `wat:bot:seen:643661539`、`wat:bot:hist:private:100000000`。

### 第 3 步：自己的 Redis

- 新 `app/bot/redis_client.py`：只认 `BOT_REDIS_URL`（缺则 `REDIS_URL`），
  **不经过 `get_settings()`**；连不上返回 None，附 `reset()` 给测试用。
- `bot_chat._client()` 与 `bot_media` 的 Redis 连接都改走它（`bot_media` 不再
  `from ..config import get_settings`）。
- compose 新增 `redis-bot`（`redis:7-alpine`、64mb allkeys-lru、AOF 每秒刷、独立卷
  `redis-bot-data`、`mem_limit 96m`），bot 的 `REDIS_URL` 指向它、`depends_on` 等它 healthy。
  面板那份 redis 从此只有面板自己的键（`wat:bot:groupvoice:*` 属于面板的语音计数）。
- 踩坑：`REDIS_URL` 在 bot env 里**重复定义**了两次 → `docker compose config` 才报
  （`mapping key "REDIS_URL" already defined`），pyyaml 解析是「后者赢」不报错。
  **以后改 compose 先 `docker compose config -q`**，别只用 yaml.safe_load 验。

### 第 4 步：自己的配置

`git mv` 把 bot 专属配置收进 `config/bot/`：`stickers.json`、`stickers/`（13 张卡片）、
`bot-faces.json`、`bot-triggers.json`、`bot-persona.md`、`gsv-voice.json`。

- 路径：`bot_chat.PERSONA_PATH`/`TRIGGERS_PATH`、`bot_segments.FACES_PATH`、
  `stickers.CONFIG_DIR`、`gsv.DEFAULT_PROFILE`、`scripts/make_stickers.py` 的输出目录
  全部指向 `config/bot/`。
- compose 的 bot 服务挂载从 `./config:/srv/config` 收成 `./config/bot:/srv/config/bot:ro`：
  面板的 `gates/litellm/tiers/...` 不再进 bot 容器。
- 宿主上的 `scripts/gsv_server.py` 默认 profile 也改成
  `/root/work-as-team/config/bot/gsv-voice.json`，restart `gsv` 后
  `app.gsv.profile_path()` = `/srv/config/bot/gsv-voice.json`、档位仍是 `(15, 0.95)`/`(999, 0.9)`。

### 真机读数

```
bot REDIS_URL      redis://redis-bot:6379/0；client().ping() True
redis-bot 里的键    wat:bot:seen:* / wat:bot:hist:private:… / wat:bot:brain:2026-11-14
bot 读自己配置      人格前 20 字正常、二级口令 ['执行']、表情名 50、卡片 13
/bot（反代）        HTTP 200、19 293 字节、<nav 计数 0
冒烟               PASS 1896 checks, 10 templates（退出码 0）
```

## P0：`/bot` 这一页按四问重排（2026-11-15，`4a4f601`）

改造理由不是「不好看」，是两处会真断：

1. 旧页面的群设置打的是面板的 `/api/groups`（`fetch("api/groups")`），而反代只透传
   `/bot*` 与 `/api/bot/*` —— 拆成独立容器后那块**永远是空的**，且报错被
   `catch` 吞成一行「读取失败」。
2. 232 行内联 JS 里同时写着接口路径、DOM 选择器与错误文案，改一处要看三遍。

现在的结构是「一屏四问」：**她在不在**（通道胶囊 + 摘要 + 白名单计数）、
**能跟谁说话**（私聊/群两张清单 + 来源）、**群里什么规矩**（图片/语音/每日语音）、
**怎么说话**（15 个开关 + 来源 + 是否需要重启），右侧/下方是**刚才说了什么**
（事件流，按收/发/系统过滤）。

| 文件 | 作用 |
| --- | --- |
| `web/bot.html` | 服务端渲染首屏（清单、开关、最近 20 条事件都在 HTML 里，不靠 JS 才有内容） |
| `web/bot.css` | 全部 `.b-` 前缀；颜色只取面板 token（`var(--line, …)`），浅色主题只覆盖自己的底 |
| `web/bot.js` | 四个写口 + 2 秒轮询（只在新可见时跑）+ 事件按 id 增量插入（最多留 60 条） |
| `app/bot/pages.py` | `GET /api/bot/bot.css`、`GET /api/bot/bot.js`（`FileResponse` + `no-cache`） |
| `app/bot/bot_panel.py` | `state()` 一次给齐 `groups`/`master`/`degraded` |

两个踩过的坑：

- **静态文件必须放 `/api/bot/` 下**：反代只透传 `/bot*` 与 `/api/bot/*`，面板镜像里也没有
  这两个文件；放 `/static/` 或 `/bot.css` 在拆分部署下就是 404。
- **页面里一律绝对路径**：`/bot` 这页挂在反代下，`href="app.css"` 会被解析成
  `/bot/app.css`。二维码 `<img>` 同理（`src="/api/bot/napcat-qr"`）。

### 真机读数

```
/bot（bot 容器内）      200、19 706 字节、<nav 计数 0、standalone-nav 在
/api/bot/bot.css       200 text/css、5 644 字节
/api/bot/bot.js        200 text/javascript、10 245 字节
/api/bot/state         200、6 518 字节（groups 2 个、events 20 条、degraded []）
/bot（经面板反代）     200、20 071 字节、<nav 计数 0、data-save= 15 个、data-gid= 8 个
冒烟                   PASS 1915 checks, 10 templates（退出码 0）
```

冒烟那条 `页面要有写口控件` 也跟着改了：P0 之后行为搬进 `web/bot.js`，页面里只剩
`id="…"` 属性，所以断言查的是 `id="wl-add"`，选择器是否存在由脚本侧那几条负责。

## P2：状态条上看得见「有几条在等她批」（2026-11-15，`1f88f88`）

`/bot` 的状态条多了一个 `#appr` 胶囊，数据来自面板的 `/v1/approvals`（bot 不持库凭据）：

- `app/bot/bot_panel.py` 的 `_approvals()` 带 **10 秒缓存**——页面每 2 秒轮询，不能变成每 2 秒一次跨进程 HTTP；
- 0 条时整个胶囊 `hidden`；1 条直达 `/task/<id>`；多条去 `/approvals`；
- 前端只在 `href` 真的变化时写属性（每 2 秒重设同一个 `href` 会让浏览器重排，就是「闪」的来源之一）；
- 冒烟五条钉住：读口是 `/v1/approvals`、`10.0` 缓存、模板带 `#appr` 与两种去处、前端认 `st.approvals`。

真机读数（bot 容器内）：

```
GET /api/bot/state 的 approvals   {'count': 747, 'ids': [3768, 3766, 3765, 3756, 3754]}
冒烟                              PASS 1936 checks, 10 templates（退出码 0）
```

**747 这个数是真的，而且是数据问题不是显示问题**：`db.waiting_tasks()` 里有大批任务停在
`waiting_approval` 上既没过也没被驳，最早的已经放了一两个月。页面现在把它照原样报出来，
下一步要么清理（批量标停/驳回），要么把徽标改成「最近 7 天新增」。在清理之前，
这个角标只说明「库里堆着历史」，不代表"现在有 747 件要你动手"。

## 待审批积压：按来源清，徽标只数最近七天（2026-11-15，`d01007d`／`a44595b`／`49862a1`）

P2 上线当天，状态条报出 **747 条在等她批**。查下去不是显示问题，是数据问题：

| 维度 | 读数 |
| --- | --- |
| 总数 | `waiting_approval` 752（`status` 分布：`waiting_approval` 750、`cancelled` 3） |
| 来源 | **`created_by='smoke'` 734**、`planner` 13、`qq:100000000` 2、空 4 |
| 时间 | 全是 2026-11 这一周造的（最早 11-06）——**按 >14 天清会一条都清不掉** |
| 台阶 | `human:HG1` 473、`smoke：升级到 L3` 259、`planner` 4、其余零散 |

所以判据从「放了多久」改成「谁造的」：冒烟自己跑出来的任务停在 `waiting_approval`，
没有任何人会批，它们只会顶着徽标。

- `app/prune_approvals.py`（新）：`stale(days, created_by)` 只认 `waiting_approval` 非空
  + `updated_at` 早于 N 天 + 可选 `created_by`；`prune()` 走 `db.resolve_approval(status='cancelled')`
  **不直写 SQL**（等待标记只能由这个函数清，`app/db.py:566` 写了为什么），每条留
  `approval.expired`（id、标题、台阶、放了几天、判据天数、`rule_creator`、actor）；
  默认干跑，`--apply` 才写。
- `scripts/prune-approvals.sh`：容器里跑（库凭据只在 app 容器）。
- 冒烟末尾加**自收尾**：把 `created_by='smoke'` 且还挂着等待标记的任务（每轮上限 500）
  清掉并打印条数——不这么做，库每周涨几百条，徽标永远在报警。

真机执行：

```
bash scripts/prune-approvals.sh --created-by smoke --days 0          # 干跑：会标停 734 条
bash scripts/prune-approvals.sh --created-by smoke --days 0 --apply  # 已标停 734 条
剩余 waiting_approval 19 条（planner 13、qq 2、空 4）
```

徽标同时改成「最近 7 天新增」：`APPROVAL_FRESH_DAYS = 7`，`_approvals()` 返回
`{count, total, ids}`，`count` 只数 7 天内 `asked_at` 的；页面上 `title` 提示
「另有 N 条历史未批」。清理后真机读数 `{'count': 16, 'total': 19, 'ids': [1725, 1724, 1330, 1249, 1111]}`。

教训两条：

1. **「在等」不等于「该有人动手」**。同一个状态列里可能混着真人等审批和测试留下的壳，
   徽标要能分清来源，否则报警会训练人忽略它。
2. **测试数据要自己收**。`created_by='smoke'` 从第一天就有，但没人拿它做过清理口径；
   加一句收尾（顺便把历史欠账慢慢清掉）比事后写脚本便宜。

## P2 收尾：任务号是门牌（2026-11-15，`34ac1f6`／`1f2a28f`／`5140a39`）

IA 文档里 P2 的验收是「计数与面板审批页条数一致」＋「任务号点击跳面板任务页（不在本地展开）」。
计数与深链上一轮已做，这一轮补完后半句与两处瑕疵：

- **任务号变链接**：事件流（服务端渲染与 JS 增量插入两条路都改）把 `task_id` 渲染成
  `<a class="b-link" href="/task/<id>">任务 #<id></a>`，本地不展开任务详情；`.b-link`
  有独立样式（虚线下划线，键盘聚焦有描边）。
- **真的位置在列上**：第一版去 `payload.task_id` 找，实测全是 `None`——`bus.publish(kind, task_id=…)`
  把 `task_id` 当**列**写，payload 里只剩其余字段。模板与脚本改成先用事件的 `task_id`，
  payload 里那份只当兼容旧写法。这一条只有真机渲染才看得出来（静态断言全绿也没用）。
- **时间戳统一格式化**：`app/bot/pages.py` 注册 `shortdt` 过滤器（`2026-11-15T13:24:25.514250+00:00`、
  `2026-11-15 13:24:25+00`、epoch 秒三种都吃，认不出就原样显示），事件流、记得谁、
  承诺账本、群设置四处统一用——之前页面上直接印原始 ISO，一屏十几条全是噪声。

真机读数（bot 容器内）：

```
GET /bot                    200，24 441 字节，b-link: True，/task/3827 在
GET /api/bot/bot.css        200，6 195 字节，含 .b-link
事件流截图                   时刻显示 11-15 13:24，任务号是绿色链接
冒烟                        PASS 1946 checks, 10 templates（退出码 0）
```

教训一条：**「断言里有的」和「页面上看到的」是两件事**。`payload.task_id` 那个错，
三处静态断言都通过，是截图里那行灰字裸露出来的——所以 P0 之后每轮前端改动都用
Edge headless 截一张看。

## 一条命令看五项（`scripts/observe.sh`，2026-11-15，`322caf3`）

五个观测项全在等数据，每次现拼命令会漏项、也会换窗口。这个脚本把窗口固定在
`SINCE_DAYS`（默认 7 天），复用已有的四个脚本，外加语音那一节（上限 + 想用次数 +
那些回复的字数分布）。只读，退出码 `0` = 五项都读到了、`1` = 有项读不了。

**首跑读数（2026-11-15 22:19，7 天窗口）**：

| 项 | 读数 | 结论 |
| --- | --- | --- |
| ① 延迟 | 590 条：纯文字 P50 2.50s / P95 5.01s；带图 n=2；带工具 P50 7.83s / P95 12.87s | 纯文字达标；带图**样本不足**；带工具不压时限 |
| ③ 群工具 | 588 条回复（群 23 / 私聊 565），群里只有 `recall×1` | 群里没有 bash/write，纪律守住 |
| ④ 表情 | 634 条对话，`[[图:名字]]` **0 次**，丢 0 | 还没在真对话里用过（清单进没进 prompt 要另查） |
| ⑤ 承诺 | 账本 3 行，窗口内写入 0、工具调用 0 | **触发不到**：不是「没遇到承诺」 |
| ② 语音 | 上限 25 字；窗口内想用 1 次，回复 23 字 | 25 与 20 的差别还没被数据碰到 |

两条要动手的：

- **⑤ 触发不到**：`promise` 工具在不在她的工具表、`brain/AGENTS.md` 有没有教它什么时候用，
  这两件查完才知道是「prompt 没教」还是「模型不肯用」。
- **④ 表情 0 次**：与 ⑤ 同型——能力在、规矩在，但真对话里没被用过；先确认
  `brain/persona` 的清单那一轮有没有带上（`/bot?debug=1` 的 state 里看 `stickers`）。

带图那一档只有 2 条：判据要 5 条才下结论，别拿 22s 当结论（那两条含千夏合成）。

## 「能力在、但没被调用」的查法（2026-11-15，`b81c45c`）

`scripts/observe.sh` 首跑报出两处 0 次：表情卡与承诺工具 7 天内都没出现。查下来
**能力都没坏，坏的是教法**，而且「窗口内 0」这个读数本身要配历史才读得对。

**三步查法（顺序别反）**：

1. **看代码路径**：`app/bot/bot_chat.py:819` 每轮都 `brain.ask(..., stickers=_sticker_index())`；
   `packages/persona/src/promise.js` 的 `makePromiseTool` 在 `index.js:691` 注册。两处都在。
2. **在容器里活体取证**（不猜）：`stickers.index_lines()` → 13 条；带着清单问一句
   「只回一张表情卡：摸鱼」→ 她的回复就是 `[[图:摸鱼]]`；再问「帮我记一笔：明天下午提醒我浇水」
   → 账本真多一行。**能力是通的**。
3. **数历史**：`grep '\[\[图:' / 'promise(' brain/memory/journal/*.md` —— 表情卡最近一次
   2026-11-07、承诺工具 2026-11-06。都在 7 天窗口之外，所以「窗口内 0」不等于「从没用过」。

**教法缺位**（这次补的两处）：

- 表情卡：以前只有 app 每轮带过来的清单，`brain/AGENTS.md` 里没有「什么时候值得用」的规矩；
  补进「说话之外」一节（名字只能从当轮清单抄、一条最多一张、不跟表情堆、什么场合值得）。
- 承诺：以前只有 `persona/memory.md` 一句「明天给他结果走账本」，没有触发说法；补了独立一节
  「答应过的事要落账」（三个触发说法、`due_at` 怎么填、上限 3 承诺 / 5 追问、同一件事只记一条、
  别写进 `facts.md`）。

**`observe.sh` 加「⑥ 历史对照」**：四项标记各报「窗口内 / 历史共 / 最近一次」，并排除
`[private:probe*` 的探针对话——不然维护者自己的一次验证就会把读数改掉。一句读法写死在里面：
窗口内 0 但历史有过 = 行为问题；历史也是 0 = 能力或教法问题。

验证探针留下的两行账本（`probe-cap`、`probe-cap2`）已从 `promises.jsonl` 删除，文件属主补回 10001。

## Telegram 当第二条聊天入口（M3.26 第一步，2026-11-16，`b512bdd`）

**为什么是它**：QQ 那条腿的可用性绑在 NapCat 的登录态上——整机重启必掉、掉完只能人工扫码
（`docs/deploy-vps.md` §9 写过整机重启与容器重启的区别）。Telegram 的 token 是一个静态字符串，
进程起来就能收，所以这条路的定位不是「再开一个渠道」，而是**NapCat 挂了还能不能跟她说话**。

**这一版只做私聊文字**，三条理由：群判据（`group_gate`）整套是照 OneBot 的字段写的，两种平台的
语义混进一个判据就是下一条 bug；图片/文件/语音在 `bot_media` 里走 NapCat 的 `get_msg`/`get_image`，
Telegram 的 `file_id` 要另取一遍再下载；表情/引用/分条产出的是 OneBot 的段，发出去前用
`bot_segments.strip` 把标记摘掉（摘掉以后是纯文字，不会被当成内容念出来）。

**怎么接的**：`app/bot/telegram.py` 的 `normalise()` 把 update 变成与 `bot_onebot.parse_event()`
同形的事件（`kind`/`qq`/`chat`/`text`/`message_id`），然后复用已有的一切——`bot_chat.route/reply/split`、
`tasks_entry.handle`（`/new`、`确认 <码>`）、`bot_chat.mark_seen`（去重键 `tg:<update_id>`）。
命令仍打本进程的 8010，`/reset` 这条 `answer()` 不管，所以在 `handle()` 里补了与 `ingress` 相同的一句。
**两个线程**（长轮询 + 单 worker）而不是把整条链改 async：`bot_chat`/`tasks_entry`/`bot_onebot`
全是同步 urllib，改 async 的风险远大于收益；单 worker 保证回话顺序。`serve.py` 起它，并把
`telegram` 报进 bot 的 `/health`。

**白名单默认拒绝**：只认 `TELEGRAM_CHAT_ID` 与 `BOT_TELEGRAM_ALLOWED`（逗号分隔，允许空格）。
Telegram 的 bot 是公开可搜的——「配了 token 谁都能聊」等于把私聊机器人变成公开客服。

**启用顺序**（env 改了必须 `--force-recreate`，`up -d` 不会重建容器）：

```bash
# 1. @BotFather 建 bot，token 写进 .env；TELEGRAM_CHAT_ID 先留空
# 2. 重建 bot → 给 bot 发一条消息 → 读 chat id
docker compose up -d --force-recreate bot
curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getUpdates" | head -40   # message.chat.id
# 3. chat id 写回 TELEGRAM_CHAT_ID，再 force recreate 一次
```

日志里应出现 `Telegram 入口起来了（白名单 N 人）`；bot `/health` 的 `telegram` 组件报
「最近一次拉取 N 秒前；收到 A 条、答了 B 条、忽略 C 条、失败 D 条」。没配 token 时它报
「没配 TELEGRAM_BOT_TOKEN，这条路不启动」且 `ok=true`——**没配不是坏**，不该把整页染红。

**这一版没做**（要就说）：图片/文件/语音、群聊、戳一戳、语音回复、`[[分条]]`。

**2026-11-17 决定：接口保留、暂不启用**。没有 `TELEGRAM_BOT_TOKEN` 时 `telegram.start()` 直接
返回 `None`——零线程、零网络请求，`/health` 那条报「这条路不启动」且 `ok=true`，所以它现在是
纯粹的储备件，不影响任何在跑的东西；哪天要用，照上面的启用顺序填 token 即可。

**离线测法**：冒烟节「Telegram 第二条聊天入口」用假 update 验归一化（私聊/群/引用/媒体）、
白名单三种输入、`BOT_TELEGRAM=0` 与没 token 两种关闭态，**一个网络请求都不发**；
`PASS 1993`（VPS，`b512bdd`）。

## 沙箱并发：排队代价、锁的范围、共享挂载（2026-11-17）

两条 e2e，都不花钱（只起 sleep 容器），回答的都是「多盒子之前要不要先给 sandboxd 排队/限流」。

**`tests/e2e_sandbox_queue.py`**（在 app 里跑，走沙箱接口）：

```bash
docker compose exec -T -e PYTHONPATH=/srv app python tests/e2e_sandbox_queue.py
```

VPS 实测（8 个 2 秒任务同时提交）：**墙钟 18.3 秒**，每个任务从提交到真正开始的等待
**p50 = 9.4 秒、p95 = 16.2 秒、最大 16.2 秒**——正好是「(n-1)/2 × 单任务时长」的线性排队。
第二段「先提 20 秒、1 秒后提 1 秒」：短任务被挡了 **19.6 秒**，说明 `_lock` 护住的是
`run → wait → remove` 整段，**不只是 `containers.run`**。所以「目标机是 agent 并发 1」是事实，
不是注释的假象；要给 sandboxd 排队/限流之前，先拿这组数字当基线。

**`tests/e2e_shared_mount.py`**（在 sandboxd 里跑，直连 docker）：

```bash
docker compose exec -T -e PYTHONPATH=/srv sandboxd python tests/e2e_shared_mount.py
```

它证明：同一宿主目录被两个 agent 容器同时 rw 挂载时（1）docker 不报 `already allocated`、
两个容器能同时活着；（2）两个容器写的是同一份实时文件（各 30 行、共 60 行不丢）；（3）
跨容器 `mkdir` 互斥成立（第一个 0、第二个 9）。

**为什么必须直连 docker**：`app/sandboxd.py:143` 的 `with _lock:` 把整段串行起来，走沙箱接口
起两个容器，第二个必然等第一个结束——测出来是「互斥成立」的假绿，而那其实只是沙箱不给你并发。
（也正因如此，`sandbox.run(...)` 不接受 `extra_mounts`：`plan()` 只认目录名、宿主路径由
`_join(host_root(), …)` 自己拼，客户端传绝对路径会被 `Rejected("目录名不合法")` 打回。）

**三个只在真机才现形的坑**（都已写进脚本注释）：

1. **宿主路径 ≠ 容器路径**。`-v` 的左边由宿主上的 docker daemon 解析，要 `/root/work-as-team/
   workspaces/shared`；写 `/srv/workspaces/shared`（容器里的视角）会让容器一个都起不来，报的却是
   「文件不存在」。正解是用 `sandboxd.host_root()`（它就是为这件事写的）。
2. **agent 镜像是 uid 10001**。`shared/` 若是 `root:755`，两个容器都 `Permission denied`，
   看起来像「互斥」，其实是两边都没写进去。测试自己 `mkdir(parents=True)` + `chmod(0o777)`，
   不靠宿主上有人先建好（否则第一次运行永远是红的）。
3. **`remove=True` + 非零退出会抛 `ContainerError`**，而「退出码 9」正是要断言的结论；
   用 `detach=True` + `box.wait()` 才拿得到数字。另外 `entrypoint=["sh"]` 时 `command` 只能是
   `["-c", 脚本]`——多写一个 `"sh"` 会被当成脚本文件名，容器立刻退出。

**跑完必须删容器 + 删 `shared/`**：残留的锁目录会让下一轮 `mkdir` 直接 `File exists`，
于是设计好的失败被当成 flaky 重跑掉。

## 冒烟拆成两份（2026-11-20，拆仓 §1.4 那一步）

拆仓的第一块骨牌是那份 7716 行、同时断言面板与 bot 的 `tests/test_smoke.py`。现在它是两份：

| 文件 | 节数 | checks | 跑什么 |
| --- | --- | --- | --- |
| `tests/test_smoke.py` | 48（panel 47 + both 1） | 1009 | 模板 / 契约 / 网关 / 挂载 / 门禁 / 审批 / 迁移 / `/v1` 提供方 |
| `tests/test_smoke_bot.py` | 54（bot 53 + both 1） | 1005 | 入口面 / 消息形态 / 记忆与人格 / 群聊 / 承诺 / 推送 / `/v1` 消费方 |
| `tests/smoke_common.py` | — | — | 地基：路径、`check()`/`bump()`、失败汇总、聊天额度原值还原 |

**验收判据**：1009 + 1005 = **2014**，等于拆之前那一份的总数。这条等式是这次拆分的全部意义——
两份都绿但总数少了几条，等于悄悄卸掉了几条判据。

三个只在真机/真跑才现形的坑：

1. **顶格的 `checks += N`**（`app/smoke` 里那 5 行，2+4+3+2+3）没被替换成 `bump(N)`。它们加的是
   各模块自己的副本，`finish()` 打的是 `smoke_common` 里的数 → 总数正好少 14。第一版生成器的正则
   要求行首有缩进，这五行是顶格的。
2. **跨节的 stdlib import**：`datetime`/`timezone`/`timedelta` 是原来「日程」那一节（panel 属）才 import 的，
   切完之后 bot 文件里没有这个名字，先是 `NameError` 被一段 `try` 吞掉并打出「这一轮跳过」，
   再由后面的断言以 `IndexError` 的形状炸出来。`smoke_common.py` 现在把这些名字一并 export。
3. **`docker compose run` 建的是新容器**：`docker compose cp` 进常驻 app 的那份测试文件不在新容器里，
   报的是 `can't open file '/srv/tests/test_smoke_bot.py'`。要么 `exec` 进常驻容器、要么 `build app`。

守卫：`python tests/smoke_owners.py`（CI 已跑）比两边节数、比 `both` 那节是不是两边都在、比两份文件各自的
分节指纹——把 bot 的一节贴进面板文件会立刻红。`OWNERS`（101 节，panel 47 / bot 53 / both 1）保留在文件里，
它是这次切分的记录，也是将来把某一节搬回去时的参照。

跑法变成两条（`AGENTS.md`、`scripts/smoke-locked.sh`、CI、快速上手都已同步）：

```powershell
docker compose exec -T app python tests/test_smoke.py
docker compose exec -T app python tests/test_smoke_bot.py
```
