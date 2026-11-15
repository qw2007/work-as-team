# Bot 待办（移交给「管 bot 的那个对话」）

这份文件是 **work-as-team QQ bot（M3 已打通）** 的待办清单与接手须知。
本对话（kaggle/面板/运维主线）不再处理 bot；后续 bot 开发请看这里。

## 接手前先读

1. `AGENTS.md` —— 工作区硬约束（沙箱、PowerShell 5.1、模型名只在 `config/litellm.yaml`…）
2. `docs/handoff.md` 第九节（M1 公网入口验收）、第十节（M3 bot 端到端）、第十二节（待做与代做）
3. `docs/deploy-vps.md` 第 8 节（Cloudflare Tunnel + Access）、第 9 节（NapCat）
4. `docs/checklist-m1.md` —— 逐条勾选清单，F1–F6 已验完

## 环境事实（2026-10-30 复核）

- VPS：**当前 `root@115.29.8.53`**（IP 换过至少五次：`121.196.169.10` → `121.41.195.96` →
  `121.41.200.199` → `115.29.10.195` → `115.29.8.53`；换 IP 后 SSH 要带
  `-o StrictHostKeyChecking=no` 重写 known_hosts），仓库 `/root/work-as-team`
- 本机私钥：`.ssh/vps3_ed25519`，`known_hosts`：`.ssh/known_hosts.vps2`
- 小号 QQ `100000001`（人格名 **妲霏雨**，2026-10-28 从 omo 改名）；容器 `work-as-team-napcat-1`（profile `bot`）
- 面板：`https://panel.example.com`（Cloudflare Access，登录邮箱 `Wang.qian_@outlook.com`）
- 变量：VPS `.env`（`BOT_TOKEN` / `NAPCAT_TOKEN` / `BOT_ALLOWED_QQ` / `BOT_ACTOR` /
  `BRAIN_DEEPSEEK_API_KEY`（独立 key，第 45 行）/ `GSV_URL` / `GSV_TIMEOUT=110` /
  `BOT_VOICE_MAX_CHARS=50` / `MAX_TOOL_ROUNDS=0`）与本机 `.stage/vps-tokens.txt`
- 七个容器：`app`(512m) `brain`(1536m) `stt`(1024m) `napcat`(768m) `litellm`(2048m)
  `postgres`(640m) `redis`(192m)，另加宿主 systemd `wat-gsv.service`（千夏 TTS，`172.18.0.1:7070`）
- 磁盘 40 GB 已用 21 GB（剩 17 GB）；4 核 / 7.7 GB（可用 ~5 GB）
- **完整约束清单只有一处**：`docs/target-bot-companion.md` §6（含网络可达性、延迟、权限、备份陈旧、`docker.sock` 风险）


## 已踩过的坑（别再踩一遍）

1. **NapCat 重启即掉登录态** —— **容器重启已修**（`ACCOUNT` 环境变量，见 §12 第 1 条）；
   但**整机重启 / 隔夜仍要扫一次**：登录 token 会被 QQ 判失效
   （`快速登录错误： 你的用户身份已失效…`）。`-q <uin>` 无效是因为镜像 entrypoint
   压根不读命令行参数，只读 `ACCOUNT`。
2. **OneBot 上报头是 `X-Signature: sha1=<hex>`，不是 `Authorization: Bearer`**。
3. **回复发送要看 `retcode`**：NapCat 拒绝时也回 HTTP 200。
4. **async 处理器里跑同步 urllib 会堵死事件循环**（回打自己的 8010），必须 `asyncio.to_thread`。
5. **白名单是空串时谁都发不进来**（看着像「bot 不回消息」）。
6. **`Up` ≠ 可用**：OneBot 的 3000 端口只在登录成功后才监听。`curl /get_login_info` 的
   三种结果——拒绝连接＝没登录，403＝服务活着但没带 token，200＋`retcode 0`＝真的好了。
