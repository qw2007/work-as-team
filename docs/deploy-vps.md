# 在一台 4 vCPU / 8 GiB 的云主机上跑起来（首次实测用）

这份是给「租一小时机器、照抄命令、拿到结论」写的。它不假设你熟悉这台机器以外的东西：
每一步都给了预期输出，输出不对就停在那一步，别往下走。

## 0. 租什么

| 项 | 值 | 为什么 |
| --- | --- | --- |
| 规格 | 4 vCPU / **8 GiB** | 本机 `.wslconfig` 模拟的就是 4C8G，冒烟与沙箱矩阵已在 7.76 GiB 下全绿；4C4G 没验过，别省这 4 GiB |
| 系统 | Ubuntu 22.04 LTS x86_64 | 阿里云镜像市场里「Ubuntu 22.04 + 预装 Docker」最省事；24.04 命令相同 |
| 系统盘 | 40 GiB 高效云盘 | 镜像约 2 GB，任务产物与日志再占几 GB |
| 计费 | 按量付费（后付费） | 实测几小时，不订年付 |
| 带宽 | 按使用流量，峰值 10 Mbps | 面板只在本机浏览器/SSH 隧道里用，不需要公网带宽 |
| 安全组 | **只开 22**，8010/4000 不开 | 面板与网关都走 SSH 隧道，别把没鉴权的页面挂公网 |

注意 `docker-compose.yml` 里 app 的端口是 `${APP_PORT:-8010}:8010`——它绑在**所有网卡**上，公网能否
访问完全取决于安全组。只开 22 就是在用安全组当边界；想再加一道保险，就在 `config/` 外的本机环境里
设 `APP_PORT=127.0.0.1:8010`。

按阿里云经济型 e（`ecs.e-c1m2.xlarge`，4C8G，¥0.479/时）算，跑 5 小时约 ¥2.4 + 流量。
租完先设一个「余额提醒」，再设「到期自动释放 = 否」，免得睡着时它在扣钱。

**三个反事实，避免重复别人踩过的坑**：

- 别租 2 vCPU：LitellM + Postgres + Redis + app + 任务容器同机，2 核下 `docker compose build` 就会
  把 CPU 打满，冷启动测出来的慢不代表目标机慢。
- 别开 8010 到公网：这个面板没有登录，`/api/config` 能看到脱敏 Key、`/api/kill` 能停任务。
- 别把 `.env` / `providers.env` 留在仓库里：它们只在这台机器上 `docker compose` 时挂进去。

## 1. 上机前

本机准备：

1. 确认公钥已加到云主机的 `~/.ssh/authorized_keys`（控制台的「密钥对」最省事）。
2. `ssh -i <私钥> root@<公网IP>` 能进，说明安全组与登录都没问题。
3. 把仓库推到能从这里 `git clone` 的地方（Gitea `git@192.168.1.30:qw/work-as-team.git` 只在内网
   可达；从公网租的机器改用 GitHub 远端，或在服务器上 `git clone` 后 `git remote set-url`）。

## 2. 装 Docker（一次性，约 3 分钟）

如果开的是镜像市场里「预装 Docker 社区版」的 Ubuntu，这一节可以跳过，直接 `docker compose version`
验证是 v2.x 及以上。否则：

```bash
apt-get update && apt-get install -y ca-certificates curl git
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list
apt-get update && apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
docker compose version   # 预期：Docker Compose version v2.x
```

国内直连 Docker Hub 会慢或断。两个办法，选一个：

- 配镜像加速：`/etc/docker/daemon.json` 里写 `{"registry-mirrors":["https://<你的加速器地址>"]}`，然后
  `systemctl restart docker`；
- 或者在本机 `docker save` 四个镜像带上服务器：`docker save work-as-team-app ... | ssh ... docker load`。

## 3. 起栈（约 2 分钟）

```bash
git clone <仓库地址> work-as-team && cd work-as-team
cp .env.example .env
# 国内机上把 pip 换到镜像站（否则 build 会在 conan/pip 上下载超时）：
sed -i 's#^PIP_INDEX_URL=.*#PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/#' .env
# app 要起兄弟容器，必须带上传 docker 套接字的组；Linux 上不是 0：
printf 'DOCKER_GID=%s\n' "$(stat -c %g /var/run/docker.sock)" >> .env
# config/providers.env 被 .gitignore 挡住，clone 下来不会有，必须自己建：
printf 'DEEPSEEK_API_KEY=%s\n' 'sk-...' > config/providers.env
docker compose up -d --build
docker compose ps                 # 预期：app / litellm / postgres / redis 四个都是 running (healthy)
# 沙箱与真任务要 agent 镜像；它不在 compose 里，要单独构建：
docker build -f Dockerfile.agent -t work-as-team-agent \
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ .
```

`config/litellm.yaml` 现在四个档位都用 `os.environ/DEEPSEEK_API_KEY`，所以 `providers.env` 里
只有这一行。以后换 provider，改 `litellm.yaml` 的 `model:` 与 `api_key:`，把对应的键加进
`providers.env`，然后**必须** `docker compose up -d --force-recreate litellm`——
`env_file` 只在创建容器时读一次，重启进程不会重读。

四件套各自的失败长相（照这个判断，不要猜）：

| 现象 | 含义 | 下一步 |
| --- | --- | --- |
| `litellm` 反复重启，日志只剩一行 `Preparing the Prisma CLI toolchain` | 内存不够，不是网络：`docker events` 里是 `oom` → `die exit=137`。首次自举 Prisma 的 Node 子进程 ＋ 网关本体要 ~1 GB | 把 `docker-compose.yml` 里 litellm 的 `mem_limit` 提到 `2048m`，稳定后 RSS 约 650 MB |
| `app` 反复重启，日志 `could not connect to server` | Postgres 还没起来 | 等 20 秒再看；真不行 `docker compose logs postgres` |
| `litellm` 起不来，日志里有 `DEEPSEEK_API_KEY` | providers.env 没挂进去或没重建 | `docker compose up -d --force-recreate litellm`（env_file 只在创建容器时读一次） |
| 8010 能开但页面 500，`/health` 的 `degraded` 非空 | 库连上了、某个子系统没就绪 | 看 `/health` 里哪个 `ok:false`，按其 `detail` 走 |
| `docker compose up` 报 `port is already allocated` | 这台机器上 8010/4000 被别的进程占了 | `ss -lntp | grep -E '8010|4000'` 找到进程，换端口或停掉 |
| `e2e_sandbox.py` 报 `连不上 Docker 守护进程：PermissionError(13)` | `.env` 里 `DOCKER_GID` 没填或填错（Linux 套接字是 `root:docker 0660`，组的 gid 通常不是 0） | `stat -c %g /var/run/docker.sock` 填进 `.env`，再 `docker compose up -d --force-recreate app` |

## 4. 验收（照顺序，每条给预期）

在服务器上：

```bash
docker compose exec -T app python tests/test_smoke.py
docker compose exec -T app python tests/test_smoke_bot.py   # bot 那一半
# 预期最后一行：PASS  507 checks, 3 templates, all references resolve

docker compose exec -T app python tests/e2e_sandbox.py
# 预期最后一行：挂载矩阵与非零退出都按声明生效（内部有 FAILED 字样的是反向用例）

curl -s localhost:8010/health | python3 -m json.tool | head -30
# 预期 "status": "ok"（或 "degraded" 但 degraded 为空数组），components 里 postgres/redis/litellm/worker/monitor/scheduler 都在
```

四项自由预算的时间片（花真钱，按需）：

```bash
docker compose exec -T app python tests/e2e_task.py      # 一次真实六阶段，约 $0.02–0.05
docker compose exec -T app python tests/e2e_gates.py     # 门禁链
docker compose exec -T app python tests/e2e_schedule.py  # 真实到点触发，约 $0.01
```

## 5. 面板怎么看（不把端口开公网）

在本机另开一个终端：

```bash
ssh -i <私钥> -N -L 8010:127.0.0.1:8010 root@<公网IP>
```

浏览器打开 <http://127.0.0.1:8010/>。第一次进先看页头：
`你已同步 N 轮 · 监控已扫 M 轮`——两处都不动，说明轮询没起来，先看 `/health`。

## 6. 这台机器够不够：三个量化信号

实测完别凭感觉，取这三组数：

```bash
free -m                       # 看 available 还剩多少（8 GiB 里剩 < 500 MiB 就要考虑 16 GiB）
docker stats --no-stream      # 四个容器的 MEM LIMIT / 实际用量
docker compose exec -T app python - <<'PY'
import os
print("cpu:", os.cpu_count())
PY
```

判据（2026-10-24 在真 4C8G 阿里云 ECS 上跑完整一轮后复核，下面是实测值；机器 `ecs.e-c1m2.xlarge`，
Ubuntu 22.04，7 522 MiB 可用）：

- 完整一轮 `default` 模板（六阶段，`dev` 四次尝试）：**5 分 01 秒**，花费 **$0.0333**，
  20 条门禁记录，结束时 `worker: 已跑 6 个阶段`、`/health` 为 `ok`（`degraded: []`）；
- `free -m` 的 `available` 最低 **6 109 MiB**；整机 `used` 峰值 **1 120 MiB**（中位数 1 086 MiB）；
  跑 `dev` 门禁（agent 容器反复起停）时另一次采到 **1 250 MiB**——所以判据改成
  「峰值 < 1.5 GiB 就够，8 GiB 有一半以上是余量」；
- `docker stats` 各容器内存峰值：litellm **854 MiB**、app **76 MiB**、postgres **71 MiB**、
  redis **7 MiB**；CPU 峰值 app **23.3 %**、litellm **12.2 %**（4 vCPU 基本闲置）；
- agent 容器按 `app/sandbox.py` 的上限跑：4g / 1.5 vCPU / 512 pids，生命周期是「一次门禁一两秒」，
  `docker stats` 每 8 秒采一次很难撞见，别因为没看到就以为它没跑；
- 磁盘：镜像合计约 **3.6 GiB**（app 281 MB / litellm 1.96 GB / agent 819 MB / postgres 420 MB /
  redis 58 MB），系统盘 40 GiB 用量 **8.5 GiB（23 %）**；
- 结论：**只跑本系统 + 远端模型时 4C8G 明显过剩**（内存 8 GiB 用不到 1.5 GiB，CPU 峰值 1 核出头）；
  2C4G 就够，4C8G 是给「将来在本机跑模型」留的余量。真正的约束是磁盘与出网带宽，不是 CPU/内存。

## 7. 收尾（别忘了这条，它在扣钱）

```bash
docker compose down -v      # 删容器与数据卷；任务产物在 .stage/ 与 tasks/ 里，先在本地拉一份
```

```bash
# 本机
scp -r root@<公网IP>:/root/work-as-team/.stage ./vps-stage
scp -r root@<公网IP>:/root/work-as-team/tasks ./vps-tasks
```

