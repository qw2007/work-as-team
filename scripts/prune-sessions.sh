#!/usr/bin/env bash
# 会话修剪（#12）：`sessions/--brain--/session-*` 一个会话一个目录，只删「没人认领的旧会话」。
#
# 为什么要修剪：`/ask` 每条消息先 spawn 一个 dsh、成功后把 session id 写回 `bot-sessions.json`；
# 换窗、探针、清映射之后，会话目录只会越攒越多（2026-10-31 实测 82 个 / 9.4 MB）。
# 它们只是历史：真的记忆在 `memory/`，删了不丢人设、不丢档案。
#
# 三条护栏（2026-10-31 定）：
#   1. **mtime 2 小时内的一个都不删**：`/ask` 是「先 spawn → 成功后写回映射」，
#      目录可能已经写好、映射还没落盘，这时候删就是删一个正在用的会话。
#   2. 映射里出现的 id 一律不删（它还指着下一次 `--session-id`）。
#   3. digest 刚跑过（10 分钟内）就跳过：整理本身在读写记忆，别在这时候动文件。
#
# 用法：`scripts/prune-sessions.sh --dry-run` 先看清单，再 `scripts/prune-sessions.sh` 真删。
set -uo pipefail
cd "$(dirname "$0")/.."

DRY=0
[[ "${1:-}" == "--dry-run" ]] && DRY=1
LOG="${PRUNE_LOG:-/var/log/wat-session-prune.log}"
MIN_AGE_MIN="${PRUNE_MIN_AGE_MIN:-120}"
DIGEST_GUARD_SEC="${PRUNE_DIGEST_GUARD:-600}"
BRAIN_PORT="${BOT_BRAIN_PORT:-8088}"

say() { echo "$(date -Is) $*" | tee -a "$LOG"; }

# 护栏 3：刚整理过就别动。health 拿不到时不拦——那是另一个故障，别让它把清理也挡了。
age=$(curl -sS -m 3 "http://127.0.0.1:${BRAIN_PORT}/health" 2>/dev/null \
  | python3 -c 'import json,sys; d=json.load(sys.stdin).get("digest") or {}; print(int(d.get("age_s") or 999999))' 2>/dev/null || echo 999999)
if (( age < DIGEST_GUARD_SEC )); then
    say "跳过：digest 刚跑过（${age} 秒前）"
    exit 0
fi

# 判定与删除都在 brain 容器里做（会话目录在它的卷里，宿主上没有这条路）。
# 参数走 argv：`docker compose exec` 不会把宿主的任意环境变量带进容器。
out=$(docker compose --profile bot exec -T brain node -e '
const fs = require("node:fs"), path = require("node:path");
const HOME = "/home/omo/.dsh";
const DIR = path.join(HOME, "sessions", "--brain--");
const MAP = path.join(HOME, "bot-sessions.json");
const DRY = process.argv[1] === "1";
const MIN = Number(process.argv[2] || 120) * 60000;
const mapped = new Set();
try {
  const j = JSON.parse(fs.readFileSync(MAP, "utf8"));
  for (const v of Object.values(j.sessions || j)) if (typeof v === "string") mapped.add(v);
} catch (e) { /* 映射读不到就只剩「2 小时」那道护栏，仍然安全 */ }
const dirs = fs.existsSync(DIR)
  ? fs.readdirSync(DIR, { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name)
  : [];
const now = Date.now();
let deleted = 0, bytes = 0, kept = 0, mappedKept = 0, fresh = 0;
for (const name of dirs) {
  const dir = path.join(DIR, name);
  let size = 0, newest = 0;
  for (const f of fs.readdirSync(dir)) {
    const st = fs.statSync(path.join(dir, f));
    size += st.size;
    newest = Math.max(newest, st.mtimeMs);
  }
  if (mapped.has(name)) { mappedKept++; kept++; continue; }
  if (now - newest < MIN) { fresh++; kept++; continue; }
  bytes += size;
  if (!DRY) fs.rmSync(dir, { recursive: true, force: true });
  deleted++;
}
console.log(JSON.stringify({ total: dirs.length, deleted, kept, mapped_kept: mappedKept,
  fresh_kept: fresh, mb: +(bytes / 1048576).toFixed(1), dry: DRY }));
' "$DRY" "$MIN_AGE_MIN" </dev/null | tr -d '\r')

say "$([[ "$DRY" == "1" ]] && echo '[dry-run] ')$out"
