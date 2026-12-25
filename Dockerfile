# One image for every Python service; compose picks the app (ADR-0008).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
ENV RERANK_MODEL=Xenova/ms-marco-MiniLM-L-6-v2 MODEL_CACHE=/opt/models
RUN .venv/bin/python -c "import os; from fastembed.rerank.cross_encoder import TextCrossEncoder as T; T(os.environ['RERANK_MODEL'], cache_dir=os.environ['MODEL_CACHE'])"
COPY libs libs
COPY services services
COPY migrations migrations
COPY apps/demo-channels apps/demo-channels
COPY packs packs
COPY scripts scripts
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/libs:/app/services/identity-service:/app/services/registry-service:/app/services/policy-service:/app/services/approval-service:/app/services/mcp-gateway:/app/services/guardrail-service:/app/services/model-gateway:/app/services/context-service:/app/services/agent-runtime:/app/services/channel-gateway:/app/services/eval-service:/app/services/knowledge-service:/app/packs/merchant PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --system app
USER app
