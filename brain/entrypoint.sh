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

# crop-zoom 这类插件要能被 `name: dsh-crop-zoom` 解析到：DSH 的 loader 只从
# **profile 的 node_modules** 按名找（`$DSH_HOME/profiles/node_modules`），
# 装在全局 `/usr/local/lib/node_modules` 是不行的——Node 从 `/brain` 往上找，
# 永远走不到那里（实测 `ERR_MODULE_NOT_FOUND: Cannot find package 'dsh-crop-zoom'`）。
# 镜像里预装好放 `/opt/dsh-plugins` 与 `/opt/wsp`（两个前缀，各自 `npm i`，互不 prune），
# 启动时补进 profile 的 node_modules（卷是空的，所以每次新卷都要补；已经有就跳过）。
# 不这么做，镜像重建一次插件就"失踪"了。
for PLUGINS in /opt/dsh-plugins/node_modules /opt/wsp/node_modules; do
    [ -d "$PLUGINS" ] || continue
    mkdir -p "${DSH_HOME:-/home/omo/.dsh}/profiles/node_modules"
    for pkg in "$PLUGINS"/*; do
        [ -d "$pkg" ] || continue
        name="$(basename "$pkg")"
        target="${DSH_HOME:-/home/omo/.dsh}/profiles/node_modules/$name"
        # 上一版遗留的悬空软链（`-e` 对它是假）也要清掉，否则 cp 会撞上去。
        if [ -d "$target" ] && [ ! -L "$target" ] && [ -f "$target/package.json" ]; then
            continue
        fi
        rm -rf "$target"
        cp -a "$pkg" "$target" || echo "!! 插件 $name 装不进 profile" >&2
    done
done

exec node /brain/server.mjs
