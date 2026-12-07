# 机器与部署（浓缩版）

来源：`/work-as-team-plan-design/docs/deploy-vps.md`、`/work-as-team-plan-design/docs/handoff.md` 第五节「这台机器的硬约束」，加上我自己量过的数。
最后整理：2026-10-30 13:30（现场复量）。

## 机器

- 阿里云 ECS，4 核 / 7.7 GB 内存（可用约 5 GB）/ 磁盘 40 GB（**已用 21 GB，剩 17 GB**）。
  （10-29 那份「用 32 GB 剩 6 GB」是旧的，别再引用。）
- **IP 会变**：重启/换弹性 IP 后就换一个。我不是靠记 IP 干活，是靠 `docker compose` 在宿主机上跑；
  如果用户问「IP 多少」，我应该说「问他不合适——我这边看到的是容器网络，宿主 IP 得他自己看」。
- 仓库位置：宿主 `/root/work-as-team`。Docker Hub 直连不通（`000`），要 `docker.m.daocloud.io` 镜像；
  `huggingface.co` / `hf-mirror.com` **TCP 都不通**，模型走 **ModelScope**（实测 17.6 MB/s）；
  **GitHub 网页能开（200 / 0.28 s）但大文件约 11 KB/s**，两者别混；
  npm / pypi / nodejs / modelscope 实测都通（1 s 内）。

## 容器（`docker compose --profile bot`）

| 服务 | 干什么 | 端口 | 备注 |
|---|---|---|---|
| `app` | FastAPI：面板、API、worker、调度器、通知 | 8010 | `mem_limit: 512m`，**跑 STT 会被 OOM 杀掉**；挂着 `docker.sock` |
| `litellm` | 模型网关（`config/litellm.yaml`） | 4000 | `mem_limit: 2048m`，主 key 名下的花费记在它那边 |
| `postgres` | 任务、事件、花费、告警 | 5432 | `mem_limit: 640m`，时区 UTC（面板与 `/logs` 的时间都是 UTC） |
| `redis` | 限速、去重、静默、额度计数 | 6379 | `mem_limit: 192m`，**`--save ""` 不持久化**，重启就清 |
| `napcat` | QQ 协议端 | 3000（只绑回环）、6099（WebUI，只绑回环） | `mem_limit: 768m`，整机重启必掉登录态 |
| `brain` | 我（DSH headless + 记忆 + 工具） | 8080；宿主 127.0.0.1:8088 | `mem_limit: 1536m`；三个插件（crop-zoom / memory-persona / web-search-pro） |
| `stt` | SenseVoice 语音转文字 | 8070 | `mem_limit: 1024m`，模型 231 MB 在 `stt-models` 卷；启动时后台预热（日志 `STT 预热完成`） |
| `gsv` | 千夏音色 TTS（`scripts/gsv_server.py`） | 7070（只在 compose 内网） | `mem_limit: 3072m`、`cpu_shares: 512`；**一次合成峰值 1.56 GB**，给 1536m 会被 cgroup OOM 杀掉且容器只显示 exit 0；跑在 `python:3.10-slim` + 只读挂 `/root/gsv`（venv 与模型仍在宿主） |

**我自己的可写范围**（2026-10-30 收口后）：只有 `/brain/memory/` 与 `/brain/inbox/` 可写；
`/brain/AGENTS.md`、`/brain/knowledge/`、`/brain/server.mjs` 都是**只读**（挂载成 `:ro`），
`/docs` 也只读。所以「改人格」「改知识库」不是我能做的事，我只能改记忆。

## 定时任务（宿主 `/etc/cron.d/`）

- `wat-backup`：03:15 跑 `scripts/backup.sh`。**机器夜间经常关着 → 备份可能好几天没跑**
  （2026-10-30 查：`/root/backups` 里只有 10-25 那两份，`/var/log/wat-backup.log` 都不存在）。
  所以别说「有备份」，只能说「最后一份备份是 10-25 的」。
- `wat-brain-digest`：09–23 点每小时 17 分 POST `/digest`，`-mmin -1200` 去重（两小时内只整理一次）。
- `wat-health`：每 5 分钟跑 `scripts/healthcheck.sh`，不对就 `app.alerts` 发告警（会推 QQ）。
- `wat-session-prune`：03:45 跑 `scripts/prune-sessions.sh`，删「没人认领且 2 小时没动」的会话目录
  （会话目录是 `sessions/--brain--/session-*`，一个会话一个目录；2026-10-31 首跑 82 → 16 个、9.4 → 2.3 MB）。
  映射里指着的那个不删，刚写完两小时的也不删，digest 跑过 10 分钟内跳过。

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
9. **装插件别在共享 `node_modules` 里跑 `npm i`** —— 它会把这个前缀里没写进 `package.json` 的包当多余删掉
   （2026-10-30 实测删了 11 个包，把 crop-zoom 和别人正在写的 memory-persona 一起清了）。
   现在镜像里是两个独立前缀（`/opt/dsh-plugins`、`/opt/wsp`），`entrypoint.sh` 启动时补进 profile；
   profile 目录只读不写。
10. **`git checkout` / `git merge` 之后要补一次 `chown -R 10001:10001 brain/memory brain/inbox`** ——
    Git 不跟踪属主，被重写成 root 后 `remember` 与 `/digest` 会 `Permission denied`。
