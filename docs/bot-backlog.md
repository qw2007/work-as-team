# Bot 待办（移交给「管 bot 的那个对话」）

这份文件是 **work-as-team QQ bot（M3 已打通）** 的待办清单与接手须知。
本对话（kaggle/面板/运维主线）不再处理 bot；后续 bot 开发请看这里。

## 接手前先读

1. `AGENTS.md` —— 工作区硬约束（沙箱、PowerShell 5.1、模型名只在 `config/litellm.yaml`…）
2. `docs/handoff.md` 第九节（M1 公网入口验收）、第十节（M3 bot 端到端）、第十二节（待做与代做）
3. `docs/deploy-vps.md` 第 8 节（Cloudflare Tunnel + Access）、第 9 节（NapCat）
4. `docs/checklist-m1.md` —— 逐条勾选清单，F1–F6 已验完

## 环境事实

- VPS：`root@121.196.169.10`（**非弹性 IP，重启会变**），仓库 `/root/work-as-team`
- 本机私钥：`.ssh/vps3_ed25519`，`known_hosts`：`.ssh/known_hosts.vps2`
- 小号 QQ `100000001`（昵称 omo）；容器 `work-as-team-napcat-1`（compose profile `bot`）
- 面板：`https://panel.example.com`（Cloudflare Access，登录邮箱 `Wang.qian_@outlook.com`）
- 变量：VPS `.env` 与本机 `.stage/vps-tokens.txt`（`BOT_TOKEN` / `NAPCAT_TOKEN` / `BOT_ALLOWED_QQ` / `BOT_ACTOR`）

## 已踩过的坑（别再踩一遍）

1. **NapCat 重启即掉登录态，只能重新扫码**；`-q <uin>` 快速登录实测无效。
2. **OneBot 上报头是 `X-Signature: sha1=<hex>`，不是 `Authorization: Bearer`**。
3. **回复发送要看 `retcode`**：NapCat 拒绝时也回 HTTP 200。
4. **async 处理器里跑同步 urllib 会堵死事件循环**（回打自己的 8010），必须 `asyncio.to_thread`。
5. **白名单是空串时谁都发不进来**（看着像「bot 不回消息」）。

## 待办（按「收益 ÷ 成本」排序）

1. **告警推送到 QQ**（推荐先做）：`alerts` 表已有人写、没人推。加一段「每分钟扫未关闭告警 → 走现有 bot 通道发到群」。
   复用 `app/bot_onebot.py` 的 `send()`；注意去重（同一个 `dedup_key` 只在 `last_at` 更新时再推）。
2. **`/health` 自检 cron**：每 5 分钟打 `/health`，`degraded` 非空就推 QQ。和 1 共用发送路径。
3. **富媒体与未知消息**：图片/文件现在被 `parse_command` 直接丢弃，至少回一句「只支持文本命令」。
4. **会话记忆**：单账号单群最适合做多轮。先做「最近 N 轮上下文 + `/reset`」；存储建议 redis（已经在栈里）。
5. **命令集扩展**：`/logs <task>`、`/backup`、`/cost today`、`/schedules`（已有）→ 全部走现成 API。
6. **按群分权**：`BOT_ALLOWED_GROUPS` 只是白名单；加「只读群 / 操作群」两级，急停类命令只在操作群可用。
7. **防刷与限频**：同一个人 3 秒内连发时合并；避免误触发重复建任务（与面板双击插两根旗子同源）。
8. **token 轮换流程**：`BOT_TOKEN` / `NAPCAT_TOKEN` 现在写死在 `.env` 无轮换；做一次轮换演练并写进 runbook。
9. **NapCat 快速登录**（可选）：如果能让 `-q` 生效，重启就不用扫码；先确认它在容器里为什么没生效。

## 边界（别越线）

- 模型名只在 `config/litellm.yaml`；模板不许加阶段之外的节点。
- 8010 只绑回环、NapCat WebUI 6099 只回环——别为了省事开公网。
- 花钱的 e2e（`tests/e2e_*.py` 里带模型的）跑前先问用户。

## 开工建议

先做第 1 条（告警推 QQ）：改动集中在 `app/bot_onebot.py` + 一个 60 秒的线程，验证方式是手动插一条 `alerts` 行看群里是否收到，再补冒烟断言。
