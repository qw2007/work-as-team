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

COPY app ./app
COPY templates ./templates
COPY prompts ./prompts
COPY config ./config
COPY tests ./tests
COPY web ./web
# db/ 是给测试用的：第 13 条要确认四个监控视图真的写在 schema 里。app 自己不读这个文件
# ——建表由 postgres 容器的 initdb.d 与手工 psql 负责，这里只是让镜像里有一份可对照的原文。
COPY db ./db
# evals/ 也是给评测用的：D9 的报告要读评测集清单。没有它，评测会退回「最近十个」，
# 而那十个多半是探针造的任务——报告照样能出，只是量错了对象。
COPY evals ./evals

USER app
EXPOSE 8010

# --workers 1 是刻意的：4C8G 的内存预算里 app 只有 500MB，
# API ＋ worker ＋ APScheduler 全部住在这一个进程里（规格 §5）。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