7. **`POST /api/bot/onebot` 回 200 不代表处理了**：白名单拒绝、回复发送失败也都是 200，
   真相在响应体（`{"ok":true,"handled":true}`）。

## 待办（按「收益 ÷ 成本」排序）

0. ~~**聊天模式**~~ —— **已做并实测**（M3.6，`9e5367a`）。落成的样子：私聊里不带 `/` 直接聊天，
   `/` 开头（或第一个词正好是中文别名，如「急停 3」）仍是命令；人格在 `config/bot-persona.md`
   （bind-mount，改完不用重建）；历史在 Redis（`wat:bot:hist:<kind>:<号>`，8 条 / 30 分钟过期，
   与命令共用）；两道闸 `BOT_CHAT_DAILY_USD`（默认 0.5）与 `BOT_CHAT_RATE_SECONDS`
   （默认 5，**只拦群聊**；白名单私聊不限速）。
   聊天走后台任务（模型一轮十几秒，不能在 NapCat 的上报请求里 await），回复按 900 字切块最多 3 段。
   实测（2026-10-26，app 容器内探针）：上报 `0.02s` 回 `{"ok":true,"handled":true,"mode":"chat"}`；
   Redis 里落 `他/妲霏雨` 两条；第二轮记得第一轮内容；`wat:bot:spend:<日期>` 记 `0.00008205`；
   限速第二次即 `True`（TTL 10）；`/reset` 后历史 `4 条 → 0 条`。**真机闭环**：用户在小号私聊里
   随便发一句不带 `/` 的话，QQ 里收到了 妲霏雨 的回话（2026-10-26 确认）——从 NapCat 上报、
   白名单、分流、后台任务、模型、`send()` 到收件箱，整条链路都通了。冒烟第 23 节钉住这些纯函数。
   群里仍只回命令、要 @——群聊高频回话是拿小号换封号。
1. ~~**告警推送到 QQ**~~ —— **已完成**（M3.5，`f12298a`）：`notify.CHANNELS` 第三个渠道 `qq`，
   推给 `BOT_ALLOWED_QQ` 里第一个号，掉线记 `failed` 带原始异常。
2. ~~**`/health` 自检 cron**~~ —— **已做**（M3.8）：宿主 cron `/etc/cron.d/wat-health` 每 5 分钟跑
   `scripts/healthcheck.sh`；`DOWN` / `DEGRADED` / `status != ok` / **`DRIFT`** 四种情况都会调
   `docker compose run --rm -T --no-deps app python -m app.alerts --kind health …`。
   `DRIFT`（2026-10-30 加）只看**被跟踪文件**：`git status --porcelain --untracked-files=no` 非空
   （有人在 VPS 上手改了入库文件）或 `git rev-list --count HEAD..@{u}` > 0（落后远端）。
   用独立 `--dedup-key health/drift` 与 6 小时静默，免得常驻告警把真正的掉线淹掉；
   `.env`、`config/providers.env`、`rotate-keys.py`、`/root/gsv` 这些非跟踪文件不算违规。
   加它的理由很具体：今天两次 `merge --ff-only` 被 `scp` 覆盖过的文件挡住——挡住是好事，
   **悄悄改了且没人知道**才是要防的。**一处诚实的局限**：VPS 上是靠 bundle 同步的，
   `origin/main` 停在 `b9cfd20` 不再前进，所以「落后远端」那一半在 VPS 上永远不会触发；
   它在会 `git fetch` 的机器（开发机、CI）上才有效。真机实测（2026-10-30）：
   干净工作树不报、弄脏一个被跟踪文件就写 `DRIFT 工作树有未提交改动： M docs/handoff.md`
   并落一条 dedup 后的告警（同一分钟内第二次只 `count +1`，不再叫人）。
   **不走 HTTP 端点、不另写一套投递**：`app/alerts.py` 直接调 `db.upsert_alert` + `notify.dispatch`，
   和监控线程同一个函数（面板第 ④ 页亮、QQ 收到私聊、静默窗口内重复的只 `count +1`）。
   用 `compose run` 而不是 `exec`，是为了 app 容器自己躺着时也能发——那正是最要紧的场景。
   `--dry-run` 只落库不叫人，测管道用（`HEALTH_ALERT_DRY=1` 让脚本带上它）。
