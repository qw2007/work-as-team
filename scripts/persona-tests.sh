#!/usr/bin/env bash
# 人格包的测试入口：一条命令跑完，失败退出码非 0。
#
# 不需要网络、不需要 QQ/NapCat、不需要 postgres —— 这一层是纯函数 + 临时目录。
# 宿主没装 node 时（VPS 就是这样）自动退回容器里跑，前提是 brain 容器挂了 ./packages。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

run_local() {
  ( cd packages/persona && node --test )
}

run_in_container() {
  docker compose --profile bot exec -T brain \
    sh -lc 'cd /packages/persona && node --test'
}

if command -v node >/dev/null 2>&1; then
  out=$(run_local 2>&1); code=$?
else
  out=$(run_in_container 2>&1); code=$?
fi

# 通过条数 + 失败用例名（只给一个总失败数没法定位）
# 两种格式都要认：有 TTY 时 node 用 spec（`ℹ tests 158`），容器里没有 TTY 时是 TAP（`# tests 158`）。
echo "$out" | grep -E '^(ℹ |# )(tests|pass|fail) ' || true
fails=$(echo "$out" | grep -E '^(✖ |not ok )' || true)
if [ -n "$fails" ]; then
  echo
  echo '--- 失败的用例 ---'
  echo "$fails"
fi
if [ "$code" -ne 0 ]; then
  echo
  echo "✗ packages/persona 测试没过（退出码 $code）"
  exit 1
fi
echo '✓ packages/persona 测试全绿'
