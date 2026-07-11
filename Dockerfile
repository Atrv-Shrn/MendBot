# MendBot — one image for all deploy stages (laptop + tunnel, Docker on laptop,
# Docker on a VPS). Moving stages is a config change, not a code change.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# uv: copy from the official image so we don't pin a version ourselves.
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

WORKDIR /app

# Install dependencies first (better layer caching). README.md is copied too
# because pyproject.toml references it (readme = "README.md"), so the project
# build below needs it present.
COPY pyproject.toml README.md ./
RUN uv sync --no-dev --no-install-project

# Copy the app + scripts and install the project itself.
COPY app ./app
COPY scripts ./scripts
RUN uv sync --no-dev

EXPOSE 8000

# Run the webhook service. Secrets come from the environment at runtime.
CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]