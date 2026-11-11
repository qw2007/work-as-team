#!/usr/bin/env bash
# journal 按周切片（`2026-W46.md`），这里负责**只留最近 N 周**。
#
# 为什么单独一个脚本：切片管的是「一个文件多大」，留存管的是「一共留多少」，
# 两件事分开才看得清。默认 26 周（半年）——比日备的 14 天长得多的理由是：
# journal 是审计，事后半年内要能回答「那天她到底读了什么」。
#
# 安全边界：
#   * 只删**能解析出周号**的文件（`YYYY-Www.md`）；认不出来的（比如老按月命名的
#     `2026-11.md`、或者别人放的手写笔记）一律不碰，宁可多留。
#   * 先 dry-run：`KEEP=26 bash scripts/prune-journal.sh --dry-run` 打印会删哪些。
#   * 删之前把将要删的名单打进 `/var/log/wat-journal-prune.log`，出问题能对账。
#
# 用法：bash scripts/prune-journal.sh [--dry-run]
set -euo pipefail

REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
JOURNAL_DIR=${JOURNAL_DIR:-$REPO/brain/memory/journal}
KEEP=${KEEP:-26}
LOG=${LOG:-/var/log/wat-journal-prune.log}
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

[ -d "$JOURNAL_DIR" ] || { echo "没有 journal 目录：$JOURNAL_DIR" >&2; exit 0; }

mapfile -t WEEKLY < <(find "$JOURNAL_DIR" -maxdepth 1 -type f -name '*-W??.md' -printf '%f\n' | sort)
n=${#WEEKLY[@]}
if [ "$n" -le "$KEEP" ]; then
    echo "[journal] 现有 $n 个周文件，没有超过 $KEEP 周"
    exit 0
fi

drop=$((n - KEEP))
echo "[journal] 现有 $n 个周文件，保留最近 $KEEP 个，将删除最老的 $drop 个"
for ((i = 0; i < drop; i++)); do
    f="$JOURNAL_DIR/${WEEKLY[$i]}"
    if [ "$DRY" = "1" ]; then
        echo "  - 会删 ${WEEKLY[$i]}"
        continue
    fi
    echo "$(date '+%F %T') delete ${WEEKLY[$i]}" >>"$LOG" 2>/dev/null || true
    rm -f -- "$f"
    echo "  - 删掉 ${WEEKLY[$i]}"
done

[ "$DRY" = "1" ] && echo "(dry-run，什么都没删)"
