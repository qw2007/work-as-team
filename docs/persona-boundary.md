# 人格/记忆的边界：接口保留，产品合并

> 状态：**已定方向（2026-11-10）**，按第 5 节四阶段落地。决定人：user。
> 一句话：**不拆成两个产品、两次发布、两套版本；但保留一条窄接口**，让"她的人格与记忆"
> 能作为一个整体被替换、被测试、将来被别的入口复用。

## 1. 结论与理由

- **合并**：人格与记忆的核心（内容 + 注入策略 + 记忆工具 + 账本）并入本仓 `packages/persona/`，
  一次发布、一个负责人。它不是附件，是她这个人本身。
- **保留边界**：`packages/persona` 对外只暴露三个入口（第 4 节），`brain/` 只调用它们，
  不再自己读 `persona/*.md`、不再自己解析插件格式；`app/` 完全看不见人格。
- 现在"插件"（`dsh-memory-persona`，插件线仓库 `d8ff0fc`、111 条测试）**继续以插件方式装进
  profile**，但源码由本仓提供——对外仍叫插件、对内算同产品的一个包。

不做"两个产品"的理由（都是踩过的事实，不是担心）：

| 事实 | 代价 |
| --- | --- |
| 边界是**语义层**且很宽：哪些文件进上下文、顺序、群/未解锁过滤、每份超长怎么办、记忆 schema、好感语义 | 每个功能穿一次边界 → 两个 PR + 版本对齐 |
| 失效是**静默**的（插件缺失/读不到，她答错而不是报错） | `744011e` 删掉运行时记忆后，好感与档案当"第一次见"；`getAliasModule()` 把 `false` 缓存住 → `/alias-match` 永久 503 |
| 共享状态是**同一批文件**（`memory/`、`persona/`） | 两个"负责人"改同一份文件 → 归因与恢复都难 |
| 部署**永远同机同次**，没有独立扩容/独立发布需求 | 边界零运维收益，只在协调上加税 |
| 共享工作树 + 两条线交替提交 | `git commit --amend` 误收别人 9 个文件、镜像里 `brain/*.mjs` 是旧版 |

不合并成一团的理由：**对 harness 的隔离**必须留下。插件依赖 DSH 内部（profile、hook、session、
`sessions/*.jsonl.zstd`，锁 `@deepseek-ai/dsh@0.2.0-rc.2`），而 bot 依赖 QQ/NapCat、cron、任务系统。
将来换执行器，或她要在网页/Telegram 出现，人格与记忆核心要能带走，而传输与调度一行不动。

## 2. 现状：耦合点在哪（2026-11-10 实测）

`brain/server.mjs` 里**四处**按路径直连插件源码，都是"读不到就降级、不拦聊天"：

| 位置 | 指向 | 用途 | 失败时 |
| --- | --- | --- | --- |
| `brain/server.mjs:347` `LEDGER_URL` | `…/dsh-memory-persona/src/ledger.js` | `[[aff ±N 理由]]` 结算 | 这一轮不结算 |
| `brain/server.mjs:366` `PACK_URL` | `…/src/pack.js` | `/persona` 吐生效数值（app 的主动开口要用） | 503 |
| `brain/server.mjs:386` `ALIASES_URL` | `…/src/aliases.js` | 群聊"叫法"解析与匹配 | 503（按"没人叫她"处理） |
| `brain/server.mjs:407` `ROTATE_URL` | `…/src/rotate.js` | 换窗标记的读写 | 这一轮不换窗 |

其中 `DSH_HOME/profiles/node_modules/…` 是唯一安装位；`getRotateModule()` 是三态缓存，
`getAliasModule()` 是两态（`false` 会被缓存住——这是已发生的故障模式，合并时必须一并改掉）。

另外两处**语义重复**（真正的漂移源）：

1. `brain/persona-wiring.mjs` 是"运行时记忆清单 + 开场指令"的单表（`FILES`：`required`/`expected`/
   `inPrompt`/`groupHidden`/`systemOnly`），但它描述的是**插件拥有的文件**；