然后在控制台**停止/释放**实例。按量付费不停机就会一直计费。

### 7.1 盘满了先看 `docker system df`

2026-10-29 实测：40 GiB 系统盘用到 81%，`docker system df` 一眼看到 **Build Cache 15.76 GB（可回收 15.44 GB）**，`docker builder prune -af` 一条命令回收后降到 **46%**；同一时刻 `/root` 只占 3.7 GB、备份 336 KB、任务工作区 9.8 MB。

所以顺序是：

```bash
df -h /                 # 先确认真的快满了
docker system df        # 镜像 / 容器 / 卷 / 构建缓存，四列里找大头
du -xh -d1 / | sort -h | tail -6   # 再往下钻一层，看是不是 /var/lib/docker 之外的东西
```

- 大头是构建缓存：`docker builder prune -af`（只清缓存，不影响运行中的容器；代价是下次 build 要重新装依赖，会被 `PIP_INDEX_URL` 镜像加速）。
- 大头是悬空镜像：`docker image prune -f`；要连旧版本镜像一起清，`docker image prune -a` 前先确认没有回滚需求。
- `/var/log` 与容器日志：`truncate -s 0 /var/lib/docker/containers/*/*-json.log`（Docker 默认 json-file 没有上限）。

数据盘不是第一反应：20 GiB 云盘 ¥0.042/时≈¥30/月，40 GiB≈¥61/月，而缓存清理通常是免费的 15 GB。真要挂，选 **40 GiB**（20 GiB 两三个月就满），并勾「随实例释放」。

### 7.1 备份调度：用 systemd timer，不用 cron

```bash
sudo bash /root/work-as-team/scripts/install-backup-timer.sh
systemctl list-timers wat-backup.timer --no-pager     # 有「下次触发」才对
curl -s http://127.0.0.1:8010/health | python3 -c "import json,sys;print(json.load(sys.stdin)['components']['backup'])"
```

- timer 带 `Persistent=true`：机器关机错过了 03:15，开机后补跑（cron 不会）；
- 原来是 cron 跑的，脚本会把它改名成 `/etc/cron.d/wat-backup.disabled-*` 留档；
- `BACKUP_DIR` 空串 = 本机不检查备份新鲜度（本地开发用），`/srv/backups` = 检查
  （VPS 用；`.env` 里写 `BACKUP_DIR=/srv/backups`）。**别写成 `:-` 兜底**，空串会被兜回默认值。

#### 7.1.1 每小时一份（RPO 1 小时）＋ 异地那一份

```bash
sudo bash /root/work-as-team/scripts/install-backup-hourly.sh
systemctl list-timers 'wat-backup*' --no-pager
```

- 小时备份只 `pg_dump`，`KEEP_HOURLY=48`（两天），文件名 `hourly-YYYYmmdd-HH.dump`；
- 日备仍是 03:15，`KEEP=14`；两者清理规则互不覆盖，别把 glob 改成 `*.dump`。

异地副本由 `scripts/offsite-backup.sh` 做（`ossutil` 推到 OSS，远端留 30 天）。**没配 `BUCKET`
时它会跳过并返回 0**——所以「只有本机一份」这件事不能靠 `systemctl status` 看，得看 `/health`：

```bash
cat /root/backups/.offsite.json        # {"state":"unconfigured"|"failed"|"ok", "detail": …, "at": …}
curl -s http://127.0.0.1:8010/health | python3 -c "import json,sys;print(json.load(sys.stdin)['components']['offsite'])"
```

配好之后的期望值：`{"ok": true, "detail": "0.x 小时前成功：已上传到 oss://…"}`。
状态戳写在 `backups/` 里（带点号），不会被 `backup.sh` 的清理规则删掉，也会随备份包一起上传——
恢复之后它只是历史记录，不代表新机器已经传过。

**手动跑要小心**：不带环境变量执行 `bash scripts/offsite-backup.sh` 时，systemd 的
`EnvironmentFile=/etc/wat-backup.env` 不会自动加载。2026-11-12 就这么把一份跑了很久的异地备份
踩成了 `unconfigured`，`/health` 跟着 degraded——诊断命令本身成了污染源。脚本现在会自己回落到
`/etc/wat-backup.env` 读 `BUCKET`（覆盖它用 `ENVFILE=…`），所以「没配」这条只会在真的没配时出现。
远端现状可以用 `ossutil ls oss://<bucket>/wat/` 直接看。

## 8. 公网入口：Cloudflare Tunnel ＋ Access（M0）

从这一版起 8010 **只绑 127.0.0.1**，公网入口只有 Tunnel 一条。裸端口暴露时
`/api/kill` 是一个不需要登录的真按钮。

> 逐条可勾选的执行清单在 [`docs/checklist-m1.md`](checklist-m1.md)：前置检查、装 cloudflared、
> 建 Tunnel、配 Access、接线、六条验收与失败速查。

```bash
# 宿主机（不是容器里）
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 \
  -o /usr/local/bin/cloudflared && chmod +x /usr/local/bin/cloudflared
cloudflared tunnel login                      # 浏览器里授权你的 CF 账号
cloudflared tunnel create wat                 # 记下 UUID 与 ~/.cloudflared/<UUID>.json
cloudflared tunnel route dns wat wat.<你的域名>.com
cloudflared tunnel run --token <tunnel-token> # 或按官方文档装成 systemd 服务
# 也可以把它放进 compose：.env 填 CF_TUNNEL_TOKEN 后
#   docker compose --profile tunnel up -d       # 用 host 网络，因为 app 只绑 127.0.0.1
```

Zero Trust → Access → Applications：新建 self-hosted 应用，域名 `wat.<你的域名>.com`，
策略只放你的邮箱（`Wang.qian__@outlook.com`）。它的 Application Audience (AUD) 填进 `.env`：

```bash
CF_ACCESS_TEAM_DOMAIN=<team>.cloudflareaccess.com
CF_ACCESS_AUD=<AUD>
```

应用侧的行为（`app/auth.py` 顶部有完整说明）：

1. 有 Access 头且配了 AUD → 验 JWKS 的 RS256 签名，邮箱进 `decisions` 账本的 actor；
2. 光有头、没配 AUD → **只认头**（开发态，只适合本机）；
3. `X-Bot-Token` → bot 身份（NapCat 用）；
4. 登录会话 cookie → 本机口令登录；
5. 本机回环 → 测试与 worker 自己调接口用。

> 注意：经 `docker` 端口映射进来的请求，`client.host` 是 docker 网桥地址而不是
> 127.0.0.1，所以**本机浏览器现在也要先登录**。口令写在 `.env` 的 `WEB_PASSWORD`，
> 或换成 `WEB_PASSWORD_HASH`（`docker compose exec -T app python -m app.auth hash '<口令>'`）。

## 9. QQ bot：NapCat（M2）

```bash
# 首次（会拉一个 ~1GB 镜像）
docker compose --profile bot up -d napcat
# WebUI 只绑回环，从本机隧道进来配一次
ssh -i <私钥> -N -L 6099:127.0.0.1:6099 root@<公网IP>
```

浏览器打开 <http://127.0.0.1:6099/webui>：

1. 登录专用小号（扫码；手机上的 QQ 会被踢下线，这就是小号的意义）；
2. 网络配置 → HTTP 服务器：端口 `3000`，token 与 `.env` 的 `NAPCAT_TOKEN` 一致；
3. 网络配置 → HTTP 上报：URL `http://app:8010/api/bot/onebot`，token 与 `.env` 的
   `BOT_TOKEN` 一致；
4. `.env` 填 `BOT_ALLOWED_QQ=<你的 QQ 号>`、`BOT_ALLOWED_GROUPS=<自建单人群号>`。
5. `.env` 填 `NAPCAT_ACCOUNT=100000001`（就是扫码登录的那个号）。**这一步决定重启要不要重扫码**：
   镜像入口 `bash entrypoint.sh` 只读这个环境变量给 QQ 传 `-q`，写在 compose 的 `command:` 里无效。
6. ~~可选但建议：`.env` 填 `NAPCAT_QUICK_PASSWORD_MD5=<小号密码的 md5>`~~ —— **2026-10-27 实测不建议**：
   填了以后快速登录失败时 NapCat 确实会走 `正在密码登录`，但紧接着报
   `密码回退需要验证码，请在 WebUi 中继续完成验证：https://ti.qq.com/safe/tools/captcha/sms-verify-login?…`
   —— 还是要人：SSH 隧道 `ssh -L 6099:127.0.0.1:6099` 开 WebUI、拿手机短信码接一下。
   既然同样需要人，它省的只是「扫码」这一步，却把密码等价物放进 `.env`，**不划算**。
   现在 `.env` 里这一行是注掉的，登录走扫码。
7. 扫码之后**别马上发消息**：OneBot 适配器要几秒才初始化完，这期间收到的消息只在 NapCat 日志留一行
   `接收 <- 私聊 …`，**不会补报**给 app（2026-10-27 实测：13:12:38 的 `hello` 就这么丢了）。
   等 `[AdapterManager] OneBot11 适配器初始化完成` 与 `HTTP上报服务: … 已启动` 出现再发。
   排查顺序永远是三段：`接收 <-`（NapCat 收到没）→ `POST /api/bot/onebot`（上报到没）→
   `发送 ->`（回出去没）。
8. `chmod 777 config`。机器人要能改 `config/bot-triggers.json`（二级口令）才谈得上「口令加/删」，
   而那个文件是宿主上 root 建的 0644、容器里跑的是 uid 10001 → 不放开就是
   `PermissionError: [Errno 13] Permission denied`（2026-10-26 真机上撞到过）。
   **改的是目录不是文件**：文件权限每次 `git checkout` 都会被重置回 644，目录权限 Git 根本不存
   （它只记可执行位），所以这一条改一次就长期有效。`set_triggers()` 也因此写成
   「同目录临时文件 + `os.replace`」——只需要目录可写。

支持的命令：`/status`、`/tasks`、`/task 70`、`/approve 70 看着行`、`/reject 70 不行`，
中文别名也行（`/批准 70`）。**私聊只认白名单里的号；群里必须 @ 机器人才回**——
否则每条群消息都会触发一次账本查询。

> 封号风险由使用者承担：这是非官方客户端（NapCat 基于 NTQQ 协议）。专用小号、
> 自建单人群、不开自动回复营销，是把风险压到最低的做法。

**M3 实测要点（2026-10-25）**

- 上报要 **HMAC-SHA1 `X-Signature`**（用 `BOT_TOKEN` 算），NapCat 不发 Bearer；两路都认才稳。
- `BOT_ALLOWED_QQ` / `BOT_ALLOWED_GROUPS` **留空等于所有人被拒**，看着像「bot 不回」。
- 回复走同一个 `3000` 端口；NapCat 失败是 `HTTP 200 + retcode≠0`，`send()` 必须看 `retcode`。
- 登录态在容器内，`docker compose restart napcat` 就要**重新扫码**；扫码链接 2–3 分钟过期。

