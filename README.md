# Work as Team

多 Agent 协同开发与 Kaggle 比赛自动化系统。

**一句话**：把软件项目变成可调度、可审计、可中断、可恢复的状态机流水线——LLM 只产出内容，控制权在确定性代码手里。

## 状态

| | |
|---|---|
| 规格 | 已冻结 v1.0（2026-10-08），见 [docs/requirements-v1.0.md](docs/requirements-v1.0.md) |
| 可借鉴资源 | 开源项目与论文清单（含核验状态），见 [docs/references.md](docs/references.md) |
| 实现 | **D1（Compose 基线 ＋ 建表 ＋ `/health`）、D2（控制台卡片墙）、D3（配置页 ＋ Key 输入 ＋ 发任务）、D4（六阶段自动跑通 ＋ 任务详情页）已完成并验证**；D5 未开始。交付路线 D1–D9 见规格文档第 12 节 |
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
docker compose up -d --build
```

控制台 <http://127.0.0.1:8010/>。**它自己就是流程图**：每个盒子一张卡片，卡片上的灯每 2 秒从 `/api/activity` 刷新一次；`/api/registry` 只在页面加载时取一次（结构不变，状态才变）。

发一个任务，后台 worker 每 2 秒扫一次队列，**一次只认领一个阶段**：跑完就推进一步、把任务放回队列，下一阶段是下一次认领的事。第 ② 页 <http://127.0.0.1:8010/task/1> 把这次任务摊开：每一步是哪个模型答的、用的是哪一版 prompt（版本 ＋ sha256 前 12 位）、花了多少钱、为什么前进，以及六个阶段各自产出的文档正文。

**worker 没有 reaper**：进程正好在阶段中途被杀，任务会停在 `running`。目前靠人在第 ② 页看见并重发，D7 做急停／恢复时再定「卡多久算死」。

第 ⑤ 页在 <http://127.0.0.1:8010/config>：**档位 ＋ Key ＋ 模板 ＋ 预算 ＋ 门禁集**。往里填一把 provider Key（例如 `DEEPSEEK_API_KEY`），保存后跑一次

```powershell
docker compose up -d --force-recreate litellm
```

四个档位就活了——`config/providers.env` 是 `env_file`，**只在容器创建时读一次**，所以重启进程没用，必须重建容器。页面把这条命令直接写给你。

两个刻意的只读：**「档位 → 模型」只能改 `config/litellm.yaml`**（那是网关读的文件，从网页改它等于往一个带注释的 yaml 里塞第二个写入者），**模板只能改 `templates/*.yaml`**（它是 git 里的数据）。配置页真正的价值是把这三份数据对起来给你看：某个档位引用的环境变量到底填了没有。

`/health` **永远返回 200**，降级信息在 body 的 `degraded` 数组里——进程活着和依赖可用是两件事，只有前者该让容器重启，否则 Redis 停十秒就会把 app 连锁重启。

宿主上 8000 与 3000 可能已被别的栈占着，所以 app 发布在 **8010**；LiteLLM 在 4000，与 PostgreSQL、Redis 一样只绑回环。
