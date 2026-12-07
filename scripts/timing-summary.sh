#!/usr/bin/env bash
# G4 的「像人」判据要靠分布说话，不能靠一次手感：这个脚本把延迟记录按**档**
# 汇总成 P50/P95，并直接对着 `work-as-team-plan-design/docs/target-bot-companion.md` §4 G4-① 的四条判据
# 打 达标／未达标／样本不足。
#
# 数据源有两处，优先第一处（A1 起）：
#   1. `brain/memory/timing.jsonl` —— brain 每答完一条落一行，**重启不丢**；
#   2. 没有那个文件时退回 `docker compose logs brain` 里的 `[timing]` 行（容器重建即清零）。
# 为什么必须落盘：容器日志活不过一次 `up -d`，而判据要攒一周；2026-11-02 换 IP 那次，
# 七天的样本就是随着容器重建一起没的。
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
# 退出码：0 判据全过或样本不足；1 有判据真的没过（用来挂 CI 或 cron）。
#
# 实现注记：python 那段用 heredoc 喂（`<<'PY'`，引号防展开），所以数据不能走 stdin
# ——数据先落临时文件，python 用 argv 读。写成一个单引号串反而更脆：python 里一出现
# 单引号（`f"{'档':<8}"`）就把 bash 的引号配平打乱，整段被当命令执行。
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SINCE="${SINCE:-7d}"
# brain 的落盘位置（拆仓后 memory 跟着 bot 仓走：/root/parter-bot/brain）。
# 解析顺序：显式 $BRAIN_DIR → 同级 parter-bot 检出 → 本仓 brain。
# 写死 `$REPO/brain` 的后果不是报错，而是**读数冻在迁移那一刻**（2026-11-22 迁完才想到）。
_BRAIN_PARTER="$(cd "$REPO/.." 2>/dev/null && pwd)/parter-bot/brain"
if [ -n "${BRAIN_DIR:-}" ]; then BRAIN="$BRAIN_DIR";
elif [ -d "$_BRAIN_PARTER/memory" ]; then BRAIN="$_BRAIN_PARTER";
else BRAIN="$REPO/brain"; fi
MIN_N="${MIN_N:-5}"          # 每档少于此数就只说「样本不足」，不硬判
MODE="${1:-}"
JSONL="${JSONL:-$BRAIN/memory/timing.jsonl}"

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

( cd "$REPO" && docker compose --profile bot logs --since "$SINCE" brain 2>/dev/null \
    | grep -o '\[timing\].*' || true ) > "$tmp"

MODE="$MODE" SINCE="$SINCE" MIN_N="$MIN_N" python3 - "$JSONL" "$tmp" <<'PY'
import json, os, re, sys, time
from datetime import datetime

MIN_N = int(os.environ.get("MIN_N", "5"))
MODE = os.environ.get("MODE", "")
SINCE = os.environ.get("SINCE", "7d")

m = re.match(r"^(\d+)([hd])$", SINCE)
hours = int(m.group(1)) * (1 if m.group(2) == "h" else 24) if m else 24 * 7
cutoff = time.time() - hours * 3600


def bcat(imgs, tools):
    # 分档顺序有讲究：带图（要先下载/解码，最慢的一档）优先于检索，
    # 因为一条带图又带检索的消息，用户感知的瓶颈是图那一头。
    if imgs > 0:
        return "带图"
    if any(t.startswith("web_") for t in tools):
        return "带检索"
    if tools:
        return "带工具"
    return "纯文字"


