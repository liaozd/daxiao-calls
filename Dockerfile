FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 非 root 运行；data/ 由编排层挂载（宿主语料，只读）。
# 先建用户再产出文件：collectstatic 直接以该用户落盘。事后再 chown -R 的话，
# 整个静态目录会在新的一层里再复制一遍
RUN addgroup --system daxiao && adduser --system --ingroup daxiao daxiao \
    && mkdir -p /app/backend/staticfiles \
    && chown daxiao:daxiao /app/backend/staticfiles

# 依赖先行：pyproject/uv.lock 未变时，源码改动不触发重装。
# --no-cache：uv 的下载缓存默认会留在镜像层里（约 450MB），构建期用完即弃
COPY backend/pyproject.toml backend/uv.lock ./backend/
RUN cd backend && uv sync --frozen --no-dev --no-install-project --no-cache

# 归属地离线库（匿名提问的来源记录）：数据文件约 11 MB 不入库。构建上下文里带着
# backend/.tools/ip2region_v4.xdb（.dockerignore 单独放行）就直接用，没有才下载——
# 两条来路都核对 sha256，被截断或内容不符即构建失败（backend/tools/fetch_ip2region.py）。
# 单独成层，源码改动不触发重新下载
COPY backend/tools/fetch_ip2region.py ./backend/tools/
COPY backend/.tools/ip2region*.xdb ./backend/.tools/
RUN python3 backend/tools/fetch_ip2region.py

COPY backend/ ./backend/
COPY data/ ./data/

# 运行期配置（密钥、数据库、Redis、模型凭据）全部来自编排的 .env，镜像里不固化任何一项。
# collectstatic 只读写文件、不连数据库：它需要的占位值只作用于这一条命令。
# 不能写成 ENV —— 占位值会被带进运行期：占位的 REDIS_URL 会压过 .env 里的分项变量，
# 占位的密钥会让缺少密钥的部署静默启动而不是报错
ENV DJANGO_SETTINGS_MODULE=config.settings.prod

USER daxiao

RUN cd backend \
    && DJANGO_SECRET_KEY=build-time-placeholder-not-a-secret \
    DJANGO_ALLOWED_HOSTS=localhost \
    DATABASE_URL=postgresql://build-only@127.0.0.1:1/build \
    REDIS_URL=redis://build-only@127.0.0.1:1/0 \
    LLM_BASE_URL= LLM_API_KEY= LLM_MODEL= LLM_EMBEDDING_MODEL= \
    .venv/bin/python manage.py collectstatic --noinput

WORKDIR /app/backend
EXPOSE 8000

# WebSocket 需要 ASGI：Daphne 一个进程同时服务 HTTP 与 ws
CMD ["./.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]