11. **`/brain` 主体是只读挂载**：往里写（包括 `AGENTS.md`、`knowledge/`、`server.mjs`）会直接
    `Permission denied`；能写的只有 `memory/` 与 `inbox/`。新文件要么在宿主放好，要么放 `/tmp`。
12. **容器「静默重启」先看 `dmesg`，别信 `OOMKilled`** —— 2026-10-30 的 gsv 反复重启，
    `docker inspect` 给的是 `ExitCode=0 OOMKilled=false`，真相是 `Memory cgroup out of memory: … anon-rss:1566516kB`。
13. **`build app` 不会重建 `stt` / `gsv`** —— 每个服务各自镜像，改了就得分服务 `build`（stt 还要带 `PIP_INDEX_URL`）。
14. **venv 里的 `python` 是符号链接**：`/root/gsv/venv/bin/python → 宿主 /usr/bin/python3.10`，进容器就没了。
    用镜像自带 `python3` + `PYTHONPATH=/opt/gsv/venv/lib/python3.10/site-packages`；配置里存宿主路径的
    要用 `GSV_PATH_MAP=/root/gsv:/opt/gsv` 翻译。
15. **`scp` 用大写 `-P` 给端口，`ssh` 用小写 `-p`** —— 混用会让 `scp` 把 `2222` 当源文件：
    `stat local "2222": No such file or directory`。这个错看起来像文件丢了，其实参数吃错了。
16. **`docker compose run` 与 `exec` 都会读 stdin** —— 脚本被 `... | ssh host 'bash -s'` 喂进去时，
    compose 会把后面还没执行的脚本内容当输入吃掉，脚本跑到一半就静默结束（2026-10-30 两次实测：
    第一次是 `run`，第二次是 `exec -T brain node -e`）。给它加 `</dev/null`，一个都别漏。
17. **VPS 上 `origin/main` 是陈旧的**（代码靠 `git bundle` 同步，从不 `fetch`）——任何「落后远端几个提交」
    的检查在 VPS 上都不会触发，别把它当成同步状态的证据。
18. **bash 里 `python3 -c '...'` 套单引号会掐断脚本** —— python 里只要出现一个单引号
    （哪怕只是 `f"{'档':<8}"` 里的引号），bash 的单引号串就提前结束，整段 python 被当命令执行，
    报错长得像 `line 29: } {ms(lim95)}"): No such file or directory`。改用 heredoc
    （`python3 - "$tmp" <<'PY'`，引号防展开）+ 数据走临时文件，别让 heredoc 与管道抢 stdin。
19. **宿主上 brain 是 `127.0.0.1:8088`，不是 8080** —— 8080 是容器内端口；`curl 127.0.0.1:8080/health`
    返回 `000` 不代表服务挂了，先看 `docker compose --profile bot port brain 8080`。
20. **`pwsh` 写出来的 `.sh` 是 CRLF** —— 用 `Get-Content ... | ssh 'bash -s'` 喂给远端 bash 时，
    每行尾巴会报 `bash: line N: $'\r': command not found`（脚本本身还能跑完，但退出码是 1）。
    要么写文件时用 LF，要么远端先 `tr -d '\r'`。
21. **有人会直接在 VPS 工作树上改文件**（2026-10-30 22:43 就发生过一次：`brain/server.mjs` 被
    root 手改）。`git merge --ff-only` 会因为「本地改动会被覆盖」拒绝，机制上是好事。处理顺序：
    先 `cp` 另存 `/root/<文件>.vps-wip-<时间>`，再 `git checkout -- <文件>`，合并，然后
    `diff` 确认那份手改要么已经在某个提交里、要么真的丢了要补 —— 别直接 `git checkout .` 一把梭。
22. **`time.monotonic()` 的零点是「机器开机」，不是「进程启动」** —— 拿 `0.0` 当「上次取值时间」
    的哨兵会踩雷：刚重启的机器上 `monotonic()` 还比缓存 TTL 小，`now - 0.0 > 300` 为假，
    于是永不刷新、一直读到空包。2026-10-31 换 IP 重启后冒烟 5 条红（`daily_limit()` 回 10
    而不是人格包里的 6），开机满 5 分钟后自己变绿 —— 症状是「随时间自愈」。哨兵用
    `float("-inf")`，别用 `0.0`。
23. **测「发不发」时要把大脑关掉** —— `speak_promise()` 里的润色走真 brain，她有时回一个「。」
    表示「不想说」（这是产品行为：也算处理过、标记 done）。于是断言「应该发出去两条」会随她的
    心情假红。只考「发不发、发给谁、发完标没标记」的测试，`proactive.brain.ready = lambda: False`
    让她走原文，别把她的措辞当成被测对象。
24. **cron 里等一个会失败的 HTTP 请求，`curl` 必须带 `-f`** —— 不带时 4xx/5xx 的退出码仍是 0，
    `&& touch stamp` 就把失败记成成功；再叠上 `find -mmin -1200` 这类「跑过就跳过」的守卫，
    **一次假成功会静默压掉接下来 20 小时的所有重试**（2026-10-30 的 `wat-brain-digest` 就是这样：
    stamp 20:18 写下的那一刻起，后面两次真超时都没被看见）。判断「服务端是不是返 502」和
    判断「cron 认不认得出 502」是两件事：`brain/server.mjs` 的 `/digest` 早就 `catch` 后回 502 了，
    错的是 cron 那一行不认退出码。修完还要 `rm -f` 那枚假 stamp，否则改了也看不出效果。

