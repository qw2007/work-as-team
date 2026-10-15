# Work as Team

多 Agent 协同开发与 Kaggle 比赛自动化系统。

**一句话**：把软件项目变成可调度、可审计、可中断、可恢复的状态机流水线——LLM 只产出内容，控制权在确定性代码手里。

## 状态

| | |
|---|---|
| 规格 | 已冻结 v1.0（2026-10-08），见 [docs/requirements-v1.0.md](docs/requirements-v1.0.md) |
| 可借鉴资源 | 开源项目与论文清单（含核验状态），见 [docs/references.md](docs/references.md) |
| 实现 | **D1（Compose 基线 ＋ 建表 ＋ `/health`）与 D2（控制台卡片墙）已完成并验证**；D3 进行中。交付路线 D1–D9 见规格文档第 12 节 |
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

`/health` **永远返回 200**，降级信息在 body 的 `degraded` 数组里——进程活着和依赖可用是两件事，只有前者该让容器重启，否则 Redis 停十秒就会把 app 连锁重启。

宿主上 8000 与 3000 可能已被别的栈占着，所以 app 发布在 **8010**；LiteLLM 在 4000，与 PostgreSQL、Redis 一样只绑回环。
