# 群里的图/语音：在 QQ 里就能授权（已实现，2026-11-05，`7aa25c5` + `7aaeabe`）

> 目标：**开「这个群能不能收到图/语音」这件事，不用改 `.env`、不用重启容器、不用面板**，
> 在 QQ 里用现有的一级口令 + 活跃态就能完成，并且不把口令暴露给群里任何人。
>
> 状态：**已上线并真机验过**。开关落 `group_settings` 表、**一直生效**（不设 TTL，
> 只有「授权/活跃态」是 10 分钟）；环境变量退成总闸。真机读数与一条顺序坑见 §6。

## 1. 现在是什么样

- `BOT_GROUP_IMAGES` / `BOT_GROUP_VOICE` 是**环境变量**：改一次要改 `.env` 再 `up -d app`。
- 群里命令已经要口令（`app/main.py` 的 `group-locked` 分支），但**群里没有任何解锁入口**——
  私聊输口令只会写 `wat:bot:gate:private:<qq>`，群键 `wat:bot:gate:group:<gid>` 没有人写。
  也就是说群命令线现在是「关着的」，缺的正是这一块。
- 口令分两级：`BOT_ADMIN_PASSPHRASE`（一级，改配置）与 `bot-triggers.json` 的词（二级，发命令）。

## 2. 设计要点（三句话）

1. **配置落库**，不再只靠环境变量：新表 `group_settings`，没有行 = 关。
2. **授权只能在私聊发起**，群里只接收一个**一次性短码**——口令本身永远不进群。
3. **短码换来的是「这个群的 10 分钟活跃态」**，也就是现有 `gate` 机制，不发明第二套权限概念。

## 3. 数据

`db/migrations/004_group_settings.sql`

```sql
CREATE TABLE IF NOT EXISTS group_settings (
    gid         BIGINT      PRIMARY KEY,
    images      BOOLEAN     NOT NULL DEFAULT false,
    voice       BOOLEAN     NOT NULL DEFAULT false,
    voice_daily INT         NOT NULL DEFAULT 3,
    updated_by  TEXT        NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

读路径加 300 秒缓存（与 `app/group_state.py` 同族，键 `wat:bot:groupset:<gid>`），**写后主动删缓存**，
所以改完立即生效、不重启。

环境变量保留为**总闸**：`BOT_GROUP_IMAGES=0` 时无论表里写什么都关（应急用）；留空则看表。

## 4. 在 QQ 里的三条路

### 4.1 直接改（本人私聊，一级口令）

```
（私聊）口令…                       ← 一级口令，解锁 admin 10 分钟
（私聊）群图 100000000 开
        → 群 100000000 现在可以发图了（你，11-05 20:31）
（私聊）群语音 100000000 开 每天2条
（私聊）群设置 100000000
        → 图 开 · 语音 开（每天 2 条）· 最近：你 11-05 20:31
```

### 4.2 现场授权（本人在群里操作，走短码）

```
（私聊）授权群 100000000
        → 短码 7F3K9Q，10 分钟内有效，只能在这个群用一次
（群里）@妲霏雨 授权 7F3K9Q
        → 这个群我醒着了（10 分钟）——别把口令发在群里，所以我只认短码
（群里）@妲霏雨 群图 开
        → 群 100000000 现在可以发图了