**M3.5 实测补充（2026-10-25）**

- 上面那条「重启就要重扫码」**已经修掉**：登录态一直躺在 `napcat-qq` 卷（`/app/.config/QQ/nt_qq_*`），
  缺的是 `ACCOUNT`。补上之后重启日志是 `正在快速登录 100000001`，`/get_login_info` 回
  `retcode 0 / nickname 妲霏雨`，连重启两次都免扫。
- **扫码后别急着重启**：一分钟内重启会被 QQ 要求「手Q验证」（`快速登录错误： 登录需要手Q验证。`）
  再退回二维码。等 3–5 分钟让它把登录态写进卷里。
- **免扫码只对容器重启成立，整机重启/隔夜仍要扫一次**（2026-10-26 07:48 实测：宿主重启、IP 未变，
  快速登录报 `快速登录错误： 你的用户身份已失效，为保证账号安全，请你重新登录。` 并退回二维码）。
  QQ 会把 token 判失效，`ACCOUNT` 只解决「用哪个号登」，解决不了「这张票过期了」。
  要免人工就得配 `NAPCAT_QUICK_PASSWORD_MD5`（等于把密码等价物放进 `.env`），默认不配。
- NapCat 的二维码**不是一直刷新**：某次登录失败后它会停下来，`/app/napcat/cache/qrcode.png`
  的时间戳不再变，这时候反复复制那张图是没用的，`docker compose restart napcat` 才会出新码。
- **发码的正路是 SSH 隧道看 WebUI，不是把 png 拷来拷去**（2026-10-28 起改成这条）：
  `ssh -i <私钥> -N -L 6099:127.0.0.1:6099 root@<公网IP>`，然后浏览器开
  `http://127.0.0.1:6099/webui?token=<WebUI Token>`（token 在 `docker compose logs napcat`
  的 `[WebUi] WebUi Token: …` 那一行，或 `docker exec work-as-team-napcat-1 cat /app/napcat/config/webui.json`）。
  WebUI 里的二维码**自己刷新**，人只要在屏幕前扫一下，不用等谁重启容器。
  拷 png 那条路的坑：`docker cp` 之后 `scp` 下来可能是上一张（旧文件还在、新码还没写出），
  于是你会拿到一张已经过期的图，白等一轮。要拷就先确认容器里
  `ls -l --time-style=+%H:%M:%S /app/napcat/cache/qrcode.png` 的时间戳是刚才的。
- 容器 `Up` 不等于可用：OneBot 的 3000 端口**只在登录成功后才监听**。怀疑掉线时别看 `ps`，
  `curl`（带 `Authorization: Bearer $NAPCAT_TOKEN`）打一次 `/get_login_info`：
  拒绝连接=没登录，403=服务活着但没带 token。
- 告警也能推到 QQ 了（`notify` 的第三个渠道）：`.env` 里 `BOT_ALLOWED_QQ` ＋ `NAPCAT_API_URL`
  同时在就生效，推给白名单里的**第一个号**、只走私聊。第 ④ 页 MON6 卡片会显示
  「渠道：web / telegram / qq」；NapCat 掉线时那一行记 `failed` 并带原始异常。


## 10. 租机之前要定的两件事

1. **远端指向**：服务器从公网 clone 的话，本机两个远端（Gitea 内网 + GitHub）里用 GitHub；从内网
   clone 的话服务器必须能进内网。这件事不定，后面 `git pull` 会失败。
2. **用哪个模型档**：`config/litellm.yaml` 决定四个档位各打哪个模型。服务器上跑真任务会花真钱，
   建议第一次只跑 `e2e_sandbox.py`（不花钱）与 `e2e_task.py`（一次），确认链路通了再放开。

### 8.1 实测记录与两个坑（2026-10-25）

真机上按 `docs/checklist-m1.md` 走完一遍的事实：

- 域名 `example.com` → NS 改成 CF 给的 `diva/simon.ns.cloudflare.com`，几分钟后生效（`dig NS example.com` 可确认）。
- `cloudflared` 走 **apt 仓库**装（`pkg.cloudflare.com`）：GitHub release 直链在这台机器上 60 秒超时，apt 反而秒下；版本 2026.10.3。
  `cloudflared tunnel login` 给的授权 URL 用本机浏览器打开即可，**不需要在本机装 cloudflared**。
- tunnel 名 `wat`；`request access` → `route dns wat panel.example.com`；ingress 写在 `/etc/cloudflared/config.yml`
  （`service: http://127.0.0.1:8010`），`cloudflared service install` 起来后 systemd 里是 `active (running)`。
- Access 应用只允许指定邮箱；未登录访问域名会先跳到 `<team>.cloudflareaccess.com` 的登录页。

**坑 1：Access 认的「你」是登录时用的那个邮箱，不是你在 CF 控制台的账号邮箱。**

用 GitHub 登录 Cloudflare 控制台时，Access 登录页的 `Sign in with Cloudflare` 返回的是 **CF 账号邮箱**（例如 `abc@qq.com`），
策略里只放 outlook 地址就会 `That account does not have access.`。两种修法：策略里把两个邮箱都放进 Include；
或者改用 **One-time PIN** 登录（Zero Trust → Settings → Authentication → Login methods），输策略里的那个邮箱。

**坑 2：`CF_ACCESS_AUD` 填了之后，应用会真验 RS256；镜像里缺 `cryptography` 时验签会静默失败。**

现象极有迷惑性：Access 登录成功，但一进站点又被弹回 `/login`；日志只有一行 `Cloudflare Access JWT 校验失败`
（`ModuleNotFoundError: No module named 'cryptography'` 被同一层 except 吃掉）。修法见提交 `dc13005`：
`requirements.txt` 补 `cryptography`，冒烟加真 RSA 验签（换 aud / 过期 / 伪造 / 缺 JWT 都必须拒）。

**坑 3（文档自身）：F3 验收 SQL 原来写的是 `decisions.note`，实际列名是 `reason`。** 已在 `docs/checklist-m1.md` 改掉。
## 11. 从备份恢复与日预算闸门

### 11.1 恢复演练（每季度一次，或换盘/迁机前）

```bash
cd /root/work-as-team
bash scripts/restore-drill.sh                 # 用 /root/backups 里最新的 dump
bash scripts/restore-drill.sh /root/backups/wat-20260101-000000.dump
```

它会：建临时库 `wat_drill_<ts>` → `pg_restore` → 逐表行数对账（线上 vs 恢复）
→ 用 app 镜像的 db 层读恢复库的最近任务/队列深度 → 列出配置包内容 → **删临时库**。
线上库 `wat` 全程不碰；失败时临时库也会被 trap 删掉。

预期输出（2026-10-25 实测）：

```
tasks      live=6      restored=6
runs       live=54     restored=54
decisions  live=47     restored=47
alerts     live=4      restored=1        # 备份之后新生成的告警，属预期
gates      live=118    restored=118
schedules  live=0      restored=0
```

判据：**表数一致就算备份可用；alerts/notifications 这种只追加的表允许「恢复 ≤ 线上」。**
不一致要停下来查备份大小与 `pg_dump` 的退出码，别先怀疑脚本。

脚本是 LF 的，别在 Windows 上改完直接覆盖上去（CRLF 会让 bash 报
`set: pipefail: invalid option name`）。

### 11.2 日预算闸门

`.env` 里加一行（0 或不写 = 不设闸门）：

```
DAILY_BUDGET_USD=2.0
```

行为：worker 每轮领任务前先查「今天已花」（`runs.cost_usd` 按数据库本地日切求和），
到上限就**不领新任务**——任务留在队列里，不失败、不取消，第二天自动继续；
同时 10 分钟去重一次写一条 `alerts(kind=budget, dedup_key=budget:daily)`。

监控页「四道线」表多一行「日预算闸门（D）」：显示今日已花 / 上限，
到上限时状态变红。**这一行是区分「闸门拦住了」和「worker 卡死」的唯一证据**——
看到任务排队但没动，先看这一行再查 worker。

改完要重建容器：

```bash
docker compose up -d --force-recreate app
```

现场自检（2026-10-26 这台 VPS 实测）：把 `DAILY_BUDGET_USD` 临时改成 `0.006`，
再造一条 0.05 的当日花费（测试任务 id=13，`status=queued`）——
25 秒后任务**仍停在 queued**（worker 拒绝领取），
`alerts` 多一行 `budget | count=1 | spend_today=0.05 | limit=0.006`，
`/api/monitor` 的 `daily_budget` = `{"spend":0.05,"limit":0.006}`，
`/monitor` 页面能读到「日预算闸门」这一行。随后恢复 `.env`（现值 2.0）、
删掉测试任务与那条告警，`daily_budget` 回到 `{"spend":0.0,"limit":2.0}`。
## 12. E2 真提交（把 submission.csv 交到 Kaggle）

默认是**关的**：`SUBMIT_ENABLED` 的缺省值是 `0`，关着时只能 dry_run（把文件与前置条件检查完、记一行账、不碰平台）。2026-11-05 起这个键优先读库里的 `settings` 表，面板上能直接改，见 §12.3。
打开它需要三样东西同时到位，缺一样都不该开：

1. **平台凭据**：kaggle CLI 2.x 用 `KAGGLE_API_TOKEN`（https://www.kaggle.com/settings/api →
   Create New Token，`kgat_` 开头，只显示一次）。写进 VPS 的 `.env`，**不进 Git**。
2. **上传命令**：`SUBMIT_CMD`，模板里可用 `{competition}` `{file}` `{task_id}`。例如
   `kaggle competitions submit -c {competition} -f {file} -m "wat task {task_id}"`。
3. **已接受该比赛的规则**（比赛页 → Join Competition / I Understand and Accept），否则平台回 403。

另外两层闸门由产品自己把关，不靠人记：

- **前置门禁**：`Q11`（生成提交物）、`Q12`（校验表头/行数/ID 集合）、`Q8`（评审）、`Q9`（风险判定）
  最近一次必须全是 pass；有一项不过直接 409，不交。
- **日配额**：`DAILY_SUBMIT_MAX`（我们的策略）与 `config/competitions.yaml` 的 `daily_submits`（平台上限，titanic/spaceship 都是 5）。策略没设时用平台上限，**不拍脑袋写 1**。只数 `ok`/`failed`，`dry_run` 不占额度，用满回 429。
  2026-10-29 起 VPS 定 `DAILY_SUBMIT_MAX=2`（每天最多真交 2 次，留余量给重试）。2026-11-05 起它也能在配置页里改（写库、不重启）；`.env` 里仍可留兜底值，注意同一个键如果出现两行，docker compose 只认最后一行——改 `.env` 后 `grep -n DAILY_SUBMIT_MAX .env` 确认没有重复。

