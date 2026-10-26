#!/usr/bin/env bash
# 恢复演练：把最近一份 dump 恢复进一个临时库，确认能读、能对账，然后删掉临时库。
#
# 为什么要有它：备份脚本「跑成功」只证明 pg_dump 退出码是 0，不证明备份可恢复。
# 这个演练用独立库（不影响线上 wat），恢复后拿 app 自己的 db 层读一遍，
# 再把表行数和线上对比——行数对不上说明备份不完整。
#
# 用法：scripts/restore-drill.sh [dump 路径]（缺省用 /root/backups 里最新的）
set -euo pipefail
cd "$(dirname "$0")/.."

DUMP="${1:-$(ls -1t /root/backups/wat-*.dump 2>/dev/null | head -1 || true)}"
if [ -z "$DUMP" ] || [ ! -f "$DUMP" ]; then
    echo "[drill] 找不到 dump，先跑 scripts/backup.sh" >&2
    exit 1
fi

# shellcheck disable=SC1091
set -a; . ./.env; set +a
DB="wat_drill_$(date +%s)"
PSQL=(docker compose exec -T postgres psql -U wat -qAt)

echo "[drill] dump=$DUMP size=$(du -h "$DUMP" | cut -f1)"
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
for t in tasks runs decisions gates alerts schedules; do
    if "${PSQL[@]}" -d wat -c "SELECT to_regclass('public.$t')" 2>/dev/null | grep -qv '^$'; then
        live=$("${PSQL[@]}" -d wat -c "SELECT count(*) FROM $t" 2>/dev/null || echo "NA")
        back=$("${PSQL[@]}" -d "$DB" -c "SELECT count(*) FROM $t" 2>/dev/null || echo "NA")
        printf '%-10s live=%-6s restored=%s\n' "$t" "$live" "$back"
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
    tar -tzf "$CFG" | sed 's/^/  /' | head -8
else
    echo "  （没有 config 包）"
fi
echo "[drill] 完成"
