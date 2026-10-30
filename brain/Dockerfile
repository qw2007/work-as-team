# omo 的大脑：DSH headless 跑在一个 node sidecar 里
#
# 为什么单独一个容器而不是在 app 里跑：DSH 是 Node 程序，app 是 Python 镜像；
# 而且它带自己的会话、自己的 key、自己的记账，混在一起以后两边都难换。
#
# 为什么锁版本：DSH 是 0.2.0-rc 阶段的库，升级会动 profile 结构，单独一次动作。

FROM node:22-bookworm-slim

# 唯一要装的系统包是 python3：`brain/mcp-wat.py` 是纯标准库的 MCP server，
# 由 dsh-mcp-client 以 stdio 起一个 `python3` 进程来跑。
#
# 为什么原先一个包都不装、现在装：装包要过 apt，而国内 VPS 上默认的 deb.debian.org
# 一次 `apt-get update` 能等到天荒地老（实测卡过 13 分钟）。所以留一个 APT_MIRROR 开关：
#   docker compose --profile bot build \
#     --build-arg APT_MIRROR=mirrors.cloud.aliyuncs.com \
#     --build-arg NPM_REGISTRY=https://registry.npmmirror.com brain
# 阿里云 ECS 用内网镜像 `mirrors.cloud.aliyuncs.com`（走内网、不花钱）；别的机器用
# `mirrors.aliyun.com` 或 `mirrors.tuna.tsinghua.edu.cn`。留空 = 官方源。
ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" \
            /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" \
            /etc/apt/sources.list 2>/dev/null || true; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
        python3 \
        tesseract-ocr \
        tesseract-ocr-chi-sim \
        ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -V \
 && tesseract --version | head -1 \
 && ffmpeg -hide_banner -version | head -1

ARG DSH_VERSION=0.2.0-rc.2
# 国内机器拉 npmjs 很慢时，用 `--build-arg NPM_REGISTRY=https://registry.npmmirror.com`。
# 默认留空 = 用 npm 自己的官方源，别把镜像源的偏好写死进仓库。
ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
 && npm i -g "@deepseek-ai/dsh@${DSH_VERSION}" \
 && dsh --version

# crop-zoom（MIT，`crop_zoom` 工具：裁一块再整数倍放大，专治截图里的小字）。
# 为什么不从 GitHub 直接装：构建机上拉 github 可能不通（这台 VPS 的 Docker Hub 就是 000），
# 所以源码包随仓库带一份（`brain/vendor/crop-zoom-src.tar.gz`，18KB），构建时解开装。
# 为什么装到 /opt/dsh-plugins 而不是 `npm i -g`：全局路径不在 Node 的解析链上
# （实测从 `/brain` 里 `import('dsh-crop-zoom')` 报 ERR_MODULE_NOT_FOUND），
# 而 DSH 的 loader 是从 **profile 的 node_modules** 按名找插件。所以镜像里预装一份，
# `entrypoint.sh` 启动时把它补进 `$DSH_HOME/profiles/node_modules`。
# 注意两个坑（都撞过）：
# 1. `npm i --prefix A /path/to/pkg` 对本地目录是 **symlink**（`node_modules/x -> ../../pkg`），
#    `cp -a` 照抄这个相对链接，到 profile 里就指向不存在的地方。所以这里用 `cp -a` 做**真拷贝**。
# 2. 真拷贝不会带依赖（sharp 装不上就等于没装），所以在包自己目录里 `npm install --omit=dev`，
#    让 sharp 落在 `dsh-crop-zoom/node_modules` 里，跟着一起搬。
COPY vendor/crop-zoom-src.tar.gz /tmp/crop-zoom.tar.gz
RUN mkdir -p /opt/dsh-plugins/node_modules/dsh-crop-zoom \
 && tar -xzf /tmp/crop-zoom.tar.gz -C /opt/dsh-plugins/node_modules/dsh-crop-zoom --strip-components=1 \
 && cd /opt/dsh-plugins/node_modules/dsh-crop-zoom \
 && npm install --omit=dev --no-audit --no-fund \
 && rm -f /tmp/crop-zoom.tar.gz \
 && chown -R 10001:10001 /opt/dsh-plugins \
 && node -e "console.log('crop-zoom', require('/opt/dsh-plugins/node_modules/dsh-crop-zoom/package.json').version)" \
 && node -e "require('/opt/dsh-plugins/node_modules/dsh-crop-zoom/node_modules/sharp'); console.log('sharp ok')"

