# Token 轮换演练（NapCat 与 bot 两侧）

> 状态：**2026-11-11 起三把钥匙分开了**，`BOT_TOKEN` 可以单独轮换且**完全不碰 NapCat**
> （不重启、不掉登录、不用扫码），已真机验过，记录见第六节「2026-11-11」。
> 2026-10-26 那次是拆分之前的两把钥匙演练（含一次被 QQ 风控 `serverErrorCode:168` 拦下的失败），
> 保留在文末作为历史。
> 执行时请照「四、真跑一次」逐条打勾，把实际耗时和是否要扫码补在文末。

## 一、三把钥匙各管什么

| 值 | 谁在用 | 写在哪 | 轮换的代价 |
|---|---|---|---|
| `BOT_TOKEN` | app 的 bot 身份（`X-Bot-Token`，本机脚本/API 调 app 用） | 只有 app 的 `.env` | **只 `--force-recreate` app**，NapCat 一动不动 |
| `NAPCAT_TOKEN` | app → NapCat 调接口时带 `Authorization: Bearer` | NapCat 卷里 `onebot11_100000001.json` 的 `network.httpServers[0].token` ＋ app `.env` | app 与 NapCat 都要重启 → **可能要求扫码** |
| `NAPCAT_REPORT_TOKEN` | NapCat → app 上报时算 `X-Signature`（HMAC-SHA1 的密钥，`httpClients[0].token`） | 同一份 JSON 的 `network.httpClients[0].token` ＋ app `.env` | 同上：NapCat 只在启动时读配置 |

拆分之前 `BOT_TOKEN` 一钥双职：app 拿它验上报，脚本拿它调 app 自己的 API。于是「想换 app 的身份」
就得连 NapCat 的配置一起改、一起重启，而重启就可能掉登录态、要重新扫码——为了换一个只在本机
用的 token 付一次扫码，不划算。现在 `report_secret()` 是
`_env("NAPCAT_REPORT_TOKEN") or _env("BOT_TOKEN")`（老部署不配新变量仍能跑）。

**零重启拆分法（2026-11-11 实际怎么做的）**：因为「没配 `NAPCAT_REPORT_TOKEN` 就用 `BOT_TOKEN`」，
所以**把当时 `httpClients[0].token` 的原值原样写进 `NAPCAT_REPORT_TOKEN`** 就行——NapCat 的配置
一个字节都不用改，不用重启，不用扫码，上报签名立刻改成读新变量。

代价要说清楚：轮换 `NAPCAT_TOKEN` / `NAPCAT_REPORT_TOKEN` 仍然是两个容器各重启一次，
**NapCat 重启有可能要求重新扫码**。容器重启一般能快速登录回来（`ACCOUNT` 已配，见 handoff §12 第 1 条），
但登录 token 若已过期，就会退回二维码。这不是轮换引入的问题，只是它把「重启」这件事摆到了台面上。

## 二、什么时候该轮换

- `BOT_TOKEN` / `NAPCAT_TOKEN` 曾经出现在不该出现的地方（聊天记录、日志、截图、别人机器）。
- 有人离开了能看 `.env` 的范围。
- 例行体检：建议**每季度**一次，或者换人接手时。

## 三、脚本做什么

`scripts/rotate-token.sh`，默认只打印计划、不改任何东西：

```bash
bash scripts/rotate-token.sh                  # 只看计划（什么都不改）
bash scripts/rotate-token.sh --apply          # 真换「要动 NapCat 的两把」
bash scripts/rotate-token.sh --apply --napcat # 只换 NAPCAT_TOKEN（NapCat 要重启）
bash scripts/rotate-token.sh --apply --report # 只换 NAPCAT_REPORT_TOKEN（NapCat 要重启）
bash scripts/rotate-token.sh --apply --bot    # 只换 BOT_TOKEN：不碰 NapCat
```

`--apply` 的顺序（顺序本身是设计的一部分）：

1. 备份 `.env` 与 NapCat 的 `onebot11_100000001.json` 到 `/root/wat-rotate-<时间戳>/`。
2. 生成新值（`openssl rand -hex 32`，没有就 `secrets.token_hex(32)`）。
3. **先两边都改完再重启**——只改一边会留下「app 拿旧 token 调新 NapCat」这种半状态。
   （只换 `BOT_TOKEN` 时第 1、3 步里碰 NapCat 的部分整段跳过。）
4. `docker compose up -d --force-recreate app` ＋（需要时）`docker compose restart napcat`。
   **`up -d` 不带 `--force-recreate` 不会把新 `.env` 灌进容器**——实测换完 `BOT_TOKEN` 后旧值还能进、
   新值反而 401，脚本已经固定用 `--force-recreate`。