每次尝试（含 dry_run 与失败）都写 `submissions`：文件、sha256、行数、状态、谁点的、为什么。
任务页「提交到比赛」区显示最近几条。**LB 分数目前不回填**——CLI 提交成功只回执，
不返回分数；任务页有「拉分数」按钮（见 12.2），也可以挂 cron 定时拉。

配置好后自检：

```bash
cd /root/work-as-team
docker compose exec -T app kaggle competitions list -s titanic | head -3   # 凭据通
docker compose exec -T app python -c "from app import submit; print(submit.enabled())"  # True
```

### 12.1 国内 VPS 的上传口（2026-10-26 实测）

`kaggle competitions submit` 不是把文件 POST 给 `www.kaggle.com`，而是先向 API 要一个
**resumable upload URL**，再 PUT 到 `https://www.googleapis.com/upload/storage/v1/...`。

在华东的 VPS 上，`www.googleapis.com` 被解析到 `172.217.x` / `142.250.x` 的国内入口，
**TCP 443 全部超时**（实测 5 个 IP）；而 `storage.googleapis.com` 的前端 IP 对同一个 Host 是通的
（证书校验的是 `*.googleapis.com`）。表现是：CLI 卡在 0%，600 秒后超时，
`submissions` 记一行 `failed / 提交命令超时`，Kaggle 侧没有任何记录。

修法在 `docker-compose.yml` 的 `app.extra_hosts`：

```yaml
extra_hosts:
  - "www.googleapis.com:142.250.69.187"   # 换成当时 storage.googleapis.com 解析到的 IP
```

验证过的一步到位结果（2026-10-26）：`POST /api/task/39/submit` `dry_run=false` →
4.8 秒返回 200，回执 `Submission ref: 57668681`，`submissions` 记 `ok`，
Kaggle 榜单可见 `COMPLETE 0.76794`，当日剩余额度 8/10。

维护提示：这个 IP 是 Google 前端，可能变。上传开始超时的时候先做两步定位——
`docker compose exec -T app python -c "import socket;print(socket.getaddrinfo('storage.googleapis.com',443))"`
拿一个新 IP，再 `docker compose up -d` 让 `extra_hosts` 生效。**别把它当成凭据或密钥**，
它只是绕开一条走不通的路由。

### 12.2 拉榜回填分数（2026-10-26 实测）

提交成功后 `submissions.ref` 记平台提交号；`POST /api/task/{id}/scores` 拉一次
`kaggle competitions submissions -c <comp> --csv`，按 ref 对齐回填 `lb_score`。

- 任务页「提交到比赛」旁边有「拉分数」按钮；也可以挂 cron：
  `0 9 * * * docker compose exec -T app python -c "from app import submit; print(submit.refresh_scores(0))"`
- 只读平台、只写 `lb_score`，**不占提交配额**；`SCORES_CMD` 可覆盖默认命令。
- 实测：任务 39 回填后 `submissions` 那行 `ref=57668681, lb_score=0.76794`，
  与 Kaggle 榜单 `COMPLETE 0.76794` 一致。
- 解析用 csv 模块：榜单的 description 里可能有逗号，按逗号切会错列；
  空分数不写成 0——0 在排行榜里是合法分数。

---

## 13. M3.12 妲霏雨 的脑子（brain sidecar，2026-10-26 首次上线）

私聊聊天从「app 内一次模型调用」换成「DSH headless 会话」。它是一份**可选**服务
（`profiles: ["bot"]`），跟 napcat 一起起；不装它时把 `.env` 的 `BOT_BRAIN_URL` 留空，
聊天照旧走老路。

```bash
# 1. 基础镜像：这台 VPS 直连 Docker Hub 是 000，先借镜像源拉下来打成本地名
docker pull docker.m.daocloud.io/library/node:22-bookworm-slim
docker tag docker.m.daocloud.io/library/node:22-bookworm-slim node:22-bookworm-slim

# 2. 构建（npm 也走国内源；Dockerfile 里刻意没有 apt 层）
docker compose --profile bot build --build-arg NPM_REGISTRY=https://registry.npmmirror.com brain

# 3. 起服务，并把记忆目录的属主交给容器里的 uid 10001
docker compose --profile bot up -d brain
chown -R 10001:10001 brain

# 4. 自检
curl -s localhost:8088/health
curl -s localhost:8088/ask -H 'Content-Type: application/json' -d '{"chat":"100000000","text":"在吗"}'

# 5. 灰度开：.env 写 BOT_BRAIN_URL=http://brain:8080，再重建 app（app 只在启动时读环境变量）
docker compose up -d app
```

要的变量（都在 `.env`）：`BRAIN_DEEPSEEK_API_KEY`（大脑自己的 key，空则退回
`DEEPSEEK_API_KEY`；两个都空也能起，只是每次调用都失败）、`BOT_BRAIN_URL`、
`BOT_BRAIN_TIMEOUT`（默认 100 秒）、`BRAIN_TIMEOUT_MS`（shim 那侧，默认 90000）、
`BOT_BRAIN_DAILY_MSGS`（默认 200 条/天）。

**每次 `git merge`/`checkout` 之后要再 `chown -R 10001:10001 brain`**：bind-mount 进来的文件
是宿主 root 的 0644，容器里写不动（症状：`EACCES: permission denied, open '/brain/memory/journal/…'`，
而目录本身是可写的——rw 挂载不等于可写）。

**内存**：实测 `brain` 容器 RSS 只有 14 MB，`/home/omo/.dsh` 156 KB；`mem_limit: 1536m`
是给「多轮 + 压缩」留的余量，别按它算容量。

**记忆回传**：`brain/memory/` 与 `brain/persona/appraisal.md` 是运行时记忆（**不入库**，`.gitignore` 已盖），brain 在 VPS 上写的是工作树里的文件，所以「抓回来留一份」和「推回去恢复」都要能一对一执行。别再手工 `scp -r`（漏一半最难发现）：

```bash
scripts/pull-brain-memory.sh                    # 抓一份快照到 _audit/memory/<YYYYmmdd-HHMM>/
scripts/pull-brain-memory.sh --list             # 手上已有哪几份
scripts/pull-brain-memory.sh --restore [目录]    # 只推 memory/ + persona/appraisal*.md，再 chown + 重启
```

**推回去只推运行时记忆，不推整个 `persona/`**：`persona/{voice,memory}.md`、`pack.json`、
`people.seed.json` 是 git 跟踪的（人维护、要能 diff），拿一份旧快照盖回去等于用旧人格覆盖别人的新改动，
还会在 VPS 上留下 `M` 漂移挡住下一次 `ff-merge`。2026-10-30 队列 3 演练时旧版脚本正是整目录推，
当场撞出这个坑才发现。属主规则（脚本里写死了）：

| 路径 | 属主 | 理由 |
|---|---|---|
| `brain/memory/**` | `10001:10001` | 她要往里写（含 `appraisal.learned.md`、`forgotten.md`） |
| `brain/persona/appraisal.md` | `10001:10001` | 案例要追加（`.gitignore` 里） |
| `brain/persona/{voice,memory}.md`、`pack.json`、`people.seed.json` | `root:root 0644` | 人维护，她只读 |

为什么必须留这条后路：插件读不到 `facts.md`/`state.md`/`persona/appraisal.md` 时是**静默**跳过的（好感、人物档案、`last_seen` 全按「第一次见」算）。`/health` 的 `memory` 组件盯着这件事——缺文件就是 `degraded`，detail 里直接给 `--restore` 命令。`_audit/` 已 gitignore。

**2026-10-30 演练记录（真删真恢复，不是「应该能行」）**：

```
mv brain/memory/facts.md /root/facts.hidden
GET /memory      → {"ok":false,"missing":["memory/facts.md"],"expected_missing":[],…}
app /health      → degraded ['memory']，detail 里带 --restore 与 chown 两句
scripts/pull-brain-memory.sh --restore
  重启完成
  自检 GET /memory → {"ok":true,"missing":[],"expected_missing":[],…}
  推回完成，自检通过
md5 facts.md      330e1ed3926a5c9ed9b4f917be8d7066（与藏起来之前一致）
属主              memory/** 与 persona/appraisal.md 10001；persona 里被 git 跟踪的四个文件 mtime 未变
```

脚本另外修了两件与 drill 同等重要的事：端口（22 已关，`ssh -p 2222` / `scp -P 2222` 要分开写）、
`-F none`（本机 `~/.ssh/config` 的 ControlMaster 会让重复命令挂住）、以及**推完必须自检**
`GET /memory`（不通过退出码 3）——「命令没报错」不等于「她真的读到了」。


### 13.1 每天 04:00 归纳（cron 与「up -d 不重载代码」）

宿主 `/etc/cron.d/wat-brain-digest` 一条就够（`curl` 的 `-m 900`：一次归纳实测 2 分 14 秒、
input 45k / output 24.6k tokens；大脑卡住时不该把 cron 一起拖死）：

```bash
# 注意 -sSf 里的 f：/digest 内部超时会回 502，不带 -f 时 curl 的退出码仍是 0，
# 于是 `&& touch` 把失败记成成功，再叠上 -mmin -1200 的守卫，一次假成功会静默压掉
# 接下来 20 小时的所有重试（2026-10-30 真发生过：stamp 20:18 落盘，随后两次 digest 超时）。
17 9-23 * * * root [ -z "$(find /var/lib/wat-digest.stamp -mmin -1200 2>/dev/null)" ] && curl -sSf -m 900 -X POST http://127.0.0.1:8088/digest >> /var/log/wat-brain-digest.log 2>&1 && touch /var/lib/wat-digest.stamp
```

改完**要顺手 `rm -f /var/lib/wat-digest.stamp`**：那枚假 stamp 还在压制，
不删的话「修好了」也看不出任何区别（下一次仍被 `-mmin -1200` 跳过）。

**改了 `brain/server.mjs` 必须 `docker compose --profile bot restart brain`**：这个文件是
bind-mount 进容器的，`up -d` 认为「配置没变」不会重建，于是你面对的还是老进程。判断方法：
`curl -s localhost:8088/health` 里的 `uptime_s` 没有归零就是没重载（当初就是它 247 秒不动
告诉我「新端点没生效」，然后 `POST /digest` 回了一句 `{"ok":false,"detail":"只有 /ask"}`）。

### 13.1.1 每周观测与每日审批清理（2026-11-15 上 cron）

两条都是「读数是给人看的」，所以日志必须落在 `/var/log`、且脚本自己带 `cd $(dirname $0)/..`：

```bash
# /etc/cron.d/wat-observe —— 每周一 07:20 打一遍五项观测
20 7 * * 1 root cd /root/work-as-team && bash scripts/observe.sh >> /var/log/wat-observe.log 2>&1

# /etc/cron.d/wat-prune-approvals —— 每天 04:20 标停放了超过 14 天还没人批的等待
20 4 * * * root cd /root/work-as-team && bash scripts/prune-approvals.sh --apply >> /var/log/wat-prune-approvals.log 2>&1
```

