#!/usr/bin/env bash
# 承诺账本的观察窗读数（P5）：一天写了几条、兑现几条、作废几条、工具到底被调用过没有。
#
# 为什么需要它：P5 的验收是「一周内她自己记了几条」，而这个数字有两种完全不同的 0：
#   - 工具一次都没被调用 → **触发不到**（prompt 没教、工具没注册、或模型不肯用）；
#   - 工具调用过但没落账 → 她**问回去了**（歧义反问是对的）或被上限挡住。
# 只看「账本里 0 条」分不出这两种，所以这里同时数 journal 里的工具审计。
#
# 用法（宿主上跑，在仓库根目录）：
#   bash scripts/promise-stats.sh            # 最近 7 天
#   SINCE_DAYS=30 bash scripts/promise-stats.sh
# 退出码：0 正常；1 账本读不了（不是「0 条」）。

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
# brain 的落盘位置（拆仓后 memory 跟着 bot 仓走：/root/parter-bot/brain）。
# 解析顺序：显式 $BRAIN_DIR → 同级 parter-bot 检出 → 本仓 brain。
# 写死 `$REPO/brain` 的后果不是报错，而是**读数冻在迁移那一刻**（2026-11-22 迁完才想到）。
_BRAIN_PARTER="$(cd "$REPO/.." 2>/dev/null && pwd)/parter-bot/brain"
if [ -n "${BRAIN_DIR:-}" ]; then BRAIN="$BRAIN_DIR";
elif [ -d "$_BRAIN_PARTER/memory" ]; then BRAIN="$_BRAIN_PARTER";
else BRAIN="$REPO/brain"; fi

SINCE_DAYS="${SINCE_DAYS:-7}"
LEDGER="$BRAIN/memory/promises.jsonl"
JOURNAL_DIR="$BRAIN/memory/journal"

if [ ! -d "$JOURNAL_DIR" ] && [ ! -f "$LEDGER" ]; then
  echo "找不到账本与 journal（$LEDGER / $JOURNAL_DIR）：这份读数必须在有 brain/memory 的那台机器上跑。" >&2
  exit 1
fi

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

if [ -f "$LEDGER" ]; then cat "$LEDGER" > "$TMP"; else : > "$TMP"; fi

python3 - "$TMP" "$JOURNAL_DIR" "$SINCE_DAYS" <<'PY'
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

ledger, journal_dir, since_days = sys.argv[1], sys.argv[2], int(sys.argv[3])
CST = timezone(timedelta(hours=8))
today = datetime.now(CST).date()
days = [(today - timedelta(days=i)) for i in range(since_days - 1, -1, -1)]
window = set(days)

def cst_day(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(CST).date()
    except Exception:
        return None

rows, bad = [], 0
with open(ledger, encoding="utf-8") as fh:
    for line in fh:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if row.get("id"):
            rows.append(row)
        else:
            bad += 1

written = Counter()          # (day, kind) -> n
done = Counter()             # (day, kind) -> n
expired = Counter()          # day -> n
asked = Counter()            # day -> n 追问真正问出口

def ttl_expired(row):
    try:
        born = datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00"))
        ttl = float(row.get("ttl_h") or 24)
        return born + timedelta(hours=ttl) < datetime.now(timezone.utc)
    except Exception:
        return False

for row in rows:
    kind = row.get("kind") or "promise"
    born = cst_day(row.get("created_at"))
    if born in window:
        written[(born, kind)] += 1
        if not row.get("done") and ttl_expired(row):
            expired[born] += 1
    if row.get("done") and row.get("done_at"):
        when = cst_day(row.get("done_at"))
        if when in window:
            done[(when, kind)] += 1
    if kind == "followup" and row.get("done_at"):
        when = cst_day(row.get("done_at"))
        if when in window:
            asked[when] += 1

# journal 里的工具审计：`｜ 工具：promise(今晚备份跑完没)→ok`
# 2026-11-11 起 journal 按**周**切片（`2026-W46.md`），此前是按月（`2026-11.md`）。
# 所以这里不再拼文件名，而是把目录里所有 .md 读一遍、按行首日期筛窗口——
# 两种命名都能读，换切片粒度不会再让这份读数静默归零。
tool_calls = Counter()
pattern = re.compile(r"promise\(")
for name in sorted(os.listdir(journal_dir)) if os.path.isdir(journal_dir) else []:
    if not name.endswith(".md"):
        continue
    with open(os.path.join(journal_dir, name), encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.startswith("- "):
                continue
            m = re.match(r"- (\d{4})/(\d{1,2})/(\d{1,2}) ", line)
            if not m:
                continue
            day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if day not in window:
                continue
            if pattern.search(line):
                tool_calls[day] += 1

print(f"账本 {len(rows)} 行（坏行 {bad}），窗口 {since_days} 天（北京时间）")
print(f"{'日期':<12}{'写入承诺':>9}{'写入追问':>9}{'兑现':>6}{'作废':>6}{'工具调用':>9}")
tot = dict(wp=0, wf=0, dn=0, ex=0, tc=0)
for day in days:
    wp, wf = written[(day, 'promise')], written[(day, 'followup')]
    dn = done[(day, 'promise')] + done[(day, 'followup')]
    ex, tc = expired[day], tool_calls[day]
    tot["wp"] += wp; tot["wf"] += wf; tot["dn"] += dn; tot["ex"] += ex; tot["tc"] += tc
    if any((wp, wf, dn, ex, tc)):
        print(f"{str(day):<12}{wp:>9}{wf:>9}{dn:>6}{ex:>6}{tc:>9}")
print(f"{'合计':<12}{tot['wp']:>9}{tot['wf']:>9}{tot['dn']:>6}{tot['ex']:>6}{tot['tc']:>9}")

pending = [r for r in rows if not r.get("done") and not ttl_expired(r)]
print(f"当前待办 {len(pending)} 条" + ("" if not pending else f"：{', '.join(str(r.get('matter'))[:18] for r in pending[:3])}"))

writes = tot["wp"] + tot["wf"]
print()
if writes == 0 and tot["tc"] == 0:
    print("结论：**工具一次都没被调用**——不是「没遇到真承诺」，是触发不到。")
    print("先查三处：promise 工具在不在她的工具表里、人格/纪律里有没有教它什么时候用、")
    print("以及这一段对话里到底出现过承诺没有（翻 journal 的原文，别只看计数）。")
elif writes == 0:
    print(f"结论：工具调用过 {tot['tc']} 次但账本 0 条——她**问回去了**（歧义反问是对的）或撞了上限。")
    print("去 journal 里看那几行的 工具：promise(...) 后面写了什么，别把「反问」当失败。")
else:
    rate = tot["dn"] / writes
    print(f"结论：写入 {writes} 条、兑现 {tot['dn']} 条（{rate:.0%}）、作废 {tot['ex']} 条，")
    print(f"其中追问问出口 {sum(asked.values())} 次（每条追问只该问一次）。")
    print("「误报」数不出来：要人工看兑现时发的那几句话，是不是在编一件没发生过的事。")
PY
