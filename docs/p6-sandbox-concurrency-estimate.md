# 沙箱并发度估算：N=2 / N=4（2026-11-18）

> 用途：给「要不要把 `app/sandboxd.py:143` 的 `with _lock:` 从并发 1 放开」一个带前提的数字。
> 本文全是**估算**，除标注「实测」的数字外都不是实测。

## 1. 实测基线（唯一可信的锚点）

| 项 | 值 | 来源 |
| --- | --- | --- |
| 8 个 `sleep 2` 容器串行 | 总墙钟 18.3 s | `tests/e2e_sandbox_queue.py`（bot 线实测） |
| 等待 p50 / p95 | 9.4 s / 16.2 s | 同上 |
| 单任务等待 | 2.6/0.3/14.0/4.9/9.4/7.1/11.7/16.2 s | 同上 |
| 锁范围 | `run → wait → remove` 整段 | 长跑 20s + 短跑 1s → 短任务等 19.6s |
| app 容器内存 | 8 并发时峰值 166.8 MiB / 512 MiB | `docs/p51-concurrency-8.md` |
| 宿主内存 | 8 GiB（4C8G 目标机） | `docs/deploy-vps.md` |

**校准**：8 个 2s 任务、c=1 时，理论 `p50 = (n−1)/2 × T = 7s`，实测 9.4s——
差的 2.4s 是容器创建/删除开销（每个约 0.3s × 8 ≈ 2.4s）。这说明模型可用，**但必须带上 `+0.3s/容器` 的固定成本**。

## 2. 排队模型

服务时长 `T`（一个 agent 容器的完整生命周期），并发度 `c`，任务数 `n`。
确定性到达、确定性服务下：

```
等待 p50 ≈ (n − 1) / (2c) × T
等待 p95 ≈ (n − 1) / c     × T        （最坏那个等 n/c 轮）
总墙钟  ≈ ceil(n / c) × T
```

这个公式在 c=1 时给出的 p50=3.5×T 与实测吻合（T=2s → 7s vs 9.4s，含 2.4s 固定成本）。

## 3. `T` 的真实值（决定一切的那个数）

`T` 不是容器启动时间，是**一个阶段的完整时长**：`containers.run` + agent 跑完（含 LLM 网络等待）+ `wait` + `remove`。

面板侧 `runs` 表里 goal/design 这类阶段的 `ms` 字段可以估：现有任务多为 **20–90 s**（goal 短、design/dev 长）。
下面按 `T = 60 s` 算（偏保守：大部分阶段没这么长）。

## 4. 估算表

### 4.1 排队时间（c = 1 / 2 / 4，T = 60 s）

| 并发任务数 n | c=1 p50 | c=1 p95 | c=2 p50 | c=2 p95 | c=4 p50 | c=4 p95 |
| --- | --- | --- | --- | --- | --- | --- |
| 4 | 1.5 min | 3 min | 45 s | 90 s | 22 s | 45 s |
| 8 | 3.5 min | 7 min | 1.75 min | 3.5 min | 52 s | 1.75 min |
| 16 | 7.5 min | 15 min | 3.75 min | 7.5 min | 1.9 min | 3.75 min |
| 32 | 15.5 min | 31 min | 7.75 min | 15.5 min | 3.9 min | 7.75 min |

（`T=60s`；c 只是把等待按比例摊薄，**总墙钟不会低于 `n×T / min(c, 可用核数)`**。）

### 4.2 内存（估算，缺一个实测值）

`app` 侧不随并发长（它是编排者，166.8 MiB 已是 8 并发峰值）。真正涨的是**同时存在的 agent 容器**：

```
峰值内存 ≈ 基座(~1.2 GiB) + c × M_agent
```

`M_agent` 我**没有实测**，只能给区间：纯 python + 少量依赖的容器空跑约 40–60 MiB；带 `numpy/pandas/scikit-learn` 且跑训练时见过 200–400 MiB。取 250 MiB 中间值：

| c | 新增内存 | 峰值估算 | 8 GiB 余量 |
| --- | --- | --- | --- |
| 1 | 0.25 GiB | ~1.45 GiB | 充裕 |
| 2 | 0.50 GiB | ~1.70 GiB | 充裕 |
| 4 | 1.00 GiB | ~2.20 GiB | 充裕 |
| 8 | 2.00 GiB | ~3.20 GiB | 仍可用，但留给 PG/Redis/LiteLLM 的余量变薄 |

结论：**内存不是瓶颈，CPU 才是**——4 核机上 `c=4` 意味着 4 个 agent 同时抢 CPU，`p50` 不会线性下降（会劣化成 `T × 1.5` 左右）。

### 4.3 CPU 的现实（4 核）

| c | 4 核上的实际效果 |
| --- | --- |
| 1 | 排队最久，但单任务最快（独占核） |
| 2 | **推荐起点**：吞吐约 2×，单任务因争抢慢约 10–20% |
| 4 | 吞吐 < 4×（CPU 饱和），单任务慢 40–60%；适合「任务多、单任务不急」 |
| 8 | 只在任务主要是等 LLM（CPU 空闲）时才有意义 |

注意 `T` 里 **LLM 等待占大头**（goal 阶段 8–20s 里大半是网络）。若某阶段 CPU 只占 20%，
`c=4` 的实际收益接近 4×——所以**先测各阶段的 CPU 占用比**，再定 c，比拍脑袋准。

## 5. 建议

