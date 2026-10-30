# 目标：bot 的「脑子」搬到 DSH（可持续记忆 ＋ 像人）

> **状态：三步已落地（2026-10-26/27，M3.12）。**
> 已经能用的：私聊聊天转给 `brain` 服务（DSH headless），记忆读 `brain/memory/*`，会话在
> `brain-home` 卷里，`BOT_BRAIN_URL` 灰度开关，大脑挂了自动退回老路（`6fc99fc`）；
> 每天 04:00 的 `POST /digest` 把流水提炼进 `facts/people/state`，宿主 cron 已装
> （`b82cc14`）；主动说话——任务落地说一句，`BOT_PROACTIVE_DAILY=10`、
> 22:00–08:00 闭嘴、`/mute` 能关（`e13357b`）。
> **记忆回传已脚本化**（`ae7f110`，`scripts/pull-brain-memory.sh`：`pull` / `--list` / `--restore`）；
> 但结论变了一半：`memory/`、`persona/` 这类**运行时**记忆**不入库**（2026-10-30 拍板，见 §11 末）。
>
> 已拍板（用户 m02275 与 m02296，2026-10-26）：
> - **记忆进 git，且跟代码一起 review** → 落成主仓库的 `brain/` 子目录（已落地）；
> - **人格按「朋友」来**（会插话、会敷衍、记得你上次说累；不是客服），不合适再调；
> - **要能主动说话**，每天上限 **10 条**（在 2–18 之间可调）；
> - **锁 `@deepseek-ai/dsh@0.2.0-rc.2`**，升级单独一次；
> - **聊的范围不限定**（系统、工作、随便聊都行）。
>
> ⚠ 隐私提醒（用户已知情并选择）：`brain/memory/people/` 会有用户原话，而主仓库会推到
> `origin` 与 `github`。`journal/` 那层已经改成**不入库**（机器流水、天天变），
> 入库的是归纳后的 `state.md` / `facts.md` / `people/*.md`。仓库要公开之前先处理 `people/`。

>
> 与 [`target-agentification.md`](target-agentification.md) 的关系：那份是**流水线阶段内部**的 agent 化；
> 这份是 **bot 那条路**。两者共用「工具白名单 / 循环上限 / 记账」这三条纪律，但代码不交叉。

---

## 1. 一句话目标

把 QQ bot 的「脑子」从「一次 `/v1/chat/completions`」换成「DSH headless 会话」，
让它**跨会话记得住**、**说话像人**，用的是**独立的一把 key**。

---

## 2. 为什么选 A（DSH 当脑子）

| 方案 | 判断 |
|---|---|
| **A. 脑子搬到 DSH** | **选它**。工具循环、skills、会话、上下文压缩、审计都是现成的——`target-agentification.md` 里那张「缺四件」的清单，在这里几乎不用自己写 |
| B. 整个 app 搬到 DSH 环境 | 不做。app 是 FastAPI ＋ Postgres ＋ LiteLLM ＋ NapCat 的 compose 栈，DSH 是 agent 运行时，不是部署平台 |
| C. 只要独立 key 与额度 | 顺手做（见 §9），它是 A 的前置：记账与限额那套反正要建 |

已实测（本机，2026-10-26）：

| 项 | 值 |
|---|---|
| 程序化入口 | `dsh --profile headless [--json] [--session-id <id>] "<任务>"`；`-` 表示从 stdin 读任务 |
| 冷启动 ＋ 一次调用 | **3.6 秒**（本机 Windows，任务「只回三个字」） |
| 多轮 | `--session-id` 续接已持久化的会话 |
| 独立 key | `~/.dsh/.credentials.yaml`（`DEEPSEEK_API_KEY`），与项目 `config/providers.env`、`LITELLM_MASTER_KEY` 互不相干 |
| 独立记账 | `~/.dsh/dsh-usage/usage-ledger.json` |
| 会话目录 | `~/.dsh/sessions` |

**待测（开工第一件事）**：VPS 上的冷启动与内存。4C8G 上已经跑着五个容器（litellm 2g、app、pg、redis、napcat 768m），
多一个 Node 进程的余量必须实测，不能估。

---

## 3. 三层记忆（把「交接文档」那套搬给 bot）

