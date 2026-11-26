#!/usr/bin/env bash
# 历史逐值检查：对 .pii-hard.local 里的**纯字面量**条目逐个跑 git log --all -S。
# 为什么只取字面量：硬名单允许 grep -E 正则（如 wat\.gatedship\.com），
# 正则原文拿去 -S 永远匹配不上，会给出假绿。
# 用法： scripts/history-value-check.sh [仓库路径]
set -uo pipefail

REPO="${1:-$(git rev-parse --show-toplevel)}"
LIST="${REPO}/.pii-hard.local"

if [ ! -f "$LIST" ]; then
  echo "[history-check] 缺 $LIST —— 没有硬名单就无法逐值核对（拒绝报告绿）"
  exit 2
fi

cd "$REPO" || exit 2
total=0
bad=0

while IFS= read -r v; do
  # 跳过空行、注释、含反斜杠（正则）、过短的（<4 字符会误报）
  case "$v" in ''|'#'*) continue ;; esac
  case "$v" in *\\*) continue ;; esac
  [ "${#v}" -ge 4 ] || continue
  total=$((total + 1))
  hits=$(git log --all --oneline -S"$v" 2>/dev/null | wc -l | tr -d ' ')
  if [ "$hits" != "0" ]; then
    bad=$((bad + 1))
    echo "[history-check] 仍在历史里：$v（$hits 个提交）"
  fi
done < "$LIST"

echo "[history-check] 逐值检查 $total 条，命中 $bad 条"
[ "$bad" -eq 0 ] || exit 1