2. `brain/server.mjs:146` 的 `inlineBodies()` 自己读 `AGENTS.md`、`persona/voice.md`、
   `memory/people/<qq>.md` 拼进任务——而 `facts.md`/`facts.public.md` 的注入**在插件里**按场景做。
   同一件事两个读法，是"两条手写清单一定漂"的直接实例。

还缺一件现在做不了、合并后能做的事：**注入量归谁管**。首轮贴全文实测 `in=21725`，
将来"每轮都注入还是只第一轮"必须是一个参数，而不是靠调用方偷偷少传。

## 3. 目标形态

```
work-as-team/                    一次发布、一个仓库、一个负责人
├─ app/                          传输 + 调度 + 面板（不碰人格语义）
├─ brain/                        dsh 适配层：spawn、会话、计时、超时、降级
├─ packages/persona/
│   ├─ content/                  AGENTS.md、voice.md、appraisal、people/ 的模板与纪律
│   ├─ src/                      ledger / pack / aliases / rotate / state / memory / promises
│   ├─ api.mjs                   唯一对外入口（第 4 节）
│   ├─ index.html?               —（不做）
│   └─ docs/persona-api.md       契约 + 一次契约测试
└─ docs/persona-boundary.md      本文件
```

装法不变：`packages/persona` 被拷/链到 `$DSH_HOME/profiles/node_modules/dsh-memory-persona`，
插件机制（hook、工具注册）照旧。区别是**源码在同一个 git 历史里**，改注入与改聊天在同一个 PR。

## 4. 契约草案（`packages/persona/api.mjs`）

只三组，全部同步返回或 `Promise`，**任何一组失败都不许让整轮聊天失败**（降级语义写死在各组里）：

```js
// ① 这一段进模型上下文的内容（包含纪律、voice、state、facts、人物档案、群/解锁过滤）
context({
  chat: 'private:100000000' | 'group:100000000',
  from: '100000000' | '',      // 说话人（群聊时是成员，不是群号）
  unlocked: false,              // 活跃态（10 分钟口令窗口）
  first: true,                  // 是否会话第一轮：决定"贴全文"还是"只提醒别重读"
  maxChars: 24000,              // 上限，超出的条目只留标题 + "需要时自己 read"
  inlineEachTurn: false,        // 注入节奏由这里决定，不许调用方偷偷改
}) -> { text, files: [{ rel, chars, inlined }], truncated: [...] }

// ② 她可用的记忆工具（remember / recall / supersede / promise），注册给 DSH 的工具层
tools({ chat, from }) -> { specs: [...], invoke(name, args) -> { text, ok } }

// ③ 换窗标记：读、清、以及"这一轮要不要换"
rotate({ chat }) -> { marked: bool, reason: string, clear() -> void }
```

约定：

- `context()` 是**唯一**决定"哪些文件进上下文"的地方；`brain` 不再 import 任何 `persona/*.md` 路径。
- 出错返回 `{ text: '', error }` 并写一行日志，**不抛**；`brain` 照常问模型（宁可这轮少一份档案）。
- `truncated` 非空要能让 `/health` 看见（"这次注入被砍掉 2 份"是可观测事实，不是静默）。
- `/persona`、`/aliases`、`/memory` 这些 HTTP 面留在 `brain`（它们是 app 的门），但数据一律经 `api.mjs`。

## 5. 迁移四阶段（每一步都能单独回滚）

**阶段 0：冻结契约（半天，不动行为）**
写 `docs/persona-api.md` + `packages/persona/api.mjs` 的**转发实现**（内部仍调现有 `src/*.js`），
`brain/server.mjs` 里四处 import 改成从 `api.mjs` 取。
验收：冒烟 `PASS`，真机一轮对话（`[[aff]]` 结算、`/persona`、`/alias-match`、换窗各打一次）。
回滚：删 `api.mjs`、恢复四处 import。

