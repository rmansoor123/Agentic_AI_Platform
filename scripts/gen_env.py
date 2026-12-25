"""Write .env with fresh local secrets. Never overwrites an existing file."""

import base64
import os
import secrets
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

path = Path(sys.argv[1] if len(sys.argv) > 1 else ".env")
if path.exists():
    sys.exit(0)
key = Ed25519PrivateKey.generate()
b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
public, secret = "pk-lf-" + secrets.token_hex(16), "sk-lf-" + secrets.token_hex(16)
lines = {
    "LANGFUSE_PUBLIC_KEY": public,
    "LANGFUSE_SECRET_KEY": secret,
    "LANGFUSE_AUTH": b64(f"{public}:{secret}".encode()),
    "LANGFUSE_ENCRYPTION_KEY": secrets.token_hex(32),
    "LANGFUSE_UI_PASSWORD": secrets.token_hex(12),
    **{
        k: secrets.token_hex(24)
        for k in ("LANGFUSE_DB_PASSWORD", "LANGFUSE_SALT", "CLICKHOUSE_PASSWORD", "MINIO_PASSWORD")
    },
    "POSTGRES_PASSWORD": secrets.token_hex(24),
    "APP_DB_PASSWORD": secrets.token_hex(24),
    "JWT_PRIVATE_KEY": b64(key.private_bytes_raw()),
    "JWT_PUBLIC_KEY": b64(key.public_key().public_bytes_raw()),
    "LITELLM_MASTER_KEY": "sk-" + secrets.token_hex(24),
    "CHECKPOINT_KEY": secrets.token_hex(32),
    "AUTH_DEV_MODE": "true",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
}
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    f.writelines(f"{k}={v}\n" for k, v in lines.items())
print("wrote", path)