5. 轮询最多 120 秒：用**新** `NAPCAT_TOKEN` 打 `/get_login_info`，结果分三种——
   `ok`（200，成功）／`auth`（401/403，新 token 真没被接受）／`down`（连接被拒＝NapCat 没登录）。
6. `ok` 就发一条真告警（`python -m app.alerts`）验证端到端；`auth` 就**自动回滚**（还原 `.env` 与 JSON，
   再重启）；`down` **不回滚**（未登录时端口不监听，与 token 无关），提示你扫码后跑一次
   `bash scripts/rotate-token.sh --verify` 补验。

手工回滚也一样：

```bash
bash scripts/rotate-token.sh --rollback /root/wat-rotate-<时间戳>
```

## 四、真跑一次（执行时逐条打勾）

- [ ] 先看计划：`bash scripts/rotate-token.sh`
- [ ] 确认 NapCat 当前是登录状态：`docker compose exec -T app python .stage/probe_login.py` 之类，
      或直接看 `docker compose logs --tail 20 NapCat` 有没有二维码
- [ ] 挑一个人在场的时段（可能要扫码）
- [ ] `bash scripts/rotate-token.sh --apply`
- [ ] 看输出：`NapCat 用新 token 应答了` → QQ 应该收到一条 `[info] token 轮换完成…`；
      若是 `NapCat 还在等扫码登录` → 扫码，然后 `bash scripts/rotate-token.sh --verify`
- [ ] 复核 `/api/monitor` 的 `notify` 一栏：`qq.ok == true`
- [ ] 收尾：`rm -rf /root/wat-rotate-<时间戳>`（或留着当回滚点，下次轮换前删）

失败了怎么办：

1. 脚本自己回滚过 → 看输出最后一行，若提示要二维码，扫码即可。
2. 脚本没回滚成功（比如 `docker compose cp` 失败）→ 手动：
   `cp /root/wat-rotate-<时间戳>/.env .env`，
   `docker compose cp /root/wat-rotate-<时间戳>/onebot11.json NapCat:/app/napcat/config/onebot11_100000001.json`，
   `docker compose up -d app && docker compose restart NapCat`。

## 五、做不到的事（别指望）

- **只换 `BOT_TOKEN` 是可以完全不动 NapCat 的**（2026-11-11 起）；其余两把不行，
  它们写在 NapCat 的启动配置里，见第一节。
- **不能只换 NapCat 一侧不换 app**：`NAPCAT_TOKEN` 是 app 调 NapCat 用的，NapCat 那边变了而 app 没变就全 401；
  反过来也一样。
- **不能让 NapCat 热读配置**：没有可靠的重载接口（WebUI 的配置 API 不是给自动化用的，碰它风险更大）。
- **换完之后旧值仍留在备份目录里**：那是有意的（回滚要用），确认无事后自己删。

## 六、演练记录

### 2026-11-11 19:15（真跑，三把钥匙拆分后的第一次）

- 现场：NapCat 配置里 `httpServers.token` = `acb14e2e…`（`NAPCAT_TOKEN`）、
  `httpClients.token` = `3be4dd41…`（当时等于 `BOT_TOKEN`，因为 `report_secret()` 在没配
  `NAPCAT_REPORT_TOKEN` 时退回它）。
- 拆分（零重启）：把 `httpClients.token` 的原值写进 `.env` 的 `NAPCAT_REPORT_TOKEN`，
  `docker compose up -d app` —— NapCat 的 JSON 一个字节没改、容器没重启、不用扫码。
  复核：三把钥匙各 64 字符，`report_token_ok(旧 BOT_TOKEN 值)` = True。
- `bash scripts/rotate-token.sh --apply --bot`：只写 `.env` 的 `BOT_TOKEN`，`--force-recreate app`。
  `docker inspect -f "{{.State.StartedAt}}"` 前后完全相同 → **NapCat 没被重启**。
- 判定（不能靠「从容器里打自己的 API」）：容器内请求源是 127.0.0.1，`auth.identify()` 会落到
  「本机回环」那条兜底，**好 token 坏 token 都 200**。改为直接问鉴权函数：

  ```
  新 BOT_TOKEN 通过 bot_token_ok : True
  旧 BOT_TOKEN 通过 bot_token_ok : False
  旧 BOT_TOKEN 是否等于上报密钥  : False
  上报密钥通过 report_token_ok  : True
  三把钥匙长度                  : {'BOT_TOKEN': 64, 'NAPCAT_TOKEN': 64, 'NAPCAT_REPORT_TOKEN': 64}
  ```

  再按 NapCat 的鉴权方式（上报密钥）打一条 `/api/bot/onebot` → `POST -> 200`。