# 语音（M3.20）：silk 编解码 / TTS / mp3 解码三个库，装到 /opt/brain-deps。
#
# 为什么单独一个目录而不是 /brain：/brain 是 bind-mount（仓库目录），node_modules
# 放进去会污染工作树；而 ESM 的裸导入只从**自己所在目录往上**找 node_modules，
# 所以 `voice.mjs` 也必须复制到 /opt/brain-deps 再执行（server.mjs 就是这么起它的）。
RUN mkdir -p /opt/brain-deps \
 && cd /opt/brain-deps \
 && npm init -y >/dev/null \
 && npm i --no-audit --no-fund silk-wasm msedge-tts mpg123-decoder \
 && chown -R 10001:10001 /opt/brain-deps \
 && node -e "import('silk-wasm').then((m) => console.log('silk-wasm ok:', Object.keys(m).join(',')))" \
 && node -e "import('msedge-tts').then(() => console.log('msedge-tts ok'))" \
 && du -sh /opt/brain-deps
COPY --chown=10001:10001 voice.mjs /opt/brain-deps/voice.mjs
# 千夏的音色是宿主上的 GPT-SoVITS 合成出来的 wav，只有这一步在 brain：wav → silk。
COPY --chown=10001:10001 wav2silk.mjs /opt/brain-deps/wav2silk.mjs

# web-search-pro（增强检索，0.2.3）：给模型 `web_index` / `web_call` 两个工具，
# 一次搜索直接回「能回答问题的段落」，比内置 `web_search` 只回标题强。
#
# 为什么单独一个前缀 `/opt/wsp`、不和 crop-zoom 挤在 `/opt/dsh-plugins`：
# 在同一个 prefix 里跑 `npm i` 会把没写进那份 package.json 的包当 extraneous **删掉**
# （实测：在 profile 里 `npm i dsh-web-search-pro` 顺手删掉了 11 个包，
# 把 memory-persona 和 crop-zoom 一起清了）。分开前缀，各自 `npm i` 谁也不碰谁。
# `--legacy-peer-deps`：它的 peer 里挂着一串 `dsh-client-ui-*`（Web GUI 用的），
# headless 不需要、也不该去装。
RUN mkdir -p /opt/wsp \
 && cd /opt/wsp \
 && npm init -y >/dev/null \
 && npm i --no-audit --no-fund --legacy-peer-deps dsh-web-search-pro@0.2.3 \
 && chown -R 10001:10001 /opt/wsp \
 && node -e "console.log('web-search-pro', require('/opt/wsp/node_modules/dsh-web-search-pro/package.json').version)" \
 && du -sh /opt/wsp

# 和 app 容器同一个 uid：bind-mount 进来的 brain/ 才不会因为属主不同写不进去
RUN useradd -u 10001 -m -s /bin/bash omo \
 && mkdir -p /home/omo/.dsh && chown -R 10001:10001 /home/omo
USER 10001

ENV HOME=/home/omo \
    DSH_HOME=/home/omo/.dsh \
    BRAIN_DIR=/brain \
    BRAIN_PORT=8080 \
    BRAIN_PROFILE=headless

WORKDIR /brain
COPY --chown=10001:10001 entrypoint.sh /home/omo/entrypoint.sh
ENTRYPOINT ["bash", "/home/omo/entrypoint.sh"]
