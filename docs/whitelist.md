# 白名单：谁能跟她说话，以及能不能让她自己改

**状态**：已上线（2026-11-08，`b15af2f` 实现、`51a06ed` 修三处假红）。真机读数与验收记录见 `docs/handoff.md` 的「白名单能让她自己改」一节。

## 一、现在是什么样

白名单只活在 `.env`，三个地方直接读环境变量：

| 位置 | 读什么 | 决定什么 |
| --- | --- | --- |
| `app/main.py:353` | `BOT_ALLOWED_QQ`、`BOT_ALLOWED_GROUPS` | **入站闸**：不在名单里的私聊/群消息直接丢，不进历史、不花钱 |
| `app/notify.py:60` | `BOT_ALLOWED_QQ` | 告警推给谁 |
| `app/proactive.py:162` | `BOT_ALLOWED_QQ` | 她主动开口找谁 |

加一个人或一个群的代价是：ssh 上 VPS → 编辑 `/root/work-as-team/.env` → `docker compose up -d app`。
而**重建 app 会把正在跑的任务判成「进程重启中断」**——为了加个群赔一个任务，不对等。

2026-11-08 实际动作：`BOT_ALLOWED_GROUPS=100000000` → `100000000,100000001`（重新建过容器才生效）。

## 二、要改成什么样

搬进 `settings` 表，和 `INTAKE_ENABLED` 那几个开关同一套语义（**库优先、env 兜底**）：

```
key = BOT_ALLOWED_QQ      value = "100000000"
key = BOT_ALLOWED_GROUPS  value = "100000000,100000001"
```

- 库里没有行、或行是空串 → 退回 `.env`；改库**不需要重建容器**，下一次读就生效
- 读库失败 → 静默退回 env（数据库故障不许升级成「她忽然谁都不理」）
- 两个键**不进** `settings.WHITELIST`：面板那条 `PUT /api/config/switch` 碰不到它们，
  写入口只有一个——私聊里的命令

## 三、谁能改，怎么改

**私聊 + 一级管理员口令（`BOT_ADMIN_PASSPHRASE`），不接受二级「执行」。**
理由：白名单是「谁可以跟她说话」的最外层那道闸。把它挂在一句能被谁都知道的口令后面，
等于留了一条自我扩权的路——拿到二级口令的人可以把自己加进来，然后再用二级口令做别的。

| 命令 | 作用 |
| --- | --- |
| `/白名单` | 看两个名单现在的值（含来源：库/env）、当前群里能不能发图/语音的开关状态不看 |
| `/白名单 加 qq 100000000` | 加一个私聊号 |
| `/白名单 加 群 100000001` | 加一个群 |
| `/白名单 删 qq 100000000` | 删 |
| `/白名单 删 群 100000000` | 删（删完如果群名单为空 = 哪个群都不理，回复里明说） |

三条硬约束：

1. **不能删掉自己**：`删 qq <自己>` 直接拒（否则一次手滑把自己锁在门外，只能 ssh 修）
2. **私聊名单不能清空**：至少留一个号
3. **每次改动写 `events`**：`kind=whitelist.change`，字段 `list=qq|group`、`added`/`removed`、
   `before`/`after`、`actor=bot:<qq>`

群里的命令线本来就只读（`WRITE_COMMANDS` 会拦），`whitelist` 也进那张表，所以群里发
`/白名单 加 …` 只会回 `READONLY_HINT`。

## 四、改哪些文件

| 文件 | 改什么 |
| --- | --- |
| `app/whitelist.py`（新） | `qqs()` / `groups()` / `qq_text()` / `group_text()` / `describe()` / `add()` / `remove()` |
| `app/main.py` | 入站闸改成 `bot_onebot.allowed(ev, whitelist.qq_text(), whitelist.group_text())` |
| `app/notify.py` | 告警目标改成 `whitelist.qqs()` |
| `app/proactive.py` | 主动开口目标改成 `whitelist.qqs()` |
| `app/bot_onebot.py` | `ALIASES["白名单"]`、`WRITE_COMMANDS`、`answer()` 里的分支、`HELP` 一行 |

## 五、怎么验

**单元/冒烟**（`tests/test_smoke.py`，不碰真库）：

- 库里有行 → 用库；库里空 → 退 env；库读失败 → 退 env
- `add`/`remove` 的规范化与去重；非法号码（非数字、长度不符）被拒
- `删 qq <自己>` 被拒；删到空被拒
- `whitelist` 命令能用 `白名单` 这个别名解析出来
- 反向漂移：`BOT_ALLOWED_QQ` / `BOT_ALLOWED_GROUPS` 只允许在这些地方出现——
  `app/whitelist.py`、`.env.example`、`docs/`、`docker-compose.yml`（再多一处就说明又有人绕过它直接读 env 了）

**真机**：只在**最开始就在名单里的那两个**里跑——私聊 `100000000` 与群 `100000000`。
新加的 `100000001` 只验「加进去了、`allowed()` 认」，不在里面发测试消息（不在那个群里先说话，
是为了先看清别人怎么看它）。