| 我们在这个仓库里用的 | bot 用的 | 谁维护 |
|---|---|---|
| `AGENTS.md`（纪律、红线） | `brain/AGENTS.md` | 人写一次，DSH 每次启动自动读 |
| `docs/handoff.md`（现在到哪、环境坑） | `brain/memory/state.md` | 每天归纳时更新 |
| `README.md` / `requirements`（为什么这么设计） | `brain/memory/facts.md`（稳定事实：它是 妲霏雨、VPS 在哪、能做什么/不能做什么、谁是谁） | 手改 ＋ 归纳追加 |
| 工程日志库 | `brain/memory/journal/YYYY-MM.md`（一行一条，append-only） | 每轮自动追加 |
| 「上次聊到哪」 | `brain/memory/people/<qq>.md`（称呼、偏好、边界、上次的事） | 每天归纳时更新 |
| 我们的会话上下文 | DSH `--session-id bot-<qq>`（短期，最近若干轮原文） | DSH 自己 |

**边界**：会话管「刚才」，文件管「一直」。会话可以压缩、可丢；文件不会——
这正是交接文档能在新会话里复活上下文的原理。

三个细节（弄错任何一个这套就废）：

1. **`DSH_HOME` 必须挂到卷上**。否则容器重启，会话与记忆一起消失，等于每天从零开始。
2. **写入分两段**：每轮立刻 append 一行原始日志（便宜、不丢）；**归纳交给每天一次的 cron**。
   让模型在每轮对话里自己决定写不写记忆，会既慢又乱。
3. **隐私**：`journal/` 与 `people/` 里有用户的私人原话。已定「进 git 且跟代码一起 review」，
   所以它们就在主仓库的 `brain/memory/` 下——**好处是改动可以 diff、可以回滚、可以跟代码一起审**，
   代价是它们会随主仓库推到两个远端。真要公开仓库之前，先把这两个目录挪走或加密。

---

## 4. 「像人」怎么做到

不是更长的 prompt，是六条具体行为。人格文件写**反模式**，不只写正面要求——
正面要求模型本来就照做，反模式才是它露馅的地方。

1. **不列清单、不复述用户、不总结、不解释自己在做什么、不客服腔**；
   允许说「嗯」「等等」「不知道」。
2. **时间感知**（最便宜的拟人手段）：每轮注入「现在是 10-26 21:40，你们上次说话是 3 小时前」。
3. **两段式回复**：冷启动 3.6 秒在 QQ 里等于「它死了」。先回一句极短的应声，正文随后到
   （`bot_chat.split()` 的连发机制正好用得上）。
4. **允许短答**：该回「嗯」的时候就回「嗯」，不是每条都要有信息量。
5. **记忆是主体**：80% 的「像人」来自「它记得」——`people/<qq>.md` 与 `state.md` 注入对话开头。
6. **会承认不知道**：不装懂比装懂像人。

**人格尺度（已定）：朋友。** 会插话、会敷衍、会记得你上次说累；
不奉承、不每句都升华、不把每件事都说成「很好的问题」。

---

## 5. 架构（可灰度、可回滚）

```
QQ ─▶ NapCat ─▶ app(FastAPI) ─▶ bot_chat.route()（chat / command / reply ＋ 新增 agent 态）
                     │
                     └─▶ POST http://brain:8080/ask        （shim，约 30 行）
                                  │ spawn，cwd=/brain，文件权限只到 /brain
                                  ▼
                        dsh --profile headless --json --session-id bot-<qq>
                                  │
                                  └─ 读/写 brain/memory/*（工具受 workspace-write 限制）
```

| 件 | 内容 | 注意 |
|---|---|---|
| sidecar `brain` | `node:22` ＋ **锁版本**的 `@deepseek-ai/dsh`，卷挂 `DSH_HOME=/root/.dsh` 与 `/brain` | 权限 `workspace-write` 只到 `/brain`；**绝不** `danger-full-access`——聊天不带口令，模型不能有任意 bash |
| shim | 拼 task 文本（时间 ＋ 间隔 ＋ 该人记忆摘要 ＋ 用户的话）→ spawn → 解析 NDJSON 取最终消息与 usage → 回 JSON | 并发上限（同一 QQ 串行，不同 QQ 可并行）；90 秒超时 |
| app 侧 | `bot_chat.reply()` 里：`BOT_BRAIN_URL` 非空就走 brain，否则走现在的一次调用 | 灰度全靠这个环境变量 |
| 降级 | 超时/失败 → 回一句人话 ＋ 落日志；**连续失败三次自动停用 brain**（写事件提醒） | 不能让 QQ 那头静默 |
| 可观测 | `/api/monitor` 增加一格「大脑：litellm / dsh」，显示最近一次成功与失败 | 与 MON6 同风格 |

