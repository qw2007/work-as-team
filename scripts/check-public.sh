#!/usr/bin/env bash
# 公开仓库之前的体检：扫「工作区 + 全部提交历史」，分两档——
#   HARD（硬密钥）命中断言失败：这种值一旦进了公开历史，只能轮换+重写历史补救；
#   SOFT（邮箱/公网 IP/服务器路径）只报告：多是文档里的真实部署细节，公开前需人判断。
#
# 为什么扫历史：仓库一转公开，历史里的旧值同样能被拉走；当前文件干净不代表过去干净。
#
# 用法：scripts/check-public.sh [--history-only]
# 退出码：0 = 无 HARD 命中；1 = 有 HARD 命中；2 = 自检失败（正则写坏，结论不可信）。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

# 示例占位与命令模板：整行含这些片段就跳过。保持窄——放过一条真值比多报十条更糟。
ALLOW=(
  'sk-change-me'
  'sk-abcdefghijklmnop'
  'sk-abc…'
  'example\.com'
  'example@'
  'YOUR_'
  '<AccessKeyId>'
  '<AccessKeySecret>'
  '<token>'
  '127\.0\.0\.1'
  'localhost'
  '10\.[0-9]'
  '172\.(1[6-9]|2[0-9]|3[01])\.'
  '192\.168\.'
)

# 只用 POSIX ERE（git grep -E），不支持 lookahead；写了 (?=…) 会静默扫不到东西，
# 所以脚本开头带自检。
HARD=(
  'sk-[A-Za-z0-9]{16,}'
  'ghp_[A-Za-z0-9]{20,}'
  'github_pat_[A-Za-z0-9_]{20,}'
  'glpat-[A-Za-z0-9_-]{16,}'
  'AKIA[0-9A-Z]{16}'
  'BEGIN (RSA |OPENSSH |EC )?PRIVATE KEY'
  'xox[baprs]-[A-Za-z0-9-]{10,}'
)
SOFT=(
  '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
  '([0-9]{1,3}\.){3}[0-9]{1,3}'
  '/root/|/home/[a-z0-9_-]+/'
)

allow_re=$(IFS='|'; echo "${ALLOW[*]}")
hard_re=$(IFS='|'; echo "${HARD[*]}")
soft_re=$(IFS='|'; echo "${SOFT[*]}")

# 自检：证明引擎真的在扫。正则写坏时必须响亮失败，而不是报“干净”。
if ! printf '%s\n' 'sk-abcdefghijklmnop1234' | grep -qE "$hard_re"; then
  echo "自检失败：HARD 规则匹配不到样本，任何『干净』结论都不可信。" >&2
  exit 2
fi

FAIL=0
report() {  # $1 label, $2 re, $3 fatal(yes|no), 其余 = git grep 参数
  local label=$1 re=$2 fatal=$3; shift 3
  local out
  out=$(git grep -n -I -E "$re" "$@" 2>/dev/null | grep -vE "$allow_re" || true)
  [ -z "$out" ] && return 0
  echo "== $label =="
  echo "$out" | head -40
  echo "… 共 $(echo "$out" | wc -l) 行（只显示前 40）"
  echo
  [ "$fatal" = yes ] && FAIL=1
}

scan_tree() {
  report "HARD·工作区" "$hard_re" yes -- .
  report "SOFT·工作区（人工判断）" "$soft_re" no -- .
}

scan_history() {
  local n hits hard soft
  n=$(git rev-list --all | wc -l)
  echo "扫描全部 $n 个提交的历史（约十几秒）…"
  hits=$(git rev-list --all | while read -r c; do
    git grep -n -I -E "$hard_re|$soft_re" "$c" -- . 2>/dev/null | sed "s/^[0-9a-f]*://"
  done | grep -vE "$allow_re" | sort -u || true)
  [ -z "$hits" ] && return 0
  hard=$(echo "$hits" | grep -E "$hard_re" || true)
  soft=$(echo "$hits" | grep -vE "$hard_re" || true)
  if [ -n "$hard" ]; then
    echo "== HARD·历史（同一处只列一次）=="
    echo "$hard" | head -40
    echo "… 共 $(echo "$hard" | wc -l) 条"
    echo
    FAIL=1
  fi
  if [ -n "$soft" ]; then
    echo "== SOFT·历史（人工判断）=="
    echo "$soft" | head -40
    echo "… 共 $(echo "$soft" | wc -l) 条"
    echo
  fi
}

[ "${1:-}" != "--history-only" ] && scan_tree
scan_history

if [ "$FAIL" -eq 0 ]; then
  echo "没有 HARD 命中：没有硬密钥进过这个仓库。SOFT 命中仍要人工判断（见上）。"
else
  echo "有 HARD 命中：先轮换那把钥匙，再考虑重写历史——只删文件等于没删。"
fi
exit "$FAIL"
