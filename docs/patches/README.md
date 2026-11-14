# `docs/patches/`：给 bot 线的补丁

这里存的是**给 bot 线、但不由我这侧直接改**的补丁（约定：`app/bus.py`、`app/bot_*`、`brain/` 由对方负责，
我这边只出 patch，不落代码）。每个补丁都在本仓库的当前 `HEAD` 上 `git apply --check` 通过。

## `bus-client-id-retry.patch`

**解决两个问题**（顺序很重要）：

1. **丢事件**：`bus._remote()` 只有一次 `urlopen(timeout=3.0)`，没有重试。bot 容器没有
   `DATABASE_URL`，所以**每条事件都走这条 HTTP**——一次超时/一次面板重启，那行事件就永久没了，
   而 `publish()` 只 `log.warning` 就返回 `0`，调用方无感。
2. **重试带来的重复**：加了重试之后，如果「写成功但回包超时」，重试会再插一行。面板侧
   `POST /v1/events` 已经支持 `client_id` 幂等（`db/migrations/009_event_client_id.sql`
   + 部分唯一索引），所以补丁让 `publish()` 在**重试之外**生成一次 `client_id`，直写库与 HTTP
   兜底共用它。

**改动**（两个文件、4 个 hunk）：

- `app/bus.py`
  - `import time` / `import uuid`
  - `_remote(kind, payload, client_id)`：body 带 `client_id`；最多 3 次重试（0.3s/0.6s/0.9s 退避），
    三次都失败才 `log.warning` 并回 `0`
  - `publish()`：`client_id = f"{kind}.{uuid.uuid4().hex}"`，`db.add_event(..., client_id=client_id)`，
    兜底时传给 `_remote`
- `app/db.py`
  - `add_event(..., client_id: str | None = None, ...)`：INSERT 多一列 `client_id`
    （`NULL` 不进唯一索引，所以旧调用方行为不变）

**前置条件**：面板侧迁移 `009_event_client_id.sql` 已执行（我们这边已跑）。

**应用**：

```bash
cd /root/work-as-team
git apply --check docs/patches/bus-client-id-retry.patch   # 先 dry-run
git apply docs/patches/bus-client-id-retry.patch
python -m compileall -q app
docker compose up -d --build app bot
```

**验证**（在 bot 容器里，或任何能打到面板 `/v1/events` 的地方）：

```bash
# 同一个 client_id 发两次：第一次 201 duplicate:false，第二次 200 duplicate:true，id 相同
curl -sS -X POST http://app:8010/v1/events \
  -H "Authorization: Bearer $SERVICE_TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"bot.probe","client_id":"patch-check-1","payload":{"n":1}}'
```

**回滚**：`git checkout -- app/bus.py app/db.py`（补丁不改表结构，回滚不需要动库）。

**不做的事**：不改事件语义（仍是「先落表再派发」）；不给 `publish()` 加重试调用方——重试只发生在
`_remote()` 内部，`publish()` 仍是同步一次调用；不动 `bus.fanout()` 的位置（冒烟按源码顺序断言
`add_event` 先于派发）。
