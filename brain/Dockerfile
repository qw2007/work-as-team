# omo 的大脑：DSH headless 跑在一个 node sidecar 里
#
# 为什么单独一个容器而不是在 app 里跑：DSH 是 Node 程序，app 是 Python 镜像；
# 而且它带自己的会话、自己的 key、自己的记账，混在一起以后两边都难换。
#
# 为什么锁版本：DSH 是 0.2.0-rc 阶段的库，升级会动 profile 结构，单独一次动作。

FROM node:22-bookworm-slim

# 不额外装包：node:22-bookworm-slim 自带 ca-certificates，够打 DeepSeek 的 HTTPS。
# 别在这里加 git/curl —— 在国内 VPS 上一次 apt-get update 能等到天荒地老，
# 而这一层本来一个包都不用。

ARG DSH_VERSION=0.2.0-rc.2
# 国内机器拉 npmjs 很慢时，用 `--build-arg NPM_REGISTRY=https://registry.npmmirror.com`。
# 默认留空 = 用 npm 自己的官方源，别把镜像源的偏好写死进仓库。
ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
 && npm i -g "@deepseek-ai/dsh@${DSH_VERSION}" \
 && dsh --version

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
