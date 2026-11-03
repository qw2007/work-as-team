# 系统内容只在活跃态可谈（2026-11-03）

## 一句话

她跟人聊天时**不再自带系统知识**：机器参数、部署、面板、任务、告警这些只在「活跃态」——
也就是他用口令解锁后的那段时间（默认 **10 分钟**）——才出现在她的开场指令里；过期后她连文件路径
都看不到，主动推送也只剩「承诺到点」和「掉线恢复」。

## 定下来的四件事（用户 2026-11-03 拍板）

| 项 | 决定 |
| --- | --- |
| 系统内容可见性 | 只在活跃态（口令解锁，默认 10 分钟）可谈 |
| `AGENTS.md` 那两节 | **搬**：环境事实、项目问答的办法移出常驻文件，改成「解锁后才给」 |
| 群聊 | **保持现状**（本来就只注入 `facts.public.md`，且有 factsNote 纪律） |
| 健康告警 | **保留**，但正文脱敏：只说「哪个组件不通、几个、去面板」，完整原因留在日志与 `/health` |
| 任务落地推送 | **关**（`BOT_PROACTIVE_TASKS` 默认空）：想看就 `/status`、`/tasks` 或面板 |
| 承诺/追问、掉线恢复 | **保留**——前者是两个人的事，后者是「她掉过线」这种必须让人知道的事 |

## 实现（四处，全部是我们自己的文件，插件零改动）

1. **`brain/persona-wiring.mjs`**：新字段 `systemOnly`。`memory/state.md` 与新增的
   `memory/facts.system.md` 都标上；`promptLine(peopleRel, { group, unlocked })` 在
   `!unlocked` 时跳过它们。**这是唯一能硬的一条**：路径不出现，她就不会去读。
2. **`app/bot_chat.py`**：`DEFAULT_UNLOCK_MINUTES = 30 → 10`；`reply()` 里
   `brain.ask(..., unlocked=bool(gate(chat)))`——`gate` 读 Redis（`wat:bot:gate:<chat>`，
   机器重启即回锁），它就是「活跃态」的唯一来源。
3. **`app/brain.py` + `brain/server.mjs`**：`ask(..., unlocked=False)` → body 带 `unlocked`；
   `/ask` 只认真正的布尔或 `"true"`（字符串 `"false"` 不许打开）；`ask()` 里
   `promptLine(..., { group, unlocked })`，并且**未解锁时补一句**「系统与项目的细节这轮没解锁：
   不要说，也不要去翻 `/docs` 或 knowledge」。
4. **`scripts/healthcheck.sh`**：DEGRADED 的 QQ 正文改成
   「有个组件不通：napcat（1 个）。详情看面板 …/health」；`degraded_why`（含隧道命令那种）
   只进 `logs/healthcheck.log`。

## 为什么 `facts.system.md` 必须单独一份

`memory/facts.md` 的**内容**是**插件**注入的（每轮私聊都注入，预算 500 字符）。所以系统行留在
`facts.md` 里，无论我们这边怎么过滤都藏不住。做法是把系统行**搬出去**：

- `memory/facts.md` → 只留「他这个人」的稳定事实（偏好、习惯、答应过的事）。
- `memory/facts.system.md` → 机器/部署/面板/接口/任务怎么查。插件不读它；只有我们按解锁状态
  决定要不要把它的路径列进开场指令。

## 诚实边界（别把它当成信息隔离）

- **软边界仍在**：`read`/`grep`/`docs`/`bash` 都没收。没解锁时她**可以**翻 `/docs`、
  可以 `nproc`。AGENTS.md 里那句「不要找」与 `/ask` 那句「不要说」是纪律，不是权限。
  真硬隔离要给群聊/未解锁会话换一套没有 `bash`/`read` 的 profile（`dsh --patch` 可做，
  另一笔钱，见 handoff 里「群 profile 的代价」）。
- 文件名叫 `facts.system.md` 本身就泄露「有系统事实」。可接受：她知道有，但读不到路径就不会主动读。
- 未解锁时她的项目上下文是空的 → 可能重复问「我们在做什么」。解锁后读一次就恢复。
- 群聊那条线没有口令这一层，只能靠 `factsNote` 纪律（已实测她守得住：群里问核数回了「这个我查不到」）。

## 验收（冒烟 9 条 + 真机三步）

冒烟断言：`systemOnly` 存在、`facts.system.md` 在表里、`promptLine` 真按 `unlocked` 过滤、
`/ask` 传 `unlocked` 且只认布尔、未解锁那句「不要说」在、`reply()` 用 `gate(chat)`、默认 10 分钟、
任务开关只认显式开启、关着也推进水位。

真机：
1. **未解锁**私聊问「项目现在什么情况」→ 应回「要口令解锁」类的话，且 `[timing]` 的 `tools` 里没有 `read`/`docs`。
2. 发二级口令（`config/bot-triggers.json` 里的词）→ 再问同一句 → 正常答，且 `tools` 出现 `read`/`mcp__wat__docs`。
3. `redis-cli del wat:bot:gate:private:<qq>`（模拟 10 分钟过期）→ 再问 → 回到「不说」。