3. ~~**富媒体与未知消息**~~ —— **已做**（M3.7）：`parse_event` 给事件加了 `media` 标记
   （`_has_media()`：除 `text`/`at`/`reply` 之外的段都算），只用来决定「要不要回一句」，
   **不解析内容、不下载**。文字为空且带媒体的消息回 `MEDIA_HINT`（「我只会看文字：图片、语音、
   文件、表情都不认…」），私聊走聊天那条路的由 `bot_chat.reply()` 在调模型**之前**拦下——
   以前它会拿空字符串调一次模型，白花钱还答非所问。带图带字的仍然当聊天（模型看不到图，
   靠人格里那句兜住）。不做 OCR / 不做多模态。
4. ~~**会话记忆**~~ —— 已并入第 0 条（聊天的上下文就是它）：Redis 最近 8 轮 + `/reset`。
5. ~~**命令集扩展**~~ —— **已做**（M3.10，`fe90211`）：`/cost`（今天/日上限/剩/累计，读
   `/api/monitor`）、`/logs <id>`（尾 6 条事件 + 失败门禁 + 出错调用，最多 12 行，**标明时间是
   UTC**——容器和 PostgreSQL 都是 UTC，宿主是 CST，不标就是让人拿两个钟对不上）、
   `/backup`（读新加的 `/api/backup`；备份在宿主上，所以 compose 把
   `${BACKUP_HOST_DIR:-/root/backups}` 只读挂到 `/srv/backups`，否则 bot 只能说「看不到」）。
   中文别名一并加了（日志/记录、花费/费用/成本、备份）。
6. ~~**按群分权**~~ —— **已做**（M3.10，`fe90211`）：`BOT_OPERATOR_GROUPS` 留空 = 白名单群都能
   动手（沿用老行为，否则升级后群里喊急停毫无反应）；填了则只有这些群能发写命令，别的群回
   `READONLY_HINT`（「这个群只能看，不能批也不能停」）。写命令清单只有一份：
   `bot_onebot.WRITE_COMMANDS`，`bot_chat.WRITE_CMDS` 引用它。
7. ~~**防刷与限频**~~ —— **已做**（M3.9，`f586503`）：写命令（急停/恢复/批准/驳回）按
   「人 + 命令 + 目标」做 `BOT_DUP_SECONDS`（默认 5 秒）去重，第二次连 api 都不碰，只回一句
   「approve 3 刚发过，5 秒内只做一次」；读命令永远不拦、换目标不受影响、闸坏了放行。
   聊天那边群聊仍由 `BOT_CHAT_RATE_SECONDS`（5 秒）管，白名单私聊不限速。实测：容器内真发四条上报 + 冒烟第 23b 节。
8. ~~**token 轮换流程**~~ —— **已做并真跑过**（`45ea3ff` 脚本 + `22124ce` 修误判 + `16e07d9` 记录）：
   `scripts/rotate-token.sh`（默认只打印计划，`--apply` 才换，`--verify` 补验）；做不到零重启——
   两个值都在 NapCat 的 `onebot11_100000001.json` 里、它只在启动时读，`.env` 也是进程启动时读。
   2026-10-26 真跑一遍：两边写新值 → 重启 → 判 `down`（未登录不监听 3000，**不回滚**，这是那次
   修掉的误判）→ 扫码时先被 QQ 风控拦（`serverErrorCode:168`）→ 解限后再扫 → `--verify` 得
   `ok` 并发真告警 `alert_id=16`（web + qq 都 sent）。全过程见 `docs/runbook-token-rotation.md` 第六节。
