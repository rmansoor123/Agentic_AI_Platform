# One image for every Python service; compose picks the app (ADR-0008).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
ENV RERANK_DIR=/opt/rerank
ADD --chmod=755 --checksum=sha256:c623d0bcb99f4622beb413eaef00cfbe5db20df9f1dd982da4b4f26022881870 https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/resolve/a09144355adeed5f58c8ed011d209bf8ee5a1fec/onnx/model.onnx /opt/rerank/model.onnx
ADD --chmod=755 --checksum=sha256:d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66 https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/resolve/a09144355adeed5f58c8ed011d209bf8ee5a1fec/tokenizer.json /opt/rerank/tokenizer.json
ENV EMBEDDING_DIR=/opt/embedding
ADD --chmod=755 --checksum=sha256:6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452 https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/c9745ed1d9f207416be6d2e6f8de32d1f16199bf/onnx/model.onnx /opt/embedding/model.onnx
ADD --chmod=755 --checksum=sha256:be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037 https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/c9745ed1d9f207416be6d2e6f8de32d1f16199bf/tokenizer.json /opt/embedding/tokenizer.json
ENV INJECTION_DIR=/opt/injection
ADD --chmod=755 --checksum=sha256:f0ea7f239f765aedbde7c9e163a7cb38a79c5b8853d3f76db5152172047b228c https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2/resolve/90c9989b1a342275dd0d1a95aad283c04e075671/onnx/model.onnx /opt/injection/model.onnx
ADD --chmod=755 --checksum=sha256:752fe5f0d5678ad563e1bd2ecc1ddf7a3ba7e2024d0ac1dba1a72975e26dff2f https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2/resolve/90c9989b1a342275dd0d1a95aad283c04e075671/onnx/tokenizer.json /opt/injection/tokenizer.json
COPY libs libs
COPY services services
COPY migrations migrations
COPY apps/demo-channels apps/demo-channels
COPY packs packs
COPY scripts scripts
COPY deploy/db-access.yaml deploy/retention.yaml deploy/
ENV ORT_DISABLE_TELEMETRY=1 PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/libs:/app/services/identity-service:/app/services/registry-service:/app/services/policy-service:/app/services/approval-service:/app/services/mcp-gateway:/app/services/guardrail-service:/app/services/model-gateway:/app/services/context-service:/app/services/agent-runtime:/app/services/channel-gateway:/app/services/eval-service:/app/services/knowledge-service:/app/services/memory-service:/app/services/workflow-worker:/app/services/audit-service:/app/services/finops-service:/app/services/provisioning-service:/app/services/sandbox-tools:/app/services/agent-operator:/app/packs/merchant:/app/packs/insurance PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --system app
USER app
