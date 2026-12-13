FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 依赖先行：pyproject/uv.lock 未变时，源码改动不触发重装
COPY backend/pyproject.toml backend/uv.lock ./backend/
RUN cd backend && uv sync --frozen --no-dev --no-install-project

COPY backend/ ./backend/
COPY data/ ./data/

# 运行期配置（密钥、数据库、Redis、模型凭据）全部来自编排的 .env，镜像里不固化任何一项。
# collectstatic 只读写文件、不连数据库：它需要的占位值只作用于这一条命令。
# 不能写成 ENV —— 占位值会被带进运行期：占位的 REDIS_URL 会压过 .env 里的分项变量，
# 占位的密钥会让缺少密钥的部署静默启动而不是报错
ENV DJANGO_SETTINGS_MODULE=config.settings.prod

RUN cd backend \
    && DJANGO_SECRET_KEY=build-time-placeholder-not-a-secret \
    DJANGO_ALLOWED_HOSTS=localhost \
    DATABASE_URL=postgresql://build-only@127.0.0.1:1/build \
    REDIS_URL=redis://build-only@127.0.0.1:1/0 \
    LLM_BASE_URL= LLM_API_KEY= LLM_MODEL= LLM_EMBEDDING_MODEL= \
    .venv/bin/python manage.py collectstatic --noinput

# 非 root 运行；data/ 由编排层挂载（宿主语料，只读）
RUN addgroup --system daxiao && adduser --system --ingroup daxiao daxiao \
    && chown -R daxiao:daxiao /app/backend/staticfiles
USER daxiao

WORKDIR /app/backend
EXPOSE 8000

# WebSocket 需要 ASGI：Daphne 一个进程同时服务 HTTP 与 ws
CMD ["./.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]