**不在 app 容器里装 Node**：sidecar 是唯一放 Node 的地方，app 只用标准库发 HTTP。

---

## 6. 主动说话（已定要做，纪律比功能重要）

三种触发，全部走事件表，不做心跳轮询模型：

| 触发 | 例子 | 约束 |
|---|---|---|
| 时间 | 早上第一次开机、晚上收尾 | 每天最多 1 条 |
| 事件 | 任务跑完/失败、告警产生、备份成功 | 只在「有内容」时发，复用 `notify` 已有的事件 |
| 追问 | 上次它说过「等结果出来我告诉你」 | 必须真等到结果，不许编 |

纪律（写进 `brain/AGENTS.md`，不是写在代码硬编码里）：

- **每天主动消息上限 `BOT_PROACTIVE_DAILY=10`**（可在 2–18 之间调），超了就攒着；
- **22:00–08:00 不发**（除非是 `error` 级告警）；
- **一条消息只为一件事**，尤其不许「顺便汇报一堆数字」；
- 有 `/mute` 这类开关（复用两级口令体系：口令解锁后可关），关了就一直闭嘴直到打开。

**落地时砍掉了什么（2026-10-27，commit `e13357b`）**——这三条是刻意不做，不是没做完：

| 本来想做的 | 为什么不做 |
|---|---|
| 告警也走主动说话 | `notify.dispatch()` 已经把告警推到 QQ 了，再说一遍＝同一条消息响两次 |
| 定时问候（早上/晚上） | 没有内容的问候是噪音；「一天最多 1 条」也挡不住它每天都来 |
| 追问（答应过要说结果） | 要先有「承诺账本」（记下它说过什么、什么时候该兑现）；没有那本账的「想起来」就是编 |

所以这一版只有一类触发：**任务落地**（`done`／`failed`，水位之后的新任务）。实现是
`app/proactive.py` 的 `tick()`，搭监控线程那趟车每轮扫一遍 `db.recent_tasks(10)`；
第一次运行只记水位、不补发历史。润色走大脑（一句话、不许列数字），大脑挂了退回一句
陈述事实的原话，大脑回「。」就真不说。

---

## 7. 每天一次归纳（成本与淘汰）

- cron 每天 04:00（宿主）：`dsh headless` 跑一句「读今天的 journal，更新 facts/people/state，
  删掉已过期的事，只留结论」，约 $0.001–0.01/天。
- 淘汰规则写进 `AGENTS.md`：`facts.md` 只留稳定事实；每人 `people/<qq>.md` ≤ 40 行；
  journal 按月一个文件，三个月前的压成一段摘要。
- 目标是「忘掉细节、记得结论」——人也这样。

---

## 8. 预算与记账

- 两把 key 三条线：项目厂 key（`config/providers.env`）／网关 key（`LITELLM_MASTER_KEY`）／
  **DSH 自己的 key**（独立额度、独立账单）。
- shim 把每次的 usage 回写 Redis `wat:bot:spend:<YYYY-MM-DD>`——否则 `BOT_CHAT_DAILY_USD` 那道闸对 DSH
  完全无效。
- 每天核对一次：Redis 记账 vs `dsh-usage/usage-ledger.json`，差 >10% 说明哪儿漏记了，写事件提醒。

---

## 9. 判据（不合格就回滚，不看感觉）

1. 隔三天再聊，它能主动提「上次你问过 token 轮换」，不用你先说。
2. 问「我是谁」，它说出称呼与偏好（`people/` 生效）。
3. 抽 10 条回复人工打分：有没有客服腔、有没有列清单、长度像不像人。
4. `brain/` 的改动能在 `git log` 里看到（可审计、可回滚）。
5. 日花费在 `BOT_CHAT_DAILY_USD` 内，Redis 记账与 DSH ledger 差 <10%。
6. 主动消息不超过每天 3 条、夜间不发。