1. **先做 c=2**：改动最小（`_lock` → `threading.Semaphore(2)`），排队时间减半，
   内存 +0.25 GiB，4 核上单任务变慢 10–20% 可接受；
2. **跑一周看两条线**：`queued → stage.start` 的 p95、以及 `runs.ms` 的均值是否上升超过 25%；
   超了就回 c=1；
3. **c=4 只在出现「排队 p95 > 5 min」时再评估**，且评估前先补一个「阶段 CPU 占用」采样。

## 6. 要动的代码（如果决定做 c=2）

`app/sandboxd.py:143`：

```python
_lock = threading.Lock()          # 现在
```

改为：

```python
_MAX = int(os.getenv("SANDBOX_CONCURRENCY", "1"))   # 默认仍是 1，行为不变
_lock = threading.Semaphore(_MAX)
```

`with _lock:` 的写法对 `Semaphore` 同样成立，无需改调用点。默认 1 保证：
**没显式配置时行为与今天完全一致**，这条是回滚的保险。

## 7. 不做的

- 不按 CPU 核数自动推 c（`os.cpu_count()` 在容器里看到的是宿主核数，会误导）；
- 不做「按内存压力动态降 c」——没有可靠的容器内测量点，先手动配；
- 不在这次改 `sandbox.py`/`worker.py`（编排层并发已经是 4，与沙箱层解耦）。

## 8. 端到端实测：LLM 支配的任务里，c 看不出来（2026-11-19）

上面 §1 的 18.3 → 9.6 s 是**沙箱层**数字。真正要回答的是「开 c=2 之后任务更快了吗」，
为此用 `templates/bench.yaml`（`auto_approve: true`，两阶段 goal→dev，无人工 HG）跑了批量对照。

### 8.1 为什么要一个 `auto_approve` 模板

第一次尝试用 `default` 模板跑 8 任务批量，**墙钟全被审批支配**——5 个任务在 10–53 s 内落到
`waiting_approval` 就不动了，测出来的是「我多久点一次批准」，不是沙箱吞吐。

`templates/bench.yaml` 顶层写 `auto_approve: true`，`app/worker.py` 在阶段出口遇到
`stage.approve` 指定的 HG 盒子时直接放行（写一条 `approve_auto` decision，actor=auto）。
它与 `accept_ok` 放行**刻意分开**：后者有验收脚本 exit=0 作证据，前者只有模板里的一句声明。
生产模板一个都没开这个开关。

### 8.2 两臂结果（每臂 5 个任务，同一份 hello 简报，预算 $0.02）

| | c=1 | c=2 | 变化 |
| --- | --- | --- | --- |
| done / 总数 | 5 / 5 | 5 / 5 | — |
| 整臂墙钟（首建 → 末完） | 43.8 s | 42.5 s | −3% |
| 单任务平均墙钟 | 27.9 s | 24.9 s | −11% |
| 单任务最长 | 43.5 s | 42.2 s | −3% |
| 合计花费 | $0.0127 | $0.0113 | −11% |

### 8.3 结论

- 一个「读文档 + 写 hello.py」的任务要 20–25 s，其中沙箱 `run→wait→remove` 只占 1–2 s，
  **其余全是模型调用**；把沙箱排队减半，摊到 25 s 上只剩 3–11%，落在噪声里；
- 所以 **c 的收益与「沙箱占每阶段时长」成正比**：Kaggle 那种跑几十秒训练脚本的阶段会明显受益，
  纯写作/评审阶段没有感觉；
- 花费不变（每任务仍是固定次数的 LLM 调用），内存也不会成为瓶颈（8 并发峰值 166.8 MiB / 512 MiB）。

### 8.4 现状

- 线上 `SANDBOX_CONCURRENCY=2`，被 `tests/e2e_sandbox_queue.py` 的「墙钟落带 + 占满槽位验锁范围」两条断言守着
  （c=1 与 c=2 各跑一次都 PASS）；
- `WORKER_THREADS=4`（编排层），与沙箱层解耦——调它不会线性增容器，只增「同时想用沙箱」的队头数。

### 8.5 复现

```bash
# 两臂各 5 个任务（bench 模板，无人工审批）
sed -i 's/^SANDBOX_CONCURRENCY=.*/SANDBOX_CONCURRENCY=1/' .env && docker compose up -d sandboxd
# ……建 5 个 {"template":"bench","budget_usd":0.02} 的任务，等全部 done……
sed -i 's/^SANDBOX_CONCURRENCY=.*/SANDBOX_CONCURRENCY=2/' .env && docker compose up -d sandboxd
# ……再建 5 个……
docker compose exec -T postgres psql -U wat -d wat -c \
  "select split_part(title,'-',1) arm, count(*), round(sum(spent_usd),4),
          round(extract(epoch from max(updated_at)-min(created_at)),1) wall_s
     from tasks where title like 'z%' or title like 'w%' group by 1"
```

### 8.6 两次失败留下的教训（都花钱买了）

1. **批量对照必须先关掉「需要人点」的关卡**，否则测的是人的反应时间；
2. **预算低于规划者的 `MIN_SUBTASK_USD` 会让任务停在 `waiting_approval(planner)`**——
   这类任务表现为「0 花费、几秒钟就卡住」，看起来像并发没生效，实际是预算配置问题；
3. `templates/*.yaml` 的 `prompt` **只允许 `prompts/` 下的路径**，写成 `stages/xxx.md` 会以
   `PromptError: prompt 路径越界` 直接失败（0.6 s、0 花费），从 `events.kind='error'` 才看得到。
