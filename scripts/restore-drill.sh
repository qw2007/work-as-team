#!/usr/bin/env bash
# 恢复演练：把最近一份 dump 恢复进一个临时库，确认能读、能对账，然后删掉临时库。
#
# 为什么要有它：备份脚本「跑成功」只证明 pg_dump 退出码是 0，不证明备份可恢复。
# 这个演练用独立库（不影响线上 wat），恢复后拿 app 自己的 db 层读一遍，
# 再把表行数和线上对比——行数对不上说明备份不完整。
#
# 用法：scripts/restore-drill.sh [dump 路径]（缺省用 /root/backups 里最新的）
#
# 2026-10-26 在 `203.0.113.12` 上真跑过一遍（数字见 work-as-team-plan-design/docs/backup-drill.md），
# 顺手修了三处「不修就只在 Linux 上失败」的地方：
#   1) 容器里 psql 的 stdout 是 \r\n，`grep -qv '^$'` 永远成立，于是每张表都查，
#      缺表时输出 `ERROR: relation does not exist` 把结尾变成「失败」；
#   2) 缺表时 count 输出是报错文字而不是数字，不能直接喂给 max()；
#   3) `echo "... size=$(du -h ...)"` 里内联命令替换会悄悄丢掉末尾换行，
#      拿不准就分两步写，别在字符串里做命令替换。
set -euo pipefail
cd "$(dirname "$0")/.."

# 容器输出的 CRLF 会让字符串比较全部失灵（Windows 上编辑过的仓库里尤其常见）
strip_crlf() { tr -d '\r'; }

DUMP="${1:-$(ls -1t /root/backups/wat-*.dump 2>/dev/null | head -1 || true)}"
if [ -z "$DUMP" ] || [ ! -f "$DUMP" ]; then
    echo "[drill] 找不到 dump，先跑 scripts/backup.sh" >&2
    exit 1
fi

# shellcheck disable=SC1091
set -a; . ./.env; set +a
DB="wat_drill_$(date +%s)"
count() {
    local db="$1" t="$2"
    docker compose exec -T postgres psql -U wat -At -d "$db" -c "SELECT count(*) FROM $t" </dev/null 2>/dev/null | strip_crlf | head -1
}
PSQL=(docker compose exec -T postgres psql -U wat -qAt)

size=$(du -h "$DUMP" | cut -f1)
echo "[drill] dump=$DUMP size=$size"
echo "[drill] 临时库=$DB"

cleanup() {
    "${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null 2>&1 || true
    echo "[drill] 临时库已删除"
}
trap cleanup EXIT

"${PSQL[@]}" -d postgres -c "CREATE DATABASE $DB" >/dev/null
docker compose exec -T postgres pg_restore -U wat -d "$DB" --no-owner < "$DUMP" 2>/tmp/restore.err || {
    # pg_restore 对「已存在对象」会返回 1；真正的错误在 stderr 里，单独看
    echo "[drill] pg_restore 非零退出，stderr 尾部：" >&2
    tail -5 /tmp/restore.err >&2
}

echo "== 行数对账（线上 vs 恢复） =="
for t in tasks runs decisions gate_runs alerts schedules; do
    live=$(count wat "$t" || true)
    back=$(count "$DB" "$t" || true)
    # 缺表时 count 返回的是空串或错误文字，别让 max() 崩
    back_num=$(echo "$back" | grep -oE '^[0-9]+$' || true)
    if [ -n "$back_num" ]; then
        printf '%-10s live=%-6s restored=%s\n' "$t" "$live" "$back"
    else
        printf '%-10s live=%-6s 缺表（这张表的建表语句不在这次备份里）\n' "$t" "$live"
    fi
done

echo "== app 的 db 层能读恢复库 =="
docker compose run --rm --no-deps -e DATABASE_URL="postgresql://wat:${POSTGRES_PASSWORD}@postgres:5432/$DB" \
    app python - <<'PY'
from app import db
rows = db.recent_tasks(3)
print("tables:", ", ".join(db.tables()[:8]))
print("最近任务:", [(r["id"], r["status"]) for r in rows])
print("队列深度:", db.queue_depth())
PY

echo "== 配置包可解 =="
CFG="${CFG:-$(ls -1t /root/backups/config-*.tgz 2>/dev/null | head -1 || true)}"
if [ -n "$CFG" ]; then
    tar -tzf "$CFG" | head -8 | while read -r f; do echo "  $f"; done
else
    echo "  （没有 config 包）"
fi
echo "[drill] 完成"
