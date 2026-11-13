#!/usr/bin/env bash
# 推之前跑一次：语法错误不该走到远端。
#
# 2026-11-13 的 `73cb3d7` 把一句文档粘进了 `return keys` 后面（全角括号），
# `app/main.py` import 就 SyntaxError → 容器 crash-loop，整套栈的页面全挂。
# `python -m compileall` 5 秒就能拦住这一类，比等 VPS 冒烟快得多。
#
# 用法：bash scripts/preflight.sh            # 只查语法
#       bash scripts/preflight.sh --full     # 再加冒烟（等价 smoke-locked.sh）
set -uo pipefail
cd "$(dirname "$0")/.."

PY=$(command -v python3 || command -v python || true)
if [ -z "$PY" ]; then
  echo "[preflight] 找不到 python，跳过语法检查" >&2
  exit 2
fi

echo "[preflight] 语法检查：app/ tests/ packages/persona/"
if ! "$PY" -m compileall -q app tests packages/persona/src packages/persona/api.mjs 2>/dev/null; then
  # compileall 对 .mjs 会报「不是 Python 文件」，只查 .py
  if ! "$PY" -m compileall -q app tests; then
    echo "[preflight] 语法错误——先修，别推" >&2
    exit 1
  fi
fi
"$PY" -m compileall -q app tests || { echo "[preflight] 语法错误——先修，别推" >&2; exit 1; }

echo "[preflight] 语法 OK"
if [ "${1:-}" = "--full" ]; then
  exec bash scripts/smoke-locked.sh
fi
