# 一个镜像，按需启停（规格 §3.10 已冻结修正：不是每个 Agent 一个镜像）。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# 只给 pip 用。默认走官方源；链路慢的时候在编排的 build.args 里换镜像站
# （2026-10-23 在阿里云 4C8G 上实测：pypi.org 15 秒超时，aliyun 镜像 0.07 秒）。
ARG PIP_INDEX_URL=https://pypi.org/simple

# 非 root 运行（规格 §4 安全）。uid 固定，方便服务器上对齐挂载权限。
RUN useradd --create-home --uid 10001 app
WORKDIR /srv

COPY requirements.txt ./
RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" -r requirements.txt

# 整个仓库（排除清单在 .dockerignore）。为什么不再逐个列目录：测试要读
# brain/server.mjs、scripts/prune-sessions.sh 这类「不在运行路径上，但断言要看」的文件，
# 列目录的写法注定漏——镜像里的世界和仓库不一致时，红的不是代码而是清单。
# --chown 是必须的：构建上下文里带着 config/providers.env（gitignored，但服务器上有），
# 它若以 root:root 600 进镜像，非 root 的 app 读不到——配置页会 500，冒烟直接卡在
# `PermissionError: '/srv/config/providers.env'`（2026-11-26 在 VPS 上实测）。
COPY --chown=app:app . .

USER app
EXPOSE 8010

# --workers 1 是刻意的：4C8G 的内存预算里 app 只有 500MB，
# API ＋ worker ＋ APScheduler 全部住在这一个进程里（规格 §5）。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
