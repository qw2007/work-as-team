# 升级、回滚与恢复演练（H，2026-10-28 本机实测）

这份文档回答一个问题：**换版本要多久、会不会炸、炸了怎么退**。
数字是量出来的，不是估的；命令可以照抄。

## 演练环境（不碰线上）

```powershell
git worktree add -f .stage\reltest v0.3.0
cd .stage\reltest
Copy-Item ..\..\.env .env          # 复制密钥文件（已在 .gitignore）
# 追加三段，隔离端口：
# POSTGRES_PORT=55432  REDIS_PORT=56379  APP_PORT=8011
```

- 独立 worktree + `docker compose -p reltest`：镜像名变成 `reltest-app`、卷名带 `reltest_` 前缀，
  **与线上的 `work-as-team-app` 互不影响**（已核实）。
- 只起 `postgres redis app`（`--no-deps`，不含 litellm）。这时 `/health` 是
  `{"status":"degraded","degraded":["litellm"]}`、Docker 健康显示 `unhealthy`——
  这是**部分栈**的预期表现，不是发布缺陷。全栈下是 `ok` / `healthy`。

## 实测结果

| # | 步骤 | 命令要点 | 实测耗时 | 冒烟 |
| --- | --- | --- | --- | --- |
| A | 空库起 v0.2.0 | `git checkout v0.2.0` → `build app` → `up -d --no-deps postgres redis app` | build **67s**、up **17s** | `PASS 634 checks` |
| B | 升级 v0.3.0，**跳过迁移** | `git checkout v0.3.0` → `build` → `up -d --force-recreate app` | build **66s**、up **14s** | **FAIL**：`relation "submissions" does not exist` |
| B′ | 补迁移（幂等） | `psql -U wat -d wat -q -f /docker-entrypoint-initdb.d/001_schema.sql` | **1s**（只输出 NOTICE … skipping） | `PASS 821 checks` |
| C | 回滚到 v0.2.0 | `git checkout v0.2.0` → `build`（层缓存命中）→ `up` | build **21s**、up+cold **27s** | `PASS 634 checks` |
| D | 恢复 v0.3.0 | `git checkout v0.3.0` → `build` → `up` | **46s**（build+up） | `PASS 821 checks` |

一句话：**热缓存下一次 build 20–70 秒；升级或回滚一到两分钟能完成**。
A→D 全程（含一次失败）不到十分钟。

## 最大的发现：schema 不自动迁移

`db/init/001_schema.sql` 只在 **postgres 卷第一次初始化**时执行（`docker-entrypoint-initdb.d` 的机制）。
之后应用启动**不会**再跑它——所以「新版本加了表/列」而没手工迁移时，表现是：

- `/health` 表面上还活着；
- 第一次碰到新表的请求 `500`（B 阶段就是 `submissions` 表不存在）；
- 冒烟立刻挂出来，不会静默。

这既是发布流程的隐患，也是好事：失败很响。**发布时必须把迁移当成独立一步**。

## 发布流程（写死，照此执行）

```bash
# 0) 备份（见 docs/backup-drill.md / docs/runbook-m4.md）
ssh root@<host> 'cd /root/work-as-team && scripts/backup.sh'

# 1) 取新版本
git fetch --tags && git checkout vX.Y.Z

# 2) 先迁移，再起新镜像（顺序不能换）
docker compose exec -T postgres psql -U wat -d wat -q -f /docker-entrypoint-initdb.d/001_schema.sql
docker compose build app
docker compose up -d --force-recreate app

# 3) 验收：健康 + 冒烟（约 20 秒）
curl -s http://127.0.0.1:8010/health
docker compose exec -T app python tests/test_smoke.py | tail -2
```

回滚：

```bash
git checkout vOLD && docker compose build app && docker compose up -d --force-recreate app
docker compose exec -T app python tests/test_smoke.py | tail -2     # 实测 PASS 634
```

回滚**不需要**反向迁移：旧版本不查新表（C 阶段实测全过）。但如果新版本**改了列语义**，
回滚后旧代码读到的可能是新口径的数据——这种变更必须单独评估，不能照搬这条。

## 清理演练环境

```bash
docker compose -p reltest down -v
git worktree remove --force .stage/reltest
```

## 还没做（记进 backlog）

- **把 001 拆成增量迁移**：`db/init/00N_*.sql` + 一张 `schema_version` 表，启动时按版本号顺序执行、
  记录已应用版本。现在「迁移」靠人记得跑一条 psql，漏了就是 B 阶段那种 500。
- 演练只覆盖了 `postgres+redis+app`；带 litellm/agent 的完整栈升级还没演练过（成本高、镜像大）。

---

## 已修复（2026-10-28 当日）

上面这条「schema 不自动迁移」已经改掉，不用再记着跑 `psql`：

- `db/init/001_schema.sql` 现在**只建台账** `schema_version`（这个目录仍然只在空卷时执行）；
- 全部变更搬到 `db/migrations/00N_*.sql`（`001_schema.sql` 就是原来的整份幂等 DDL）；
- `app/migrate.py` 在每次 app 启动时对账：缺哪份跑哪份，跑完写台账，**失败不阻止启动**（`/health` 的 `schema` 组件会显示 `pending`）。

所以升级流程收缩成两条：`docker compose build app` → `docker compose up -d --force-recreate app`，
回滚同理（旧版本不认识新表，不需要反向迁移）。

冒烟新增一节（`ok  migrate`，共 11 条断言）：在**临时库**上从 0 跑到全绿、再跑一次必须
什么都不做、`schema_version` 行数等于文件数、建出来的表与 `db.TABLES` 一致——在主库上测
只能证明「已有的表还在」，证明不了「空库能建起来」。