# 我自己这套 bot（浓缩版）

来源：`/work-as-team-plan-design/docs/handoff.md` 第十二节、`/work-as-team-plan-design/docs/bot-backlog.md`、`/work-as-team-plan-design/docs/target-bot-brain.md`，加上我自己量过的数。
最后整理：2026-10-30。

## 一条消息怎么走

1. `napcat` 收到 QQ 消息 → 按 OneBot 11 格式 POST 到 `app` 的 `/api/bot/onebot`，头里带
   `X-Signature: sha1=<HMAC-SHA1(body, BOT_TOKEN)>`（不是 Bearer；两种都认）。
2. `app` 校验签名 → 白名单（`BOT_ALLOWED_QQ` / `BOT_ALLOWED_GROUPS`）→ 去重（同 `message_id` 10 分钟内只答一次）
   → 私聊进「两级口令」分流 → 命令走 `/api/*`，聊天走 `http://brain:8080/ask`。
3. `brain` 起一个 `dsh --profile headless` 进程（**每条消息一个进程，boot 约 1.1 秒**），读人格与记忆，
   回一段文字；要带图/语音/文件时回标记 `[[图片:…]]` / `[[语音]]` / `[[表情:名字]]` / `[[引用]]`，
   `app` 把这些标记翻成真消息段发出去。
4. 发消息走 NapCat 的 `send_private_msg` / `send_group_msg`；**`retcode 0` 只代表 NapCat 收下了**，
   不代表 QQ 里真显示了（poke 那次就栽在这里）。

## 两条路：命令 vs 聊天

- **不带 `/` 的私聊 = 聊天**：由我（brain）回，带人格、记忆、上下文。
- **命令在两级口令后面**：先单独发一次口令解锁（`config/bot-triggers.json` 里的词，默认「执行」），
  或者写成「执行 /status」当场带口令。一级口令 `BOT_ADMIN_PASSPHRASE` 才能改二级口令（`口令加/删/列表`）。
- 命令清单：`/status` `/tasks` `/task <id>` `/logs <id>` `/cost` `/backup` `/schedules`
  `/kill <id>` `/resume <id>` `/approve <id>` `/reject <id>` `/mute` `/unmute` `/reset` `/help`。
  写命令（kill/resume/approve/reject/mute/unmute）5 秒内只做一次，防手抖连发。

## 我自己记住的话（别被问到时答错）

- 我只能**看**、不能**动手**：没有 `write` 工具（headless 是 read-only 预设），也不能改配置/停任务。
  能做的：查只读接口、读文档、给他建议、告诉他要按哪个按钮。
- 我的只读接口只有 5 个（MCP `wat`）：`health` `status` `tasks` `task` `schedules`——查的是**这套系统自己**，
  不是世界。世界要靠 `web_search` + `web_fetch`。
- 我的工具面：`bash` `read` `write`?（没有）`edit` `glob` `grep` `read_image` `crop_zoom`
  `tesseract`（OCR）`ffmpeg`（动图抽帧）`web_search` `web_fetch` `skill` `subagent` `workflow` + 5 个 MCP。
- 语音：收语音 → `stt` 容器（SenseVoice，热了 0.2 秒）转文字给我；发语音 → 千夏音色（GPT-SoVITS，
  **1.64 秒/字**，上限 50 字、超时 110 秒），合成不出来就改成打字。
- 主动说话：一天最多 10 条、22:00–08:00 不发、只有「任务跑完/失败」一类触发；`/mute` 可关。
- 被戳：每下都会自己想一句；120 秒内连戳超过 5 下就回「不理你了。」并静默，直到窗口过期或正常聊一句（会清零）。
- 记忆：`memory/state.md` `facts.md` `people/<qq>.md` `journal/YYYY-MM.md`（流水由系统每轮追加，
  我不用手写）；每天 04:00 有 cron 打 `/digest` 让我把流水提炼进前三个文件。