9. ~~**NapCat 快速登录**~~ —— **已解决**（`6f79582`）：`ACCOUNT` 环境变量，容器重启免扫码；
   边界见上面坑 1。
10. ~~**命令状态被聊天状态包含（两级口令）**~~ —— **已做并真机验收**（M3.11，`98c3f06`）：
   私聊不再按「是不是 `/` 开头」切成两条互斥的路，`bot_chat.route(ev)` 统一分流成
   `chat` / `command` / `reply`。命令藏在二级口令后（`config/bot-triggers.json`，默认
   `["执行"]`，解锁 `BOT_UNLOCK_MINUTES` 默认 30 分钟，也支持当场写「执行 /status」），
   改二级口令要先解一级口令（`.env` 的 `BOT_ADMIN_PASSPHRASE`，故意不进源码）。命令结果
   也进聊天记忆，口令本身不进历史。`/reset` `/help` 永远不用解锁。真机坑：`config/` 里的
   文件是宿主 root 的 0644、容器是 uid 10001 → `set_triggers()` 改成「临时文件 + `os.replace`」
   （只需目录可写），宿主 `chmod 777 config` 一次（目录权限不进 Git，merge 不会重置它）。

11. ~~**人格包 DIY（P6–P9 已做）**~~ —— **P7/P8/P9 已上线（2026-11-10）**，见 `docs/persona-diy.md`。
    P7 = 数值全在 `pack.json`（`doctor` 逐键报「文件 / 出厂」）、工具说明里的示例人名去品牌化；
    P8 = AI 只能追加 `appraisal.learned.md`（日上限 3 条），`appraisal.md` 是锚、代码里没有写它的入口；
    P9 = 名单 `people.seed.json` 的 `favorites[{qq,rank,note}]` + `scripts/persona-pack.sh export|import|doctor`。
    界面化的「她记得的人」显示与数值编辑留给第 15 条 C 步（bot 独立页面）。
    以下为立项时的原文 —— 现在「她是谁」散在三处都换不了：`brain/AGENTS.md`
    （人格与操作规程混在一起；实测 2026-10-30 P6 之后：**164 行 / 10621 B**，人格正文已经搬走，
    剩下的是 runbook 与红线）、`src/*.js` 的 `const`（好感半衰期、
    单次/日上限、等级阈值、用心概率、注入预算）、以及**工具 description 里的示例人名**（「王谦
    喝咖啡只喝冰美式」——它进的是模型看到的工具说明，换人之后模型还在按王谦的例子理解 `subj`）。
    做法与验收见插件仓库 `docs/bot-persona-memory-design.md` **§11**（12 项可 DIY 清单、traits 四个
    倾向、AI 改裁判层的分级授权、favorites 改复数）。四步：P6 抽包（不改行为）→ P7 数值外置 →
    P8 裁判层分级（`appraisal.learned.md` 归 AI、`appraisal.md` 归人）→ P9 名单 DIY。
    原先列在这里的「`app/proactive.py` 的 10 条/天与 22–08 免打扰写死在代码里」**已搬进包**
    （`4e4f355` 之后、`2911159` 完成）：`persona/pack.json` 的 `proactive` 段
    （`perDay` / `quietStart` / `quietEnd`）→ brain 的 `GET /persona` → `app/brain.py:persona()`
    → `app/proactive.py` 的 `daily_limit()` / `quiet()`（5 分钟缓存）。
    **关键一条**：`docker-compose.yml` 里那行 env 的默认值必须是空 `${BOT_PROACTIVE_DAILY:-}`，
    填着 `10` 就永远是 10、包里的值永远轮不到；显式设了它才以 env 为准（`=0` 仍是紧急刹车）。
    `/api/monitor` 的 `limits.daily_limit` 就是当前生效值。

    **P6 落地（`b9cfd20` 抽取、`a78cdd6` 接线）**：人格正文进了 `brain/persona/`（`voice.md` 1003 B /
    21 行、`memory.md` 2203 B / 35 行），`AGENTS.md` 只留入口表与红线；清单与每轮开场指令改成同源——
    `brain/persona-wiring.mjs` 一张表（`rel` / `level` / `inPrompt` / `gloss`）派生 `required()` /
    `expected()` / `promptLine()`，`server.mjs` 的 `/memory`、启动自检、每轮指令都从它取。
    分级：`voice` `appraisal` `state` `facts` **必须**（缺了 `degraded`），`memory.md` 只是**期望**
    （缺了只降级，`/health` 里写「期望的 … 缺失（只降级，不报红）」）。人格段预算 16 KB 只算
    `persona/`（现约 3.7 KB），`AGENTS.md` 里约 7 KB runbook 单列不进池。

