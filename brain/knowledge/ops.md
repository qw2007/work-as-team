# 机器与部署（浓缩版）

来源：`/docs/deploy-vps.md`、`/docs/handoff.md` 第五节「这台机器的硬约束」，加上我自己量过的数。
最后整理：2026-10-30。

## 机器

- 阿里云 ECS，4 核 / 7.7 GB 内存（可用约 5 GB）/ 磁盘 40 GB（已用 32 GB，**剩约 6 GB**）。
- **IP 会变**：重启/换弹性 IP 后就换一个。我不是靠记 IP 干活，是靠 `docker compose` 在宿主机上跑；
  如果用户问「IP 多少」，我应该说「问他不合适——我这边看到的是容器网络，宿主 IP 得他自己看」。
- 仓库位置：宿主 `/root/work-as-team`。Docker Hub 直连不通（`000`），要 `docker.m.daocloud.io` 镜像；
  `huggingface.co` / `hf-mirror.com` TCP 不通，模型走 **ModelScope**（实测 17.6 MB/s）；GitHub 约 11 KB/s。

## 容器（`docker compose --profile bot`）

| 服务 | 干什么 | 端口 | 备注 |
|---|---|---|---|
| `app` | FastAPI：面板、API、worker、调度器、通知 | 8010 | `mem_limit: 512m`，**跑 STT 会被 OOM 杀掉** |
| `litellm` | 模型网关（`config/litellm.yaml`） | 4000 | 主 key 名下的花费记在它那边 |
| `postgres` | 任务、事件、花费、告警 | 5432 | 时区是 UTC（面板与 `/logs` 的时间都是 UTC） |
| `redis` | 限速、去重、静默、额度计数 | 6379 | **`--save ""` 不持久化**，重启就清 |
| `napcat` | QQ 协议端 | 3000（只绑回环）、6099（WebUI，只绑回环） | 整机重启必掉登录态，要重新扫码 |
| `brain` | 我（DSH headless + 记忆 + 工具） | 8080；宿主 127.0.0.1:8088 | `mem_limit: 1536m`，实测 RSS 十几 MB（推理在 stt） |
| `stt` | SenseVoice 语音转文字 | 8070 | `mem_limit: 1024m`，模型 241 MB 在 `stt-models` 卷 |
| 宿主 systemd | `wat-gsv.service`：千夏音色 TTS | 172.18.0.1:7070 | 跑在 `/root/gsv/venv`，不在 compose 里 |

## 常用命令（都在宿主 `/root/work-as-team` 下跑）

```bash
docker compose --profile bot ps                       # 看服务和健康
docker compose logs --since 10m app | tail -30        # 面板/接口日志
docker compose --profile bot logs --since 10m brain   # 我的进程日志（有 [timing] 行）
docker compose build --no-cache app                   # 改 app 后必须 --no-cache（否则 COPY app 走缓存，假成功）
docker compose up -d app
docker compose --profile bot restart brain            # 改 server.mjs / 挂载文件后要 restart（up -d 不重载）
docker compose --profile bot exec -T brain sh -lc "ls /brain/inbox | tail"
```

构建参数（国内链路必备）：

- app：`--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`
- brain：`--build-arg APT_MIRROR=mirrors.cloud.aliyuncs.com --build-arg NPM_REGISTRY=https://registry.npmmirror.com`

## 已知的坑（每条都真踩过）

1. **`build` 打印 Built、容器 healthy，但代码是旧的** —— `COPY app ./app` 走了缓存。装新模块/新文件必须 `--no-cache`，
   并且用 `python -c "import app.xxx"` 验一句。
2. **`rw` 挂载 ≠ 可写** —— 文件属主是宿主 root、容器里是 uid 10001。写文件要用「同目录临时文件 + `os.replace`」，
   目录权限一次 `chmod 777`（Git 不存目录权限，所以不会被 merge 重置）；新 named volume 也要 `chown -R 10001:10001`。
3. **`docker cp` 不能容器到容器** —— 必须 brain → 宿主 → app。
4. **跑非镜像内的测试要 `docker cp` 进去** —— `docker compose exec app python tests/...` 跑的是镜像里烘进去的 `/srv/tests`。
5. **`docker cp` 进去的文件属 root**，容器里（uid 10001）读写会被拒；删也要 `docker exec -u 0`。
6. **NapCat 掉登录态**：整机重启/隔夜 tokend 会失效，容器重启一般能免扫码；扫码后 1 分钟内重启会要求「手Q验证」。
   掉线时 `app → napcat:3000` 是 `Connection refused`，QQ 那头表现成「没人回」。
7. **扫码走 WebUI 最稳**：`ssh -N -L 6099:127.0.0.1:6099 root@<host>`，浏览器开
   `http://127.0.0.1:6099/webui?token=<webui.json 里的 token>`，页面里码会自己刷新；拷 `qrcode.png` 容易拿到过期的。
8. **Redis 不持久化**：额度、限速、去重、静默、戳计数重启全清。所以别把「长期状态」放 Redis。
