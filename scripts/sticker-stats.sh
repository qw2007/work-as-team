#!/usr/bin/env bash
# 表情卡片台账：她到底用没用、用得对不对。
#
# 三个数字各有各的用处，别混着看：
#   说出来（journal 里的 [[图:名字]]）——她想发几张、想发什么名字
#   发出去了          ——真正变成 QQ 图片段的（名字解析成功才出段）
#   丢了              ——解析失败或超上限时 app 日志里的「丢了 N 个消息标记」
#
# 只读。宿主上跑：bash scripts/sticker-stats.sh（SINCE_DAYS=14 改窗口）
set -uo pipefail
cd "$(dirname "$0")/.."
DAYS="${SINCE_DAYS:-7}"

python3 - "$DAYS" <<'PY'
import os
import re, sys
from datetime import date, timedelta
from pathlib import Path

days = int(sys.argv[1])
since = date.today() - timedelta(days=days)
# BRAIN_MEM 指向 memory 根（不是 journal 本身）；缺目录要说话，别静默报「0 条」
_mem = Path(os.environ.get("BRAIN_MEM", "brain/memory"))
jd = _mem / "journal"
if not jd.is_dir():
    sys.exit(f"读不到 journal 目录：{jd}（BRAIN_MEM={_mem}）——拆仓后它在 /root/parter-bot/brain/memory")
# 日志头是「- 2026/11/7 19:32:」——月日不补零，别按两位数字收
pat = re.compile(r"^- (\d{4})/(\d{1,2})/(\d{1,2}) ")
mark = re.compile(r"\[\[图[:：]\s*([^\]]+?)\]\]")
lines = 0
replies = 0
names = {}
for f in sorted(jd.glob("*.md")):
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        m = pat.match(line)
        if not m:
            continue
        if date(int(m.group(1)), int(m.group(2)), int(m.group(3))) < since:
            continue
        lines += 1
        got = mark.findall(line)
        if got:
            replies += 1
            for n in got:
                names[n.strip()] = names.get(n.strip(), 0) + 1
total = sum(names.values())
print(f"窗口 {days} 天，{lines} 条对话记录")
if not total:
    print("说话里一次都没写过 [[图:名字]]")
    print("→ 是真没机会，还是清单没进 prompt？先看「丢了」的计数与 /health 的 brain 是否在跑")
else:
    print(f"想发 {total} 次，分布在 {replies} 条回复里：")
    for n, c in sorted(names.items(), key=lambda kv: -kv[1]):
        print(f"  {n:10s} {c}")
PY

echo "--- 真的发出去 / 丢掉了 ---"
# --since 只认 168h 这种写法，7d 会被 docker 拒（"failed to parse value as time or duration"）
LOGS=$(docker logs --since "$((DAYS * 24))h" work-as-team-app-1 2>/dev/null || true)
if [ -z "$LOGS" ]; then
  echo "窗口里没有 app 日志（容器刚重建过？这一项跳过，journal 的数字仍然算数）"
  exit 0
fi
DROP=$(printf '%s\n' "$LOGS" | grep -c "丢了 .* 个消息标记" || true)
BAD=$(printf '%s\n' "$LOGS" | grep -c "表情 .* 读不出来" || true)
echo "丢了标记的回复：$DROP 条（认不出名字或超过每轮上限）"
echo "读不出来的图：  $BAD 条（清单里有、磁盘上没了）"
if [ "$DROP" -gt 0 ]; then
  printf '%s\n' "$LOGS" | grep "丢了 .* 个消息标记" | tail -3
fi
