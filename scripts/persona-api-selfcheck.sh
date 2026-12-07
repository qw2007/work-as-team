#!/usr/bin/env bash
# 人格与记忆契约的自检（work-as-team-plan-design/docs/persona-boundary.md 阶段 0）。
#
# 为什么单独一个脚本：冒烟跑在 app 容器里，那里没有 node；而这段契约的真身是
# brain/persona-api.mjs 的行为（第一轮贴正文、后续轮不重复、缺文件记在 missing）。
# 所以在有 node 的 brain 容器里跑一次，别指望冒烟的静态断言能替它。
#
# 用法（宿主上，仓库根）：
#   bash scripts/persona-api-selfcheck.sh
# 退出码：0 全对；1 有断言不成立；2 环境不对（容器没起 / 没有 node）。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2

probe() {
  docker compose --profile bot exec -T brain node --input-type=module -e '
import { aliases, context, ledger, pack, pluginState, rotate, INLINE_MAX } from "/brain/persona-api.mjs";
// 先把四项能力都取一遍，pluginState 才有东西可报（懒加载，不调用就是空表）
await Promise.all([ledger(), pack(), aliases(), rotate()]);
const first = context({ peopleRel: "memory/people/100000000.md", group: false, unlocked: false, first: true });
const cont = context({ peopleRel: "memory/people/100000000.md", group: false, unlocked: false, first: false });
const gone = context({ peopleRel: "memory/people/9999999.md", group: false, unlocked: false, first: true });
console.log(JSON.stringify({
  inlineMax: INLINE_MAX,
  firstChars: first.chars, files: first.files.map((f) => f.rel),
  hasAgents: first.text.includes("===== brain/AGENTS.md ====="),
  withinCap: first.chars <= INLINE_MAX,
  contFiles: cont.files.length, contLine: cont.text.includes("跟上一轮一样"),
  missing: gone.missing,
  plugin: pluginState(),
}));
'
}

if ! OUT=$(probe 2>&1); then
  echo "✗ 自检跑不起来："
  echo "$OUT" | tail -5
  exit 2
fi

echo "$OUT" | python3 -c '
import json, sys
d = json.loads(sys.stdin.read().strip().splitlines()[-1])
chars, cap, files = d["firstChars"], d["inlineMax"], d["files"]
bad = []
if not d["hasAgents"]:
    bad.append("第一轮没把 AGENTS.md 贴进上下文")
if chars <= 3000:
    bad.append("第一轮正文太少（%d 字）" % chars)
if not d["withinCap"]:
    bad.append("超过 INLINE_MAX（%d > %d）" % (chars, cap))
if d["contFiles"] != 0:
    bad.append("后续轮又贴了一遍正文")
if not d["contLine"]:
    bad.append("后续轮没提醒「跟上一轮一样，别重读」")
if d["missing"] != ["memory/people/9999999.md"]:
    bad.append("缺文件没记进 missing：%s" % d["missing"])
mods = d["plugin"]["modules"]
if not mods:
    print("  ! 插件模块一个都没加载（persona-api 会降级，聊天照常但不能结算/换窗）")
print("  第一轮 %s，共 %d 字（上限 %d）；后续轮 0 份" % (files, chars, cap))
print("  插件模块：%s" % (mods or "无"))
for b in bad:
    print("  x " + b)
sys.exit(1 if bad else 0)
' && echo "✓ persona-api 契约自检通过"
