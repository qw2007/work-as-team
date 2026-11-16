# P6 策划书：多 AI / 多 Agent / 盒子专业化

> 状态：策划（不开工）。三项口径已由你拍定，见 §1。
> 前置：先清 4 个已知缺陷（§6），否则多 agent 只会把不一致放大。

## 1. 已定口径（不再讨论）

| # | 问题 | 决定 | 理由 |
| --- | --- | --- | --- |
| 1 | key 粒度 | **任务 key + `box` 元数据**，不引入每盒子长期 key | 81 个盒子 = 81 把长期 key，轮换与泄露面都变大；任务 key 已在跑，加一个元数据就能按盒子归账 |
| 2 | skill 与模板的关系 | **盒子 ∩ 模板（交集）** | 盒子不能越权拿到模板没批的命令/工具；代价是配置时两处对齐，由冒烟兜住 |
| 3 | 外部 agent（codex 等）的身份 | **一个执行器选项**（`agent: codex`），不是一个盒子 | 否则 81 盒子 × N 种 agent 变成笛卡尔积 |

## 2. 目标分层

```
盒子（81 个，registry.py 唯一事实来源）
  ├── 用哪个档位   ──► config/tiers.yaml（4 档 → 可扩）
  ├── 带哪些 skill ──► config/boxes.yaml（新增，与模板取交集）
  ├── 开哪些命令   ──► 同上（与 templates/*.yaml 的 commands 取交集）
  └── 走哪个执行器 ──► llm | agent | dsh | codex（第四者待接）

模型名仍然只出现在 config/litellm.yaml；盒子只写档位名。
```

**硬约束（不许破）**：

- 模型名只在 `config/litellm.yaml`，档位映射只在 `config/tiers.yaml`；
- 盒子绑定只写**档位名**（`planning` / `pro-hard` / `judge`），不写 `gpt-…` / `claude-…`；
- 模板不能新增阶段节点（规格 §9 白名单）；盒子绑定同样不能新增阶段。

## 3. 数据模型

新增 `config/boxes.yaml`（唯一的新文件）：

```yaml
# 盒子绑定的「特质」；缺席的盒子用模板默认值
E:
  tier: code-strong          # 困难编程 → 高端档
  skills: [repo-edit, run-tests]
  commands: [pytest, ruff]
J:
  tier: judge                # 判断器：稳定优先
  skills: [schema-judge]
CB:
  tier: code-cheap
  skills: [budget-guard]
```

解析结果在运行时合成三层，**取交集/后者覆盖前者**：

```
模板阶段 (templates/*.yaml)           ─┐
盒子绑定 (config/boxes.yaml)          ─┼─► 有效 commands / checks / tools
档位映射 (config/tiers.yaml)          ─┘
```

- `tier`：盒子覆盖模板（盒子更了解自己该用什么档），但只允许 tiers.yaml 里存在的名字；
- `commands` / `skills`：**交集**（模板没批的不给）；
- 未声明的盒子：完全沿用模板，行为零变化（这是「不破坏现状」的保证）。

## 4. 计费与可观测

- `keys.issue(task)` 增加 `box` 与 `stage` 两个元数据（LiteLLM key 的 `metadata`），spend 报表按 `box` 聚合；
- 面板加一格「按盒子的花费」：`spans` 已记 `box`，只是目前没聚合视图；
- 每个盒子一个 `runs` 过滤条件，排查时不用全表扫。

## 5. 实施阶段（每阶段可独立验收）

| 阶段 | 内容 | 交付 | 验收 |
| --- | --- | --- | --- |
| P6.1 | `config/boxes.yaml` + 解析器 + 三个盒子试点（E / J / CB） | 解析器 + 冒烟断言 | 三个盒子的 tier/commands 生效；未声明盒子行为不变 |
| P6.2 | key 元数据加 `box`/`stage`，面板出「按盒子花费」 | 报表 | 同任务多盒子时花费能分开 |
| P6.3 | 交集规则落到 `tool_ctx`（模板 ∩ 盒子） | 冒烟断言「盒子不能越权」 | 给 E 配 `pytest`、模板没批 → 实际不放行 |
| P6.4 | `codex` 执行器适配器（独立容器，接口同 dsh-runner） | 适配器 + 一个真跑 | 同一任务 `agent: codex` 能完成一次 goal 阶段 |

## 6. 前置：四个已知缺陷（先做，不开工新功能）

| # | 缺陷 | 现状证据 | 修法 |
| --- | --- | --- | --- |
| 1 | **父任务收口没被调用**：`dispatch.settle()` 的诊断日志一行未打 | #3890/#3901 停在 `waiting_children`，子任务已 done；诊断版已上线（`a7f0a24`），日志空 | 在 `run_once` 的 `finally` 里打 `task.get("parent_id")`，区分「没走到」还是「传了 None」；若是后者，追 `claim_task` 之后那次 dict 复制 |
| 2 | **NUL 无实证** | `_text()` 已覆盖 gate 输出/事件/决策，但没有「输出真带 `\x00`」的用例 | 冒烟加一条：假门禁输出 `"a\x00b"`，断言 `add_gate_run` 不抛且库里存 `ab` |
| 3 | **`WORKER_THREADS` 结论缺位** | 8 并发实测 167/512 MiB、PG 18 连接 | 补一次「dsh 阶段 × 4 并发」的 CPU 采样，再给「4C8G 建议 4 线程」这类有数据的结论 |
| 4 | **失控路径未测** | 只有自然并发 | 两任务同时急停、同时命中同一门禁、沙箱容器并发上限，各一条用例 |

## 7. 风险

| 风险 | 触发条件 | 缓解 |
| --- | --- | --- |
| 配置漂移 | 盒子写 `pro-hard`、tiers 里没有 | 启动时校验，缺档直接拒绝启动（不是静默降级） |
| 越权 | 盒子 commands 比模板宽 | 交集规则 + 冒烟断言 |
| 成本失控 | 高端档绑给高频盒子 | 盒子级 `stage_cap`；`MIN_ATTEMPT_USD` 已有 |
| key 泄漏 | 任务 key 落到日志 | 现有 `revoke` 逻辑已覆盖；只加元数据，不延长寿命 |
| 多 agent 输出不一致 | codex 与 dsh 的 JSON 形状不同 | 适配器统一返回 `{ok, files, notes, cost}`，门禁只看这个契约 |

## 8. 不做什么

- 不做「每盒子一个长期 key」（口径已定）；
- 不做盒子新增阶段（破坏模板白名单）；
- 不把模型名写进 boxes.yaml；
- 不在 P6 里改调度策略（并行池/升级链已完成）。
