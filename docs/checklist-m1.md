# M1 清单：Cloudflare Tunnel + Access（可逐条勾选）

> **2026-10-25 已按本清单在真机上走完一遍**：域名 example.com，团队域 example-team.cloudflareaccess.com，站点 panel.example.com；实际执行时 B1 走的是 apt 仓库（GitHub 直链在这台机器上超时），D 步策略里同时放了两个邮箱（登录身份是 CF 账号邮箱 owner@example.com，不是 outlook 那个）。勾选状态反映真实执行结果。

目标：让 `http://app:8010` 只能通过 `https://panel.example.com` 访问，而进入这个域名必须
先过 Cloudflare Access 登录；应用只认 Access 边缘签过名的邮箱，并把它写进 `decisions` 账本的
`actor` 列。

> 为什么值得先做这一步：8010 一旦暴露到公网，`/api/kill`、`/api/task/{id}/approve` 都是
> **不需要登录、点了就真生效**的接口。Tunnel + Access 是这几类接口唯一的门。

术语对齐：

| 名字 | 从哪拿 | 填进哪里 |
| --- | --- | --- |
| Tunnel token | `cloudflared tunnel token wat` 或控制台 Networks → Tunnels | `.env` 的 `CF_TUNNEL_TOKEN`（只在用 compose profile 时需要） |
| Team domain | Zero Trust 控制台左上角，形如 `xxx.cloudflareaccess.com` | `.env` 的 `CF_ACCESS_TEAM_DOMAIN` |
| Application Audience (AUD) | Zero Trust → Access → Applications → 你的应用 → Overview 底部 | `.env` 的 `CF_ACCESS_AUD` |

---

## A. 前置条件（缺任何一条都别往下走）

- [x] 有一个 Cloudflare 账号，且**域名已经托管到 CF**（DNS 记录页能看到橙色云朵；NS 没有指到
      CF 的话，下面的 `route dns` 会报 `zone not found`）。
- [x] 云主机已按 `docs/deploy-vps.md` 第 1–4 节起好栈：`docker compose ps` 四个容器 `healthy`，
      冒烟 `PASS 560 checks`。
- [x] 从本机能 ssh 进去：`ssh -i <私钥> root@<公网IP> 'docker ps --format "{{.Names}}"'` 有输出。
- [x] 确认 `8010` **没有**对公网开放（安全组里入方向只放 22/80/443 中的 22 与 SSH 需要的那条，
      不要放 8010）：在另一台机器 `curl -m 3 http://<公网IP>:8010/health` 应当**超时**或被拒。
      > 这一步勾掉之后，即使后面全做错，至少没有「公网直连」这条路。

## B. 在云主机上装 cloudflared（两种装法，选一种）

### B1. 宿主二进制 + systemd（推荐，更新简单）

- [x] 下载并赋权（实际用 apt 仓库装：`mkdir -p /usr/share/keyrings && curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg && echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" > /etc/apt/sources.list.d/cloudflared.list && apt-get update && apt-get install -y cloudflared`；GitHub 直链在这台机器上超时）：

```bash
curl -fL -o /usr/local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x /usr/local/bin/cloudflared
cloudflared --version        # 预期：cloudflared version 2026.x.x (built ...)
```

- [x] 注册为 systemd 服务（token 从第 C 步拿）：

```bash
cloudflared service install <TUNNEL_TOKEN>
systemctl enable --now cloudflared
systemctl status cloudflared --no-pager | tail -5   # 预期：active (running)
```

### B2. 用 compose 里的 profile

- [ ]（未采用 B2，走的是 B1）`.env` 填 `CF_TUNNEL_TOKEN=<token>`，然后：

```bash
docker compose --profile tunnel up -d cloudflared
docker compose logs --tail 20 cloudflared | grep -i "connector\|registered" 
# 预期：能看到 "Registered tunnel connection" 四条（或至少一条）
```

> 两种装法二选一即可。B2 用的是 host 网络——因为 app 只绑 `127.0.0.1`，桥接网络里的容器打不到宿主回环。