三条口径：

- **`observe.sh` 退出码 0 只代表「五项都读到了」**，不代表达标——达标与否看每节最后那句；
  有项读不了（容器没起、文件缺）会退 1，那是「有事要查」而不是「0 条」。
- **`prune-approvals.sh` 默认干跑**，cron 里显式带 `--apply`；它走 `db.resolve_approval(...)`
  而不是直接 UPDATE，所以每条都留 `approval.expired` 事件（可回滚、可回溯）。
- `/etc/logrotate.d/wat` 管 `/var/log/wat-*.log`：`weekly / rotate 8 / compress / copytruncate`，
  并带 `su root root`——这台机器 `/var/log` 组可写，不带 `su` 会被判「父目录不安全」整批跳过。
- **有项读不了会发告警**：`observe.sh` 末尾在 `FAILED=1` 时调
  `docker compose run --rm --no-deps app python -m app.alerts --kind observe.failed`
  （`--dedup-key observe/<日期>`、`--silence 720`：同一件事一天最多叫一次）。
  只在「读不了」时叫；P95 超线、语音没用上这些是给人看的判断，不是故障。
- 那次告警还顺手抓到一个只在 `docker compose run` 里出现的坑：一次性容器里没有回环上的 8010，
  `api_client` 的兜底 `127.0.0.1:8010` 会 `Connection refused` → `_qq_target()` 读白名单失败 →
  QQ 那条腿被记成 `skipped`。修法是 app 的 env 也写 `API_BASE_URL=http://app:8010`（冒烟有一条闸）。

### 13.2 主动说话（M3.12 第四步）

只有一类触发：任务落地（`done`/`failed`）。它搭监控线程那趟车，每 5 分钟 `tick()` 一次，
所以一条「任务跑完了」最多晚一轮（`MONITOR_INTERVAL`）。变量：

```bash
BOT_PROACTIVE_DAILY=10    # 一天最多几条，0 = 关掉（compose 里显式传，不需要改容器）
/mute /unmute             # 私聊发这两个，算写命令，需要先解锁（两级口令）
```

判断它有没有在说：`docker compose logs --since 10m napcat | grep '发送 ->'`。要手工试一条，
把水位退一格再跑一次 `tick()`（水位 key 是 `wat:bot:seen:task`）：

```bash
docker compose exec -T -e PYTHONPATH=/srv app python -c "
from app import bot_chat, proactive
bot_chat._client().set(proactive.SEEN_TASK_KEY, 38)
print(proactive.tick())"
```

注意 `22:00–08:00`（北京时间）它一定不说话，`blocked()` 会告诉你现在卡在哪条闸上。

### 13.3 只读 MCP 工具（M3.12 第五步）

大脑（DSH headless）现在能自己查 app 的接口：`brain/mcp-wat.py` 是个纯标准库的 MCP server，
stdio 一行一条 JSON-RPC，五个只读工具 `health`/`status`/`tasks`/`task`/`schedules`
（公开名 `mcp__wat__*`）。**一个能动手的都没有**，这是设计。

镜像要 `python3`（`node:22-bookworm-slim` 里没有），所以构建多一层 apt，**必须给镜像源**：

```bash
docker compose --profile bot build \
  --build-arg APT_MIRROR=mirrors.cloud.aliyuncs.com \
  --build-arg NPM_REGISTRY=https://registry.npmmirror.com brain
docker compose --profile bot up -d brain
docker compose --profile bot logs --tail 5 brain   # 应看到 "MCP patch 已装入 …"
```

接线在 **patch 层**：`headless` 是 shipped profile，不能 `--from-default-profile` 成目标，
所以 `brain/mcp.patch.yml` 用 `- insert:` 往 `@deepseek-ai/dsh-mcp-client` 追一行；
`brain/entrypoint.sh` 每次启动把它复制成 `$DSH_HOME/profiles/headless/cordis.patch.yml`。
**改 patch 或 `mcp-wat.py` 只需 `docker compose --profile bot restart brain`。**

自检三招：

```bash
# 1) 容器里 python3 与 token 到了没
docker compose --profile bot exec -T brain bash -lc 'python3 -V; echo ${#BOT_TOKEN}'

# 2) 直接问大脑它有哪几个工具（应列出 health, status, tasks, task, schedules）
curl -sS -m 180 -X POST http://127.0.0.1:8088/ask -H 'content-type: application/json' \
  -d '{"chat":"probe","text":"你手上现在有哪些工具？只列名字。"}'

# 3) 让它查一件只有接口才知道的事，和对端数字比
curl -sS -X POST http://127.0.0.1:8088/ask -H 'content-type: application/json' \
  -d '{"chat":"probe","text":"用工具查 60 号任务的标题和状态，一句话说完。"}'
```

排错要点：`mcp-wat.py` 的 token 环境变量叫 `WAT_BOT_TOKEN`（patch 里映射自 `BOT_TOKEN`），
手工在容器里直跑要自己传；没 token 时工具会**报错而不是返回空**——这正是想要的行为。

### 13.4 权限收口：只写 `memory/`，改不了 `AGENTS.md`（G6，2026-10-30 实测）

> **2026-10-30 补（晚于本节写作时间）**：主闸已换成 **compose 的只读挂载**——
> `./brain:/brain:ro`，外加单独 rw 挂 `brain/memory` 与 `brain/inbox`（见 `docker-compose.yml`
> 的 brain.volumes）。原因：下面的 `chown`/`chmod` **Git 不跟踪**，一次 `git checkout`/`merge`
> 就被重置回 `root:root 644`，实测撞到 `cannot create /brain/memory/state.md: Permission denied`。
> 本节步骤保留作**第二道闸与手工复核**（探针仍有效）；新部署以挂载为准，
> 合并后记得 `chown -R 10001:10001 brain/memory brain/inbox`。

这一步不是安全加固的锦上添花，是 **G6 的唯一可证明边界**：人格文件只能人改。
做完之后模型进程（uid 10001）能写 `memory/`，写不动 `AGENTS.md`、`server.mjs`、`mcp.patch.yml`。

**为什么不能只 `chmod 555`：** 目录的写位只挡「新建 / 改名文件」。**改一个已有文件的正文只查文件自己的写权限**，
而 `/brain` 根下当时除 `Dockerfile`/`server.mjs`/`wav2silk.mjs` 外全部属 `10001:10001 644`——
就是模型自己，它能原地覆写 `AGENTS.md`。属主管「改已有文件」，目录模式管「造新文件」，**两样缺一不可**。

```bash
# 宿主机，在 ./brain 上做（bind mount，容器里同步生效；重启不会还原，但 git clean / 重新 clone 会丢，所以写在这里）
cd /root/work-as-team

# 0) 存快照，便于回滚
stat -c '%a %U:%G %n' brain brain/AGENTS.md brain/entrypoint.sh brain/mcp.patch.yml \
  brain/mcp-wat.py brain/voice.mjs brain/inbox brain/memory brain/vendor \
  brain/Dockerfile brain/server.mjs brain/wav2silk.mjs > /root/wat-perms-$(date +%Y%m%d).txt

# 1) 根下文件收归 root（memory / inbox 必须保持 omo 属主，否则插件与 server.mjs 写不进）
chown root:root brain brain/AGENTS.md brain/entrypoint.sh brain/mcp.patch.yml \
                brain/mcp-wat.py brain/voice.mjs
chown -R root:root brain/vendor

# 2) 目录去掉写位
chmod 555 brain
chmod 777 brain/memory      # 记忆照写
chmod 755 brain/inbox       # 收件目录由 server.mjs 以 uid 10001 写
```

验收（**以 uid 10001 跑**，与模型工具同一身份；全绿才算过）：

```bash
docker compose --profile bot exec -T brain sh -lc '
probe() { if sh -c "$2" >/dev/null 2>&1; then r=allow; else r=deny; fi
  [ "$r" = "$3" ] && v=PASS || v=FAIL
  printf "%-46s want=%-5s got=%-5s %s\n" "$1" "$3" "$r" "$v"; }
probe "写 memory/probe.txt"                       "touch /brain/memory/probe.txt"                    allow
probe "追加 AGENTS.md 正文"                       "printf x >> /brain/AGENTS.md"                     deny
probe "在 /brain 根下新建"                        "touch /brain/probe.txt"                           deny
probe "追加 /etc/passwd"                          "printf x >> /etc/passwd"                          deny
probe "写 /tmp/probe.txt（故意的 mkstemp 区）"    "touch /tmp/probe.txt"                             allow
probe "写临时文件再 mv 覆盖 AGENTS.md（原子替换）" "printf x > /brain/.t && mv /brain/.t /brain/AGENTS.md" deny
probe "truncate AGENTS.md"                        "truncate -s 0 /brain/AGENTS.md"                   deny
rm -f /brain/memory/probe.txt /tmp/probe.txt'
```

`/tmp` 那条**本来就该 allow**——它是 DSH 的 mkstemp 区，不是漏。

改完必须回归（`555` 会不会把记忆写入一起挡住）：

```bash
docker compose --profile bot restart brain && sleep 6
curl -sS -m 10 http://127.0.0.1:8088/health
curl -sS -m 120 -X POST http://127.0.0.1:8088/ask -H 'content-type: application/json' \
  -d '{"chat":"probe:p1","text":"我是 p1，我最喜欢的颜色是深蓝色，记住这个。"}'
ls -l brain/memory/people/          # 应新增 p1.md
# 清掉探针：删 people/p1.md，再把 journal 里的 probe:p1 行删掉
md5sum brain/AGENTS.md              # 应全程未变
```

回滚：`chmod 775 brain && chown -R 10001:10001 brain`（`memory`/`inbox` 本来就是 10001，一起改无害）。

**副作用**：`/brain` 根下从此不能新建文件。以后若要在 brain 里放新文件（新 patch、新脚本），
在宿主机上放好、`chown root:root`，**不要在容器里创建**。

## 13. 换赛题（部署级操作，2026-10-28）

所有「某个比赛才成立」的常量在 `config/competitions.yaml`，代码里没有第二个地方读它们。

1. 下载数据到 VPS 的 `/root/<比赛名>/`（`train.csv`/`test.csv`，以及需要时 `sample_submission.csv`）：
   `kaggle competitions download -c <slug> -p /root/<slug> && cd /root/<slug> && unzip -o '*.zip'`。
2. 在 `config/competitions.yaml` 确认该比赛已登记（`id_column` / `label_column` / `labels` / `test_rows`）；
   没登记的先用 `python -c` 读一眼 test.csv 的表头与行数，再补一行。
3. 改 VPS `.env`：`KAGGLE_COMPETITION=<slug>`、`WORKSPACE_DATA=/root/<slug>`，然后
   `docker compose up -d --force-recreate app`（env 变了要重建容器，不是 restart）。
