#!/usr/bin/env bash
# 守卫：把「PII 扫描」和「历史逐值」两条收尾检查变成每天自动跑一次，
# 结果写成一个状态戳，由 `/health` 的 `guard` 组件读出来。
#
# 为什么不是 GitHub Actions：Actions 的免费额度按分钟计，这两条检查一条要
# 扫 320 个文件、一条要 `git log -S` 遍历 9 个值，跑一次两分钟左右；额度用尽
# 之后 CI 直接不跑，而「不跑」在页面上看起来和「通过」一模一样。放到本机
# cron 上，跑没跑、过没过，都能在 /health 里看见。
#
# 用法：
#   scripts/guard.sh                 # 默认写 workspaces/.guard/state.json（挂进容器的就是它）
#   GUARD_STATE=/tmp/g.json scripts/guard.sh
#
# 注意默认值必须是**仓库内的** workspaces/：app 容器把 `./workspaces` 挂到
# `/srv/workspaces`，写宿主 `/srv/...` 容器里根本看不见（踩过一次）。
#
# 退出码：0 全绿；1 有失败；2 脚本本身跑不起来（缺依赖/缺硬名单）。

set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

STATE="${GUARD_STATE:-$PWD/workspaces/.guard/state.json}"
mkdir -p "$(dirname "$STATE")" 2>/dev/null || true

started=$(date +%s)
pii_out=$(bash scripts/pii-scan.sh --strict 2>&1); pii_rc=$?
hist_out=$(bash scripts/history-value-check.sh 2>&1); hist_rc=$?
ended=$(date +%s)

pii_tail=$(printf '%s\n' "$pii_out" | tail -1)
hist_tail=$(printf '%s\n' "$hist_out" | tail -1)

python3 - "$STATE" "$pii_rc" "$hist_rc" "$pii_tail" "$hist_tail" "$((ended - started))" <<'PY'
import json, sys, time
state, pii_rc, hist_rc, pii_tail, hist_tail, took = sys.argv[1:7]
data = {
    "at": time.time(),
    "took_seconds": int(took),
    "pii_ok": int(pii_rc) == 0,
    "history_ok": int(hist_rc) == 0,
    "pii": pii_tail,
    "history": hist_tail,
}
with open(state, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=1)
print(json.dumps(data, ensure_ascii=False))
PY

echo "[guard] pii rc=$pii_rc（$pii_tail）"
echo "[guard] history rc=$hist_rc（$hist_tail）"
if [ "$pii_rc" -eq 0 ] && [ "$hist_rc" -eq 0 ]; then
  echo "[guard] ok"
  exit 0
fi
echo "[guard] 有失败项——上面的输出里有具体行"
exit 1
