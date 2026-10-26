# Token 轮换演练（NapCat 与 bot 两侧）

> 状态：脚本与流程就位，**尚未在真机上执行过**（2026-10-26 用户选择「先只写脚本和 runbook，不重启 NapCat」）。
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
5. 轮询最多 120 秒：用**新** `NAPCAT_TOKEN` 打 `/get_login_info`。
6. 通了就发一条真告警（`python -m app.alerts`）验证端到端；不通就**自动回滚**（还原 `.env` 与 JSON，再重启）。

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
- [ ] 看输出：`NapCat 用新 token 应答了` → QQ 应该收到一条 `[info] token 轮换完成…`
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

（执行后补：日期、耗时、是否要扫码、遇到的意外）
