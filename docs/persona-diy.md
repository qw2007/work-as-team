# 换一套人格（DIY 手册）

这份文档回答一个问题：**想让她变成另一个人，改哪几个文件、按什么顺序、错了怎么退。**

先说结论：人格分三层，**只有第一层该由人改**。

| 层 | 在哪 | 谁写 | 换人格时 |
|---|---|---|---|
| 人设与规矩 | `brain/persona/{pack.json,voice.md,memory.md,appraisal.md,people.seed.json}` | 人 | **要改** |
| 她学到的案例 | `brain/memory/appraisal.learned.md` | AI 追加（一天最多 3 条） | 不带过去（删掉即回基线） |
| 与人有关的运行时 | `brain/memory/people/*.md`、`aliases.md`、`state.md`、`facts*.md` | 对话结算 | **不带过去** |

## 1. 先体检：哪些键还是出厂值

```bash
scripts/persona-pack.sh doctor
```

输出三块：键清单（值 / 来源「文件」或「出厂」/ 与出厂不同的打 `*`）、名单与案例数、**她记得的人**（好感 / 熟悉度 / 档位 / 名单名次，只读）。

为什么要这一步：`pack.json` 缺哪个键就用出厂值，**静默生效**。换人时最典型的失败是「新角色自称旧名字」——
`doctor` 专门为它单独报了警告（`pack.json 没写 identity.name`）。

## 2. 改哪几个文件

| 文件 | 决定什么 | 改了要重启吗 |
|---|---|---|
| `pack.json` | 名字/称呼（`identity`）、八个倾向（`traits`）、好感半衰期与上下限（`affinity`/`caps`）、熟悉度阈值、注入与预算（`budgets`）、主动开口（`proactive`）、群聊三个数（`group`） | 不用，每轮现读 |
| `voice.md` | 说话的样子（语气、口癖、什么时候闭嘴） | 不用 |
| `memory.md` | 怎么记事、什么该记、什么不该记 | 不用 |
| `appraisal.md` | 什么算好、什么算坏（好感裁判的锚，**AI 不许改**） | 不用 |
| `people.seed.json` | 名单：谁能跟她说话（`allowed`）、谁最要紧（`favorites[{qq,rank,note}]`） | 不用 |

`pack.json` 完整的键与出厂值见 `packages/persona/src/affinity.js` 的 `DEFAULT_PACK`；`doctor` 会逐条列出来。

## 3. 打包 / 换装

```bash
scripts/persona-pack.sh export 小满            # → _audit/persona-packs/小满-<时间>.tar.gz
scripts/persona-pack.sh import _audit/persona-packs/小满-20261111-101500.tar.gz
```

导入是**先备份再解包再体检**，体检不通过自动回滚到导入前那一份。包里只装上面五个文件；
`people/*.md`、`appraisal.learned.md`、`aliases.md` 属于运行时，**不跟人格走**（换人 = 新人从零认识，而不是继承旧的好感）。

导入后建议 `docker compose --profile bot restart brain`：`pack.json` 每轮现读，不重启也会生效，
但进程里缓存的名单与注入文本会晚一拍。

## 4. 三条边界

1. **AI 能改的和人改的分开**：她只能往 `appraisal.learned.md` 追加案例（一天 3 条、`-5..+5` 分值），
   `appraisal.md` 是锚，删掉 learned 就回基线。写 `appraisal.md` 的入口在代码里根本不存在。
2. **好感分数不是人设参数**：它由对话里的 `[[aff ±N 理由]]` 结算（单次 +3/−5、日累计 ±15、半衰期衰减）。
   手改分数等于把「她的感觉」变成设定值，`doctor` 因此**只读展示、不给写入口**。
3. **别把运行时打进包**：`memory/people/*` 一进包，导入就等于把别人对她的印象塞给新人格。

## 5. 还没做的（写清楚，免得当成能用）

- **界面化的显示与修改**（她记得的人、各项数值的点选编辑）留给 bot 独立页面（`docs/bot-backlog.md` 第 15 条 C 步）。
  现在的入口只有命令 `scripts/persona-pack.sh doctor` 与手改文件。
- 语言/多语言人格包：没有做，`voice.md` 里写哪种语言就用哪种。
- `npm i ./packages/persona` 的加载路（相对软链）尚未实测，见 `docs/persona-boundary.md` 第 7 节。
