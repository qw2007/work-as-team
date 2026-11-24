# M4 日常运营：备份、日志、更新

这份文档只写**在服务器上真的敲过的命令**。所有路径以 `/root/work-as-team` 为准。

## 1. 备份（每天 03:15 自动跑）

脚本：`scripts/backup.sh`（仓库里，随代码走）。

- 数据库：`pg_dump -Fc` 到 `/root/backups/wat-<时间戳>.dump`（custom format，可只恢复一张表）
- 配置：`.env`、`docker-compose.yml`、`config/`、`docs/`、`prompts/`、`templates/` 打成 `config-<时间戳>.tgz`
- 工作区：默认不备（`workspaces/` 随任务增长），需要时 `INCLUDE_WORKSPACES=1 scripts/backup.sh`
- 保留：最近 14 份（`KEEP=30` 可改）
- 权限：备份文件 `600`——**`.env` 里有 API Key 和登录口令**

安装（一次性，已装在当前 VPS）：

```bash
chmod +x /root/work-as-team/scripts/backup.sh
cat >/etc/cron.d/wat-backup <<'EOF'
15 3 * * * root /root/work-as-team/scripts/backup.sh >> /var/log/wat-backup.log 2>&1
EOF
chmod 644 /etc/cron.d/wat-backup
```

手动跑一次并检查：

```bash
/root/work-as-team/scripts/backup.sh
ls -lh /root/backups | tail -5
pg_restore --list /root/backups/wat-*.dump | head    # 能列出目录就说明 dump 完好
```

### 恢复数据库

**恢复会覆盖同名表。** 先确认备份文件，再把 app 停掉（worker 是 app 进程里的线程，停 app 才停得住它）：

```bash
cd /root/work-as-team
docker compose stop app
docker compose exec -T postgres pg_restore -U wat -d wat --clean --if-exists < /root/backups/wat-<时间戳>.dump
docker compose up -d app
```

### 恢复配置

```bash
cd /root/work-as-team
tar -xzf /root/backups/config-<时间戳>.tgz -C .
docker compose up -d --force-recreate app   # .env 变了必须重建容器
```

### 恢复演练记录（2026-10-25 真做过一次）

`ash
# 临时库恢复，不碰生产
docker compose exec -T postgres psql -U wat -d postgres -c "create database wat_restore_test owner wat;"
docker compose exec -T postgres pg_restore -U wat -d wat_restore_test --no-owner < /root/backups/wat-<时间戳>.dump
# 对行数：tasks/events/runs/decisions/schedules/cancels
`

结果：tasks 6=6、runs 54=54、decisions 47=47、cancels 2=2、schedules 0=0；
events 生产 464 / 恢复 463 —— 差的 1 条是备份之后新产生的，属预期。
配置包解压后 .env 与服务器逐字节相同。测完删掉临时库。

## 2. 日志

- `docker compose logs -f app` / `litellm` / `postgres`，按服务看。
- 旋转：`docker-compose.yml` 里 app / litellm / postgres / redis 已配 `json-file max-size=10m max-file=3`
  （一改生效于容器重建；NapCat 没配，它的日志很小，重启还要扫码，不值得为它重建）。
- 宿主 systemd 服务：`journalctl -u cloudflared -n 100 --no-pager`。
- 备份任务输出：`/var/log/wat-backup.log`。

## 3. 更新代码（本仓库两个远端）

```bash
cd /root/work-as-team
git pull                     # 服务器上 origin 指向 GitHub（见 docs/deploy-vps.md 第 10 节）
docker compose build app
docker compose up -d --force-recreate app
docker compose exec -T app python tests/test_smoke.py   # 应 PASS
curl -s localhost:8010/health | head -c 200
```

注意事项：

- **`tests/` 打进镜像**：改了测试也要重建镜像，否则跑的是旧测试。
- **该重建谁**：只改 `app/`、`web/`、`tests/`、`config/`、`prompts/`、`templates/` → 重建 app；
  改 `config/litellm.yaml` 或 `.env` → `up -d --force-recreate litellm`；改 `docker-compose.yml` 的挂载/端口 → 对应服务重建。
- **别重建 napcat**：登录态在容器里，重建等于重新扫码。它的配置在容器内
  `/app/napcat/config/onebot11_<QQ号>.json`，要改也是 exec 进去改再重启。