## C. 建 Tunnel，绑域名

- [x] 在本机（有浏览器的机器）授权一次，凭据会落在 `~/.cloudflared/`：

```bash
cloudflared tunnel login        # 浏览器里选要授权的域名
```

- [x] 建 tunnel，**记下 UUID**：

```bash
cloudflared tunnel create wat
# 预期：Created tunnel wat with id <UUID>
```

- [x] 给 tunnel 起一个指向本服务的 DNS 记录（把 `<你的域名>` 换成真实的）：

```bash
cloudflared tunnel route dns wat panel.example.com
# 预期：Added CNAME panel.example.com which will route to this tunnel
```

- [x] 取 token（B1 安装服务或 `.env` 的 `CF_TUNNEL_TOKEN` 都要它）：

```bash
cloudflared tunnel token wat
# 预期：一长串 eyJ...，不要贴进聊天记录
```

- [x] 配置 ingress：在 `~/.cloudflared/config.yml`（或控制台的 Tunnel → Public Hostname）

```yaml
tunnel: <UUID>
credentials-file: /root/.cloudflared/<UUID>.json
ingress:
  - hostname: panel.example.com
    service: http://127.0.0.1:8010
  - service: http_status:404
```

> 用控制台配 Public Hostname 的，可以把上面的 `ingress` 完全跳过：控制台里配一次同样生效，
> 而且改完不用重启进程。**两种方式别混着用**，否则一半走本地文件一半走控制台，排查会很难。

- [x] tunnel 起来的判定（B1）：

```bash
journalctl -u cloudflared -n 30 --no-pager | grep -i "registered\|error"
# 预期：至少一条 "Registered tunnel connection"
```

## D. 配 Access 应用（这一层才是「登录」）

- [x] Zero Trust → **Access → Applications → Add an application → Self-hosted**：
  - Application name：`wat`
  - Application domain：`panel.example.com`（如果要覆盖整个域，用 `*.` 也行，但这里建议只绑定这台）
- [x] 在 **Policies** 里加一条，动作 `Allow`：
  - Include → `Emails` → 你的邮箱（例如 `Wang.qian__@outlook.com`）——**只放这一个，别放 Everyone**。
- [x] 保存后，在应用 **Overview** 页底部复制 **Application Audience (AUD)**：

```
xxxxx-xxxxxxxx-xxxx-xxxx-xxxxxxxxxxxx
```

- [x] Zero Trust 控制台左上角记下 **Team domain**（形如 `example-team.cloudflareaccess.com`）。

> 这一步完成后，`https://panel.example.com` 在**没登录的浏览器**里应当先跳到
> `<team>.cloudflareaccess.com/cdn-cgi/access/login/...`，这是 Access 在起作用，
> 与应用无关——这一步就能单独验收。

## E. 应用侧接线

- [x] 云主机上编辑 `.env`（**只在云主机上**，别把值提交进仓库）：

```bash
CF_ACCESS_TEAM_DOMAIN=example-team.cloudflareaccess.com
CF_ACCESS_AUD=<D 步复制的 AUD>
CF_TUNNEL_TOKEN=<C 步的 token>        # 仅 B2 装法需要
WEB_USER=wang.qian
WEB_ACTOR=wang.qian
SECRET_KEY=<python -c "import secrets;print(secrets.token_urlsafe(32))" 的输出>
```

- [x] 重建 app 让新环境变量生效（环境变量只在容器创建时读一次）：

```bash
docker compose up -d --force-recreate app
docker compose exec -T app python -c "import os;print(bool(os.getenv('CF_ACCESS_AUD')), bool(os.getenv('SECRET_KEY')))"
# 预期：True True
```

- [x] 确认 8010 仍然只绑回环（compose 里已是 `127.0.0.1:${APP_PORT}:8010`）：

```bash
ss -ltnp | grep 8010     # 预期：只有 127.0.0.1:8010
```

## F. 验收（按顺序打勾，每条都给预期）

