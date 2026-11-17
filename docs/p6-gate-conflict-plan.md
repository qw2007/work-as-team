# 同门禁 / 同资源冲突测试方案（P6 前置，2026-11-18）

> 目的：现在只验过「两个任务互不干扰」（2 并发、4 并发、8 并发都是**不同**任务各自跑通）。
> 从没验过「两个任务抢同一份互斥资源」时会发生什么。
> 这件事决定 P6（多盒子 / 多执行器）能不能做——并行安全不成立，多执行器只是放大故障。

## 0. 现状：代码里已知的三条事实（决定了测试怎么写）

| 事实 | 位置 | 含义 |
| --- | --- | --- |
| 沙箱没有并发上限，也没有信号量 | `app/sandbox.py` 的 `run()` 只发 HTTP 给 `sandboxd` | 同时来 8 个阶段就会有 8 个容器请求，`sandboxd` 自己排不排队未验 |
| 入队只有两把 advisory lock | `db.create_task_with_event`（`wat:queue`、`wat:create:<actor>`） | 只保护「建任务」这一段，不保护「跑门禁」 |
| 门禁命令无共享资源概念 | `config/gates.yaml` 的 `kind: command` | 两个任务跑同一条命令 = 两份独立进程，互相不知道对方存在 |

**所以本方案不是「验证锁对不对」，而是「量出没有锁时会发生什么」**——先拿到事实，再决定要不要加锁。

## 1. 场景一：互斥文件（最像「同时改 gates.yaml」的那种）

### 构造

模板里给 `dev` 阶段挂一个门禁，命令用「已存在则失败」的语义：

```yaml
# 测试用模板 .stage/conflict.yaml（不进 config/templates）
verify:
  name: mutex-probe
  expect_exit: 0
```

门禁命令（走 `config/commands.yaml` 白名单新增一条 `mutex-take`）：

```sh
mkdir /work/shared && echo taken > /work/shared/owner || exit 9
```

`/work/shared` 放在**任务之间共享**的挂载点（不是 `workspaces/task-<id>/`），这样两个任务才真的抢同一个路径。

### 跑法

两个任务同刻入队、同刻被两个 worker 线程领走：

```bash
(app python /tmp/p4-run.py "conflict-A" "只回一句 A" conflict 0.02 &) ;
(app python /tmp/p4-run.py "conflict-B" "只回一句 B" conflict 0.02 &) ;
wait
```

### 期望（先写下来，跑完对）

| 观察点 | 期望 | 若不符 |
| --- | --- | --- |
| `gates` 两条记录（每任务一条） | 一条 `exit=0`、一条 `exit=9` | 两条都 0 → 说明「独占」没被真正持有（可能是 `mkdir` 时另一进程已退出） |
| `tasks.status` | 一条 done、一条 failed | 两条都 done → **互斥失效**，这是必须记下来的事实 |
| `events` 顺序 | 失败那条有 `stage.gate → error` | 没有 → 失败被吞了 |

### 这条测出来能回答什么

「同时改同一份 `gates.yaml`」会不会两边都以为自己成功。**现在答案是未知**，因为门禁进程之间没有任何协调。

## 2. 场景二：同时急停（控制面冲突）

### 构造

- 起 3 个任务：`#P`（父，`waiting_children`）+ `#C1`、`#C2`（子，正在跑）；
- 同时发两条 `POST /v1/kill`：`{"scope":"task","target":<P>}` 与 `{"scope":"task","target":<C1>}`。

### 期望

| 观察点 | 期望 |
| --- | --- |
| `cancels` 表 | 两条 active 记录，`reason` 各自不同 |
| 子树状态 | P、C1、C2 全 `cancelled`（急停按子树生效，`e3b948f` 已实现） |
| `decisions` | 两条 `kill` 记录，`actor` 不为空 |
| 是否死锁 | `resume` 后能从 `waiting_children` 继续（`reopen_parent`） |

**风险点**：两次 `cancel()` 若一个在 `UPDATE` 子树、一个在 `settle_parent`，可能把父任务落在 `cancelled` 之外的中间态——这是要看的。

## 3. 场景三：沙箱并发上限（资源面）

### 构造

8 个任务同刻进入 `dev` 阶段（每个阶段一次 `sandbox.run`），在跑的过程中采样：

```bash
for i in $(seq 1 20); do docker ps -q --filter "label=wat.task" | wc -l; sleep 1; done
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
```

### 期望

| 观察点 | 期望（或至少要知道的数） |
| --- | --- |
| 容器峰值 | ≤ 8（= 线程数），且不出现 `conflict / already allocated / name in use` |
| `sandboxd` 行为 | 要么排队（延迟上升、无 5xx），要么拒绝（429/5xx）——**不能既排队又超时静默失败** |
| `app` 内存 | 峰值 < 512 MiB（8 并发时实测 167 MiB，这里多了容器请求，看增量） |

### 这条测出来能回答什么

多执行器（P6.4 codex adapter）会不会因为「一个任务一个容器」把机器压垮——需要一个硬上限还是一个队列。

## 4. 判定与产出

- **不通过的唯一标准是「静默」**：两边都成功、或失败但没有 `events`/`gates` 记录，才算 bug；
  「一个成功一个失败」是**可接受的现有行为**（互斥靠命令自身语义，不靠框架）。
- 三条都跑完，结论写进 `docs/p6-gate-conflict.md`，格式：**场景 → 实测数字 → 是否需要加锁 → 加锁的代价**。
- 若场景一真的「两边都成功」，则 P6 之前必须先做：门禁级分布式锁（`pg_advisory_lock` 按 `(template, gate)` 命名空间）——估 4 小时，含冒烟。

## 5. 成本与风险

| 项 | 估计 |
| --- | --- |
| 场景一 | 2 个任务 × goal+dev ≈ $0.01 |
| 场景二 | 3 个任务，`P4-run` 只到 `waiting_children`，≈ $0.008 |
| 场景三 | 8 个任务跑 dev，≈ $0.02 |
| 总 | **< $0.05**，可反复跑 |
| 副作用 | 会在库里留下 13 条测试任务；用 `conflict-` 前缀，跑完 `DELETE FROM tasks WHERE title LIKE 'conflict-%'` 清 |

## 6. 不做的事

- 不做「跨主机互斥」（单机场景，`pg_advisory_lock` 已够）；
- 不改 `sandboxd`（先量出现状，再决定要不要队列）；
- 不测「同一门禁命令本身有 bug」（那是门禁内容问题，不是并发问题）。