12. ~~**记忆回传脚本化 ＋ 运行时记忆的归属**~~ —— **已做**（`ae7f110`，2026-10-30）：
    `scripts/pull-brain-memory.sh`（`pull` 抓快照到 `_audit/memory/<YYYYmmdd-HHMM>/`、`--list`、
    `--restore [目录]` 推回 VPS + `chown -R 10001:10001 brain/{memory,persona}` + 重启 brain）；
    `/health` 新增 `memory` 组件，brain 新增 `GET /memory`（只报缺哪些文件，不吐内容）。
    归属定论：**人维护、带出处、不随人变 → `knowledge/` 入库；运行时学到、会过期、按人分 →
    `memory/`／`persona/` 不入库但必须可恢复**。起因是一次真事故：并行会话为「不入库」用了
    `git rm`，删除进了提交历史，VPS 一 merge 就把工作树里的运行时记忆删了；插件读不到是**静默**
    跳过（好感、人物档案、`last_seen` 全按「第一次见」）。现在缺文件会 `degraded` 并给出恢复命令。
    **演练补了三处硬伤**（`4e4f355`，2026-10-30 真删真恢复跑过一遍）：端口还写 22（ssh 已改 2222）、
    `--restore` 整目录推 `persona/` 会用旧人格覆盖别人已提交的 `voice.md`／`pack.json`（现在只推
    `memory/` 与 `persona/appraisal*.md`）、推完没有自检（现在 `GET /memory` 不 ok 就退出码 3）。

13. ~~**表情表里「面板有、face 段发不出」的条目**~~ —— **已核完**（2026-10-30，队列 4）：
    17 条新表情按「真机发一遍、按 NapCat 日志的名字对序」核过，16 条对得上，
    `好棒 199` 静默无效（qface 表里有、面板能选，`{"type":"face","id":"199"}` 发出去 QQ 不显示、
    NapCat 日志也不打名字），已从 `config/bot-faces.json` 删除，表 50 条。教训：qface 表是 UI 选单，
    **不是「face 段能发」的白名单**，每加一条都得发一次。

