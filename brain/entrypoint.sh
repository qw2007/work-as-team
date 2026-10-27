#!/usr/bin/env bash
# 启动前做两件事：确认 key 在、把 MCP 的 patch 装进 profile。
# profile 本身不用建——`headless` 是 DSH 自带的，自带的 profile 不能被
# --from-default-profile 当目标（会报 "is shipped"）。
set -uo pipefail

if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
    echo "!! 没有 DEEPSEEK_API_KEY：DSH 会启动，但每次调用都会失败" >&2
fi

# 只读 MCP server 挂在 patch 层：`headless` 是 shipped profile，只能往里追行。
# 每次启动都覆盖一遍，所以改仓库里的 mcp.patch.yml 后 `docker compose --profile bot restart brain` 即生效。
PROFILE_DIR="${DSH_HOME:-/home/omo/.dsh}/profiles/headless"
if [ -f /brain/mcp.patch.yml ]; then
    mkdir -p "$PROFILE_DIR"
    if cp /brain/mcp.patch.yml "$PROFILE_DIR/cordis.patch.yml"; then
        echo "brain: MCP patch 已装入 $PROFILE_DIR/cordis.patch.yml" >&2
    else
        echo "!! MCP patch 装不进去（$PROFILE_DIR）——聊天不受影响，但我会没有工具" >&2
    fi
fi

exec node /brain/server.mjs
