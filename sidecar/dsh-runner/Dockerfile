# DSH 执行器 sidecar：把「整个阶段的活」交给一个真实的 DSH 会话。
#
# 为什么不装进 app 镜像：DSH 自带 shell/write，而 app 容器挂着任务的读写矩阵——
# 那等于让「只读挂载」变成一句注释。这里用独立容器，只挂 /workspaces。
FROM node:22-bookworm-slim

RUN npm install -g @deepseek-ai/dsh@latest \
 && dsh --version

COPY server.mjs /opt/dsh-runner/server.mjs

ENV PORT=8011 \
    DSH_PIPELINE_PROFILE=pipeline \
    DSH_HOME=/root/.dsh-pipeline

EXPOSE 8011
CMD ["node", "/opt/dsh-runner/server.mjs"]
