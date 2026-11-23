# 交接：bot 仓历史清场（B 单 §2，bot 侧自己做）

> 面板仓已完成同样的清场（记录见 `docs/packaging-b-history-scrub.md`：887 条提交保留、六类真实值残留归零）。
> 这份是给 bot 仓的操作单，**替换规则由你们自己填真实值**——本文全部用占位值，别在这里写任何真实标识。

## 0. 先决条件（缺一条就别开始）

1. **那几分钟内没人提交**：历史重写期间任何 commit + push 都会冲突，且旧历史会被推回来；
2. **两个远端都能 force-push**：注意 VPS 上的 deploy key 实测是**只读**的（`ssh -T` 认证成功、`push` 报
   `Please make sure you have the correct access rights`）——所以要在**能 push 的机器**上做（Windows 工作副本）；
3. **先备份**，`filter-repo` 不可逆。

## 1. 备份

```bash
git bundle create ~/bot-pre-filter.bundle --all
```

验证备份能读：`git bundle verify ~/bot-pre-filter.bundle`。这个 bundle 留在本机，**不要**提交、不要上传。

## 2. 写替换规则（不入库）

存到仓库**外面**，例如 `~/bot-scrub-rules.txt`，一行一条 `真实值==>占位值`：

```
<你的VPS公网IP>==>203.0.113.10
<面板域名>==>panel.example.com
<面板主域名>==>example.com
<Cloudflare团队前缀>==>example-team
<botQQ>@qq.com==>bot-owner@example.com
<主人QQ>@qq.com==>owner@example.com
<botQQ>==>100000001
<主人QQ>==>100000000
<GitHub账号名>==>example-owner
<napcat 账号>==>100000001
<bot 白名单里的号码>=…（逐个换成 10000000x）
```

三条硬规矩：

1. **先长后短**：`<域名>` 系要先写完整域名，再写裸域名；`<号码>@qq.com` 要写在裸号码之前。
   顺序反了会把长串打断，后面的短规则就再也匹配不上。
2. **只写你确认出现过的东西**：先把候选都数一遍（见下），一次数完再写规则，别边跑边加。
3. **`--replace-text` 是字面量替换**（`==>` 左侧按字面、不通配）；要正则就写 `regex:` 前缀。

数一遍候选值出现的位置（不改文件，只列清单）：

```bash
for p in '<IP>' '<域名>' '<团队前缀>' '<QQ>' '<账号名>'; do
  printf '%-24s %s\n' "$p" "$(git grep -I -l -F "$p" HEAD | wc -l)"
done
# 想看历史里所有出现过的位置（慢）：
git log --all -S '<IP>' --oneline | head
```

## 3. 先试跑，再动真仓库

```bash
git clone --no-local <本仓路径> /tmp/bot-scrub-test
cd /tmp/bot-scrub-test
git filter-repo --replace-text ~/bot-scrub-rules.txt --force
git rev-list --count HEAD          # 必须与清洗前一致
git bundle verify ~/bot-pre-filter.bundle >/dev/null && echo backup-ok
```

试跑仓库里再验一遍残留（应为 0）：

```bash
for p in '<IP>' '<域名>' '<团队前缀>' '<QQ>' '<账号名>'; do
  printf '%-24s %s\n' "$p" "$(git grep -I -l -F "$p" HEAD | wc -l)"
done
```

**全 0 才继续**。任何一个非 0，说明规则漏了（常见：大小写、`http://` 前缀把匹配切断、号码带空格）。

## 4. 动真仓库 + 推两个远端

```bash
cd <你的 bot 仓>
git filter-repo --replace-text ~/bot-scrub-rules.txt --force

# filter-repo 会删掉 origin（故意的安全设计），要手动加回来
git remote add mirror <本地裸镜像路径>      # 例如 D:\DSh\repos\work-as-team-bot.git
git remote add origin git@github.com:<owner>/parter-bot.git

git push --force mirror main
git push --force origin main
git push --force --tags mirror
git push --force --tags origin
```

**两个远端都要推**：只推 GitHub 会留下一个还带真实值的历史副本（我们面板仓就差点漏掉本地镜像）。

## 5. 验收（用全新克隆，别用改过的那个仓库自证）

```bash
git clone -q git@github.com:<owner>/parter-bot.git /tmp/bot-verify && cd /tmp/bot-verify
git rev-list --count HEAD                  # 与清洗前一致
for p in '<IP>' '<域名>' '<团队前缀>' '<QQ>' '<账号名>'; do
  printf '%-24s %s\n' "$p" "$(git grep -I -l -F "$p" HEAD | wc -l)"
done
git log --oneline -1
```

四条全过才算完：提交数一致、五类残留 0、HEAD 是预期的新提交、远端 `main` 与本地一致。

## 6. 清完之后（容易忘的两件）

1. **所有旧克隆都失效**：包括 VPS 上的 `/root/parter-bot`。处理方式是重新 `clone`，或
   ```bash
   cd /root/parter-bot && git fetch --force --prune origin && git reset --hard origin/main
   ```
   否则一旦从那头 push，旧历史就被推回来了。
2. **`/root/parter-bot/.env` 是指向面板 `.env` 的软链**（`-> /root/work-as-team/.env`）：
   如果重克隆时目录被删，软链要重建：
   ```bash
   cd /root/parter-bot && ln -sfn /root/work-as-team/.env .env
   ```
   顺带提醒：**重建容器时不要带 `napcat`**——它一重建就掉登录态，3000 不再监听，
   面板 `/health` 会如实报 `napcat: Connection refused`：
   ```bash
   docker compose --env-file /root/work-as-team/.env -f docker-compose.bot.yml up -d --force-recreate bot gsv
   ```

## 7. 验收模板（可直接贴给面板侧）

```
bot 仓历史清场完成：
- 提交数 清洗前 X → 清洗后 X（一致）
- 残留：<IP> 0 / <域名> 0 / <团队前缀> 0 / <QQ> 0 / <账号名> 0
- 新 HEAD：<hash> <subject>
- 远端：mirror + origin 均已 force-push main 与 tags
- VPS /root/parter-bot 已 reset --hard origin/main，容器未重建 napcat
```
