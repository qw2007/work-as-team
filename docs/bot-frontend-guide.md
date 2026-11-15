# bot 侧前端改造指南（给 bot 线）

> 目的：`/bot` 页面改成独立容器渲染以后，视觉与交互要跟面板一致，数据面一律走 `/v1`。
> 本文只写「怎么改才不返工」，不替你决定页面信息架构——那部分你们最清楚。
> 面板侧的对应实现在 `web/app.css`、`web/_side.html`、`web/index.html`，可以照抄，但**不要改**。

## 0. 先说结论（三条硬约束）

1. **数据只走 `/v1`**：页面自己的 JS 不许连库、不许连 NapCat，也不许回头调 `/api/*`（那是给浏览器 cookie 会话的）。
2. **视觉只对齐 token，不追求逐像素**：颜色、圆角、字号、间距、动效时长照 §2 的表；布局按你们页面的信息量自己排。
3. **不许引入构建链**：没有 npm、没有打包、没有框架。一个 `.html` + 一个 `.css` + 一个 `.js`，浏览器直接能跑。

## 1. 两条路线，先选一条

| 路线 | 做法 | 好处 | 代价 |
| --- | --- | --- | --- |
| **A. 借面板皮肤** | `<link rel="stylesheet" href="/app.css">`，直接用 `.block`/`.card`/`.pill`/`.btn` 等类 | 永远跟面板同步，改一次两边都变 | 依赖面板的类名稳定；面板改样式会波及你 |
| **B. 自带一层皮肤** | 复制 §2 的 token 到自己的 CSS，类名自定 | 互不影响 | 面板换肤时要手动跟一次 |

**建议 A**：`/app.css` 已经 token 化，`<link href="/app.css?v=…">` 直接引；只在「面板没有的组件」上写自己的补充样式，并统一加前缀（如 `.b-*`）避免撞名。

反代下有个坑：`/bot` 页面里**必须写绝对路径** `/app.css`。写相对路径 `app.css` 在 `/bot` 下会解析成 `/app.css`（碰巧对），但在 `/bot/xxx` 下会变成 `/bot/app.css`（404）。

## 2. 视觉 token（照抄这一张表）

### 颜色

| 用途 | 变量 | 深色值 | 说明 |
| --- | --- | --- | --- |
| 页面底 | `--ink-0` | `#0a0c0f` | 最深，页面背景 |
| 块底 | `--ink-1` | `#0e1114` | 卡片/区块 |
| 输入底 | `--ink-2` | `#12161a` | 输入框、代码块 |
| 边框 | `--line` | `rgba(255,255,255,.08)` | 一律 1px |
| 正文 | `--text-0` | `#e6e9ec` | 主要文字 |
| 次要 | `--text-1` | `#aab2bd` | 说明、表头 |
| 更次要 | `--text-2` | `#6b7480` | 元信息、时间 |
| 通过 | `--ok` | `#7fd6a0` | 状态：正常/通过 |
| 警告 | `--warn` | `#e8c07a` | 状态：等待/注意 |
| 失败 | `--bad` | `#e88a8a` | 状态：失败/异常 |

浅色主题由 `html[data-theme="light"]` 覆盖同名变量。**你们的页面如果也要跟随，读 `document.documentElement.dataset.theme` 即可**（面板把它写在这个属性上）。

### 形状与排版

| 项 | 值 |
| --- | --- |
| 圆角 | 卡片/区块 `10px`，输入/按钮 `8px`，胶囊 `999px` |
| 间距 | 区块内 `0.5rem`；区块之间 `1rem`；页面左右 `1rem`（窄屏）/ `1.4rem`（宽屏） |
| 正文字号 | `14px`，行高 `1.65` |
| 次要字号 | `12.5px` |
| 表头 | `11.5px`，`letter-spacing: .06em`，全大写或全中文小标题 |
| 数字 | `font-variant-numeric: tabular-nums`（金额、耗时、行数一律） |
| 等宽 | `ui-monospace, SFMono-Regular, Menlo, monospace`（ID、命令、路径） |

### 动效纪律

| 场景 | 时长 | 幅度 |
| --- | --- | --- |
| 出现（新消息、新行） | `160ms` | 位移 ≤ 2px，透明度 0→1 |
| hover | `120ms` | 位移 ≤ 1px 或只变色 |
| 运行中 | 不做无限呼吸/扫光 | 用「左边 2px 竖线 + 淡底」表示 |
| 颜色变化 | `600ms` | 只用于状态迁移（queued→running） |

禁止：整块卡片呼吸、边框流水灯、逐字打字机。这些在真实数据下会跟轮询撞成「闪烁」。

## 3. 组件规范

### 区块

```html
<section class="block">
  <h2>标题<span class="n">12 个</span></h2>
  <p class="muted">一句话说明这块在干什么。</p>
  …内容…
</section>
```

- `<span class="n">` 放计数/时间，右对齐；
- 说明文字一律 `.muted`，不要用浅色小字硬写颜色。

### 状态胶囊

```html
<span class="pill ok">正常</span>
<span class="pill warn">等审批</span>
<span class="pill bad">失败</span>
<span class="pill">已取消</span>
```

深色下自带淡底 + 描边；浅色下由 `html[data-theme=light] .pill.*` 覆盖成深字浅底。**不要自己在行内写 `color:`**，否则浅色主题会看不清。

### 表格（列表）

宽表在窄屏必须能横滚，别把列切掉：

```css
@media (max-width: 900px) {
  table { display: block; overflow-x: auto; }
  table th, table td { white-space: nowrap; }
}
```

行内操作（批准/驳回这类）在窄屏不要横排挤在一起：`td:last-child { display: flex; gap: .5rem; }`，并允许换行。

### 页签

