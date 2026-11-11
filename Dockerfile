# Build from the repo root:  docker build -t athena:local .
FROM python:3.13-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app

# 1) Dependencies only (cached as long as pyproject.toml and uv.lock don't change)
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# 2) Source code
COPY src src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
ARG APP_VERSION=dev
RUN useradd --create-home --uid 1000 app
COPY --from=builder /app/.venv /app/.venv
# Default semester definitions; mount a directory over /config/semesters to override.
COPY semesters /config/semesters
# Backup script, versioned with the app: the Umbrel app (olymp store) copies it out and runs
# it in a postgres container; docker-compose.yml mounts ./backup instead.
COPY backup/backup.sh /opt/athena/backup/backup.sh
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 APP_VERSION=${APP_VERSION}
USER app
WORKDIR /home/app
CMD ["python", "-m", "athena"]