- 更新完先跑冒烟再跑真任务；真任务花真钱。

## 4. 巡检（每周一分钟）

```bash
cd /root/work-as-team
docker compose ps                       # 4 容器 healthy；napcat 视需要
curl -s localhost:8010/health | python3 -m json.tool | head -30
ls -lh /root/backups | tail -3          # 备份在长
df -h / | tail -1                       # 磁盘 > 80% 要处理
docker compose exec -T postgres psql -U wat -d wat -c "select count(*), max(ts) from events"
```

## 5. 停机与释放

- 只停栈：`docker compose --profile bot stop`（**同时保 NapCat 登录态**：`restart` 会丢，`stop → start` 也会丢，重建更会）。
- 释放机器前：先跑一次 `INCLUDE_WORKSPACES=1 scripts/backup.sh`，把 `/root/backups` 拷回本机。
- 阿里云按量付费实例释放后**公网 IP 会变**；域名走 Tunnel，不受影响。

## 6. 异地备份（OSS，30 天保留）

本地备份和数据在同一块盘上；机器释放或盘坏，备份跟着没。这一节把 `/root/backups` 往 OSS 放一份。

### 6.1 控制台一次性准备（约 5 分钟）

1. OSS → 创建 Bucket：名称如 `wat-backup-xxxx`、地域**华东 1（杭州）**（与 ECS 同地域，走内网免费不计流量）、
   存储类型「标准」、读写权限「私有」、不开静态网站/CDN。
2. RAM 控制台 → 用户 → 创建用户（访问方式勾 **OpenAPI 调用**）→ 记下 `AccessKeyId` / `AccessKeySecret`（Secret 只显示一次）。
3. 给这个用户建**自定义策略**（JSON 粘贴进去，替换 bucket 名），再授权给它：

```json
{
  "Version": "1",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["oss:PutObject", "oss:GetObject", "oss:ListObjects", "oss:DeleteObject"],
    "Resource": ["acs:oss:*:*:wat-backup-xxxx", "acs:oss:*:*:wat-backup-xxxx/*"]
  }]
}
```

### 6.2 服务器上配置（一次）

`setup-offsite.sh` 会写 `/root/.ossutilconfig`（600）、试传一个探针文件验证权限、并往
`/etc/cron.d/wat-backup` 追加 03:30 的同步任务。凭据只在这条命令里出现一次：

```bash
cd /root/work-as-team
scripts/setup-offsite.sh wat-backup-xxxx oss-cn-hangzhou-internal.aliyuncs.com <AccessKeyId> <AccessKeySecret>
```

注意 endpoint 必须用 **`-internal`** 的内网地址（同地域走内网，不花公网流量钱）。

### 6.3 验证

```bash
BUCKET=wat-backup-xxxx scripts/offsite-backup.sh      # 手动跑一次
BUCKET=wat-backup-xxxx /usr/local/bin/ossutil ls oss://wat-backup-xxxx/wat/ | head
cat /var/log/wat-backup.log                           # 看 03:15 与 03:30 两段
```

### 6.4 实测记录（2026-10-25，wat-backup-<你的bucket>）

- bucket `wat-backup-<你的bucket>`（华东 1 杭州，私有，服务端加密 OSS 完全托管）；RAM 子账号 `wat-backup`，只授
  `oss:PutObject/GetObject/ListObjects/DeleteObject` 于该 bucket。
- `setup-offsite.sh` 一次通过：探针文件上传删除成功，`/root/.ossutilconfig` 为 600。
- 手动同步：2 个对象（`config-*.tgz` 82 KB、`wat-*.dump` 251 KB），`ossutil ls oss://wat-backup-<你的bucket>/wat/` 可见。
- cron 两行：`15 3` 本地备份 → `30 3` 传 OSS（都在 `/etc/cron.d/wat-backup`）。
- 失败路径：用不存在的 bucket 跑，脚本 `exit=1`，错误进 `/tmp/offsite-fail.log`；cron 里它会进
  `/var/log/wat-backup.log`，不会静默成功。

远端保留 30 天（`KEEP_DAYS` 可改）；要恢复时把远端文件 `ossutil cp oss://.../wat-xxxx.dump /root/backups/` 拉回来，
再按上面第 1 节的恢复步骤走。