页签条**不要用 `<nav>`**（面板冒烟有一条「全站只能有一个 `<nav>`」，虽然只查面板的 `web/*.html`，但保持同一约定不会踩到将来）：

```html
<div class="subtabs" role="tablist">
  <button role="tab" aria-selected="true" data-t="tb-a">甲</button>
  <button role="tab" aria-selected="false" data-t="tb-b">乙</button>
</div>
```

切换只切 `is-hidden`，**不要重建 DOM**——2 秒轮询会把重建的节点连同动画一起重播一遍，看起来就是闪。

### 表单

- 输入框：`background: var(--ink-2); border: 1px solid var(--line); border-radius: 8px; padding: .45rem .6rem;`
- 主按钮：`background: rgba(127,214,160,.14); border: 1px solid rgba(127,214,160,.35); color: var(--text-0);`
- 危险按钮：`border-color: rgba(232,138,138,.4); color: #e88a8a;`
- 提交前要有「正在提交」态（按钮 `disabled` + 文案变化），不要把并发交给用户手速。

## 4. 数据面：只用 `/v1`

前缀 `/v1`，鉴权 `Authorization: Bearer $SERVICE_TOKEN`（容器间用 `X-Bot-Token` 的场景见 `docs/v1-contract.md` §3）。

### 已可用（22 条，`docs/v1-endpoints.json` 是机器可读清单）

| 用途 | 端点 |
| --- | --- |
| 健康 | `GET /v1/health` |
| 任务列表/详情 | `GET /v1/tasks`、`GET /v1/tasks/{id}` |
| 待审批 | `GET /v1/approvals` |
| 批准/驳回 | `POST /v1/tasks/{id}/approve`、`POST /v1/tasks/{id}/reject` |
| 建任务 | `POST /v1/tasks` |
| 急停/恢复 | `GET /v1/kills`、`POST /v1/kill`、`POST /v1/kill/{id}/resume` |
| 交付物 | `GET /v1/tasks/{id}/docs`、`GET /v1/tasks/{id}/docs/{name}` |
| 事件流 | `GET /v1/events?since_id=&kind=`、`POST /v1/events` |
| 开关 | `GET/POST /v1/bot/settings` |
| 白名单 | `GET/POST /v1/bot/whitelist` |
| 群设置 | `GET/POST /v1/bot/groups`、`POST /v1/bot/groups/{gid}/voice-sent` |
| bot 状态 | `GET /v1/bot/state`（转发到 bot 容器） |

### 三条格式约定

1. **时间**一律 ISO8601 带时区（`2026-11-15T20:41:03+08:00`），前端自己转本地；
2. **金额**一律十进制字符串（`"0.0131"`），`JSON.parse` 后是 number 也要按 `toFixed(4)` 显示，别用浮点累加；
3. **错误**一律 `{"detail": ...}` 或 `{"error": {"code","message"}}`；`429 daily_limit`、`503`、`502 bot_unreachable` 要分别给不同文案——不要所有失败都显示「出错了」。

### 只读 vs 可写

- 开关、白名单、群设置：**写口在面板**（`/v1/bot/*`），bot 侧只读；
- 审批、建任务、急停：bot 侧可写（这是它们的产品价值）；
- 任何写操作都要带 `actor`（谁的账号/谁的动作），账本要能回答「谁批的」。

## 5. 反代注意（`/bot` 挂在面板后面）

| 事项 | 说明 |
| --- | --- |
| 静态资源 | 一律绝对路径 `/xxx`；面板的 `/app.css` 可直引 |
| 尾斜杠 | `/bot/` 会被 301 到 `/bot`；页面内链接不要带尾斜杠 |
| SSE / 长轮询 | 目前不支持；要实时就用 2 秒轮询 + 只切 DOM 不重建 |
| 上传/导出 | 走 `/api/bot/*`（不在代理排除表里），别用 `/bot/xxx/download` |
| 错误页 | bot 容器挂了面板回 502 `bot_unreachable`，你们的页面要能自己说明「服务重启中」 |

## 6. 验收清单（改完逐条打勾）

- [ ] 390px 与 1440px 各截一张：**没有横向滚动**，按钮都能点到；
- [ ] 颜色只来自 §2 的 token（`grep -n "#[0-9a-fA-F]\{6\}" *.css` 应只剩 token 定义）；
- [ ] 页面里没有 `<nav` 字面量（页签用 `div role="tablist"`）；
- [ ] 数据全部来自 `/v1`（`grep -n "db\.\|psycopg\|api/" *.js` 无命中，除 `/v1`）；
- [ ] 轮询只切 `is-hidden`/`textContent`，没有 `replaceChildren` 重建整块；
- [ ] 出错时三种状态各有话说：网络断、鉴权失败（401）、限流（429）；
- [ ] 深色/浅色都看过一眼（`html[data-theme="light"]` 下胶囊、按钮、表头这三处最容易发白）。

## 7. 边界（别做这些）

- 不改面板的 `web/*.html`、`web/app.css`（冲突归你们提 issue，我这边改）；
- 不在 bot 页面里实现「任务详情/审批流」的完整副本——那是面板的职责，bot 页只要「能看能批」；
- 不引入框架/打包/TS 构建；
- 不把 `SERVICE_TOKEN` 写进前端 HTML（浏览器能看到）——页面要数据，让后端代取。

## 8. 相关文档

- `docs/v1-contract.md` — 端点表、错误码、`/v1/bot/*` 的转发与透传语义
- `docs/v1-endpoints.json` — 机器可读清单（冒烟会比对它和实际路由）
- `docs/decoupling-bot-web.md` — 解耦的边界与迁移顺序
- `docs/bot-panel-decouple.md` — 你们那份（存在性/归属）
