#!/usr/bin/env bash
# 启动前只做两件事：确认 key 在、确认 headless profile 建过。然后交给 server.mjs。
set -uo pipefail

DSH_HOME="${DSH_HOME:-/home/omo/.dsh}"
PROFILE="${BRAIN_PROFILE:-headless}"
mkdir -p "$DSH_HOME"

if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
    echo "!! 没有 DEEPSEEK_API_KEY：DSH 会启动但每次调用都会失败" >&2
fi

# 首次启动：用自带模板建 profile（模板就是同名的 headless）。只做一次，卷里留着。
if [ ! -f "$DSH_HOME/profiles/$PROFILE/package.json" ]; then
    echo "初始化 profile $PROFILE …"
    if timeout 180 bash -c "echo '回复：ok' | dsh $PROFILE --from-default-profile $PROFILE --json -" \
        >/tmp/brain-init.log 2>&1; then
        echo "profile 初始化完成"
    else
        echo "!! profile 初始化没成功，先把日志贴出来：" >&2
        tail -20 /tmp/brain-init.log >&2
    fi
    tail -3 /tmp/brain-init.log 2>/dev/null || true
fi

exec node /brain/server.mjs
