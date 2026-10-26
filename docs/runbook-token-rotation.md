# Token 轮换演练（NapCat 与 bot 两侧）

> 状态：**2026-10-26 已在真机上真跑过一次**——包含一次被 QQ 风控（`serverErrorCode:168`）拦下的失败、以及随后扫码成功后的端到端闭环，记录见第六节。
> 执行时请照「四、真跑一次」逐条打勾，把实际耗时和是否要扫码补在文末。

## 一、为什么做不到零重启

两个 token 都不在 `app` 的运行时里，而在**两边各自的配置文件**上：

| 值 | 谁在用 | 写在哪 |
|---|---|---|
| `NAPCAT_TOKEN` | app → NapCat 调接口时带 `Authorization: Bearer` | NapCat 卷里 `onebot11_100000001.json` 的 `network.httpServers[0].token`，以及 app 的 `.env` |
| `BOT_TOKEN` | NapCat → app 上报时算 `X-Signature`（HMAC-SHA1 的密钥），同时是 app 的 bot 身份 | 同一份 JSON 的 `network.httpClients[0].token`，以及 app 的 `.env` |

NapCat 只在**启动时**读那份 JSON；app 只在**进程启动时**读 `.env`。所以轮换必然是两个容器各重启一次。

代价要说清楚：**NapCat 重启有可能要求重新扫码**。容器重启一般能快速登录回来（`ACCOUNT` 已配，
见 handoff §12 第 1 条），但登录 token 若已过期，就会退回二维码。这不是轮换引入的问题，
只是它把「重启」这件事摆到了台面上。

## 二、什么时候该轮换

- `BOT_TOKEN` / `NAPCAT_TOKEN` 曾经出现在不该出现的地方（聊天记录、日志、截图、别人机器）。
- 有人离开了能看 `.env` 的范围。
- 例行体检：建议**每季度**一次，或者换人接手时。

## 三、脚本做什么

`scripts/rotate-token.sh`，默认只打印计划、不改任何东西：

```bash
bash scripts/rotate-token.sh           # 只看计划
bash scripts/rotate-token.sh --apply   # 真换两个
bash scripts/rotate-token.sh --apply --NapCat   # 只换 NAPCAT_TOKEN
bash scripts/rotate-token.sh --apply --bot      # 只换 BOT_TOKEN
```

`--apply` 的顺序（顺序本身是设计的一部分）：

1. 备份 `.env` 与 NapCat 的 `onebot11_100000001.json` 到 `/root/wat-rotate-<时间戳>/`。
2. 生成新值（`openssl rand -hex 32`，没有就 `secrets.token_hex(32)`）。
3. **先两边都改完再重启**——只改一边会留下「app 拿旧 token 调新 NapCat」这种半状态。
4. `docker compose up -d app` ＋ `docker compose restart NapCat`。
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

- **不能零重启**：两个值都在启动时读，见第一节。
- **不能只换 app 一侧**：`BOT_TOKEN` 是签名密钥，NapCat 那边不变就全部上报 401。
- **不能让 NapCat 热读配置**：没有可靠的重载接口（WebUI 的配置 API 不是给自动化用的，碰它风险更大）。
- **换完之后旧值仍留在备份目录里**：那是有意的（回滚要用），确认无事后自己删。

## 六、演练记录

### 2026-10-26 20:07（真跑，首次）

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