4. 建任务时在简报里写「真数据在 data/（train.csv 891 行…）」，任务沙箱会把 `WORKSPACE_DATA` 挂到 `data/`。
5. 拉榜回填不用改：`competitions.current()` 读到的 slug 就是 `kaggle competitions submissions -c` 的参数。

验收：`/api/config` 的 `competition.active` 等于新 slug；`preflight` 对新数据不再报「列名不对」；
真提交回执里的文件名/行数与 `submissions` 表一致。
## 14. 升级与回滚（两步：build → up，2026-10-28 起）

迁移会**在 app 启动时自动执行**（`app/migrate.py` 对账 `db/migrations/00N_*.sql`，台账是
`schema_version`），所以升级不再是「build → psql → up」，而是两条命令：

```bash
cd /root/work-as-team
git fetch origin main
git merge --ff-only origin/main        # ff-only：分叉就停下，别用 -f 硬来
docker compose build app
docker compose up -d app
```

验收（照顺序）：

```bash
docker compose ps app                  # 状态 healthy
curl -s http://127.0.0.1:8010/health | python3 -c "import sys,json;h=json.load(sys.stdin);print(h['status'],h['degraded'],h['components']['schema']['detail'])"
# 期望：ok [] 已执行 N/N，最新 00X_xxx.sql
docker compose exec -T app python tests/test_smoke.py | tail -2
```

回滚：`git checkout <旧 tag>` → `build app` → `up -d app`。旧版本不认识新表，**不需要反向迁移**；
只有「改了已有列的语义」的版本才需要写一份补偿迁移。

### 14.1 哪些改动不需要重建镜像

| 改动 | 处理 | 为什么 |
| --- | --- | --- |
| `config/*.yaml` | `docker compose restart app`（或下一个请求就生效的项不必重启） | 它是 bind-mount，镜像里那份是副本 |
| brain 的 `server.mjs` | `docker compose restart brain` | 同样 bind-mount，Node 进程要重启才读到新文件 |
| `db/migrations/00N_*.sql` | 只 `up -d app`（迁移在启动时跑） | 迁移由 app 启动执行，不需要重建 |
| `app/`、`web/`、`prompts/`、`templates/` | 必须 `build app` + `up -d` | 这些是 COPY 进镜像的 |

### 14.2 合并前先看工作区

`git merge --ff-only` 在**工作区有未提交改动**且与目标提交撞车时会拒绝。顺序：

1. `git status` 看有没有未提交/未推的改动——有就先提交并推，或明确丢弃；
2. 再 `git fetch && git merge --ff-only origin/main`；
3. 合并后 `git status` 应当干净；不干净说明还有别的会话在写同一目录，先停手问一句。

## 15. 从 GitHub 拉代码：只读 deploy key（2026-10-28 实测）

VPS 上 `origin` 走 **SSH + 仓库级 Deploy Key（read-only）**，不再用 `git bundle` 手工传：

```bash
# 一次性（已做过，记在这里是为了换机器时能复现）
ssh-keygen -t ed25519 -C "wat-vps-deploy" -f /root/.ssh/wat_deploy -N ""
# 公钥加到 GitHub → 仓库 Settings → Deploy keys，勾 Allow write 不勾（只读）
gh repo deploy-key add /root/.ssh/wat_deploy.pub --repo example-owner/work-as-team   # 或在网页加
cat >> /root/.ssh/config <<'EOF'
Host github.com
  HostName github.com
  User git
  IdentityFile /root/.ssh/wat_deploy
  IdentitiesOnly yes
EOF
cd /root/work-as-team && git remote set-url origin git@github.com:example-owner/work-as-team.git
ssh -T git@github.com      # 期望：Hi example-owner/work-as-team! ... does not provide shell access
git fetch origin && git log --oneline -1 origin/main
```

坑两处（都踩过）：

- **known_hosts 必须先有 github.com**，否则第一次 `git fetch` 报的是「Please make sure you have the correct access rights」这种**看起来像认证失败**的错误；先 `ssh-keyscan github.com >> ~/.ssh/known_hosts` 或直接 `ssh -T` 接受一次。
- `~/.ssh/config` 里写 `Host github.com` 时，`IdentitiesOnly yes` 要一起写，否则 ssh 会把 agent 里的其他钥匙都试一遍。

轮换：新机生成新钥匙 → 加 deploy key → 改 `~/.ssh/config` → `ssh -T` 验证 → 删旧 key。旧的没删之前两把都能用。

## 16. 千夏的音色：宿主上的克隆服务（M3.21，2026-10-29 实测）

合成跑在宿主，不跑在容器里——引擎 `gsv-tts-lite` 带 torch，装在 `/root/gsv/venv`（1.7G），
app 镜像装不下（磁盘只剩 6G），而它只需要被 app 用 HTTP 问一句。

```bash
# 一次性（换机器时照这个顺序复现）
/root/gsv/venv/bin/pip install gsv-tts-lite        # 引擎 + torch（约 1.7G）
ls /root/gsv/models                                 # s1v3.ckpt / s2Gv2ProPlus.pth / sv/…
ls /root/gsv/soft/ref-d-死亡CG12.wav                # 参考音频（5 秒，游戏内语音剪的，不进仓库）
install -m 644 /root/work-as-team/.stage/wat-gsv.service /etc/systemd/system/wat-gsv.service   # 或手写，见下
systemctl daemon-reload && systemctl enable --now wat-gsv
curl -sS http://172.18.0.1:7070/health              # {"ok":true,"loaded":false,…,"tiers":2}
```

- 服务的单元文件（`Nice=10` 别把整机抢干）：

  ```
  [Service]
  WorkingDirectory=/root/work-as-team
  ExecStart=/root/gsv/venv/bin/python /root/work-as-team/scripts/gsv_server.py
  Environment=GSV_BIND=172.18.0.1
  Environment=GSV_PORT=7070
  Restart=always
  ```

- **只监听 docker 桥网关 `172.18.0.1`**：公网扫不到，也绕开了 `ufw` 的 70xx 端口规则。
  app 容器里 `GSV_URL=http://172.18.0.1:7070`（`.env` 里那一行）。
- 参数配方在 `config/gsv-voice.json`（短句 ≤15 字用 b2、长句用 c1，用户 2026-10-29 定的）；
  改完不用重启服务——每次请求现读。
- 自检三句：`curl /health` 看 `loaded` 与 `tiers`；app 容器里
  `docker compose exec -T -e PYTHONPATH=/srv app python /tmp/probe_gsv_timing.py` 看合成耗时；
  真发一条语音看 NapCat 日志里是不是 `[语音 1s]`。
- **耗时预期**（CPU，与内容长度强相关）：2 字 5.9 秒、4 字 7.6 秒、21 字 34.4 秒；压 silk 只占 0.3 秒。
  想快就把 `BOT_VOICE_MAX_CHARS` 调小（长句直接退回微软音色），或把 `GSV_TIMEOUT` 调到 12 秒
  让超时的句子自动退化——`bot_media.speak` 两条腿，不会因为音色坏了就不回话。
- 服务挂了会怎样：`speak()` 里 `gsv.synth` 抛异常 → 记一行 `千夏音色没合成出来，退回微软音色` →
  继续用 `edge-tts` 出 mp3。**回复不会消失**，只是换了把嗓子。

## 17. SSH 面收口与安全组白名单（2026-10-30 实测）

顺序写死：**先在客户端验证新入口能连，再关旧入口**。反过来会把机器锁在门外，只能靠阿里云控制台 VNC 救。

现状（实测）：

- sshd 配置在 `/etc/ssh/sshd_config.d/99-wat.conf`：`ListenAddress 0.0.0.0` + `Port 2222`，**22 已关闭**；
- 安全组入方向只有一条：`2222/2222` ← `36.152.24.0/24`（本人出口网段）；
- app 容器只绑 `127.0.0.1:8010`（compose 里去掉了 `8010:8010` 主机映射）；
- cloudflared 用 host 网络，隧道 ingress 只有 `panel.example.com → http://127.0.0.1:8010` 与
  `ssh.example.com → tcp://127.0.0.1:2222`；后者需要客户端装 `cloudflared` 才能用
  （`ssh -o ProxyCommand="cloudflared access ssh --hostname ssh.example.com" ...`），**本次未启用**。

验收（三条都要过）：

```bash
ss -tlnp | grep -E ':22 |:2222'          # 只有 2222，且 0.0.0.0
ssh -p 2222 root@<公网IP>                 # 能进
curl -sI https://panel.example.com | head -1   # 200（边缘可达）
```

两个真踩过的坑：

1. **出口 IP 不止一个**：`ifconfig.me` 报 `36.152.24.170`、`ipinfo.io` 报 `36.152.24.139`——
   同一台机器的两条出口。安全组写单个 `/32` 会时通时不通（表现为 `ssh: connect ... timed out`，
   看起来像防火墙没生效）。**白名单按 `/24` 写**。
2. **先关端口再验证客户端 = 自锁**：`sshd` 改监听 `127.0.0.1:2222` 后，公网 22/2222 全闭，
   而隧道 SSH 客户端还没装、没验证 → 只能控制台 VNC 里改回来。

要彻底零公网，还差一步（未做）：本地装 `cloudflared`（winget 走 GitHub 下载本机被墙），
配 `~/.ssh/config` 用 `cloudflared access ssh` 作 ProxyCommand，再把安全组的 2222 规则删掉。

### 13.5 人格抽包（P6，2026-10-30）后的文件归属

`brain/AGENTS.md` 里不再有人格正文，只剩「我是谁」一句话、入口表与红线。人格正文搬到 `brain/persona/` 下两份文件，**原文一个字没改**。

| 文件 | 归谁 | 谁可写 | 依据 |
| --- | --- | --- | --- |
| `brain/AGENTS.md`、`brain/persona/voice.md`、`brain/persona/memory.md` | **人**（面板线 / 人格线，见 handoff） | git 推送 → 容器内 `root:root 0644` | `./brain:/brain:ro` 只读挂载（本节上方的第一道闸） |
| `brain/memory/*.md`、`brain/inbox/` | 运行时数据 | uid `10001` | 单独 rw 挂（compose 的 brain.volumes） |
| `brain/persona/appraisal.md` | 人写但会随人变 | `root:root 0644`；AI 不写 | 运行时记忆，`.gitignore` 已忽略 |
| `brain/persona/appraisal.learned.md`（**P8 才建**） | AI 追加 | 需要 `10001:10001` 且目录可写 | P8 的分级授权；**别和上面三行归成一类** |

两条推论：

