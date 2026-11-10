# 阶段 2 交接：把插件搬进 `packages/persona/`（给插件线）

> **状态：已完成（2026-11-10）。** 回执见 `docs/handoff.md`「阶段 1」节与 `docs/persona-boundary.md` §5：
> 提交 `ec385f6`（搬包）+ `1c61f01`（测试入口认 TAP），测试 **158 条**（不是 111——对方仓库实际条数），
> 加载方式选了**软链** `profiles/node_modules/dsh-memory-persona -> /packages/persona`（原目录留
> `.bak-20261110`），`docker-compose.yml` 的 brain 加 `- ./packages:/packages:ro`。
> 这份文档保留作记录，**不要再照着做一遍**；要动包的加载方式，先看下面第 5 节的两条路。

> 写于 2026-11-10。发起：brain 线。执行：插件线。**先读 `docs/persona-boundary.md`**，
> 那份是方向的来源，这份只讲「这一次要你做什么、做到什么算完、什么不许做」。

## 0. 为什么现在要你做这一步

阶段 0 已经上线（`b2ebea4`）：`brain` 不再按路径四处直连插件源码，改成只问一个文件
`brain/persona-api.mjs`。但它里面还是这样取的：

```js
export const PLUGIN_DIR = join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona');
const mod = await import(pathToFileURL(join(PLUGIN_DIR, 'src', rel)).href);
```

也就是说：**源码还在你的仓库，本仓只认「装进 profile 的那个包」**。阶段 2 要做的是把源码
搬进本仓、让本仓能自己跑你的 111 条测试；**行为一行不改**。

## 1. 这一阶段你只做四件事

| # | 做什么 | 完成判据 |
|---|---|---|
| 1 | 在本仓建 `packages/persona/`，把插件仓库的 `src/`、`tests/`、`package.json` 搬进来 | `git ls-files packages/persona` 四类文件都在；`packages/persona/package.json` 的 `name` 仍是 `dsh-memory-persona` |
| 2 | 写 `packages/persona/api.mjs`：**转发层**，导出四个模块入口（见第 3 节） | `node -e` import 它，四个导出都是函数 |
| 3 | 把 111 条测试接进本仓：一条命令跑完，失败退出码非 0 | `bash scripts/persona-tests.sh` 全绿（脚本你写，见第 4 节） |
| 4 | 让 DSH 从本仓加载这个包（软链或 `npm i ./packages/persona`，二选一，见第 5 节） | brain 的 `/health` 与 `scripts/persona-api-selfcheck.sh` 都通过（第 6 节） |

**不要做**（这一阶段一律不改）：不改 `context()` 的注入逻辑、不改记忆 schema、不改好感数值、
不加新表/env、不动 `brain/memory/` 与 `brain/persona/` 里的数据文件。这些是阶段 1 与以后的事。

## 2. 目录与文件名

```
packages/persona/
├── package.json          ← name 保持 dsh-memory-persona（profile 里已按这个名字装）
├── api.mjs               ← 转发层（第 3 节）
├── src/                  ← 原样搬：ledger.js pack.js aliases.js rotate.js（以及它们在用的 helper）
├── tests/                ← 原样搬，111 条一条都别删
└── README.md             ← 三行：这是什么、谁在用、怎么跑测试
```

`packages/persona/` 里**不许出现** `qq`、`napcat`、`onebot`、任务、面板这些字样
（`docs/persona-boundary.md` 红线 4）。它只认 `chat` 字符串与 `{{DSH_HOME}}` 下的文件。

## 3. `api.mjs` 的签名（按已上线的实现抄，别新设计）

线上转发层是 `brain/persona-api.mjs`（129 行），这一阶段 `api.mjs` 只搬**模块入口那一半**：

```js
export const DSH_HOME;                 // string，只算一次
export const INLINE_MAX = 24000;       // 首轮注入上限（阶段 1 用得上，先导出不消费）
export async function ledger();         // -> { note(chat, n, reason) ... } | undefined
export async function pack();           // -> { load() ... } | undefined
export async function aliases();        // -> { load()/match() ... } | undefined
export async function rotate();         // -> { readMarker(), clearMarker() ... } | undefined
export function pluginState();          // -> { dir, modules: { 'ledger.js': true, ... } }
```

约定（照线上实现，别改）：

- **懒加载、失败可重试**：读不到就返回 `undefined` 并打一行 `[persona] <项> 读不了，这一项降级：<msg>`，
  **不抛**；失败不写死缓存（`getAliasModule()` 把 `false` 恒久缓存的故障已经发生过一次）。
- `pluginState()` 只报「取过没有、成功没有」，不报路径以外的细节。
- **这一阶段 `api.mjs` 不导出 `context()`**：注入逻辑还在 `brain/persona-api.mjs`，
  阶段 1 才搬进来。现在就在包里放一份 `context()` = 第二份清单，是我们要消灭的病。

## 4. 测试入口

新增 `scripts/persona-tests.sh`（宿主跑，仓库根执行）：

```bash
#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
npm --prefix packages/persona test      # 或者你们原来的 runner，能 return 非 0 就行
```

