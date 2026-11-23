# 只跑面板：从拿到仓库到 `/` 打开（约 15 分钟）

这份路径**不启 bot**。面板是默认组，`docker compose up -d` 拉的就是它：
`postgres / redis / litellm / workspaces-init / sandboxd / app`。
bot 那一组（`redis-bot / bot / napcat / brain / stt / gsv`）在 `--profile bot` 里，这里一条都不会起。

---

## 0. 前提

- Docker 24+ 与 Compose v2（`docker compose version` 有输出）
- 4 GB 内存、20 GB 空闲磁盘（真跑任务还要能拉 800 MB 的 agent 镜像）
- Linux 宿主最省事；Windows 用 Docker Desktop 也能跑，但 `DOCKER_GID` 要给对

## 1. 落地仓库与 `.env`

```bash
git clone <repo> work-as-team && cd work-as-team
cp .env.example .env
```

**只有两个变量是硬性要求**，其余留空即可跑起来：

```ini
POSTGRES_PASSWORD=<随机串>      # compose 里是 ${POSTGRES_PASSWORD:?…}
LITELLM_MASTER_KEY=sk-<随机串>   # 同上
```

生成：`python -c "import secrets;print(secrets.token_urlsafe(24))"`

端口冲突就把 `APP_PORT`（默认 8010）、`POSTGRES_PORT`、`REDIS_PORT`、`LITELLM_PORT` 改掉。

## 2. 起默认组

```bash
docker compose up -d
docker compose ps          # 六个服务，app 与 sandboxd 应为 healthy
```

**别用 `--profile panel`**：面板组就是「不带 profile 的默认组」，显式传一个不存在的 profile 只会
报错。将来真拆仓时才可能给它起名字。

## 3. 建 agent 镜像（第一次跑任务前）

`AGENT_IMAGE` 那个镜像**不是** compose 服务，得手动建一次：

```bash
docker build -f Dockerfile.agent -t work-as-team-agent .
```

不建也能开面板、看页面；只是真任务会在创建沙箱时失败。

## 4. 打开

- 本机：<http://127.0.0.1:8010/>
- 线上：走 Cloudflare Tunnel（`--profile tunnel` 的 `cloudflared`，见 `docs/deploy-vps.md`）
- 口令：`BOT_ADMIN_PASSPHRASE` 只属于 bot；面板自己那层二道口令见「配置」页

想确认活没活：

```bash
curl -s http://127.0.0.1:8010/health | python -m json.tool
```

`status: ok` 就是好；`degraded` 里出现 `bot` / `napcat` / `gesv` 之类**都不影响面板**——
那是没启 bot 组的正常表现，别当成故障。

## 5. 冒烟

```bash
docker compose exec -T -e BOT_BRAIN_URL=http://127.0.0.1:9/v1 app python tests/test_smoke.py
```

期望最后一行 `PASS <n> checks`。冒烟只用数据断言，不花钱、不联网（除了一条到网关 `/key/info`
的只读 GET）。两个细节：

- **`BOT_BRAIN_URL` 必须给一个打不通的地址**（上面是 `127.0.0.1:9`）。不给的话冒烟会在
  `brain.ask` 那一步抛 `RuntimeError`——没启 bot 组时这是预期行为，不是冒烟坏了。
- bot 那一半冒烟**不在这个仓**（`tests/test_smoke_bot.py` 已随拆仓删除），在 bot 仓里跑。

## 6. 开发前置：装 pre-commit（只对要提交的人）

提交前会跑一次 PII 扫描，命中就拦下来。**每个新克隆都得装一次**——`.git/hooks` 不随仓库走，
不装就等于这道闸不存在：

```bash
python -m pip install pre-commit
python -m pre_commit install        # 写 .git/hooks/pre-commit
```

跑一次看它灵不灵（暂存区为空时应当是 `Passed`）：

```bash
python -m pre_commit run pii-scan
```

要临时绕过：`git commit --no-verify`（**别养成习惯**，那是唯一挡真实 IP/号码进仓库的东西）。

扫描器本身在 `scripts/pii-scan.sh`，真实值放在 `.pii-hard.local`（`.gitignore` 已排除、不进仓库）。
新克隆没有这个文件时，它会退化成「只做形状扫描」并打一行 `warn`——照着 `.pii-hard.example` 重建即可。

## 常见错误

| 现象 | 原因 |
| --- | --- |
| `POSTGRES_PASSWORD is required` | `.env` 没建，或没填这一项 |
| `app` 起来又退出，日志说连不上 postgres | 端口被占：改 `POSTGRES_PORT` 或先停别的栈 |
| `/health` 里 `sandboxd` 红 | 宿主没给 `DOCKER_GID`，或 socket 路径不是 `/var/run/docker.sock` |
| 建任务立刻失败、提示镜像不存在 | 没建 `AGENT_IMAGE`（第 3 步） |
| 页面里 `/bot` 404 | 正常：没启 bot 组，那条路由根本没注册（不是漏配） |

## 这一组**没有**的东西

- 聊天入口（QQ / Telegram）、NapCat 扫码、千夏语音、brain 记忆——全在 bot 组
- `/bot` 页面与 `/api/bot/*`：没有 bot 容器时它们不存在，也不会在导航里出现
