"""Customer text at rest, encrypted with one data key per customer (TRUST-F23, MEM-F09).

Data keys are stored encrypted with TENANT_KEK. Destroying one makes everything sealed with it unreadable, backups
included, as long as the backup of the key table expires too. Keys are never cached, so that takes effect at once.
"""

import base64
import json
import os
import re
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from common.config import env
from common.errors import PlatformError
from common.ids import new_id

PREFIX = "enc:v1:"
SEALED = re.compile(r"enc:v1:(key_[0-9A-Z]{26}):([A-Za-z0-9+/=]+)")


def _encrypt(key: bytes, data: bytes, bound_to: str) -> str:
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM(key).encrypt(nonce, data, bound_to.encode())).decode()


def _decrypt(key: bytes, data: str, bound_to: str) -> bytes:
    raw = base64.b64decode(data)
    return AESGCM(key).decrypt(raw[:12], raw[12:], bound_to.encode())


def _kek() -> bytes:
    return bytes.fromhex(env("TENANT_KEK"))


async def seal(conn: Any, org_id: str, subtenant_id: str | None, text: str) -> str:
    """subtenant_id None means data shared by the whole organization, which has a key of its own."""
    find = "SELECT key_id, wrapped FROM tenant_keys WHERE org_id=$1 AND subtenant_id=$2"
    scope = subtenant_id or ""
    row = await conn.fetchrow(find, org_id, scope)
    if row is None:
        whole = await conn.fetchrow(find, org_id, "")
        if whole and whole["wrapped"] is None:
            raise PlatformError("FORBIDDEN", "this organization's data has been deleted")
        key_id = new_id("key")
        await conn.execute(
            "INSERT INTO tenant_keys (org_id, key_id, subtenant_id, wrapped) VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
            org_id,
            key_id,
            scope,
            _encrypt(_kek(), os.urandom(32), key_id),
        )
        row = await conn.fetchrow(find, org_id, scope)
    if row["wrapped"] is None:
        raise PlatformError("FORBIDDEN", "this customer's data has been deleted")
    key = _decrypt(_kek(), row["wrapped"], row["key_id"])
    return f"{PREFIX}{row['key_id']}:{_encrypt(key, text.encode(), row['key_id'])}"


async def unseal(conn: Any, values: list[str]) -> list[str]:
    """Text that was never sealed is returned as it is; scripts/migrate.py seals what older versions left behind."""
    parts = [SEALED.fullmatch(v) for v in values]
    ids = {m[1] for m in parts if m}
    rows = (
        await conn.fetch("SELECT key_id, wrapped FROM tenant_keys WHERE key_id = ANY($1)", list(ids))
        if ids
        else []
    )
    keys = {r["key_id"]: _decrypt(_kek(), r["wrapped"], r["key_id"]) for r in rows if r["wrapped"]}
    if ids - keys.keys():
        raise PlatformError("NOT_FOUND", "this data has been deleted")
    return [_decrypt(keys[m[1]], m[2], m[1]).decode() if m else v for m, v in zip(parts, values, strict=True)]


async def unseal_rows(conn: Any, rows: Any, column: str) -> list[dict[str, Any]]:
    """The rows as dictionaries, with one column readable. Empty values stay empty."""
    out = [dict(r) for r in rows]
    filled = [r for r in out if r[column] is not None]
    for r, text in zip(filled, await unseal(conn, [r[column] for r in filled]), strict=True):
        r[column] = text
    return out


async def seal_json(conn: Any, org_id: str, subtenant_id: str | None, value: Any) -> str:
    """For jsonb columns: the sealed text becomes a JSON string."""
    return json.dumps(await seal(conn, org_id, subtenant_id, json.dumps(value)))


async def unseal_json(conn: Any, column: str) -> Any:
    value = json.loads(column)
    if isinstance(value, str) and value.startswith(PREFIX):
        return json.loads((await unseal(conn, [value]))[0])
    return value
