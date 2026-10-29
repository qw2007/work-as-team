# 安全基线：MFA、会话时长、密钥轮换、审计

这份文档只写「怎么做、怎么验、做坏了怎么回」。原则一条：**每次轮换都先能验证，
再关旧值**——先关旧的再换新的，中间那段时间系统是坏的，而坏的时间正好覆盖你验证的时间。

## 1. Cloudflare Access：MFA 与 8 小时会话（一次性，控制台）

1. Zero Trust → Settings → **Authentication**：至少留一个可用的登录方式。
2. Access → Applications → `wat` → **Authentication → MFA**：打开 `One-time PIN` 或
   `Authenticator application`（族里已经配了邮箱验证的话，前者最省事）。
3. 同一页面 **Session Duration** 改成 **8 hours**（现在是 24 小时）。
4. Applications → `wat` → Policies → `for gatedship`：`Include → Emails` 只留你自己的邮箱。

**2026-10-26 实际状态（按控制台截图核对）**：Cloudflare 账号 2FA 已开（My Profile →
Authentication → Mobile App Authentication: A TOTP method has been added）；Access settings 里
`Authenticator application` 已允许；`Apply global MFA settings by default` 之前未勾；
`wat` 的 Session Duration 已从 24h 改为 **6h**（控制台没有 8h 选项）。

验收：无痕窗口打开 `https://panel.example.com` → 要求 MFA；登录后
`curl -I https://panel.example.com` 在未登录上下文返回 302（到
`*.cloudflareaccess.com`），而不是 200。

**2026-10-26 验收通过（用户实测）**：`Authenticator application` = On、`Authentication duration` = 8h、
`Apply global MFA settings by default` = 勾选；`wat` 的无痕登录会先要 TOTP 再进面板。

**一个坑（记下来省得再走一遍）**：Cloudflare 把「MFA 设备登记」入口放在 App Launcher 上，
而 App Launcher 需要至少一条策略才可用——没有策略时打开新应用会直接跳到
「Please contact your administrator to enable the Access App Launcher」。修法是：
Access settings → `Manage your App Launcher` → Manage → `Create new policy`（Allow → Include → Emails →
你自己的邮箱）→ Save → 回上一页底部再 Save，然后去 `example-team.cloudflareaccess.com`
右上头像 → Account 登记验证器。登录身份与 `owner@example.com` 不一致时，把两个邮箱都加进策略。

> 关掉 MFA 或改回 24 小时只需把同一页的两个开关调回去——这一节不碰任何密钥。

## 2. 应用侧短名：`ACCESS_ACTOR_MAP`

`decisions.actor` 记的是 Access 认的邮箱。想在账本里看到 `wang.qian` 而不是
`owner@example.com`，在 VPS `.env` 加一行（注意是「邮箱=短名」，逗号或分号分隔）：

```bash
ACCESS_ACTOR_MAP=owner@example.com=wang.qian
```

然后 `docker compose up -d app`（不用重建镜像）。**它只改显示名，不改身份**：
登录仍然是 Access 校验的邮箱，映射配错不会多出一个人，只会让账本上的名字难看。
验收：随便点一次审批/急停，`select actor from decisions order by id desc limit 1;`
应显示 `wang.qian`。

## 3. 密钥轮换（每一项都给了「怎么验证」）

轮换顺序固定为：**先生成新值 → 写到机器上 → 验证新值可用 → 再删旧值**。
每一步都在 VPS 的 `/root/work-as-team` 下执行。

> **已演练（2026-10-28，VPS）**：`openssl rand -base64 18` 生成新值 → 替换 `.env` 的 `WEB_PASSWORD` → `docker compose up -d --force-recreate app`（8 秒）→ 实测：新口令 `POST /login` 返回 **200** 且下发会话 cookie、错误口令 **401**、`/health` **200**。教训：改这个值不需要重建镜像，但**必须 recreate 容器**，`restart` 不重读 `.env`。
### 3.1 `WEB_PASSWORD`（面板第二因素）

```bash
# 新口令（不要用历史口令）
NEW=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
sed -i "s|^WEB_PASSWORD=.*|WEB_PASSWORD=$NEW|" .env
docker compose up -d --force-recreate app
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://panel.example.com/login \
  -d "password=$NEW&next=/"   # 期望 303/302；旧口令应 401
```