14. **承诺账本与追问** —— **P0–P4 已上线（2026-10-31）**，P5 观察窗待跑。
    P1 = brain 账本与三端点（`3d337fa`）；P2 = 插件 `promise()` 工具（归插件线）；
    P3 = app `proactive.tick()` 第二档来源（`b548b96`）；P4 = 追问上限 5 条 + 只问一次（`5d02f4e`）。
    要解决的问题：她说过「等结果出来我告诉你」就算欠了一句，现在没有账本，主动想起来就是编。

    **分工（不这么切就一定烂）**：判断「这句算承诺」是语言判断 → **写入工具归插件线**；
    到点兑现、发消息、限流 → **必须 app 侧**（插件只在一次 `/ask` 里活着，没有时钟）；
    账本 → `brain/memory/promises.jsonl`（她可写区，白拿快照恢复与 gitignore）。
    **不新增第二套限流**：承诺只是 `proactive.tick()` 的第二个来源档，共用 `perDay` / 免打扰 / `/mute` / 去重。

    **一行一条（JSONL，字段就是接口）**：

    | 字段 | 含义 | 谁写 |
    |---|---|---|
    | `id` | 8 位随机串 | brain（`POST /promise-add` 返回） |
    | `chat` | `100000000` 或 `group:<gid>` | 插件 |
    | `kind` | `promise`（欠一句）/ `followup`（没等到回答再问一次） | 插件 |
    | `matter` | 具体的那件事，≤200 字（「那个报错最后修好了吗」） | 插件 |
    | `due_at` | ISO 时间；到期才兑现。缺省 promise +2h / followup +3h | 插件 |
    | `ttl_h` | 多久没兑现就作废，默认 24 | 插件 |
    | `created_at` | ISO，用于「每天最多写 3 条」与排序 | brain |
    | `asked` | 已开口过几次（追问只许 1） | app |
    | `done` / `done_at` | 兑现或已解决 | app 或插件 |

    **三个端点（都在 brain）**：`GET /promises?due=1`（到期未兑现的，含 `total`/`bad`）、
    `POST /promise-add`（去重 + 每天每 chat、**按 kind 分开的上限**：承诺 3 条 / 追问 5 条）、
    `POST /promise-done {id}`。

    **违反直觉但必须遵守的四条**：
    1. **到点作废，不判语义**——绝不判断「用户这句算不算回答」，那是语义判断、必错。只认超时、`done` 标记与 TTL。
    2. **追问只许一次**：`asked:1` 之后永不再发；`ttl_h` 过了直接当没有。
    3. **不许情绪追问**（「你为什么不回我」）——账本只许记具体问题。
    4. **同一件事只记一条**（`chat+matter` 未完成即去重），否则一天能许十个愿、第一天就烧光额度。
    5. **额度按 kind 分开**：承诺一天 3 条、追问一天 5 条（`DAILY_CAP` / `FOLLOWUP_CAP`，都在
       `add()` 里卡）。追问问的是「他有没有回我」，跟「我欠他一句结果」是两回事，混在一个额度里
       会让「今天问了三次」把承诺挤掉。

    **顺序**：P0 定形（本节 + 冒烟断言）→ P1 brain 三端点（`GET /promises`、`POST /promise-add`、
    `POST /promise-done`，能手粘一行就验得通）→ P2 插件 `promise()` 工具 → P3 `tick()` 兑现档
    （共用限流）→ P4 追问规则（一天最多 1 条、只问一次、超时作废）→ P5 一周观察窗
    （数写入 / 兑现 / **误报**；写入 0 条 = 触发不到，不能宣布完工）。

    **P3 落地时确认的三件事（2026-10-30 23:13 真机）**：
    - 发之前先在 Redis 占座（`wat:bot:promise:<id>`，600 秒），发失败就释放——「发出去」与
      「标记 done」之间进程挂掉不会响两遍；
    - `group:<gid>` 拆成群号发群，私聊号原样用（插件已剥掉 `private:`/`proactive:` 前缀）；
    - `asked` 只在 `markDone()` 里加，不参与任何判定；`done` 是「只问一次」的唯一依据。
    - **`due_at` 留空 = 往后推 2 小时**（那是给「晚上十一点以后」这类话用的）。验收时要
      **显式给一个过去的时间**，否则「到期列表」当然是空的；且同一件事重复记会返回**原行**
      （`due_at` 以第一次为准），想改期只能先 `promise-done` 再记一条。

