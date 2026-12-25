# One image for every Python service; compose picks the app (ADR-0008).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY libs libs
COPY services services
COPY migrations migrations
COPY scripts scripts
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/libs:/app/services/identity-service PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --system app
USER app