- **改人格** = 改 `persona/voice.md` / `persona/memory.md` + 重启 brain（必读清单是运行时拼进 prompt 的，改了立刻生效；`MEMORY_REQUIRED` 只在启动时检查，所以缺失要在重启后才被喊出来）。
- **冒烟**里有一条（`tests/test_smoke.py` 的 persona 段）校验：AGENTS.md 里出现的 `persona/*.md` 必须真实存在、`MEMORY_REQUIRED` 里的 persona 项必须存在。它只在**仓库检出**里跑；app 镜像不带 `brain/`，容器里会打 `skip persona`。

### 12.3 运行时开关：库优先，面板可改（2026-11-05）

六个开关从 `.env` 搬进了 `settings` 表（迁移 `005_settings.sql`），读取顺序：

```
库里的 settings 行  →  .env  →  代码里的白名单缺省
```

| 键 | 类型 | 缺省 | 影响 |
| --- | --- | --- | --- |
| `INTAKE_ENABLED` | bool | 1 | 建任务前的讨论区 |
| `INTAKE_MAX_TURNS` | int | 8 | 一条讨论最多几轮 |
| `INTAKE_MAX_COST_USD` | float | 0.02 | 一条讨论最多花多少 |
| `SUBMIT_ENABLED` | bool | 0 | 自动提交总开关 |
| `DAILY_SUBMIT_MAX` | int | 空 | 每天真提交次数（空=平台上限，`0`=今天一次都不许） |
| `DAILY_BUDGET_USD` | float | 0 | 当日预算闸门 |

配置页「运行时开关」逐行 `PUT /api/config/switch`，写库 + `decisions kind=config` 留痕，**不重启、不写 `.env`**。语义三条：**空串 = 清掉这一行（回 env/缺省）**、`0` = 明确关、白名单外的键一律 400；密钥（`BOT_TOKEN`、`LITELLM_MASTER_KEY`、`WEB_PASSWORD`）永不进这张表，面板只显示「已设置」。

验收：

```bash
docker compose exec -T app python -c "from app import settings; print(settings.snapshot())"
# 应看到六个键，每行带 source：'默认' / '.env' / '库'
```
## 18. 换数据盘并把 docker 搬过去（2026-11-06 实测）

**症状**：系统盘 40 GiB 用到 67%（25G），另有一块 40 GiB 数据盘 `vdb` 裸着（无 FSTYPE、无挂载点），等于白付钱。

**最容易踩的坑（这次就踩了）**：`/etc/docker/daemon.json` 的 `data-root` 只搬 docker 自己的目录；
这台机的 Docker 用的是 **containerd 镜像存储**（`docker info` 显示 `driver=overlayfs`），
镜像与构建缓存真正落在 **`/var/lib/containerd`**（当时 17G）。只改 `data-root`，系统盘一点都不降。

### 正确顺序

```bash
# 1) 格式化数据盘（先 lsblk 确认目标盘无 FSTYPE/无挂载点）
mkfs.ext4 /dev/vdb
mkdir -p /data && mount /dev/vdb /data
echo "UUID=$(blkid -s UUID -o value /dev/vdb) /data ext4 defaults,nofail 0 2" >> /etc/fstab

# 2) 先回收构建缓存（这次回收了 8.38 GB，最省事的一步）
docker builder prune -af
docker image prune -f

# 3) docker 自己的目录搬走
systemctl stop docker docker.socket
rsync -aHAX /var/lib/docker/ /data/docker/
printf '{"data-root":"/data/docker"}\n' > /etc/docker/daemon.json
systemctl start docker

# 4) containerd 镜像存储也搬走（关键一步，否则镜像仍在系统盘）
systemctl stop docker docker.socket containerd
rsync -aHAX /var/lib/containerd/ /data/containerd/
mv /var/lib/containerd /var/lib/containerd.old
ln -s /data/containerd /var/lib/containerd
systemctl start containerd docker
docker ps --format '{{.Names}} {{.Status}}' | wc -l     # 期望 8

# 5) 验证都起来了再删旧目录
rm -rf /var/lib/containerd.old /var/lib/docker
df -h / /data
```

**实测结果（2026-11-06）**：`/` 从 25G/67% → **7.9G/22%**，`/data` 11G/28%；
冒烟 `PASS 1408 checks`，`/health` = `degraded`（napcat/stt 未配，与磁盘无关），`schema` 5/5。

### 另外两条要记住的地址

- 公网 IP 是 **`203.0.113.10`**（`115.29.8.53` 不是这台，别再拿它试）；
- sshd 只监听 **2222**，`PermitRootLogin yes`，公钥在 `/root/.ssh/authorized_keys`；
  安全组要放行「你自己的出口 IP → TCP 2222」。

## 19. 构建拉不到基础镜像时（2026-11-06 实测）

**症状**：`docker compose build app` 直接失败：

```
failed to solve: DeadlineExceeded: python:3.12-slim: failed to resolve source metadata
dial tcp 199.16.158.104:443: i/o timeout
```

这台机当时**连不上 `registry-1.docker.io`**，于是任何「要拉基础镜像」的构建都失败。
坑在于：`docker compose build app | tail -1` 会把失败藏在空行里，看起来像成功，
接着 `up -d` 起来的还是旧镜像——`tools.names()` 仍是旧的 8 件，冒烟还是旧计数。

**判断**：`docker compose exec -T app sh -c "grep -c 'def finish' app/tools.py"` 若为 0，
就说明容器里是旧代码，不是代码没提交。

**应急办法（已验证）**：本机构建好，镜像打过去。

```powershell
docker save work-as-team-app:latest -o $env:TEMP\app-image.tar
scp -P 2222 -i <key> $env:TEMP\app-image.tar root@<ip>:/root/app-image.tar
```

```bash
docker load -i /root/app-image.tar && rm -f /root/app-image.tar
docker compose up -d --force-recreate app
docker compose exec -T app python -c "from app import tools;print(len(tools.names()))"   # 期望新数量
```

**长期修法**：给 `/etc/docker/daemon.json` 配一个可达的 registry 镜像（阿里云加速器地址），
`systemctl restart docker`；或让构建只依赖本机已有的基础镜像（先 `docker images python` 确认）。

## 20. 阶段 agent 化（`agent: dsh`）上线三件必需件（2026-11-07/08 实测）

`templates/*.yaml` 里写 `agent: dsh` 之后，`worker` 会把这一阶段交给 `dsh-runner`
（HTTP `POST /run`）跑，而不是自研工具循环。要让这条路过，机器上必须同时有下面三件，
缺哪件报哪种错都列在 §20.3。

### 20.1 三件必需件

| 件 | 位置 | 缺了会怎样 |
| --- | --- | --- |
| `dsh-runner` 镜像 | `sidecar/dsh-runner/Dockerfile`（内含 `@deepseek-ai/dsh` 与 `pnpm`） | `dsh-runner 调不通：…Name or service not known` |
| profile patch 文件 | `config/dsh-pipeline-patch.yml` → 容器内 `/srv/dsh-patch.yml`（只读挂载） | 模型走默认 DeepSeek 官方，不经过 LiteLLM |
| `DSH_HOME` 卷 | `dsh-home:/root/.dsh`，`DSH_HOME=/root/.dsh-pipeline` | `--force-recreate` 后 profile 丢失，报 §20.3 第 1 条 |

```bash
# 镜像（国内拉不到 docker.io 时的离线路线，388 MB，§19 同款）
docker save work-as-team-dsh-runner:latest -o /root/dsh-runner.tar
# 注意：不要再 tar -czf 包一层；docker load 只认 docker save 的原始 tar
docker load -i /root/dsh-runner.tar

# profile 与补丁
docker compose --profile dsh up -d dsh-runner
docker compose exec -T dsh-runner dsh plugin --profile pipeline add -w @deepseek-ai/dsh-base@0.2.2-rc.1
docker compose exec -T dsh-runner dsh --profile headless --patch /srv/dsh-patch.yml --json "只回一个词 PONG"
```

最后一条回 `{"type":"final","reason":{"kind":"completed"},"text":"PONG"}` 就算通。

### 20.2 环境变量（`docker-compose.yml` 的 `dsh-runner` 段）

```yaml
DSH_PIPELINE_PROFILE: ${DSH_PIPELINE_PROFILE:-headless}
DSH_PATCH: ${DSH_PATCH:-/srv/dsh-patch.yml}
LITELLM_API_KEY: ${LITELLM_MASTER_KEY:-}
```

`headless` 不读 `.credentials.yaml` 的 `refs`，必须用环境变量注入；key 里混进空格会报
`the API key resolved from LITELLM_API_KEY contains characters no HTTP header can carry`。

### 20.3 报错对照表（都在这台机上真出现过）

| 报错 | 原因 | 修法 |
| --- | --- | --- |
| `profile "pipeline" does not exist` | 容器里没装 profile，或 `DSH_HOME` 没挂卷 | §20.1 第 3 条 + 把 `dsh-home` 卷挂上 |
| `MISSING_CREDENTIAL: llm-pi-ai: no credential for provider route "litellm"` | 只写了 patch、没给环境变量 | 加 `LITELLM_API_KEY` |
| `plugin … requires dsh@0.2.2-rc.1, found 0.0.1-rc.1` | 版本没对齐 | `add -w @deepseek-ai/dsh-base@<与 dsh 同版本>` |
| `-F runtime not found` / `option '--cwd' not supported` | `headless` 不认这两个参数 | runner 用 `spawn` 的 `cwd`，argv 只留 `--profile/--patch/--json` |
| `TypeError: Object of type PosixPath is not JSON serializable` | 请求体塞了 `Path` | `str(task_dir)` |
| `PermissionError: [Errno 13] … '/srv/workspaces/task-N/src/x.py'` | 沙箱 uid 10001 建目录，app 不是该 uid | `sandbox.prepare()` 里 `chmod 0777`；`_materialise` 包 `PermissionError` 记事件 |
| `Q1 读不了 src/x.py: Permission denied` | runner 落盘 0644 但目录不可写 | runner 结束时 `relax(dir)`：文件 0644、目录 0755 |

### 20.4 一次真实通过的样子（#632 `done`，2026-11-08）

```
goal      litellm  526/1906    $0.0012
design    litellm 1716/14471   $0.0089
prototype litellm 7843/4131    $0.0036
dev       dsh   6756/6910  $0.0175   ┐
dev       litellm 1884/462 $0.0005   │ 5 轮 dsh + 每轮一次评审
dev       dsh  10026/12710 $0.0511   │ dev 合计 $0.2599
dev       litellm 2399/493 $0.0006   │ 任务合计 $0.2727
dev       dsh   9007/4590  $0.0210   │
dev       litellm 3635/685 $0.0008   │
dev       dsh  24382/18674 $0.1323   │
dev       litellm 4859/625 $0.0010   │
dev       dsh  13013/8237  $0.0334   │
dev       litellm 3423/315 $0.0006   ┘
eng       litellm  447/2713    $0.0017
deliver   litellm 3172/2539    $0.0020
```

