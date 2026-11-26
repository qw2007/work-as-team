# `/v1` 清单怎么取、形状怎么对（给 bot 侧）

> 结论先说：**不要手抄路由**。清单是 `docs/v1-endpoints.json`（机器可读、随仓库走），
> 形状是 `GET /v1/docs/v1-endpoints.json`（跑着的面板自己吐出来）。两份对不上就是 bug——
> 面板侧冒烟里有双向比对，你那边也可以照抄同一套判据。

## 1. 拿到清单的三种方式

| 方式 | 命令 | 适用 |
| --- | --- | --- |
| 仓库里读 | `git show origin/main:docs/v1-endpoints.json` | CI / 离线对账 |
| 跑着的面板读 | `curl -s -H "Authorization: Bearer $SERVICE_TOKEN" $PANEL/v1/docs/v1-endpoints.json` | 部署后自检 |
| 只读正文（带 ETag） | 同上 + `-H 'If-None-Match: "<上次的 sha256>"'` → 304 | 缓存 |

第 2/3 条是 `GET /v1/docs/{name}`：正文 + `ETag`（= sha256）+ `X-Content-Sha256`；
`If-None-Match` 命中回 **304**，没有正文。`/v1/docs` 的 `files[]` 里有 65 份 md 的
`name/size/mtime/sha256`，按 sha256 去重即可。

## 2. 清单的形状

```json
{
  "endpoints": [
    {"method": "GET", "path": "/v1/tasks", "auth": "service",
     "response_keys": ["items"], "note": "最近 50 条"}
  ]
}
```

- `auth`：`service`（要 `SERVICE_TOKEN`）/ `none`（`/health` 这类）。
- `response_keys`：**顶层键**，不是逐字段 schema——面板侧的冒烟就是按这个比对的。
- 没有 `response_schema` 字段：逐字段类型故意不写死，避免「文档比代码新」的假通过。

## 3. 两边怎么对账（各跑一遍，判据一样）

```python
# 1) 路由集合：清单里的每一条都必须真的挂在应用上，反之亦然
declared = {(e["method"], e["path"]) for e in manifest["endpoints"]}
actual   = {(m, r.path) for r in app.routes for m in getattr(r, "methods", ()) if r.path.startswith("/v1")}
assert declared == actual, (declared ^ actual)
```

两个已知坑（面板侧都踩过）：

1. **路径参数写成 `{name:path}`** —— FastAPI 的 `route.path` 会保留 `:path` 字面量，
   集合比对照样报错「清单里的 X 必须真的挂在应用上」；用普通 `{name}`。
2. **`/docs` 与 `/docs/{name}` 同时存在** —— 批量与单篇都要有，别为了省一条路由把
   批量删掉（bot 侧一次拉 8 份就是靠这条）。

## 4. 语义边界（不写在 schema 里、但必须知道）

- **写口与读口不同源**：`POST /v1/bot/settings` 能写 `BOT_BALANCE_MIN_CNY`，但
  `GET /v1/bot/settings` 的 `items` 只列 `app/settings.py` 白名单里的六键；
  读回要用 `GET /v1/bot/settings/{key}`（或 `db.get_setting()`）。
- **`/v1/templates` 的预算**：`budget.usd` 是唯一权威（`budget_usd` 是兼容字段）；
  `bench`/`noop` 为 `null`，表示「模板没写预算」，不是 0。
- **`/v1/events` 的 `client_id`**：同一 `(kind, client_id)` 只落一行，重复投递回 200 +
  `duplicate: true` 并带首次的 `id`；不传就每次一行。
- **`/v1/tasks` 的建任务**：请求带 `client_id` 时按 `created_by + 标题` 幂等，
  命中回 200 + `deduped: true`（只匹配非终态任务）。