```

短码规则：Redis `wat:bot:grant:<code>` → `{gid, qq, exp}`，**单次消费**、10 分钟过期、
**群号必须匹配**（拿 A 群的码去 B 群用直接拒）。

### 4.3 面板

面板加「群设置」块，读同一张表；写也走同一处，记录 `updated_by`。
QQ 与面板**一个事实来源**，不搞两份。

## 5. 为什么这样设计

| 备选 | 为什么不选 |
| --- | --- |
| 群里直接输一级口令 | 群里发的每个字都会被看到、被截图；口令一旦扩散，改的是全程配置 |
| 只让面板改 | 你人在群里，想就地开一下要开电脑、开隧道、登录 |
| 改 `.env` 重启 app | 慢（重建镜像），而且 VPS 手改 `.env` 属于那三个「非 git 写入口」之一，能不碰就不碰 |
| 新造一套「群授权」状态 | 现在已经有 `gate`（活跃态），再造一份必然漂 |

**短码为什么安全**：它本身什么都改不了——只把「这一个群」的活跃态打开 10 分钟；
真正的写操作还要 ①发言人在 `BOT_ALLOWED_QQ` 里 ②群在 `BOT_ALLOWED_GROUPS` 里 ③还是那条 `群图` 命令。

## 6. 留痕

每次改动：

- `events` 记一条 `group.setting`（`task_id` 为空，`payload={gid, key, value, actor, via}`，
  `via` = `private` / `group-code` / `panel`）——`events.task_id` 本来就可空；
- 回执里带「谁、什么时候」；
- 冒烟断言这条留痕必须存在（改配置不写账，等于以后查不出谁开的）。

## 7. 边界（写清楚，免得以后当成 bug）

- **能发的图仍然只有 inbox 里的**（她刚收的、或自己生成的）；不会凭空造图，也不会翻 `memory/`。
- **语音仍然三道刹**：白名单群 + 只在被 @ 且 ≤12 字 + 每群每天 3 条（可改）。
- **谁都别想靠这个改全局**：`BOT_GROUP_IMAGES=0` 的总闸只在 `.env` 里，QQ 上改不动。
- 多个白名单人时，任一人可授权；要只认一个人，加 `BOT_OWNER_QQ`，其余人只读。

## 8. 工作量

| 块 | 内容 | 估时 |
| --- | --- | --- |
| 迁移 | `004_group_settings.sql` | 5 分钟 |
| `app/group_settings.py` | 读（带 300 秒缓存）+ 写 + 留痕 | 约 120 行 |
| `app/bot_onebot.py` | `群图` / `群语音` / `群设置` / `授权群` 四条命令 + `_grant` | 约 90 行 |
| `app/main.py` | 群里 `授权 <码>` 的消费点（在 `group-locked` 判断之前） | 约 20 行 |
| 面板 | 群设置一块（读同一张表） | 约 60 行 |
| 冒烟 | ①没解锁改不动 ②短码只能用一次 ③群号不匹配拒绝 ④改完立即生效 ⑤留痕有 actor ⑥总闸=0 时全关 | 约 10 条 |
| 合计 | | 半天 |

## 9. 验证口径（做完怎么算过）

1. 私聊一级口令 → `群图 100000000 开` → 群里 @她发一张图，收到 `[[图片]]` 而不是被滤掉；
2. 换个没开的群 @她发图 → 仍然只有文字（默认关不变）；
3. `授权群` 拿到的码：用一次生效、第二次报「码已用过」、过期报「码过期了」；
4. 拿 A 群的码去 B 群发 → 拒绝；
5. `.env` 里 `BOT_GROUP_IMAGES=0` 之后，即使表里是开也不发图（总闸优先）。

## 6. 已落地的东西与真机读数（2026-11-05）

**代码**（`7aa25c5` 主体，`7aaeabe` 修顺序）：

- `db/migrations/004_group_settings.sql`：`group_settings(gid, images, voice, voice_daily, updated_by, updated_at)`。
- `app/group_settings.py`：`row()`（300 秒缓存）、`images_allowed()/voice_allowed()`（环境变量三态优先）、
  `voice_quota_left()/note_voice_sent()`（`wat:bot:groupvoice:<群>:<日期>`，发出去才记账）、
  `set()`（upsert + 删缓存 + `group.setting` 事件）、`describe()`。
- `app/bot_chat.py`：`issue_grant()/redeem_grant()`——`wat:bot:grant:<码>` 值 `"群号:QQ"`，
  单次、10 分钟、跨群与换人都拒；换成功写 `wat:bot:gate:group:<群>` = `admin`。
- `app/bot_onebot.py`：`群图 / 群语音 / 群设置 / 授权群` 四条（`ALIASES` + `HELP` + `WRITE_COMMANDS`）。
- `app/main.py`：`_GROUP_ADMIN_CMDS`（这三条要一级口令）、群 `授权 <码>` 的消费点、`_chat_reply` 改读群设置。

**真机读数**（VPS，走真 `/api/bot/onebot` + 真 QQ）：

```
私聊「管理员口令」            → 管理员口令正确，10 分钟内可以改二级口令…
私聊「/授权群 100000000」    → 短码 DAJ6PP：10 分钟内有效、只能用一次、只在你本人名下生效。
群里「授权 DAJ6PP」           → 可以了：10 分钟内这个群的设置归你管——群图 开 / 群语音 开 / 群设置
群里「群图 开」               → 群 100000000 可以发图了（这个开关会一直保持，直到你说关）。
群里「群语音 开」             → 群 100000000 可以发语音了，每天最多 3 条（开关会一直保持，直到你说关）。
群里「群设置」                → 群 100000000：图 开 · 语音 开（今天已用 0/3 条）
群里再用同一个码               → 这个短码不对、已经用过，或者不是发给你的。私聊我重新要一个。
ROW {'images': True, 'voice': True, 'voice_daily': 3, 'updated_by': 'wang.qian', …}
跨群换（签给 A 拿去 B）        → False；本人本群 → True
EVT group.setting {'gid': 100000000, 'via': 'bot:group', 'actor': 'wang.qian', 'images': True, …}
```

**一条只在真机暴露的顺序坑**：授权消费最初写在群聊聊天线**后面**，结果 `授权 DAJ6PP`
被当成闲聊交给模型，她回「没解开啊 qw。这串不像口令，再试试？」——授权永远走不到。
现在它排在 `_spawn(_chat_reply(ev))` 之前，冒烟也加了这条位置断言
（原来只比 `group-locked` 的位置，挡不住这个错）。

**还没做的**：面板那一块（`web/` 归并行会话，避免撞车）；「没开的群 @她发图仍只打字」
这条靠 `images_allowed()` 的默认关 + 冒烟覆盖，真机只验了开的那一侧。
