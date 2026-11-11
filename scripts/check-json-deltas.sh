#!/usr/bin/env bash
# 检查 `dsh --profile headless --json` 有没有增量文本事件（见 docs/upstream-json-deltas.md）。
#
# 为什么在 brain 容器里跑：dsh 装在镜像里（`/opt/dsh-deps`），宿主没有它。
# 为什么用短提示：这条检查只关心事件形状，跟模型答得好不好无关。
#
# 用法（VPS）：
#   bash scripts/check-json-deltas.sh
# 退出码：0 = 有增量；3 = 没有增量（还是「只在提交时发一个 text」）；2 = 跑不起来。
set -uo pipefail

COMPOSE_DIR=$(cd "$(dirname "$0")/.." && pwd)
PROMPT="用中文从一数到十，每个数字之间加个逗号，不要解释。"

out=$(cd "$COMPOSE_DIR" && printf '%s\n' "$PROMPT" \
  | docker compose --profile bot exec -T brain dsh --profile headless --json - 2>/dev/null)
rc=$?
if [ $rc -ne 0 ] || [ -z "$out" ]; then
  echo "跑不起来：dsh 退出码 $rc（先确认 brain 容器在：docker compose --profile bot ps brain）"
  exit 2
fi

types=$(printf '%s\n' "$out" | sed -n 's/.*"type":"\([a-z_]*\)".*/\1/p' | sort | uniq -c | sort -rn)
deltas=$(printf '%s\n' "$out" | grep -c '"type":"text_delta"')
texts=$(printf '%s\n' "$out" | grep -c '"type":"text"')

echo "事件分布："
printf '%s\n' "$types" | sed 's/^/  /'
echo
echo "text 事件：$texts 个"
echo "text_delta 事件：$deltas 个"
echo

if [ "$deltas" -gt 0 ]; then
  echo "有增量：上游已经会发 text_delta。接下来在 brain/server.mjs 里把第一段增量转发出去，"
  echo "（以 final 为准、允许重复或回滚），再把 G4 的首块判据改成看第一次发送时间。"
  exit 0
fi

echo "没有增量（$texts 个 text，说明还是「提交时才发」的老行为）。"
echo "上游提案在 docs/upstream-json-deltas.md：在 assistant/attempt 分支把 event.data.stream 的"
echo "text_delta 投影成一个可选事件，不传开关时行为不变。等它落地再回来看这条。"
exit 3
