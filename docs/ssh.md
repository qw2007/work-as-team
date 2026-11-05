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

## 6. `git push github` 报 `Permission denied (publickey)` 时怎么办

先说结论：**这多半不是密钥没配好，而是 `ssh.github.com:443` 这个入口的一次抖动——重试一次就好。**

本机的 GitHub 是这么走的（`~/.ssh/config`）：

```
Host github.com
    HostName ssh.github.com
    Port 443
    User git
    IdentityFile ~/.ssh/id_ed25519
```

因为**本机直连 `github.com:443` 被墙**（`Failed to connect to github.com port 443`），
所以只能借 `ssh.github.com:443` 这个 GitHub 官方提供的 SSH 备用入口，
`git@github.com:owner/repo.git` 这种写法就是靠上面那段配置改道的。

2026-10-30 的一次实测：同一分钟内 `git push github main` 三次里前两次
`git@ssh.github.com: Permission denied (publickey).`，第三次成功（`1b8bdba..ce7dabf`）；
期间 `git ls-remote github` 一直是好的、密钥指纹一直是 `SHA256:KpYyA9+sz6NfVvD8aP/qq8M34+6xRMQZTGL3xoxpTDk`。
所以排查顺序是：

1. `git ls-remote github | head -3` —— 能列出 ref 就说明**认证没问题**，问题在别处（网络抖动、偶发限流）；
2. 直接重试 `git push github main`（必要时隔半分钟再试一次）；
3. 仍失败再看 `ssh -v` 最后几行的 `Offering public key:`——指纹对不对；
4. **不要换成 https**：`github.com:443` 在这台机器上连不上，换了只会从「偶发失败」变成「必然失败」。
   （`gh` 是登录着的、`gh auth setup-git` 也把 https 的 credential helper 配好了，
   但链路不通，配好也没用。）

## 7. 最容易搞错的一件：`-i` 不能省

`sshd` 只认 `authorized_keys` 里那一把（`vps3_ed25519`），**默认 key 不会被接受**。漏掉 `-i` 的典型症状：

```
root@203.0.113.10: Permission denied (publickey,password).
```

看起来很像是「服务器没了」或「key 作废了」，实际上只是 ssh 拿了默认身份。判断顺序：

1. 加了 `-i .ssh\vps3_ed25519` 还能通 → 就是这个问题，别再怀疑机器；
2. 加了仍不通、且 `Connection timed out` → 换的是安全组/端口/IP 变了（`docs/deploy-vps.md` §17）；
3. 加了不通、且 `Permission denied` → 真的是另一台机器（EIP 被释放后 IP 可能落到别人头上）。