- [x] **F1 未登录**：在**没登录的隐私窗口**打开 `https://panel.example.com/` →
      应当先看到 Cloudflare Access 的登录页（OTP 邮箱验证码）。
- [x] **F2 登录后**：收验证码登录 → 回到面板首页，页头出现「已同步 N 轮 · 监控已扫 M 轮」。
- [x] **F3 身份进账本**：随便批一个在等审批的任务（或 `/approve` 从页面点一次），然后：

```bash
docker compose exec -T postgres psql -U wat -d wat -c \
  "select id, kind, actor, reason from decisions order by id desc limit 3;"
# 预期：最新一行的 actor 是你的 Access 邮箱（或 ACCESS_ACTOR/WEB_ACTOR 配的短名），
#       不是空串、不是你在页面输入框里随手写的东西。
```

- [x] **F4 边缘拒绝伪造**：从**公网另一台机器**直接打源站 IP 的 8010（不要经域名）：

```bash
curl -m 5 -i http://<公网IP>:8010/health
# 预期：超时或无响应（安全组本来就没放 8010，这一条是确认「没放」）。
```

- [x] **F5 只认签名头**（桌面本机验证，不需要公网）：

```bash
# 伪造 Access 头去请求，源站在配了 AUD 时必须拒（JWT 签名对不上）
docker compose exec -T app python - <<'PY'
import urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8010/api/tasks",
    headers={"Cf-Access-Authenticated-User-Email": "attacker@example.com",
             "Cf-Access-Jwt-Assertion": "not-a-jwt"},
)
try:
    print(urllib.request.urlopen(req, timeout=5).status)
except Exception as exc:
    print("rejected:", exc)
PY
# 预期：rejected: HTTP Error 401/* —— 伪造头不是身份。
```

- [ ] **F6 Access 日志里能看到这次访问**（留给用户在控制台自己点）：Zero Trust → Logs → Access，最近一条是你 F1/F2 的访问。

## G. 收尾

- [x] 把 `CF_ACCESS_AUD`、`CF_ACCESS_TEAM_DOMAIN`、`CF_TUNNEL_TOKEN` 记在**本机**的密码管理器里，
      仓库里只留 `.env.example` 的空占位。
- [x] 安全组再核一遍：入方向只留 22（或你的 SSH 端口）；80/443 **不需要**开——Tunnel 是出站连接，
      不经源站入站端口。
- [ ] 关掉 Cloudflare 里的「Always Use HTTPS」之外的实验性功能前先测一次页面，尤其是
      Rocket Loader / 缓存 —— 面板每 5 秒轮询 `/api/*`，被 CDN 缓存会把状态冻住。
- [ ] （可选）在 Access 策略里加一条 `Session duration`，默认 24 小时即可；单账号不需要更长。

## 失败速查

| 症状 | 大概率原因 | 处理 |
| --- | --- | --- |
| `route dns` 报 `zone not found` | 域名 NS 不在 CF | 先改域名 NS，等解析生效 |
| 域名 502/1033 | tunnel 没连上，或 ingress 指错端口 | `journalctl -u cloudflared` 看 `Registered tunnel connection`；确认 `service: http://127.0.0.1:8010` |
| 打开域名直接看到面板、没有 Access 登录页 | 应用没建或域名没绑到应用上 | 看 Access → Applications 的 domain 是否与访问的 hostname 完全一致 |
| 有 Access 登录页，但登录后回到 `/login` 且一直要口令 | 应用也开了自己的登录门，属于正常 | 输入 `.env` 里 `WEB_PASSWORD` 的口令；或把 `WEB_PASSWORD_HASH` 换掉 |
| 登录后所有接口 401、页面空白 | `CF_ACCESS_AUD` 填了但 JWT 验不过（AUD/team 不对、JWKS 拉不到） | `docker compose logs app | grep "Access JWT"`；JWKS 是 `https://<team>/cdn-cgi/access/certs`，云主机要能出网 |
| 面板状态不刷新 | CDN 缓存了 `/api/*` | Cloudflare 规则里对 `/api/*` 关缓存 |
