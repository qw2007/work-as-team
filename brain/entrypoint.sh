#!/usr/bin/env bash
# 启动前只做一件事：确认 key 在。profile 不用建——`headless` 是 DSH 自带的，
# 自带的 profile 不能被 --from-default-profile 当目标（会报 "is shipped"）。
set -uo pipefail

if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
    echo "!! 没有 DEEPSEEK_API_KEY：DSH 会启动，但每次调用都会失败" >&2
fi

exec node /brain/server.mjs