**回滚**：`BOT_BRAIN_URL` 清空 → 立刻回到现在的 litellm 一次调用。**不用发版、不用重建镜像。**

---

## 10. 已定的四件事（原先是待拍板，2026-10-26 定）

| 项 | 定论 |
|---|---|
| 主动说话的频率 | 每天上限 **10** 条（2–18 之间可调），22:00–08:00 不发 |
| 记忆仓库形态 | **主仓库子目录 `brain/`**，跟代码一起 review |
| DSH 版本 | **锁 `0.2.0-rc.2`**，升级单独一次 |
| 它能聊的范围 | **不限定**——系统、工作、闲聊都行 |

开工时按这四条来，不用再问。

---

## 11. 风险清单

| 风险 | 应对 |
|---|---|
| VPS 冷启动比 3.6s 慢得多 | **已实测**：冷 5.4s、热 1.8–4.0s，可以接受；真要更快就等「两段式应声」 |
| 记忆被写歪（模型自己乱改 facts） | 归纳任务只允许**追加或明确替换**，且 `git diff` 可回滚；每天归纳后看一眼 diff |
| 会话文件无限增长 | 每 QQ 一个 session ＋ 定期压缩（DSH 自带 compaction）＋ 每月归档 |
| DSH 升级换 CLI/SDK | 锁版本；升级单独一次提交 ＋ 冒烟 |
| 隐私（用户原话落盘） | `journal/` 不入库；`people/` 随主仓库推远端（用户已知情选择） |
| 成本失控 | 独立 key ＋ 每分钟/每日上限 ＋ 主动消息上限 ＋ 条数闸 `BOT_BRAIN_DAILY_MSGS`（200）＋ 大脑挂了自动退回老路 |

---

## 12. 运维手册（第一步上线时踩出来的）

**部署**

```bash
# 国内 VPS 拉不到 Docker Hub 时，先手动拉基础镜像再打成本地名（compose 就不必再拉）
docker pull docker.m.daocloud.io/library/node:22-bookworm-slim
docker tag docker.m.daocloud.io/library/node:22-bookworm-slim node:22-bookworm-slim
docker compose --profile bot build --build-arg NPM_REGISTRY=https://registry.npmmirror.com brain
docker compose --profile bot up -d brain
chown -R 10001:10001 brain          # 每次 git merge/checkout 之后都要做一次
docker run --rm -v work-as-team_brain-home:/h alpine:3.20 chown -R 10001:10001 /h   # 只在卷第一次建时
```

**灰度**

```bash
# 开：写进 .env 再重建 app（app 只在启动时读环境变量）
BOT_BRAIN_URL=http://brain:8080  →  docker compose up -d app
# 关：清空那一行 → docker compose up -d app     （记忆文件不会丢）
curl -s localhost:8088/health           # {"ok":true,"profile":"headless",…}
curl -s localhost:8088/ask -d '{"chat":"100000000","text":"在吗"}'
```

**记忆回传**（`memory/`、`persona/` 是运行时记忆，不入库；抓取与恢复都走脚本）

```bash
scripts/pull-brain-memory.sh                    # 抓一份到 _audit/memory/<YYYYmmdd-HHMM>/
scripts/pull-brain-memory.sh --list
scripts/pull-brain-memory.sh --restore [目录]    # 推回 VPS + chown 10001 + 重启 brain
```

插件读不到 `facts.md`/`state.md`/`persona/appraisal.md` 时**静默**按「第一次见」处理，
所以 `/health` 有 `memory` 组件盯着（缺文件 = degraded）。

**坑（都踩过）**

- `headless` 是 DSH **自带** profile，`--from-default-profile headless` 会报
  `profile "headless" is shipped and cannot be a custom profile target`；直接 `dsh headless …`。
- 卷首次创建是 root 属主 → `EACCES: mkdir '/home/omo/.dsh/profiles/headless'`；镜像里先建目录并 chown。
- bind-mount 进来的文件是 root 的 0644，容器里 uid 10001 写不动 → `chown -R 10001:10001 brain`。
- **别在 Dockerfile 里 `apt-get`**：这台 VPS 上一次 `apt-get update` 卡了 13 分钟；
  `node:22-bookworm-slim` 自带 ca-certificates，一个包都不用装。
