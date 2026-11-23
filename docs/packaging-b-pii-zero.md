# 发布前 PII 扫描：归零记录（2026-11-23）

`bash scripts/pii-scan.sh --all` → **干净**（退出码 0，316 个跟踪文件）；
`pre-commit` 预提交同一把闸 → `Passed`。

## 三类处理（归零 ≠ 全加白名单）

| 类别 | 处理 | 例子 |
| --- | --- | --- |
| 真实值 | **改正文**，绝不进白名单 | 群号/个人号 → `1000001` / `1000002` / `100000002`；`wat.<域名>` → `panel.example.com` |
| 公共站与内部地址 | 进 `scripts/pii-scan.sh` 的 `URL_ALLOW` | `nodejs.org`、`registry.npmmirror.com`、`api.telegram.org`、`ti.qq.com`、`ipinfo.io`、`http://x`、`http://172.18.0.1` |
| 编出来的夹具 | 进 `.pii-allow` | `100000001`（bot 占位）、`999888777`（探针号）、`555000111`（群台账测试）、`241216270`（模型字节数）、`A@X.com` |

## 两个真 bug（不修就永远归不了零）

1. **`.pii-allow` 是 CRLF，脚本 `while read` 之后每行带 `\r`**，
   `case "$s" in *"$a"*)` 永远不命中 —— 白名单形同不存在。
   修法：读的时候 `line=${line%$'\r'}`，文件统一 LF。
   这个 bug 的表现是「加了白名单，命中数一个没少」，很容易被误当成判据太宽。
2. **`grep` 把带 NUL 字节的 md 当二进制**，只输出 `Binary file … matches`：
   既不报行号、也不进 `HITS` 计数 —— 等于**静默漏扫**。
   修法：三处 grep 加 `-a`。

## 判据放宽一处

`wat.<你的域名>.com` 这类占位会被 `RE_URL` 截成 `wat`，随后被当成真实域名报出来。
现在 `RE_URL` 要求**以字母数字收尾**（点号收尾不算 URL）：
`https?://[A-Za-z0-9._-]*[A-Za-z0-9]`。

## 复查命令

```bash
# 形状扫描（不需要任何本机密钥）
bash scripts/pii-scan.sh --all

# 连真实值一起查（自己维护 .pii-hard.local，不进仓库）
cp .pii-hard.example .pii-hard.local && $EDITOR .pii-hard.local
bash scripts/pii-scan.sh --all
```

历史里已经清过（`docs/packaging-b-history-scrub.md`），所以「工作树干净」就等于「仓库干净」——
但**以后每次提交都靠 pre-commit 这道闸**，别用 `--no-verify` 绕过。