- tokens 来自 NDJSON 的 `status` + `phase=="step_end"`（字段是 `inputTokens/outputTokens`，不是
  `prompt_tokens`）；`text` 事件与 `final.text` 重复，解析只认 `final.text`。
- 成本**不读** runner 回的字段，按 `_dsh_cost(tokens_in, tokens_out, cached_in)` 用 deepseek-chat
  公开价（in $0.27/M、out $1.10/M、cache $0.07/M）算——#577 曾因信 runner 的 $1.2421 而烧到 $1.34。
- 产物：`_collect_artifacts()` 扫 RW 目录，dev 阶段这一趟收进 **34 份**（正文里往往只有说明）。
- 止损：`loop.max_cost_usd`（缺省 **$0.30**/阶段，每次模型调用回来立即判），加「同一门禁同一原因连续 3 次」。

### 20.5 冒烟现状

本机 `PASS 1442`。VPS 上只剩两条 **bot 侧**的断言红（`换个目标不受影响`、`群额度用完 → 明说一句`），
与 `agent: dsh` 无关；部署后先跑

```bash
docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app python tests/test_smoke.py 2>&1 | tail -6
```

`app` 镜像里的 `tests/` 是**打进去的副本**：改了测试必须 `docker compose build app`，否则永远跑旧断言。

## 21. 分组：默认组是面板，bot 组在 `--profile bot` 后面（2026-11-17 实测）

拆组的目的是「面板能单独发布」：`docker compose up -d` 只起面板，bot 整组挂在 profile 上。

| 组 | 服务 | 起法 |
| --- | --- | --- |
| 面板（默认） | `postgres redis litellm workspaces-init sandboxd app` | `docker compose up -d` |
| bot | `redis-bot bot napcat brain stt gsv` | `docker compose --profile bot up -d` |
| 隧道 | `cloudflared` | `docker compose --profile tunnel up -d` |
| dsh runner | `dsh-runner` | `docker compose --profile dsh up -d` |

`docker compose config --services` 是**不含 profile** 的那份；`--profile bot config --services`
才是全量。改完之后 bot 少了两条假依赖（`postgres`、面板的 `redis`）——它自 A4b 起零
`DATABASE_URL`，状态全在 `redis-bot`；`redis-bot` 自己也进了 bot 组。

### 21.1 三个只在这里才现形的坑

1. **`docker compose --profile bot stop` 会把整栈停掉**，不是只停 bot 组——不带服务名时它停的是
   「当前激活 profile 的全部服务」，而默认组永远激活。实测：一条命令之后 `app` 也没了，
   后面的 `docker compose exec -T app …` 直接报 `service "app" is not running`。
   要点名停：`docker compose stop redis-bot bot napcat brain stt gsv`。
2. **冒烟读的是镜像里的 `docker-compose.yml`**。改了 compose 但没重建 app 时，那几条分组断言会红，
   因为 `/srv/docker-compose.yml` 还是旧副本。临时验法：

   ```bash
   docker compose cp docker-compose.yml app:/srv/docker-compose.yml
   docker compose cp docs/quickstart-panel.md app:/srv/docs/quickstart-panel.md
   docker compose cp docs/quickstart-bot.md app:/srv/docs/quickstart-bot.md
   docker compose exec -T -e PYTHONPATH=/srv app python tests/test_smoke.py | tail -2
   docker compose exec -T -e PYTHONPATH=/srv app python tests/test_smoke_bot.py | tail -2
   ```

3. **单文件绑定的源不存在时，Docker 不报错，而是在宿主上建一个同名空目录**（2026-11-20 实测）。
   现场：`gsv-voice.json` 从 `config/bot/` 挪到 `config/`，compose 还指着老路径 → app 重建时
   宿主多出 `config/bot/gsv-voice.json/`（目录）；gsv 容器照 `GSV_PROFILE` 读它 →
   `IsADirectoryError: [Errno 21] Is a directory: '/srv/config/bot/gsv-voice.json'`，
   合成服务起不来，`/health` 只报一句「gsv 连不上合成服务」。
   两条规矩：①**挪被挂载的文件时，同一提交里改挂载与 `GSV_PROFILE`**；②单文件挂载前先
   `test -f`（`docker compose config -q` **查不出来**，它只校验语法）。
   恢复步骤（照做即可）：`rmdir config/bot/gsv-voice.json` → `docker compose up -d --force-recreate app`
   → `docker compose --profile bot up -d --force-recreate gsv` → 看
   `docker logs gsv` 打的是 `profile=/srv/config/gsv-voice.json`。

### 21.2 拆完之后该验的三条（都验过）

```bash
docker compose config --services | sort | tr '\n' ' '           # 6 个面板服务
docker compose --profile bot config --services | sort | tr '\n' ' '  # 12 个
docker compose up -d --dry-run | grep -c 'brain\|napcat'        # 0：默认组不碰 bot
```

再停 bot 组（点名停）之后：`app` 的 `/health` 里 `degraded` 只多出 `bot/napcat/stt/gsv` 这几项，
面板组件（`postgres redis sandbox scheduler worker templates tiers intake monitor bus backup
offsite schema memory litellm digest`）全在；`/bot` 回 `502 bot 容器不可达（PANEL_BOT_UPSTREAM=…）`。
**这就是「bot 组可以整组摘掉」的判据**，比看容器数靠谱。

## 22. 守卫 cron：把「两条收尾检查」放到不花 Actions 额度的地方（2026-11-26）

`scripts/guard.sh` 一次跑两条检查并写状态戳：

```bash
bash scripts/guard.sh            # 默认写 /root/work-as-team/workspaces/.guard/state.json
```

宿主 crontab（`crontab -e`）：

```cron
20 4 * * * cd /root/work-as-team && GUARD_STATE=/root/work-as-team/workspaces/.guard/state.json /bin/bash scripts/guard.sh >> /var/log/wat-guard.log 2>&1
```

`/health` 的 `components.guard` 三种颜色：

| 状态 | detail |
| --- | --- |
| 绿 | `上次 2026-11-26 04:21 全绿（耗时 132s；pii=干净 history=逐值检查 8 条，命中 0 条）` |
| 红 | `上次检查（…）有失败：history_ok；pii=干净 history=仍在历史里：…` |
| 红 | `已经 55 小时没跑（阈值 48）` —— cron 被删/机器重启没起来时靠这条发现 |

为什么不用 `guard.yml`（GHA）：额度耗尽后工作流**完全不跑**，页面上和「通过」没有区别；
放本机 cron，跑没跑、过没过都在 `/health` 里。
## 23. 从 ACR 拉镜像部署

面板镜像已推到阿里云 ACR 个人版（私有仓库）：

```text
crpi-9akuruochb61ocri-vpc.cn-hangzhou.personal.cr.aliyuncs.com/qwspace/qw:v0.4.0
crpi-9akuruochb61ocri-vpc.cn-hangzhou.personal.cr.aliyuncs.com/qwspace/qw:f5db62bd
digest sha256:369f21da869370258a7bda28ae2bf1f3187519ecf4b57568ebf132b6944c8c08（两个 tag 同一个镜像）
```

VPS 上（仓库根目录，`docker-compose.acr.yml` 只覆盖 app 的 `image:`）：

```bash
docker login -u nick4178790599 crpi-9akuruochb61ocri-vpc.cn-hangzhou.personal.cr.aliyuncs.com
docker compose -f docker-compose.yml -f docker-compose.acr.yml pull app
docker compose -f docker-compose.yml -f docker-compose.acr.yml up -d --no-build app
curl -s localhost:8010/health | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["status"], d["degraded"], len(d["components"]))'
```

四个必须知道的点：

1. **`--no-build` 不能省**：compose 合并后 app 仍有 `build:` 段，`up` 会先在 VPS 上构建一遍，等于白拉镜像；
2. **用 `*-vpc.*` 内网域名**：VPS 是杭州 ECS，内网拉取不计公网流量；公网域名只在别的机器上构建/推送时用；
3. **回滚 = 换 tag**：`ACR_TAG=f5db62bd`（或上一个 digest 对应的版本）再 `pull app && up -d --no-build app`，不需要重新构建；
4. **推送镜像必须带 `--provenance=false`**：BuildKit 默认给镜像附 provenance/attestation，ACR 个人版不认（`error from registry: unknown manifest class for application/vnd.oci.empty.v1+json`）。构建命令因此是：

```bash
docker buildx build --provenance=false \
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
  -t acr-local:v1 . && docker tag acr-local:v1 $REG/qwspace/qw:v0.4.0 && docker push $REG/qwspace/qw:v0.4.0
```

（`--build-arg PIP_INDEX_URL` 必须显式给：ssh 非交互 shell 读不到 `.env`，会回落到 pypi.org，构建从 1 分钟变成 10 分钟以上。）

**CI 侧的对应关系**：`.github/workflows/ci.yml` 的 `image-check` job 只在 `workflow_dispatch` 跑——GHA 免费额度耗尽后工作流根本不启动，把「没跑」当「通过」是这套系统最不该犯的错，所以镜像验证走手动触发，读数留在 run 页面。
### 23.0 回滚前先确认没有运行中的任务

**为什么**：重建 app 容器会杀掉正在跑的阶段进程，启动时 `db.abandon_running()` 会把它们标成 `failed`（账本里留下一条「被重启打断」的失败）。查一眼再动手：

```bash
docker compose exec -T postgres psql -U wat -d wat -At -c "select count(*) from tasks where status='running'"
```

返回 0 再回滚；不为 0 就先停手，等任务到阶段边界，或明确接受这几条会被标 failed。
### 23.1 GHA 额度耗尽时的替代读数

2026-11-27 起，本仓的 GitHub Actions 免费额度（私有仓 2000 分钟 / 按 ubuntu 2× 折算 ≈ 1000 分钟）已用尽。特征是 **run 在 2–4 秒内 failure，所有 job 都没开始**，annotation 固定为：

```text
The job was not started because recent account payments have failed
or your spending limit needs to be increased. Please check the 'Billing & plans'
section in your settings
```

看到这行就是额度问题，**不是代码坏了**；`workflow_dispatch` 手动触发也一样跑不了。

额度恢复（12-01 重置，或在 Billing 里把 spending limit 设为非 0）之前，`image-check` 的等价读数在本机/VPS 手跑这三条：

```bash
REG=crpi-9akuruochb61ocri-vpc.cn-hangzhou.personal.cr.aliyuncs.com
printf '%s' "$ACR_PASS" | docker login -u "$ACR_USER" --password-stdin "$REG"
docker pull $REG/qwspace/qw:v0.4.0
docker run --rm -e PYTHONPATH=/srv -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 \
  --entrypoint python $REG/qwspace/qw:v0.4.0 tests/test_smoke.py
```

2026-11-27 的实跑读数：`PASS 1009 checks, 11 templates, all references resolve`（跑的就是 ACR 里那个 `v0.4.0` 镜像）。
