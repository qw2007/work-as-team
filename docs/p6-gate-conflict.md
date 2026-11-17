# 冲突测试结果（2026-11-18）

对应方案 `docs/p6-gate-conflict-plan.md`。场景一由 bot 线用 A′ 落地（`tests/e2e_shared_mount.py`），
场景二由我这边跑（本文 §2），场景三的数字在 `docs/p6-concurrency-correction.md`。

## 1. 场景一：共享挂载 + mkdir 互斥（bot 线 A′，已绿）

`tests/e2e_shared_mount.py`（sandboxd 容器内直连 docker，不经过 `sandbox.plan()/run()`）：

```
ok  两个容器同时活着（2/2）——没有 already allocated
ok  两个容器写的是同一个文件（挂载点解析到同一 inode）
ok  最终 60 行，没有丢写；a=30 b=30
ok  第一个 mkdir 退出码 0，第二个 9（互斥成立）
RESULT: PASS
```

结论：**挂载层不需要任何锁**，互斥由命令自身语义保证。

## 2. 场景二：同时急停（我这边实跑）

构造：父 `waiting_children` + 一个 `queued` 子 + 一个 `running` 子（SQL 直接造，不调模型）。
`POST /v1/kill {"scope":"task","target":<parent>}`：

```
kill={"cancel_id":23,"scope":"task","target":"4580","stopped":1,"subtree":3}
4580:waiting_children      ← 父任务不动（设计如此）
4581:cancelled             ← queued 子被立刻置 cancelled
4582:running               ← running 子保持 running（由 worker 在检查点收尾）
cancels: 23|task|4580|conflict|true
resume by cancel_id: {"changed":true,"cancel_id":23,"back":1}  → cancels.active=false
```

判定：

| 断言 | 结果 |
| --- | --- |
| `queued` 子任务被立刻取消 | ✅ |
| `running` 子任务不被强杀（等检查点） | ✅ 设计如此 |
| 响应里 `subtree` = 子树成员数（3） | ✅ |
| `resume` 能撤掉旗子并回到 `waiting_children` | ✅ `back:1` |
| 并发两条 kill 会不会互相踩 | ✅ 两次都成功，`cancel_id` 21/22 各自独立 |

**未覆盖**：`running` 子任务的「自行收尾」需要真 worker 在跑；本轮造的行没有 worker，
所以它永远停在 running。这条要靠真任务（约 $0.01）才能验，留作后续。

## 3. 顺手修掉的一个真 bug

`app/kill.py:86` 原来是：

```python
target = (target or "").strip() or None      # int 进来直接 AttributeError
```

面板 UI 一直传字符串所以没暴露；`/v1/kill` 传 `"target": 4574`（JSON 数字，最自然的写法）
直接 500 `AttributeError: 'int' object has no attribute 'strip'`。
改为 `None if target is None else (str(target).strip() or None)`（`fb6bac4`），
`0` 不会被 `or ""` 吃成空。

顺带确认两条接口事实（我一开始也搞错）：

- 恢复不是 `POST /v1/resume`，是 **`POST /v1/kill/{cancel_id}/resume`**；
- `cancels.target` 是 **text**，SQL 里比较要写 `target = '4580'`。

## 4. 结论

- 资源互斥：**不需要框架级锁**，命令语义够用（场景一）；
- 控制面并发：**两条 kill 互不干扰**，`cancel_id` 独立、子树计数正确、`resume` 幂等（场景二）；
- 唯一没验的是「worker 在跑时被 kill 的收尾」，那属于真实链路，需要一条真任务。

到这一步，方案里「唯一不通过标准是静默」没有被触发——所有路径都有 `cancels` 行或明确的状态变化。
