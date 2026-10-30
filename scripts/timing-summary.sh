#!/usr/bin/env bash
# G4 的「像人」判据要靠分布说话，不能靠一次手感：这个脚本把 brain 日志里的
# `[timing]` 行按**档**汇总成 P50/P95，并直接对着 `docs/target-bot-companion.md`
# §4 G4-① 的四条判据打 PASS/FAIL/样本不足。
#
# 为什么分档：混在一起的均值没有任何用处——「带联网检索 37 秒」和「纯文字 2 秒」
# 平均出来的数谁都不像；而判据本来就是分档写的（纯文字 P50≤3.5s / P95≤8s、
# 带图 ≤8s、语音不设首句、带检索不压时限但必须先说「我去查」）。
#
# 用法（宿主上，仓库根）：
#   scripts/timing-summary.sh                # 最近 7 天
#   SINCE=30d scripts/timing-summary.sh      # 最近 30 天
#   scripts/timing-summary.sh --json         # 给面板/CI 吃的 JSON
#
# 退出码：0 全部达标或样本不足；1 有判据真的没过（用来挂 CI 或 cron）。
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SINCE="${SINCE:-7d}"
MIN_N="${MIN_N:-5}"          # 每档少于此数就只说「样本不足」，不硬判
MODE="${1:-}"

lines=$( cd "$REPO" && docker compose --profile bot logs --since "$SINCE" brain 2>/dev/null \
    | grep -o '\[timing\].*' || true )
if [ -z "$lines" ]; then
    echo "没有 [timing] 行（SINCE=$SINCE）。确认 brain 跑过、且日志没被轮转掉。" >&2
    exit 1
fi

printf '%s\n' "$lines" | MODE="$MODE" MIN_N="$MIN_N" SINCE="$SINCE" python3 -c '
import json, os, re, sys

MIN_N = int(os.environ.get("MIN_N", "5"))
rows = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    m = re.match(r"\[timing\]\s+(\S+)\s+(.*)$", line)
    if not m:
        continue
    chat, kv = m.group(1), dict(re.findall(r"(\w+)=([^\s]+)", m.group(2)))
    def num(k):
        v = kv.get(k, "")
        v = v.rstrip("ms")
        try:
            return max(int(v), 0)
        except Exception:
            return 0
    tools = [t for t in (kv.get("tools", "-") or "-").split(",") if t and t != "-"]
    imgs = num("imgs")
    # 分档顺序有讲究：带图（要先下载/解码，最慢的一档）优先于检索，
    # 因为一条带图又带检索的消息，用户感知的瓶颈是图那一头。
    if "imgs" not in kv and "tools" not in kv:
        # 2026-10-30 之前的行没有这两个字段。把它们算成「纯文字」会把带图/带检索
        # 的慢样本混进最快的一档——那正是这个脚本要避免的事，所以单列一档。
        cat = "旧格式"
    elif imgs > 0:
        cat = "带图"
    elif any(t.startswith("web_") for t in tools):
        cat = "带检索"
    elif tools:
        cat = "带工具"
    else:
        cat = "纯文字"
    rows.append({"chat": chat, "cat": cat, "total": num("total"), "first": num("first"),
                 "boot": num("boot"), "spawn": num("spawn"), "rounds": num("rounds"),
                 "chars": num("chars")})

def pct(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = max(1, int(round((p / 100.0) * len(s) + 0.5)) - 1)
    return s[min(k, len(s) - 1)]

def ms(v):
    return "—" if v is None else f"{v/1000:.2f}s"

# 判据（docs/target-bot-companion.md §4 G4-①）：(P50 上限 ms, P95 上限 ms)
RULES = {"纯文字": (3500, 8000), "带图": (None, 8000), "带工具": (None, None),
         "带检索": (None, None)}

order = ["纯文字", "带图", "带工具", "带检索", "旧格式"]
by_cat = {c: [r for r in rows if r["cat"] == c] for c in order}

if os.environ.get("MODE") == "--json":
    out = {"since": os.environ.get("SINCE"), "n": len(rows), "buckets": {}}
    for c in order:
        v = [r["total"] for r in by_cat[c]]
        out["buckets"][c] = {"n": len(v), "p50": pct(v, 50), "p95": pct(v, 95),
                             "max": max(v) if v else None}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0)

print(f"窗口 {os.environ.get('SINCE','7d')}，共 {len(rows)} 条 [timing]")
print()
print(f"{'档':<8}{'n':>4}{'total P50':>12}{'P95':>9}{'max':>9}{'first P50':>12}{'boot P50':>11}")
for c in order:
    v = [r["total"] for r in by_cat[c]]
    f = [r["first"] for r in by_cat[c] if r["first"]]
    b = [r["boot"] for r in by_cat[c] if r["boot"]]
    if not v:
        continue
    print(f"{c:<8}{len(v):>4}{ms(pct(v,50)):>12}{ms(pct(v,95)):>9}{ms(max(v)):>9}"
          f"{ms(pct(f,50)):>12}{ms(pct(b,50)):>11}")

print()
print("G4-① 判据（docs/target-bot-companion.md §4）：")
failed = 0
for c, (lim50, lim95) in RULES.items():
    v = [r["total"] for r in by_cat[c]]
    if not v:
        print(f"  {c:<6} 样本不足（0 条），不下结论")
        continue
    if len(v) < MIN_N:
        print(f"  {c:<6} 样本不足（{len(v)} 条 < {MIN_N}），不下结论")
        continue
    p50, p95 = pct(v, 50), pct(v, 95)
    bits, ok = [], True
    if lim50 is not None:
        good = p50 <= lim50
        ok = ok and good
        bits.append(f"P50 {ms(p50)} {'≤' if good else '>'} {ms(lim50)}")
    if lim95 is not None:
        good = p95 <= lim95
        ok = ok and good
        bits.append(f"P95 {ms(p95)} {'≤' if good else '>'} {ms(lim95)}")
    if not bits:
        print(f"  {c:<6} 不压时限（{len(v)} 条，P50 {ms(p50)} / P95 {ms(p95)}）")
        continue
    print(f"  {c:<6} {'达标' if ok else '未达标'}: " + "，".join(bits))
    if not ok:
        failed += 1

print()
print(f"判据未过的档：{failed} 个" if failed else "判据全过（样本够的档）")
sys.exit(1 if failed else 0)
'