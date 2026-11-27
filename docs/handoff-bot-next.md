# 交接单 C：bot 侧续做说明（新会话开工前读这份）

> 计划本体在这两份里，**这份不重复它们**：
> - `docs/handoff-b-extensions.md` —— B1–B10 逐条：现状 → 做法 → 验收 → 坑
> - `docs/block-composition-feasibility.md` §8.5 —— 开工前五件事（验收线、不迁数据、清单同步、节点来自注册表、审批只挂出口）
>
> 这份只写三样东西：**（一）现在的真实状态与怎么验；（二）上面那两份里我认为需要修正/补充的四处；（三）我会怎么排顺序、以及哪些明确不要做在 bot 侧。**

---

## 一、现在的真实状态

### 1.1 两个仓

| 仓 | 位置 | 状态（2026-11-27） |
| --- | --- | --- |
| 面板 | `D:\DSh\work-AS-team`（VPS `/root/work-as-team`） | `45dc951` 之后又进了 `f5db62b`（开关并集）、`d3a1e1b`（/health 读 bot）等 |
| bot | `D:\DSh\work-AS-team-bot`（VPS `/root/parter-bot`） | `3b6d96b`，tag `v0.1.0/0.1.1/0.1.2`，双远端（本地裸库 + `github:qw2007/parter-bot`） |

拆分已完成到「两边都能独立起」：bot 仓六个服务（`bot/napcat/brain/stt/gsv/redis-bot`，compose 项目名 `wat-bot`），
面板六个（`app/postgres/redis/litellm/sandboxd/dsh-runner`）。**bot 仓零 `DATABASE_URL`**，读全走 `/v1`。

### 1.2 一条命令验完

```bash
cd /root/parter-bot
bash scripts/host-ci.sh          # 冒烟 + 依赖实录 + 清单对账，末尾三行 RESULT/checks/at
bash scripts/guard.sh            # 隐私守卫，写 guard/state.json（cron 04:20）
docker exec wat-bot-bot-1 python -c "import json,urllib.request as u; \
  d=json.load(u.urlopen('http://127.0.0.1:8010/health')); print(d.get('ok'), len(d['components']))"
```

当前读数：冒烟 `PASS 995 checks`、清单对账 `RESULT: PASS`（25 条端点 / 本仓调用 21 / 已说明 3）、
`/health` 十条全绿（napcat/bot/telegram/docs/stt/gsv/deepseek/guard/ingress/deps）。
`bot` 与 `guard` 两条尤其值得看：前者「最后一次上报」是判断通道死活的唯一即时读数，
后者区分「没人跑」与「跑了没问题」。

### 1.3 镜像

ACR 个人版（单级仓库名）：`qwspace/pbot-{bot,brain,stt}`，tag `v0.1.x` + `<sha12>`。
`gsv` **不推**——它是上游 `python:3.10-slim` + 宿主 venv（`GSV_PATH_MAP`），推成镜像正好丢掉 venv。
构建必须带 `--provenance=false --sbom=false`，否则 push 报
`unknown manifest class for application/vnd.oci.empty.v1+json`（本地 build 与运行都正常，只有 push 那一秒炸）。

---

## 二、对 B1–B10 的四处修正/补充

### 2.1 B5 的「现状 ✅」对 bot 不成立（需要先补 `/v1`）

`handoff-b-extensions.md` 说 B5「`/schedule` + bot 组已能建」——**bot 侧今天建不了**。
理由：`/api/schedules` 认 cookie，bot 只有 `SERVICE_TOKEN`；`/v1` 没有 schedules 路由
（`docs/v1-endpoints.json` 的 25 条里没有 `/v1/schedules`，`scripts/check-v1-manifest.py` 也会告诉你没有）。

所以 B5 的实际顺序是：**先面板加 `/v1/schedules`（GET/POST/toggle）→ 同步清单 → bot 再谈自然语言 cron**。
在那之前，bot 只能读任务状态，不能建定时任务。别在这个前提下先写 NL→cron 的解析器，那会是在给一个不存在的端点写适配层。

### 2.2 B2 的「按钮」要先用最小成本验证，不要假设 QQ 会有 inline keyboard

`handoff-b-extensions.md` 写「NapCat 的 inline keyboard / 或编号列表」，把两件事并列了，但它们代价差很多：

- QQ 的按钮/键盘消息是特定消息类型（ark/button template），**不是任何私聊/群文本都能带按钮**；
- 我们在这台机器上已经被同类问题咬过两次：`face` 段「表里有、QQ 不渲染」（`好棒 199` 那次），
  以及出站 `poke` 段 `retcode 0` 但客户端不显示。**retcode 0 ≠ 用户看到了**。

建议：B2 第一版就做**编号列表**（「回 1 批准 / 2 驳回 / 3 驳回并说明」），
按钮作为后续增强，且必须先在一台真机上确认渲染与点击回调，再写进验收标准。
另外两条硬要求照原文：`actor` 用真实 QQ 号（不是昵称、不是 `bot`）、驳回必须带 `note`；
再加一条我们这边的实践：**审批后回读 `GET /v1/tasks/{id}` 再回话**，不要假设状态已变。

### 2.3 B4 的「两段确认」在 bot 侧已有实现范式，抄它，不要另写

`app/bot/tasks_entry.py` 里「建任务」已经是这个形状：
`secrets.token_hex(2)` 生成 4 位短码 → `wat:bot:confirm:*` 带 TTL（`CONFIRM_TTL=900`）→
命中即消费 → 同标题 30 分钟内幂等。B4 的 submit 确认建议**复用同一套**（短码 + TTL + 一次性 + 绑 `task_id`），
不要为了「更安全」发明第二种确认形态——两套确认并存时，人一定会搞混哪一句是在确认什么。

