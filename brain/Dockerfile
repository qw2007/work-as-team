# omo 的大脑：DSH headless 跑在一个 node sidecar 里
#
# 为什么单独一个容器而不是在 app 里跑：DSH 是 Node 程序，app 是 Python 镜像；
# 而且它带自己的会话、自己的 key、自己的记账，混在一起以后两边都难换。
#
# 为什么锁版本：DSH 是 0.2.0-rc 阶段的库，升级会动 profile 结构，单独一次动作。

FROM node:22-bookworm-slim

# git 留给 DSH 自己的仓库工具；ca-certificates 打 DeepSeek 的 HTTPS 用
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/*

ARG DSH_VERSION=0.2.0-rc.2
# 国内机器拉 npmjs 很慢时，用 `--build-arg NPM_REGISTRY=https://registry.npmmirror.com`。
# 默认留空 = 用 npm 自己的官方源，别把镜像源的偏好写死进仓库。
ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
 && npm i -g "@deepseek-ai/dsh@${DSH_VERSION}" \
 && dsh --version

# 和 app 容器同一个 uid：bind-mount 进来的 brain/ 才不会因为属主不同写不进去
RUN useradd -u 10001 -m -s /bin/bash omo
USER 10001

ENV HOME=/home/omo \
    DSH_HOME=/home/omo/.dsh \
    BRAIN_DIR=/brain \
    BRAIN_PORT=8080 \
    BRAIN_PROFILE=headless

WORKDIR /brain
COPY --chown=10001:10001 entrypoint.sh /home/omo/entrypoint.sh
ENTRYPOINT ["bash", "/home/omo/entrypoint.sh"]
