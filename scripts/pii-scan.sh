#!/usr/bin/env bash
# 面板仓 PII 扫描：形状判据 + 可选硬名单。
#
# 原则（与 bot 仓同一条）：**仓库里只出现占位与形状，真实值只存在于运行它的机器上**。
# 真实 IP / 域名 / 号码不进这个脚本，放进 `.pii-hard.local`（.gitignore 已排）。
# 没有那个文件时退化成「只做形状扫描」并打一行 warn——不静默放行。
#
# 用法：scripts/pii-scan.sh [--staged|--all]
# 退出码：0 干净 / 1 命中 / 2 参数错

set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HARD_FILE="$ROOT/.pii-hard.local"
ALLOW_FILE="$ROOT/.pii-allow"
MODE=all
STRICT=${STRICT:-0}
for a in "$@"; do
  case "$a" in
    --staged) MODE=staged ;;
    --strict) STRICT=1 ;;
    --all|"") MODE=all ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "未知参数：$a" >&2; exit 2 ;;
  esac
done

ALLOW=()
if [ -f "$ALLOW_FILE" ]; then
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    line=${line%$'\r'}   # CRLF 的 \r 会让 *"$a"* 永远不命中
    case "$line" in \#*) continue ;; esac
    ALLOW+=("$line")
  done < "$ALLOW_FILE"
fi

HITS=0
report() { # 文件 行号 类别 内容
  local f="$1" ln="$2" kind="$3" s="$4" a
  for a in ${ALLOW[@]+"${ALLOW[@]}"}; do
    case "$s" in *"$a"*) return 0 ;; esac
  done
  printf '  %-44s %-7s %-7s %s\n' "$f" "L$ln" "$kind" "${s:0:120}"
  HITS=$((HITS+1))
}

# 只看已跟踪的文本文件；跳过二进制与扫描器自身
mapfile -t FILES < <(
  if [ "$MODE" = staged ]; then git -C "$ROOT" diff --cached --name-only --diff-filter=ACM
  else git -C "$ROOT" ls-files; fi | grep -vE '\.(png|jpe?g|webp|gif|ico|pdf|zip|gz|bundle|dump|woff2?|ttf|mp4|webm)$' \
  | grep -vE '^(\.pii-allow|\.pii-hard\.local|.*\.example)$'
)

# 1) 手机号 / QQ 号形状：9–11 位，前后不得紧贴字母数字或 # . : -（避开 CSS 色值与小数）
RE_QQ='(^|[^0-9A-Za-z_#.:-])(1[3-9][0-9]{9}|[1-9][0-9]{8,10})([^0-9A-Za-z_#.:-]|$)'
# 2) 邮箱，排除 example.com
RE_MAIL='[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
# 3) 带 scheme 的真实域名（https://xxx.yyy），排除公共站与占位域
RE_URL='https?://[A-Za-z0-9._-]*[A-Za-z0-9]'
URL_ALLOW='example\.com|xxx\.yyy|://txz\b|ifconfig\.me|eogee\.com|ithome\.com|aideepthink\.cn|example\.org|github\.com|githubusercontent\.com|pypi\.org|npmjs\.com|registry\.npmjs|docker\.com|aliyuncs\.com|mirrors\.|cloudflare\.com|cloudflareaccess\.com|python\.org|kaggle\.com|deepseek\.com|localhost|127\.0\.0\.1|schemas\.|w3\.org|json-schema|://(sandboxd|bot|napcat|brain|stt|gsv|redis|postgres|litellm|app|cloudflared|workspaces-init|host\.docker\.internal)\b|nodejs\.org|telegram\.org|modelscope\.cn|ti\.qq\.com|googleapis\.com|gtimg\.cn|ipinfo\.io|feishu\.cn|arxiv\.org|alicdn\.com|txz\.qq\.com|npmmirror\.com|tsinghua\.edu\.cn|://(x|env)\b|://172\.18\.0\.1|://dsh-runner'

echo "[pii-scan] 模式=$MODE 文件=${#FILES[@]} 形状=on 硬名单=$([ -f "$HARD_FILE" ] && echo on || echo off)"

for f in ${FILES[@]+"${FILES[@]}"}; do
  [ -f "$ROOT/$f" ] || continue
  while IFS= read -r hit; do
    report "$f" "${hit%%:*}" shape "${hit#*:}"
  done < <(grep -anE "$RE_QQ|$RE_MAIL" "$ROOT/$f" 2>/dev/null | grep -vE '@example\.(com|org)')
  while IFS= read -r hit; do
    report "$f" "${hit%%:*}" url "${hit#*:}"
  done < <(grep -anoE "$RE_URL" "$ROOT/$f" 2>/dev/null | grep -vE "$URL_ALLOW")
done

# 4) 硬名单：真实值逐条字面匹配
if [ -f "$HARD_FILE" ]; then
  while IFS= read -r pat; do
    [ -z "$pat" ] && continue
    case "$pat" in \#*) continue ;; esac
    for f in ${FILES[@]+"${FILES[@]}"}; do
      [ -f "$ROOT/$f" ] || continue
      while IFS= read -r hit; do
        report "$f" "${hit%%:*}" hard "${hit#*:}"
      done < <(grep -nF -- "$pat" "$ROOT/$f" 2>/dev/null)
    done
  done < "$HARD_FILE"
else
  if [ "$STRICT" = "1" ]; then
    echo "[pii-scan] strict: 缺 .pii-hard.local —— CI 里不允许降级（本地开发可以不带 --strict）" >&2
    exit 2
  fi
  echo "[pii-scan] warn: 没有 .pii-hard.local，本次只做形状扫描（真实 IP/域名/号码查不出来）"
fi

# 3b) 示例文件（*.example）默认被排除在文件清单外，但它们也在仓库里：
#     里面若抄了真值，等于换个地方泄露一次（2026-11-24 面板与 bot 仓各踩一次）。
#     所以硬名单要单独再扫一遍这些文件。
if [ -f "$HARD_FILE" ]; then
  while IFS= read -r pat; do
    case "$pat" in ''|\#*) continue ;; esac
    example_hits="$(git -C "$ROOT" ls-files '*.example' | while IFS= read -r f; do
      n="$(grep -cF -- "$pat" "$ROOT/$f" 2>/dev/null || true)"
      [ "${n:-0}" -gt 0 ] && echo "$f"
    done)"
    if [ -n "$example_hits" ]; then
      for f in $example_hits; do
        echo "$f  （示例文件里出现硬名单值，改成编的形状）" >&2
      done
      HITS=$((HITS + 1))
    fi
  done < "$HARD_FILE"
fi
if [ "$HITS" -gt 0 ]; then
  echo "[pii-scan] 命中 $HITS 处 —— 编出来的值加进 .pii-allow；真实的必须改掉" >&2
  exit 1
fi
echo "[pii-scan] 干净"