rows = []
src = ""
try:
    with open(sys.argv[1], encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue          # 写的时候被杀，半行跳过就行
            if not isinstance(r, dict) or r.get("ts", 0) / 1000.0 < cutoff:
                continue
            tools = [t for t in (r.get("tools") or []) if t]
            rows.append({"chat": r.get("chat", ""), "cat": bcat(r.get("imgs") or 0, tools),
                         "total": r.get("total") or 0, "first": r.get("first") or 0,
                         "boot": r.get("boot") or 0, "chars": r.get("chars") or 0})
    src = "timing.jsonl"
except FileNotFoundError:
    pass

if not rows:
    src = "容器日志"
    with open(sys.argv[2], encoding="utf-8", errors="replace") as fh:
        for line in fh:
            mm = re.match(r"\[timing\]\s+(\S+)\s+(.*)$", line.strip())
            if not mm:
                continue
            chat, kv = mm.group(1), dict(re.findall(r"(\w+)=([^\s]+)", mm.group(2)))

            def num(k):
                v = kv.get(k, "").rstrip("ms")
                try:
                    return max(int(v), 0)
                except Exception:
                    return 0

            tools = [t for t in (kv.get("tools") or "-").split(",") if t and t != "-"]
            imgs = num("imgs")
            if "imgs" not in kv and "tools" not in kv:
                # 2026-10-30 之前的行没有这两个字段。就把它们算成「纯文字」会把带图/带检索的
                # 慢样本混进最快那一档——正是这个脚本要避免的，所以单列一档、不参与判据。
                cat = "旧格式"
            else:
                cat = bcat(imgs, tools)
            rows.append({"chat": chat, "cat": cat,
                         "total": num("total"), "first": num("first"),
                         "boot": num("boot"), "chars": num("chars")})


def pct(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    idx = int(round((p / 100.0) * len(s) + 0.5)) - 1
    return s[min(max(idx, 0), len(s) - 1)]


def ms(v):
    return "—" if v is None else "%.2fs" % (v / 1000.0)


ORDER = ["纯文字", "带图", "带工具", "带检索", "旧格式"]
# 判据：(P50 上限 ms, P95 上限 ms)；None 表示这一档不压
RULES = {"纯文字": (3500, 8000), "带图": (None, 8000)}
by_cat = {c: [r for r in rows if r["cat"] == c] for c in ORDER}

if MODE == "--json":
    out = {"since": SINCE, "source": src, "n": len(rows), "buckets": {}}
    for c in ORDER:
        v = [r["total"] for r in by_cat[c]]
        out["buckets"][c] = {"n": len(v), "p50": pct(v, 50), "p95": pct(v, 95),
                             "max": max(v) if v else None}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    raise SystemExit(0)

print("窗口 %s（数据源：%s），共 %d 条" % (SINCE, src, len(rows)))
print()
print("%-8s%4s%12s%9s%9s%12s%11s" % ("档", "n", "total P50", "P95", "max", "first P50", "boot P50"))
for c in ORDER:
    v = [r["total"] for r in by_cat[c]]
    if not v:
        continue
    f = [r["first"] for r in by_cat[c] if r["first"]]
    b = [r["boot"] for r in by_cat[c] if r["boot"]]
    print("%-8s%4d%12s%9s%9s%12s%11s" % (
        c, len(v), ms(pct(v, 50)), ms(pct(v, 95)), ms(max(v)),
        ms(pct(f, 50)), ms(pct(b, 50))))

print()
print("G4-① 判据（work-as-team-plan-design/docs/target-bot-companion.md §4）：")
failed = 0
for c in ORDER:
    v = [r["total"] for r in by_cat[c]]
    if c not in RULES:
        if v:
            print("  %-6s 不压时限（%d 条，P50 %s / P95 %s）" % (
                c, len(v), ms(pct(v, 50)), ms(pct(v, 95))))
        continue
    if not v:
        print("  %-6s 样本不足（0 条），不下结论" % c)
        continue
    if len(v) < MIN_N:
        print("  %-6s 样本不足（%d 条 < %d），不下结论" % (c, len(v), MIN_N))
        continue
    lim50, lim95 = RULES[c]
    p50, p95 = pct(v, 50), pct(v, 95)
    bits, ok = [], True
    if lim50 is not None:
        good = p50 <= lim50
        ok = ok and good
        bits.append("P50 %s %s %s" % (ms(p50), "≤" if good else ">", ms(lim50)))
    if lim95 is not None:
        good = p95 <= lim95
        ok = ok and good
        bits.append("P95 %s %s %s" % (ms(p95), "≤" if good else ">", ms(lim95)))
    print("  %-6s %s: %s" % (c, "达标" if ok else "未达标", "，".join(bits)))
    if not ok:
        failed += 1

print()
print("判据未过的档：%d 个" % failed if failed else "判据全过（样本够的档）")
raise SystemExit(1 if failed else 0)
PY