- NapCat 侧复核：`httpServers.token == NAPCAT_TOKEN`、`httpClients.token == NAPCAT_REPORT_TOKEN`、
  `httpClients.token == BOT_TOKEN` 为 `False`、`httpClients.url = http://app:8010/api/bot/onebot`；
  `/health` 的 `bot` 组件「最后一次上报 0.0 小时前」→ 上报链路照常。
- 这次修掉的两个真 bug：①`--bot` 那条路仍去读 NapCat 配置（改配置的 python 段没包在
  `TOUCH_NAPCAT` 的 guard 里）→ `FileNotFoundError`；②`up -d app` 不重建容器，
  换了 token 也不生效 → 四处统一 `--force-recreate`。
- 第二次踩「冒烟读的是镜像里那份」：`docker compose cp` 进去的脚本会被 `--force-recreate` 冲掉，
  新增 `scripts/*.sh` 或改 `docker-compose.yml` 后要 `build --no-cache app` 才稳。本次冒烟 `PASS 1600`。

### 2026-10-26 20:07（真跑，拆分之前的两把钥匙）

- 起因：宿主重启换了 IP（`121.196.169.10` → `121.41.195.96`），NapCat 登录态本来就又过期了、
  正停在二维码上。**趁「反正要扫一次」的窗口做轮换**，不多付一次扫码代价。
- `bash scripts/rotate-token.sh --apply` → 两边都写新值、重启 app 与 napcat、轮询 120 秒后
  判定 `down`（未登录，端口不监听），**没有回滚**，退出码 0。
  备份目录 `/root/wat-rotate-20261026-200729/`（`.env` + `onebot11.json`，旧值 `8a4163ae8d…` / `109f69d36c…`）。
- 复核：`.env` 与容器内 `onebot11_100000001.json` 的 `httpServers[0].token` / `httpClients[0].token`
  两边一致（`acb14e2e6f…` / `6495fbfecb…`），app 起在 `healthy`。
- 扫码阶段被**账号侧**挡住，与本脚本无关：
  ```
  10-26 20:10:35 [Core] [Login] 二维码已被扫描，等待确认...
  10-26 20:10:42 [Core] [Login] Login Error , ErrInfo: [1,{"account":"100000001","serverErrorCode":168,
  "message":"你的账号近期存在安全风险，部分功能使用受限，请登录最新手机QQ并根据提示恢复账号使用。"}]
  ```
  之后 `qrcode.png` 停在 20:09 不再刷新（NapCat 登录失败后会停止刷码，要重启容器才出新码）。
- 账号解限后 `docker compose restart napcat` 出新码（`20:15:53`），再扫一次：
  `20:16:40 [Core] [Login] 二维码已被扫描，等待确认...` → 登录通过。
  `bash scripts/rotate-token.sh --verify` → `ok：新 token 被接受，NapCat 已登录。`
  → 真告警 `alert_id=16 created=True / web: sent / telegram: skipped / qq: sent`（QQ 实收）。
  至此**端到端闭环**（.env、NapCat 配置、上报签名三处都用新值）。
- 同时复核的三件事：`/api/monitor` 的 `notify.qq = {"ok": true, "target": "…1158"}`；
  用新 `BOT_TOKEN` 算 `X-Signature` 打一条 `/status` 入站 → `200 {"ok":true,"handled":true}`；
  容器内冒烟 `PASS 634 checks`。
- 这次演练暴露并修掉了脚本一个真 bug：原来只用「打 `/get_login_info` 成不成」判成败，而 NapCat
  **未登录时 OneBot 端口根本不监听**，会被误判成「新 token 被拒」然后自动回滚——等于把一次正常的
  「要扫码」变成一次假的「轮换失败」。现在分 `ok` / `auth`（HTTP 401/403，真失败才回滚）/
  `down`（连接被拒，未登录，不回滚），并加了 `--verify` 供扫完码后单独补验。

### 扫码被拒的两种情形别混

| 现象 | 含义 | 处置 |
| --- | --- | --- |
| `--verify` 回 `down`、`Connection refused` | NapCat 没登录，OneBot 端口没起 | 扫码（必要时先 `docker compose restart napcat` 出新码） |
| `--verify` 回 `auth`、HTTP 403 | `.env` 与 NapCat 配置的 token 不一致 | `--rollback <备份目录>` 或把两边改一致 |
| 日志 `Login Error … serverErrorCode:168 账号存在安全风险` | QQ 侧风控，跟 token、跟 NapCat 都无关 | 用手机 QQ 登录该号，按提示恢复（短信/人脸/改密），再重启 napcat 扫码 |