**阶段 1：注入搬家（一天）—— 已完成（2026-11-10）**
`inlineBodies()` 与 `persona-wiring.mjs` 的 `FILES` 表搬进 `packages/persona/src/context.js`，
`brain` 只传 `{peopleRel, group, unlocked, first}`（`root` 由 brain 侧给，包不猜 brain 目录）。
`brain/persona-wiring.mjs` 已删；`brain/persona-api.mjs` 退化成转发层（保留 `DSH_HOME`/`PLUGIN_DIR`，
`context()` 取不到包时返回空 + 缺文件清单，不抛）。
验收（全部实测通过）：`node --test` 158 条全绿；`.stage/check_persona_stage1.mjs` 第一轮 4 份 8807 字、
续轮 0 份、群里不含 `state.md`；VPS `bash scripts/persona-api-selfcheck.sh` 与真机 `/ask` 无降级行。
回滚：`context()` 退化为"返回空字符串"，`brain` 回落到旧 `inlineBodies`（保留一个 commit 的窗口）。

**顺序修正**：原计划阶段 1 先搬、阶段 2 建骨架，实际是**阶段 2 先做**（`ec385f6`/`1c61f01`，
插件线把包搬进来、测试 111 → **158** 条），阶段 1 再把表与注入搬进去——目录不存在时硬搬会造出第二份清单。

**阶段 2：并入本仓（半天，纯机械）—— 已完成（2026-11-10）**
插件线把 `src/`、`tests/` 搬进 `packages/persona/`，测试从 111 条变成 **158 条**（对方实际条数，没删测试）；
`$DSH_HOME/profiles/node_modules/dsh-memory-persona` 改成指向 `/packages/persona` 的软链（原目录留
`.bak-20261110`），`docker-compose.yml` 的 brain 加一行 `- ./packages:/packages:ro`。
验收：`bash scripts/persona-tests.sh` → `# tests 158 / pass 158 / fail 0`；`persona-api` 自检通过；
真机一轮 `/ask` 正常、无降级行。
回滚：软链指回 `.bak-20261110`。
**一处已裁决**：包内 `seed.js` 的 `favorites[{qq, rank, note}]` 数据键仍是 `qq`。裁决结果：**保留 `qq`**
——它是**字段名**不是品牌话术（红线 4 管的是对外话术与依赖），改名要连线上 `people.seed.json` 一起迁，
收益为零、风险是把三份真实档案写坏。

**阶段 3：与面板解耦（按 backlog 第 15 条 C 步）**
`app/bot_*` 收进 `bot/` 子包，主系统只留一行 `include_router`；compose 用 profile 开关。
这一步只让"装了 bot 才有 bot"，与人格包无关。

## 5.1 注入的分工（2026-11-10 读源码 + 实测确认）

两处注入，走的是**两层**，不是竞争关系：

| 谁 | 注入什么 | 挂在哪 | 预算 | 每轮？ |
|---|---|---|---|---|
| 插件 `apply(ctx)`（`packages/persona/src/index.js:672`） | 人物档案条目（`memory/people/<qq>.md`）+ 长期事实（私聊 `facts.md`／群里 `facts.public.md`） | `ctx.systemPrompt.section({ name: 'memory:person', order: 9100 })`——**system prompt 的末尾**（注释写明：放前面会被 AGENTS.md 里「读 people 文件」的旧习惯盖掉） | `pack.json`：`budgets.inject 1700`、`person 520`、`facts 500`、`stale 240`、`appraisal 400` | 是（`text: () => buildInjection(...)` 惰性求值） |
| 我们 `context()`（`packages/persona/src/context.js`） | 纪律（`AGENTS.md`）+ 人格（`voice/memory`）+ 这一轮人物档案**全文** | brain 组装的**任务文本**（`runDsh` 的 stdin） | `INLINE_MAX 24000`，只在第一轮 | 否（后续轮只留一句「跟上一轮一样」） |

三条由此确定的事实：

1. **`BOT_CHAT` 是插件的开关**：`buildInjection` 读 `process.env.BOT_CHAT`，没有就直接返回空串（不注入）。
   brain 在 `runDsh` 的 env 里传 `BOT_CHAT`/`BOT_FROM`（`brain/server.mjs:154`），所以这条链是活的。
