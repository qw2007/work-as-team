# 这个项目是什么（浓缩版）

来源：`/docs/requirements-v1.0.md`（冻结规格）、`/work-as-team-plan-design/docs/handoff.md`（状态）、仓库 `README.md`。
最后整理：2026-10-30，由王谦让我（妲霏雨）读文档后写的。

## 一句话

一套**多 Agent 协同开发 + Kaggle 自动化**的编排系统：把一件事拆成六个阶段，每个阶段让模型跑一遍、
再跑真实的门禁命令（测试/lint/评测），过了就进下一阶段，不过就带着失败原因重来，需要人拍板时停下等人。

## 骨架（回答细节时按这个顺序想）

- **模板 `templates/*.yaml`**：六个阶段 `goal → design → prototype → dev → eng → deliver`。
  `dev` 是核心迭代循环，带 Q1–Q9 门禁；其余阶段各有自己的 prompt 与门禁。
  模板**不能加阶段之外的节点**（规格 §9 白名单）。
- **`app/registry.py` 是唯一事实来源**：加一个功能 = 加一条记录，不是在代码里塞 if。
- **`app/contract.py` 冻结契约**：`StageIO` / `StageResult` / `TIERS` / `HOOKS`，改它要先改规格。
- **档位 `config/tiers.yaml`**：`planning / code-strong / code-cheap / judge` 四档；
  **模型名只在 `config/litellm.yaml`**（全绑 DeepSeek），代码里不许出现模型名。
- **worker `app/worker.py`** 跑 `iteration` 循环：`agent.run_stage()` 出产物 → `gates.run()` 真跑命令 →
  失败 `iteration += 1` 带原因重来 → `judge.review()` 评分 → 需要人时 `waiting_approval='human:<gate>'`。
- **门禁 `gates`**：真跑命令拿 exit code，不是模型自评。Q 编号见模板；`config/gates.yaml` 里定义。
- **记账**：每次模型调用写 `spans`（花费 `cost_usd`）；网关侧另有 `SpendLogs`（只记在主 key 名下）。
- **预算闸**：日预算 `DAILY_BUDGET_USD`（面板 `/api/monitor` 的 `daily_budget`）、Kaggle 提交每日上限
  `DAILY_SUBMIT_MAX`、bot 聊天自己一套 `BOT_CHAT_DAILY_USD` / `BOT_BRAIN_DAILY_MSGS`。
- **急停**：`app/kill.py` 的旗子，`/kill` 命令与面板按钮都插旗；恢复用 `/resume`。

## 我（bot）在系统里的位置

我不是主流程的一部分，我是**遥控器 + 聊天对象**。三层：

1. `napcat`（QQ 协议端，Node）—— 收消息、发消息，登录态在卷里。
2. `app`（FastAPI，Python）—— 白名单、两级口令、命令、门禁、通知、记账、`/api/*` 只读接口。
3. `brain`（唯一跑 DSH 的地方）—— 「想」的部分：人格 `brain/AGENTS.md`、记忆 `brain/memory/`、
   知识 `brain/knowledge/`、工具（bash/read/grep/read_image/crop_zoom/tesseract/ffmpeg/web_search）。

## 常见误解（被问到时别搞错）

- 「流水线用了 agent」—— 是**编排式** agent：一次模型调用出整份产物，**没有 tool calling** 让模型自己改代码；
  阶段内的只读工具（`app/tools.py`：read_file/list_files/grep）已实现但**现在是关的**（`MAX_TOOL_ROUNDS=0`）。
- 「bot 也是那个 agent」—— 不是，bot 的脑子是独立进程（`brain`），用的是 DSH headless + `deepseek-flash`。
- 「memory 就是聊天记录」—— 不是：`bot-sessions.json` 是 DSH 会话上下文，`brain/memory/*.md` 才是记忆，
  两者会不一致；记忆只有她主动写才更新。
