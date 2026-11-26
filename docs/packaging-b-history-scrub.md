# B 单 §2：历史清场（`git filter-repo`）执行记录

> 做的事：把仓库历史里的真实 IP、域名、Cloudflare 账号、QQ 号、GitHub 账号名替换成占位值，
> 使「公开仓库」不再等于「公开这些标识」。**代码逻辑没有改动**，只改文本。

## 1. 替换规则

规则文件只留在 VPS（`/root/scrub-rules.txt`，不入库），内容形如「真实值 → 占位值」：

| 类别 | 占位值 |
| --- | --- |
| VPS 公网 IP | `203.0.113.10`（TEST-NET-3 段，保证是不可路由的假地址） |
| 面板域名 | `panel.example.com` / `example.com` |
| Cloudflare 团队域名前缀 | `example-team` |
| 主人 QQ | `100000000` |
| bot QQ | `100000001` |
| 邮箱 | `owner@example.com` / `bot-owner@example.com` |
| GitHub 账号 | `example-owner` |

顺序有讲究：**先长后短**（`wat.<域名>` → 再 `<域名>`；`<号码>@qq.com` → 再裸号码），
否则先把长串打断，短规则就再也匹配不上。

## 2. 做法

```bash
# ① 备份（回滚的唯一依靠）
git bundle create /root/work-as-team-pre-filter.bundle --all     # 3.1 MB

# ② 先在克隆里试跑，验完再动真仓库
git clone --no-local /root/work-as-team /root/scrub-test
cd /root/scrub-test && git filter-repo --replace-text /root/scrub-rules.txt --force

# ③ 真仓库
cd /root/work-as-team && git filter-repo --replace-text /root/scrub-rules.txt --force
```

`git filter-repo` 的两个副作用要知道：

1. **它会删掉 `origin`**（新历史没法推到旧远端，这是故意的安全设计）——推之前要重新 `git remote add`；
2. 未跟踪文件不受影响，但**已跟踪的历史哈希全变**，所有克隆都得重来。

## 3. 验收（改完必须验，不然只是「看起来改了」）

| 检查 | 结果 |
| --- | --- |
| 提交数 | 887 → **887**（历史没丢） |
| 新 HEAD | `3d7ed41 test: 开关名单的镜像比对搬到 bot 仓，面板只守兜底名单形状` |
| 六类真实值残留 | **全部 0**（`git grep -l -E` 逐条数） |
| GitHub 上的 `main` | 与本地一致（SSH 克隆回来数的，887 条、残留 0） |
| 本地镜像仓 `D:\DSh\repos\work-as-team.git` | 同步 force-push，与 GitHub 一致 |
| 标签 | `v0.2.0` / `v0.3.0` / `persona-baseline-…` 都已重写到对应新提交 |

## 4. 过程中踩到的两件事

1. **VPS 上的 deploy key 是只读的**：`ssh -T git@github.com` 认证成功（`Hi <owner>/<repo>!`），
   但 `git push` 一律 `Please make sure you have the correct access rights`。
   所以「在 VPS 上改完直接推」这条路走不通——正确顺序是
   **VPS 上 `git bundle create` → `scp` 回 Windows → 在 Windows 上 force-push**。
2. **本地有两个远端**：`origin` 是本地裸镜像（`D:\DSh\repos\work-as-team.git`），`github` 才是 GitHub。
   只推 GitHub 会留下一个还带真实值的历史副本，所以两个都要 force-push。

## 5. 现在还没做的

- **bot 仓（`parter-bot`）没清**：它有独立的提交历史，同样带 IP/域名/QQ，要单独跑一遍；
- **§3 文档脱敏、§4 LICENSE/CHANGELOG、gitleaks 卡新增**都还没做；
- **所有旧克隆已失效**：本机 `D:\DSh\work-AS-team` 已 `reset --hard github/main` 对齐，
  其他机器/目录上的副本要重新克隆，否则一旦从那头 push，就会把旧历史再推回来。

## 6. 第二轮（2026-11-26）：逐值验收 + 真把值洗掉

第一轮的验收是 `git grep` 在**当前树**上数的——树干净不等于历史干净，实测 9 条硬名单值里有 7 条仍在 `git log --all -S` 里。两个叠加原因：

1. `git filter-repo --replace-text` 对规则文件做**字面量替换**，而第一轮规则里写了 `wat\.gatedship\.com` 这类正则转义 → 大部分规则空转；
2. 洗完之后又有提交把真值写回文档（`dce589d` 备份手册等），`205617a` 只修了 tip。

第二轮的规则改为纯字面量、长串在前，并在 `--no-local` 克隆里先验：

| 检查 | 结果 |
| --- | --- |
| 提交数 | 913 → 913（重写，无丢失；`main` 可达 910） |
| 新 HEAD | `f49f8e1` |
| 逐值 `-S`（9 条，离线对 bundle 跑） | **命中 0**（`scripts/history-value-check.sh`） |
| 双远端 | `github` 与本地裸镜像均 force-push 到 `f49f8e1`，标签一并重写 |
| 裸库 / 本机 / VPS | 三处 `reflog expire` + `gc --prune=now` |
| VPS | `reset --hard origin/main` 后 `PASS 966 / 11 模板`，`/health` 200 |

复验命令（离线、不占服务器）：

```bash
git clone <bundle> /tmp/v && cd /tmp/v && git checkout main
cp .pii-hard.local /tmp/v/ && bash scripts/history-value-check.sh /tmp/v
# → [history-check] 逐值检查 9 条，命中 0 条
```
## 7. tag 也是引用面（2026-11-26 补）

第二轮 `filter-repo` 只重写并 force-push 了 `main`，三个 tag 仍指向改写前的提交：

| tag | 旧目标 | 内容 |
| --- | --- | --- |
| `persona-baseline-2026-10-30` | `b6ce1b2` → `9447488` | 拆仓前基线 |
| `v0.2.0` | `fcedb49` → `445d465` | 单机自用可用 |
| `v0.3.0` | `8884ab4` → `05fd588` | 自动提交/换赛题/会话安全 |

后果：`main` 干净，但 `git log --all -S<值>` 仍命中——`history-value-check.sh` 报 5 条，`merge-base --is-ancestor` 全部 false，只有 `git tag --contains` 能看出归属。离线 bundle 只含 `main`，所以当时「9 条 0 命中」是范围假绿。

处置（选删除，因三者都是开发期快照、未对外发布）：

```bash
git tag -d persona-baseline-2026-10-30 v0.2.0 v0.3.0
git push origin --delete persona-baseline-2026-10-30 v0.2.0 v0.3.0
git push github --delete persona-baseline-2026-10-30 v0.2.0 v0.3.0
git reflog expire --expire=now --all && git gc --prune=now
```

VPS 与裸镜像同样清：VPS 还有 `docs`/`fix`/`incoming*`/`stash` 等陈旧本地引用（`git for-each-ref refs/heads refs/stash` 逐个 `update-ref -d`），裸镜像只剩 `main`。

复验：本机 `逐值检查 9 条，命中 0 条`、rc=0；VPS `8 条，命中 0 条`、rc=0；`pii-scan --strict` 仍干净；`git count-objects -v` → `count: 0 / size-garbage: 0`。

**教训**：清理历史时，「引用面」＝分支 + tag + stash + 远端跟踪分支；只重写 `main` 不够，验收要用 `--all` 而不是 `main`。
