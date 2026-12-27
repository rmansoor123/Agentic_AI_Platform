"""Write .env with fresh local secrets. An existing file keeps every value; only missing keys are added."""

import base64
import os
import secrets
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

path = Path(sys.argv[1] if len(sys.argv) > 1 else ".env")
key = Ed25519PrivateKey.generate()
b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
public, secret = "pk-lf-" + secrets.token_hex(16), "sk-lf-" + secrets.token_hex(16)
DATABASE_LOGINS = (
    "IDENTITY",
    "REGISTRY",
    "POLICY",
    "APPROVAL",
    "AUDIT",
    "GUARDRAIL",
    "MODEL",
    "CONTEXT",
    "RUNTIME",
    "CHANNEL",
    "EVAL",
    "MEMORY",
    "KNOWLEDGE",
    "MCP",
    "MOCK",
    "SANDBOX",
    "FINOPS",
    "PROVISIONING",
    "SCALER",
)
lines = {
    "LANGFUSE_PUBLIC_KEY": public,
    "LANGFUSE_SECRET_KEY": secret,
    "LANGFUSE_AUTH": b64(f"{public}:{secret}".encode()),
    "LANGFUSE_ENCRYPTION_KEY": secrets.token_hex(32),
    "LANGFUSE_UI_PASSWORD": secrets.token_hex(12),
    **{
        k: secrets.token_hex(24)
        for k in (
            "LANGFUSE_DB_PASSWORD",
            "LANGFUSE_SALT",
            "CLICKHOUSE_PASSWORD",
            "MINIO_PASSWORD",
            "GRAFANA_PASSWORD",
            "ALERT_KEY",
        )
    },
    "TEMPORAL_DB_PASSWORD": secrets.token_hex(24),
    "POSTGRES_PASSWORD": secrets.token_hex(24),
    **{f"DB_PW_{n}": secrets.token_hex(24) for n in DATABASE_LOGINS},
    "TENANT_KEK": secrets.token_hex(32),
    "BACKUP_KEY": secrets.token_hex(32),
    "MINIO_KMS_KEY": b64(secrets.token_bytes(32)),
    "JWT_PRIVATE_KEY": b64(key.private_bytes_raw()),
    "JWT_PUBLIC_KEY": b64(key.public_key().public_bytes_raw()),
    "LITELLM_MASTER_KEY": "sk-" + secrets.token_hex(24),
    "CHECKPOINT_KEY": secrets.token_hex(32),
    **{
        f"SVC_KEY_{n}": secrets.token_hex(32)
        for n in ("CHANNEL", "MEMORY", "MCP", "RUNTIME", "WORKER", "EVAL", "PROVISIONING", "OPERATOR")
    },
    "AUTH_DEV_MODE": "true",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
}
text = path.read_text() if path.exists() else ""
have = {line.split("=", 1)[0] for line in text.splitlines()}
missing = {k: v for k, v in lines.items() if k not in have}
if missing:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n" if text and not text.endswith("\n") else "")
        f.writelines(f"{k}={v}\n" for k, v in missing.items())
    print("added to", path, ":", ", ".join(missing))
