# 从本机连 VPS：一条命令的来历

这份文档只回答一个问题：**换了一个会话/换了一台机器（同一网络下），怎么连上 VPS。**
所有参数都是 2026-10-30 收口之后的实测状态。

## 1. 现状

| 项 | 值 |
| --- | --- |
| 公网入口 | `115.29.29.62`（阿里云控制台「公网 IP」那一栏，**换实例/重开机可能变**，以控制台为准） |
| SSH 端口 | **2222**（22 已关闭） |
| sshd 监听 | `0.0.0.0:2222`（`/etc/ssh/sshd_config.d/99-wat.conf`） |
| 安全组 | 入方向只放行 `2222/2222`，源 `36.152.24.0/24` |
| 登录方式 | 私钥 `D:\DSh\work-AS-team\.ssh\vps3_ed25519`，用户 `root` |
| 面板 | `http://127.0.0.1:8010`（只在 VPS 回环，公网走 `https://panel.example.com` → Cloudflare Access） |

## 2. 命令（复制即用）

```powershell
ssh -i .ssh\vps3_ed25519 `
    -F none `
    -o StrictHostKeyChecking=accept-new `
    -o UserKnownHostsFile=D:\DSh\work-AS-team\.ssh\known_hosts.vps2 `
    -p 2222 root@115.29.29.62
```

三个参数不是可选的：

- **`-F none`**：本机 `~/.ssh/config` 里有 `ControlMaster` 之类的全局设置，批量命令会挂住不返回；
- **`-o UserKnownHostsFile=...`**：Windows OpenSSH 的默认 known_hosts 有历史条目会挡；
- **`-p 2222`**：22 已经关了。

带命令不登录（写脚本时用这个形态）：

```powershell
ssh -i .ssh\vps3_ed25519 -F none -o StrictHostKeyChecking=accept-new `
    -o UserKnownHostsFile=D:\DSh\work-AS-team\.ssh\known_hosts.vps2 `
    -p 2222 root@115.29.29.62 'cd /root/work-as-team && git rev-parse --short HEAD'
```

## 3. 连不上时按这个顺序查

1. **出口 IP 变了吗**：浏览器开 `https://ifconfig.me` 与 `https://ipinfo.io/ip`，两个都要在
   `36.152.24.0/24` 里。这台机器有**两条出口**（实测 `.170` 与 `.139`），所以安全组写 `/24` 而不是 `/32`。
2. **公网 IP 变了吗**：阿里云控制台看实例「公网 IP」是不是还是 `115.29.29.62`。
3. **安全组规则还在吗**：入方向应有一条 `2222/2222`。
4. **机器活着吗**：`https://panel.example.com` 返回 302 就说明隧道在跑、机器活着。
5. 全都不行 → 控制台 **VNC（会话管理）** 兜底，别等。

## 4. 其他会话/其他机器怎么用

- 同一网络（同一个出口 /24）下：照抄第 2 节的命令即可，用**同一把私钥**。
- 换到别的网络（手机流量、公司）：SSH 会超时，需要在安全组临时加那条网络的 /24，
  用完删掉；**不要**为了省事把源改成 `0.0.0.0/0`。
- 私钥不外传：要给别人用，就给他单开一把 key 加进 `/root/.ssh/authorized_keys`，
  再单独放行他的 IP。

## 5. 为什么不把 sshd 绑回环 + 只走隧道

那才是彻底零公网的做法，但要客户端装 `cloudflared` 走 `cloudflared access ssh`。
本机下载 `cloudflared` 被墙（`winget` 拉 GitHub 报 `InternetOpenUrl() failed 0x80072efd`），
所以**暂时没有启用**。等能用上之后：启用 `ssh.example.com` 的 Access 应用 →
验证客户端能连 → **再**删安全组那条 2222 规则。顺序不能反（2026-10-30 反了一次，靠 VNC 救回来）。