15. ~~**bot 独立页面 ＋ 解耦**~~ —— **已上线并收口（2026-11-15）**。落地情况：
    `/bot` 一页按「四问」重排（P0 `4a4f601`、P1 `603b0b3`、P2 `1f88f88`/`34ac1f6`）；
    页面存在性由 `installed()` 决定（没装 bot → 404，不是前端藏）；`config/bot/` 收 bot 专属配置；
    bot 有了自己的容器、自己的 Redis、自己的镜像命令，容器里 **零 `DATABASE_URL`**；
    读写全走 `/v1`（A4a/A4b），事件经 `/v1/events` 幂等落账；四条面的归属写在
    [`docs/bot-panel-decouple.md`](bot-panel-decouple.md) §10「边界终稿」。
    还没做的两条留在文末「更远」里：`Dockerfile.bot` 真正瘦身、`/v1/events?chat=` 等 P3。

    下面是立项时的原文，留着看当时的难点（开关散在四处、`<nav>` 手抄十份、二维码只能从
    NapCat 容器读）——这三件后来分别由 `/v1/bot/settings`、`nav_items()` include、`sandboxd`
    只读 `/napcat-qr` 解决。

    原文：目标是把 bot 的开关与 NapCat 二维码合成一个**跟着 bot 走**的页面（装了 bot 才有）。

    原文（“现在的事实”那段）已由实现解决，保留作背景：
    `docker-compose.yml` 的 app.environment（**改了要重建容器**）、白名单在 `settings` 表、
    群图/群语音在 `group_settings` 表、口令词与人格数值在 `config/bot-triggers.json` 与
    `brain/persona/pack.json`；而面板「配置」页只认 `app/settings.py:22 WHITELIST` 里那 5 个
    系统键。所以第一步不是做页面，是**先把开关清单收成一张表**（键 / 当前值 / 来源 / 默认值 /
    改了要不要重启）。

    三步走：
    - **A（只读）** 新增 `app/bot_panel.py`（`enabled()` / `router` / `nav()`），主 app 只在
      `BOT_ENABLED` 为真时 `include_router`；页面三块＝开关清单、NapCat 登录态与二维码、
      最近事件。**前置改造**：`web/*.html` 十个模板里的 `<nav>` 各自手抄了一遍
      （见 `web/groups.html:12`），要抽成 Jinja include 才能条件渲染。
    - **B（可写）** 只让「读库立即生效或已改成库优先」的开关上页面；二维码「重签」= 重启
      NapCat（等价 `scripts/qr-url.sh --fresh`），必须二次确认并写明后果（会掉线 → 重新扫码）。
    - **C（拆包）** `app/bot_*` + `web/bot.html` + `scripts/bot-*` 收进 `bot/`，compose 里 bot
      相关服务进 profile，主系统只留一行 `include_router`——那时「装了 bot 才有」从约定变成结构。

    二维码这条的硬约束：`qrcode.png` 在 NapCat 容器里（`/app/napcat/cache/qrcode.png`），
    HTTP API 取不到图；短期用 app 已握着的 `docker.sock` 读（P1 是已知风险），长期改成共享卷。

