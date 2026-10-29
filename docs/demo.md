# 演示路径（3 分钟，作品集用）

这份文档只服务一件事：**让别人在 3 分钟内看懂这套系统在解决什么问题**。
不是功能清单——功能清单谁都会写；要讲的是「为什么这些约束必须存在」。

## 0. 开演前 30 秒

```powershell
docker compose ps                       # 四个容器 healthy
curl http://127.0.0.1:8010/health       # {"status":"ok","degraded":[]}
```

演示时**不要** build / recreate，任何跟演示无关的等待都会吃掉注意力。

## 1. 一条命令跑一单（约 1–2 分钟，$0.02–0.05）

```bash
scripts/demo.sh            # default 模板：写一个 hello.py
scripts/demo.sh kaggle     # kaggle 模板：要真数据，见第 4 节
```

脚本会：建任务 → 每 3 秒打印「状态 / 阶段 / 已花」→ 走完打印结果和该看的四个页面。
它自己不动栈、不改代码——演示要可重复。

## 2. 按这个顺序讲（每页一句话，别念功能）

| 页面 | 一句话 |
| --- | --- |
| `/` 总览 | 「建任务只写一行 `queued`，入队那一刻就把第一阶段的档位和预算写死——之后改模板，这一单按入队的样子跑完。」 |
| `/task/<id>` 这一单 | 「同一个页面能回答三个问题：它现在在哪个阶段、每一步花了多少钱、每个门禁是谁判的。」 |
| 其中「时间线」 | 「一次调用看起来很快，但它前面有门禁、后面有评审；把这些排成一条时间线，才知道 0.79 是哪一步换来的。」 |
| `/deliverables` 交付物 | 「机器成本旁边这一列是**人工成本**——不填就显示『缺』，不显示 0。不给人做对照，省钱就没有意义。」 |
| `/monitor` 监控 | 「八个探测器不是八个服务，是同一张事件表的八个视图；面板上每一格都必须能指回一行证据。」 |
| `/kill` 急停 | 「旗子插进去，worker 在每次调用前都看它一眼；排队和等审批的立刻停，跑着的在下一个检查点收尾。」 |

## 3. 三句话（真正想让人记住的）

1. **约束比能力重要**：同一套流程能跑 hello 也能跑 Kaggle，靠的是「阶段、门禁、决策全部是数据」，
   不是靠一个更长的 prompt。
2. **口径不藏在提示词里**：换赛题只改 `config/competitions.yaml`（id 列、标签、指标、CV 切法、验收线），
   代码里没有比赛名。
3. **钱和事一样有账本**：虚拟 Key 带 `max_budget`，日预算闸门到线就不再派发，提交配额平台上限与我们的策略分开记。

## 4. 想演示 Kaggle 那条线

```bash
# 数据（一次性，约 3 MB）
mkdir -p .stage/kaggle-titanic && cd .stage/kaggle-titanic
curl -sSLo titanic.zip -H "Authorization: Bearer $(cat ~/.kaggle/access_token)" \
  "https://www.kaggle.com/api/v1/competitions/data/download/titanic"
unzip -o -q titanic.zip && ls

# 跑（会花钱：一次完整六阶段约 $0.04–0.08）
scripts/demo.sh kaggle
```

数据要放进那一单的工作区（`workspaces/task-<id>/data/`）——容器看不到 `/root/*`，这坑踩过。

## 5. 演示完

```bash
docker compose down -v      # 云主机上还要在控制台停/释放实例，见 docs/deploy-vps.md §7
```

> 这条路径验过的方式：`scripts/demo.sh` 在本机与 VPS 都用 `default` 模板跑过一单，
> 从 `queued` 到 `done` 的状态与花费打印正确；`kaggle` 分支复用 D19/D24 的真实提交路径（`ref` 与 LB 见 handoff 第六节）。
