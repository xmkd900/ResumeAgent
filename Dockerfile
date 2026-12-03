# syntax=docker/dockerfile:1

# ---------- 构建阶段：装依赖到独立 venv ----------
FROM python:3.12-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

WORKDIR /app

# 先只拷依赖清单，让依赖层可缓存：改业务代码不会重装依赖
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

# ---------- 运行阶段 ----------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# 只搬 venv 与源码，不带构建工具链
COPY --from=builder /app/.venv /app/.venv
COPY pyproject.toml uv.lock ./
COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY scripts ./scripts

# src/app/core/config.py 里 BASE_DIR = parents[3]，
# 在 /app/src/app/core/config.py 处正好解析为 /app，因此 .env 应放在 /app/.env。
# 生产环境请用环境变量注入，不要打进镜像。
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/src/uploads \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# 默认不跑迁移：迁移应由部署流水线单独执行，避免多副本并发升级。
# 需要一键起本地环境时，compose 里用 command 覆盖。
CMD ["uvicorn", "app.main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
