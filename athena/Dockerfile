# Build from the repo root:  docker build -f athena/Dockerfile .
FROM python:3.13-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app

# 1) Dependencies only (cached as long as lockfile/manifests don't change)
COPY pyproject.toml uv.lock ./
COPY shared/pyproject.toml shared/
COPY apollo/pyproject.toml apollo/
COPY athena/pyproject.toml athena/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package athena --no-install-workspace

# 2) Source code of this app and shared
COPY shared shared
COPY athena athena
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package athena --no-editable

FROM python:3.13-slim
ARG APP_VERSION=dev
RUN useradd --create-home --uid 1000 app
COPY --from=builder /app/.venv /app/.venv
# Default semester definitions; mount a directory over /config/semesters to override.
COPY athena/semesters /config/semesters
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 APP_VERSION=${APP_VERSION}
USER app
WORKDIR /home/app
CMD ["python", "-m", "athena"]
