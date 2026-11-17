# 只加 bot：让 QQ/Telegram 能说话（约 30 分钟，含扫码）

bot 组是**面板组的附加**，不是对等的一半：它读数据只走面板的 `/v1`，取二维码要问面板的
`sandboxd`。所以顺序永远是**先面板、后 bot**。

```
面板组（默认）: postgres redis litellm workspaces-init sandboxd app
bot  组（--profile bot）: redis-bot bot napcat brain stt gsv
```

---

## 1. 面板先跑起来

照 `docs/quickstart-panel.md` 做到 `/health` `status: ok`。下面几步都假设 `app` 在跑。

## 2. 面板侧给 bot 一把钥匙

bot 调 `/v1` 用的是 `Authorization: Bearer <SERVICE_TOKEN>`（**不是** `X-Service-Token`）。

```ini
# .env（面板与 bot 同机时写同一份）
SERVICE_TOKEN=<随机串>          # 两端必须同值
PANEL_BOT_UPSTREAM=http://bot:8010   # 面板据此注册 /bot 反代；留空 = 不注册
```

改完要 `docker compose up -d --force-recreate app`（`up -d` 不会因为 env 变了重建容器）。

## 3. bot 侧变量

```ini
BOT_ALLOWED_QQ=<你的 QQ 号>       # 只有名单里的人能跟它说话；留空 = 谁都不理
BOT_TOKEN=<随机串>                # app → NapCat 发消息用
NAPCAT_TOKEN=<随机串>             # NapCat HTTP API 的口令
NAPCAT_REPORT_TOKEN=<随机串>      # NapCat → app 上报的签名密钥（X-Signature）
BOT_ADMIN_PASSPHRASE=<口令>       # 群里/聊天里解锁「活跃态」用
API_BASE_URL=http://app:8010      # bot 找面板；同机默认值即可
```

`python -c "import secrets;print(secrets.token_urlsafe(24))"` 生成；四个 token **别用同一个**。

## 4. 起 bot 组

```bash
docker compose --profile bot up -d
docker compose --profile bot ps      # redis-bot / bot / napcat / brain / stt / gsv
```

第一次会构建 `Dockerfile.bot` 与拉 NapCat 镜像；`stt`（语音识别模型）第一次用才加载，别急着报错。

## 5. 扫码（QQ 这条腿）

```bash
bash scripts/qr-url.sh --refresh --png
```

打印一条 `https://txz.qq.com/p?k=…`，用手机 QQ（小号）扫。大约 15 秒后：

```bash
docker compose exec -T napcat printenv ACCOUNT   # 应该等于你的号
curl -s http://127.0.0.1:8010/health | python -m json.tool   # napcat: 已登录 <号>
```

**坑**（都踩过）：容器级重启吃 `ACCOUNT` 会快速登录；**整机重启必掉**，得重扫。
NapCat 登录失败后不再刷新 `qrcode.png`，只能 `docker compose restart napcat` 再签一张。

## 6. 验一条

私聊发一句「在吗」，或：

```bash
bash scripts/observe.sh      # 延迟/语音/群工具/表情/承诺 五项读数
```

## 7. 想关掉

```bash
docker compose --profile bot stop        # 留容器
docker compose --profile bot down        # 连容器一起删（数据在卷里）
```

面板不受影响；`/bot` 页面会变成 502（反代还在），导航项留着——那是「bot 不在」的提示，不是错误。

## 可选，都默认关

| 东西 | 打开方式 | 不配的后果 |
| --- | --- | --- |
| Telegram 第二条入口 | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`，`up -d --force-recreate bot` | 零线程零请求，`/health` 报「这条路不启动」 |
| 飞书/企业微信告警 | `ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_STYLE` | 只有面板第 ④ 页有通知 |
| 千夏音色 | `GSV_URL` + gsv 服务 | 用微软音色 |
| 语音转文字 | `stt` 服务 | 语音消息只当「听不懂」处理 |

## 常见错误

| 现象 | 原因 |
| --- | --- |
| bot 容器活着但 `/health` 说 `panel` 连不上 | `API_BASE_URL` 写成 `127.0.0.1`（容器里没有宿主回环） |
| `/v1` 全 401 | 头写成了 `X-Service-Token`；要 `Authorization: Bearer …` |
| 发消息没反应 | `BOT_ALLOWED_QQ` 空，或这个号不在名单里 |
| 群消息不回 | `BOT_ALLOWED_GROUPS` 空 = 群里全静音（这是默认） |
| napcat `Up` 但连不上 3000 | 没登录：`Up` 只说明进程活着，登录前端口不监听 |
