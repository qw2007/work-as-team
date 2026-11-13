# 步 1：`/bot` 反代（面板侧预案）

> 前置：bot 拆成独立容器并有监听端口与 `/bot` 路由。**容器地址未定之前这里只写规则，不接代码**——
> 盲目接一条打不通的反代，会让现在的 `/bot` 从「能用」变成「503」。

## 规则（与 `docs/v1-step0-plan.md` §9 一致）

| 路径 | 去向 |
| --- | --- |
| `/bot`、`/bot/*` | `http://bot:8010/bot…` |
| `/api/bot/*` | `http://bot:8010/api/bot/*`（页面自己的 XHR：state/switch/whitelist/mute/napcat-qr） |
| `/app.css` | **仍由面板提供**（bot 页面只引用这个路径，外观不分叉） |
| `/api/bot/onebot` | **不进反代**：NapCat 上报在步 2 之后直连 bot 容器 |

## 两种可选实现（哪个先定容器就用哪个）

1. **compose 内置反代**（推荐，零代码）：给 app 服务加一条
   ```yaml
   # docker-compose.yml 的 app 服务里
   environment:
     BOT_UPSTREAM: ${BOT_UPSTREAM:-}
   ```
   由 nginx/caddy 侧车做 `location /bot/ { proxy_pass http://bot:8010/bot/; }` 与
   `location /api/bot/ { proxy_pass http://bot:8010/api/bot/; }`。
2. **应用内 ASGI 代理**（不引侧车）：`app/bot_proxy.py` 用 httpx 转发，
   `BOT_UPSTREAM` 为空时**完全不注册**（默认路径不变，`/bot` 仍走进程内渲染）。

## 上游（2026-11-13 定）
- 服务名 `bot`，容器内端口 **8010**（与 app 同号，只换 `command`；宿主不映射，入口只有反代）。
- 步 1 期间 bot 容器**仍带 `DATABASE_URL`**（步 3 才摘），**不挂 `docker.sock`**（归 sandboxd）。
- **先等 `docker compose ps` 里 bot 健康再接反代**——接早了 `/bot` 从 200 直接 503。
- 步 1 期间 bot 起时带 `BOT_INGRESS=0`：`/api/bot/onebot` 不注册（404），NapCat 仍上报给 app。
- `/bot` 是**完整 HTML**（`web/bot.html` 第一行 `<!doctype html>`），反代直接透传，不加模板外壳。

## 关键细节：`/bot` 不能带尾斜杠
页面里 `href="app.css"` 与 `fetch("api/bot/…")` 都是**相对路径**：`/bot` 下解析成 `/app.css`、`/api/bot/…`（对）；
`/bot/` 下会变成 `/bot/app.css`、`/bot/api/bot/…`（错，白屏）。所以 **`/bot/` → 301 到 `/bot`**。

## 验收（两条必须同时成立）

```bash
# ① 面板模板里仍然只有一个 <nav>
grep -c '<nav' web/*.html | grep -v ':0' | wc -l      # 期望 1

# ② /bot 的 HTML 里没有面板的 <nav> 结构（说明真的是交给 bot 渲染的）
curl -s -b "$COOKIE" http://127.0.0.1:8010/bot | grep -c '<nav'          # 期望 0
```

## 回滚

- 应用内代理：把 `BOT_UPSTREAM` 清空 → `/bot` 回到进程内渲染（bot 仍在 `app/bot/`，功能不变）。
- 侧车反代：删掉两条 `location`，`/bot` 回到面板。

## 已确认（2026-11-13）
1. 上游 `http://bot:8010`；
2. `/bot` 是完整 HTML，直接透传。

## 「拿不到容器地址就不能接」的理由（保留）

1. bot 容器的服务名与监听端口（默认猜 `bot:8010`）；
2. bot 的 `/bot` 页面是否自己出完整 HTML（含 `<!doctype>`）——如果只出片段，反代要额外加一段模板外壳。