补充两条原文没写的：`dry_run=true` 必须**不写 `submissions` 表**（否则当日额度被预演吃掉一半），
以及真交前把 `Q11/Q12` 的读数原样回给用户（「表头 6 列、行数 1234，要交吗？」），
这些数字是唯一能让人在 30 秒内判断「该不该交」的东西。

### 2.4 B1 的 schema 里要补两件「已经在真机上咬过」的约束

1. **`budget_usd` 的上限在面板（`BOT_TASK_BUDGET_CAP=25.0`），bot 不预检**——这是刻意做的
   （`/v1/tasks` 的 429 才是真相）。所以 bot 侧 schema 只做「形状与范围」校验（`0 < n <= 上限`），
   **不要重新在本地算额度**：本地预检会在并发下给出「看起来还能建」的假结论。
2. `template` 必须来自 `GET /v1/templates` 的 `id`（今天 11 个：`bench/default/dual-llm/kaggle/...`），
   且 `budget.usd` 可能是 `null`（= 用默认 20，**不是 0**）。这条我们刚修过一次：
   `template_catalog.load_template()` 曾打一个不存在的 `GET /v1/templates/{name}`，404 被 `except` 吞掉，
   表现成「模板永远只有兜底三个名字」。B1 写 schema 校验时，模板存在性走清单，不要走单条 GET。

---

## 三、顺序，以及「不要做在 bot 侧」的清单

### 3.1 我会这样排

| 顺序 | 项 | 为什么是这个位置 |
| --- | --- | --- |
| 0 | 等 **12-02 的观察窗**读数 | 现在延期/承诺/表情三项都是 0，而 0 分不清「她没用」还是「坏了」。改之前先有基线 |
| 1 | **B1 schema**（半天） | 纯 bot 侧、无新端点、收益立刻（聊天里下的任务不再靠猜） |
| 2 | **B5**（先面板 `/v1/schedules`，再 bot 侧 NL→cron） | 顺序反了就是给不存在的端点写适配层 |
| 3 | **B2**（编号列表第一版） | 减少「要开电脑」的摩擦；按钮渲染先单独验一轮 |
| 4 | **B4**（`/v1` submit + 两段确认） | 唯一有真实世界副作用的一步，放最后不是因为它难，是因为它错不起 |
| 5 | B3（语音下令） | 依赖 B1 的 schema，先做会返工 |

B6/B7/B8/B9/B10 在面板侧：bot 只是消费者，等面板端点就位后再接
（B6 → 聊天里问「这次花了多少」走 `/v1/tasks/{id}` 的 `cost` 段；B9 的 fixtures 归面板的 `tests/`）。

### 3.2 明确不要做在 bot 侧的（这几条是我们这一个月用事故换来的）

- **不让 bot 读库**：零 `DATABASE_URL` 是硬边界，别为了省一次 HTTP 把它加回来。
  `app/bus.py` 当初就是因为 `from . import db` 才拖着整个 db 层。
- **不恢复「大脑挂了换备用模型」**：现在是 fail-closed，直说「脑子没起来」。
  静默换模型会让人格、额度、记账三样同时不可追溯（`app/bot/bot_chat.py:847` 那条失败话术就是它）。
- **决策留在 bot，总线只传事实**：去重键、免打扰攒批、「文字发了才发 handoff」都是决策，
  不能搬进事件总线，否则订阅方一多就会出现「谁都能决定要不要发」。
- **探针不许用真号**：她会把探针的话当真记住（「冰美式」那次清了四处才清干净：
  `people/`、`facts.md`、`journal/2026-10.md`、`journal/2026-W48.md`）。用 `1000100011` / 群 `2000100010`。
- **不造探针刷读数**：观察窗里的 0 是一条信息，伪造一次调用会让整周读数失去意义。

---

## 四、开工前十分钟的自检（省掉最常见的三类事故）

```bash
# 1) 通道是否活着（NapCat 掉登录态会让一切「看起来正常」但没人回话）
docker exec wat-bot-bot-1 python -c "import json,urllib.request as u; \
  print(json.load(u.urlopen('http://127.0.0.1:8010/health'))['components']['napcat'])"

# 2) 改完测试要进镜像：docker exec 读的是镜像里那份，scp 到宿主不生效
cd /root/parter-bot && docker compose -f docker-compose.bot.yml --env-file /root/work-as-team/.env \
  build --provenance=false --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple bot \
  && docker compose -f docker-compose.bot.yml --env-file /root/work-as-team/.env run --rm -T --no-deps bot \
  python tests/test_smoke_bot.py

# 3) 加了 /v1 调用就对了账再提交
python scripts/check-v1-manifest.py --unused unused.json
```

NapCat 掉登录态时的重签工序（**容器重启不会掉，宿主重启会掉**）：

```bash
docker restart wat-bot-napcat-1
# 轮询容器内 /app/napcat/cache/qrcode.png 的 mtime，变新大约 4 秒
docker cp wat-bot-napcat-1:/app/napcat/cache/qrcode.png /root/qr.png   # → 扫这个
```

`scripts/qr-url.sh` 也能签，但它写死的容器名/`--fresh` 的 sleep 都只对面板仓成立，
bot 仓这边直接用上面三行更稳。

---

## 五、一句话

bot 侧现在的状态是「能长期跑、坏了自己会喊」，不是「功能齐了」。
接下来该做的是**把聊天里能做的事的边界画清楚**（B1 的形状约束、B4 的两段确认），
而不是增加能做的事——后者任何一天都能加，前者错了要收拾很久。
