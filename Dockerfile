# 一个镜像，按需启停（规格 §3.10 已冻结修正：不是每个 Agent 一个镜像）。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# 非 root 运行（规格 §4 安全）。uid 固定，方便服务器上对齐挂载权限。
RUN useradd --create-home --uid 10001 app
WORKDIR /srv

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY templates ./templates
COPY prompts ./prompts
COPY config ./config
COPY tests ./tests
COPY web ./web

USER app
EXPOSE 8010

# --workers 1 是刻意的：4C8G 的内存预算里 app 只有 500MB，
# API ＋ worker ＋ APScheduler 全部住在这一个进程里（规格 §5）。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
