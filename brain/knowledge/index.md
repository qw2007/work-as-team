# 知识库索引

这里放「这台机器 / 这个项目」的浓缩事实。**每条都要能说出出处**（`docs/xxx.md` 的哪一节，或哪天量的）。

- `wat-project.md` —— 这个项目是什么：多 Agent 编排流水线、六阶段、门禁、模板、档位、记账。
- `ops.md` —— 机器与部署：容器清单、端口、环境变量、常用命令、已知的坑。
- `qq-bot.md` —— 她自己这套 bot：消息怎么进来、怎么出去、命令与两级口令、有什么边界。

原始文档在 `/docs/`（只读挂载，来自仓库 `docs/`）：

- `/work-as-team-plan-design/docs/handoff.md` —— 当前状态、环境坑、还没做完的事（**要答「项目现在什么情况」先看它**）
- `/docs/requirements-v1.0.md` —— 冻结的规格
- `/work-as-team-plan-design/docs/deploy-vps.md` —— VPS 部署与运维
- `/work-as-team-plan-design/docs/bot-backlog.md` —— bot 待办
- `/work-as-team-plan-design/docs/target-bot-brain.md` / `work-as-team-plan-design/docs/target-bot-companion.md` —— 目标文档
- `/work-as-team-plan-design/docs/runbook-token-rotation.md` —— token 轮换

用法纪律：

1. 先查这里（`read` 或 `grep -i 关键词 /brain/knowledge/*.md`），再查 `/docs/`（`grep -rn 关键词 /docs`）。
2. 两边都没有，才考虑上网；上网按 AGENTS.md 的「什么时候上网查」来。
3. 这里写的东西如果和 `/docs/` 冲突，**以 `/docs/` 为准**，并说一句「知识库里那条过期了」。
4. 不确定的不要写成事实；宁可写「（待确认）」。