要求：**不需要网络、不需要 QQ/NapCat、不需要 postgres**；跑完打印通过条数；
有失败时**打印失败用例名**（不要只给一个总失败数）。

## 5. 加载方式（二选一，实测哪个先用哪个）

- **软链**（最快，未实测）：brain 容器里
  `$DSH_HOME/profiles/node_modules/dsh-memory-persona` → 指向仓库里的 `packages/persona`。
  注意 brain 容器只挂了 `./brain`、`./docs` 和 `brain-home` 卷，**没挂 `packages/`**；
  这条路要先在 compose 里加一条只读挂载（`./packages:/packages:ro`），属本仓改动，写进回执。
- **本地安装**（未实测）：`npm i ./packages/persona`，让 profile 的 `node_modules` 里有真包。
  `docs/persona-boundary.md` 第 7 节记着这条没验过：DSH 是否要求发布名/版本匹配、
  `package.json` 的 `peerDependencies` 是否要写 `@deepseek-ai/dsh@0.2.0-rc.2`。

**两种都要能回滚**：`npm uninstall` 或软链指回原目录，恢复「插件来自你的仓库」的老状态。

## 6. 验收（你跑一遍，把输出贴进回执）

```bash
# 1) 包自己的测试
bash scripts/persona-tests.sh

# 2) 契约自检（要 brain 容器起着；app 容器没有 node）
bash scripts/persona-api-selfcheck.sh
```

`persona-api-selfcheck.sh` 现在的期望输出（`8479a53` 实测）：

```
第一轮 ['AGENTS.md', 'persona/voice.md', 'persona/memory.md', 'memory/people/100000000.md']，
       共 10712 字（上限 24000）；后续轮 0 份
插件模块：{'pack.js': True, 'aliases.js': True, 'rotate.js': True, 'ledger.js': True}
✓ persona-api 契约自检通过
```

**插件模块那行四项都是 `True` 才算加载成功**（这项自检先在容器里把四个能力都取了一遍，
懒加载没被调用时它本来就是空的）。

再补两条真机：

```bash
# /persona 与 /aliases 都该 200
docker compose exec -T app python -c "import urllib.request,json; print(json.load(urllib.request.urlopen('http://brain:8080/persona'))['proactive'])"
docker compose exec -T app python -c "import urllib.request,json; print(json.load(urllib.request.urlopen('http://brain:8080/aliases'))['aliases'])"
```

一条 QQ 真实对话（私聊即可）：她要能正常回，且 `docker compose logs --since 3m brain` 里
**不出现** `[persona] … 读不了`、`[rotate] … 读不了`、`[aliases] … 读不了`。

## 7. 回执（提交里附，或回给 brain 线）

1. `git log --oneline` 里这次的提交哈希；
2. `bash scripts/persona-tests.sh` 的末几行（通过条数）；
3. `bash scripts/persona-api-selfcheck.sh` 的完整输出；
4. 你选了软链还是本地安装、改了哪些 compose/文件；
5. 有没有动到 `brain/` 下任何文件（应为无）。

## 8. 我接手什么（阶段 1，等你这个合进 main）

- 把 `brain/persona-wiring.mjs` 的 `FILES` 表与 `brain/persona-api.mjs` 的 `context()/readBrain()/inlineList()`
  搬进 `packages/persona/src/context.js`，`brain` 只传 `{chat, from, unlocked, first, maxChars}`；
- 删掉 `brain/persona-wiring.mjs`，`brain/persona-api.mjs` 退化成「从包里 import 再转发」；
- 冒烟断言改成「`brain/` 里不许出现 `persona/*.md`、`memory/people/`、`FILES` 表」，
  并保留「首轮 0 次 read、续轮 0 次 read」的真机读数。

**所以顺序是：你先给骨架 + 测试 + 加载 → 我搬注入 → 阶段 2 结束。**

## 9. 已知未验证（别当成事实）

| 项 | 现状 |
|---|---|
| 插件在哪一步注入 `facts.md`（hook 名与时机） | 没在本仓读过源码确认；阶段 1 动注入前要先读 |
| `npm i ./packages/persona` 能否被 DSH 正常加载 | 未实测；两条路都试过再定 |
| `inlineEachTurn: true` 的每轮成本 | 未测，默认 `false` |
| 111 条测试对自身 fixture 路径的依赖 | 未清点；搬进 `packages/persona/tests` 后如有绝对路径要一起改 |

## 10. 协作规矩（老坑，别踩）

- 多会话共用一个工作树：**提交前 `git status`**，只按 hunk 挑自己的；不要 `git commit --amend`
  （已经误收过别人 9 个文件）。
- 推两个远端：`git push origin main; git push github main`，三处 refs 必须相等。
- 这批改动**不改行为**，所以冒烟必须还是绿的：`docker compose exec -T app python tests/test_smoke.py`
  （改完测试文件要 `docker compose cp tests/test_smoke.py app:/srv/tests/test_smoke.py`，
  `cp` 到目录会嵌成 `/srv/tests/tests` 的坑已经踩过）。
