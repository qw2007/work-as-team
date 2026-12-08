# 工作区指令

这个仓库是「多 Agent 协同开发与 Kaggle 自动化系统」。规格已冻结，交付路线 D1–D10 已走完
（`main` 停在功能完成态）。**现在缺的是验证欠账，不是新功能**——冒烟与页面视觉复核见
`work-as-team-plan-design/docs/handoff.md` 第五节。

## 开工前读三分钟

1. [`work-as-team-plan-design/docs/handoff.md`](https://github.com/qw2007/work-as-team-plan-design/blob/main/docs/handoff.md) —— **当前状态、环境坑、没做完的事、开工清单**
2. [`README.md`](README.md) —— 每个模块为什么这么写（带反事实，读完基本不用读代码）
3. [`docs/requirements-v1.0.md`](docs/requirements-v1.0.md) —— 冻结的规格，改需求先改这里

## 验证（改完必须跑）

```powershell
docker compose exec -T app python tests/test_smoke.py     # 面板那一半（纯数据断言，只有一条到网关 /key/info 的只读 GET，不花钱，约 10 秒）
docker compose exec -T app python tests/e2e_sandbox.py    # 起真容器验挂载矩阵，不花钱
```

bot 那一半的冒烟**不在本仓**（拆仓时 `tests/test_smoke_bot.py` 跟 `app/bot/` 一起搬走了），
在 `D:\DSh\work-as-team-bot` 里跑：`python tests/test_smoke_bot.py`。

需要网络与模型的 e2e（会花钱，别默认跑）：
`tests/e2e_task.py`、`tests/e2e_gates.py`、`tests/e2e_scan.py`、`tests/e2e_kill.py`、`tests/e2e_keys.py`、`tests/e2e_eval.py`、
`tests/e2e_schedule.py`（真等一个 cron 到点建任务，约 $0.001/次；会留下已 cancelled 的任务与旗子，属设计）。

注意 `tests/` 是**打进镜像**的（`COPY tests ./tests`），改完测试要么 `docker compose build app`，
要么 `docker cp` 进去再跑。

## 这台机器的硬约束

- **`workspace-write` 下，docker 与 `git push` 一定先被沙箱拒一次**（`npipe` / `signal pipe`）。被拒后按原样重试并申请
  `danger-full-access`，**不要换个写法绕**——绕过去会变成「偶尔能跑、偶尔不能」。
  会话本身已经是 `danger-full-access` 时（例如审计会话）这次拒绝不会出现，别以为自己漏了一步。
  但报 `The system cannot find the file specified` 的**不是沙箱**：那是 Docker Desktop 没起，
  先 `Start-Process 'C:\Program Files\Docker\Docker\Docker Desktop.exe'`，别去申请越权。
  不过**启动 Docker Desktop 这条命令本身也要越权**：在 `workspace-write` 下 `Start-Process`
  能让 UI 进程活着，后端引擎却起不来（`\\.\pipe\dockerDesktopLinuxEngine` 始终不存在、
  当天 `%LOCALAPPDATA%\Docker\log` 没有新日志）；越权启动几秒就 ready。
- **桌面的 `powershell.exe` 是 5.1；DSH 工具里跑命令的 shell 实测是 pwsh 7.6.7**（`$PSVersionTable.PSVersion`）。
  两条都按最坏情况写：读写文本走 `[System.IO.File]::ReadAllText/WriteAllText($p, $t, (New-Object System.Text.UTF8Encoding($false)))`；
  写内容用 `write` 工具，**不要用双引号 here-string**（5.1 下 `@"..."@` 会把 `` `a `` 解释成 BEL）。
- **`curl.exe` 对所有 HTTPS 返回 `000`**。验外网 HTTPS 进容器用 python `urllib`。
- **Docker Desktop 会自己掉线**。`docker ps` 报 `cannot find the file specified` 就是它没起，
  先 `Start-Process 'C:\Program Files\Docker\Docker\Docker Desktop.exe'`。

## 不许越过的线

- **模型名只在 `config/litellm.yaml`**，代码里不许出现；档位映射只在 `config/tiers.yaml`。
- **模板不能改图结构**：`templates/*.yaml` 只能换 prompt / 门禁 / 读写矩阵 / 审批点，不能加阶段之外的节点、
  不能加载代码、不能引入新角色（规格 §9 的白名单）。`replaces:` 是声明，不是运行时重定向。
- **`app/contract.py` 是冻结契约**（`StageIO` / `StageResult` / `TIERS` / `HOOKS`）。要改先改规格。
- **`app/registry.py` 是唯一事实来源**。加一个功能 = 加一条记录，不是加一个 if。
- **选插件/选 skill 先查生态，别只看手里有什么**：说到「有没有现成的插件/技能」时，
  必须先查 web / GitHub / 插件市场（`web_call search.run`，`platform: github` 也行），
  再回答。镜像里装了什么不等于社区里有什么——2026-10-27 我就把「brain 镜像的 288 个包里
  没有视觉增强」答成了「没有」，而社区里 `dsh-crop-zoom`、`dsh-rapid-ocr-ui`、`modlens`
  都做这件事。

## 提交

中文提交信息，一次一件事。目前只有一个远端：

```powershell
git push github main
git log --oneline -1; git rev-parse github/main   # 两处必须相等
```

2026-12 拆仓与历史重写之后 gitee 的 `origin` 已不存在；之前「推两个远端（origin + github）」的写法作废。
要恢复镜像，先 `git remote add origin <url>` 再 `git push --force origin main`（历史已被重写，只接受强制推送）。

## 工程日志

本工作区在 `~/.dsh/incident-journal.yml` 的 `active_workspaces` 里。出现「原来以为是 X、实测是 Y」、
「值得留下的做法」、「一个设计立场及其约束边界」时，按 `incident-journal` 技能先写进
`.incident-journal-staging/`，用户说「落盘」才搬进 `D:\DSh\offer`。

staging **已在 2026-10-21 落盘**（`offer` 库 `8c49f94`，of-0035–of-0051，17 条）。目录里**现在有 2 条新条目**
（MON2 读死端点、急停恢复把历史任务拖回队列），目录存在是正常的。
新条目照旧先写 staging；落盘时按库当前最大编号**整体重排**（当前最大 of-0051），别沿用 staging 里的旧编号。
