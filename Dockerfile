# MendBot — one image for all deploy stages (laptop + tunnel, Docker on laptop,
# Docker on a VPS). Moving stages is a config change, not a code change.
FROM python:3.12-slim AS base

# UV_COMPILE_BYTECODE: precompile site-packages at build time. PYTHONDONTWRITEBYTECODE
# suppresses runtime .pyc writes, so without this every container start re-compiles
# the (large) langchain/langgraph import tree from scratch — noticeably slow boots.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_COMPILE_BYTECODE=1

# uv: copy from the official image so we don't pin a version ourselves.
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

WORKDIR /app

# Install dependencies first (better layer caching), pinned to the committed
# lockfile (--frozen) instead of re-resolving on every build. README.md is copied
# too because pyproject.toml references it (readme = "README.md"), so the project
# build below needs it present. The cache mount keeps downloaded wheels across
# rebuilds.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

# Copy the app + scripts and install the project itself.
COPY app ./app
COPY scripts ./scripts
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

EXPOSE 8000

# Run the webhook service. Secrets come from the environment at runtime.
# --no-sync: the env is fully built above; do zero resolution at container start.
CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