16. ~~**多问一答 / 多答**~~ —— **已上线（2026-11-15）**：输入合并 = 防抖窗口
    （`app/debounce.py`，私聊 5 秒 / 群里 3 秒 / 上限 20 秒，媒体与固定话术不参与，
    `ca14aa2`/`890f14a`）；多答 = 模型自己写 `[[分条]]` 断条（最多 3 条、间隔 0.6–1.2 秒，
    `9b250ee`/`95f9a4c`，规矩在 `brain/AGENTS.md`）。**只剩真流式首块**——它被 harness
    卡住（见下面 2026-11-10 那两段），已转成上游提案 [`docs/upstream-json-deltas.md`](upstream-json-deltas.md)，
    等上游回话；在那之前纯文字延迟靠「会话不丢、纪律预贴、连发合并」三件维持。

    立项时的原文（用户观察）：现在严格一问一答，长回复只能整段发；希望①同一人短时间内连发的几句合成的**一段输入**再答；②长回复能拆成几条有语义的话发。

    我的看法（详见对话）：输入合并＝**防抖**（新输入重置计时器，4–6 秒静默即触发，上限 20 秒，
    否则话多的人永远等不到回复），媒体（图/语音）仍按到达即处理；分条＝**让模型自己用标记断条**
    （复用 `bot_segments` 的标记机制，分 2–3 条、间隔 0.6–1.2 秒），这比「生成超过 N 秒就切流」
    自然，也不需要改 brain 的一次性 `final.text`；真流式首块（backlog 待办 ③）继续推迟。

    红线：不合并不等于可以无限等（`_spawn` 后台 + 限速 5 秒 + `BOT_DUP_SECONDS` 去重都要重算）；
    语音与图片不参与分条；合并窗口内的消息不能既并入又单独触发一次 `mark_seen`。

    **2026-11-10 补：真流式首块被 harness 卡住（实测）。** 在 brain 容器里跑
    `echo "用中文从一数到十…" | dsh --profile headless --json -`，全程只出现**一个** `text` 事件
    （内容就是完整答案），`dsh --profile headless --help` 也只有 `--json` / `--session-id`，没有流式开关。

    看了实现才知道这不是漏做，是**刻意的**：`dsh-headless@0.2.0-rc.2` 的 `lib/json-stream-*.js`
    只在 `assistant/message` 提交时写 `text` 事件，文件头原话「text and reasoning come from committed
    `assistant/message` content, never from a live attempt that may still be retried or discarded, so the
    stream never carries content the durable log does not contain」。而增量片段其实存在——
    `case "assistant/attempt"` 里 `event.data.stream` 就带着 provider 的 `text_delta`，只是当前只拿它算 usage。

    所以三条路（代价已更新）：
    ①**给上游提一个 opt-in**（例如 `--json-deltas`）：在那处 `assistant/attempt` 分支把 chunk 投影成
      `{"type":"text_delta","delta":…}`，brain 转发第一段、后续合并——改动约十几行，但要上游接受，
      且要接受它的取舍「这段话可能被重试或丢弃」（客户端必须允许重复/回滚）；
    ②**换传输**：brain 不再调 headless，改接 `dsh web`/ACP 的流式会话（内部确实流），代价是 brain 侧
      重写一层客户端 + 进程形态变重（常驻服务而非一轮一进程），与现在的「一条消息一个进程、用完即死」相反；
    ③同一轮两次模型调用（先短答再长答）：多花一轮钱与 1.5–2 秒，且容易前后矛盾——不建议；
    ④先发占位再发正文：半天能做，但用户看到的是假速度，与 G4 判据口径不一致。
    在①或②落地之前，纯文字延迟靠已做的三件（会话不丢、纪律预贴、连发合并）维持，不再造假动作。
    - **观察边界**：`quietStart/End` 默认 22:00–08:00，夜里 `tick()` 整条链路会被免打扰挡住
      （这是对的）。所以「自动到点开口」要在白天观察；夜里验的是同一个 `speak_promise()`，
      只把 `quiet` 这一个条件放开，其余（条数、静音、Redis、brain、NapCat）全是真的。

## 边界（别越线）

- 模型名只在 `config/litellm.yaml`；模板不许加阶段之外的节点。
- 8010 只绑回环、NapCat WebUI 6099 只回环——别为了省事开公网。
- 花钱的 e2e（`tests/e2e_*.py` 里带模型的）跑前先问用户。
- 聊天模式**只对白名单私聊**。开群聊 = 拿小号换封号，别图省事。

## 开工建议

第 0 条（聊天模式）、第 2 条（`/health` 自检 cron）、第 3 条（富媒体回一句）、第 5 条（`/cost`
`/logs` `/backup`）、第 6 条（按群分权）、第 7 条（写命令防连发）、第 8 条（token 轮换）、
第 11 条（人格包 DIY，P6–P9）、第 15 条（bot 页面与解耦）、第 16 条（多问一答/多答，除流式首块）
也已在 2026-11-15 收口。**这张表现在是空的**，新需求请先改
`docs/requirements-v1.0.md` 再回来加条目。仍在等数据的五项（带图 P95、语音 25/20、群 `--patch`、
表情与承诺的实际使用率）由 `scripts/observe.sh` 每周出读数，不再单独列条目。