2. **排序 query 现在是空的**：`buildInjection` 用 `process.env.BOT_TEXT` 排序，而 brain **没有**设置 `BOT_TEXT`
   → `query = ''` → 只按重要度与新近度挑条目。这也意味着「把贴进来的长文本塞进 `BOT_TEXT` 会污染排序」
   这个担心**当前不成立**；但将来谁要加它，只能传**用户原话**，不能传整段任务文本（那会把 8 KB 纪律当 query）。
3. **人物档案被注入两遍是刻意的，已裁决（2026-11-10，用户拍板「A」）**。两遍不是重复劳动：
   - 插件那份是**当轮视图**：`budgets.inject 1700` 里 `person 520`，按「近 30 天重要度 + 与 query 相关度」
     排序后截断，外加好感/熟悉度/称呼/复杂度的骰子/她学到的案例——**这些数值只有插件算得出来**，
     我们贴不出，所以插件那份不可能由我们代劳。
   - 我们那份是**首轮全文**：`people/<qq>.md` 原样贴，不排序、不截断。档案一旦超过 520 字，
     插件会先挤掉不常用的条目，而那些条目里可能有「他递过口令但没解开」这类**边界记录**；
     全文就是这张安全网。
   - 代价量过：重复的是 `people/<qq>.md` 约 520 字（≈300 input token），首轮实测总量 21725 token 的 1.4%，
     按 `code-cheap` 档一天二十来轮约 $0.001；不给续轮增加任何成本（我们只在第一轮贴）。
   - 真出过问题的不是重复，是**排序 query 为空**（见上条）和**缺文件静默**（见 §6 第 2 条），所以这两处才是要盯的。
   - 因此不再考虑「让 `context()` 不贴 people」：省的是 300 token，赔的是长档案里那几条边界。

## 6. 红线

1. **单一定义**：哪些文件、什么顺序、超长怎么办、注入多少——只在 `packages/persona/src/context.js`；
   出现第二份清单就算 bug（`persona-wiring.mjs` 的教训）。
2. **静默失败禁止**：缺文件、注入被砍、`api.mjs` 调用失败，都要在 `/health` 或日志里留下名字。
   "她答错了但一切正常"是本项目最贵的一类故障。
3. **不把内容拼进 app**：app 只认数字（`/persona` 的 pack 值）与开关，不认文本。
4. **harness 隔离**：`packages/persona` 里不许出现 qq/napcat/任务/面板字样；反向，
   `app/` 与 `brain/` 里不许出现 `persona/*.md` 路径。
5. 合并期间**同一工作树**：提交前 `git status` 并按 hunk 只挑自己的（多会话共用的老坑）。

## 7. 未验证（写清，免得当成事实）

- ~~插件在哪一步注入 `facts.md`~~ —— **已确认（2026-11-10）**：`apply(ctx)` 注册 `systemPrompt` 段
  `name: 'memory:person'`、`order: 9100`，`text` 每轮惰性调 `buildInjection`；私聊读 `facts.md`，
  群里只读 `facts.public.md`（没有就不注入，绝不回落私聊那份）。详见 §5.1。
- `npm i ./packages/persona` 能否让 DSH 正常加载本地包（是否要求发布名/版本匹配），**仍未实测**——
  我们走的是软链，所以文档里「两条路」只有一条真走过。
- `inlineEachTurn: true` 的每轮成本（预估每轮 +20 K `in`）未测；默认保持 `false`（只在第一轮贴）。
- 测试对插件自己仓库 fixture 路径的依赖：本仓 `node --test` 158 条全绿，算间接回答，
  但没有逐条清点（有临时目录用例，暂未发现外部依赖）。

## 8. 与其它文档的关系

- `docs/handoff.md` §「纪律与档案直接贴进第一轮」：本文件阶段 1 要搬走的那段。
- `docs/bot-backlog.md` 第 15 条（bot 独立页面 + 解耦 A/B/C）与第 16 条（多问一答/多答）。
- `docs/agentification-lessons.md` 第 3、4 条（两条手写清单一定漂 / 本地对机器上不对）。