副作用：**所有现有会话失效**（会话签名里没有口令，但口令变了意味着你知道旧口令的人
已经不该再用）。手机 bot 不受影响。

### 3.2 `SECRET_KEY`（会话签名）

```bash
NEW=$(openssl rand -hex 32)
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$NEW|" .env
docker compose up -d --force-recreate app
```

验收：登录一次，浏览器拿到新 cookie；旧 cookie 立即 401。副作用同上：所有人重登。

### 3.3 `BOT_TOKEN` / `NAPCAT_TOKEN`（QQ 通道）

这两个必须**同时换**，否则 NapCat 与 app 互相不认：

```bash
NB=$(openssl rand -hex 32)
sed -i "s|^BOT_TOKEN=.*|BOT_TOKEN=$NB|" .env
sed -i "s|^NAPCAT_TOKEN=.*|NAPCAT_TOKEN=$NB|" .env
sed -i "s|$OLD_NAPCAT|$NB|" napcat/config/onebot11_*.json 2>/dev/null || true
docker compose up -d --force-recreate app napcat
```

验收：QQ 里给 bot 发 `/status`，应回一段状态；app 日志里 `bot` 相关请求 200。
轮换后旧的 `X-Signature` 全部失效——这是特性不是故障。

> **已演练（2026-10-29，VPS）**：实际动的是 VPS 上的 `BOT_TOKEN`（`NAPCAT_TOKEN` 没动）。
> 三步：改 `.env` → 用 `docker cp` 把容器内 `/app/napcat/config/onebot11_<uin>.json` 的
> `httpClients[].token` 一起换掉（这个值必须等于 `BOT_TOKEN`）→
> `docker compose up -d --force-recreate app brain` + `docker compose restart napcat`。
> 实测：新 token 签名的上报 `POST /api/bot/onebot` 回 **200 `{"ok":true,"handled":true}`**，
> 错误 token 回 **401 `{"detail":"bot token 不对"}`**。
> **代价**：`restart napcat` 会掉 QQ 登录态（日志 `快速登录错误：登录态已失效`），
> 必须重新扫码——所以这一把要在你在场时换。

### 3.4 `LITELLM_MASTER_KEY`

只有 litellm 与 app 两边同时改才通：

```bash
NEW=sk-$(openssl rand -hex 20)
sed -i "s|^LITELLM_MASTER_KEY=.*|LITELLM_MASTER_KEY=$NEW|" .env
docker compose up -d --force-recreate litellm app
curl -s -H "authorization: Bearer $NEW" http://127.0.0.1:4000/key/info | head -c 120
```

验收：`/health` 的 `scanner.gateway.ok` 为 true（面板 MON2 正常）。

> **已演练（2026-10-29，VPS）**：`sed` 换 `.env` → `docker compose up -d --force-recreate litellm app brain`。
> 实测：新 key 调 `GET http://127.0.0.1:4000/team/list` 回 **200**（能看到团队 `work-as-team`），
> 错误 key 回 **401 `Invalid proxy server token passed`**；`/health` 回 **200 `degraded: []`**。
> 注意两点：①`/team/list` 比 `/key/info` 更适合当探针（后者要带具体的 `key=`）；
> ②app 侧用这把 key 给任务配钥匙，所以 app 也必须一起 recreate，只改 litellm 会 401。

### 3.5 `KAGGLE_API_TOKEN`

`www.kaggle.com/settings/api` → 重新生成，替换 `.env` 的 `KAGGLE_API_TOKEN`，
`docker compose up -d --force-recreate app`，然后：

```bash
docker compose exec -T app kaggle competitions list -s titanic | head -2
```

## 4. 审计：现在能查什么

```sql
-- 谁在什么时候做了什么决定（审批/急停/提交/重跑）
select ts, kind, actor, task_id, status, reason from decisions order by id desc limit 20;
-- 失败访问（401/403）看 app 日志（容器内已经按行带 path 与 user-agent）
docker compose logs --tail 200 app | grep -E ' 401 | 403 '
```

## 5. 轮换记录

`docs/security-rotation.md` 这些步骤不需要额外表格：轮换完在 `decisions` 里留一行
（`kind=note`，`reason` 写换了什么、为什么），下次谁接手都能查到「上一次换是什么时候」。
